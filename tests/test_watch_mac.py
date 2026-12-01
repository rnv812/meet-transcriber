"""Детектор звонка на macOS: тот же интерфейс (`Signals`, `mic_busy`,
`render_active`), сигналы — от долгоживущего помощника
`meet-audiotap --watch-mic-users`, который печатает строку на каждую смену
состава программ со звуком; без него — редкий разовый `--mic-users`.

Имена программ в настройках — exe Windows; на macOS они переводятся в имена
процессов. Ответ помощника — фикстура tests/fixtures/mac/mic_users.json."""

import io
import json
import queue
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from meet import audiotap, watch

FIXTURES = Path(__file__).parent / "fixtures" / "mac"
MIC_USERS_LINE = (FIXTURES / "mic_users.json").read_text(encoding="utf-8").strip()


class _LineFeed:
    """stdout помощника: строки по одной, пока его не закроют."""

    def __init__(self, ended: bool = False) -> None:
        self.lines: "queue.Queue[bytes]" = queue.Queue()
        if ended:
            self.end()

    def push(self, obj) -> None:
        text = obj if isinstance(obj, str) else json.dumps(obj, ensure_ascii=False)
        self.lines.put((text + "\n").encode("utf-8"))

    def end(self) -> None:
        self.lines.put(b"")

    def readline(self) -> bytes:
        try:
            return self.lines.get(timeout=30.0)
        except queue.Empty:
            return b""


class _HelperProc:
    def __init__(self, feed: _LineFeed) -> None:
        self.stdout = feed
        self.stdin = io.BytesIO()
        self.waited = False

    def wait(self, timeout=None):
        self.waited = True
        self.stdout.end()
        return 0

    def kill(self):
        self.stdout.end()


@pytest.fixture(autouse=True)
def _no_watch_left(monkeypatch):
    """Каждый тест — без помощника и запасного ответа от прошлого."""
    monkeypatch.setattr(watch, "_mac_watch", None)
    monkeypatch.setattr(watch, "_mac_programs", ())
    monkeypatch.setattr(watch, "_mac_users_cache", None)
    yield
    watch.mac_watch_close()


@pytest.fixture
def mac(monkeypatch, tmp_path):
    """macOS с помощником: `feed` — его stdout (первая строка — фикстура),
    `popens` — запуски долгоживущего режима, `calls` — разовые `--mic-users`."""
    monkeypatch.setattr(sys, "platform", "darwin")
    helper = tmp_path / "meet-audiotap"
    helper.write_bytes(b"")
    monkeypatch.setenv(audiotap.ENV_OVERRIDE, str(helper))
    feeds: list = []
    popens: list = []
    procs: list = []

    def popen(argv, **kwargs):
        popens.append(argv)
        feed = _LineFeed()
        feed.push(MIC_USERS_LINE)
        feeds.append(feed)
        procs.append(_HelperProc(feed))
        return procs[-1]

    monkeypatch.setattr(watch, "_users_popen", popen)
    users = audiotap.parse_mic_users(MIC_USERS_LINE)
    calls = []

    def fake_mic_users():
        calls.append(1)
        return users

    monkeypatch.setattr(audiotap, "mic_users", fake_mic_users)
    return SimpleNamespace(calls=calls, users=users, popens=popens, procs=procs,
                           feed=lambda: feeds[-1], helper=str(helper))


def _wait_for(check, timeout: float = 2.0) -> None:
    deadline = time.monotonic() + timeout
    while not check():
        if time.monotonic() > deadline:
            raise AssertionError("не дождался")
        time.sleep(0.01)


def _line(*processes, supported: bool = True) -> dict:
    return {"meet_audiotap": 1, "supported": supported, "processes": list(processes)}


def _proc(pid: int, name: str, input: bool = False, output: bool = False) -> dict:
    return {"pid": pid, "name": name, "bundle": "", "input": input, "output": output}


def test_windows_exe_names_map_to_mac_processes():
    assert watch.mac_names("Zoom.exe") == ("zoom.us",)
    assert "MSTeams" in watch.mac_names("ms-teams.exe")
    assert watch.mac_names("Telegram.exe") == ("Telegram",)
    assert watch.mac_names("") == ()
    assert watch.mac_match("zoom.us", "Zoom.exe")
    assert watch.mac_match("Google Chrome Helper (Renderer)", "chrome.exe")
    assert watch.mac_match("Google Chrome", "chrome.exe")
    assert not watch.mac_match("Google Chromecast", "chrome.exe")
    assert not watch.mac_match("", "chrome.exe")
    # Приложение Телемоста — не Яндекс Браузер, хотя оба начинаются с «Yandex».
    assert watch.mac_match("Yandex", "browser.exe")
    assert watch.mac_match("Yandex Helper (Renderer)", "browser.exe")
    assert not watch.mac_match("Yandex Telemost", "browser.exe")
    assert watch.mac_match("Yandex Telemost", "YandexTelemost.exe")


def test_mic_and_playback_come_from_the_helper(mac):
    watch.mac_watch_open(["Zoom.exe", "chrome.exe", "Teams.exe"])
    assert mac.popens == [[mac.helper, "--watch-mic-users"]]
    assert watch.mic_busy("Zoom.exe") is True
    assert watch.render_active("Zoom.exe") is True
    assert watch.mic_busy("chrome.exe") is False  # Chrome только играет звук
    assert watch.render_active("chrome.exe") is True
    assert watch.mic_busy("Teams.exe") is False
    # Ответ — последняя строка долгоживущего помощника, разовых запусков нет.
    assert mac.calls == []


def test_one_helper_process_for_the_whole_watch(mac, monkeypatch):
    """Автозапись включена, звонка нет, Meet в фоне: сколько бы детектор ни
    опрашивал, процесс помощника один."""
    monkeypatch.setattr(watch, "process_running", lambda name, log=None: True)
    signals = watch.Signals(["Zoom.exe", "Teams.exe"], render_period=0.0)
    signals.open()
    for step in range(100):
        signals.read(step * 2.0)
    assert len(mac.popens) == 1
    assert mac.calls == []


def test_new_helper_line_changes_the_answer_without_a_new_process(mac):
    watch.mac_watch_open(["Zoom.exe"])
    mac.feed().push(_line(_proc(501, "zoom.us")))
    _wait_for(lambda: watch.mic_busy("Zoom.exe") is False)
    mac.feed().push(_line(_proc(501, "zoom.us", input=True, output=True)))
    _wait_for(lambda: watch.mic_busy("Zoom.exe") is True)
    assert len(mac.popens) == 1 and mac.calls == []


def test_helper_noise_does_not_erase_the_answer(mac):
    watch.mac_watch_open(["Zoom.exe"])
    mac.feed().push("шум в stdout")
    mac.feed().push(_line(_proc(501, "zoom.us"), _proc(9, "Telegram", input=True)))
    _wait_for(lambda: watch.mic_busy("Telegram") is True)
    assert watch.mic_busy("Zoom.exe") is False


def test_browser_holds_the_mic_15_seconds_before_it_is_a_call(mac, monkeypatch):
    """Голосовой поиск в браузере держит микрофон секунды — записи нет; звонок
    держит дольше BROWSER_MIN_MIC_S."""
    monkeypatch.setattr(watch, "browser_pids", lambda name: {777})
    monkeypatch.setattr(watch, "window_titles", lambda pids: [])
    signals = watch.Signals([], browsers=["chrome.exe"])
    signals.open()
    mac.feed().push(_line(_proc(777, "Google Chrome Helper", input=True, output=True)))
    _wait_for(lambda: watch.mic_busy("chrome.exe") is True)
    assert signals.read(100.0)[0] is False
    assert signals.read(105.0)[0] is False
    mac.feed().push(_line(_proc(777, "Google Chrome Helper", output=True)))
    _wait_for(lambda: watch.mic_busy("chrome.exe") is False)
    assert signals.read(106.0)[0] is False  # 5 с микрофона — не звонок
    mac.feed().push(_line(_proc(777, "Google Chrome Helper", input=True, output=True)))
    _wait_for(lambda: watch.mic_busy("chrome.exe") is True)
    assert signals.read(200.0)[0] is False
    assert signals.read(216.0)[0] is True  # 16 с — звонок
    assert signals.browser_call["exe"] == "chrome.exe"
    assert len(mac.popens) == 1


def test_helper_gone_means_sparse_polling_while_a_call_program_runs(mac, monkeypatch):
    """Помощник закрыл stdout (упал, прежний помощник режима не знает): сразу
    разовый `--mic-users`, не чаще раза в MAC_POLL_S и только пока запущена
    программа из списка. Следующий вход в слежение снова запускает помощника."""
    running = {"Zoom.exe": True}
    monkeypatch.setattr(watch, "process_running",
                        lambda name, log=None: running.get(name, False))
    signals = watch.Signals(["Zoom.exe"], browsers=["chrome.exe"])
    signals.open()
    mac.feed().end()
    _wait_for(lambda: watch._mac_watch.done)
    assert watch._mac_users(now=100.0) == mac.users
    assert len(mac.calls) == 1
    watch._mac_users(now=105.0)
    watch._mac_users(now=100.0 + watch.MAC_POLL_S - 0.1)
    assert len(mac.calls) == 1
    watch._mac_users(now=100.0 + watch.MAC_POLL_S + 0.1)
    assert len(mac.calls) == 2
    running["Zoom.exe"] = False  # программы звонка нет — и спрашивать незачем
    assert watch._mac_users(now=200.0) == []
    assert len(mac.calls) == 2
    assert len(mac.popens) == 1  # до следующего входа в слежение — без новых попыток
    signals.close()
    signals.open()
    assert len(mac.popens) == 2


def test_no_helper_at_all_polls_sparsely_too(mac, monkeypatch, tmp_path):
    monkeypatch.setenv(audiotap.ENV_OVERRIDE, str(tmp_path / "нет"))
    monkeypatch.setattr(watch, "process_running", lambda name, log=None: True)
    watch.mac_watch_open(["Zoom.exe"])
    assert mac.popens == []
    assert watch._mac_users(now=1.0) == mac.users
    assert watch._mac_users(now=2.0) == mac.users
    assert len(mac.calls) == 1


def test_unsupported_helper_means_unknown_not_false(mac):
    """`supported: false` (macOS 13, CoreAudio не ответил): ответить нечем,
    решение — по остальным сигналам, как раньше."""
    watch.mac_watch_open(["Zoom.exe"])
    mac.feed().push(_line(supported=False))
    _wait_for(lambda: watch.mic_busy("Zoom.exe") is None)
    assert watch.render_active("Zoom.exe") is None
    assert mac.calls == []


def test_no_helper_answer_means_unknown_not_false(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setenv(audiotap.ENV_OVERRIDE, str(tmp_path / "нет"))
    monkeypatch.setattr(watch, "process_running", lambda name, log=None: True)
    monkeypatch.setattr(audiotap, "mic_users", lambda: None)  # macOS 13, нет помощника
    watch.mac_watch_open(["Zoom.exe"])
    assert watch.mic_busy("Zoom.exe") is None
    assert watch.render_active("Zoom.exe") is None


def test_leaving_the_watch_closes_the_helper_and_waits_for_it(mac):
    signals = watch.Signals(["Zoom.exe"])
    signals.open()
    signals.open()  # повторный вход — тот же помощник
    assert len(mac.popens) == 1
    proc = mac.procs[-1]
    signals.close()
    assert proc.stdin.closed  # помощник выходит по концу stdin
    assert proc.waited
    assert watch._mac_watch is None


def test_signals_merge_on_mac(mac, monkeypatch):
    """Тот же Signals, что на Windows: звонок — микрофон или звук программы,
    пока процесс жив."""
    monkeypatch.setattr(watch, "process_running", lambda name, log=None: name == "Zoom.exe")
    signals = watch.Signals(["Zoom.exe", "Teams.exe"], render_period=0.0)
    signals.open()
    assert signals.read(1.0) == (True, True, True)
    monkeypatch.setattr(watch, "process_running", lambda name, log=None: False)
    assert signals.read(2.0)[0] is False  # метка пережила процесс — не звонок


def test_browser_call_needs_the_mic_on_mac(mac, monkeypatch):
    """Chrome только играет звук (видео) — не звонок; браузерный звонок
    начинает только микрофон, как на Windows."""
    monkeypatch.setattr(watch, "browser_pids", lambda name: {777})
    signals = watch.Signals([], browsers=["chrome.exe"], min_mic_s=0.0)
    signals.open()
    call, mic, _ = signals.read(1.0)
    assert call is False and signals.browser_call is None


def test_process_names_on_mac_use_the_mapping(monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")

    class Proc:
        def __init__(self, pid, name):
            self.pid, self.info = pid, {"name": name}

    fake = SimpleNamespace(process_iter=lambda attrs: [Proc(1, "zoom.us"),
                                                       Proc(2, "Google Chrome Helper")])
    monkeypatch.setitem(sys.modules, "psutil", fake)
    assert watch.process_running("Zoom.exe") is True
    assert watch.process_running("Teams.exe") is False
    assert watch.browser_pids("chrome.exe") == {2}


def test_window_titles_are_empty_on_mac(monkeypatch):
    """Заголовков окон на macOS нет (нужен доступ к записи экрана другим
    путём) — сайт звонка не определяется, сбоя нет."""
    monkeypatch.setattr(watch, "_USER32", False)
    assert watch.window_titles({1, 2}) == []


def test_native_mac_names_match_case_insensitively(monkeypatch):
    """Имена процессов macOS из настроек (без .exe) сверяются без учёта
    регистра и с «… Helper»."""
    monkeypatch.setattr(sys, "platform", "darwin")
    assert watch.mac_names("zoom.us") == ("zoom.us",)
    assert watch.mac_match("zoom.us", "zoom.us")
    assert watch.mac_match("ZOOM.US", "zoom.us")
    assert watch.mac_match("Microsoft Teams", "microsoft teams")
    assert watch.mac_match("MSTeams", "MSTeams")
    assert watch.mac_match("Slack Helper (Renderer)", "Slack")
    assert watch.mac_match("Discord", "discord")
    assert not watch.mac_match("Slackbot", "Slack")
    # имя с «Yandex …» длиннее браузера и принадлежит Телемосту
    assert watch.mac_match("Yandex Telemost", "Yandex Telemost")
    assert not watch.mac_match("Yandex Telemost", "Yandex")


def test_process_running_native_name_on_macos(monkeypatch):
    class _P:
        def __init__(self, name):
            self.info = {"name": name}

    import psutil
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(psutil, "process_iter", lambda attrs=None: [_P("zoom.us"), _P("Finder")])
    assert watch.process_running("zoom.us") is True
    assert watch.process_running("ZOOM.US") is True
    assert watch.process_running("Telegram") is False
