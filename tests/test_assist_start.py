"""Поэтапный старт `meet assist`: веб, порт и прогрев агента — сразу;
«готов» — как только пишется звук; модель распознавания, голоса и проверка
входа (без запроса к модели) — одновременно, догоняют после готовности.

Тяжёлые части подменены (`_Heavy` из test_assist_app); у поддельного движка
— поэтапный API (`open_source`/`load_asr`/`begin`/`load_voices`).
"""

import asyncio
import json
import threading
import time
import urllib.error
import urllib.request

import pytest

from meet.assist import app as app_mod
from meet.settings import Settings

from test_assist_app import _Heavy, _never_called_runner as _never, _run


def _staged(heavy, *, asr_gate: threading.Event | None = None, asr_error: Exception | None = None,
            on_voices=None):
    """Поэтапный API у поддельного движка; порядок вызовов — в heavy.calls."""
    heavy.calls = []

    def on_engine(engine):
        def open_source():
            heavy.calls.append("open_source")
            engine.started = True

        def load_asr():
            heavy.calls.append("load_asr:begin")
            if asr_gate is not None:
                assert asr_gate.wait(10), "модель так и не «загрузилась»"
            if asr_error is not None:
                raise asr_error
            heavy.calls.append("load_asr:end")

        def load_voices():
            heavy.calls.append("load_voices")
            if on_voices is not None:
                on_voices()

        engine.open_source = open_source
        engine.load_asr = load_asr
        engine.begin = lambda: heavy.calls.append("begin")
        engine.abandon_asr = lambda: heavy.calls.append("abandon_asr")
        engine.load_voices = load_voices
        engine.devices_fallback = []

    heavy.on_engine = on_engine


def _record_endpoint(monkeypatch, heavy=None, *, on_ready=None):
    """Записи файла эндпоинта (`ready`, `capturing`, `stage`, `loading`); готовность —
    ещё и в heavy.calls («ready»), `on_ready()` — когда она пришла."""
    seen = []
    real = app_mod.write_endpoint

    def write(path, **kw):
        seen.append({k: kw.get(k) for k in ("ready", "capturing", "stage", "loading")})
        if kw.get("ready") and heavy is not None and "ready" not in heavy.calls:
            heavy.calls.append("ready")
            if on_ready is not None:
                on_ready()
        real(path, **kw)

    monkeypatch.setattr(app_mod, "write_endpoint", write)
    return seen


async def _done(stop):
    return None


def test_panel_and_agent_first_then_sound_and_ready_before_the_model(tmp_path, monkeypatch, capsys):
    """Порт и прогрев агента — сразу; «готов» — как только пишется звук, до
    конца загрузки модели распознавания (её «загрузка» ждёт готовности)."""
    gate = threading.Event()
    waiting = {"ready", "warm"}  # модель «догрузится» после готовности и прогрева агента

    def done(what):
        waiting.discard(what)
        if not waiting:
            gate.set()

    seen_state = _capture_state(monkeypatch)
    heavy = _Heavy(monkeypatch, digester_run=_until_settled(seen_state))
    heavy.on_warm = lambda: done("warm")
    _staged(heavy, asr_gate=gate)
    seen = _record_endpoint(monkeypatch, heavy, on_ready=lambda: done("ready"))
    _run(tmp_path, open_browser=False, port=0, endpoint_file=str(tmp_path / "live.json"), cfg=CLAUDE)
    assert {"ready": False, "capturing": False, "stage": None, "loading": None} == seen[0]
    assert any(s["stage"] == app_mod.STAGE_DEVICES and not s["ready"] for s in seen)
    calls = heavy.calls
    assert calls.index("warm") < calls.index("load_asr:end")       # агент — не после модели
    assert calls.index("open_source") < calls.index("ready") < calls.index("load_asr:end")
    assert calls.index("begin") > calls.index("load_asr:end")
    ready = next(s for s in seen if s["ready"])
    assert ready["capturing"] is True and ready["loading"]["asr"] == {"state": app_mod.LOADING}
    # Догрузка после готовности — тоже в файл эндпоинта (резиденту).
    assert seen[-1]["loading"] == {"asr": {"state": app_mod.READY}, "agent": {"state": app_mod.READY}}
    out = capsys.readouterr().out
    for line in ("старт: модель распознавания загружена — за", "старт: ассистент готов — за",
                 "старт: агент подключён — за", "старт: вход проверен — за"):
        assert line in out, line
    assert out.index("старт: ассистент готов") < out.index("старт: модель распознавания загружена")


def test_voices_start_loading_before_the_model_is_ready(tmp_path, monkeypatch):
    gate = threading.Event()
    seen_state = _capture_state(monkeypatch)
    heavy = _Heavy(monkeypatch, digester_run=_until_settled(seen_state))
    # Модель «догрузится», только если голоса грузятся одновременно с ней.
    _staged(heavy, asr_gate=gate, on_voices=gate.set)
    _run(tmp_path, open_browser=False, port=0, no_voices=False)
    calls = heavy.calls
    assert calls.index("load_voices") < calls.index("load_asr:end")
    assert "begin" in calls
    view = seen_state["state"].loading_view()
    assert view["voices"]["state"] == app_mod.FAILED and view["voices"]["error"]  # матчер не загружен
    assert view["asr"] == {"state": app_mod.READY}


def test_model_load_error_shows_and_the_panel_keeps_working(tmp_path, monkeypatch):
    seen_state = _capture_state(monkeypatch)
    heavy = _Heavy(monkeypatch, digester_run=_until_settled(seen_state))
    _staged(heavy, asr_error=ModuleNotFoundError("No module named 'faster_whisper'"))
    seen = _record_endpoint(monkeypatch, heavy)
    _run(tmp_path, open_browser=False, port=0, endpoint_file=str(tmp_path / "live.json"))
    assert "begin" not in heavy.calls and heavy.engine.started   # звук писался, распознавать нечем
    # Очереди окон отцеплены: звук без распознавания в памяти не копится.
    assert "abandon_asr" in heavy.calls
    assert any(s["ready"] for s in seen)
    view = seen_state["state"].loading_view()
    assert view["asr"]["state"] == app_mod.FAILED and "faster_whisper" in view["asr"]["error"]
    assert view["agent"] == {"state": app_mod.READY}             # агент работает


def test_catch_up_failure_is_not_reported_as_a_model_failure(tmp_path, monkeypatch, capsys):
    """Модель загрузилась и распознавание пошло, а догонялка не собралась:
    живая лента идёт, «распознавание не загрузилось» не пишется."""
    from meet import live_catchup

    folder = tmp_path / "rec" / "2026-10-03_09-00"
    folder.mkdir(parents=True)
    seen_state = _capture_state(monkeypatch)
    heavy = _Heavy(monkeypatch, digester_run=_until_settled(seen_state))
    _staged(heavy)
    real_on_engine = heavy.on_engine

    def on_engine(engine):
        real_on_engine(engine)
        engine.attach_positions = {"mic.wav": 0.0}
        engine.catchup_progress = lambda: None

    def broken_plan(*a, **kw):
        raise OSError("дорожка не читается")

    heavy.on_engine = on_engine
    monkeypatch.setattr(live_catchup, "plan", broken_plan)
    monkeypatch.setattr(app_mod, "_lower_priority", lambda: None)
    _run(tmp_path, open_browser=False, port=0, attach_to=str(folder), tap_port=1,
         tap_token="t" * 32)
    assert "begin" in heavy.calls and "abandon_asr" not in heavy.calls
    assert seen_state["state"].loading_view()["asr"] == {"state": app_mod.READY}
    out = capsys.readouterr().out
    assert "распознавание не загрузилось" not in out
    assert "догонялка не запустилась: OSError" in out


def test_agent_warm_up_error_shows_in_loading(tmp_path, monkeypatch):
    seen_state = _capture_state(monkeypatch)
    heavy = _Heavy(monkeypatch, digester_run=_until_settled(seen_state))
    _staged(heavy)
    heavy.warm_error = "не удалось запустить Claude Code: нет файла"
    _run(tmp_path, open_browser=False, port=0, cfg=CLAUDE)
    assert seen_state["state"].loading_view()["agent"] == {
        "state": app_mod.FAILED, "error": "не удалось запустить Claude Code: нет файла"}
    assert "begin" in heavy.calls


def _capture_state(monkeypatch) -> dict:
    """`AssistState` старта — в словарь (проверки после выхода)."""
    seen = {}
    real_state = app_mod.AssistState

    def capture(**kw):
        seen["state"] = real_state(**kw)
        return seen["state"]

    monkeypatch.setattr(app_mod, "AssistState", capture)
    return seen


def _until_settled(seen, timeout=10.0):
    """Дайджестер, который ждёт, пока догрузятся все части старта
    (`loading` без «грузится»), — тогда и выход."""
    async def run(stop):
        deadline = time.monotonic() + timeout
        view = None
        while time.monotonic() < deadline:
            view = seen["state"].loading_view() or {}
            if all(part["state"] != app_mod.LOADING for part in view.values()):
                return
            await asyncio.sleep(0.01)
        raise AssertionError(f"старт не догрузился: {view}")
    return run


CLAUDE = Settings.from_raw({"llm": {"provider": "claude-code"}})
LOGIN_HINT = "вход в Claude Code не выполнен (claude auth login)"


def test_expired_claude_login_shows_in_the_panel_and_the_start_goes_on(tmp_path, monkeypatch):
    seen = _capture_state(monkeypatch)
    heavy = _Heavy(monkeypatch, digester_run=_until_settled(seen))
    _staged(heavy)
    asked = []
    monkeypatch.setattr("meet.llm.claude.check_auth", lambda *a, **kw: asked.append(kw))
    heavy.login = (False, LOGIN_HINT)
    ep = tmp_path / "live.json"
    _run(tmp_path, open_browser=False, port=0, endpoint_file=str(ep), cfg=CLAUDE)
    assert heavy.login_calls == ["claude-code"] and asked == []
    assert heavy.engine.started and "begin" in heavy.calls  # запись и распознавание идут
    assert seen["state"].loading_view()["agent"] == {"state": app_mod.FAILED, "error": LOGIN_HINT}
    assert seen["state"].view()["loading"]["agent"]["error"] == LOGIN_HINT
    assert seen["state"].warning is None


def test_login_check_that_did_not_answer_only_warns(tmp_path, monkeypatch):
    seen = _capture_state(monkeypatch)
    heavy = _Heavy(monkeypatch, resolved=("codex", _never), digester_run=_until_settled(seen))
    _staged(heavy)
    heavy.login = (None, "TimeoutExpired: Command '['codex', 'login', 'status']' timed out after 20 seconds")
    _run(tmp_path, open_browser=False, port=0)
    assert heavy.login_calls == ["codex"] and "begin" in heavy.calls
    assert seen["state"].warning.startswith("Вход в Codex не проверен: TimeoutExpired")
    assert seen["state"].loading_view()["agent"] == {"state": app_mod.READY}


def test_claude_auth_status_timeout_only_warns(tmp_path, monkeypatch):
    seen = _capture_state(monkeypatch)
    heavy = _Heavy(monkeypatch, digester_run=_until_settled(seen))
    _staged(heavy)
    heavy.login = (None, "TimeoutExpired: 20")
    _run(tmp_path, open_browser=False, port=0, cfg=CLAUDE)
    assert "begin" in heavy.calls
    assert seen["state"].warning == "Вход в Claude Code не проверен: TimeoutExpired: 20"
    assert seen["state"].loading_view()["agent"]["state"] == app_mod.READY


def test_web_is_up_before_the_login_check_ends(tmp_path, monkeypatch):
    gate = threading.Event()

    async def until_checked(stop):
        while not gate.is_set():
            await asyncio.sleep(0.01)

    heavy = _Heavy(monkeypatch, digester_run=until_checked)
    _staged(heavy)
    heavy.login_gate = gate
    ep = tmp_path / "live.json"
    seen = {}

    def client():
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            try:
                info = json.loads(ep.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                time.sleep(0.02)
                continue
            seen["port"] = info.get("port")
            if info.get("ready"):
                seen["ready"] = True
                break
            time.sleep(0.02)
        heavy.login_gate.set()  # вход «проверен» только теперь

    threading.Thread(target=client, daemon=True).start()
    try:
        _run(tmp_path, open_browser=False, port=0, endpoint_file=str(ep), cfg=CLAUDE)
    finally:
        heavy.login_gate.set()
    assert seen.get("port") and seen.get("ready") is True


def test_each_provider_checks_its_own_login_without_the_model(monkeypatch):
    from meet.llm import detect

    calls = []
    monkeypatch.setattr("meet.llm.claude.check_auth", lambda *a, **kw: calls.append("модель"))
    monkeypatch.setattr(detect, "login_state", lambda name, path: calls.append((name, path)) or (True, None))
    for name, finder in (("claude-code", "find_claude"), ("codex", "find_codex"),
                         ("opencode", "find_opencode"), ("agy", "find_agy")):
        monkeypatch.setattr(detect, finder, lambda name=name: f"C:/bin/{name}.exe")
        assert app_mod._login_check(name, CLAUDE) == (True, None)
    assert calls == [("claude-code", "C:/bin/claude-code.exe"), ("codex", "C:/bin/codex.exe"),
                     ("opencode", "C:/bin/opencode.exe"), ("agy", "C:/bin/agy.exe")]
    # Локальная модель — доступность сервера; не отвечает — проверка не удалась, а не отказ.
    reach = []
    monkeypatch.setattr(detect, "local_reachable",
                        lambda url, timeout=0.5, via_proxy=False: reach.append(url) or False)
    state, why = app_mod._login_check("openai-compatible", Settings.from_raw({}))
    assert state is None and "не отвечает" in why and len(reach) == 1
    # CLI нет — это ответ, а не сбой проверки: агент «не подключился».
    monkeypatch.setattr(detect, "find_claude", lambda: None)
    state, why = app_mod._login_check("claude-code", CLAUDE)
    assert state is False and "не найден Claude Code CLI" in why
    assert "модель" not in calls


def test_stop_while_the_model_loads_is_prompt(tmp_path, monkeypatch, capsys):
    gate = threading.Event()
    heavy = _Heavy(monkeypatch)
    _staged(heavy, asr_gate=gate)
    ep = tmp_path / "live.json"
    seen = {}

    def client():
        try:
            deadline = time.monotonic() + 20
            while True:
                try:
                    info = json.loads(ep.read_text(encoding="utf-8"))
                    if info.get("ready"):
                        break
                except (OSError, ValueError):
                    pass
                assert time.monotonic() < deadline, "ассистент так и не стал готов"
                time.sleep(0.02)
            seen["info"] = info
            base = f"http://127.0.0.1:{info['port']}"
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            opener.open(urllib.request.Request(f"{base}/stop", data=b"", method="POST"),
                        timeout=10).close()
        except BaseException as e:
            seen["error"] = repr(e)
            heavy.emergency_stop()

    threading.Thread(target=client, daemon=True).start()
    began = time.monotonic()
    try:
        _run(tmp_path, open_browser=False, port=0, endpoint_file=str(ep))
    finally:
        gate.set()
    assert "error" not in seen, seen.get("error")
    assert time.monotonic() - began < 15
    assert seen["info"]["capturing"] is True
    assert seen["info"]["loading"]["asr"] == {"state": app_mod.LOADING}
    assert "begin" not in heavy.calls and heavy.engine.stopped
    assert "Остановлено:" in capsys.readouterr().out  # звук шёл — запись дописана


def test_attached_assistant_lowers_its_priority_only_once_ready(tmp_path, monkeypatch):
    folder = tmp_path / "rec" / "2026-10-03_09-00"
    folder.mkdir(parents=True)
    heavy = _Heavy(monkeypatch, digester_run=_done)
    _staged(heavy)
    real_on_engine = heavy.on_engine

    def on_engine(engine):
        real_on_engine(engine)
        engine.attach_positions = {"mic.wav": 0.0}
        engine.catchup_progress = lambda: None
        engine.start_catchup = lambda tracks, info=None: True

    heavy.on_engine = on_engine
    monkeypatch.setattr(app_mod, "_lower_priority", lambda: heavy.calls.append("lower"))
    _run(tmp_path, open_browser=False, port=0, attach_to=str(folder), tap_port=1,
         tap_token="t" * 32)
    assert heavy.calls.index("lower") > heavy.calls.index("begin")


def test_cli_turns_text_errors_into_the_no_retry_exit_code(capsys):
    from meet import cli

    with pytest.raises(SystemExit) as exc:
        with cli._fatal_exit_code():
            raise SystemExit("Запись уже идёт (папка x)")
    assert exc.value.code == app_mod.EXIT_FATAL
    assert "Запись уже идёт" in capsys.readouterr().err
    with pytest.raises(SystemExit) as exc:
        with cli._fatal_exit_code():
            raise SystemExit(0)
    assert exc.value.code == 0


def test_view_says_what_is_starting(tmp_path):
    from meet.assist.app import AssistState
    from meet.assist.bus import TranscriptBus
    from meet.assist.live_state import LiveState

    state = AssistState(bus=TranscriptBus(), live=LiveState(), glossary="", vault=None,
                        cwd=tmp_path)
    assert "starting" not in state.view()
    sig = state.signature()
    state.ready, state.stage = False, app_mod.STAGE_ASR
    assert state.view()["starting"] == app_mod.STAGE_ASR
    assert state.signature() != sig


def test_missing_whisper_model_is_refused_not_downloaded(tmp_path, monkeypatch):
    from meet import asr, live_asr, models

    class FakeTranscriber:
        model_name = "Systran/faster-whisper-medium"

    monkeypatch.setattr(asr, "Transcriber", FakeTranscriber)
    monkeypatch.setattr(models, "downloaded", lambda repo_id: False)
    cfg = Settings.from_raw({"assist": {"live_asr": "whisper"}})
    with pytest.raises(live_asr.ModelMissing, match="не скачана"):
        live_asr.pick(cfg, log=lambda line: None)
    heavy = _Heavy(monkeypatch)
    monkeypatch.setattr(live_asr, "pick", lambda cfg, log=print: (_ for _ in ()).throw(
        live_asr.ModelMissing(live_asr.MODEL_MISSING)))
    with pytest.raises(SystemExit, match="модель распознавания не скачана"):
        _run(tmp_path, open_browser=False, port=0)
    assert heavy.engine is None


def test_whole_lines_keep_thread_output_apart(capsys):
    import sys

    with app_mod._whole_lines():
        threads = [threading.Thread(target=lambda i=i: [print(f"поток {i} строка {k}")
                                                         for k in range(50)])
                   for i in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        sys.stdout.write("хвост")
    out = capsys.readouterr().out.splitlines()
    assert len(out) == 201 and out[-1] == "хвост"
    assert all(line.startswith("поток ") or line == "хвост" for line in out)


def test_short_whisper_names_are_not_refused(monkeypatch):
    from meet import live_asr, models

    monkeypatch.setattr(models, "downloaded", lambda repo_id: False)
    assert live_asr._on_disk("medium") is True  # не знаем, где кэш, — не мешаем
    assert live_asr._on_disk("Systran/faster-whisper-medium") is False


def test_live_whisper_loads_offline_and_refuses_instead_of_downloading(monkeypatch):
    """Живой старт не качает модель и при неполном кэше: Hugging Face на время
    загрузки «вне сети», сбой загрузки с диска — отказ ModelMissing."""
    import sys
    import types

    from meet import live_asr

    constants = types.SimpleNamespace(HF_HUB_OFFLINE=False)
    hub = types.ModuleType("huggingface_hub")
    hub.constants = constants
    monkeypatch.setitem(sys.modules, "huggingface_hub", hub)
    monkeypatch.setitem(sys.modules, "huggingface_hub.constants", constants)
    seen = []

    def load_ok():
        seen.append(constants.HF_HUB_OFFLINE)

    live_asr._without_download(load_ok)()
    assert seen == [True] and constants.HF_HUB_OFFLINE is False

    def load_partial():
        seen.append(constants.HF_HUB_OFFLINE)
        raise FileNotFoundError("model.bin")

    with pytest.raises(live_asr.ModelMissing, match="скачана не полностью"):
        live_asr._without_download(load_partial)()
    assert constants.HF_HUB_OFFLINE is False

    def load_oom():
        raise RuntimeError("CUDA failed: out of memory")

    with pytest.raises(RuntimeError, match="memory"):
        live_asr._without_download(load_oom)()


def test_live_pick_wraps_the_whisper_load(monkeypatch):
    from meet import asr, live_asr, models

    class FakeTranscriber:
        model_name = "Systran/faster-whisper-medium"

        def load(self):
            raise FileNotFoundError("model.bin")

    monkeypatch.setattr(asr, "Transcriber", FakeTranscriber)
    monkeypatch.setattr(models, "downloaded", lambda repo_id: True)
    model = live_asr.pick(Settings.from_raw({"assist": {"live_asr": "whisper"}}),
                          log=lambda line: None)
    with pytest.raises(live_asr.ModelMissing):
        model.load()


def test_only_missing_files_become_a_missing_model(monkeypatch):
    """Неполный кэш — «скачайте заново»; CUDA, доступ, тип вычислений — как
    есть: у загрузчика на них свои откаты и честный текст."""
    from meet import live_asr

    def loading(error):
        def load():
            raise error
        return live_asr._without_download(load)

    class LocalEntryNotFoundError(Exception):
        pass

    for missing in (FileNotFoundError("model.bin"), LocalEntryNotFoundError("нет в кэше"),
                    RuntimeError("Unable to open file 'model.bin' in model 'x'")):
        with pytest.raises(live_asr.ModelMissing):
            loading(missing)()
    for other in (RuntimeError("CUDA failed with error no CUDA-capable device"),
                  PermissionError("доступ запрещён"),
                  ValueError("Requested int8_float16 compute type is not supported"),
                  RuntimeError("CUDA failed: out of memory")):
        with pytest.raises(type(other)) as got:
            loading(other)()
        assert got.value is other


def test_unexpected_exception_ends_with_one_readable_line(capsys):
    """Многострочное сообщение исключения — одной строкой после traceback'а:
    по ней резидент показывает причину."""
    from meet import cli, live_control

    with pytest.raises(SystemExit) as exc:
        with cli._fatal_exit_code():
            raise RuntimeError("первая строка\nвторая строка")
    assert exc.value.code == 1
    err = capsys.readouterr().err.strip().splitlines()
    assert err[-1] == "Ассистент упал: RuntimeError: первая строка вторая строка"
    assert any(line.startswith("Traceback") for line in err)
    assert app_mod.CRASH_MARK == live_control.CRASH_MARK


def test_resident_shows_the_crash_line_after_a_multiline_message(tmp_path):
    from meet import live_control

    log = tmp_path / "live.log"
    log.write_text("\n".join([
        "Traceback (most recent call last):",
        '  File "x.py", line 1',
        "RuntimeError: первая строка",
        "вторая строка",
        "Ассистент упал: RuntimeError: первая строка вторая строка",
    ]) + "\n", encoding="utf-8")
    assert live_control._child_error(log, 0, 1) == \
        "Ассистент упал: RuntimeError: первая строка вторая строка"
    assert live_control.recording_goes_on(live_control._child_error(log, 0, 1), ready=True) == \
        "Ассистент упал — запись продолжается: RuntimeError: первая строка вторая строка"
