import sys
import json
from dataclasses import replace
from pathlib import Path

import pytest

from meet import paths, settings, watch

windows_only = pytest.mark.skipif(sys.platform != "win32", reason="поведение Windows")


def _write(path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


@windows_only
def test_defaults_without_file(tmp_path):
    cfg = settings.load(tmp_path / "нет.json")
    assert cfg.version == settings.SCHEMA_VERSION
    assert cfg.auto_record.enabled is False
    assert cfg.auto_record.processes == list(settings.DEFAULT_PROCESSES)
    assert cfg.hooks.post_record is False
    assert cfg.asr.backend == "faster-whisper"
    assert cfg.llm.provider == "auto"
    assert cfg.assistant.knowledge_dir is None


def test_fresh_install_runs_nothing_after_recording(tmp_path):
    """Новый пользователь не должен получить чужой сценарий: команда пуста, про
    регулярные встречи ничего не известно."""
    cfg = settings.load(tmp_path / "нет.json")
    assert cfg.hooks.command == ()
    assert cfg.hooks.recurring_window is None
    assert "скилл" not in cfg.hooks.prompt


def test_default_processes_are_conferencing_clients_only():
    """Мессенджеры сюда не входят намеренно: они постоянно проигрывают звуки
    уведомлений, а «что-то воспроизводится» детектор читает как звонок."""
    assert "Dion.exe" in settings.DEFAULT_PROCESSES
    assert "Zoom.exe" in settings.DEFAULT_PROCESSES
    for chat in ("Slack.exe", "Discord.exe", "Telegram.exe"):
        assert chat not in settings.DEFAULT_PROCESSES


def test_default_processes_are_a_neutral_common_set():
    """Новому пользователю — распространённые клиенты конференций (Zoom, Teams,
    Телемост, Dion), без привязки к чьему-то рабочему набору."""
    assert set(settings.DEFAULT_PROCESSES) == {
        "Zoom.exe", "Teams.exe", "ms-teams.exe",
        "YandexTelemost.exe", "Telemost.exe", "Dion.exe",
    }


def test_stored_process_list_is_kept_as_is(tmp_path):
    """Сохранённый список не подменяется новыми умолчаниями — даже если в нём
    программа, которой в умолчаниях больше нет."""
    f = tmp_path / "config.json"
    _write(f, {"version": 2, "auto_record": {"processes": ["Dion.exe", "Webex.exe"]}})
    assert settings.load(f).auto_record.processes == ["Dion.exe", "Webex.exe"]


def test_old_config_without_processes_keeps_the_historic_defaults(tmp_path):
    """Старый конфиг без списка программ жил на прежних умолчаниях — с ними и
    остаётся: у того, кто уже пользуется meet, поведение не меняется."""
    f = tmp_path / "config.json"
    _write(f, {"post_record_hook": False})
    assert settings.load(f).auto_record.processes == list(settings.HISTORIC_PROCESSES)
    assert "Webex.exe" in settings.HISTORIC_PROCESSES


def test_v2_config_of_version_010_without_processes_keeps_the_old_defaults(tmp_path):
    """Конфиг 0.1.0 уже v2, но без сохранённого списка программ:
    у него тоже остаются прежние умолчания, Webex в том числе."""
    f = tmp_path / "config.json"
    _write(f, {"version": 2, "auto_record": {"enabled": True}, "ui": {"wizard_done": True}})
    assert settings.load(f).auto_record.processes == list(settings.HISTORIC_PROCESSES)
    _write(f, {"version": 2, "recording": {"speaker_name": "Вы"}})
    assert settings.load(f).auto_record.processes == list(settings.HISTORIC_PROCESSES)


@windows_only
def test_config_saved_by_this_version_keeps_the_new_defaults(tmp_path):
    f = tmp_path / "config.json"
    settings.patch({"ui": {"wizard_done": True}}, f)
    raw = json.loads(f.read_text(encoding="utf-8"))
    assert raw["auto_record"]["processes"] == list(settings.DEFAULT_PROCESSES)
    assert settings.load(f).auto_record.processes == list(settings.DEFAULT_PROCESSES)


def test_historic_hook_prompts_name_no_particular_setup():
    """Миграционные тексты хука — без чужих скиллов и личных сценариев."""
    for text in (settings.HISTORIC_HOOK_PROMPT, settings.HISTORIC_RECURRING_PROMPT):
        assert "скилл" not in text and "my-plugin" not in text


def test_v0_config_keeps_the_historic_hook(tmp_path):
    """Тот, кто уже пользовался хуком, ничего не теряет: миграция достраивает
    команду и окно, которые раньше были зашиты в коде."""
    f = tmp_path / "config.json"
    _write(f, {"post_record_hook": True})
    hooks = settings.load(f).hooks
    assert hooks.post_record is True
    assert hooks.command == settings.HISTORIC_HOOK_COMMAND
    assert hooks.recurring_window == settings.HISTORIC_RECURRING_WINDOW
    assert hooks.prompt == settings.HISTORIC_HOOK_PROMPT


def test_v1_daily_window_becomes_recurring(tmp_path):
    f = tmp_path / "config.json"
    _write(f, {"version": 1, "hooks": {"post_record": True,
                                       "daily_window": ["09:30", "10:00"]}})
    hooks = settings.load(f).hooks
    assert hooks.recurring_window == ("09:30", "10:00")


def test_hook_command_may_be_a_string(tmp_path):
    f = tmp_path / "config.json"
    _write(f, {"version": 2, "hooks": {"command": 'notepad "{folder}"'}})
    assert settings.load(f).hooks.command == ("notepad", '"{folder}"')


def test_speaker_name_defaults_and_overrides(tmp_path):
    assert settings.load(tmp_path / "нет.json").recording.speaker_name == "Вы"
    f = tmp_path / "config.json"
    _write(f, {"recording": {"speaker_name": "Алексей"}})
    assert settings.load(f).recording.speaker_name == "Алексей"


def test_gpu_marker_can_be_turned_off(tmp_path):
    assert settings.load(tmp_path / "нет.json").integrations.gpu_marker is True
    f = tmp_path / "config.json"
    _write(f, {"integrations": {"gpu_marker": False}})
    assert settings.load(f).integrations.gpu_marker is False


def test_auto_record_defaults_match_watch_constants():
    """Дефолты продублированы в settings (watch.py импортирует winreg и потому
    Windows-only) — расхождение поймать здесь, а не в проде."""
    assert settings.DEFAULT_GRACE_MIN * 60 == watch.GRACE_S
    assert settings.DEFAULT_POLL_S == watch.POLL_S


def test_garbage_values_fall_back_to_defaults(tmp_path):
    f = tmp_path / "config.json"
    _write(f, {
        "auto_record": {
            "enabled": "false",          # строка не должна стать True
            "processes": "Teams.exe",    # одна строка — список из неё
            "grace_minutes": "нет",
            "poll_seconds": -5,
        },
        "asr": {"backend": "опечатка"},
        "llm": {"provider": "gpt"},  # есть секции — это не новый конфиг
    })
    cfg = settings.load(f)
    assert cfg.auto_record.enabled is False
    assert cfg.auto_record.processes == ["Teams.exe"]
    assert cfg.auto_record.grace_minutes == settings.DEFAULT_GRACE_MIN
    assert cfg.auto_record.poll_seconds == settings.DEFAULT_POLL_S
    assert cfg.asr.backend == "faster-whisper"
    assert cfg.llm.provider == "claude-code"


def test_broken_json_is_not_fatal(tmp_path):
    """Резидент запускается под pythonw: исключение здесь означало бы трей без
    иконки и без журнала."""
    f = tmp_path / "config.json"
    f.write_text("{ это не json", encoding="utf-8")
    assert settings.load(f).auto_record.enabled is False


def test_migrates_v0_post_record_hook(tmp_path):
    f = tmp_path / "config.json"
    _write(f, {"post_record_hook": True, "auto_record": {"enabled": True}})
    cfg = settings.load(f)
    assert cfg.hooks.post_record is True
    assert cfg.auto_record.enabled is True


def test_load_never_writes_file(tmp_path):
    """Ручные правки не должны исчезать из-за того, что их прочитали."""
    f = tmp_path / "config.json"
    _write(f, {"post_record_hook": True, "мой_ключ": 1})
    before = f.read_text(encoding="utf-8")
    settings.load(f)
    assert f.read_text(encoding="utf-8") == before


def test_save_keeps_unknown_keys(tmp_path):
    f = tmp_path / "config.json"
    _write(f, {"post_record_hook": False, "экспериментальный_ключ": {"a": 1}})
    cfg = settings.load(f)
    settings.save(replace(cfg, hooks=settings.Hooks(post_record=True)), f)
    raw = json.loads(f.read_text(encoding="utf-8"))
    assert raw["экспериментальный_ключ"] == {"a": 1}
    assert raw["hooks"]["post_record"] is True
    # старый ключ остаётся в согласии с новым: файл понятен прежней версии кода
    assert raw["post_record_hook"] is True
    assert raw["version"] == settings.SCHEMA_VERSION


def test_patch_updates_one_field(tmp_path):
    f = tmp_path / "config.json"
    _write(f, {"auto_record": {"enabled": False, "processes": ["Zoom.exe"]}})
    cfg = settings.patch({"auto_record": {"enabled": True}}, f)
    assert cfg.auto_record.enabled is True
    assert cfg.auto_record.processes == ["Zoom.exe"]  # соседнее поле не потеряно
    assert settings.load(f).auto_record.enabled is True


def test_patch_ignores_unknown_section(tmp_path):
    f = tmp_path / "config.json"
    cfg = settings.patch({"чепуха": {"a": 1}}, f)
    assert cfg.auto_record.enabled is False


def test_save_is_atomic_leaves_no_temp(tmp_path):
    f = tmp_path / "config.json"
    settings.save(settings.Settings(), f)
    assert f.exists()
    assert list(tmp_path.glob("*.tmp")) == []


def test_recordings_and_voices_fall_back_to_paths(tmp_path):
    cfg = settings.load(tmp_path / "нет.json")
    assert cfg.recording.recordings == paths.default_recordings_dir()
    assert cfg.recording.voices == paths.default_voices_dir()


def test_explicit_dirs_win(tmp_path):
    f = tmp_path / "config.json"
    _write(f, {"recording": {"out_dir": str(tmp_path / "rec"),
                             "voices_dir": str(tmp_path / "voices")}})
    cfg = settings.load(f)
    assert cfg.recording.recordings == tmp_path / "rec"
    assert cfg.recording.voices == tmp_path / "voices"


def test_vault_inherits_env_when_absent(tmp_path, monkeypatch):
    """Нынешние запуски задают хранилище через MEET_VAULT — они не должны
    перестать работать из-за появления настройки."""
    monkeypatch.setenv("MEET_VAULT", str(tmp_path / "vault"))
    assert settings.load(tmp_path / "нет.json").assist.vault == tmp_path / "vault"


def test_file_vault_wins_over_env(tmp_path, monkeypatch):
    monkeypatch.setenv("MEET_VAULT", str(tmp_path / "env"))
    f = tmp_path / "config.json"
    _write(f, {"assist": {"vault": str(tmp_path / "file")}})
    assert settings.load(f).assist.vault == tmp_path / "file"


def test_roundtrip_through_file(tmp_path):
    f = tmp_path / "config.json"
    original = settings.Settings(
        auto_record=settings.AutoRecord(enabled=True, processes=["Teams.exe"],
                                       grace_minutes=5.0, poll_seconds=1.0),
        asr=settings.Asr(backend="whisper.cpp", model="ggml-large-v3", align=False),
        llm=settings.Llm(provider="openai-compatible", local_model="qwen2.5-7b"),
    )
    settings.save(original, f)
    loaded = settings.load(f)
    assert loaded.auto_record == original.auto_record
    assert loaded.asr == original.asr
    assert loaded.llm == original.llm


def test_patch_covers_every_section_of_the_schema():
    """Список patchable-секций выводится из схемы, а не перечислен руками:
    иначе новая секция молча не сохраняется (так было с integrations/hf_token)."""
    from dataclasses import fields

    # categories — не секция, а список: patch() заменяет его целиком (ниже).
    schema = {f.name for f in fields(settings.Settings)} - {"version", "categories"}
    assert set(settings.PATCHABLE_SECTIONS) == schema


def test_patch_saves_integrations(tmp_path):
    f = tmp_path / "config.json"
    cfg = settings.patch({"integrations": {"gpu_marker": False}}, f)
    assert cfg.integrations.gpu_marker is False
    assert settings.load(f).integrations.gpu_marker is False


def test_patch_sends_hf_token_to_credentials_not_file(tmp_path, memory_keyring):
    """Токен из PATCH уходит в диспетчер учётных данных; в файл — нет."""
    f = tmp_path / "config.json"
    settings.patch({"integrations": {"hf_token": "hf_secret", "gpu_marker": False}}, f)
    assert memory_keyring.store[("meet", "huggingface")] == "hf_secret"
    assert "hf_secret" not in f.read_text(encoding="utf-8")
    assert settings.load(f).integrations.gpu_marker is False


def test_asr_device_and_cpu_model_defaults_and_roundtrip():
    from meet.asr import CPU_MODEL_NAME

    cfg = settings.Settings.from_raw({"version": settings.SCHEMA_VERSION})
    assert cfg.asr.device == "auto"
    assert cfg.asr.cpu_model == CPU_MODEL_NAME
    raw = cfg.to_raw()
    assert raw["asr"]["device"] == "auto"
    again = settings.Settings.from_raw(
        {"version": settings.SCHEMA_VERSION,
         "asr": {"device": "cpu", "cpu_model": "medium"}})
    assert again.asr.device == "cpu" and again.asr.cpu_model == "medium"
    assert settings.Settings.from_raw(
        {"version": settings.SCHEMA_VERSION,
         "asr": {"device": "gpu!"}}).asr.device == "auto"


def test_voice_threshold_default_matches_calibration_and_is_clamped(tmp_path):
    from meet import voices

    cfg = settings.Settings.from_raw({"version": settings.SCHEMA_VERSION})
    assert cfg.asr.voice_threshold == voices.THRESHOLD == settings.VOICE_THRESHOLD
    assert cfg.to_raw()["asr"]["voice_threshold"] == 0.75
    raw = lambda v: settings.Settings.from_raw({"asr": {"voice_threshold": v}}).asr.voice_threshold  # noqa: E731
    assert raw(0.8) == 0.8
    assert raw(0.1) == 0.5 and raw(2) == 0.95
    assert raw("мусор") == 0.75 and raw(True) == 0.75 and raw(None) == 0.75
    f = tmp_path / "config.json"
    assert settings.patch({"asr": {"voice_threshold": 0.7}}, f).asr.voice_threshold == 0.7
    assert settings.load(f).asr.voice_threshold == 0.7


def test_mic_speakers_and_dedupe_flags_default_on_and_roundtrip(tmp_path):
    """«Разделять микрофон на спикеров» и «Убирать дубли соседа и эхо»: по
    умолчанию включены (и у обновившегося пользователя без этих ключей),
    строковое "false" из правленного руками конфига — выключено, patch меняет
    один флаг."""
    cfg = settings.Settings.from_raw({"version": settings.SCHEMA_VERSION})
    assert cfg.asr.mic_speakers is True and cfg.asr.mic_dedupe is True
    raw = cfg.to_raw()["asr"]
    assert raw["mic_speakers"] is True and raw["mic_dedupe"] is True
    off = settings.Settings.from_raw({"asr": {"mic_speakers": "false", "mic_dedupe": None}}).asr
    assert off.mic_speakers is False and off.mic_dedupe is True
    f = tmp_path / "config.json"
    assert settings.patch({"asr": {"mic_dedupe": False}}, f).asr.mic_dedupe is False
    again = settings.load(f).asr
    assert again.mic_dedupe is False and again.mic_speakers is True


def test_live_mic_dedupe_defaults_off_and_roundtrips(tmp_path):
    """Дубли соседа в живой ленте — пока выключены по умолчанию (на живом
    звуке не проверены), включаются ключом в конфиге."""
    cfg = settings.Settings.from_raw({"version": settings.SCHEMA_VERSION})
    assert cfg.asr.live_mic_dedupe is False
    assert cfg.to_raw()["asr"]["live_mic_dedupe"] is False
    f = tmp_path / "config.json"
    assert settings.patch({"asr": {"live_mic_dedupe": True}}, f).asr.live_mic_dedupe is True
    assert settings.load(f).asr.live_mic_dedupe is True


def test_auto_transcribe_default_for_new_user():
    assert settings.Settings.from_raw({}).recording.auto_transcribe is True


def test_auto_transcribe_off_when_claude_hook_is_on():
    """У того, кто уже расшифровывает через хук Claude, второй автоматической
    расшифровки быть не должно — поведение не меняется без его выбора."""
    cfg = settings.Settings.from_raw({"hooks": {"post_record": True}})
    assert cfg.recording.auto_transcribe is False
    explicit = settings.Settings.from_raw(
        {"hooks": {"post_record": True}, "recording": {"auto_transcribe": True}})
    assert explicit.recording.auto_transcribe is True


def test_auto_transcribe_rule_for_current_version_config():
    v = settings.SCHEMA_VERSION
    cfg = settings.Settings.from_raw({"version": v, "hooks": {"post_record": True}})
    assert cfg.recording.auto_transcribe is False
    explicit = settings.Settings.from_raw(
        {"version": v, "hooks": {"post_record": True},
         "recording": {"auto_transcribe": True}})
    assert explicit.recording.auto_transcribe is True
    assert settings.Settings.from_raw({"version": v}).recording.auto_transcribe is True


def test_auto_transcribe_off_for_legacy_v0_top_level_hook():
    cfg = settings.Settings.from_raw({"post_record_hook": True})
    assert cfg.recording.auto_transcribe is False
    assert settings.Settings.from_raw(cfg.to_raw()).recording.auto_transcribe is False


def test_ui_defaults_notify_everything_and_wizard_not_done():
    cfg = settings.Settings.from_raw({"version": settings.SCHEMA_VERSION})
    assert cfg.ui.notifications == "all"
    assert cfg.ui.wizard_done is False
    assert cfg.to_raw()["ui"] == {
        "notifications": "all", "wizard_done": False,
        # Конфиг с version — обновившийся пользователь: окно остаётся тёмным.
        "theme": "dark", "aurora": "violet", "aurora_style": "glow", "motion": True,
        "terms_accepted": "", "live_session_bar": True,
    }


# --- условия использования (ui.terms_accepted) --------------------------------


@pytest.mark.parametrize("raw", [
    {},
    {"version": settings.SCHEMA_VERSION, "ui": {"wizard_done": True, "theme": "light"}},
    {"version": 2, "auto_record": {"enabled": True}},
    {"post_record_hook": True},
])
def test_terms_not_accepted_for_new_and_upgraded_users(raw):
    """Условия ещё никто не принимал: и новая установка, и обновившийся
    пользователь увидят их один раз."""
    assert settings.Settings.from_raw(raw).ui.terms_accepted == ""


def test_terms_accepted_roundtrip_through_patch(tmp_path):
    f = tmp_path / "config.json"
    patched = settings.patch({"ui": {"terms_accepted": "2026-10-08"}}, f)
    assert patched.ui.terms_accepted == "2026-10-08"
    assert patched.to_raw()["ui"]["terms_accepted"] == "2026-10-08"
    assert settings.load(f).ui.terms_accepted == "2026-10-08"
    # Правка другой настройки окна не сбрасывает согласие.
    assert settings.patch({"ui": {"theme": "light"}}, f).ui.terms_accepted == "2026-10-08"
    raw = json.loads(f.read_text(encoding="utf-8"))
    assert raw["ui"]["terms_accepted"] == "2026-10-08"


def test_terms_not_written_to_file_while_default(tmp_path):
    f = tmp_path / "config.json"
    settings.patch({"ui": {"theme": "light"}}, f)
    raw = json.loads(f.read_text(encoding="utf-8"))
    assert "terms_accepted" not in raw["ui"]
    settings.save(settings.Settings(), f)
    assert "terms_accepted" not in json.loads(f.read_text(encoding="utf-8"))["ui"]
    # Но GET /settings отдаёт ключ всегда: окну не гадать об отсутствии.
    assert settings.load(f).to_raw()["ui"]["terms_accepted"] == ""


def test_terms_already_in_file_stays_even_if_cleared(tmp_path):
    """Ключ, который в файле уже есть, пишется как обычно — и пустым тоже."""
    f = tmp_path / "config.json"
    settings.patch({"ui": {"terms_accepted": "2026-10-08"}}, f)
    settings.patch({"ui": {"terms_accepted": ""}}, f)
    raw = json.loads(f.read_text(encoding="utf-8"))
    assert raw["ui"]["terms_accepted"] == ""
    assert settings.load(f).ui.terms_accepted == ""


@pytest.mark.parametrize("value, expected", [
    (None, ""), (True, ""), (20261008, ""), (["2026-10-08"], ""),
    (" 2026-10-08 ", "2026-10-08"), ("x" * 200, ""),
])
def test_terms_accepted_garbage_reads_as_not_accepted(value, expected):
    cfg = settings.Settings.from_raw(
        {"version": settings.SCHEMA_VERSION, "ui": {"terms_accepted": value}})
    assert cfg.ui.terms_accepted == expected


def test_new_install_follows_system_theme():
    cfg = settings.Settings.from_raw({})
    assert cfg.ui.theme == "system"
    assert cfg.ui.aurora == "violet"
    assert cfg.ui.aurora_style == "glow"
    assert cfg.ui.motion is True


@pytest.mark.parametrize("raw", [
    {"hooks": {"post_record": False}},
    {"llm": {"provider": "claude"}},
    {"assist": {}},
    {"auto_record": {"enabled": False}},
    {"post_record_hook": False},
])
def test_legacy_unversioned_config_with_old_section_stays_dark(raw):
    # Конфиг без version, но с секцией прежней версии — обновившийся, не новая установка.
    assert settings.Settings.from_raw(raw).ui.theme == "dark"


def test_upgraded_user_stays_dark_until_he_changes_it(tmp_path):
    f = tmp_path / "config.json"
    f.write_text(json.dumps({"version": settings.SCHEMA_VERSION,
                             "ui": {"notifications": "important"}}), encoding="utf-8")
    assert settings.load(f).ui.theme == "dark"
    # Любое сохранение не меняет решения, явный выбор — сохраняется.
    assert settings.patch({"ui": {"notifications": "off"}}, f).ui.theme == "dark"
    assert settings.patch({"ui": {"theme": "light"}}, f).ui.theme == "light"
    assert settings.load(f).ui.theme == "light"


def test_ui_appearance_roundtrip_through_file(tmp_path):
    f = tmp_path / "config.json"
    settings.save(settings.Settings(), f)
    patched = settings.patch(
        {"ui": {"theme": "system", "aurora": "amber", "aurora_style": "waves", "motion": False}}, f)
    assert (patched.ui.theme, patched.ui.aurora, patched.ui.aurora_style, patched.ui.motion) == (
        "system", "amber", "waves", False)
    assert settings.load(f).ui == patched.ui


def test_ui_appearance_invalid_values_fall_back_to_defaults():
    cfg = settings.Settings.from_raw(
        {"version": settings.SCHEMA_VERSION,
         "ui": {"theme": "розовая", "aurora": "pink", "aurora_style": 3, "motion": "false"}})
    assert cfg.ui.theme == "dark"  # обновившийся: умолчание — тёмная
    assert cfg.ui.aurora == "violet"
    assert cfg.ui.aurora_style == "glow"
    # as_flag: строка "false" из правленного руками файла — это False.
    assert cfg.ui.motion is False
    garbage = settings.Settings.from_raw(
        {"version": settings.SCHEMA_VERSION, "ui": {"motion": None}})
    assert garbage.ui.motion is True
    fresh = settings.Settings.from_raw({"ui": {"theme": "розовая"}})
    assert fresh.ui.theme == "system"  # нет version и старых секций — новая установка


def test_ui_roundtrip_through_file(tmp_path):
    f = tmp_path / "config.json"
    original = settings.Settings(
        ui=settings.Ui(notifications="important", wizard_done=True))
    settings.save(original, f)
    assert settings.load(f).ui == original.ui
    patched = settings.patch({"ui": {"notifications": "off"}}, f)
    assert patched.ui == settings.Ui(notifications="off", wizard_done=True)
    assert settings.load(f).ui.notifications == "off"


def test_ui_invalid_values_fall_back_to_defaults():
    cfg = settings.Settings.from_raw(
        {"version": settings.SCHEMA_VERSION,
         "ui": {"notifications": "громко", "wizard_done": "false"}})
    assert cfg.ui.notifications == "all"
    assert cfg.ui.wizard_done is False
    garbage = settings.Settings.from_raw(
        {"version": settings.SCHEMA_VERSION, "ui": ["не", "словарь"]})
    # С version — обновившийся: умолчание темы «тёмная», не «системная».
    assert garbage.ui == settings.Ui(theme="dark")
    padded = settings.Settings.from_raw(
        {"version": settings.SCHEMA_VERSION, "ui": {"notifications": " off "}})
    assert padded.ui.notifications == "off"


# --- ассистент: провайдер и папки -------------------------------------------


def test_new_config_gets_auto_provider_and_no_folders(monkeypatch):
    monkeypatch.delenv("MEET_VAULT", raising=False)
    cfg = settings.Settings.from_raw({})
    assert cfg.llm.provider == "auto"
    assert cfg.assistant.knowledge_dir is None
    assert cfg.assistant.notes_dir is None
    assert cfg.assistant.notes_subdir == "Встречи"
    assert settings.LLM_PROVIDERS == ("auto", "claude-code", "codex", "opencode", "agy", "openai-compatible")


def test_first_run_without_llm_sections_is_new():
    cfg = settings.Settings.from_raw({"asr": {"model": "x"}, "ui": {"wizard_done": True}})
    assert cfg.llm.provider == "auto"


def test_v2_config_without_provider_keeps_claude_code():
    cfg = settings.Settings.from_raw({"version": 2, "llm": {"model": "sonnet"}})
    assert cfg.llm.provider == "claude-code"
    assert settings.Settings.from_raw({"version": 2}).llm.provider == "claude-code"


def test_legacy_config_without_version_keeps_claude_code():
    cfg = settings.Settings.from_raw({"auto_record": {"enabled": True}})
    assert cfg.llm.provider == "claude-code"


def test_explicit_provider_is_kept():
    for name in ("codex", "opencode", "auto", "openai-compatible"):
        raw = {"version": 2, "llm": {"provider": name}}
        assert settings.Settings.from_raw(raw).llm.provider == name


def test_unknown_provider_falls_back_by_config_age():
    assert settings.Settings.from_raw({"llm": {"provider": "gpt"}}).llm.provider == "claude-code"
    assert settings.Settings.from_raw(
        {"version": 2, "llm": {"provider": "gpt"}}
    ).llm.provider == "claude-code"
    assert settings.Settings.from_raw({"asr": {}, "llm": "мусор"}).llm.provider == "claude-code"
    # новый конфиг: нет ни version, ни llm/assist/hooks/auto_record
    assert settings.Llm.from_raw({"provider": "gpt"}, default_provider="auto").provider == "auto"


def test_vault_migrates_into_both_assistant_folders():
    cfg = settings.Settings.from_raw({"version": 2, "assist": {"vault": "C:/vault"}})
    assert cfg.assistant.knowledge_dir == Path("C:/vault")
    assert cfg.assistant.notes_dir == Path("C:/vault")
    assert cfg.assistant.notes_subdir == ""


def test_explicit_assistant_folders_win_over_vault():
    cfg = settings.Settings.from_raw({
        "version": 2,
        "assist": {"vault": "C:/vault"},
        "assistant": {"knowledge_dir": "C:/kb", "notes_dir": "C:/notes",
                      "notes_subdir": "Звонки"},
    })
    assert cfg.assistant.knowledge_dir == Path("C:/kb")
    assert cfg.assistant.notes_dir == Path("C:/notes")
    assert cfg.assistant.notes_subdir == "Звонки"


def test_assistant_roundtrip_and_cleared_folder_stays_cleared(tmp_path):
    f = tmp_path / "config.json"
    original = settings.Settings(
        assistant=settings.Assistant(knowledge_dir=Path("C:/kb"), notes_dir=None,
                                     notes_subdir=""),
    )
    assert settings.Settings.from_raw(original.to_raw()).assistant == original.assistant
    settings.save(original, f)
    assert settings.load(f).assistant == original.assistant
    # явный None не воскрешается из assist.vault
    raw = {"version": 2, "assist": {"vault": "C:/v"},
           "assistant": {"knowledge_dir": None, "notes_dir": None, "notes_subdir": "Встречи"}}
    assert settings.Settings.from_raw(raw).assistant.knowledge_dir is None


def test_patch_assistant_section(tmp_path):
    f = tmp_path / "config.json"
    updated = settings.patch({"assistant": {"notes_subdir": "Заметки"}}, f)
    assert updated.assistant.notes_subdir == "Заметки"
    assert settings.load(f).assistant.notes_subdir == "Заметки"


def test_patch_takes_what_the_assistant_settings_window_sends(tmp_path):
    """Раздел «Ассистент» шлёт только изменённые ключи llm/assist/assistant;
    явный null очищает папку и имя локальной модели, соседние ключи целы."""
    f = tmp_path / "config.json"
    settings.patch({"llm": {"provider": "codex", "local_model": "qwen3"},
                    "assistant": {"knowledge_dir": str(tmp_path)}}, f)
    updated = settings.patch({
        "llm": {"provider": "openai-compatible", "local_model": None,
                "base_url": "http://127.0.0.1:11434/v1"},
        "assist": {"window_seconds": 30},
        "assistant": {"knowledge_dir": None, "notes_dir": str(tmp_path)},
    }, f)
    loaded = settings.load(f)
    assert loaded == updated
    assert loaded.llm.provider == "openai-compatible"
    assert loaded.llm.local_model is None
    assert loaded.llm.base_url == "http://127.0.0.1:11434/v1"
    assert loaded.llm.model == "sonnet"
    assert loaded.assist.window_seconds == 30.0
    assert loaded.assistant.knowledge_dir is None
    assert loaded.assistant.notes_dir == tmp_path
    assert loaded.assistant.notes_subdir == "Встречи"


def test_broken_config_is_reported_once_with_file_and_reason(tmp_path, monkeypatch, capsys):
    """Битый config.json — по-прежнему дефолты, но не молча: одна строка в
    stderr и в watch.log (журнал резидента) с файлом и причиной."""
    from meet import settings

    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setenv("MEET_DATA_DIR", str(data))
    monkeypatch.setattr(settings, "_REPORTED", set())
    path = data / "config.json"
    path.write_text("{битый", encoding="utf-8")
    assert settings.read_raw() == {}
    assert settings.load().auto_record.enabled is False
    assert settings.read_raw() == {}  # резидент читает часто — без спама
    err = capsys.readouterr().err
    assert err.count(str(path)) == 1 and "по умолчанию" in err
    log = (data / "watch.log").read_text(encoding="utf-8")
    assert log.count(str(path)) == 1


def test_broken_explicit_config_is_reported_to_stderr_only(tmp_path, monkeypatch, capsys):
    """Чужой файл (не config.json этого data dir) — только stderr: журнал
    резидента не засоряется (и тесты не пишут в настоящий watch.log)."""
    from meet import settings

    monkeypatch.setenv("MEET_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(settings, "_REPORTED", set())
    path = tmp_path / "config.json"
    path.write_text("{битый", encoding="utf-8")
    assert settings.read_raw(path) == {}
    assert str(path) in capsys.readouterr().err
    assert not (tmp_path / "data" / "watch.log").exists()


def test_missing_or_valid_config_is_not_reported(tmp_path, monkeypatch, capsys):
    from meet import settings

    monkeypatch.setenv("MEET_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(settings, "_REPORTED", set())
    assert settings.read_raw(tmp_path / "нет.json") == {}
    ok = tmp_path / "ok.json"
    ok.write_text("{}", encoding="utf-8")
    assert settings.read_raw(ok) == {}
    assert capsys.readouterr().err == ""
    assert not (tmp_path / "data" / "watch.log").exists()


def test_non_object_config_is_reported(tmp_path, monkeypatch, capsys):
    from meet import settings

    monkeypatch.setenv("MEET_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(settings, "_REPORTED", set())
    path = tmp_path / "config.json"
    path.write_text("[1, 2]", encoding="utf-8")
    assert settings.read_raw(path) == {}
    assert str(path) in capsys.readouterr().err


def test_llm_proxy_default_and_garbage_is_system():
    assert settings.Settings.from_raw({}).llm.proxy == "system"
    assert settings.Settings.from_raw({"llm": {"proxy": "мусор"}}).llm.proxy == "system"
    assert settings.Settings.from_raw({"llm": {"proxy": 42}}).llm.proxy == "system"
    cfg = settings.Settings.from_raw({"llm": {"proxy": "http://127.0.0.1:8080"}})
    assert cfg.llm.proxy == "http://127.0.0.1:8080"
    assert cfg.llm.to_raw()["proxy"] == "http://127.0.0.1:8080"


def test_patch_llm_proxy_saved_and_validated(tmp_path):
    f = tmp_path / "config.json"
    assert settings.patch({"llm": {"proxy": "none"}}, f).llm.proxy == "none"
    assert settings.patch({"llm": {"proxy": "socks5://127.0.0.1:1080"}}, f).llm.proxy == (
        "socks5://127.0.0.1:1080")
    with pytest.raises(ValueError, match="http://, https:// или socks5://"):
        settings.patch({"llm": {"proxy": "127.0.0.1:8080"}}, f)
    with pytest.raises(ValueError, match="порта"):
        settings.patch({"llm": {"proxy": "http://127.0.0.1"}}, f)
    assert settings.load(f).llm.proxy == "socks5://127.0.0.1:1080"


# --- звук: закреплённые микрофон и устройство вывода ---


def test_audio_devices_default_to_system(tmp_path):
    cfg = settings.load(tmp_path / "нет.json")
    assert cfg.recording.mic_device is None
    assert cfg.recording.output_device is None
    raw = cfg.recording.to_raw()
    assert raw["mic_device"] is None and raw["output_device"] is None


def test_audio_devices_are_stored_by_name(tmp_path):
    f = tmp_path / "config.json"
    _write(f, {"recording": {"mic_device": {"name": "USB-микрофон"},
                             "output_device": {"name": "Наушники"}}})
    cfg = settings.load(f)
    assert cfg.recording.mic_device == "USB-микрофон"
    assert cfg.recording.output_device == "Наушники"
    assert cfg.recording.to_raw()["mic_device"] == {"name": "USB-микрофон"}


@pytest.mark.parametrize("junk", [42, {"name": ""}, {"name": "  "}, {}, [], "", {"name": 5}])
def test_audio_device_garbage_means_system(tmp_path, junk):
    f = tmp_path / "config.json"
    _write(f, {"recording": {"mic_device": junk}})
    assert settings.load(f).recording.mic_device is None


def test_audio_device_plain_string_is_accepted(tmp_path):
    """Правка руками: имя строкой вместо {"name": ...} — тоже выбор устройства."""
    f = tmp_path / "config.json"
    _write(f, {"recording": {"mic_device": "USB-микрофон"}})
    assert settings.load(f).recording.mic_device == "USB-микрофон"


def test_patch_pins_and_unpins_audio_device(tmp_path):
    f = tmp_path / "config.json"
    _write(f, {"recording": {"speaker_name": "Пётр"}})
    cfg = settings.patch({"recording": {"mic_device": {"name": "USB-микрофон"}}}, f)
    assert cfg.recording.mic_device == "USB-микрофон"
    assert cfg.recording.speaker_name == "Пётр"  # соседнее поле не потеряно
    raw = json.loads(f.read_text(encoding="utf-8"))
    assert raw["recording"]["mic_device"] == {"name": "USB-микрофон"}
    cfg = settings.patch({"recording": {"mic_device": None}}, f)
    assert cfg.recording.mic_device is None
    assert settings.load(f).recording.mic_device is None



def test_process_list_is_trimmed_and_deduplicated(tmp_path):
    f = tmp_path / "config.json"
    _write(f, {"auto_record": {"processes": [" Zoom.exe ", "zoom.exe", "", "Telegram.exe"]}})
    assert settings.load(f).auto_record.processes == ["Zoom.exe", "Telegram.exe"]


# --- звонки в браузере ------------------------------------------------------


def test_browsers_default_to_none_and_sites_to_known_call_sites(tmp_path):
    cfg = settings.load(tmp_path / "нет.json").auto_record
    assert cfg.browsers == []  # новый ключ: старые конфиги не трогаем
    assert cfg.browser_require_site is False
    assert "Dion" in cfg.call_sites and "Meet –" in cfg.call_sites
    assert cfg.call_sites == list(settings.DEFAULT_CALL_SITES)


def test_browser_settings_round_trip_through_patch(tmp_path):
    f = tmp_path / "config.json"
    _write(f, {"auto_record": {"processes": ["Zoom.exe"]}})
    settings.patch({"auto_record": {
        "browsers": [" chrome.exe ", "Chrome.exe", "", "msedge.exe"],
        "browser_require_site": "true",
        "call_sites": ["Dion", " Моя платформа ", "dion"],
    }}, f)
    cfg = settings.load(f).auto_record
    assert cfg.browsers == ["chrome.exe", "msedge.exe"]
    assert cfg.browser_require_site is True
    assert cfg.call_sites == ["Dion", "Моя платформа"]
    assert cfg.processes == ["Zoom.exe"]  # браузеры хранятся отдельно


def test_empty_browser_list_stays_empty_and_garbage_sites_fall_back(tmp_path):
    f = tmp_path / "config.json"
    _write(f, {"auto_record": {"browsers": [], "call_sites": 5}})
    cfg = settings.load(f).auto_record
    assert cfg.browsers == []
    assert cfg.call_sites == list(settings.DEFAULT_CALL_SITES)


# --- ожидание повторного подключения ---------------------------------------------


def test_reconnect_wait_defaults_to_ten_minutes_for_everyone(tmp_path):
    """Прежний `grace_seconds` (180 с) больше не читается: новое значение по
    умолчанию — 10 минут — действует и для старых конфигов."""
    f = tmp_path / "config.json"
    _write(f, {"auto_record": {"enabled": True, "grace_seconds": 180}})
    cfg = settings.load(f).auto_record
    assert cfg.grace_minutes == 10
    assert cfg.grace_seconds == 600
    assert "grace_seconds" not in cfg.to_raw()


@pytest.mark.parametrize("raw, expected", [
    (25, 25), ("15", 15), (0, 1), (-3, 1), (90, 60), (60, 60), ("много", 10), (None, 10),
])
def test_reconnect_wait_is_kept_within_one_to_sixty_minutes(tmp_path, raw, expected):
    f = tmp_path / "config.json"
    _write(f, {"auto_record": {"grace_minutes": raw}})
    assert settings.load(f).auto_record.grace_minutes == expected


def test_reconnect_wait_round_trips_through_patch(tmp_path):
    f = tmp_path / "config.json"
    settings.patch({"auto_record": {"grace_minutes": 20}}, f)
    assert settings.load(f).auto_record.grace_minutes == 20


def test_assist_live_hints_defaults_and_roundtrip(tmp_path):
    cfg = settings.Settings.from_raw({})
    a = cfg.assist
    assert (a.activity, a.hints_model, a.max_hints, a.min_words, a.quiet_default) == ("calm", "agent", 0, 0, False)
    f = tmp_path / "config.json"
    settings.patch({"assist": {"activity": "active", "hints_model": "fast", "max_hints": 8,
                               "quiet_default": True}}, f)
    a = settings.load(f).assist
    assert (a.activity, a.hints_model, a.max_hints, a.quiet_default) == ("active", "fast", 8, True)
    assert a.window_seconds == 20.0  # остальное в секции не тронуто


def test_assist_live_hints_garbage_falls_back():
    a = settings.Settings.from_raw({"assist": {
        "activity": "шумно", "hints_model": "turbo", "max_hints": "много", "min_words": -5,
        "quiet_default": "false"}}).assist
    assert (a.activity, a.hints_model, a.max_hints, a.min_words, a.quiet_default) == ("calm", "agent", 0, 0, False)
    assert settings.Settings.from_raw({"assist": {"max_hints": 99}}).assist.max_hints == 12
    assert settings.Settings.from_raw({"assist": {"max_hints": 1}}).assist.max_hints == 3
    assert settings.Settings.from_raw({"assist": {"max_hints": True}}).assist.max_hints == 0


def test_asr_replacements_rules_are_cleaned_and_patched(tmp_path):
    cfg = settings.Settings.from_raw({"version": settings.SCHEMA_VERSION})
    assert cfg.asr.replacements == () and cfg.to_raw()["asr"]["replacements"] == []
    got = settings.Settings.from_raw({"asr": {"replacements": [
        {"from": " кубер  нетис ", "to": "Kubernetes"}, {"from": "", "to": "x"}, "мусор",
        {"from": "Кубер нетис", "to": "K8s"}]}}).asr.replacements
    assert got == ({"from": "Кубер нетис", "to": "K8s"},)
    assert settings.Settings.from_raw({"asr": {"replacements": "мусор"}}).asr.replacements == ()
    f = tmp_path / "config.json"
    rules = [{"from": "дев опс", "to": "DevOps"}]
    assert list(settings.patch({"asr": {"replacements": rules}}, f).asr.replacements) == rules
    assert settings.load(f).to_raw()["asr"]["replacements"] == rules


# --- анализ встречи, категории, название от ИИ (M2) -----------------------------


def test_analysis_defaults_on_and_auto_title_off(tmp_path):
    cfg = settings.load(tmp_path / "config.json")
    assert cfg.analysis.auto is True
    assert cfg.analysis.features() == settings.ANALYSIS_FEATURES
    assert cfg.assistant.auto_title is False
    raw = cfg.to_raw()
    assert raw["analysis"] == {"auto": True, "types": True, "importance": True, "chapters": True,
                               "insights": True, "category": True, "title": True, "issues": True,
                               "improve_auto": False}
    assert raw["assistant"]["auto_title"] is False


def test_improve_auto_is_off_by_default_and_patchable(tmp_path):
    f = tmp_path / "config.json"
    assert settings.load(f).analysis.improve_auto is False
    cfg = settings.patch({"analysis": {"improve_auto": True}}, f)
    assert cfg.analysis.improve_auto is True and settings.load(f).analysis.improve_auto is True
    # Включение улучшения не трогает части анализа.
    assert cfg.analysis.features() == settings.ANALYSIS_FEATURES


def test_analysis_features_follow_flags(tmp_path):
    f = tmp_path / "config.json"
    cfg = settings.patch({"analysis": {"types": False, "insights": "false"},
                          "assistant": {"auto_title": True}}, f)
    assert cfg.analysis.features() == ("importance", "chapters", "category", "title", "issues")
    loaded = settings.load(f)
    assert loaded.analysis == cfg.analysis and loaded.assistant.auto_title is True


def test_default_categories_have_stable_ascii_ids(tmp_path):
    cats = settings.load(tmp_path / "config.json").categories
    assert [c.id for c in cats] == ["daily", "planning", "discussion", "client", "presentation",
                                    "sales", "interview", "retro", "training", "other"]
    assert [c.name for c in cats][:2] == ["Дейлик", "Планирование"]
    assert all(c.color.startswith("#") and c.description for c in cats)


def test_categories_are_patched_as_a_whole_and_junk_is_dropped(tmp_path):
    f = tmp_path / "config.json"
    cfg = settings.patch({"categories": [
        {"id": "Sync", "name": "  Синк  команды ", "color": "red", "description": "Короткий синк"},
        {"id": "sync", "name": "Повтор"},
        {"id": "плохо", "name": "Кириллица в id"},
        {"id": "x", "name": ""},
        "мусор",
    ]}, f)
    assert [c.to_raw() for c in cfg.categories] == [
        {"id": "sync", "name": "Синк команды", "color": "#9aa0a6", "description": "Короткий синк"}]
    assert settings.load(f).categories == cfg.categories
    assert settings.patch({"categories": []}, f).categories == ()
    assert settings.load(f).categories == ()


# --- разовое предложение авто-анализа обновившимся с 0.2.x (analysis.consent) ---------

# Конфиг, каким его пишет 0.2.x: версия и секции есть, секции `analysis` нет.
CONFIG_021 = {"version": 2, "auto_record": {"enabled": True, "processes": ["Zoom.exe"]},
              "hooks": {"post_record": False}, "llm": {"provider": "claude-code", "model": "sonnet"},
              "asr": {"device": "cpu"}}


def test_new_install_analyses_automatically_without_asking(tmp_path):
    cfg = settings.load(tmp_path / "нет.json")
    assert cfg.analysis.auto is True and cfg.analysis.consent == ""
    f = tmp_path / "config.json"
    settings.save(cfg, f)
    again = settings.load(f)
    assert again.analysis.auto is True and again.analysis.consent == ""
    assert "consent" not in json.loads(f.read_text(encoding="utf-8"))["analysis"]


def test_config_of_02x_waits_for_the_answer_with_auto_off(tmp_path):
    f = tmp_path / "config.json"
    _write(f, CONFIG_021)
    cfg = settings.load(f)
    assert cfg.analysis.auto is False and cfg.analysis.consent == settings.CONSENT_PENDING
    # Остальные части разметки — как у новой установки.
    assert cfg.analysis.features() == settings.ANALYSIS_FEATURES
    settings.save(cfg, f)  # любое сохранение — вопрос остаётся
    stored = json.loads(f.read_text(encoding="utf-8"))["analysis"]
    assert stored["consent"] == "pending" and stored["auto"] is False
    assert settings.load(f).analysis.consent == settings.CONSENT_PENDING


def test_config_of_030_is_not_asked(tmp_path):
    f = tmp_path / "config.json"
    _write(f, {**CONFIG_021, "analysis": {"auto": True, "types": False}})
    cfg = settings.load(f)
    assert cfg.analysis.auto is True and cfg.analysis.consent == "" and cfg.analysis.types is False


def test_pending_forces_auto_off_even_if_the_file_says_on(tmp_path):
    f = tmp_path / "config.json"
    _write(f, {**CONFIG_021, "analysis": {"auto": True, "consent": "pending"}})
    assert settings.load(f).analysis.auto is False


@pytest.mark.parametrize("answer, auto", [("granted", True), ("declined", False)])
def test_answer_is_stored_and_sets_auto(tmp_path, answer, auto):
    f = tmp_path / "config.json"
    _write(f, CONFIG_021)
    got = settings.patch({"analysis": {"consent": answer}}, f)
    assert got.analysis.consent == answer and got.analysis.auto is auto
    assert settings.load(f).analysis.consent == answer
    # Вернуть вопрос нельзя: прежний черновик окна с "pending" ничего не меняет.
    again = settings.patch({"analysis": {"consent": "pending"}}, f)
    assert again.analysis.consent == answer and again.analysis.auto is auto


def test_switch_in_settings_while_pending_is_the_answer(tmp_path):
    f = tmp_path / "config.json"
    _write(f, CONFIG_021)
    # Другие флаги раздела — ещё не ответ.
    got = settings.patch({"analysis": {"types": False}}, f)
    assert got.analysis.consent == "pending" and got.analysis.auto is False
    # «Выключено» ещё раз — тоже не ответ (значение не изменилось).
    assert settings.patch({"analysis": {"auto": False}}, f).analysis.consent == "pending"
    got = settings.patch({"analysis": {"auto": True}}, f)
    assert got.analysis.consent == "granted" and got.analysis.auto is True
    # После ответа переключатель — просто переключатель.
    got = settings.patch({"analysis": {"auto": False}}, f)
    assert got.analysis.consent == "granted" and got.analysis.auto is False


def test_wizard_first_write_is_not_an_upgrade(tmp_path):
    """Первая запись новой установки — правка из мастера первого запуска:
    файл получает раздел analysis, и следующий запуск не примет её за 0.2.x."""
    f = tmp_path / "config.json"
    settings.patch({"asr": {"device": "cpu"}, "llm": {"provider": "claude-code"}}, f)
    stored = json.loads(f.read_text(encoding="utf-8"))
    assert "analysis" in stored and "version" in stored
    cfg = settings.load(f)
    assert cfg.analysis.auto is True and cfg.analysis.consent == ""


def test_new_install_switch_does_not_invent_an_answer(tmp_path):
    f = tmp_path / "config.json"
    got = settings.patch({"analysis": {"auto": False}}, f)
    assert got.analysis.auto is False and got.analysis.consent == ""


def test_concurrent_patches_do_not_lose_each_other(tmp_path, monkeypatch):
    """Чтение-правка-запись patch() — под одним замком: правило замены из
    «Исправить…» и правка из окна настроек, пришедшие одновременно, обе
    остаются."""
    import threading
    import time

    f = tmp_path / "config.json"
    settings.save(settings.Settings(), f)
    real = settings.load

    def slow(path=None):
        cfg = real(path)
        time.sleep(0.05)  # окно гонки: оба прочитали, потом оба пишут
        return cfg

    monkeypatch.setattr(settings, "load", slow)
    threads = [threading.Thread(target=settings.patch, args=(update, f)) for update in (
        {"hooks": {"post_record": True}}, {"analysis": {"types": False}})]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)
    got = real(f)
    assert got.hooks.post_record is True and got.analysis.types is False


def test_default_processes_per_platform(monkeypatch):
    """На macOS умолчание — имена процессов macOS (`zoom.us`), без `.exe`;
    на Windows — прежний список."""
    monkeypatch.setattr("sys.platform", "darwin")
    mac = settings.default_processes()
    assert "zoom.us" in mac
    assert "MSTeams" in mac
    assert not any(n.lower().endswith(".exe") for n in mac)
    for chat in ("Slack", "Discord", "Telegram"):
        assert chat not in mac
    monkeypatch.setattr("sys.platform", "win32")
    assert settings.default_processes() == list(settings.DEFAULT_PROCESSES)


def test_new_install_on_macos_gets_mac_defaults(tmp_path, monkeypatch):
    monkeypatch.setattr("sys.platform", "darwin")
    cfg = settings.load(tmp_path / "нет.json")
    assert cfg.auto_record.processes == settings.default_processes()
    assert "zoom.us" in cfg.auto_record.processes
    # мусор и пустой список — тоже умолчание своей платформы
    assert settings.as_process_list([]) == settings.default_processes()


def test_existing_config_is_kept_on_macos(tmp_path, monkeypatch):
    """Сохранённый список (в том числе с именами exe, перенесённый с Windows)
    не трогается: детектор переводит такие имена сам."""
    monkeypatch.setattr("sys.platform", "darwin")
    f = tmp_path / "settings.json"
    _write(f, {"version": settings.SCHEMA_VERSION,
               "auto_record": {"processes": ["Zoom.exe", "Slack"]}})
    assert settings.load(f).auto_record.processes == ["Zoom.exe", "Slack"]


# --- OpenCode: своя модель в виде провайдер/модель ---


def test_voice_buttons_on_by_default_and_not_written_until_changed(tmp_path):
    """0.5: нажатие кнопок голосом — по умолчанию включено, в файл не пишется, пока не меняли."""
    import json

    assert settings.Settings.from_raw({}).assist.voice_buttons is True
    f = tmp_path / "config.json"
    settings.patch({"assist": {"frequency": "less"}}, f)
    assert "voice_buttons" not in json.loads(f.read_text(encoding="utf-8"))["assist"]
    assert settings.patch({"assist": {"voice_buttons": False}}, f).assist.voice_buttons is False
    assert json.loads(f.read_text(encoding="utf-8"))["assist"]["voice_buttons"] is False


def test_skip_bluetooth_mic_on_by_default_and_not_written_until_changed(tmp_path):
    """macOS: «Не брать микрофон Bluetooth-наушников» — по умолчанию включено,
    в файл не пишется, пока не меняли; выключенное — пишется и читается."""
    import json

    assert settings.Settings.from_raw({}).recording.skip_bluetooth_mic is True
    assert settings.Settings.from_raw(
        {"recording": {"skip_bluetooth_mic": "false"}}).recording.skip_bluetooth_mic is False
    f = tmp_path / "config.json"
    settings.patch({"recording": {"speaker_name": "Анна"}}, f)
    assert "skip_bluetooth_mic" not in json.loads(f.read_text(encoding="utf-8"))["recording"]
    settings.patch({"recording": {"skip_bluetooth_mic": True}}, f)
    assert "skip_bluetooth_mic" not in json.loads(f.read_text(encoding="utf-8"))["recording"]
    assert settings.patch({"recording": {"skip_bluetooth_mic": False}}, f).recording.skip_bluetooth_mic is False
    assert json.loads(f.read_text(encoding="utf-8"))["recording"]["skip_bluetooth_mic"] is False
    # Ключ уже в файле — дальше пишется как обычно, и «вкл» тоже.
    settings.patch({"recording": {"skip_bluetooth_mic": True}}, f)
    assert json.loads(f.read_text(encoding="utf-8"))["recording"]["skip_bluetooth_mic"] is True
    # Сброс раздела «Звук» возвращает «вкл».
    settings.patch({"recording": {"skip_bluetooth_mic": False}}, f)
    assert settings.defaults_for(["recording.skip_bluetooth_mic"], f) == {
        "defaults": {"recording": {"skip_bluetooth_mic": True}}, "changed": ["recording.skip_bluetooth_mic"]}


def test_mac_capture_defaults_to_screencapturekit_and_is_not_written_until_changed(tmp_path):
    """macOS: источник системного звука — ScreenCaptureKit по умолчанию,
    process tap — по выбору; умолчание в файл не пишется, мусор — умолчание."""
    import json

    from meet import audiotap

    assert settings.MAC_CAPTURES == audiotap.SOURCES
    assert settings.Settings.from_raw({}).recording.mac_capture == audiotap.SOURCE_SCREEN
    assert settings.Settings.from_raw(
        {"recording": {"mac_capture": "process_tap"}}).recording.mac_capture == "process_tap"
    assert settings.Settings.from_raw(
        {"recording": {"mac_capture": "blackhole"}}).recording.mac_capture == "screencapturekit"
    f = tmp_path / "config.json"
    settings.patch({"recording": {"speaker_name": "Анна"}}, f)
    assert "mac_capture" not in json.loads(f.read_text(encoding="utf-8"))["recording"]
    settings.patch({"recording": {"mac_capture": "screencapturekit"}}, f)
    assert "mac_capture" not in json.loads(f.read_text(encoding="utf-8"))["recording"]
    assert settings.patch({"recording": {"mac_capture": "process_tap"}}, f).recording.mac_capture == "process_tap"
    assert json.loads(f.read_text(encoding="utf-8"))["recording"]["mac_capture"] == "process_tap"
    assert settings.defaults_for(["recording.mac_capture"], f) == {
        "defaults": {"recording": {"mac_capture": "screencapturekit"}}, "changed": ["recording.mac_capture"]}


def test_effort_defaults_empty_round_trips_and_garbage_is_default(tmp_path):
    """0.5: уровень рассуждений Claude Code и Codex; пусто — «по умолчанию» (как было)."""
    cfg = settings.Settings.from_raw({})
    assert (cfg.llm.effort, cfg.llm.codex_effort) == ("", "")
    raw = {"llm": {"effort": "high", "codex_effort": "xhigh"}}
    again = settings.Settings.from_raw(settings.Settings.from_raw(raw).to_raw())
    assert (again.llm.effort, again.llm.codex_effort) == ("high", "xhigh")
    for bad in ("ultra", 3, "minimal"):          # minimal — только у Codex
        assert settings.Settings.from_raw({"llm": {"effort": bad}}).llm.effort == ""
    # Codex (0.6.2): уровни — из списка самого CLI (`model/list`: low…max, ultra), любое годное имя.
    assert settings.Settings.from_raw({"llm": {"codex_effort": "ultra"}}).llm.codex_effort == "ultra"
    for bad in ("Max", "a b", 'x"', 3, "-x"):
        assert settings.Settings.from_raw({"llm": {"codex_effort": bad}}).llm.codex_effort == ""
    f = tmp_path / "config.json"
    assert settings.patch({"llm": {"effort": "max"}}, f).llm.effort == "max"
    assert settings.patch({"llm": {"effort": ""}}, f).llm.effort == ""
    assert settings.patch({"llm": {"codex_effort": "max"}}, f).llm.codex_effort == "max"
    with pytest.raises(ValueError, match="уровень рассуждений"):
        settings.patch({"llm": {"effort": "ultra"}}, f)
    with pytest.raises(ValueError, match="уровень рассуждений"):
        settings.patch({"llm": {"codex_effort": 'high" --x'}}, f)


def test_codex_model_and_agy_effort_round_trip_check_and_stay_out_of_the_file(tmp_path):
    """0.6.2: модель Codex (`-m`, `thread/start`) и уровень Antigravity CLI — пусто —
    как в самом CLI; пустые в файл не пишутся, пока их там нет."""
    cfg = settings.Settings.from_raw({})
    assert (cfg.llm.codex_model, cfg.llm.agy_effort) == ("", "")
    f = tmp_path / "config.json"
    settings.save(cfg, f)
    raw = settings.read_raw(f)["llm"]
    assert "codex_model" not in raw and "agy_effort" not in raw
    got = settings.patch({"llm": {"codex_model": " gpt-6.1-terra ", "agy_effort": "high"}}, f)
    assert (got.llm.codex_model, got.llm.agy_effort) == ("gpt-6.1-terra", "high")
    assert settings.read_raw(f)["llm"]["codex_model"] == "gpt-6.1-terra"
    with pytest.raises(ValueError, match="модели Codex"):
        settings.patch({"llm": {"codex_model": "gpt&calc"}}, f)
    with pytest.raises(ValueError, match="уровень рассуждений"):
        settings.patch({"llm": {"agy_effort": "очень"}}, f)
    # Испорчено руками — пусто.
    bad = settings.Settings.from_raw({"llm": {"codex_model": "-x", "agy_effort": "A B"}})
    assert (bad.llm.codex_model, bad.llm.agy_effort) == ("", "")
    # Сброс раздела знает новые ключи.
    assert settings.resettable("llm.codex_model") and settings.resettable("llm.agy_effort")


def test_opencode_model_default_empty_and_round_trip():
    cfg = settings.Settings.from_raw({})
    assert cfg.llm.opencode_model == ""
    raw = {"llm": {"provider": "opencode", "opencode_model": " ollama/qwen3:8b "}}
    again = settings.Settings.from_raw(settings.Settings.from_raw(raw).to_raw())
    assert again.llm.provider == "opencode"
    assert again.llm.opencode_model == "ollama/qwen3:8b"
    # Модель Claude Code своя и не трогается.
    assert again.llm.model == "sonnet"


@pytest.mark.parametrize("value", ["sonnet", "anthropic/", "/gpt-5", "a b/c", 'x/"y"', "a/b&calc",
                                   "a/%PATH%", 42])
def test_opencode_model_garbage_from_the_file_is_empty(value):
    cfg = settings.Settings.from_raw({"llm": {"opencode_model": value}})
    assert cfg.llm.opencode_model == ""


@pytest.mark.parametrize("value", ["anthropic/claude-sonnet-4-5", "openrouter/meta-llama/llama-3.3-70b",
                                   "ollama/qwen3:8b", "google-vertex/claude@2024", "opencode/gpt-5.1-codex"])
def test_opencode_model_accepts_provider_slash_model(value):
    assert settings.opencode_model_error(value) is None
    assert settings.Settings.from_raw({"llm": {"opencode_model": value}}).llm.opencode_model == value


def test_patch_opencode_model_is_validated(tmp_path):
    f = tmp_path / "config.json"
    assert settings.patch({"llm": {"opencode_model": "openai/gpt-5"}}, f).llm.opencode_model == "openai/gpt-5"
    assert settings.patch({"llm": {"opencode_model": ""}}, f).llm.opencode_model == ""
    with pytest.raises(ValueError, match="провайдер/модель"):
        settings.patch({"llm": {"opencode_model": "sonnet"}}, f)
    with pytest.raises(ValueError, match="недопустимые символы"):
        settings.patch({"llm": {"opencode_model": "a/b c"}}, f)


def test_assist_kb_settings_defaults_and_round_trip(tmp_path):
    cfg = settings.load(tmp_path / "нет.json")
    assert cfg.assist.kb_map is True
    assert cfg.assist.kb_exclude == settings.KB_EXCLUDE_DEFAULT
    assert "Личное/" in cfg.assist.kb_exclude
    raw = cfg.to_raw()["assist"]
    assert "kb_auto" not in raw and raw["kb_map"] is True and raw["kb_exclude"] == list(settings.KB_EXCLUDE_DEFAULT)
    f = tmp_path / "config.json"
    updated = settings.patch({"assist": {"kb_map": False, "kb_exclude": [" Работа/Клиенты ", "работа/клиенты", ""]}}, f)
    assert updated.assist.kb_map is False and updated.assist.kb_exclude == ("Работа/Клиенты",)
    assert settings.load(f).assist == updated.assist
    # прочие ключи секции на месте
    assert settings.load(f).assist.activity == "calm"


def test_assist_kb_exclude_from_hand_edits():
    def exclude(value):
        return settings.Assist.from_raw({"kb_exclude": value}).kb_exclude

    assert exclude([]) == ()  # осознанное «без исключений»
    assert exclude("Личное") == ("Личное",)
    assert exclude(None) == settings.KB_EXCLUDE_DEFAULT
    assert exclude({"a": 1}) == settings.KB_EXCLUDE_DEFAULT
    assert exclude(["A/", 5, None, "a/", "../вне", "/abs"]) == ("A/",)


def test_assist_kb_exclude_junk_fails_closed(capsys):
    """Приватность: список без единой годной записи — не «без исключений»,
    а исключения по умолчанию и строка в журнале."""
    def exclude(value):
        return settings.Assist.from_raw({"kb_exclude": value}).kb_exclude

    for junk in ([1, 2], [""], ["  "], [None], ["../x", "C:/y"], {"a": 1}, 7):
        assert exclude(junk) == settings.KB_EXCLUDE_DEFAULT, junk
    assert "assist.kb_exclude негодно" in capsys.readouterr().err
    assert exclude([]) == ()  # только явный пустой список — «без исключений»
    # старый конфиг без ключей — значения по умолчанию
    old = settings.Assist.from_raw({"activity": "active", "max_hints": 3})
    assert settings.Assist.from_raw({"kb_map": "false"}).kb_map is False
    assert old.kb_map is True and old.kb_exclude == settings.KB_EXCLUDE_DEFAULT


# --- GigaAM-v4: умолчание новых установок и разовое предложение обновившимся ---------

CONFIG_063 = {"version": settings.SCHEMA_VERSION, "llm": {"provider": "claude-code"},
              "asr": {"cpu_backend": "gigaam", "gigaam_model": "v3_e2e_rnnt"}}


def test_new_install_gets_gigaam_v4_without_an_offer(tmp_path):
    f = tmp_path / "config.json"
    cfg = settings.load(f)
    assert cfg.asr.gigaam_model == "v4_rnnt" and cfg.asr.v4_offer == ""
    settings.patch({"asr": {"language": "ru"}}, f)
    assert settings.load(f).asr.v4_offer == ""


def test_new_install_that_picked_v3_is_not_offered_v4(tmp_path):
    """Сам выбрал v3 после установки 0.6.5 — это не обновление: предложения нет."""
    f = tmp_path / "config.json"
    settings.patch({"asr": {"gigaam_model": "v3_e2e_rnnt"}}, f)
    cfg = settings.load(f).asr
    assert (cfg.gigaam_model, cfg.v4_offer) == ("v3_e2e_rnnt", "")


@pytest.mark.parametrize("model", ["v3_e2e_rnnt", "v3_e2e_ctc"])
def test_upgraded_user_keeps_v3_and_gets_the_offer(tmp_path, model):
    f = tmp_path / "config.json"
    _write(f, {**CONFIG_063, "asr": {"gigaam_model": model}})
    cfg = settings.load(f).asr
    assert (cfg.gigaam_model, cfg.v4_offer) == (model, settings.V4_PENDING)
    settings.patch({"asr": {"language": "ru"}}, f)
    stored = json.loads(f.read_text(encoding="utf-8"))["asr"]
    assert stored["gigaam_model"] == model and stored["v4_offer"] == "pending"


def test_upgraded_config_without_gigaam_model_stays_on_v3(tmp_path):
    f = tmp_path / "config.json"
    _write(f, {"version": settings.SCHEMA_VERSION, "asr": {"language": "ru"}})
    cfg = settings.load(f).asr
    assert (cfg.gigaam_model, cfg.v4_offer) == ("v3_e2e_rnnt", settings.V4_PENDING)


def test_offer_state_is_not_changed_through_patch(tmp_path):
    f = tmp_path / "config.json"
    _write(f, CONFIG_063)
    got = settings.patch({"asr": {"v4_offer": "accepted"}}, f)
    assert got.asr.v4_offer == settings.V4_PENDING and got.asr.gigaam_model == "v3_e2e_rnnt"


@pytest.mark.parametrize("offer", ["pending", "declined"])
def test_choosing_v4_by_hand_answers_the_offer(tmp_path, offer):
    f = tmp_path / "config.json"
    _write(f, {**CONFIG_063, "asr": {"gigaam_model": "v3_e2e_rnnt", "v4_offer": offer}})
    got = settings.patch({"asr": {"gigaam_model": "v4_ctc"}}, f)
    assert (got.asr.gigaam_model, got.asr.v4_offer) == ("v4_ctc", settings.V4_ACCEPTED)


@pytest.mark.parametrize("before,after", [("v3_e2e_rnnt", "v4_rnnt"), ("v3_e2e_ctc", "v4_ctc")])
def test_switch_to_v4_keeps_the_kind_of_model(tmp_path, before, after):
    f = tmp_path / "config.json"
    _write(f, {**CONFIG_063, "asr": {"gigaam_model": before}})
    assert settings.v4_target(settings.load(f).asr) == after
    got = settings.switch_to_v4(path=f)
    assert (got.asr.gigaam_model, got.asr.v4_offer) == (after, settings.V4_ACCEPTED)
    assert settings.load(f).asr.gigaam_model == after


def test_switch_to_a_chosen_v4_model(tmp_path):
    f = tmp_path / "config.json"
    _write(f, CONFIG_063)
    got = settings.switch_to_v4("v4_ctc", path=f)
    assert (got.asr.gigaam_model, got.asr.v4_offer) == ("v4_ctc", settings.V4_ACCEPTED)


def test_declined_offer_keeps_v3_and_is_remembered(tmp_path):
    f = tmp_path / "config.json"
    _write(f, CONFIG_063)
    got = settings.decline_v4_offer(path=f)
    assert (got.asr.gigaam_model, got.asr.v4_offer) == ("v3_e2e_rnnt", settings.V4_DECLINED)
    assert settings.load(f).asr.v4_offer == settings.V4_DECLINED


def test_decline_after_accept_changes_nothing(tmp_path):
    f = tmp_path / "config.json"
    _write(f, {**CONFIG_063, "asr": {"gigaam_model": "v4_rnnt", "v4_offer": "accepted"}})
    got = settings.decline_v4_offer(path=f)
    assert (got.asr.gigaam_model, got.asr.v4_offer) == ("v4_rnnt", settings.V4_ACCEPTED)


def test_unknown_model_falls_back_to_v3_while_the_offer_is_open(tmp_path):
    f = tmp_path / "config.json"
    _write(f, {**CONFIG_063, "asr": {"gigaam_model": "v9", "v4_offer": "declined"}})
    assert settings.load(f).asr.gigaam_model == "v3_e2e_rnnt"


# --- модель для записей не на русском (asr.foreign_model) ------------------------------


def test_foreign_model_defaults_to_whisper_and_is_not_written(tmp_path):
    f = tmp_path / "config.json"
    _write(f, CONFIG_063)
    assert settings.load(f).asr.foreign_model == "whisper"
    settings.patch({"asr": {"language": "en"}}, f)
    assert "foreign_model" not in json.loads(f.read_text(encoding="utf-8"))["asr"]


def test_foreign_model_multilingual_round_trips(tmp_path):
    f = tmp_path / "config.json"
    got = settings.patch({"asr": {"foreign_model": "multilingual_v2_rnnt"}}, f)
    assert got.asr.foreign_model == "multilingual_v2_rnnt"
    assert json.loads(f.read_text(encoding="utf-8"))["asr"]["foreign_model"] == "multilingual_v2_rnnt"
    assert settings.patch({"asr": {"foreign_model": "чепуха"}}, f).asr.foreign_model == "whisper"
