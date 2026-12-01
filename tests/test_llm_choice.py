"""Несколько моделей сразу (0.3.4, U3): включённые провайдеры, «по умолчанию»
и явный выбор модели для одной задачи — без тихого перехода на другую."""

import pytest

import meet.llm as llm
from meet import settings
from meet.llm import detect
from meet.settings import Settings


def _env(monkeypatch, *, claude=None, codex=None, opencode=None, local=False, logged=None):
    logged = logged or {}
    monkeypatch.setattr(detect, "find_claude", lambda: claude)
    monkeypatch.setattr(detect, "find_codex", lambda: codex)
    monkeypatch.setattr(detect, "find_opencode", lambda: opencode)
    monkeypatch.setattr(detect, "local_reachable", lambda url, timeout=0.5, via_proxy=False: local)

    def fake_logged_in(name, path):
        ok = logged.get(name, True)
        return ok, None if ok else "нет входа"

    monkeypatch.setattr(detect, "logged_in", fake_logged_in)


# --- настройки: перенос и нормализация -------------------------------------------


def test_constants_match_the_llm_package():
    assert settings.LLM_CONCRETE == llm.PROVIDERS
    assert settings.LLM_AUTO_ORDER == llm.AUTO_PROVIDERS


def test_single_provider_migrates_to_enabled_list_of_one():
    cfg = Settings.from_raw({"version": 2, "llm": {"provider": "codex"}})
    assert cfg.llm.provider == "codex"
    assert cfg.llm.enabled == ("codex",)


def test_legacy_config_without_provider_keeps_claude_only():
    cfg = Settings.from_raw({"version": 2, "llm": {"model": "opus"}})
    assert cfg.llm.provider == "claude-code"
    assert cfg.llm.enabled == ("claude-code",)


def test_auto_migrates_to_its_own_candidates():
    """У «Авто» прежний смысл: первый готовый из Claude Code → Codex → локальная;
    OpenCode в нём не участвует и включённым не становится."""
    cfg = Settings.from_raw({"version": 2, "llm": {"provider": "auto"}})
    assert cfg.llm.provider == "auto"
    assert cfg.llm.enabled == ("claude-code", "codex", "openai-compatible")
    assert Settings.from_raw({}).llm.enabled == ("claude-code", "codex", "openai-compatible")


def test_enabled_is_cleaned_and_the_default_always_enabled():
    cfg = Settings.from_raw({"llm": {"provider": "opencode",
                                     "enabled": ["openai-compatible", "мусор", "codex", "codex", 3]}})
    # Порядок — канонический (как в настройках), дубли и мусор — прочь, модель
    # по умолчанию включена всегда.
    assert cfg.llm.enabled == ("codex", "opencode", "openai-compatible")
    assert Settings.from_raw({"llm": {"provider": "codex", "enabled": "мусор"}}).llm.enabled == ("codex",)


def test_enabled_round_trips_and_direct_construction_is_normalised(tmp_path):
    f = tmp_path / "config.json"
    original = Settings(llm=settings.Llm(provider="opencode", enabled=("openai-compatible",)))
    assert original.llm.enabled == ("opencode", "openai-compatible")
    settings.save(original, f)
    assert settings.load(f).llm == original.llm
    assert settings.load(f).llm.to_raw()["enabled"] == ["opencode", "openai-compatible"]


def test_patch_enables_several_and_keeps_the_default(tmp_path):
    f = tmp_path / "config.json"
    settings.save(Settings.from_raw({"version": 2, "llm": {"provider": "openai-compatible"}}), f)
    got = settings.patch({"llm": {"enabled": ["openai-compatible", "claude-code"]}}, f)
    assert got.llm.provider == "openai-compatible"
    assert got.llm.enabled == ("claude-code", "openai-compatible")
    # Выключить модель по умолчанию нельзя: она снова включена.
    got = settings.patch({"llm": {"enabled": ["claude-code"]}}, f)
    assert got.llm.enabled == ("claude-code", "openai-compatible")


def test_patch_rejects_unknown_enabled_provider(tmp_path):
    f = tmp_path / "config.json"
    with pytest.raises(ValueError, match="неизвестная модель"):
        settings.patch({"llm": {"enabled": ["gpt"]}}, f)
    with pytest.raises(ValueError):
        settings.patch({"llm": {"enabled": "codex"}}, f)


# --- «Авто» и явный выбор ------------------------------------------------------------


def _cfg(provider="auto", enabled=None):
    raw = {"provider": provider}
    if enabled is not None:
        raw["enabled"] = enabled
    return Settings.from_raw({"version": 2, "llm": raw})


def test_auto_only_among_enabled(monkeypatch):
    """Выключенную модель «Авто» не берёт: текст не уйдёт туда, от чего человек отказался."""
    _env(monkeypatch, claude="C:/claude.exe", local=True)
    assert llm.resolve(_cfg("auto", ["openai-compatible"]))[0] == "openai-compatible"
    assert llm.resolve(_cfg("auto", ["codex"])) == (None, None)


def test_explicit_choice_is_used(monkeypatch):
    _env(monkeypatch, claude="C:/claude.exe", codex="C:/codex.exe", local=True)
    cfg = _cfg("openai-compatible", ["claude-code", "openai-compatible"])
    name, runner = llm.resolve(cfg, "claude-code")
    assert name == "claude-code" and callable(runner)
    assert llm.resolve(cfg)[0] == "openai-compatible"


def test_explicit_choice_never_falls_back(monkeypatch):
    """Выбранной модели нет — никого: ни модели по умолчанию, ни «Авто»."""
    _env(monkeypatch, claude="C:/claude.exe", local=True)
    cfg = _cfg("claude-code", ["claude-code", "codex", "openai-compatible"])
    assert llm.resolve(cfg, "codex") == (None, None)
    assert llm.choice_error(cfg, "codex") == "не найден Codex CLI (codex)"


def test_explicit_choice_must_be_enabled(monkeypatch):
    _env(monkeypatch, claude="C:/claude.exe", codex="C:/codex.exe", local=True)
    cfg = _cfg("openai-compatible", ["openai-compatible"])
    assert llm.resolve(cfg, "claude-code") == (None, None)
    assert "не включена" in llm.choice_error(cfg, "claude-code")
    assert "«Настройки → Нейросеть»" in llm.choice_error(cfg, "claude-code")
    assert "неизвестная модель" in llm.choice_error(cfg, "gpt")
    assert llm.resolve(cfg, "auto") == (None, None)


def test_choice_error_explains_each_provider(monkeypatch):
    _env(monkeypatch)
    cfg = _cfg("auto", ["claude-code", "codex", "opencode", "openai-compatible"])
    assert "Claude Code" in llm.choice_error(cfg, "claude-code")
    assert "OpenCode" in llm.choice_error(cfg, "opencode")
    assert "не отвечает" in llm.choice_error(cfg, "openai-compatible")
    _env(monkeypatch, codex="C:/codex.exe")
    assert llm.choice_error(cfg, "codex") is None


# --- подписи и происхождение ----------------------------------------------------------


def test_describe_and_label():
    cfg = Settings.from_raw({"version": 2, "llm": {
        "provider": "claude-code", "model": "opus", "opencode_model": "anthropic/claude-sonnet-4-5",
        "local_model": "qwen3", "enabled": ["claude-code", "codex", "opencode", "openai-compatible"]}})
    assert llm.describe("claude-code", cfg) == {"provider": "claude-code", "model": "opus"}
    assert llm.describe("codex", cfg) == {"provider": "codex", "model": None}
    assert llm.describe("opencode", cfg) == {"provider": "opencode", "model": "anthropic/claude-sonnet-4-5"}
    assert llm.describe("openai-compatible", cfg) == {"provider": "openai-compatible", "model": "qwen3"}
    assert llm.label({"provider": "claude-code", "model": "opus"}) == "Claude Code (opus)"
    assert llm.label({"provider": "codex", "model": None}) == "Codex"
    assert llm.label({"provider": "openai-compatible", "model": "qwen3"}) == "Локальная модель (qwen3)"
    assert llm.label(None) == "модель"


def test_local_only_for_a_loopback_server():
    def cfg(url):
        return Settings.from_raw({"llm": {"provider": "openai-compatible", "base_url": url}})

    assert llm.is_local("openai-compatible", cfg("http://127.0.0.1:1234/v1"))
    assert llm.is_local("openai-compatible", cfg("http://localhost:11434/v1"))
    assert not llm.is_local("openai-compatible", cfg("http://10.0.0.5:1234/v1"))
    assert not llm.is_local("claude-code", cfg("http://127.0.0.1:1234/v1"))
    assert not llm.is_local("opencode", cfg("http://127.0.0.1:1234/v1"))


def test_models_list_for_the_window(monkeypatch):
    cfg = _cfg("openai-compatible", ["claude-code", "codex", "openai-compatible"])
    found = {"claude-code": {"found": True}, "codex": {"found": False},
             "opencode": {"found": True}, "openai-compatible": {"found": True}}
    got = llm.models(cfg, found)
    assert [m["provider"] for m in got] == ["claude-code", "codex", "openai-compatible"]
    claude, codex, local = got
    assert claude == {"provider": "claude-code", "model": "sonnet", "label": "Claude Code (sonnet)",
                      "default": False, "local": False, "available": True, "reason": None}
    assert codex["available"] is False and codex["reason"] == "не найден Codex CLI (codex)"
    assert local["default"] is True and local["local"] is True


# --- ни одной включённой модели не бывает (fix round 1, I3) ---------------------------


def test_auto_without_any_candidate_is_refused_by_patch(tmp_path):
    f = tmp_path / "config.json"
    settings.save(Settings.from_raw({"version": 2, "llm": {"provider": "auto"}}), f)
    for enabled in ([], ["opencode"]):
        with pytest.raises(ValueError, match="хотя бы одну модель"):
            settings.patch({"llm": {"enabled": enabled}}, f)
    assert settings.load(f).llm.enabled == ("claude-code", "codex", "openai-compatible")
    # Конкретная модель по умолчанию — пустой список значит «только она».
    assert settings.patch({"llm": {"provider": "codex", "enabled": []}}, f).llm.enabled == ("codex",)


def test_hand_emptied_auto_list_reads_as_the_auto_candidates():
    for enabled in ([], ["opencode"]):
        cfg = Settings.from_raw({"version": 2, "llm": {"provider": "auto", "enabled": enabled}})
        assert cfg.llm.enabled == ("claude-code", "codex", "openai-compatible")
    # С кандидатом — список как есть.
    cfg = Settings.from_raw({"version": 2, "llm": {"provider": "auto", "enabled": ["opencode", "codex"]}})
    assert cfg.llm.enabled == ("codex", "opencode")


def test_auto_pick_is_marked_as_default_in_the_window_list():
    cfg = _cfg("auto", ["claude-code", "openai-compatible"])
    found = {"claude-code": {"found": True}, "openai-compatible": {"found": True}}
    got = {m["provider"]: m["default"] for m in llm.models(cfg, found, auto_pick="openai-compatible")}
    assert got == {"claude-code": False, "openai-compatible": True}


def test_assist_provider_flag_does_not_enable_a_disabled_model():
    from meet.assist import app

    cfg = _cfg("openai-compatible", ["openai-compatible"])
    with pytest.raises(SystemExit, match="не включена") as refused:
        app._pick_runner("claude-code", cfg)
    assert "«Настройки → Нейросеть»" in str(refused.value)
    assert app._pick_runner("openai-compatible", cfg)[0] == "openai-compatible"


def test_local_via_proxy_setting():
    # «Локальную нейросеть — через прокси»: по умолчанию нет; только да/нет.
    assert settings.Settings().llm.local_via_proxy is False
    cfg = settings.Settings.from_raw({"version": 2, "llm": {"local_via_proxy": True}})
    assert cfg.llm.local_via_proxy is True and cfg.llm.to_raw()["local_via_proxy"] is True
    assert settings.Settings.from_raw({"version": 2, "llm": {"local_via_proxy": "yes"}}).llm.local_via_proxy is False
    with pytest.raises(ValueError):
        settings.Llm.check({"local_via_proxy": "yes"})
    runner = llm.runner_for("openai-compatible", cfg)
    assert runner.keywords["via_proxy"] is True


def test_local_route_follows_the_proxy_setting():
    base = settings.Settings.from_raw({"version": 2, "llm": {"local_via_proxy": True}})
    assert llm.local_route(base) is True  # «как в системе»
    explicit = settings.Settings.from_raw({"version": 2, "llm": {"local_via_proxy": True, "proxy": "http://p:3128"}})
    assert llm.local_route(explicit) == "http://p:3128"
    off = settings.Settings.from_raw({"version": 2, "llm": {"local_via_proxy": True, "proxy": "none"}})
    assert llm.local_route(off) is False
    assert llm.local_route(settings.Settings()) is False
    assert llm.local_route(settings.Settings(), via_proxy=True) is True  # черновик окна



@pytest.mark.parametrize("provider, module_name", [
    ("claude-code", "claude"), ("codex", "codex"), ("opencode", "opencode")])
def test_cloud_providers_never_receive_local_only_kwargs(monkeypatch, provider, module_name):
    # run() облачных провайдеров не принимает **kwargs: назначение, предел,
    # схема и обрезка (только для локальной модели) до них не доходят.
    import asyncio
    import importlib
    import inspect

    from meet.llm.base import AgentReply

    module = importlib.import_module(f"meet.llm.{module_name}")
    real = module.run
    seen = {}

    async def strict(*args, **kwargs):
        inspect.signature(real).bind(*args, **kwargs)  # лишний параметр — TypeError
        seen.update(kwargs)
        return AgentReply(text="ок")

    monkeypatch.setattr(module, "run", strict)
    runner = llm.runner_for(provider, settings.Settings())
    reply = asyncio.run(runner("Назови встречу.", system_prompt="С.", allowed_dirs=(), timeout_s=5, max_turns=2,
                               purpose="title", max_tokens=1, response_schema={"type": "object"},
                               on_cut="keep"))
    assert reply.text == "ок"
    assert not set(llm.LOCAL_ONLY) & set(seen)


def test_socks_proxy_is_refused_for_the_local_model():
    with pytest.raises(ValueError, match="SOCKS-прокси для локальной модели не поддерживается"):
        settings.Llm.check_merged({"provider": "auto", "enabled": ["claude-code"], "local_via_proxy": True,
                                   "proxy": "socks5://127.0.0.1:1080"})
    settings.Llm.check_merged({"provider": "auto", "enabled": ["claude-code"], "local_via_proxy": False,
                               "proxy": "socks5://127.0.0.1:1080"})  # для CLI SOCKS годится
    hand = settings.Settings.from_raw({"version": 2, "llm": {"local_via_proxy": True,
                                                             "proxy": "socks5://127.0.0.1:1080"}})
    assert llm.local_route(hand) is True  # правили руками — прокси системы, а не «unknown url type»


def _installed(monkeypatch, installed, logged_in):
    """Установлены `installed`, вход выполнен в `logged_in`; запросов к CLI нет."""
    def ready(name, cfg, need_login=True):
        return name in installed and (not need_login or name in logged_in)

    monkeypatch.setattr(llm, "provider_ready", ready)
    monkeypatch.setattr(llm, "runner_for", lambda name, cfg: f"runner:{name}")


def test_assist_auto_with_one_installed_takes_it_without_a_login_check(monkeypatch):
    from meet.assist import app

    _installed(monkeypatch, {"codex"}, logged_in=set())
    assert app._pick_runner(None, _cfg("auto", ["claude-code", "codex"]))[0] == "codex"


def test_assist_auto_skips_an_installed_cli_without_login_for_one_with_login(monkeypatch):
    from meet.assist import app

    # Claude Code стоит, но вход не выполнен, а в Codex выполнен — отвечает Codex.
    _installed(monkeypatch, {"claude-code", "codex"}, logged_in={"codex"})
    assert app._pick_runner(None, _cfg("auto", ["claude-code", "codex"]))[0] == "codex"


def test_assist_auto_without_any_login_takes_the_first_installed(monkeypatch):
    from meet.assist import app

    # Вход не выполнен нигде — первый установленный: его подсказку о входе покажет панель.
    _installed(monkeypatch, {"claude-code", "codex"}, logged_in=set())
    assert app._pick_runner(None, _cfg("auto", ["claude-code", "codex"]))[0] == "claude-code"
