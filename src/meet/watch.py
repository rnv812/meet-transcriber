"""Детектор звонка: по нему трей сам поднимает и останавливает запись.

Два независимых сигнала, потому что ни один по отдельности не надёжен:

* **микрофон** — Windows ведёт учёт обращений к нему в реестре
  (`ConsentStore\\microphone`), и по нему видно, что приложение сейчас слушает;
* **воспроизведение** — активная WASAPI render-сессия процесса. Нужна против
  мьюта: если клиент конференций на выключенном микрофоне закрывает поток
  захвата, первый сигнал пропадёт посреди встречи, а этот держится, пока
  слышно собеседников.

`в звонке = микрофон занят ИЛИ что-то воспроизводится`, но только пока процесс
жив: метки в реестре переживают смерть приложения, и без проверки процесса
незакрытый интервал означал бы «в звонке» вечно. Обе проверки возвращают None,
когда ответить нечем (ключа нет, pycaw не встал, COM отказал) — решение тогда
принимается по оставшемуся сигналу, а не по домыслу.

**Браузеры** (`browsers` в настройках) идут по своему правилу. Начинает звонок
только микрофон, занятый браузером дольше BROWSER_MIN_MIC_S подряд (голосовой
поиск и короткое голосовое сообщение запись не поднимают); воспроизведение
звонка не начинает никогда — это любое видео или музыка. Строгий режим
(`browser_require_site`) вдобавок требует, чтобы в заголовке одного из окон
этого браузера был сайт звонка (`call_sites`). Начавшийся звонок «липкий»: он
идёт, пока этот браузер держит микрофон **или** что-то воспроизводит, и сайт в
заголовке для этого уже не нужен (человек переключил вкладку — звонок
продолжается). Цена: веб-клиент на выключенном микрофоне может микрофон
отпустить, и тогда запись держится только на звуке браузера — в том числе на
видео другой вкладки после звонка. Окна перечисляются только пока браузер
держит микрофон и звонок ещё не начался. Из заголовка окна берётся начальное
название записи («Google Meet — Планёрка»).

Стейт-машина (`Watcher`) отделена от чтения реестра и COM и принимает время
параметром — грейс проверяется юнитом без клиента конференций и без ожидания.
См. спеку docs/superpowers/specs/2026-08-07-dion-auto-record-design.md.

**macOS** (экспериментально): реестра и WASAPI нет. Оба сигнала — от
помощника (CoreAudio, macOS 14+): какие процессы сейчас слушают микрофон и
какие играют звук. На всё время слежения поднимается один помощник
`meet-audiotap --watch-mic-users` (`MacUsersWatch`), который сам сообщает о
каждой смене по событиям системы, — новый процесс на каждый опрос садил бы
батарею. Не запустился или замолчал — запасной путь: разовый `--mic-users`
не чаще раза в MAC_POLL_S и только пока запущена программа из списка; новая
попытка поднять помощника — при следующем входе в слежение.

Списки программ в настройках —
на macOS это имена процессов как есть («zoom.us», «Microsoft Teams», «Slack»;
сверка без учёта регистра, «… Helper» подходит), а имена exe Windows (старый
или перенесённый конфиг) переводятся в них через `MAC_NAMES`: «Zoom.exe» →
«zoom.us», «chrome.exe» → «Google Chrome».
Заголовки окон браузера на macOS не читаются — сайт звонка не определяется."""

import json
import re
import subprocess
import threading
import time
from datetime import datetime
from pathlib import Path

from meet import plat

try:
    import winreg
except ImportError:  # macOS: реестра нет, сигналы — от помощника (см. выше)
    winreg = None

CONSENT_MIC = (
    r"SOFTWARE\Microsoft\Windows\CurrentVersion\CapabilityAccessManager"
    r"\ConsentStore\microphone\NonPackaged"
)

# решения стейт-машины
START = "start"
STOP = "stop"
NONE = "none"

# Держим запись после выхода из звонка: реконнект не рвёт файл. Дефолт
# настройки auto_record.grace_minutes (10 мин), здесь — в секундах.
GRACE_S = 600.0
POLL_S = 2.0
# Перечисление аудио-сессий течёт нативной памятью в comtypes/pycaw (~0.3 КБ на
# вызов, измерено) и стоит ~18 мс против 0.2 мс у реестра. Резидент живёт
# месяцами, поэтому этот сигнал опрашивается реже микрофонного: начало звонка
# почти всегда ловится микрофоном, а роль render'а — пережить мьют, где
# несколько секунд задержки ничего не решают.
RENDER_PERIOD_S = 6.0
# Столько секунд подряд браузер должен держать микрофон, чтобы это сочлось
# звонком: голосовой поиск и короткое голосовое сообщение — короче.
BROWSER_MIN_MIC_S = 15.0
# Начальное название записи из заголовка окна браузера — не длиннее этого.
CALL_TITLE_MAX = 80
# Заголовок окна в журнале — не длиннее этого: там бывает лишнее.
LOG_TITLE_MAX = 60
LOG_MAX_BYTES = 1_000_000
LOG_CHECK_EVERY = 200  # записей в журнал между проверками его размера

_AUDIO_SESSION_ACTIVE = 1  # AudioSessionState.Active

# macOS: имена процессов по имени exe из настроек (без учёта регистра). Процесс
# подходит, если его имя совпадает с одним из них или начинается с него и
# пробела: звук браузера идёт из служебного «Google Chrome Helper».
MAC_NAMES = {
    "zoom.exe": ("zoom.us",),
    "ms-teams.exe": ("MSTeams", "Microsoft Teams"),
    "teams.exe": ("Microsoft Teams", "MSTeams", "Microsoft Teams classic"),
    "yandextelemost.exe": ("Yandex Telemost", "Telemost", "Яндекс Телемост"),
    "telemost.exe": ("Telemost", "Yandex Telemost", "Яндекс Телемост"),
    "dion.exe": ("Dion",),
    "webex.exe": ("Webex", "Cisco Webex Meetings"),
    "chrome.exe": ("Google Chrome",),
    "msedge.exe": ("Microsoft Edge",),
    "firefox.exe": ("firefox", "Firefox"),
    "browser.exe": ("Yandex",),
    "opera.exe": ("Opera",),
    "brave.exe": ("Brave Browser",),
    "vivaldi.exe": ("Vivaldi",),
}
# Запасной путь без долгоживущего помощника: разовый `--mic-users` не чаще
# раза в столько секунд и только пока запущена программа из списка.
MAC_POLL_S = 10.0
# Сколько ждать первую строку долгоживущего помощника при входе в слежение.
MAC_WATCH_FIRST_S = 0.5
MAC_WATCH_STOP_S = 3.0
# Запуск долгоживущего помощника — точка подмены для тестов.
_users_popen = subprocess.Popen
# Долгоживущий помощник идущего слежения (`mac_watch_open`), программы из
# списка для запасного пути и последний ответ разового `--mic-users`.
_mac_watch: "MacUsersWatch | None" = None
_mac_programs: "tuple[str, ...]" = ()
_mac_users_cache: "tuple[float, list | None] | None" = None


def mac_names(exe_name: str) -> "tuple[str, ...]":
    """Имена процессов macOS для записи из настроек: известное имя exe — по
    таблице, любое другое (в том числе родное имя macOS) — как есть, без `.exe`."""
    key = exe_name.strip().lower()
    if key in MAC_NAMES:
        return MAC_NAMES[key]
    stem = exe_name.strip()
    if stem.lower().endswith(".exe"):
        stem = stem[:-4]
    return (stem,) if stem else ()


def _hits(proc: str, names) -> list[str]:
    """Имена, под которые подходит процесс: совпадает или начинается с имени
    и пробела."""
    return [n for n in names if proc == n.lower() or proc.startswith(n.lower() + " ")]


def mac_match(process_name: str, exe_name: str) -> bool:
    """Процесс macOS — это программа из настроек? Если процесс точнее (более
    длинным именем) подходит другой программе из MAC_NAMES, он её, а не
    этой: «Yandex Telemost» — Телемост, а не Яндекс Браузер («Yandex …»)."""
    proc = (process_name or "").strip().lower()
    if not proc:
        return False
    mine = _hits(proc, mac_names(exe_name))
    if not mine:
        return False
    best = max(len(n) for n in mine)
    key = exe_name.strip().lower()
    for other, names in MAC_NAMES.items():
        if other != key and any(len(n) > best for n in _hits(proc, names)):
            return False
    return True


class MacUsersWatch:
    """Программы со звуком по CoreAudio от одного помощника
    `meet-audiotap --watch-mic-users` на всё время слежения: он печатает строку
    на каждую смену состава, `users` — последняя (`audiotap.parse_mic_users`;
    None — ответить нечем, например macOS 13). Помощника нет, он прежний
    (режима не знает) или замолчал — `done`, и детектор переходит на редкий
    разовый `--mic-users` (`_mac_users`)."""

    def __init__(self, popen=None, helper: "str | None" = None) -> None:
        self._popen = popen
        self._helper = helper
        self._proc = None
        self._reader: "threading.Thread | None" = None
        self._first = threading.Event()
        self.users: "list | None" = None
        self.done = False

    def start(self, wait: float = MAC_WATCH_FIRST_S) -> None:
        """Запустить помощника и подождать первую строку не дольше `wait`."""
        from meet import audiotap

        helper = self._helper or audiotap.helper_path()
        if not helper:
            self.done = True
            return
        try:
            self._proc = (self._popen or _users_popen)(
                audiotap.watch_users_command(helper),
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            )
        except (OSError, ValueError):
            self.done = True
            return
        self._reader = threading.Thread(target=self._read, args=(self._proc.stdout,),
                                        name="meet-audiotap-users", daemon=True)
        self._reader.start()
        self._first.wait(wait)

    def _read(self, stdout) -> None:
        from meet import audiotap

        try:
            while True:
                raw = stdout.readline()
                if not raw:
                    break
                text = raw.decode("utf-8", errors="replace")
                try:
                    data = json.loads(text)
                except ValueError:
                    continue  # шум в stdout — прежний ответ остаётся
                if not isinstance(data, dict) or data.get("meet_audiotap") != audiotap.PROTOCOL:
                    continue
                self.users = audiotap.parse_mic_users(text)
                self._first.set()
        except (OSError, ValueError):
            pass
        # Помощник замолчал: о текущих программах он больше не знает.
        self.users = None
        self.done = True
        self._first.set()

    def close(self) -> None:
        proc, self._proc = self._proc, None
        if proc is not None:
            try:
                proc.stdin.close()  # помощник выходит по концу stdin
            except Exception:
                pass
            try:
                proc.wait(timeout=MAC_WATCH_STOP_S)
            except Exception:
                try:
                    proc.kill()
                    proc.wait(timeout=MAC_WATCH_STOP_S)
                except Exception:
                    pass
        if self._reader is not None and self._reader.is_alive():
            self._reader.join(timeout=MAC_WATCH_STOP_S)


def mac_watch_open(programs) -> None:
    """Вход в слежение на macOS: поднять долгоживущего помощника, если его нет
    или прежний замолчал (новая попытка — только здесь). `programs` — имена
    из списка автозаписи: по ним запасной путь решает, спрашивать ли."""
    global _mac_watch, _mac_programs, _mac_users_cache
    _mac_programs = tuple(programs)
    holder = _mac_watch
    if holder is not None and not holder.done:
        return
    if holder is not None:
        holder.close()
    _mac_users_cache = None
    holder = MacUsersWatch()
    _mac_watch = holder
    holder.start()


def mac_watch_close() -> None:
    """Выход из слежения: закрыть помощника и забыть запасной ответ."""
    global _mac_watch, _mac_users_cache
    holder, _mac_watch = _mac_watch, None
    _mac_users_cache = None
    if holder is not None:
        holder.close()


def mac_watch_alive() -> bool:
    """Слежение идёт через долгоживущего помощника (а не запасным опросом)."""
    holder = _mac_watch
    return holder is not None and not holder.done


def _mac_program_running() -> bool:
    """Запущена ли программа из списка автозаписи; psutil нет — считаем, что да."""
    for name in _mac_programs:
        running = process_running(name)
        if running is None or running:
            return True
    return False


def _mac_users(now: "float | None" = None) -> "list | None":
    """Процессы со звуком. Идёт слежение через помощника — его последняя
    строка, без нового процесса. Иначе запасной путь: разовый `--mic-users` не
    чаще раза в MAC_POLL_S и только пока запущена программа из списка; ни одной
    не запущено — никто из них звук и не держит (пустой список)."""
    global _mac_users_cache
    holder = _mac_watch
    if holder is not None and not holder.done:
        return holder.users
    now = time.monotonic() if now is None else now
    cached = _mac_users_cache
    if cached is not None and now - cached[0] < MAC_POLL_S:
        return cached[1]
    if not _mac_program_running():
        return []
    from meet import audiotap

    users = audiotap.mic_users()
    _mac_users_cache = (now, users)
    return users


def mac_audio_busy(exe_name: str, users: "list | None", key: str) -> "bool | None":
    """Слушает микрофон (`key="input"`) или играет звук (`"output"`) процесс
    программы. None — помощник не ответил (macOS старше 14, его нет)."""
    if users is None:
        return None
    return any(item.get(key) and mac_match(item.get("name", ""), exe_name)
               for item in users)
_com_ready = False
_pycaw_warned = False
_psutil_warned = False


def _qword(key, name: str) -> "int | None":
    try:
        value, _ = winreg.QueryValueEx(key, name)
    except OSError:
        return None
    return value if isinstance(value, int) else None


def busy_from_times(start: "int | None", stop: "int | None") -> "bool | None":
    """Занят ли микрофон по паре FILETIME-меток ConsentStore.

    Занят = `Stop == 0` ИЛИ `Start > Stop`. Два условия, а не одно: обнуление
    Stop на время использования — известное поведение Windows, но полагаться
    на него одно нельзя, а признак «начало позже конца» верен в любом случае.
    Нет хотя бы одной метки — ответить нечем (None)."""
    if start is None or stop is None:
        return None
    return stop == 0 or start > stop


def mic_busy(exe_name: str) -> "bool | None":
    """Слушает ли микрофон процесс с таким именем exe.

    Ключи ConsentStore названы полным путём к exe с `\\`, заменённым на `#`,
    поэтому ищем по суффиксу имени: место установки программы на разных машинах
    отличается, а имя — нет. Ни одного подходящего ключа (программа ни разу
    не брала микрофон) → None. На macOS — по ответу помощника (CoreAudio)."""
    if plat.is_macos():
        return mac_audio_busy(exe_name, _mac_users(), "input")
    if winreg is None:
        return None
    suffix = "#" + exe_name.lower()
    verdict = None
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, CONSENT_MIC) as root:
            index = 0
            while True:
                try:
                    name = winreg.EnumKey(root, index)
                except OSError:
                    break
                index += 1
                if not name.lower().endswith(suffix):
                    continue
                try:
                    with winreg.OpenKey(root, name) as sub:
                        busy = busy_from_times(
                            _qword(sub, "LastUsedTimeStart"),
                            _qword(sub, "LastUsedTimeStop"),
                        )
                except OSError:
                    continue
                if busy:
                    return True  # хватает одного занятого пути установки
                if busy is False:
                    verdict = False
    except OSError:
        return None
    return verdict


def process_running(exe_name: str, log=None) -> "bool | None":
    """Запущен ли процесс с таким именем. None — psutil недоступен.

    Нужно потому, что метки в реестре переживают процесс: если клиент убит
    (питание, taskkill) до того, как Windows записала LastUsedTimeStop, пара
    остаётся в состоянии «занят» бессрочно — и запись без этой проверки шла бы
    вечно, в том числе после перезагрузки."""
    global _psutil_warned
    try:
        import psutil
    except Exception as e:
        if log is not None and not _psutil_warned:
            _psutil_warned = True
            log(f"psutil недоступен ({e!r}) — живость процесса не проверяю, "
                f"незакрытая метка в реестре может означать «в звонке» бессрочно")
        return None
    target = exe_name.lower()
    mac = plat.is_macos()
    try:
        for proc in psutil.process_iter(["name"]):
            name = proc.info.get("name")
            if name and (mac_match(name, exe_name) if mac else name.lower() == target):
                return True
    except Exception:
        return None
    return False


def _ensure_com() -> bool:
    """CoInitialize один раз на процесс: pycaw дёргает COM, а вотчер живёт в
    отдельном потоке трея, где COM сам собой не инициализирован. Повторные
    вызовы наращивали бы счётчик, который никто не разматывает, — поэтому флаг,
    и взводится он только после успеха, чтобы разовый сбой не отключал сигнал
    навсегда.
    IMPORTANT: инициализация привязана к потоку; вызывать render_active
    только из потока вотчера."""
    global _com_ready
    if _com_ready:
        return True
    try:
        import comtypes

        comtypes.CoInitialize()
    except Exception:
        return False
    _com_ready = True
    return True


def render_active(exe_name: str, log=None) -> "bool | None":
    """Воспроизводит ли что-нибудь процесс с таким именем exe.

    None — если ответить нечем: pycaw не установлен или COM отказал. False —
    сессий нет или все неактивны (в том числе когда процесс не запущен).
    На macOS — по ответу помощника (CoreAudio: процесс играет звук)."""
    global _pycaw_warned
    if plat.is_macos():
        return mac_audio_busy(exe_name, _mac_users(), "output")
    try:
        from pycaw.pycaw import AudioUtilities
    except Exception as e:
        if log is not None and not _pycaw_warned:
            _pycaw_warned = True
            log(f"pycaw недоступен ({e!r}) — сигнал воспроизведения отключён, "
                f"решения принимаются только по микрофону")
        return None
    if not _ensure_com():
        return None
    try:
        sessions = AudioUtilities.GetAllSessions()
    except Exception:
        return None
    target = exe_name.lower()
    for session in sessions:
        process = getattr(session, "Process", None)
        if process is None:
            continue
        try:
            if process.name().lower() != target:
                continue
            if session.State == _AUDIO_SESSION_ACTIVE:
                return True
        except Exception:
            continue  # процесс умер между перечислением и опросом
    return False


class Signals:
    """Опрос сигналов с разной частотой и проверкой живости процесса.

    Держит последнее значение render между опросами: перечисление сессий
    дорогое и подтекающее (см. RENDER_PERIOD_S), а микрофон читается дёшево.

    Браузеры (`browsers`) — по своему правилу (см. docstring модуля).
    Подробности браузерного звонка — в `browser_call` ({"exe", "site",
    "title"} или None), а почему занятый браузером микрофон звонком (пока) не
    счёлся — в `browser_note` (для журнала)."""

    def __init__(self, exe_names, render_period: float = RENDER_PERIOD_S,
                 log=None, browsers=(), require_site: bool = False,
                 sites=(), min_mic_s: float = BROWSER_MIN_MIC_S) -> None:
        self.exe_names = list(exe_names)
        self.browsers = list(browsers)
        self.require_site = bool(require_site)
        self.sites = list(sites)
        self.min_mic_s = float(min_mic_s)
        # Начавшийся звонок в браузере: держится, пока этот браузер слушает
        # микрофон или что-то играет (см. _browser_continues).
        self._browser_live: "dict | None" = None
        self._mic_since: dict[str, float] = {}
        self._browser_render = None
        self._browser_render_at = None
        self.render_period = render_period
        self.log = log
        self._render = None
        self._render_at = None
        self.browser_call: "dict | None" = None
        self.browser_note: "str | None" = None
        # macOS: о запасном опросе уже сказано в журнале этого слежения.
        self._mac_noted = False

    def open(self) -> None:
        """Начать слежение за звонком. На macOS — поднять долгоживущего
        помощника (см. docstring модуля)."""
        if not plat.is_macos():
            return
        mac_watch_open(self.exe_names + self.browsers)
        self._mac_noted = False
        self._note_mac_fallback()

    def _note_mac_fallback(self) -> None:
        """Строка в журнал один раз за слежение: помощник не запустился или
        замолчал, сигналы — запасным опросом."""
        if self._mac_noted or mac_watch_alive():
            return
        self._mac_noted = True
        if self.log is not None:
            self.log(f"помощник слежения за звуком программ недоступен — спрашиваю "
                     f"не чаще раза в {MAC_POLL_S:g} с, пока открыта программа звонка")

    def close(self) -> None:
        """Кончить слежение: закрыть помощника на macOS и забыть всё о прошлом
        звонке — следующее слежение начнётся с чистого листа."""
        if plat.is_macos():
            mac_watch_close()
        self._browser_live = None
        self._mic_since = {}
        self._browser_render = None
        self._browser_render_at = None
        self._render = None
        self._render_at = None
        self.browser_call = None
        self.browser_note = None

    def read(self, now: float) -> "tuple[bool, bool | None, bool | None]":
        if plat.is_macos():
            self._note_mac_fallback()
        mic = None
        for name in self.exe_names:
            one = mic_busy(name)
            if one is not None:
                mic = bool(mic) or one
        if self._render_at is None or now - self._render_at >= self.render_period:
            self._render_at = now
            render = None
            for name in self.exe_names:
                one = render_active(name, log=self.log)
                if one is not None:
                    render = bool(render) or one
            self._render = render
        render = self._render
        call = bool(mic) or bool(render)
        if call and not self._any_running():
            # метки реестра переживают процесс: без этой проверки убитый
            # мид-звонком клиент означал бы «в звонке» до скончания века
            call = False
        self.browser_note = None
        self.browser_call = self._browser(now) if self.browsers else None
        if self.browser_call is not None:
            return True, True, render
        return call, mic, render

    def _browser(self, now: float) -> "dict | None":
        """Звонок в браузере. Начавшийся — продолжается по `_browser_continues`.
        Новый: микрофон занят не меньше `min_mic_s` подряд, процесс жив и (в
        строгом режиме) в заголовке его окна есть сайт звонка. Окна
        перечисляются только здесь — пока браузер держит микрофон, а звонка
        ещё нет."""
        live = self._browser_live
        if live is not None:
            if self._browser_continues(live["exe"], now):
                return live
            self._browser_live = None
            self._mic_since.pop(live["exe"], None)
        for name in self.browsers:
            if not mic_busy(name):
                self._mic_since.pop(name, None)
                continue
            pids = browser_pids(name)
            if pids is not None and not pids:
                self._mic_since.pop(name, None)
                continue  # метка в реестре от закрытого браузера
            since = self._mic_since.setdefault(name, now)
            if now - since < self.min_mic_s:
                self.browser_note = (f"{name}: микрофон занят — звонок, если продержится "
                                     f"{self.min_mic_s:g} с")
                continue
            site = title = None
            for window in window_titles(pids) if pids else []:
                found = match_site(window, self.sites)
                if found:
                    site, title = site_label(found), call_title(window, found)
                    break
            if site is None and self.require_site:
                self.browser_note = (
                    f"{name}: микрофон занят, сайта звонка в заголовках окон нет")
                continue
            self._browser_live = {"exe": name, "site": site, "title": title}
            self._browser_render = None
            self._browser_render_at = None
            return self._browser_live
        return None

    def _browser_continues(self, name: str, now: float) -> bool:
        """Идёт ли начавшийся звонок в браузере: процесс жив, и браузер держит
        микрофон или что-то воспроизводит (веб-клиент на мьюте может
        микрофон отпустить). Сайт в заголовке уже не нужен. Воспроизведение —
        с той же редкой частотой, что у программ (RENDER_PERIOD_S)."""
        pids = browser_pids(name)
        if pids is not None and not pids:
            return False
        if mic_busy(name):
            return True
        if self._browser_render_at is None or now - self._browser_render_at >= self.render_period:
            self._browser_render_at = now
            self._browser_render = render_active(name, log=self.log)
        return bool(self._browser_render)

    def _any_running(self) -> bool:
        for name in self.exe_names:
            running = process_running(name, log=self.log)
            if running is None:
                return True  # psutil нет — не мешаем детекту
            if running:
                return True
        return False


# --- браузеры: процессы, окна, сайт звонка ----------------------------------

# Имя браузера в конце заголовка окна: «Вкладка - Google Chrome». У Edge перед
# ним бывает профиль («- Профиль 1 - Microsoft Edge», с невидимым пробелом в
# имени) — его убирает _PROFILE_TAIL следом.
_BROWSER_TAIL = re.compile(
    r"\s+[-–—]\s+(?:google chrome|chromium|mozilla firefox|firefox|"
    r"microsoft\s*edge|яндекс[ .]?браузер|yandex(?: browser)?|"
    r"opera(?: gx)?|brave|vivaldi)\s*$",
    re.IGNORECASE,
)
_PROFILE_TAIL = re.compile(
    r"\s+[-–—]\s+(?:(?:профиль|profile)\s*\d*|личный|рабочий|personal|work)\s*$",
    re.IGNORECASE,
)
_SEPARATORS = " \t-–—|·:•"
# Управляющие и невидимые символы (у Edge в имени — пробел нулевой ширины).
_CONTROL = re.compile(
    "[\x00-\x1f\x7f\u200b-\u200f\u2028-\u202e\u2060-\u2064\ufeff]")


def browser_pids(exe_name: str) -> "set[int] | None":
    """Процессы браузера с таким именем exe. None — psutil недоступен."""
    try:
        import psutil
    except Exception:
        return None
    target = exe_name.lower()
    mac = plat.is_macos()
    found: set[int] = set()
    try:
        for proc in psutil.process_iter(["name"]):
            name = proc.info.get("name")
            if name and (mac_match(name, exe_name) if mac else name.lower() == target):
                found.add(proc.pid)
    except Exception:
        return None
    return found


_USER32 = None


def _user32():
    """user32 со своими argtypes/restype: отдельный WinDLL, а не общий
    `ctypes.windll.user32` — объявления не должны менять поведение чужого кода
    (comtypes, pycaw) в том же процессе. Нет — None."""
    global _USER32
    if _USER32 is None:
        try:
            import ctypes
            from ctypes import wintypes

            u = ctypes.WinDLL("user32", use_last_error=True)
            proc_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
            u.EnumWindows.argtypes = [proc_type, wintypes.LPARAM]
            u.EnumWindows.restype = wintypes.BOOL
            u.IsWindowVisible.argtypes = [wintypes.HWND]
            u.IsWindowVisible.restype = wintypes.BOOL
            u.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
            u.GetWindowThreadProcessId.restype = wintypes.DWORD
            u.GetWindowTextLengthW.argtypes = [wintypes.HWND]
            u.GetWindowTextLengthW.restype = ctypes.c_int
            u.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
            u.GetWindowTextW.restype = ctypes.c_int
            u.GetForegroundWindow.argtypes = []
            u.GetForegroundWindow.restype = wintypes.HWND
            _USER32 = (u, proc_type)
        except Exception:
            _USER32 = False
    return _USER32 or None


def window_titles(pids) -> "list[str]":
    """Заголовки видимых окон верхнего уровня, принадлежащих процессам `pids`,
    от самого свежего к старым: сначала окно на переднем плане, затем в
    Z-порядке (его EnumWindows и отдаёт). Чьё окно — того процесса, что
    держит микрофон, узнать нельзя: у Chromium микрофон слушает служебный
    процесс без окон. Поэтому берётся окно, с которым человек работал
    последним, — звонок обычно там.

    EnumWindows через ctypes: без новых зависимостей и дёшево (~мс). Сбой —
    пустой список: сайт тогда не определён."""
    loaded = _user32()
    if loaded is None:
        return []
    import ctypes
    from ctypes import wintypes

    user32, proc_type = loaded
    wanted = set(pids)
    found: list[tuple[int, str]] = []

    def visit(hwnd, _param):
        try:
            if not user32.IsWindowVisible(hwnd):
                return True
            pid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if pid.value not in wanted:
                return True
            length = user32.GetWindowTextLengthW(hwnd)
            if length <= 0:
                return True
            buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buf, length + 1)
            if buf.value:
                found.append((hwnd or 0, buf.value))
        except Exception:
            pass
        return True

    try:
        user32.EnumWindows(proc_type(visit), 0)
        front = user32.GetForegroundWindow() or 0
    except Exception:
        return []
    found.sort(key=lambda item: item[0] != front)  # стабильно: остальное — в Z-порядке
    return [title for _, title in found]


def match_site(title: str, sites) -> "str | None":
    """Сайт звонка, упомянутый в заголовке (без учёта регистра). Подходят
    несколько — самый длинный: «Яндекс Телемост» точнее, чем «Телемост»."""
    low = title.lower()
    best = None
    for site in sites:
        site = str(site).strip()
        if site and site.lower() in low and (best is None or len(site) > len(best)):
            best = site
    return best


def site_label(site: str) -> str:
    """Сайт для названия записи: «Meet –» (так Google Meet подписывает
    вкладку) → «Meet»."""
    return site.strip(_SEPARATORS) or site.strip()


def short(text: str, limit: int) -> str:
    """Не длиннее `limit` символов; обрезанное кончается многоточием."""
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def call_title(window: str, site: str) -> str:
    """Начальное название записи из заголовка окна браузера:
    «<сайт> — <остаток заголовка>», без имени браузера и профиля, без
    управляющих символов, не длиннее CALL_TITLE_MAX."""
    text = " ".join(_CONTROL.sub(" ", window).split())
    text = _BROWSER_TAIL.sub("", text)
    text = _PROFILE_TAIL.sub("", text)
    needle = site.strip()
    at = text.lower().find(needle.lower())
    rest = f"{text[:at]} {text[at + len(needle):]}" if at >= 0 else text
    rest = " ".join(rest.split()).strip(_SEPARATORS)
    label = site_label(site)
    title = f"{label} — {rest}" if rest and rest.lower() != label.lower() else label
    return short(title, CALL_TITLE_MAX)


class Watcher:
    """Стейт-машина «звонок → запись» с грейсом на выходе.

    Грейс — не пауза перед решением, а продолжение записи: пока он тикает,
    запись идёт. Вернулся в комнату (сеть моргнула, перезашёл починить звук) —
    таймер сброшен, файл остаётся цельным. Не вернулся — стоп, и в хвосте
    лишние минуты фона, которые VAD в транскрипт всё равно не пустит."""

    IDLE = "idle"
    RECORDING = "recording"
    GRACE = "grace"
    SUPPRESSED = "suppressed"

    def __init__(self, grace_seconds: float = GRACE_S) -> None:
        self.grace_seconds = grace_seconds
        self.state = self.IDLE
        self.grace_until = 0.0

    def poll(self, call: bool, now: float) -> str:
        if self.state == self.IDLE:
            if call:
                self.state = self.RECORDING
                return START
            return NONE
        if self.state == self.RECORDING:
            if not call:
                self.state = self.GRACE
                self.grace_until = now + self.grace_seconds
            return NONE
        if self.state == self.SUPPRESSED:
            if not call:  # звонок кончился — со следующего начинаем как обычно
                self.state = self.IDLE
            return NONE
        if call:  # GRACE: вернулся — грейс сброшен, запись не прерывалась
            self.state = self.RECORDING
            return NONE
        if now >= self.grace_until:
            self.state = self.IDLE
            return STOP
        return NONE

    def suppress(self) -> None:
        """Человек сам остановил или отменил запись посреди звонка.

        Возвращать машину в IDLE здесь нельзя: звонок-то продолжается, и на
        следующем такте она немедленно выдала бы START — кнопка «Остановить»
        не работала бы вовсе, а «Отменить (удалить)» удаляла бы папку, после
        чего запись начиналась заново. Поэтому до конца этого звонка не
        стартуем, а со следующего работаем как обычно."""
        self.state = self.SUPPRESSED
        self.grace_until = 0.0

    def release(self) -> None:
        """Запись не пошла не по решению человека — например, не стартовала
        из-за занятого устройства. Машина возвращается в IDLE, чтобы попытку
        можно было повторить: иначе встреча не записалась бы вовсе, а звонок
        может идти ещё два часа. Темп повторов ограничивает вызывающий."""
        self.state = self.IDLE
        self.grace_until = 0.0


class WatchLog:
    """Журнал детектора — `%LOCALAPPDATA%/meet/watch.log`.

    Пишется, пока резидент следит за звонком (включена автозапись или идёт
    автоматическая запись): по нему видно, как ведут себя сигналы на живых
    встречах (отпускает ли клиент микрофон на мьюте, переживает ли
    реконнект). Без автозаписи сигналов и пульса детектора в нём нет.
    Ошибки журнала глотаются — он не должен мешать записи."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._writes = 0
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
        self._rotate()

    def __call__(self, msg: str) -> None:
        try:
            with open(self.path, "a", encoding="utf-8") as f:
                f.write(f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {msg}\n")
        except OSError:
            return
        # резидент живёт месяцами и при старте ротацию проходит один раз —
        # без проверки на ходу журнал рос бы без предела
        self._writes += 1
        if self._writes >= LOG_CHECK_EVERY:
            self._writes = 0
            self._rotate()

    def _rotate(self) -> None:
        try:
            if not self.path.exists():
                return
            if self.path.stat().st_size <= LOG_MAX_BYTES:
                return
            backup = self.path.with_suffix(self.path.suffix + ".old")
            backup.unlink(missing_ok=True)
            self.path.rename(backup)
        except OSError:
            pass


def default_log_path() -> Path:
    """Журнал решений дежурного рядом с остальным состоянием.

    Через paths.data_dir(), а не напрямую по LOCALAPPDATA: иначе журнал остаётся
    единственным файлом, который не слушается MEET_DATA_DIR, и портативный режим
    (как и изолированный прогон) пишет его в чужое место. В обычном запуске путь
    тот же, что был."""
    from meet import paths

    return paths.data_dir() / "watch.log"


def describe(signal: "bool | None") -> str:
    return {True: "да", False: "нет", None: "?"}[signal]
