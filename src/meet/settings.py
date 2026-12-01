"""Настройки meet: одна схема, один файл, миграции.

Файл — тот же `%LOCALAPPDATA%/meet/config.json`, который до этого модуля правился
блокнотом. Что изменилось: у него появилась схема с версией, значения приводятся
к типам в одном месте (а не по месту чтения), и появился путь для UI настроек —
`patch()`.

Три правила, из которых сделан этот модуль:

* **Загрузка никогда не пишет на диск.** Резидентный трей читает файл на ходу, а
  ручные правки не должны исчезать из-за того, что их кто-то прочитал. Миграция
  старого формата происходит в памяти. Единственное исключение — токен HF:
  найденный в файле, он переносится в диспетчер учётных данных и стирается.
* **Запись сохраняет неизвестные ключи.** В файле может лежать то, чего этот код
  ещё не знает (правка руками, настройка из будущей версии) — `save()` сливает
  свои значения в прочитанный словарь, а не заменяет его.
* **Мусор в файле не роняет процесс.** Трей запускается из автозагрузки под
  pythonw: исключение здесь означало бы резидента без иконки и без журнала.
  Поэтому любое непонятное значение молча заменяется дефолтом.

Старый формат (без `version`, с `post_record_hook` и `auto_record` на верхнем
уровне) читается как v0 и мигрируется на лету.
"""

import json
import os
import re
import sys
import threading
from dataclasses import dataclass, field, replace
from pathlib import Path

from meet import paths
from meet.asr import CPU_MODEL_NAME as DEFAULT_CPU_WHISPER_MODEL
from meet.asr import DEVICES as ASR_DEVICES
from meet.asr import MODEL_NAME as DEFAULT_WHISPER_MODEL
from meet.gigaam_asr import MODEL_NAME as LEGACY_GIGAAM_MODEL
from meet.gigaam_asr import MODELS as GIGAAM_MODELS
from meet.gigaam_asr import MULTILINGUAL_MODEL
from meet.llm.base import DEFAULT_CLAUDE_MODEL

# Порог узнавания голоса по умолчанию — тот же, что meet.voices.THRESHOLD
# (там калибровка); здесь копия, чтобы настройки не тянули numpy.
VOICE_THRESHOLD = 0.75
VOICE_THRESHOLD_RANGE = (0.5, 0.95)

SCHEMA_VERSION = 2

# Дефолты автозаписи продублированы здесь, а не взяты из meet.watch: watch.py
# импортирует winreg, то есть существует только на Windows, а настройки должны
# читаться где угодно (тесты, будущий mac/Linux). За расхождением следит
# test_settings.py — он сверяет эти числа с константами watch.
# Сколько ждать повторного подключения, прежде чем остановить автозапись
# (`auto_record.grace_minutes`, 1–60 мин). Прежний `grace_seconds` (180 с) не
# читается: 10 минут действуют и для старых конфигов — перезаход в звонок после
# сбоя сети или смены устройства занимает дольше трёх минут.
DEFAULT_GRACE_MIN = 10.0
GRACE_MIN_RANGE = (1.0, 60.0)
DEFAULT_POLL_S = 2.0
# Короче этого звонок считается ложной тревогой (звук уведомления, отклонённый
# вызов): папка остаётся, но пост-хук на неё не зовут.
DEFAULT_MIN_CALL_S = 120.0

# Клиенты конференций, за которыми детектор следит по умолчанию: набор
# распространённых клиентов для нового пользователя (exe — как у пресетов окна,
# app/src/features/settings/CallPrograms.tsx). Сохранённый список пользователя
# эти умолчания не трогают.
#
# IMPORTANT: только те приложения, у которых активная звуковая сессия почти
# всегда означает разговор. Мессенджеры (Slack, Discord, Telegram) сюда
# сознательно не входят: они постоянно проигрывают звуки уведомлений, а признак
# «что-то воспроизводится» читается детектором как звонок — автозапись включалась
# бы на каждый бип. Добавить их можно руками, зная эту цену.
DEFAULT_PROCESSES = (
    "Zoom.exe",
    "ms-teams.exe",
    "Teams.exe",
    "YandexTelemost.exe",
    "Telemost.exe",
    "Dion.exe",
)
# macOS: имена процессов, как их отдаёт система (без `.exe`, регистр не важен).
# «zoom.us» — процесс Zoom (подтверждено); новый Teams — «MSTeams», классический
# — «Microsoft Teams»; имена Телемоста и Dion на macOS НЕ подтверждены —
# детектор сверяет и «… Helper» этих имён.
DEFAULT_PROCESSES_MAC = (
    "zoom.us",
    "MSTeams",
    "Microsoft Teams",
    "Yandex Telemost",
    "Telemost",
    "Dion",
)


def default_processes() -> list[str]:
    """Умолчание программ звонков для текущей ОС (платформа читается при каждом
    вызове — тесты подменяют `sys.platform`)."""
    return list(DEFAULT_PROCESSES_MAC if sys.platform == "darwin" else DEFAULT_PROCESSES)


# Прежние умолчания — для миграции: старый конфиг без списка программ жил на
# них, у него они и остаются (см. migrate).
HISTORIC_PROCESSES = (
    "Dion.exe",
    "Teams.exe",
    "ms-teams.exe",
    "Zoom.exe",
    "Webex.exe",
)

# Сайты звонков: подстрока заголовка окна браузера (без учёта регистра). По
# ним берётся начальное название записи, а в строгом режиме
# (`browser_require_site`) — решается, звонок ли это вообще. «Meet –» — так
# Google Meet подписывает вкладку («Meet – abc-defg-hij»).
DEFAULT_CALL_SITES = (
    "Google Meet",
    "Meet –",
    "Телемост",
    "Zoom",
    "Microsoft Teams",
    "Jitsi",
    "VK Звонки",
    "Контур.Толк",
    "Dion",
    "Webex",
    "Discord",
    "Яндекс Телемост",
)

# Текст, который пост-хук передаёт запускаемой команде. Плейсхолдеры: {folder},
# {project}, {date}, {prompt} — см. Hooks.
DEFAULT_HOOK_PROMPT = (
    "Завершилась запись встречи, папка: {folder}. Предложи её транскрибировать."
)

# Как выглядел пост-хук до того, как стал настройкой: окно Windows Terminal с
# Claude Code. Нужно для миграции — у кого он был включён, у того и останется.
HISTORIC_HOOK_COMMAND = (
    "wt",
    "-d",
    "{project}",
    "powershell",
    "-NoExit",
    "-Command",
    "claude --permission-mode auto '{prompt}'",
)
HISTORIC_HOOK_PROMPT = (
    "Завершилась запись встречи, папка: {folder}. Предложи её транскрибировать."
)
HISTORIC_RECURRING_PROMPT = (
    " Время похоже на слот регулярной встречи — сверься с календарём "
    "(scripts/calendar_lookup.ps1) и, если это она, учти это в итогах; "
    "другую встречу в этом слоте веди как обычно."
)
HISTORIC_RECURRING_WINDOW = ("11:00", "12:00")

# Движок распознавания (`asr.backend` — на видеокарте, `asr.cpu_backend` — на
# процессоре). "whisper.cpp" — задел NPU-плана, не реализован: читается как
# Whisper. "whisper" — синоним "faster-whisper" (так короче писать руками).
ASR_BACKENDS = ("faster-whisper", "whisper.cpp", "gigaam")
WHISPER = "faster-whisper"
GIGAAM = "gigaam"
ASR_BACKEND_ALIASES = {"whisper": WHISPER}
LLM_PROVIDERS = ("auto", "claude-code", "codex", "opencode", "agy", "openai-compatible")
# Настоящие провайдеры (без «Авто») — в каноническом порядке окна настроек.
# Тот же список, что `meet.llm.PROVIDERS` (сверяет тест): пакет llm сюда не
# импортируется — он сам читает настройки.
LLM_CONCRETE = LLM_PROVIDERS[1:]
# Кандидаты «Авто» по порядку (`meet.llm.AUTO_PROVIDERS`): OpenCode и Antigravity CLI — только
# явным выбором.
LLM_AUTO_ORDER = ("claude-code", "codex", "openai-compatible")
# Провайдер для конфига без явного выбора у уже работавшего пользователя: до
# появления "auto" ассистент ходил через Claude Code, и это не должно меняться.
LEGACY_LLM_PROVIDER = "claude-code"
# Подпапка заметок по умолчанию (для нового пользователя).
DEFAULT_NOTES_SUBDIR = "Встречи"
# Выгрузка встреч в базу знаний: папка на встречу и имена файлов в ней.
# Подстановки — {date} {time} {year} {month} {day} {title} (см. meet.kb_export).
DEFAULT_FOLDER_TEMPLATE = "{date} - {title}"
DEFAULT_TRANSCRIPT_NAME = "Транскрипт.md"
DEFAULT_SUMMARY_NAME = "Итоги.md"
# Локальная модель по умолчанию адресуется как OpenAI-совместимый эндпоинт:
# так работают и LM Studio (1234), и Ollama (11434) — своего рантайма не нужно.
DEFAULT_LOCAL_BASE_URL = "http://127.0.0.1:1234/v1"
# Уровни уведомлений оболочки: всё; только важное (автозапись началась, ошибка
# расшифровки, сервис записи не запускается); ничего.
NOTIFICATION_LEVELS = ("all", "important", "off")
# macOS: источник системного звука (`recording.mac_capture`), как
# `audiotap.SOURCES`: ScreenCaptureKit или Core Audio process tap.
MAC_CAPTURES = ("screencapturekit", "process_tap")
# Оформление окна (0.4, Atlas Aurora): тема, палитра сияния, его вид.
UI_THEMES = ("system", "dark", "light")
AURORA_PALETTES = ("violet", "green", "blue", "red", "amber")
AURORA_STYLES = ("glow", "waves")
# До 0.4 окно было только тёмным: обновившийся остаётся на тёмной теме, пока
# сам не сменит её в «Оформлении».
LEGACY_THEME = "dark"
# Живые подсказки (`assist`): активность и уровень модели для тиков.
ASSIST_ACTIVITIES = ("calm", "active", "summary")
# Папки базы знаний, которых ассистент не касается (`assist.kb_exclude`):
# пути относительно базы, «/» в конце необязателен.
KB_EXCLUDE_DEFAULT = ("Личное/", ".trash/")
HINTS_MODELS = ("agent", "fast")
# «Как часто писать» агента-участника (0.3.6): реже / обычно / чаще.
ASSIST_FREQUENCIES = ("less", "normal", "more")
# Как действует ассистент по просьбе (0.4, `assist.agent_mode`): сам, как
# автомод Claude Code (`auto`), или спрашивает каждое действие (`confirm`, 0.3.7).
AGENT_MODES = ("auto", "confirm")
# «Как часто писать»: ключ настроек → подпись, которую видят агент и окно
# (`participant_prompts.FREQUENCIES`). Обратное — `frequency_key`.
FREQUENCY_LABELS = {"less": "реже", "normal": "обычно", "more": "чаще"}


def frequency_key(value) -> str | None:
    """Ключ `assist.frequency` по ключу (`more`) или подписи («чаще»), без
    учёта регистра и пробелов по краям; иное — None."""
    if not isinstance(value, str):
        return None
    text = value.strip().lower()
    if text in FREQUENCY_LABELS:
        return text
    return next((key for key, label in FREQUENCY_LABELS.items() if label == text), None)


# Профиль сессии ассистента (0.3.7): «Рабочая встреча» — база знаний, прошлые
# встречи, подсказки по делу; «Личный» — созвон, стрим, видео: без базы
# знаний и рабочей рамки. Ключ → подпись (`participant_prompts.PROFILES`).
ASSIST_PROFILES = ("work", "personal")
DEFAULT_PROFILE = "work"
PROFILE_LABELS = {"work": "Рабочая встреча", "personal": "Личный"}
# Прежнее имя «Личного» до выпуска: конфиг и API со `neutral` читаются как `personal`.
PROFILE_ALIASES = {"neutral": "personal", "нейтральный": "personal"}


def profile_key(value) -> str | None:
    """Ключ `assist.profile` по ключу (`personal`, прежнее `neutral`) или
    подписи («Личный»), без учёта регистра и пробелов по краям; иное — None."""
    if not isinstance(value, str):
        return None
    text = value.strip().lower()
    if text in PROFILE_LABELS:
        return text
    if text in PROFILE_ALIASES:
        return PROFILE_ALIASES[text]
    return next((key for key, label in PROFILE_LABELS.items() if label.lower() == text), None)
# Распознавание живого режима: `auto` — GigaAM короткими окнами, если язык
# русский и модель GigaAM скачана (иначе Whisper); `whisper` — всегда Whisper.
LIVE_ASR = ("auto", "whisper")
MAX_HINTS_RANGE = (3, 12)

# GigaAM по умолчанию: новой установке — v4; обновившийся до ответа на разовое
# предложение остаётся на v3 (LEGACY_GIGAAM_MODEL, умолчание до 0.6.5).
DEFAULT_GIGAAM_MODEL = "v4_rnnt"
# Предложение перейти на GigaAM-v4 (Asr.v4_offer): ждёт ответа, принято (модель
# переключена), отклонено; пусто — предлагать нечего (новая установка).
V4_PENDING = "pending"
V4_ACCEPTED = "accepted"
V4_DECLINED = "declined"
V4_OFFERS = (V4_PENDING, V4_ACCEPTED, V4_DECLINED)
# v3 → v4 того же вида (RNNT или CTC).
V4_OF_V3 = {"v3_e2e_rnnt": "v4_rnnt", "v3_e2e_ctc": "v4_ctc"}
V4_MODELS = tuple(V4_OF_V3.values())
# Модель для записей не на русском (`asr.foreign_model`): Whisper или GigaAM
# Multilingual-v2 (когда выбрана, скачана и язык из её списка).
FOREIGN_WHISPER = "whisper"
FOREIGN_MODELS = (FOREIGN_WHISPER, MULTILINGUAL_MODEL)

# Анализ встречи (meet.analysis): что размечать. Выключенное не запрашивается у
# модели (промпт короче) и не показывается в окне.
ANALYSIS_FEATURES = ("types", "importance", "chapters", "insights", "category", "title", "issues")
# Разовое предложение включить авто-анализ тому, кто обновился с 0.2.x
# (Analysis.consent): ждёт ответа, включил, отказался.
CONSENT_PENDING = "pending"
CONSENT_GRANTED = "granted"
CONSENT_DECLINED = "declined"
ANALYSIS_CONSENTS = (CONSENT_PENDING, CONSENT_GRANTED, CONSENT_DECLINED)
# Кривая важности над плеером: всегда, при наведении на полосу, не показывать.
CURVE_MODES = ("always", "hover", "off")
# Ссылки на задачи Jira в карточке (M3): ключ по умолчанию — «ПРОЕКТ-123».
DEFAULT_JIRA_KEYS = r"[A-Z][A-Z0-9]+-\d+"
JIRA_TEXT_MAX = 200
# https://хост[:порт][/путь] — без логина и пароля, «?» и «#». Тот же разбор у
# окна (app/src/lib/jira.ts) и у оболочки (windows.rs, jira_prefix): open_url
# пускает ссылки только на этот хост.
_JIRA_BASE = re.compile(r"https://(?![.-])[A-Za-z0-9.-]+(?<![.-])(?::[0-9]{1,5})?(?:/[A-Za-z0-9._~%/-]*)?")
_JIRA_PROJECTS = re.compile(r"[A-Z][A-Z0-9]+(?:\s*,\s*[A-Z][A-Z0-9]+)*")
# Синтаксис, которого нет в JavaScript или который понимается иначе: флаги, (?P…), комментарии.
_JIRA_NOT_PORTABLE = re.compile(r"\(\?[aiLmsux#P]")


def jira_base_error(value) -> str | None:
    """Адрес Jira из окна: None — годится (пустой — ссылки выключены)."""
    base = str(value or "").strip()
    if not base:
        return None
    if len(base) > JIRA_TEXT_MAX:
        return "Слишком длинный адрес Jira"
    if not base.lower().startswith("https://"):
        return "Адрес Jira должен начинаться с https://"
    if not _JIRA_BASE.fullmatch(base) or ".." in base:
        return "Адрес Jira — вида https://jira.example.com, без логина, пароля, «?» и «#»"
    return None


def clean_jira_base(value) -> str:
    """Адрес Jira для хранения: без «/» в конце, хост — строчными; негодный — пусто."""
    base = str(value or "").strip()
    if not base or jira_base_error(base):
        return ""
    rest = base[len("https://"):].rstrip("/")
    host, slash, path = rest.partition("/")
    return f"https://{host.lower()}{slash}{path}"


def jira_keys_error(value) -> str | None:
    """Шаблон ключей задач: список проектов через запятую или регулярное выражение."""
    keys = str(value or "").strip()
    if len(keys) > JIRA_TEXT_MAX:
        return "Слишком длинный шаблон ключей задач"
    if not keys or _JIRA_PROJECTS.fullmatch(keys):
        return None
    if _JIRA_NOT_PORTABLE.search(keys):
        return "Флаги и именованные группы в шаблоне ключей не поддерживаются"
    try:
        pattern = re.compile(keys)
    except re.error:
        return "Шаблон ключей задач не разобрался: проверьте скобки и экранирование"
    if pattern.fullmatch(""):
        return "Шаблон ключей задач находит пустую строку — уточните его"
    return None


def jira_keys_pattern(keys: str) -> str:
    """Шаблон ключа как регулярное выражение: список проектов «SPR, OPS» →
    `(?:SPR|OPS)-\\d+`, иначе — как есть (так же в окне, lib/jira.ts)."""
    keys = keys.strip()
    if _JIRA_PROJECTS.fullmatch(keys):
        return "(?:" + "|".join(k.strip() for k in keys.split(",")) + r")-\d+"
    return keys


# Проекты Jira (0.3.1): ключ проекта и варианты, как его произносят, сверх
# построенных автоматически (meet.jira_refs). Ключ — как в Jira: латинская
# заглавная, дальше заглавные, цифры и «_».
JIRA_PROJECT_KEY = re.compile(r"[A-Z][A-Z0-9_]{1,19}")
JIRA_PROJECTS_MAX = 30
JIRA_ALIASES_MAX = 10
JIRA_ALIAS_MAX = 40


@dataclass(frozen=True)
class JiraProject:
    """Проект Jira: ключ («ORION») и свои варианты произношения («орайон»)."""

    key: str
    aliases: tuple[str, ...] = ()

    def to_raw(self) -> dict:
        return {"key": self.key, "aliases": list(self.aliases)}


def jira_alias_error(alias) -> str | None:
    """Свой вариант названия проекта: буквы (хотя бы три), пробелы, дефис; без цифр."""
    if not isinstance(alias, str):
        return "вариант названия — строка"
    text = " ".join(alias.split())
    if not text:
        return "пустой вариант названия"
    if len(text) > JIRA_ALIAS_MAX:
        return f"вариант названия длиннее {JIRA_ALIAS_MAX} символов"
    if any(c.isdigit() for c in text):
        return f"«{text}» — без цифр: цифры читаются как номер задачи"
    if any(not (c.isalpha() or c in " -'’") for c in text):
        return f"«{text}» — только буквы, пробелы и дефис"
    if sum(c.isalpha() for c in text) < 3:
        return f"«{text}» — нужно хотя бы три буквы"
    return None


def jira_projects_error(value) -> str | None:
    """Список проектов из окна: [{"key", "aliases"}]. None — годится."""
    if not isinstance(value, list):
        return "Проекты Jira — список"
    if len(value) > JIRA_PROJECTS_MAX:
        return f"Проектов Jira больше {JIRA_PROJECTS_MAX}"
    seen: set[str] = set()
    for item in value:
        if not isinstance(item, dict):
            return "Проект Jira — объект с ключом и вариантами названия"
        key = item.get("key")
        if not isinstance(key, str) or not JIRA_PROJECT_KEY.fullmatch(key.strip()):
            return (f"«{key}»: ключ проекта — латинские заглавные буквы и цифры, начинается с буквы, "
                    "от 2 до 20 знаков (например, ORION)")
        key = key.strip()
        if key in seen:
            return f"Проект {key} указан дважды"
        seen.add(key)
        aliases = item.get("aliases", [])
        if not isinstance(aliases, list):
            return f"{key}: варианты названия — список"
        if len(aliases) > JIRA_ALIASES_MAX:
            return f"{key}: вариантов названия больше {JIRA_ALIASES_MAX}"
        for alias in aliases:
            error = jira_alias_error(alias)
            if error:
                return f"{key}: {error}"
    return None


def as_jira_projects(value) -> tuple[JiraProject, ...]:
    """Проекты из файла (правка руками): битые ключи и варианты молча
    отбрасываются, повторы — тоже. Строка вместо объекта — ключ без вариантов."""
    if not isinstance(value, list):
        return ()
    out: list[JiraProject] = []
    seen: set[str] = set()
    for item in value[:JIRA_PROJECTS_MAX]:
        if isinstance(item, str):
            item = {"key": item}
        if not isinstance(item, dict):
            continue
        key = str(item.get("key") or "").strip().upper()
        if not JIRA_PROJECT_KEY.fullmatch(key) or key in seen:
            continue
        seen.add(key)
        raw_aliases = item.get("aliases") if isinstance(item.get("aliases"), list) else []
        aliases: list[str] = []
        for alias in raw_aliases:
            if jira_alias_error(alias) is None:
                text = " ".join(alias.split())
                if text.casefold() not in {a.casefold() for a in aliases}:
                    aliases.append(text)
        out.append(JiraProject(key=key, aliases=tuple(aliases[:JIRA_ALIASES_MAX])))
    return tuple(out)


def _legacy_jira_keys(raw: dict) -> tuple[tuple[JiraProject, ...], str]:
    """Прежний `jira_keys` (0.3.0) → (проекты, шаблон для текста): список
    проектов через запятую становится проектами, своё регулярное выражение —
    «Дополнительно: шаблон ключа для текста», шаблон по умолчанию — пусто."""
    keys = str(raw.get("jira_keys") or "").strip()
    if not keys or keys == DEFAULT_JIRA_KEYS or jira_keys_error(keys):
        return (), ""
    if _JIRA_PROJECTS.fullmatch(keys):
        return as_jira_projects([k.strip() for k in keys.split(",")]), ""
    return (), keys

# Категории встреч по умолчанию: id — стабильная латиница (её хранят analysis.json
# и meta.json), имя, цвет и описание — для человека и для модели. Список правит
# человек (окно настроек — M4); анализ берёт отсюда, что предложить.
DEFAULT_CATEGORIES = (
    ("daily", "Дейлик", "#4c8bf5", "Короткая регулярная встреча команды: кто что сделал, что мешает"),
    ("planning", "Планирование", "#2fa36b", "Планирование работ, спринта, сроков и приоритетов"),
    ("discussion", "Обсуждение", "#8e6cd8", "Рабочее обсуждение задачи, решения или проблемы"),
    ("client", "Встреча с клиентом", "#e08a2e",
     "Встреча с заказчиком или партнёром: требования, статус, договорённости"),
    ("presentation", "Презентация", "#d6457a",
     "Демонстрация или доклад: один рассказывает, остальные слушают и спрашивают"),
    ("sales", "Продажа", "#c9a227", "Продажа продукта или услуги: потребности клиента, предложение, условия"),
    ("interview", "Собеседование", "#3aa7b8", "Собеседование кандидата: вопросы об опыте и навыках"),
    ("retro", "Ретроспектива", "#a0703c", "Ретроспектива: что прошло хорошо, что плохо, что изменить"),
    ("training", "Обучение", "#5a9e3a", "Обучение, разбор материала, передача знаний"),
    ("other", "Другое", "#9aa0a6", "Всё, что не подходит под другие категории"),
)
# Так окно называет отсутствие категории: категорию с таким именем не принимаем.
NO_CATEGORY_NAME = "без категории"
CATEGORY_ID_MAX = 32
CATEGORY_NAME_MAX = 40
CATEGORY_DESCRIPTION_MAX = 200


def as_flag(value, default: bool) -> bool:
    """Булево из конфига, правленного руками: строковое "false" не должно
    означать True только потому, что непустая строка истинна."""
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on", "да")
    if value is None:
        return default
    return bool(value)


def as_positive(value, default: float, minimum: float) -> float:
    """Число из конфига. Мусор и значения вне смысла — молча к дефолту."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    if number != number or number < minimum:  # NaN тоже сюда
        return default
    return number


def as_clamped(value, default: float, low: float, high: float) -> float:
    """Число в пределах [low, high]: выход за край — к краю, мусор — дефолт."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    if number != number:  # NaN
        return default
    return min(high, max(low, number))


def as_int(value, default: int, minimum: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return number if number >= minimum else default


def as_ratio(value, default: float, low: float, high: float) -> float:
    """Доля из конфига (порог 0..1): мусор — значение по умолчанию, выход за
    пределы — ближайшая граница."""
    if isinstance(value, bool):
        return default
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    if number != number:  # NaN
        return default
    return round(min(high, max(low, number)), 3)


def as_str_list(value, default: tuple[str, ...]) -> list[str]:
    """Список строк; одна строка — список из неё (частая правка руками)."""
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list) or not value:
        return list(default)
    return [str(v) for v in value]


def as_process_list(value) -> list[str]:
    """Программы звонков (имена exe на Windows, имена процессов на macOS). Пробелы по краям и повторы (без учёта
    регистра — детектор сравнивает имена так же) убираются. Пустой список, как
    и мусор, — список по умолчанию: детектор без программ не видел бы звонков
    вовсе, а выключатель для этого есть отдельный (`enabled`)."""
    fallback = tuple(default_processes())
    return _unique(as_str_list(value, fallback)) or list(fallback)


def _unique(values) -> list[str]:
    """Строки без пробелов по краям, пустых и повторов (без учёта регистра)."""
    seen: set[str] = set()
    names: list[str] = []
    for name in values:
        name = str(name).strip()
        if name and name.lower() not in seen:
            seen.add(name.lower())
            names.append(name)
    return names


def as_browser_list(value) -> list[str]:
    """Браузеры для звонков (имена exe). В отличие от программ звонков пустой
    список — норма: по умолчанию браузеры не отслеживаются."""
    if isinstance(value, str):
        value = [value]
    return _unique(value) if isinstance(value, list) else []


def as_site_list(value) -> list[str]:
    """Сайты звонков; пусто или мусор — список по умолчанию."""
    return _unique(as_str_list(value, DEFAULT_CALL_SITES)) or list(DEFAULT_CALL_SITES)


def as_choice(value, allowed: tuple[str, ...], default: str) -> str:
    """Значение из закрытого списка: опечатка не должна ломать запуск."""
    if isinstance(value, str) and value.strip() in allowed:
        return value.strip()
    return default


def as_path(value) -> Path | None:
    """Необязательный путь: пустая строка и мусор — как будто не задан."""
    if value is None:
        return None
    text = str(value).strip()
    return Path(text) if text else None


def as_device(value) -> str | None:
    """Закреплённое аудио-устройство: `{"name": str}` (или просто строка —
    правка руками). Индексы PortAudio меняются от запуска к запуску, поэтому
    храним только имя. Пусто и мусор — None, то есть «как в системе»."""
    if isinstance(value, dict):
        value = value.get("name")
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _section(raw: dict, name: str) -> dict:
    section = raw.get(name)
    return section if isinstance(section, dict) else {}


@dataclass(frozen=True)
class AutoRecord:
    """Автозапись звонков. Секции нет — выключена, но детектор всё равно
    опрашивается и пишет журнал (так можно неделю смотреть на сигналы,
    ничего не записывая)."""

    enabled: bool = False
    processes: list[str] = field(default_factory=default_processes)
    grace_minutes: float = DEFAULT_GRACE_MIN
    poll_seconds: float = DEFAULT_POLL_S
    min_call_seconds: float = DEFAULT_MIN_CALL_S
    # Браузеры — отдельно от программ: у них звонок только по микрофону
    # (см. meet.watch). Ключ новый, по умолчанию пусто — старые конфиги как были.
    browsers: list[str] = field(default_factory=list)
    browser_require_site: bool = False
    call_sites: list[str] = field(default_factory=lambda: list(DEFAULT_CALL_SITES))

    @classmethod
    def from_raw(cls, raw: dict) -> "AutoRecord":
        return cls(
            enabled=as_flag(raw.get("enabled"), False),
            processes=as_process_list(raw.get("processes")),
            grace_minutes=as_clamped(raw.get("grace_minutes"), DEFAULT_GRACE_MIN,
                                     *GRACE_MIN_RANGE),
            poll_seconds=as_positive(raw.get("poll_seconds"), DEFAULT_POLL_S, 0.5),
            min_call_seconds=as_positive(
                raw.get("min_call_seconds"), DEFAULT_MIN_CALL_S, 0.0
            ),
            browsers=as_browser_list(raw.get("browsers")),
            browser_require_site=as_flag(raw.get("browser_require_site"), False),
            call_sites=as_site_list(raw.get("call_sites")),
        )

    @property
    def grace_seconds(self) -> float:
        return self.grace_minutes * 60.0

    def to_raw(self) -> dict:
        return {
            "enabled": self.enabled,
            "processes": list(self.processes),
            "grace_minutes": self.grace_minutes,
            "poll_seconds": self.poll_seconds,
            "min_call_seconds": self.min_call_seconds,
            "browsers": list(self.browsers),
            "browser_require_site": self.browser_require_site,
            "call_sites": list(self.call_sites),
        }


@dataclass(frozen=True)
class Hooks:
    """Что запускать после остановки записи.

    Раньше здесь был зашит конкретный сценарий: окно Windows Terminal с Claude
    Code и готовым промптом. Теперь это шаблон команды —
    `["explorer", "{folder}"]` работает ровно так же, как запуск ассистента, а у
    нового пользователя по умолчанию не запускается ничего.

    Плейсхолдеры подставляются в каждый аргумент по отдельности, без шелла:
    `{folder}` — папка записи, `{project}` — корень репозитория (или папка
    записей), `{date}` — дата из имени папки, `{prompt}` — текст-подсказка.
    """

    post_record: bool = False
    command: tuple[str, ...] = ()
    prompt: str = DEFAULT_HOOK_PROMPT
    # Окно старта, в котором встреча похожа на регулярную (ежедневная встреча,
    # статус).
    # None — про регулярность ничего не говорим.
    recurring_window: tuple[str, str] | None = None
    recurring_prompt: str = ""

    @classmethod
    def from_raw(cls, raw: dict) -> "Hooks":
        window = raw.get("recurring_window")
        recurring: tuple[str, str] | None = None
        if (
            isinstance(window, (list, tuple))
            and len(window) == 2
            and all(isinstance(x, str) and x.strip() for x in window)
        ):
            recurring = (str(window[0]), str(window[1]))
        command = raw.get("command")
        if isinstance(command, str):
            # Строку разбираем как командную строку Windows: так проще писать
            # руками, а список остаётся точным способом задать аргумент с
            # пробелами.
            import shlex

            command = shlex.split(command, posix=False)
        if not isinstance(command, list):
            command = []
        prompt = raw.get("prompt")
        return cls(
            post_record=as_flag(raw.get("post_record"), False),
            command=tuple(str(part) for part in command),
            prompt=str(prompt) if isinstance(prompt, str) and prompt else DEFAULT_HOOK_PROMPT,
            recurring_window=recurring,
            recurring_prompt=str(raw.get("recurring_prompt") or ""),
        )

    def to_raw(self) -> dict:
        return {
            "post_record": self.post_record,
            "command": list(self.command),
            "prompt": self.prompt,
            "recurring_window": list(self.recurring_window)
            if self.recurring_window
            else None,
            "recurring_prompt": self.recurring_prompt,
        }


@dataclass(frozen=True)
class Recording:
    """Куда пишем и где база голосов. None — путь по умолчанию из paths.py:
    настройка хранит только осознанный выбор пользователя, поэтому смена
    режима (dev/installed) не тянет за собой прописанный когда-то путь."""

    out_dir: Path | None = None
    voices_dir: Path | None = None
    # Как подписывать микрофонную дорожку в транскрипте: это всегда владелец
    # машины. «Вы» — обращение к читателю транскрипта, но кому-то удобнее имя.
    speaker_name: str = "Вы"
    # Прежние значения speaker_name: ими подписаны микрофонные реплики старых
    # записей — по ним старые расшифровки узнают владельца (meet.segvoices).
    former_speaker_names: tuple[str, ...] = ()
    # Расшифровывать сразу после записи. Если ключа нет в сыром конфиге —
    # пользователь не решал, и дефолт вычисляет Settings.from_raw.
    auto_transcribe: bool = True
    # Закреплённые устройства по имени: микрофон и устройство вывода (его звук
    # пишется через WASAPI loopback — это голоса собеседников). None — «как в
    # системе»: запись следует за дефолтными устройствами Windows и переживает
    # их смену. Закреплённого нет — пишем с системного (см. recorder).
    mic_device: str | None = None
    output_device: str | None = None
    # macOS: системный микрофон — Bluetooth-наушники, которые программа звонка
    # не слушает, — писать встроенный (открытый записью микрофон перевёл бы
    # наушники в режим гарнитуры, и собеседники звучали бы «как по телефону»).
    # Значение по умолчанию в файл не пишется (`_keep_default_recording_unset`).
    skip_bluetooth_mic: bool = True
    # macOS: чем писать системный звук — ScreenCaptureKit (по умолчанию,
    # разрешение «Запись экрана») или Core Audio process tap (macOS 14.4+,
    # разрешение «Запись системного звука»; окно включает его только после
    # проверки звуком). Значения — `audiotap.SOURCES`; умолчание в файл не
    # пишется (`_keep_default_recording_unset`).
    mac_capture: str = "screencapturekit"

    @classmethod
    def from_raw(cls, raw: dict) -> "Recording":
        name = raw.get("speaker_name")
        speaker_name = str(name).strip() if name and str(name).strip() else "Вы"
        former = raw.get("former_speaker_names")
        former = [str(x).strip() for x in former if isinstance(x, str) and x.strip()]             if isinstance(former, list) else []
        return cls(
            out_dir=as_path(raw.get("out_dir")),
            voices_dir=as_path(raw.get("voices_dir")),
            speaker_name=speaker_name,
            former_speaker_names=tuple(dict.fromkeys(x for x in former if x != speaker_name)),
            auto_transcribe=as_flag(raw.get("auto_transcribe"), True),
            mic_device=as_device(raw.get("mic_device")),
            output_device=as_device(raw.get("output_device")),
            skip_bluetooth_mic=as_flag(raw.get("skip_bluetooth_mic"), True),
            mac_capture=as_choice(raw.get("mac_capture"), MAC_CAPTURES, "screencapturekit"),
        )

    def to_raw(self) -> dict:
        return {
            "out_dir": str(self.out_dir) if self.out_dir else None,
            "voices_dir": str(self.voices_dir) if self.voices_dir else None,
            "speaker_name": self.speaker_name,
            "former_speaker_names": list(self.former_speaker_names),
            "auto_transcribe": self.auto_transcribe,
            "mic_device": {"name": self.mic_device} if self.mic_device else None,
            "output_device": {"name": self.output_device} if self.output_device else None,
            "skip_bluetooth_mic": self.skip_bluetooth_mic,
            "mac_capture": self.mac_capture,
        }

    @property
    def recordings(self) -> Path:
        return self.out_dir or paths.default_recordings_dir()

    @property
    def voices(self) -> Path:
        return self.voices_dir or paths.default_voices_dir()


@dataclass(frozen=True)
class Asr:
    """Распознавание: движок и модель — свои для видеокарты и для процессора.

    Движок (`whisper` или `gigaam`): `backend` — на видеокарте (по умолчанию
    Whisper: русский fine-tune large-v3 лучше на латинских терминах и берёт
    подсказки), `cpu_backend` — на процессоре (по умолчанию GigaAM: распознаёт
    примерно в 10 раз быстрее Whisper medium (весь пайплайн — примерно втрое)
    и точнее на русском). Модели: `model`/`cpu_model` —
    Whisper, `gigaam_model` — GigaAM. `align_after_gigaam` — уточнять время слов
    wav2vec2 и после GigaAM (свои пословные таймкоды у него есть).

    `v4_offer` — разовое предложение перейти на GigaAM-v4. Новой установке v4
    по умолчанию и предлагать нечего (""). Обновившийся с 0.6.3 и старше (в
    его `asr` нет ключа `v4_offer`) остаётся на своей модели v3 —
    "pending", пока не ответит; "accepted" — модель переключена, "declined" —
    отказался. Пока "pending" или "declined", умолчание `gigaam_model` — v3:
    «Сбросить раздел» на v4 не переводит. Выбор v4 вручную — тоже согласие.
    Через PATCH состояние не меняется: только ответом на предложение
    (`switch_to_v4`, `decline_v4_offer`).

    `foreign_model` — чем распознавать записи не на русском, когда движок —
    GigaAM: "whisper" (по умолчанию, в файл не пишется) или GigaAM
    Multilingual-v2 — для её 21 языка, если она скачана (asr.choose).
    """

    backend: str = WHISPER
    model: str = DEFAULT_WHISPER_MODEL
    language: str = "ru"
    align: bool = True
    overlap: bool = True
    # «Быстрее разделять на спикеров» (0.5.1): окно сегментации шагает на 2 с
    # вместо 1 с — вдвое быстрее, но участник с парой фраз может раствориться в
    # другом спикере (meet.diarize.COARSE_STEP). По умолчанию выключено.
    fast_diarization: bool = False
    device: str = "auto"
    cpu_model: str = DEFAULT_CPU_WHISPER_MODEL
    cpu_backend: str = GIGAAM
    gigaam_model: str = DEFAULT_GIGAAM_MODEL
    align_after_gigaam: bool = False
    # Порог узнавания голоса по базе (косинусная близость кластера к образцам
    # человека): ниже — честный «Спикер N». Калибровка — meet.voices.THRESHOLD;
    # у встречи может быть свой (панель «Спикеры»).
    voice_threshold: float = VOICE_THRESHOLD
    # Правила замены распознанного для новых расшифровок: ({"from", "to"}, …),
    # «Исправлять так же в будущих встречах» в «Исправить…» (meet.replacements).
    replacements: tuple[dict, ...] = ()
    # Микрофон записи звонка: «Разделять микрофон на спикеров» — голоса людей
    # в комнате отделяются от владельца по его образцу (meet.mic_split);
    # «Убирать дубли соседа и эхо» — реплики, попавшие и в микрофон, и в звук
    # собеседников (meet.mic_dedupe), остаются один раз.
    mic_speakers: bool = True
    mic_dedupe: bool = True
    # Дубли соседа и в живой ленте (при `mic_dedupe` и образце владельца):
    # реплики людей рядом ждут, пока распознается звук собеседников (до
    # meet.live.HOLD_MAX_S), и копии не показываются. Пока выключено: на
    # живом звуке не проверено (калибровка T0 — по расшифровке).
    live_mic_dedupe: bool = False
    v4_offer: str = ""
    foreign_model: str = FOREIGN_WHISPER

    @classmethod
    def from_raw(cls, raw: dict, *, upgraded: bool = False) -> "Asr":
        """`upgraded` — конфиг обновившегося пользователя (не новая установка):
        без ключа `v4_offer` он на v3 и получает предложение (см. `v4_offer`)."""
        from meet.replacements import clean_rules

        offer = as_choice(raw.get("v4_offer"), V4_OFFERS, "")
        if upgraded and "v4_offer" not in raw:
            offer = V4_PENDING
        gigaam_model = as_choice(raw.get("gigaam_model"), GIGAAM_MODELS,
                                 LEGACY_GIGAAM_MODEL if offer in (V4_PENDING, V4_DECLINED)
                                 else DEFAULT_GIGAAM_MODEL)
        if offer in (V4_PENDING, V4_DECLINED) and gigaam_model in V4_MODELS:
            offer = V4_ACCEPTED  # v4 выбрана вручную — это и есть ответ
        model = raw.get("model")
        cpu_model = str(raw.get("cpu_model") or "").strip() or DEFAULT_CPU_WHISPER_MODEL
        return cls(
            backend=_asr_backend(raw.get("backend"), WHISPER),
            model=str(model).strip() if model else DEFAULT_WHISPER_MODEL,
            language=str(raw.get("language") or "ru").strip() or "ru",
            align=as_flag(raw.get("align"), True),
            overlap=as_flag(raw.get("overlap"), True),
            fast_diarization=as_flag(raw.get("fast_diarization"), False),
            device=as_choice(raw.get("device"), ASR_DEVICES, "auto"),
            cpu_model=cpu_model,
            cpu_backend=_asr_backend(raw.get("cpu_backend"), _legacy_cpu_backend(cpu_model)),
            gigaam_model=gigaam_model,
            align_after_gigaam=as_flag(raw.get("align_after_gigaam"), False),
            voice_threshold=as_ratio(raw.get("voice_threshold"), VOICE_THRESHOLD, *VOICE_THRESHOLD_RANGE),
            replacements=tuple(clean_rules(raw.get("replacements"))),
            mic_speakers=as_flag(raw.get("mic_speakers"), True),
            mic_dedupe=as_flag(raw.get("mic_dedupe"), True),
            live_mic_dedupe=as_flag(raw.get("live_mic_dedupe"), False),
            v4_offer=offer,
            foreign_model=as_choice(raw.get("foreign_model"), FOREIGN_MODELS, FOREIGN_WHISPER),
        )

    def patched(self, update: dict) -> "Asr":
        """Частичное обновление из окна (patch): `v4_offer` окно не меняет —
        только ответ на предложение (`switch_to_v4`, `decline_v4_offer`) и
        выбор v4 вручную."""
        merged = self.to_raw()
        merged.update(update)
        merged["v4_offer"] = self.v4_offer
        return type(self).from_raw(merged)

    def backend_for(self, device: str) -> str:
        """Движок распознавания для устройства ("cuda" или "cpu")."""
        return self.backend if device == "cuda" else self.cpu_backend

    def to_raw(self) -> dict:
        return {
            "backend": self.backend,
            "model": self.model,
            "language": self.language,
            "align": self.align,
            "overlap": self.overlap,
            "fast_diarization": self.fast_diarization,
            "device": self.device,
            "cpu_model": self.cpu_model,
            "cpu_backend": self.cpu_backend,
            "gigaam_model": self.gigaam_model,
            "align_after_gigaam": self.align_after_gigaam,
            "voice_threshold": self.voice_threshold,
            "replacements": [dict(r) for r in self.replacements],
            "mic_speakers": self.mic_speakers,
            "mic_dedupe": self.mic_dedupe,
            "live_mic_dedupe": self.live_mic_dedupe,
            # Пишется всегда, и пустым: ключ в файле отличает конфиг 0.6.5+ от
            # обновившегося (у того ключа нет — он получает предложение v4).
            "v4_offer": self.v4_offer,
            "foreign_model": self.foreign_model,
        }


def _asr_backend(value, default: str) -> str:
    """Движок распознавания из закрытого списка; "whisper" — как
    "faster-whisper", опечатка — дефолт."""
    if isinstance(value, str) and value.strip() in ASR_BACKEND_ALIASES:
        return ASR_BACKEND_ALIASES[value.strip()]
    return as_choice(value, ASR_BACKENDS, default)


def _legacy_cpu_backend(cpu_model: str) -> str:
    """Движок на процессоре для конфига без `cpu_backend` (до 0.3.0).

    GigaAM получает тот, у кого модель для процессора — поставляемая по
    умолчанию (Whisper medium): он её не выбирал. Кто выбрал свою модель
    Whisper, тот на ней и остаётся — его выбор молча не меняем."""
    return GIGAAM if cpu_model == DEFAULT_CPU_WHISPER_MODEL else WHISPER


# Модель OpenCode — «провайдер/модель», как в `opencode models` (anthropic/
# claude-sonnet-4-5, ollama/qwen3:8b, openrouter/meta-llama/llama-3.3-70b).
# Символы — только те, что бывают в именах моделей: значение уходит в
# командную строку, в том числе через сценарий opencode.cmd (cmd.exe).
_OPENCODE_MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*/[A-Za-z0-9._:@+-][A-Za-z0-9._:@+/-]*")
_OPENCODE_MODEL_CHARS = re.compile(r"[A-Za-z0-9._:@+/-]*")
OPENCODE_MODEL_EXAMPLE = "например anthropic/claude-sonnet-4-5"


def opencode_model_error(value) -> str | None:
    """Негодная модель OpenCode — текст для человека; пусто — годится
    (OpenCode возьмёт модель из своего конфига)."""
    if not isinstance(value, str):
        return f"Модель OpenCode — строка вида провайдер/модель, {OPENCODE_MODEL_EXAMPLE}"
    text = value.strip()
    if not text:
        return None
    if not _OPENCODE_MODEL_CHARS.fullmatch(text):
        return ("В имени модели OpenCode недопустимые символы: только латиница, цифры "
                f"и . _ - : @ + /, {OPENCODE_MODEL_EXAMPLE}")
    if not _OPENCODE_MODEL.fullmatch(text):
        return f"Модель OpenCode — в виде провайдер/модель, {OPENCODE_MODEL_EXAMPLE}"
    return None


# Модель Antigravity CLI (`agy`): имя, как в `agy models` (gemini-3-pro…). Символы —
# только те, что бывают в именах моделей: имя уходит и в командную строку запасного
# пути `agy -p`, в том числе через сценарий agy.cmd (cmd.exe).
_AGY_MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:@+/-]{0,127}")
AGY_MODEL_EXAMPLE = "например gemini-3-pro"


def agy_model_error(value) -> str | None:
    """Негодная модель Antigravity CLI — текст для человека; пусто — годится
    (agy возьмёт модель из своих настроек)."""
    if not isinstance(value, str):
        return f"Модель Antigravity CLI — строка, {AGY_MODEL_EXAMPLE}"
    text = value.strip()
    if text and not _AGY_MODEL.fullmatch(text):
        return ("В имени модели Antigravity CLI недопустимые символы: только латиница, цифры "
                f"и . _ - : @ + /, {AGY_MODEL_EXAMPLE}")
    return None


# Модель Codex (`llm.codex_model`, 0.6.2): имя из `codex app-server` `model/list`
# (gpt-5.5…), уходит в `codex exec -m` (в том числе через codex.cmd — cmd.exe) и в
# `thread/start`. Те же символы, что у `codex.model_error`.
_CODEX_MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:@+/-]{0,127}")
CODEX_MODEL_EXAMPLE = "например gpt-5.5"


def codex_model_error(value) -> str | None:
    """Негодная модель Codex — текст для человека; пусто — годится (Codex
    возьмёт модель из своего конфига)."""
    if not isinstance(value, str):
        return f"Модель Codex — строка, {CODEX_MODEL_EXAMPLE}"
    text = value.strip()
    if text and not _CODEX_MODEL.fullmatch(text):
        return ("В имени модели Codex недопустимые символы: только латиница, цифры "
                f"и . _ - : @ + /, {CODEX_MODEL_EXAMPLE}")
    return None


# urllib не умеет SOCKS: локальная модель «через прокси» с таким адресом не пойдёт.
SOCKS_LOCAL_ERROR = ("SOCKS-прокси для локальной модели не поддерживается — укажите HTTP-прокси "
                     "или выключите «Локальную нейросеть — через прокси»")


@dataclass(frozen=True)
class Llm:
    """Кто отвечает на вопросы по встрече и ведёт дайджест.

    `claude-code` — нынешний путь через claude-agent-sdk (нужен установленный
    Claude Code CLI). `openai-compatible` — локальная модель через LM Studio или
    Ollama: своего рантайма не тащим, а инструменты чтения хранилища такой
    провайдер не поддерживает — это учитывает слой assist.

    `provider` — модель «по умолчанию»: ею идёт вся автоматическая работа
    (анализ после расшифровки, название, живой ассистент) и ручные действия
    без явного выбора; `auto` — первый готовый из включённых (OpenCode — только
    явным выбором). `enabled` — включённые модели: из них человек выбирает
    модель для одного действия в карточке («Переанализировать», «Итоги»…).
    Модель по умолчанию включена всегда. Прежний конфиг с одним `provider`
    читается как «включена только она» (у `auto` — его кандидаты), и
    поведение не меняется.

    `proxy` — прокси для Claude Code/Codex/OpenCode (и загрузок моделей задачами):
    `system` — как в Windows, `none` — без прокси, или адрес; см. meet.netproxy.

    `opencode_model` — модель OpenCode «провайдер/модель» (своя: `model` —
    имя модели Claude Code, «sonnet» OpenCode не поймёт); пусто — модель из
    конфига OpenCode.

    `agy_model` — модель Antigravity CLI (`agy`, 0.6.2); пусто — модель из
    настроек agy. `agy_effort` — его уровень рассуждений (опция сеанса ACP
    категории `thought_level`); `codex_model` — модель Codex (`-m`,
    `thread/start`); пусто — как в настройках самого CLI. Списки моделей и
    уровней окно берёт из самих CLI (`meet.llm.cli_models`). Пустые в файл не
    пишутся, пока их там нет (`save`).

    `local_via_proxy` — «Локальную нейросеть — через прокси»: по умолчанию
    сервер локальной модели в своей сети (localhost, частные адреса) идёт
    напрямую; включают там, где он доступен только через прокси
    (см. meet.llm.openai_compat).
    """

    provider: str = "auto"
    model: str = DEFAULT_CLAUDE_MODEL
    base_url: str = DEFAULT_LOCAL_BASE_URL
    local_model: str | None = None
    proxy: str = "system"
    opencode_model: str = ""
    agy_model: str = ""
    agy_effort: str = ""
    codex_model: str = ""
    enabled: tuple[str, ...] = LLM_AUTO_ORDER
    local_via_proxy: bool = False
    # Уровень рассуждений (0.5): Claude Code (`--effort`, все вызовы и ассистент) и
    # Codex (`model_reasoning_effort`); "" — по умолчанию CLI, как было.
    effort: str = ""
    codex_effort: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "enabled", _enabled(self.enabled, self.provider))

    @classmethod
    def from_raw(cls, raw: dict, default_provider: str = "auto") -> "Llm":
        from meet import netproxy

        local = raw.get("local_model")
        base = raw.get("base_url")
        provider = as_choice(raw.get("provider"), LLM_PROVIDERS, default_provider)
        enabled = raw.get("enabled")
        if not isinstance(enabled, (list, tuple)) or (
                provider == "auto" and not any(name in enabled for name in LLM_AUTO_ORDER)):
            # Конфиг до 0.3.4 (или испорченный руками): включена только модель
            # по умолчанию, у «Авто» — его кандидаты. «Авто» без единого
            # кандидата среди включённых (пустой список руками) — то же: ни
            # одной включённой модели не бывает.
            enabled = LLM_AUTO_ORDER if provider == "auto" else (provider,)
        return cls(
            provider=provider,
            model=str(raw.get("model") or "").strip() or DEFAULT_CLAUDE_MODEL,
            base_url=str(base).strip() if base else DEFAULT_LOCAL_BASE_URL,
            local_model=str(local).strip() if local else None,
            proxy=netproxy.normalize(raw.get("proxy")),
            opencode_model=_opencode_model(raw.get("opencode_model")),
            agy_model=_agy_model(raw.get("agy_model")),
            agy_effort=_cli_effort(raw.get("agy_effort")),
            codex_model=_codex_model(raw.get("codex_model")),
            enabled=tuple(enabled),
            local_via_proxy=raw.get("local_via_proxy") is True,
            effort=_effort(raw.get("effort"), CLAUDE_EFFORTS),
            codex_effort=_cli_effort(raw.get("codex_effort")),
        )

    @staticmethod
    def check(update: dict) -> None:
        """Правка из окна: ValueError с текстом для человека (негодный адрес
        прокси, неизвестная модель в списке включённых)."""
        from meet import netproxy

        if "proxy" in update:
            error = netproxy.check(update["proxy"])
            if error:
                raise ValueError(error)
        if "opencode_model" in update and update["opencode_model"] is not None:
            error = opencode_model_error(update["opencode_model"])
            if error:
                raise ValueError(error)
        if "agy_model" in update and update["agy_model"] is not None:
            error = agy_model_error(update["agy_model"])
            if error:
                raise ValueError(error)
        if "codex_model" in update and update["codex_model"] is not None:
            error = codex_model_error(update["codex_model"])
            if error:
                raise ValueError(error)
        if "enabled" in update:
            enabled = update["enabled"]
            if not isinstance(enabled, list):
                raise ValueError("Включённые модели — список")
            unknown = [str(x) for x in enabled if x not in LLM_CONCRETE]
            if unknown:
                raise ValueError(f"неизвестная модель: {', '.join(unknown)}")
        if "local_via_proxy" in update and not isinstance(update["local_via_proxy"], bool):
            raise ValueError("«Локальную нейросеть — через прокси» — да или нет")
        if "effort" in update and update["effort"] not in ("", None, *CLAUDE_EFFORTS):
            raise ValueError(f"неизвестный уровень рассуждений: {update['effort']}")
        for key in ("codex_effort", "agy_effort"):
            value = update.get(key)
            if key in update and value not in ("", None) and _cli_effort(value) != value:
                raise ValueError(f"неизвестный уровень рассуждений: {value}")

    @staticmethod
    def check_merged(merged: dict) -> None:
        """Секция после правки: модель по умолчанию «Авто» требует хотя бы одного
        своего кандидата среди включённых — иначе ни одной модели для
        автоматической работы (ValueError с текстом для человека)."""
        proxy = str(merged.get("proxy") or "")
        if merged.get("local_via_proxy") is True and proxy.lower().startswith("socks"):
            raise ValueError(SOCKS_LOCAL_ERROR)
        enabled = merged.get("enabled")
        if merged.get("provider") == "auto" and isinstance(enabled, list) and not any(
                name in enabled for name in LLM_AUTO_ORDER):
            raise ValueError("Включите хотя бы одну модель для «Авто»: Claude Code, Codex или "
                             "локальную (OpenCode и Antigravity CLI «Авто» не выбирает)")

    def to_raw(self) -> dict:
        return {
            "provider": self.provider,
            "model": self.model,
            "base_url": self.base_url,
            "local_model": self.local_model,
            "proxy": self.proxy,
            "opencode_model": self.opencode_model,
            "agy_model": self.agy_model,
            "agy_effort": self.agy_effort,
            "codex_model": self.codex_model,
            "enabled": list(self.enabled),
            "local_via_proxy": self.local_via_proxy,
            "effort": self.effort,
            "codex_effort": self.codex_effort,
        }


# Уровни рассуждений (0.5): Claude Code `--effort`, Codex `model_reasoning_effort`.
CLAUDE_EFFORTS = ("low", "medium", "high", "xhigh", "max")
# Codex (0.6.2): список уровней — у каждой модели свой, из `codex app-server`
# `model/list` (`supportedReasoningEfforts`: low…max, ultra); это — запасной
# список окна, когда CLI не ответил. Принимается любое имя уровня (`_CLI_EFFORT`).
CODEX_EFFORTS = ("minimal", "low", "medium", "high", "xhigh")
# Имя уровня рассуждений Codex и Antigravity CLI из списка CLI: уходит в
# `-c model_reasoning_effort="…"` (cmd.exe у codex.cmd) и в протокол — только
# безопасные знаки.
_CLI_EFFORT = re.compile(r"[a-z0-9][a-z0-9_-]{0,31}")


def _cli_effort(value) -> str:
    """Уровень Codex или agy из файла или окна: годное имя — оно, иначе "" (по
    умолчанию CLI)."""
    return value if isinstance(value, str) and _CLI_EFFORT.fullmatch(value) else ""


def _effort(value, allowed: tuple[str, ...]) -> str:
    """Уровень из файла: известный — он, иначе "" (по умолчанию CLI)."""
    return value if isinstance(value, str) and value in allowed else ""


def _enabled(values, provider: str) -> tuple[str, ...]:
    """Включённые модели: только известные, без повторов, в порядке окна
    настроек; модель по умолчанию (не «Авто») — всегда среди них."""
    wanted = {v for v in values if isinstance(v, str)} if isinstance(values, (list, tuple)) else set()
    if provider in LLM_CONCRETE:
        wanted.add(provider)
    return tuple(name for name in LLM_CONCRETE if name in wanted)


def _agy_model(value) -> str:
    """`llm.agy_model` из файла: негодное (испорчено руками) — пусто."""
    if not isinstance(value, str) or agy_model_error(value) is not None:
        return ""
    return value.strip()


def _codex_model(value) -> str:
    """`llm.codex_model` из файла: негодное (испорчено руками) — пусто."""
    if not isinstance(value, str) or codex_model_error(value) is not None:
        return ""
    return value.strip()


def _opencode_model(value) -> str:
    """`llm.opencode_model` из файла: негодное (испорчено руками) — пусто."""
    if not isinstance(value, str) or opencode_model_error(value) is not None:
        return ""
    return value.strip()


@dataclass(frozen=True)
class Assist:
    """Живой ассистент. `vault` наследуется из переменной среды MEET_VAULT,
    если в файле его нет: так продолжают работать нынешние запуски.

    Живые подсказки: `activity` — «Сдержанно» (`calm`), «Активно» (`active`)
    или «Только сводка» (`summary`); `hints_model` — модель для тиков: «Как у
    агента» (`agent`) или «Быстрее» (`fast`: Claude — haiku, Codex — низкое
    усилие рассуждения, локальная — без изменений); `max_hints` — сколько
    подсказок держать (0 — по активности: 5 или 8); `min_words` — сколько
    новых слов нужно для тика сводки (0 — по умолчанию); `quiet_default` —
    «Не отвлекать» включено при открытии панели; `live_asr` — распознавание
    живого режима (`auto` — GigaAM для русского, если скачана; `whisper`),
    только в config.json.

    База знаний для ассистента-участника (0.3.6): `kb_map` — «Показывать
    ассистенту карту: базу знаний и прошлые встречи группы» (папки и
    названия документов, список прошлых встреч группы, без содержимого;
    выключено — не уходит ни то, ни другое; открывать документы ему велено
    только по просьбе или с согласия человека — правило инструкции);
    `kb_exclude` — папки базы (относительно неё), которых ассистент не видит
    вовсе. Пустой список — исключений нет; не список — значение по умолчанию.

    Агент-участник (0.3.6, `assist.participant`): включён — во время встречи
    пишет агент-участник (`meet.assist.participant`), прежние подсказки и
    «Спросить» выключены (сводка остаётся), окно показывает чат с агентом;
    выключен — как в 0.3.5. По умолчанию включён.
    `frequency` — «Как часто писать»: `less` / `normal` / `more` (по
    умолчанию «чаще» — активное участие). «Только сводка» (`activity:
    summary`) выключает и агента-участника (`participant_on`): человек
    просил не писать ему во время встречи.
    `profile` — профиль сессии по умолчанию (0.3.7): `work` («Рабочая
    встреча», как в 0.3.6) или `personal` («Личный»: без базы знаний и
    прошлых встреч, без рабочей рамки). Его выбирают и при старте записи с
    ассистентом, и по ходу встречи — там он только на эту сессию.

    `agent_freedom` (0.3.7, A1) — «Расширенные возможности ассистента (файлы
    вне встречи, MCP, веб) — по согласию»: агенту доступно всё, что умеет его
    CLI (любые файлы, веб, MCP-серверы и настройки пользователя, команды), а
    действует он только по согласию: без просьбы — читает лишь папку встречи
    и вложения, изменения — только после кнопки, которая их называет
    (`meet.llm.consent`). По умолчанию включено (решение пользователя);
    выключено — как в 0.3.6 (только чтение встречи, базы знаний и
    библиотеки). Как и `participant`, значение по умолчанию в файл не
    пишется.

    `agent_mode` (0.4) — как ассистент действует по просьбе (при
    `agent_freedom`): `auto` — сам, как автомод Claude Code, спрашивает
    только рискованное (удаление, запись вне рабочих папок, отправка наружу);
    `confirm` — «Спрашивать перед каждым действием» (как 0.3.7). По умолчанию
    `auto` — и у обновившегося пользователя (решение спецификации: просили
    убрать постоянные «Разрешить»; ход по одной речи встречи по-прежнему
    только читает), в файл не пишется. `agent_mode_noticed` — однократная
    строка в чате первой сессии после обновления показана: только читается
    (флаг прежних сборок); теперь ребёнок `meet assist` ставит отметку-файл
    в папке данных (`participant.MODE_NOTICED_MARK`), а не пишет config.json."""

    vault: Path | None = None
    window_seconds: float = 20.0
    port: int = 8765
    voices: bool = True
    # Необязательная конвенция хранилища задач (meet.assist.context): заметка-
    # индекс в корне и приставка имени заметки-хаба задачи.
    vault_index: str = "Claude Docs.md"
    hub_prefix: str = "_"
    activity: str = "calm"
    hints_model: str = "agent"
    max_hints: int = 0
    min_words: int = 0
    quiet_default: bool = False
    live_asr: str = "auto"
    kb_map: bool = True
    kb_exclude: tuple[str, ...] = KB_EXCLUDE_DEFAULT
    participant: bool = True
    frequency: str = "more"
    profile: str = DEFAULT_PROFILE
    agent_freedom: bool = True
    agent_mode: str = "auto"
    agent_mode_noticed: bool = False
    # Нажимать кнопки ассистента голосом (0.5): своя реплика с надписью кнопки.
    voice_buttons: bool = True

    @property
    def participant_on(self) -> bool:
        """Агент-участник во время встречи: включён и не «Только сводка»."""
        return bool(self.participant) and self.activity != "summary"

    @classmethod
    def from_raw(cls, raw: dict) -> "Assist":
        vault = as_path(raw.get("vault"))
        if vault is None:
            vault = as_path(os.environ.get("MEET_VAULT"))
        index = raw.get("vault_index")
        prefix = raw.get("hub_prefix")
        return cls(
            vault=vault,
            window_seconds=as_positive(raw.get("window_seconds"), 20.0, 1.0),
            port=as_int(raw.get("port"), 8765, 1024),
            voices=as_flag(raw.get("voices"), True),
            vault_index=index.strip() if isinstance(index, str) else "Claude Docs.md",
            hub_prefix=prefix if isinstance(prefix, str) else "_",
            activity=as_choice(raw.get("activity"), ASSIST_ACTIVITIES, "calm"),
            hints_model=as_choice(raw.get("hints_model"), HINTS_MODELS, "agent"),
            max_hints=_max_hints(raw.get("max_hints")),
            min_words=as_int(raw.get("min_words"), 0, 0),
            quiet_default=as_flag(raw.get("quiet_default"), False),
            live_asr=as_choice(raw.get("live_asr"), LIVE_ASR, "auto"),
            kb_map=as_flag(raw.get("kb_map"), True),
            kb_exclude=_kb_exclude(raw.get("kb_exclude")),
            participant=as_flag(raw.get("participant"), True),
            frequency=as_choice(raw.get("frequency"), ASSIST_FREQUENCIES, "more"),
            profile=profile_key(raw.get("profile")) or DEFAULT_PROFILE,
            agent_freedom=as_flag(raw.get("agent_freedom"), True),
            agent_mode=as_choice(raw.get("agent_mode"), AGENT_MODES, "auto"),
            agent_mode_noticed=as_flag(raw.get("agent_mode_noticed"), False),
            voice_buttons=as_flag(raw.get("voice_buttons"), True),
        )

    def to_raw(self) -> dict:
        return {
            "vault": str(self.vault) if self.vault else None,
            "window_seconds": self.window_seconds,
            "port": self.port,
            "voices": self.voices,
            "vault_index": self.vault_index,
            "hub_prefix": self.hub_prefix,
            "activity": self.activity,
            "hints_model": self.hints_model,
            "max_hints": self.max_hints,
            "min_words": self.min_words,
            "quiet_default": self.quiet_default,
            "live_asr": self.live_asr,
            "kb_map": self.kb_map,
            "kb_exclude": list(self.kb_exclude),
            "participant": self.participant,
            "frequency": self.frequency,
            "profile": self.profile,
            "agent_freedom": self.agent_freedom,
            "agent_mode": self.agent_mode,
            "agent_mode_noticed": self.agent_mode_noticed,
            "voice_buttons": self.voice_buttons,
        }


def _kb_exclude(value) -> tuple[str, ...]:
    """`assist.kb_exclude`: список путей (одна строка — список из неё);
    негодные записи (не строки, пустые, абсолютные, с «..») и повторы
    убираются. Только явный пустой список — «без исключений». Настройка
    приватности не должна молча открывать всё: нет ключа — KB_EXCLUDE_DEFAULT,
    а мусор (не список или список без единой годной записи) — тоже
    KB_EXCLUDE_DEFAULT, со строкой в журнале."""
    from meet.assist.kb_index import exclude_parts

    if value is None:
        return KB_EXCLUDE_DEFAULT
    if isinstance(value, str):
        value = [value]
    if isinstance(value, list) and not value:
        return ()
    good = [v.strip() for v in value if exclude_parts(v)] if isinstance(value, list) else []
    if not good:
        _warn_once(f"настройки: assist.kb_exclude негодно ({value!r:.120}) — "
                   f"исключаю папки по умолчанию: {', '.join(KB_EXCLUDE_DEFAULT)}")
        return KB_EXCLUDE_DEFAULT
    return tuple(_unique(good))


_WARNED: set[str] = set()


def _warn_once(line: str) -> None:
    """Предупреждение о негодной настройке — в stderr и журнал резидента,
    один раз на процесс (настройки читаются часто)."""
    if line in _WARNED:
        return
    _WARNED.add(line)
    if sys.stderr is not None:
        try:
            print(line, file=sys.stderr, flush=True)
        except (OSError, ValueError):
            pass
    _log(line)


def _max_hints(value) -> int:
    """0 — по активности; иначе в пределах MAX_HINTS_RANGE."""
    if isinstance(value, bool):
        return 0
    number = as_int(value, 0, 0)
    if number == 0:
        return 0
    low, high = MAX_HINTS_RANGE
    return min(high, max(low, number))


@dataclass(frozen=True)
class Assistant:
    """Где ассистент берёт знания и куда кладёт заметки о встречах.

    `knowledge_dir` — папка с материалами (читает ассистент), `notes_dir` —
    корень заметок, `notes_subdir` — подпапка внутри него. None — не задано.
    """

    knowledge_dir: Path | None = None
    notes_dir: Path | None = None
    notes_subdir: str = DEFAULT_NOTES_SUBDIR
    # «Придумывать название встречи» (meet.titles): название от модели — из
    # анализа, итогов или темы живого режима. Названия, которые человек задал
    # сам, не меняются никогда.
    auto_title: bool = False

    @classmethod
    def from_raw(cls, raw: dict, vault: Path | None = None) -> "Assistant":
        """`vault` — прежний `assist.vault`: им заполняются папки, которых в
        секции нет вовсе. Ключ, явно записанный как null, — осознанный выбор
        «не задано» и из vault не воскрешается."""
        knowledge = as_path(raw["knowledge_dir"]) if "knowledge_dir" in raw else vault
        notes = as_path(raw["notes_dir"]) if "notes_dir" in raw else vault
        if "notes_subdir" in raw:
            subdir = str(raw["notes_subdir"] or "").strip()
        else:
            # Раскладка внутри прежнего vault остаётся такой, какой была.
            subdir = "" if "notes_dir" not in raw and vault else DEFAULT_NOTES_SUBDIR
        return cls(knowledge_dir=knowledge, notes_dir=notes, notes_subdir=subdir,
                   auto_title=as_flag(raw.get("auto_title"), False))

    def to_raw(self) -> dict:
        return {
            "knowledge_dir": str(self.knowledge_dir) if self.knowledge_dir else None,
            "notes_dir": str(self.notes_dir) if self.notes_dir else None,
            "notes_subdir": self.notes_subdir,
            "auto_title": self.auto_title,
        }


@dataclass(frozen=True)
class Analysis:
    """«Анализ встречи» (meet.analysis): разметка готовой расшифровки моделью.

    `auto` — ставить анализ сам после расшифровки, импорта, объединения и
    переразделения на спикеров (если подключена модель и встреча не короче
    `auto_record.min_call_seconds`). Остальные флаги — что размечать: типы
    реплик, важность, главы, наблюдения, категория, название. Выключенное не
    запрашивается и не показывается.

    `improve_auto` — «Улучшать расшифровку автоматически после распознавания»
    (meet.improve): после расшифровки модель сама готовит список исправлений
    терминов; применяет их человек. По умолчанию выключено.

    `consent` — ответ на разовое предложение включить автоматический анализ.
    Новой установке анализ включён сразу и спрашивать не о чем (""). У того, кто
    обновился с 0.2.x (в конфиге нет секции `analysis`), текст встреч раньше без
    его просьбы никуда не уходил — поэтому авто-анализ у него выключен, пока он
    не ответит: "pending" — карточка один раз предлагает включить, "granted" /
    "declined" — ответ (больше не спрашиваем). Пока "pending", `auto` — False."""

    auto: bool = True
    types: bool = True
    importance: bool = True
    chapters: bool = True
    insights: bool = True
    category: bool = True
    title: bool = True
    # «Ссылки на задачи» (0.3.1): задачи Jira, названные неполно, — в том же
    # вызове модели; запрашиваются, только если в настройках есть проекты Jira.
    issues: bool = True
    improve_auto: bool = False
    consent: str = ""

    @classmethod
    def from_raw(cls, raw: dict) -> "Analysis":
        consent = as_choice(raw.get("consent"), ANALYSIS_CONSENTS, "")
        auto = as_flag(raw.get("auto"), True) and consent != CONSENT_PENDING
        parts = {name: as_flag(raw.get(name), True) for name in ANALYSIS_FEATURES if name != "issues"}
        # «Ссылки на задачи» (0.3.1) у конфига 0.3.0 — как остальные части: кто
        # выключил их все, тому новая часть анализ не включает.
        issues = as_flag(raw.get("issues"), any(parts.values()))
        return cls(auto=auto, improve_auto=as_flag(raw.get("improve_auto"), False), consent=consent,
                   issues=issues, **parts)

    @classmethod
    def upgraded(cls) -> "Analysis":
        """Конфиг 0.2.x без секции `analysis`: авто-анализ выключен до ответа
        на разовое предложение в карточке (см. `consent`)."""
        return cls(auto=False, consent=CONSENT_PENDING)

    def patched(self, update: dict) -> "Analysis":
        """Частичное обновление из окна (patch). Ответ на предложение
        (`consent`: granted/declined) включает или выключает авто-анализ;
        переключатель «Анализировать встречу после расшифровки», тронутый, пока
        вопрос висит, — тоже ответ. Вернуть вопрос ("pending") нельзя."""
        merged = self.to_raw()
        merged.update(update)
        answer = update.get("consent")
        if answer in (CONSENT_GRANTED, CONSENT_DECLINED):
            if "auto" not in update:
                merged["auto"] = answer == CONSENT_GRANTED
        else:
            merged["consent"] = self.consent
            if self.consent == CONSENT_PENDING and "auto" in update:
                auto = as_flag(update["auto"], self.auto)
                if auto != self.auto:
                    merged["consent"] = CONSENT_GRANTED if auto else CONSENT_DECLINED
        return type(self).from_raw(merged)

    def features(self) -> tuple[str, ...]:
        """Включённые части разметки — в порядке ANALYSIS_FEATURES."""
        return tuple(name for name in ANALYSIS_FEATURES if getattr(self, name))

    def to_raw(self) -> dict:
        out = {"auto": self.auto, **{name: getattr(self, name) for name in ANALYSIS_FEATURES},
               "improve_auto": self.improve_auto}
        if self.consent:
            out["consent"] = self.consent
        return out


@dataclass(frozen=True)
class AgentLaunch:
    """Свои параметры запуска агента во вкладке «Агент» (один провайдер):
    `args` — строка дополнительных параметров (разбирает оболочка, правила —
    meet.agent_launch), `env` — переменные окружения (ИМЯ, значение) поверх
    окружения агента. Фоновых задач (итоги, анализ, живой ассистент) это не
    касается: им — модель из `llm.model`."""

    args: str = ""
    env: tuple[tuple[str, str], ...] = ()

    @classmethod
    def from_raw(cls, raw) -> "AgentLaunch":
        from meet import agent_launch

        raw = raw if isinstance(raw, dict) else {}
        args = raw.get("args") if isinstance(raw.get("args"), str) else ""
        try:
            agent_launch.parse_args(args)
        except ValueError:
            args = ""  # испорченное руками в файле — как по умолчанию
        env = raw.get("env")
        if agent_launch.env_error(env) is not None:
            env = []
        return cls(args=args, env=tuple((e["key"], e.get("value", "")) for e in env))

    def to_raw(self) -> dict:
        return {"args": self.args, "env": [{"key": k, "value": v} for k, v in self.env]}


@dataclass(frozen=True)
class Agent:
    """Вкладка «Агент»: параметры запуска по провайдерам (`launch`)."""

    claude: AgentLaunch = field(default_factory=AgentLaunch)
    codex: AgentLaunch = field(default_factory=AgentLaunch)
    opencode: AgentLaunch = field(default_factory=AgentLaunch)

    @classmethod
    def from_raw(cls, raw: dict) -> "Agent":
        launch = raw.get("launch") if isinstance(raw.get("launch"), dict) else {}
        return cls(claude=AgentLaunch.from_raw(launch.get("claude-code")),
                   codex=AgentLaunch.from_raw(launch.get("codex")),
                   opencode=AgentLaunch.from_raw(launch.get("opencode")))

    @staticmethod
    def check(update: dict) -> None:
        """Правка из окна: ValueError с текстом для человека."""
        from meet import agent_launch

        if "launch" in update:
            error = agent_launch.launch_error(update["launch"])
            if error:
                raise ValueError(error)

    def to_raw(self) -> dict:
        return {"launch": {"claude-code": self.claude.to_raw(), "codex": self.codex.to_raw(),
                           "opencode": self.opencode.to_raw()}}


@dataclass(frozen=True)
class TranscriptView:
    """«Расшифровка: подсветка и разметка» — что из анализа встречи окно
    показывает в карточке: значки типов реплик (и фильтры по ним), полосу у
    важных реплик, заголовки глав, блок «Наблюдения», кривую важности над
    плеером (`curve`: всегда, при наведении, нет), подписи глав на полосе
    плеера и ссылки на задачи Jira. Только отображение: что размечать, решает
    секция `analysis`."""

    types: bool = True
    importance: bool = True
    chapters: bool = True
    insights: bool = True
    curve: str = CURVE_MODES[1]
    bar_labels: bool = True
    jira: bool = True

    @classmethod
    def from_raw(cls, raw: dict) -> "TranscriptView":
        return cls(
            **{name: as_flag(raw.get(name), True)
               for name in ("types", "importance", "chapters", "insights", "bar_labels", "jira")},
            curve=as_choice(raw.get("curve"), CURVE_MODES, CURVE_MODES[1]),
        )

    def to_raw(self) -> dict:
        return {
            "types": self.types,
            "importance": self.importance,
            "chapters": self.chapters,
            "insights": self.insights,
            "curve": self.curve,
            "bar_labels": self.bar_labels,
            "jira": self.jira,
        }


@dataclass(frozen=True)
class Category:
    """Категория встреч: `id` — латиница (хранится в analysis.json и meta.json),
    `name` и `color` — для окна, `description` — подсказка модели."""

    id: str
    name: str
    color: str = "#9aa0a6"
    description: str = ""

    def to_raw(self) -> dict:
        return {"id": self.id, "name": self.name, "color": self.color,
                "description": self.description}


_CATEGORY_ID = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
_COLOR = re.compile(r"^#[0-9a-fA-F]{6}$")


def default_categories() -> tuple[Category, ...]:
    return tuple(Category(*item) for item in DEFAULT_CATEGORIES)


def as_categories(value) -> tuple[Category, ...]:
    """Список категорий из конфига. Нет ключа или не список — умолчания; пустой
    список — осознанное «без категорий». Битые записи и повторы id
    отбрасываются."""
    if not isinstance(value, list):
        return default_categories()
    out: list[Category] = []
    seen: set[str] = set()
    for item in value:
        if not isinstance(item, dict):
            continue
        cid = str(item.get("id") or "").strip().lower()
        name = " ".join(str(item.get("name") or "").split())[:CATEGORY_NAME_MAX]
        if (not cid or len(cid) > CATEGORY_ID_MAX or not _CATEGORY_ID.match(cid) or not name
                or cid in seen or name.casefold().replace("ё", "е") == NO_CATEGORY_NAME):
            continue
        color = str(item.get("color") or "").strip()
        description = " ".join(str(item.get("description") or "").split())
        seen.add(cid)
        out.append(Category(id=cid, name=name, color=color if _COLOR.match(color) else "#9aa0a6",
                            description=description[:CATEGORY_DESCRIPTION_MAX]))
    return tuple(out)


@dataclass(frozen=True)
class Export:
    """Выгрузка встреч в базу знаний (Obsidian и т. п.): папка на встречу по
    шаблону имени внутри `meetings_dir`, в ней — выбранные файлы.

    Шаблоны и имена файлов проверяет `meet.kb_export`; негодное значение из
    файла (правка руками) молча заменяется дефолтом, а из окна — отказ с
    объяснением (`check`)."""

    meetings_dir: Path | None = None
    folder_template: str = DEFAULT_FOLDER_TEMPLATE
    transcript_name: str = DEFAULT_TRANSCRIPT_NAME
    summary_name: str = DEFAULT_SUMMARY_NAME
    include_transcript: bool = True
    include_summary: bool = True
    include_audio: bool = False
    include_srt: bool = False
    # Действует, только когда задана meetings_dir.
    auto_export: bool = True

    @classmethod
    def from_raw(cls, raw: dict, legacy_dir: Path | None = None) -> "Export":
        """`legacy_dir` — прежняя папка заметок (assistant.notes_dir/notes_subdir):
        ею заполняется meetings_dir, если ключа в секции нет вовсе. Явный null —
        осознанное «не задано» и из старых ключей не воскрешается."""
        from meet import kb_export

        def text(key: str, default: str, check) -> str:
            value = raw.get(key)
            if not isinstance(value, str) or check(value) is not None:
                return default
            return value.strip()

        transcript_name = text("transcript_name", DEFAULT_TRANSCRIPT_NAME,
                               kb_export.check_file_name)
        summary_name = text("summary_name", DEFAULT_SUMMARY_NAME, kb_export.check_file_name)
        if kb_export.check_names(transcript_name, summary_name):
            transcript_name, summary_name = DEFAULT_TRANSCRIPT_NAME, DEFAULT_SUMMARY_NAME
        return cls(
            meetings_dir=as_path(raw["meetings_dir"]) if "meetings_dir" in raw else legacy_dir,
            folder_template=text("folder_template", DEFAULT_FOLDER_TEMPLATE,
                                 kb_export.check_folder_template),
            transcript_name=transcript_name,
            summary_name=summary_name,
            include_transcript=as_flag(raw.get("include_transcript"), True),
            include_summary=as_flag(raw.get("include_summary"), True),
            include_audio=as_flag(raw.get("include_audio"), False),
            include_srt=as_flag(raw.get("include_srt"), False),
            auto_export=as_flag(raw.get("auto_export"), True),
        )

    @staticmethod
    def check(update: dict, current: "Export | None" = None) -> None:
        """Правка из окна: ValueError с текстом для человека, если её нельзя
        сохранить (шаблон выходит за папку, неизвестная подстановка, имена
        файлов совпадают). `current` — сохранённые значения: имя проверяется
        в паре с тем, что уже лежит в настройках."""
        from meet import kb_export

        current = current or Export()

        if "folder_template" in update:
            error = kb_export.check_folder_template(str(update["folder_template"] or ""))
            if error:
                raise ValueError(error)
        for key, what in (("transcript_name", "транскрипта"), ("summary_name", "итогов")):
            if key in update:
                error = kb_export.check_file_name(str(update[key] or ""))
                if error:
                    raise ValueError(f"Имя файла {what}: {error[0].lower()}{error[1:]}")
        if "transcript_name" in update or "summary_name" in update:
            error = kb_export.check_names(
                str(update.get("transcript_name", current.transcript_name) or ""),
                str(update.get("summary_name", current.summary_name) or ""))
            if error:
                raise ValueError(error)
        if "meetings_dir" in update:
            folder = as_path(update["meetings_dir"])
            if folder is not None and not folder.is_absolute():
                raise ValueError("Папка для встреч должна быть указана полным путём")

    def to_raw(self) -> dict:
        return {
            "meetings_dir": str(self.meetings_dir) if self.meetings_dir else None,
            "folder_template": self.folder_template,
            "transcript_name": self.transcript_name,
            "summary_name": self.summary_name,
            "include_transcript": self.include_transcript,
            "include_summary": self.include_summary,
            "include_audio": self.include_audio,
            "include_srt": self.include_srt,
            "auto_export": self.auto_export,
        }


@dataclass(frozen=True)
class Integrations:
    """Связи с чужими программами. Все выключаемые: приложение обязано быть
    полезным само по себе."""

    # Маркер «GPU занят» для внешнего наблюдателя (например, утилиты голосового
    # ввода, которая по нему выгружает свою копию Whisper из видеопамяти). Кому
    # это не нужно — выключает, и файл не создаётся вовсе.
    gpu_marker: bool = True
    gpu_marker_path: Path | None = None
    # Токен Hugging Face из config.json — только запасной путь: его место —
    # диспетчер учётных данных (meet.credentials), куда load() переносит его
    # при первой встрече. В файле он остаётся, лишь если диспетчер недоступен.
    # Наружу (to_raw, GET /settings) не отдаётся никогда; пишут его только
    # write_hf_token/drop_hf_token.
    hf_token: str = ""
    # Ссылки на задачи Jira в карточке записи: адрес (пусто — ссылок нет),
    # проекты (ключ и варианты произношения, 0.3.1), проект по умолчанию для
    # «в баге 4452» и необязательный шаблон ключа для текста («Дополнительно»;
    # пусто — ключи проектов, а без проектов — любой «ПРОЕКТ-123»). Негодное
    # значение из файла — по умолчанию; из окна — отказ с текстом (check).
    # Оболочка читает адрес отсюда же и открывает ссылки только на его хост.
    # Прежний `jira_keys` (0.3.0) мигрирует при чтении (_legacy_jira_keys).
    jira_base_url: str = ""
    jira_projects: tuple[JiraProject, ...] = ()
    jira_default_project: str = ""
    jira_pattern: str = ""

    @classmethod
    def from_raw(cls, raw: dict) -> "Integrations":
        token = raw.get("hf_token")
        if "jira_projects" in raw or "jira_pattern" in raw:
            projects = as_jira_projects(raw.get("jira_projects"))
            pattern = str(raw.get("jira_pattern") or "").strip()
            pattern = pattern if pattern and not jira_keys_error(pattern) else ""
        else:
            projects, pattern = _legacy_jira_keys(raw)
        default = str(raw.get("jira_default_project") or "").strip().upper()
        return cls(
            gpu_marker=as_flag(raw.get("gpu_marker"), True),
            gpu_marker_path=as_path(raw.get("gpu_marker_path")),
            hf_token=str(token).strip() if token else "",
            jira_base_url=clean_jira_base(raw.get("jira_base_url")),
            jira_projects=projects,
            jira_default_project=default if default in {p.key for p in projects} else "",
            jira_pattern=pattern,
        )

    @staticmethod
    def check(update: dict, current: "Integrations | None" = None) -> None:
        """Правка из окна: ValueError с текстом для человека (адрес Jira,
        проекты, проект по умолчанию, шаблон ключа)."""
        for key, error_of in (("jira_base_url", jira_base_error), ("jira_pattern", jira_keys_error),
                              ("jira_projects", jira_projects_error)):
            if key in update:
                error = error_of(update[key])
                if error:
                    raise ValueError(error)
        if "jira_default_project" in update:
            default = update["jira_default_project"]
            if not isinstance(default, str):
                raise ValueError("Проект по умолчанию — ключ проекта")
            if "jira_projects" in update:
                keys = {str(p.get("key") or "").strip() for p in update["jira_projects"]}
            else:
                keys = {p.key for p in (current.jira_projects if current else ())}
            if default.strip() and default.strip() not in keys:
                raise ValueError(f"Проекта {default.strip()} нет в списке проектов Jira")

    def jira_literal(self) -> str:
        """Регулярное выражение ключа в тексте («ORION-2122»): шаблон из
        «Дополнительно», иначе ключи проектов, иначе любой ключ."""
        if self.jira_pattern:
            return jira_keys_pattern(self.jira_pattern)
        if self.jira_projects:
            return "(?:" + "|".join(p.key for p in self.jira_projects) + r")-\d+"
        return DEFAULT_JIRA_KEYS

    def to_raw(self) -> dict:
        return {
            "gpu_marker": self.gpu_marker,
            "gpu_marker_path": str(self.gpu_marker_path)
            if self.gpu_marker_path
            else None,
            "jira_base_url": self.jira_base_url,
            "jira_projects": [p.to_raw() for p in self.jira_projects],
            "jira_default_project": self.jira_default_project,
            "jira_pattern": self.jira_pattern,
        }


@dataclass(frozen=True)
class Ui:
    """Настройки самого приложения, а не записи: их читает оболочка (уровень
    уведомлений трея, тема рамки окна) и окно (пройден ли мастер первого
    запуска, оформление)."""

    notifications: str = NOTIFICATION_LEVELS[0]
    wizard_done: bool = False
    theme: str = UI_THEMES[0]
    aurora: str = AURORA_PALETTES[0]
    aurora_style: str = AURORA_STYLES[0]
    # Живое сияние: медленный дрейф пятен. prefers-reduced-motion выключает
    # его в окне независимо от этого флага.
    motion: bool = True
    # Версия принятого текста условий (окно, `app/src/lib/terms.ts`); "" — не
    # принимали. Сменился текст — окно спросит снова. По умолчанию в файл не
    # пишется (см. _keep_default_terms_unset): и новый, и обновившийся пользователь
    # увидят условия один раз.
    terms_accepted: str = ""
    # Строка сессии (модель, профиль, «Что я знаю») в плавающем окне ассистента:
    # человек скрыл её — скрыта на всех следующих встречах (0.6.2).
    live_session_bar: bool = True

    @classmethod
    def from_raw(cls, raw: dict, *, default_theme: str = UI_THEMES[0]) -> "Ui":
        return cls(
            notifications=as_choice(
                raw.get("notifications"), NOTIFICATION_LEVELS, NOTIFICATION_LEVELS[0]
            ),
            wizard_done=as_flag(raw.get("wizard_done"), False),
            theme=as_choice(raw.get("theme"), UI_THEMES, default_theme),
            aurora=as_choice(raw.get("aurora"), AURORA_PALETTES, AURORA_PALETTES[0]),
            aurora_style=as_choice(raw.get("aurora_style"), AURORA_STYLES, AURORA_STYLES[0]),
            motion=as_flag(raw.get("motion"), True),
            terms_accepted=as_terms_version(raw.get("terms_accepted")),
            live_session_bar=as_flag(raw.get("live_session_bar"), True),
        )

    def to_raw(self) -> dict:
        return {
            "notifications": self.notifications,
            "wizard_done": self.wizard_done,
            "theme": self.theme,
            "aurora": self.aurora,
            "aurora_style": self.aurora_style,
            "motion": self.motion,
            "terms_accepted": self.terms_accepted,
            "live_session_bar": self.live_session_bar,
        }


# Версия условий — короткая метка (дата текста); длиннее — мусор.
TERMS_VERSION_MAX = 64


def as_terms_version(value) -> str:
    """`ui.terms_accepted`: строка-версия или "" (не принимали). Не строка,
    пустая или слишком длинная — "": лучше спросить ещё раз, чем считать
    принятым."""
    if not isinstance(value, str):
        return ""
    text = value.strip()
    return text if len(text) <= TERMS_VERSION_MAX else ""


@dataclass(frozen=True)
class Settings:
    version: int = SCHEMA_VERSION
    auto_record: AutoRecord = field(default_factory=AutoRecord)
    hooks: Hooks = field(default_factory=Hooks)
    recording: Recording = field(default_factory=Recording)
    asr: Asr = field(default_factory=Asr)
    llm: Llm = field(default_factory=Llm)
    assist: Assist = field(default_factory=Assist)
    assistant: Assistant = field(default_factory=Assistant)
    export: Export = field(default_factory=Export)
    integrations: Integrations = field(default_factory=Integrations)
    ui: Ui = field(default_factory=Ui)
    analysis: Analysis = field(default_factory=Analysis)
    transcript_view: TranscriptView = field(default_factory=TranscriptView)
    agent: Agent = field(default_factory=Agent)
    # Не секция, а список (см. as_categories): patch() заменяет его целиком.
    categories: tuple[Category, ...] = field(default_factory=default_categories)

    @classmethod
    def from_raw(cls, raw: dict) -> "Settings":
        # Конфиг «новый», если это первый запуск: нет `version` и нет ни одной
        # секции, которую писал прежний код (llm/assist/hooks/auto_record, а
        # также top-level post_record_hook). Такому достаётся провайдер "auto".
        # Любой другой — существующий пользователь (v2 или старше): без явного
        # провайдера у него остаётся "claude-code", как работало раньше.
        is_new = not isinstance(raw, dict) or (
            "version" not in raw
            and not any(
                key in raw
                for key in ("llm", "assist", "hooks", "auto_record", "post_record_hook")
            )
        )
        raw = migrate(raw)
        assist = Assist.from_raw(_section(raw, "assist"))
        hooks = Hooks.from_raw(_section(raw, "hooks"))
        recording = Recording.from_raw(_section(raw, "recording"))
        assistant = Assistant.from_raw(_section(raw, "assistant"), vault=assist.vault)
        if "auto_transcribe" not in _section(raw, "recording") and hooks.post_record:
            # Хук Claude уже расшифровывает запись — вторая автоматическая
            # расшифровка была бы дублем. Поведение меняет только явный выбор.
            recording = replace(recording, auto_transcribe=False)
        return cls(
            version=SCHEMA_VERSION,
            auto_record=AutoRecord.from_raw(_section(raw, "auto_record")),
            hooks=hooks,
            recording=recording,
            asr=Asr.from_raw(_section(raw, "asr"), upgraded=not is_new),
            llm=Llm.from_raw(
                _section(raw, "llm"),
                default_provider="auto" if is_new else LEGACY_LLM_PROVIDER,
            ),
            assist=assist,
            assistant=assistant,
            export=Export.from_raw(_section(raw, "export"), legacy_dir=_legacy_notes(assistant)),
            integrations=Integrations.from_raw(_section(raw, "integrations")),
            ui=Ui.from_raw(_section(raw, "ui"),
                           default_theme=UI_THEMES[0] if is_new else LEGACY_THEME),
            # До 0.3.0 текст встреч без просьбы никуда не уходил: у обновившегося
            # авто-анализ выключен, пока он не ответит на предложение в карточке.
            analysis=(Analysis.from_raw(_section(raw, "analysis")) if is_new or "analysis" in raw
                      else Analysis.upgraded()),
            transcript_view=TranscriptView.from_raw(_section(raw, "transcript_view")),
            agent=Agent.from_raw(_section(raw, "agent")),
            categories=as_categories(raw.get("categories")),
        )

    def to_raw(self) -> dict:
        return {
            "version": self.version,
            "auto_record": self.auto_record.to_raw(),
            "hooks": self.hooks.to_raw(),
            "recording": self.recording.to_raw(),
            "asr": self.asr.to_raw(),
            "llm": self.llm.to_raw(),
            "assist": self.assist.to_raw(),
            "assistant": self.assistant.to_raw(),
            "export": self.export.to_raw(),
            "integrations": self.integrations.to_raw(),
            "ui": self.ui.to_raw(),
            "analysis": self.analysis.to_raw(),
            "transcript_view": self.transcript_view.to_raw(),
            "agent": self.agent.to_raw(),
            "categories": [c.to_raw() for c in self.categories],
        }


def _legacy_notes(assistant: Assistant) -> Path | None:
    """Прежняя «папка заметок» как папка для встреч: notes_dir/notes_subdir.
    Старые ключи читаются только ради этого — окно их больше не показывает."""
    if assistant.notes_dir is None:
        return None
    sub = (assistant.notes_subdir or "").strip()
    return assistant.notes_dir / sub if sub else assistant.notes_dir


def migrate(raw: dict) -> dict:
    """Старый формат → текущая схема, в памяти.

    Главное правило миграции: **у того, кто уже пользуется meet, поведение не
    меняется**. Дефолты новой схемы рассчитаны на человека, который ставит
    приложение впервые (пост-хук ничего не запускает, про регулярные встречи
    ничего не знает), поэтому существующему конфигу мы явным образом
    достраиваем то, что раньше было зашито в коде.

    * v0 — файл без `version`: `post_record_hook` на верхнем уровне, зашитый
      запуск Claude Code в Windows Terminal, окно регулярной встречи 11:00–12:00.
    * v1 — первая схема: то же, но флаг уже в `hooks.post_record`, а окно
      называлось `daily_window`.
    * v2 версии 0.1.0 — без `auto_record.processes`: прежние умолчания.

    Старые ключи из словаря не выбрасываем: `save()` их сохранит, и файл
    останется понятным предыдущей версии кода.
    """
    if not isinstance(raw, dict):
        return {}
    version = raw.get("version")
    if version == SCHEMA_VERSION:
        # v2 0.1.0 без сохранённого списка программ жил на прежних умолчаниях
        # (с Webex) — с ними и остаётся. Эта версия пишет список всегда, так
        # что новые умолчания достаются только новой установке.
        auto_record = _section(raw, "auto_record")
        if "processes" in auto_record:
            return raw
        return {**raw, "auto_record": {**auto_record, "processes": list(HISTORIC_PROCESSES)}}
    migrated = dict(raw)
    hooks = dict(_section(migrated, "hooks"))
    if "post_record_hook" in raw:  # v0
        hooks.setdefault("post_record", raw["post_record_hook"])
    # Пустой конфиг мигрировать не от чего — это новая установка, и ей
    # достаются новые дефолты, а не чужой сценарий из прошлого.
    if raw:
        hooks.setdefault("command", list(HISTORIC_HOOK_COMMAND))
        hooks.setdefault("prompt", HISTORIC_HOOK_PROMPT)
        hooks.setdefault("recurring_prompt", HISTORIC_RECURRING_PROMPT)
        window = hooks.pop("daily_window", None)  # v1
        hooks.setdefault(
            "recurring_window", list(window) if window else list(HISTORIC_RECURRING_WINDOW)
        )
        migrated["hooks"] = hooks
        # Список программ звонков без явного значения — прежние умолчания.
        auto_record = dict(_section(migrated, "auto_record"))
        auto_record.setdefault("processes", list(HISTORIC_PROCESSES))
        migrated["auto_record"] = auto_record
    return migrated


# Уже сообщённые (файл, причина): резидент читает настройки часто, а строка
# о битом файле нужна одна — до исправления файла или новой причины.
_REPORTED: set = set()


def _report_unreadable(target: Path, reason: str) -> None:
    """Битый config.json — дефолты, но не молча: строка в stderr и, для
    config.json этого data dir, в watch.log (журнал резидента: под pythonw
    stderr не видно)."""
    key = (str(target), reason)
    if key in _REPORTED:
        return
    _REPORTED.add(key)
    line = f"настройки: {target} не читается ({reason}) — работаю с настройками по умолчанию"
    if sys.stderr is not None:
        try:
            print(line, file=sys.stderr, flush=True)
        except (OSError, ValueError):
            pass
    try:
        if Path(target).resolve() != paths.config_path().resolve():
            return
        from meet import watch

        watch.WatchLog(watch.default_log_path())(line)
    except Exception:
        pass  # журнал не должен мешать работе


def read_raw(path: Path | None = None) -> dict:
    """Сырое содержимое файла настроек. Нет файла — пустой словарь; мусор —
    тоже, плюс одна строка о нём (см. _report_unreadable)."""
    target = Path(path or paths.config_path())
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as e:
        _report_unreadable(target, f"{type(e).__name__}: {e}")
        return {}
    if not isinstance(data, dict):
        _report_unreadable(target, "ожидался JSON-объект")
        return {}
    return data


def load(path: Path | None = None) -> Settings:
    """Настройки из файла. Файла нет — дефолты.

    На диск не пишет — с одним исключением: токен HF, найденный в config.json
    приложения, переносится в диспетчер учётных данных и из файла стирается
    (см. _migrate_hf_token). Секрет открытым текстом важнее правила."""
    raw = read_raw(path)
    if _is_app_config(path):
        raw = _migrate_hf_token(raw)
    return Settings.from_raw(raw)


def _write_raw(target: Path, data: dict) -> None:
    """Атомарная запись словаря в файл настроек.

    Через временный файл и `os.replace`: резидент читает `config.json` в любой
    момент, и он не должен увидеть половину записи."""
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".json.tmp")
    tmp.write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    os.replace(tmp, target)


# Секции, которых больше нет: при сохранении из файла убираются (остальные
# неизвестные ключи сохраняются). `profiles` — профили людей, убраны в 0.3.2.
RETIRED_SECTIONS = ("profiles",)


def save(settings: Settings, path: Path | None = None) -> None:
    """Записать настройки, сохранив неизвестные ключи из файла (кроме
    RETIRED_SECTIONS)."""
    target = Path(path or paths.config_path())
    with _FILE_LOCK:
        before = read_raw(target)
        merged = {k: v for k, v in before.items() if k not in RETIRED_SECTIONS}
        merged.update(settings.to_raw())
        _keep_default_participant_unset(merged, before)
        _keep_default_terms_unset(merged, before)
        _keep_default_recording_unset(merged, before)
        _keep_default_agy_model_unset(merged, before)
        _keep_default_foreign_model_unset(merged, before)
        # Integrations.to_raw токена не содержит: запасная копия токена
        # (диспетчер недоступен) приходит из файла выше и так и сохраняется.
        # post_record_hook больше не читается (его место — hooks.post_record), но
        # и не удаляется: файл остаётся понятным старой версии кода.
        if "post_record_hook" in merged:
            merged["post_record_hook"] = settings.hooks.post_record
        _write_raw(target, merged)


# Флаги ассистента, чьё значение по умолчанию в файл не пишется.
_UNSET_DEFAULTS = ("participant", "agent_freedom", "agent_mode", "agent_mode_noticed", "voice_buttons")


def _keep_default_participant_unset(merged: dict, before: dict) -> None:
    """`assist.participant`, `assist.agent_freedom`, `assist.agent_mode` и
    `assist.agent_mode_noticed` по умолчанию в файл не пишутся: сохранение
    любой настройки ассистента иначе закрепляло бы в файле значение по
    умолчанию этой версии. Ключ, который в файле уже есть, и значение не по
    умолчанию пишутся как обычно."""
    assist = merged.get("assist")
    had = before.get("assist") if isinstance(before.get("assist"), dict) else {}
    if not isinstance(assist, dict):
        return
    for key in _UNSET_DEFAULTS:
        default = getattr(Assist, key)
        value = assist.get(key)
        if type(value) is type(default) and value == default and key not in had:
            assist.pop(key, None)


# Флаги записи, чьё значение по умолчанию в файл не пишется.
_UNSET_RECORDING_DEFAULTS = ("skip_bluetooth_mic", "mac_capture")


def _keep_default_recording_unset(merged: dict, before: dict) -> None:
    """`recording.skip_bluetooth_mic` и `recording.mac_capture` по умолчанию в
    файл не пишутся, пока их там нет: сохранение любой настройки записи иначе добавляло бы новый ключ
    тому, кто ничего не менял. Ключ, который в файле уже есть, и значение не по
    умолчанию пишутся как обычно."""
    recording = merged.get("recording")
    had = before.get("recording") if isinstance(before.get("recording"), dict) else {}
    if not isinstance(recording, dict):
        return
    for key in _UNSET_RECORDING_DEFAULTS:
        default = getattr(Recording, key)
        value = recording.get(key)
        if type(value) is type(default) and value == default and key not in had:
            recording.pop(key, None)


# Ключи `llm` (0.6.2), которые пустыми в файл не пишутся, пока их там нет.
_UNSET_LLM_EMPTY = ("agy_model", "agy_effort", "codex_model")


def _keep_default_agy_model_unset(merged: dict, before: dict) -> None:
    """`llm.agy_model`, `llm.agy_effort` и `llm.codex_model` (0.6.2) пустыми в
    файл не пишутся, пока их там нет: у того, кто их не настраивал, в файле не
    появляется новый ключ."""
    section = merged.get("llm")
    had = before.get("llm") if isinstance(before.get("llm"), dict) else {}
    if not isinstance(section, dict):
        return
    for key in _UNSET_LLM_EMPTY:
        if section.get(key) == "" and key not in had:
            section.pop(key, None)


def _keep_default_foreign_model_unset(merged: dict, before: dict) -> None:
    """`asr.foreign_model` по умолчанию ("whisper") в файл не пишется, пока
    его там нет: у того, кто Multilingual-v2 не выбирал, нового ключа нет."""
    section = merged.get("asr")
    had = before.get("asr") if isinstance(before.get("asr"), dict) else {}
    if isinstance(section, dict) and section.get("foreign_model") == FOREIGN_WHISPER \
            and "foreign_model" not in had:
        section.pop("foreign_model", None)


def _keep_default_terms_unset(merged: dict, before: dict) -> None:
    """`ui.terms_accepted` не принятых условий ("") в файл не пишется, пока
    его там нет: иначе любая правка окна закрепляла бы «не принимали» как
    явное значение. Ключ, который в файле уже есть, пишется как обычно."""
    ui = merged.get("ui")
    had = before.get("ui") if isinstance(before.get("ui"), dict) else {}
    if isinstance(ui, dict) and ui.get("terms_accepted") == Ui.terms_accepted \
            and "terms_accepted" not in had:
        ui.pop("terms_accepted", None)


def drop_retired(path: Path | None = None) -> bool:
    """Убрать из файла настроек RETIRED_SECTIONS, не трогая остального. →
    было ли что убирать. Файла нет или он не читается — ничего."""
    target = Path(path or paths.config_path())
    with _FILE_LOCK:
        if not target.is_file():
            return False
        raw = read_raw(target)
        if not any(name in raw for name in RETIRED_SECTIONS):
            return False
        _write_raw(target, {k: v for k, v in raw.items() if k not in RETIRED_SECTIONS})
        return True


# --- токен Hugging Face в файле: только запасной путь ------------------------

# Чтение-правка-запись config.json из разных потоков резидента (PATCH из окна,
# миграция при загрузке) — под одним замком, иначе одна правка теряет другую.
_FILE_LOCK = threading.RLock()

MIGRATED_LINE = "токен HF перенесён в диспетчер учётных данных"
KEYRING_UNAVAILABLE_LINE = (
    "диспетчер учётных данных недоступен — токен остаётся в config.json"
)
# Диспетчер не принял токен: до конца процесса не пробуем снова (load зовут
# часто). Строка в журнал — одна на data dir, а не на процесс: иначе каждая
# задача расшифровки (свой подпроцесс) дописывала бы её заново. Отметка —
# файл рядом с журналом; диспетчер заработал — файл стирается.
_MIGRATION_FAILED = False
KEYRING_UNAVAILABLE_MARK = "keyring-unavailable.flag"


def _reset_secret_migration() -> None:
    """Для тестов: забыть, что диспетчер уже отказал."""
    global _MIGRATION_FAILED
    _MIGRATION_FAILED = False


def _is_app_config(path) -> bool:
    """Файл настроек приложения, а не чужой (тест, утилита сравнения)."""
    if path is None:
        return True
    try:
        return Path(path).resolve() == paths.config_path().resolve()
    except OSError:
        return False


def _mark_path() -> Path:
    return paths.data_dir() / KEYRING_UNAVAILABLE_MARK


def _report_keyring_unavailable() -> None:
    """Строка о недоступном диспетчере — один раз, пока он не заработает."""
    mark = _mark_path()
    if mark.exists():
        return
    _log(KEYRING_UNAVAILABLE_LINE)
    try:
        mark.parent.mkdir(parents=True, exist_ok=True)
        mark.write_text("", encoding="utf-8")
    except OSError:
        pass


def keyring_works_again() -> None:
    """Диспетчер принял токен: следующий отказ снова стоит строки в журнале."""
    try:
        _mark_path().unlink(missing_ok=True)
    except OSError:
        pass


def _log(line: str) -> None:
    """Строка в watch.log — журнал резидента (под pythonw stderr не видно)."""
    try:
        from meet import watch

        watch.WatchLog(watch.default_log_path())(line)
    except Exception:
        pass  # журнал не должен мешать работе


def _hf_token_in(raw: dict) -> str:
    value = _section(raw, "integrations").get("hf_token")
    return str(value).strip() if value else ""


def _without_hf_token(raw: dict) -> dict:
    integrations = dict(_section(raw, "integrations"))
    integrations.pop("hf_token", None)
    return {**raw, "integrations": integrations}


def _migrate_hf_token(raw: dict) -> dict:
    """Перенести токен HF из config.json в диспетчер учётных данных.

    Молча: ни уведомлений, ни вопросов — одна строка в watch.log. Диспетчер
    недоступен — файл не трогаем, токен работает оттуда (credentials читает
    его последним), строка в журнале — одна на процесс."""
    global _MIGRATION_FAILED
    if _MIGRATION_FAILED or not _hf_token_in(raw):
        return raw
    from meet import credentials

    with _FILE_LOCK:
        target = paths.config_path()
        current = read_raw(target)
        token = _hf_token_in(current)
        if not token:  # другой поток уже перенёс
            return current
        try:
            # keyring_set читает записанное обратно: поле в файле стираем, только
            # если диспетчер действительно отдаёт тот же токен.
            credentials.keyring_set(token)
        except credentials.Unavailable:
            _MIGRATION_FAILED = True
            _report_keyring_unavailable()
            return raw
        keyring_works_again()
        cleaned = _without_hf_token(current)
        try:
            _write_raw(target, cleaned)
        except OSError:
            # Токен уже в диспетчере; стереть копию не вышло — попробуем при
            # следующей загрузке. Работать это не мешает.
            return raw
    _log(MIGRATED_LINE)
    return cleaned


def drop_hf_token(path: Path | None = None) -> None:
    """Стереть копию токена из файла настроек, если она там есть."""
    target = Path(path or paths.config_path())
    with _FILE_LOCK:
        raw = read_raw(target)
        if "hf_token" in _section(raw, "integrations"):
            _write_raw(target, _without_hf_token(raw))


def write_hf_token(token: str, path: Path | None = None) -> None:
    """Запасной путь: диспетчер недоступен — токен в файл настроек."""
    target = Path(path or paths.config_path())
    with _FILE_LOCK:
        raw = read_raw(target)
        integrations = dict(_section(raw, "integrations"))
        integrations["hf_token"] = token
        _write_raw(target, {**raw, "integrations": integrations})


# Секции, которые умеет обновлять patch(). Выводятся из самой схемы, а не
# перечислены руками: раньше список отставал (integrations добавили в схему, а
# сюда забыли — и токен HF молча не сохранялся). `version` — не секция.
PATCHABLE_SECTIONS = tuple(
    name for name in Settings.__dataclass_fields__ if name not in ("version", "categories")
)


def patch(updates: dict, path: Path | None = None) -> Settings:
    """Точка для UI настроек: частичное обновление по секциям.

    `{"auto_record": {"enabled": True}}` меняет один флаг, не затрагивая
    остальные поля секции. Неизвестные секции игнорируются — валидацию имён
    делает вызывающий (API), а не файл.
    """
    with _FILE_LOCK:
        # Чтение-правка-запись целиком под замком: правило замены из
        # «Исправить…», правка настроек из окна и флаг автозаписи из трея
        # приходят из разных потоков и иначе теряли бы друг друга.
        return _patch(updates, path)


def _patch(updates: dict, path: Path | None) -> Settings:
    updates = _route_hf_token(updates, path)
    current = load(path)
    changed = {}
    for name in PATCHABLE_SECTIONS:
        section_update = updates.get(name)
        if not isinstance(section_update, dict):
            continue
        if name == "export":
            Export.check(section_update, current.export)
        if name == "llm":
            Llm.check(section_update)
        if name == "integrations":
            Integrations.check(section_update, current.integrations)
        if name == "agent":
            Agent.check(section_update)
        if name == "analysis":
            changed[name] = current.analysis.patched(section_update)
            continue
        if name == "asr":
            changed[name] = current.asr.patched(section_update)
            continue
        merged = getattr(current, name).to_raw()
        merged.update(section_update)
        if name == "llm":
            Llm.check_merged(merged)
        if name == "recording":
            merged["former_speaker_names"] = _former_names(current.recording, merged)
        changed[name] = type(getattr(current, name)).from_raw(merged)
    if isinstance(updates.get("categories"), list):
        # Список целиком: порядок — порядок в окне, удалённое просто не пришло.
        changed["categories"] = as_categories(updates["categories"])
    updated = replace(current, **changed) if changed else current
    save(updated, path)
    return updated


def v4_target(asr: "Asr", model: str | None = None) -> str:
    """Модель v4, на которую переходит «Скачать и перейти»: выбранная (`model`)
    или того же вида, что нынешняя v3 (CTC → v4 CTC, иначе v4 RNNT)."""
    if model in V4_MODELS:
        return model
    return V4_OF_V3.get(asr.gigaam_model, DEFAULT_GIGAAM_MODEL)


def switch_to_v4(model: str | None = None, path: Path | None = None, *,
                 only_from: str | None = None) -> "Settings | None":
    """Ответ «Скачать и перейти» после загрузки: модель GigaAM — v4
    (`v4_target`), предложение — "accepted". Готовые записи не трогает.
    `only_from` — модель, с которой начался переход: пользователь за время
    загрузки выбрал другую — его выбор остаётся, → None."""
    with _FILE_LOCK:
        current = load(path)
        if only_from is not None and current.asr.gigaam_model != only_from:
            return None
        asr = replace(current.asr, gigaam_model=v4_target(current.asr, model), v4_offer=V4_ACCEPTED)
        updated = replace(current, asr=asr)
        save(updated, path)
        return updated


def decline_v4_offer(path: Path | None = None) -> "Settings":
    """«Не сейчас»: модель прежняя, предложение больше не показывается. Уже
    принятое не отменяет."""
    with _FILE_LOCK:
        current = load(path)
        if current.asr.v4_offer == V4_ACCEPTED:
            return current
        updated = replace(current, asr=replace(current.asr, v4_offer=V4_DECLINED))
        save(updated, path)
        return updated


# Сколько прежних имён владельца помнить.
FORMER_NAMES_MAX = 10


def _former_names(current: "Recording", merged: dict) -> list[str]:
    """Сменилось имя владельца — прежнее в список прежних (окно его не шлёт и
    стереть не может): реплики старых записей подписаны им."""
    former = list(current.former_speaker_names)
    new = str(merged.get("speaker_name") or "").strip() or "Вы"
    if new != current.speaker_name and current.speaker_name != "Вы":
        former.append(current.speaker_name)
    out = [x for x in dict.fromkeys(former) if x != new]
    return out[-FORMER_NAMES_MAX:]


def _route_hf_token(updates: dict, path: Path | None) -> dict:
    """`integrations.hf_token` из PATCH уходит в диспетчер учётных данных, а
    не в файл: окно настроек до мастера токена шлёт его именно так.

    Пустая строка — ничего не делать: прежнее окно шлёт поле пустым, просто
    не показав сохранённый токен, и стирать из-за этого секрет нельзя.
    Забыть токен — только явно, `DELETE /hf/token`."""
    integrations = updates.get("integrations") if isinstance(updates, dict) else None
    if not isinstance(integrations, dict) or "hf_token" not in integrations:
        return updates
    from meet import credentials

    rest = dict(integrations)
    token = str(rest.pop("hf_token") or "").strip()
    if token:
        credentials.set_hf_token(token, path)
    return {**updates, "integrations": rest}


# «Изменено» и «Сбросить раздел» (окно): ключи, которые не сбрасываются и не
# помечаются никогда, даже если о них попросили. Согласия и история (ответ на
# предложение анализа, условия, мастер первого запуска, однократная строка об
# автомоде, прежние имена владельца), ключи с умолчанием по истории
# пользователя (провайдер, тема), закрытые от ассистента папки, режим
# «подтверждать каждое действие» и расширенные возможности ассистента (сброс
# не даёт агенту больше прав), параметры запуска агента (в переменных
# окружения бывают ключи API) и токен. Пути и категории — ниже, по виду поля.
RESET_PROTECTED = frozenset({
    "analysis.consent", "analysis.auto", "asr.v4_offer",
    "ui.terms_accepted", "ui.wizard_done", "ui.theme",
    "llm.provider",
    "assist.kb_exclude", "assist.agent_mode", "assist.agent_mode_noticed", "assist.agent_freedom",
    "recording.former_speaker_names",
    "agent.launch",
    "integrations.hf_token",
})
# Имя ключа похоже на секрет — не участвует, даже если такой ключ появится.
_SECRET_NAME = re.compile(r"token|secret|password|api_?key", re.IGNORECASE)


def resettable(key) -> bool:
    """Ключ `секция.ключ` можно вернуть к умолчанию и пометить «изменено»:
    известный ключ известной секции, не из RESET_PROTECTED, не путь и не
    секрет. Категории — не секция (список целиком) и не сбрасываются."""
    if not isinstance(key, str) or key.count(".") != 1:
        return False
    group, name = key.split(".")
    if group not in PATCHABLE_SECTIONS or key in RESET_PROTECTED or _SECRET_NAME.search(name):
        return False
    section = Settings.__dataclass_fields__[group].type
    spec = getattr(section, "__dataclass_fields__", {}).get(name)
    return spec is not None and "Path" not in str(spec.type) and name in getattr(Settings(), group).to_raw()


def defaults_for(keys, path: Path | None = None) -> dict:
    """Умолчания этого пользователя для ключей раздела и какие из ключей от них
    отличаются: {"defaults": {секция: {ключ: значение}}, "changed": [ключ]}.

    Умолчание зависит от истории (новая установка или обновление, ответ на
    предложение анализа, хук после записи…), поэтому это не умолчание кода:
    копия настроек пользователя без этих ключей — история и согласия в ней
    остаются, — перечитанная через `Settings.from_raw`. Ключи, которые
    `resettable` не пропускает, молча не участвуют. Файл не пишется (и токен
    не переносится): только `read_raw`."""
    wanted = [k for k in dict.fromkeys(k for k in keys if isinstance(k, str)) if resettable(k)]
    raw = read_raw(path)
    stripped = {name: dict(value) if isinstance(value, dict) else value for name, value in raw.items()}
    for key in wanted:
        group, name = key.split(".")
        if isinstance(stripped.get(group), dict):
            stripped[group].pop(name, None)
    current = Settings.from_raw(raw).to_raw()
    base = Settings.from_raw(stripped).to_raw()
    defaults: dict = {}
    changed = []
    for key in wanted:
        group, name = key.split(".")
        defaults.setdefault(group, {})[name] = base[group][name]
        if current[group][name] != base[group][name]:
            changed.append(key)
    return {"defaults": defaults, "changed": changed}
