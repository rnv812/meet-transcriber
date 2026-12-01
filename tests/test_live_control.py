"""Резидент управляет живым режимом: дочерний `meet assist` под LiveControl.

Настоящий `meet assist` здесь не запускается никогда (модели, аудио, вызовы
модели). Вместо него — процесс-заглушка: тот же контракт (файл эндпоинта с
pid, `/stop`, `/events`, `/ask`, `/task`), поднятый крошечным `http.server`.
Процесс настоящий: так проверяются Popen, журнал `live.log` и убийство дерева.
"""

import json
import os
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request

import pytest

from meet import control, events, jobs, library, live_control, tray, tray_control

STUB = r'''
import json, os, subprocess, sys, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

mode, notes = sys.argv[1], sys.argv[2]
args = sys.argv[3:]
endpoint = args[args.index("--endpoint-file") + 1]
out = args[args.index("--out") + 1]


def note(name, text=""):
    with open(os.path.join(notes, name), "a", encoding="utf-8") as f:
        f.write(text + "\n")


note("argv", json.dumps(args, ensure_ascii=False))
note("env_token", os.environ.get("MEET_TAP_TOKEN", "-"))
note("runs")
runs = len(open(os.path.join(notes, "runs"), encoding="utf-8").read().splitlines())
if mode == "fail-once" and runs == 1:
    # Первый запуск падает до готовности (как сбой загрузки модели), второй — штатно.
    print("Traceback (most recent call last):", flush=True)
    print("RuntimeError: модель не загрузилась", flush=True)
    sys.exit(1)
if mode == "fatal":
    # Ошибка, которую повтор не исправит (SystemExit с текстом у настоящего ребёнка).
    print("Авторизация Claude не прошла: войдите заново", flush=True)
    sys.exit(78)  # EXIT_FATAL
if mode == "progress-crash":
    # Строка хода работы, а потом молча упал (как нативный сбой после загрузки модели).
    print("старт: модель распознавания загружена — за 19.5 с", flush=True)
    os._exit(-1073741819)
if mode == "native-crash":
    os._exit(-1073741819)  # 0xC0000005 — без единой строки в журнале
attach = args[args.index("--attach-to") + 1] if "--attach-to" in args else None
if attach:
    # Как настоящий ребёнок: отвод звука записи — по порту и токену.
    import socket
    tap = socket.create_connection(("127.0.0.1", int(args[args.index("--tap-port") + 1])), 5)
    tap.sendall(os.environ["MEET_TAP_TOKEN"].encode("ascii") + b"\n")
    note("tap_header", tap.makefile("rb").readline().decode("utf-8").strip())
if mode == "no-provider":
    print("Подключите Claude Code, Codex, OpenCode или Antigravity CLI в настройках", file=sys.stderr, flush=True)
    sys.exit(78)  # EXIT_FATAL: текст отказа, как у настоящего ребёнка
if mode == "slow":
    time.sleep(60)
    sys.exit(0)
folder = attach or os.path.join(out, "2026-10-01_10-00")
os.makedirs(folder, exist_ok=True)
if not attach:  # дорожки подключённого пишет запись резидента, не ассистент
    with open(os.path.join(folder, "sys.opus"), "wb") as f:
        f.write(b"x")
stop = threading.Event()


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _json(self, status, payload):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        last = self.headers.get("Last-Event-ID")
        note("last_event_id", last or "-")
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        start = int(last) + 1 if last else 0
        self.wfile.write(b'event: state\ndata: {"status": null, "digest": "", "transcript": []}\n\n')
        self.wfile.write(b'event: qa\ndata: {"qa": []}\n\n')
        self.wfile.write('event: qa_partial\ndata: {"id": 1, "a": "Отв"}\n\n'.encode("utf-8"))
        self.wfile.write('event: voices\ndata: {"rev": 1, "speakers": {"sys:0": "Демьян"}, "hidden": []}\n\n'
                         .encode("utf-8"))
        self.wfile.write(b'event: debug\ndata: {}\n\n')
        for i in range(start, 3):
            data = json.dumps({"t": "00:0%d" % i, "speaker": "Демьян", "text": "реплика %d" % i},
                              ensure_ascii=False)
            self.wfile.write(("event: line\nid: %d\ndata: %s\n\n" % (i, data)).encode("utf-8"))
        self.wfile.write('event: line_partial\ndata: {"track": "sys", "speaker": "Собеседник", '
                         '"text": "добрый", "t": 3.0}\n\n'.encode("utf-8"))
        self.wfile.flush()
        try:
            while not stop.is_set():
                self.wfile.write(b": ping\n\n")
                self.wfile.flush()
                time.sleep(0.05)
        except OSError:
            note("events_closed")

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length) or b"{}")
        if self.headers.get("Origin"):
            note("origin", self.headers["Origin"])
        if self.path == "/stop":
            note("stop")
            note("stop_body", json.dumps(body, sort_keys=True))
            self._json(200, {"ok": True})
            stop.set()
        elif self.path == "/ask":
            note("ask", body.get("question", ""))
            note("ask_body", json.dumps(body, ensure_ascii=False, sort_keys=True))
            self._json(200, {"answer": "ответ: " + body.get("question", "")})
        elif self.path == "/hint":
            note("hint", json.dumps(body, ensure_ascii=False, sort_keys=True))
            self._json(200, {"ok": True, "changed": True})
        elif self.path == "/task":
            note("task", body.get("task", ""))
            self.send_response(204)
            self.end_headers()
        elif self.path == "/crash":
            self._json(200, {"ok": True})
            self.wfile.flush()
            time.sleep(0.2)  # ответ дошёл до клиента, а не оборван выходом
            print("RuntimeError: устройство пропало", flush=True)
            os._exit(3)


class Srv(ThreadingHTTPServer):
    def server_bind(self):
        # Без socket.getfqdn() из HTTPServer.server_bind: обратный DNS на
        # раннере macOS отвечает дольше, чем тест ждёт старта.
        import socketserver
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = "127.0.0.1", self.server_address[1]


note("server_start")
srv = Srv(("127.0.0.1", 0), H)
srv.daemon_threads = True
note("server_bound")
threading.Thread(target=srv.serve_forever, daemon=True).start()
if mode == "hang":
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    note("grandchild", str(child.pid))


def publish(**extra):
    tmp = endpoint + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        info = {"port": srv.server_address[1], "pid": os.getpid(), "folder": folder, **extra}
        if mode == "fallback":
            info["devices_fallback"] = [{"kind": "mic", "name": "USB-микрофон",
                                         "device": "Микрофон"}]
        json.dump(info, f)
    os.replace(tmp, endpoint)


def gate(name):
    # Шаг старта ждёт файла-разрешения от теста (или /stop).
    while not os.path.exists(os.path.join(notes, name)) and not stop.is_set():
        time.sleep(0.02)


if mode in ("staged", "stall", "crash-loading"):
    # Новый протокол: порт — сразу, затем захват звука, затем готовность.
    publish(ready=False, capturing=False, stage="подключаюсь к записи…")
    if mode == "stall":
        stop.wait()
        sys.exit(0)
    gate("capture")
    publish(ready=False, capturing=True, stage="загружаю модель распознавания…")
    if mode == "crash-loading":
        gate("crash")
        print("Traceback (most recent call last):", flush=True)
        print("OSError: модель повреждена", flush=True)
        sys.exit(1)
    gate("ready")
    if stop.is_set():
        note("stopped_before_ready")
    else:
        publish(ready=True, capturing=True)
elif mode == "loading":
    # Готов сразу со звуком, распознавание и агент догружаются после (`loading`).
    publish(ready=True, capturing=True, loading={"asr": {"state": "loading"}, "agent": {"state": "loading"}})
    gate("asr")
    publish(ready=True, capturing=True, loading={"asr": {"state": "ready"}, "agent": {"state": "loading"}})
    gate("agent")
    publish(ready=True, capturing=True, loading={
        "asr": {"state": "ready"},
        "agent": {"state": "error", "error": "вход в Claude Code не выполнен (claude auth login)"}})
else:
    publish()
note("published")
print("Ассистент: http://127.0.0.1:%d/" % srv.server_address[1], flush=True)
stop.wait()
if mode == "hang":
    time.sleep(60)  # не дописывает запись вовсе (застрял до финализации)
if mode == "slow-finalize":
    time.sleep(1.0)  # финальный проход распознавания
time.sleep(0.1)
for attempt in range(20):  # как remove_endpoint: резидент мог читать файл
    try:
        os.remove(endpoint)  # как run_assist: после engine.stop(), до выхода
        break
    except PermissionError:
        time.sleep(0.05)
if mode == "stop-error":
    print("RuntimeError: финальный проход упал", flush=True)
    sys.exit(1)
if mode == "linger-error":
    # engine.stop() упал, а застрявший вызов модели держит процесс
    print("RuntimeError: дорожка не закрылась", flush=True)
    time.sleep(60)
print("Остановлено: " + folder, flush=True)
if mode == "linger":
    time.sleep(60)  # дописал, но застрявший вызов модели держит процесс
'''


def _wait_for(predicate, timeout: float = 10.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.02)
    raise AssertionError("не дождались" + _child_log_tail())


def _child_log_tail() -> str:
    """Хвост журнала ребёнка (live.log) — в текст сбоя: на раннере CI иначе не
    видно, на чём ассистент остановился."""
    out = ""
    try:
        text = live_control.log_path().read_text(encoding="utf-8", errors="replace")
        out += "\nжурнал ребёнка:\n" + text[-3000:]
    except OSError:
        pass
    try:
        info = json.loads(live_control.endpoint_path().read_text(encoding="utf-8"))
        out += f"\nэндпоинт: {info}"
        import psutil

        out += f"\nродители pid {info.get('pid')}: {[p.pid for p in psutil.Process(info['pid']).parents()]}"
    except Exception as e:  # диагностика не должна ронять сам тест
        out += f"\nэндпоинт не прочитан: {type(e).__name__}: {e}"
    try:
        import psutil

        for child in psutil.Process().children(recursive=True):
            with child.oneshot():
                out += f"\nребёнок {child.pid} {child.status()}: {' '.join(child.cmdline())[:300]}"
    except Exception as e:
        out += f"\nдети не прочитаны: {type(e).__name__}: {e}"
    notes = live_control.endpoint_path().parent.parent / "notes"
    if notes.is_dir():
        out += f"\nзаметки заглушки: {sorted(p.name for p in notes.iterdir())}"
    return out


class Stub:
    """Фабрика spawn: подменяет `-m meet.cli assist` скриптом-заглушкой,
    остальные аргументы (эндпоинт, порт, папка) передаёт как есть."""

    def __init__(self, tmp_path, mode: str = "ok") -> None:
        self.script = tmp_path / "stub_assist.py"
        self.script.write_text(STUB, encoding="utf-8")
        self.notes = tmp_path / "notes"
        self.notes.mkdir(exist_ok=True)
        self.mode = mode
        self.argv: list | None = None
        self.processes: list = []

    def __call__(self, argv, log_file, extra_env=None):
        self.argv = list(argv)
        tail = argv[argv.index("assist") + 1:]
        process = live_control._spawn_process(
            [sys.executable, str(self.script), self.mode, str(self.notes), *tail], log_file,
            extra_env)
        self.processes.append(process)
        return process

    def note(self, name: str) -> list[str]:
        path = self.notes / name
        if not path.exists():
            return []
        return path.read_text(encoding="utf-8").splitlines()

    def cleanup(self) -> None:
        for process in self.processes:
            if process.poll() is None:
                jobs._kill_tree(process)
            process.wait(timeout=10)


class Recorder:
    def __init__(self, bus) -> None:
        self.events: list = []
        bus.subscribe(self.events.append)

    def kinds(self) -> list[str]:
        return [e.kind for e in self.events if e.kind.startswith("live.")]

    def last(self, kind: str):
        return [e for e in self.events if e.kind == kind][-1]


@pytest.fixture
def data_dir(monkeypatch, tmp_path):
    monkeypatch.setenv("MEET_DATA_DIR", str(tmp_path / "data"))
    return tmp_path / "data"


@pytest.fixture
def make_live(data_dir, tmp_path):
    made: list = []

    def make(mode: str = "ok", **kwargs):
        stub = Stub(tmp_path, mode)
        bus = events.EventBus()
        live = live_control.LiveControl(bus, spawn=stub, **kwargs)
        made.append((live, stub))
        return live, stub, Recorder(bus)

    try:
        yield make
    finally:
        for live, stub in made:
            live.stop(wait=True)
            stub.cleanup()


def _active(live) -> bool:
    return live.status()["active"]


def _idle(live) -> bool:
    status = live.status()
    return not status["active"] and not status["starting"]


# --- LiveControl -------------------------------------------------------------


def test_start_spawns_assist_and_becomes_active(make_live, data_dir, tmp_path):
    live, stub, rec = make_live()
    out_root = tmp_path / "recordings"
    before = time.time()
    reply = live.start(out_root)
    # Не ждёт загрузки модели: ответ сразу, статус дальше — событиями.
    assert reply["ok"] is True and reply["starting"] is True and reply["active"] is False
    # Секундомер панели — с начала слушания, без прогрева модели.
    assert reply["started_at"] is None
    _wait_for(lambda: _active(live))
    status = live.status()
    assert status["starting"] is False and status["error"] is None
    assert before <= status["started_at"] <= time.time()
    assert status["folder"] == str(out_root / "2026-10-01_10-00")
    assert stub.argv[:4] == [sys.executable, "-m", "meet.cli", "assist"]
    for flag in ("--no-browser",):
        assert flag in stub.argv
    assert stub.argv[stub.argv.index("--port") + 1] == "0"
    assert stub.argv[stub.argv.index("--endpoint-file") + 1] == str(data_dir / "live.json")
    assert stub.argv[stub.argv.index("--out") + 1] == str(out_root)
    assert rec.kinds()[:2] == [live_control.LIVE_STARTING, live_control.LIVE_STARTED]
    assert rec.last(live_control.LIVE_STARTED).data["folder"] == status["folder"]


def test_second_start_is_refused(make_live, tmp_path):
    live, _, _ = make_live()
    live.start(tmp_path / "recordings")
    with pytest.raises(live_control.LiveBusy):
        live.start(tmp_path / "recordings")
    _wait_for(lambda: _active(live))
    with pytest.raises(live_control.LiveBusy):
        live.start(tmp_path / "recordings")


def test_stop_asks_child_and_reports_stopped(make_live, data_dir, tmp_path):
    live, stub, rec = make_live()
    live.start(tmp_path / "recordings")
    _wait_for(lambda: _active(live))
    folder = live.status()["folder"]
    reply = live.stop()
    assert reply["ok"] is True
    _wait_for(lambda: _idle(live))
    assert stub.note("stop") == [""]
    assert stub.note("origin") == []  # без Origin: дочерний отказал бы в POST
    assert rec.kinds()[-1] == live_control.LIVE_STOPPED
    assert rec.last(live_control.LIVE_STOPPED).data["folder"] == folder
    assert live.status() == {"active": False, "starting": False, "stopping": False,
                             "ready": False, "stage": None, "error_at": None, "error_folder": None,
                             "finishing": False, "with_recording": False,
                             "folder": None, "error": None, "started_at": None,
                             "attached": False, "ended_by": "stop", "loading": None}
    assert not (data_dir / "live.json").exists()


def test_stop_when_idle_is_honest(make_live):
    live, _, rec = make_live()
    reply = live.stop()
    assert reply["ok"] is False and reply["action"] == "not-live"
    assert rec.kinds() == []


def test_child_failing_before_endpoint_reports_its_text_promptly(make_live, data_dir,
                                                                 tmp_path):
    live, _, rec = make_live("no-provider")
    began = time.monotonic()
    live.start(tmp_path / "recordings")
    _wait_for(lambda: live_control.LIVE_FAILED in rec.kinds())
    assert time.monotonic() - began < 10  # не ждём 60 с таймаута старта
    error = rec.last(live_control.LIVE_FAILED).data["error"]
    assert error == "Подключите Claude Code, Codex, OpenCode или Antigravity CLI в настройках"
    status = live.status()
    assert status["active"] is False and status["starting"] is False
    assert status["error"] == error
    log = (data_dir / "logs" / "live.log").read_text(encoding="utf-8")
    assert "Подключите Claude Code" in log


def test_unexpected_exit_reports_failure_with_log_line(make_live, tmp_path):
    live, stub, rec = make_live()
    live.start(tmp_path / "recordings")
    _wait_for(lambda: _active(live))
    port = live._port
    urllib.request.urlopen(urllib.request.Request(
        f"http://127.0.0.1:{port}/crash", data=b"{}", method="POST"), timeout=5).close()
    _wait_for(lambda: live_control.LIVE_FAILED in rec.kinds())
    failed = rec.last(live_control.LIVE_FAILED).data
    assert failed["error"] == "RuntimeError: устройство пропало"
    assert failed["folder"].endswith("2026-10-01_10-00")
    assert live_control.LIVE_STOPPED not in rec.kinds()
    assert live.status()["error"] == "RuntimeError: устройство пропало"


def test_error_is_cleared_by_next_start(make_live, tmp_path):
    live, stub, rec = make_live("no-provider")
    live.start(tmp_path / "recordings")
    _wait_for(lambda: live.status()["error"])
    stub.mode = "ok"
    live.start(tmp_path / "recordings")
    assert live.status()["error"] is None
    _wait_for(lambda: _active(live))


def test_start_timeout_kills_child(make_live, tmp_path):
    live, stub, rec = make_live("slow", start_timeout=0.5)
    live.start(tmp_path / "recordings")
    _wait_for(lambda: live_control.LIVE_FAILED in rec.kinds())
    assert "не запустился" in rec.last(live_control.LIVE_FAILED).data["error"]
    assert stub.processes[0].poll() is not None


def test_stop_during_start_does_not_wait_for_the_model(make_live, tmp_path):
    live, stub, rec = make_live("slow")
    live.start(tmp_path / "recordings")
    began = time.monotonic()
    live.stop(wait=True)
    assert time.monotonic() - began < 10
    assert _idle(live)
    assert rec.kinds()[-1] == live_control.LIVE_STOPPED
    assert rec.last(live_control.LIVE_STOPPED).data["folder"] is None


def test_stuck_child_is_killed_with_its_tree_after_stop_timeout(make_live, tmp_path):
    psutil = pytest.importorskip("psutil")
    # Дедлайн с запасом: заглушка должна успеть записать заметку о /stop до
    # убийства (0.5 с под нагрузкой проигрывали эту гонку).
    live, stub, rec = make_live("hang", stop_timeout=3.0)
    live.start(tmp_path / "recordings")
    _wait_for(lambda: _active(live))
    _wait_for(lambda: stub.note("grandchild"))
    grandchild = int(stub.note("grandchild")[0])
    live.stop(wait=True)
    assert _idle(live)
    assert stub.note("stop") == [""]
    # Не дописал запись к дедлайну: остановка, но запись неполная — с ошибкой.
    assert rec.kinds()[-1] == live_control.LIVE_STOPPED
    stopped = rec.last(live_control.LIVE_STOPPED).data
    assert stopped["complete"] is False and "не дописал" in stopped["error"]
    assert live.status()["error"] == stopped["error"]
    _wait_for(lambda: not psutil.pid_exists(grandchild)
              or psutil.Process(grandchild).status() == psutil.STATUS_ZOMBIE)


def test_finalized_child_is_released_without_waiting_for_its_exit(make_live, tmp_path):
    """Дописал запись (убрал файл эндпоинта), но висит на вызове модели: конец
    живого режима — сразу, а не через 90 с; остаток дерева добит."""
    live, stub, rec = make_live("linger", finalize_grace=0.3)
    live.start(tmp_path / "recordings")
    _wait_for(lambda: _active(live))
    began = time.monotonic()
    live.stop()
    _wait_for(lambda: not live.busy(), timeout=5)
    assert time.monotonic() - began < 5
    stopped = rec.last(live_control.LIVE_STOPPED).data
    assert stopped["complete"] is True and stopped["error"] is None
    assert live.status()["error"] is None
    assert stub.processes[0].poll() is not None


def test_finalize_error_of_lingering_child_is_not_hidden(make_live, tmp_path):
    """Убрал эндпоинт, но «Остановлено:» не напечатал (engine.stop() упал) и
    висит на вызове модели: добитый процесс — не повод терять причину."""
    live, stub, rec = make_live("linger-error", finalize_grace=0.3)
    live.start(tmp_path / "recordings")
    _wait_for(lambda: _active(live))
    live.stop()
    _wait_for(lambda: not live.busy(), timeout=5)
    stopped = rec.last(live_control.LIVE_STOPPED).data
    assert stopped["error"] == "RuntimeError: дорожка не закрылась"
    assert stopped["complete"] is True  # дорожки на диске — расшифровывать


def test_shutdown_join_fits_the_shell_timeout():
    """Оболочка ждёт ответа /shutdown 70 с (api.rs LONG_TIMEOUT)."""
    assert live_control.JOIN_SLACK_S == 5.0
    assert live_control.SHUTDOWN_WAIT_S + live_control.JOIN_SLACK_S < 70


def test_live_start_and_attach_fit_the_shell_timeout():
    """Оболочка ждёт ответа /live/start и /live/attach 30 с (api.rs
    LIVE_TIMEOUT). Худший случай /live/start: проверка провайдера (до ~1 с,
    TCP к локальной модели), ожидание устройств записи, обрыв хвоста прошлого
    ассистента (дедлайн + ожидание потока), запуск ребёнка — с запасом."""
    worst = (1.0 + tray_control.LIVE_RECORD_WAIT_S
             + tray_control.TAIL_CUT_WAIT_S + live_control.JOIN_SLACK_S + 1.0)
    assert worst + 5.0 <= 30.0


def test_attach_from_live_start_checks_the_provider_once(resident, monkeypatch):
    """«Запись с ассистентом» уже проверила провайдера — подключение не
    проверяет его второй раз (это TCP к локальной модели, до секунды)."""
    from meet.llm import detect

    calls = []
    monkeypatch.setattr(detect, "available",
                        lambda base_url=None, **kw: calls.append(1) or {"codex": {"found": True}})
    reply = resident.live_start()
    assert reply["ok"] is True
    assert len(calls) == 1


def test_stop_error_is_surfaced_and_recording_kept(make_live, tmp_path):
    live, stub, rec = make_live("stop-error")
    live.start(tmp_path / "recordings")
    _wait_for(lambda: _active(live))
    live.stop(wait=True)
    stopped = rec.last(live_control.LIVE_STOPPED).data
    assert stopped["error"] == "RuntimeError: финальный проход упал"
    assert stopped["complete"] is True  # дорожки на диске — расшифровывать
    assert live.status()["error"] == "RuntimeError: финальный проход упал"
    assert live_control.LIVE_FAILED not in rec.kinds()


def test_failed_stop_request_is_retried_once(make_live, tmp_path):
    live, stub, rec = make_live()
    live.start(tmp_path / "recordings")
    _wait_for(lambda: _active(live))
    real, calls = live._request, []

    def flaky(port, path, payload, timeout):
        calls.append(path)
        if len(calls) == 1:
            raise RuntimeError("ассистент не отвечает: timed out")
        return real(port, path, payload, timeout)

    live._request = flaky
    live.stop(wait=True)
    assert calls == ["/stop", "/stop"]
    assert stub.note("stop") == [""]
    assert rec.last(live_control.LIVE_STOPPED).data["complete"] is True


def test_undelivered_stop_waits_for_deadline_instead_of_killing(make_live, tmp_path):
    live, stub, rec = make_live(stop_timeout=1.0)
    live.start(tmp_path / "recordings")
    _wait_for(lambda: _active(live))

    def down(port, path, payload, timeout):
        raise RuntimeError("ассистент не отвечает")

    live._request = down
    live.stop()
    time.sleep(0.3)
    assert stub.processes[0].poll() is None  # не убит сразу
    _wait_for(lambda: not live.busy())
    stopped = rec.last(live_control.LIVE_STOPPED).data
    assert stopped["complete"] is False and stopped["error"]


def test_previous_stopped_precedes_next_starting(data_dir, tmp_path):
    """Медленный подписчик на `live.stopped` не даёт следующему старту
    обогнать конец прошлого запуска в шине."""
    stub = Stub(tmp_path)
    bus = events.EventBus()
    in_stopped = threading.Event()

    def slow(event):
        if event.kind == live_control.LIVE_STOPPED:
            in_stopped.set()
            time.sleep(0.5)

    bus.subscribe(slow)
    rec = Recorder(bus)
    live = live_control.LiveControl(bus, spawn=stub)
    try:
        live.start(tmp_path / "recordings")
        _wait_for(lambda: _active(live))
        live.stop()
        assert in_stopped.wait(timeout=10)
        live.start(tmp_path / "recordings")
        kinds = rec.kinds()
        last_starting = len(kinds) - 1 - kinds[::-1].index(live_control.LIVE_STARTING)
        assert kinds.index(live_control.LIVE_STOPPED) < last_starting
    finally:
        live.stop(wait=True)
        stub.cleanup()


def test_stop_timeout_argument_shortens_the_deadline(make_live, tmp_path):
    live, stub, rec = make_live("hang", stop_timeout=60)
    live.start(tmp_path / "recordings")
    _wait_for(lambda: _active(live))
    began = time.monotonic()
    live.stop(wait=True, timeout=0.5)
    assert time.monotonic() - began < 10
    assert not live.busy()


def test_stale_endpoint_file_is_removed_before_spawn(make_live, data_dir, tmp_path):
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / "live.json").write_text(
        json.dumps({"port": 1, "pid": 999999, "folder": "C:/старое"}), encoding="utf-8")
    live, stub, _ = make_live("slow")
    live.start(tmp_path / "recordings")
    assert not (data_dir / "live.json").exists()
    assert live.status()["folder"] is None


def _spawn_orphan(stub, data_dir, tmp_path):
    """Ребёнок прошлого резидента, умершего жёстко: процесс жив, файл
    эндпоинта на месте, а нового LiveControl он не знает."""
    data_dir.mkdir(parents=True, exist_ok=True)
    endpoint = data_dir / "live.json"
    argv = [sys.executable, "-m", "meet.cli", "assist", "--no-browser", "--port", "0",
            "--endpoint-file", str(endpoint), "--out", str(tmp_path / "recordings")]
    with open(tmp_path / "orphan.log", "ab") as log_file:
        process = stub(argv, log_file)
    _wait_for(lambda: endpoint.exists())
    return process, endpoint


def test_orphan_child_of_dead_resident_is_adopted_and_stopped(data_dir, tmp_path):
    pytest.importorskip("psutil")
    stub = Stub(tmp_path)
    try:
        process, endpoint = _spawn_orphan(stub, data_dir, tmp_path)
        logged = []
        live = live_control.LiveControl(events.EventBus(), spawn=stub,
                                        log=logged.append)
        assert live.adopt_orphan() is True
        _wait_for(lambda: stub.note("stop") == [""])
        process.wait(timeout=10)  # дописал запись и вышел сам
        assert not endpoint.exists()  # файл убрал он, а не мы до /stop
        assert any("прошлого запуска" in line for line in logged)
    finally:
        stub.cleanup()


def test_adopt_without_orphan_removes_stale_file(data_dir):
    data_dir.mkdir(parents=True, exist_ok=True)
    endpoint = data_dir / "live.json"
    endpoint.write_text(json.dumps({"port": 1, "pid": 999999, "folder": "F"}),
                        encoding="utf-8")
    live = live_control.LiveControl(events.EventBus(), spawn=None)
    assert live.adopt_orphan() is False
    assert not endpoint.exists()
    assert live.adopt_orphan() is False  # файла нет — тихо


def test_start_while_orphan_finalizes_is_refused_and_keeps_its_file(data_dir, tmp_path):
    pytest.importorskip("psutil")
    stub = Stub(tmp_path, "slow-finalize")
    try:
        process, endpoint = _spawn_orphan(stub, data_dir, tmp_path)
        live = live_control.LiveControl(events.EventBus(), spawn=stub)
        with pytest.raises(live_control.LiveBusy, match="дописывает"):
            live.start(tmp_path / "recordings")
        assert len(stub.processes) == 1  # нового ребёнка не запускали
        _wait_for(lambda: stub.note("stop") == [""])  # и прошлого остановили
        process.wait(timeout=10)
    finally:
        stub.cleanup()


def test_child_gets_resident_pid_as_parent(make_live, tmp_path):
    live, stub, _ = make_live("slow")
    live.start(tmp_path / "recordings")
    assert stub.argv[stub.argv.index("--parent-pid") + 1] == str(os.getpid())


def test_resident_start_adopts_orphan(monkeypatch, tmp_path):
    """Резидент при старте API забирает ребёнка прошлого запуска."""
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.delenv("MEET_DATA_DIR", raising=False)
    adopted = []

    class FakeLive:
        def adopt_orphan(self):
            adopted.append(True)
            return False

    class FakeServer:
        def __init__(self, state, **kw):
            self.state = state

        def start(self, pid=None):
            pass

    class FakeState:
        def __init__(self, app):
            self.live = FakeLive()

    monkeypatch.setattr(control, "ControlServer", FakeServer)
    monkeypatch.setattr(tray, "TrayControl", FakeState)
    tray.TrayApp(start_now=False)._start_control_api()
    assert adopted == [True]


def test_endpoint_of_another_process_is_ignored(tmp_path):
    path = tmp_path / "live.json"
    path.write_text(json.dumps({"port": 5, "pid": 111, "folder": "F"}), encoding="utf-8")
    assert live_control._read_endpoint(path, 222) is None
    assert live_control._read_endpoint(path, 111) == {"port": 5, "pid": 111, "folder": "F"}
    path.write_text("{битый", encoding="utf-8")
    assert live_control._read_endpoint(path, 111) is None
    assert live_control._read_endpoint(tmp_path / "нет.json", 111) is None


def test_ask_and_task_are_proxied(make_live, tmp_path):
    live, stub, _ = make_live()
    live.start(tmp_path / "recordings")
    _wait_for(lambda: _active(live))
    assert live.ask("что решили?") == {"answer": "ответ: что решили?"}
    assert live.task("Ревью архитектуры") == {"ok": True}
    assert stub.note("ask") == ["что решили?"]
    assert stub.note("task") == ["Ревью архитектуры"]
    assert live.hint("h2", "dismiss") == {"ok": True, "changed": True}
    assert json.loads(stub.note("hint")[0]) == {"action": "dismiss", "id": "h2"}
    live.ask("", "missed", 300.0)
    assert json.loads(stub.note("ask_body")[-1]) == {
        "question": "", "quick": "missed", "since_t": 300.0}


def test_ask_without_live_is_refused(make_live):
    live, _, _ = make_live()
    with pytest.raises(live_control.LiveNotRunning):
        live.ask("что решили?")
    with pytest.raises(live_control.LiveNotRunning):
        live.open_events()


def _read_block(stream, timeout: float = 5.0) -> str:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        block = stream.get(timeout=0.1)
        if block is None:
            continue
        return block.decode("utf-8")
    raise AssertionError("событие не пришло")


def test_events_relay_passes_last_event_id_and_filters(make_live, tmp_path):
    live, stub, _ = make_live()
    live.start(tmp_path / "recordings")
    _wait_for(lambda: _active(live))
    stream = live.open_events("0")
    try:
        assert stub.note("last_event_id") == ["0"]
        assert _read_block(stream).startswith("event: state\n")
        assert _read_block(stream).startswith("event: qa\n")  # история вопросов — тоже
        assert _read_block(stream).startswith("event: qa_partial\n")  # ответ, который пишется
        voices = _read_block(stream)  # подписи голосов задним числом
        assert voices.startswith("event: voices\n") and "Демьян" in voices and "id:" not in voices
        first = _read_block(stream)  # неизвестное событие (debug) не ретранслируется
        assert first.startswith("event: line\nid: 1\n") and "реплика 1" in first
        assert "id: 2\n" in _read_block(stream)
        # Текст, который ещё произносится (поток GigaAM-v4), — тоже окну.
        partial = _read_block(stream)
        assert partial.startswith("event: line_partial\n") and "добрый" in partial
        # Комментарии-пинги заглушки клиенту не нужны.
        assert stream.get(timeout=0.2) is None
        live.stop()
        _wait_for(lambda: stream.get(timeout=0.05) == b"")  # конец потока
    finally:
        stream.close()


def test_closing_relay_closes_upstream_and_thread(make_live, tmp_path):
    live, stub, _ = make_live()
    live.start(tmp_path / "recordings")
    _wait_for(lambda: _active(live))
    before = {t.name for t in threading.enumerate()}
    stream = live.open_events()
    _read_block(stream)
    stream.close()
    _wait_for(lambda: stub.note("events_closed"))
    _wait_for(lambda: not any(t.name == live_control.RELAY_THREAD
                              for t in threading.enumerate()))
    assert live_control.RELAY_THREAD not in before


def test_live_stopping_closes_open_relays(make_live, tmp_path):
    live, stub, _ = make_live("hang", stop_timeout=3.0)
    live.start(tmp_path / "recordings")
    _wait_for(lambda: _active(live))
    stream = live.open_events()
    try:
        live.stop(wait=True)
        _wait_for(lambda: stream.get(timeout=0.05) == b"")
    finally:
        stream.close()
    assert not any(t.name == live_control.RELAY_THREAD for t in threading.enumerate())


def test_live_control_stays_stdlib_only():
    """Резидент не тянет aiohttp и SDK провайдеров: минимальная установка для
    записи их не содержит, а живой режим — отдельный процесс."""
    code = ("import sys, meet.tray, meet.tray_control, meet.live_control; "
            "print(any(m.split('.')[0] in ('aiohttp', 'claude_agent_sdk') "
            "for m in sys.modules))")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True,
                         text=True, check=True)
    assert out.stdout.strip() == "False"


# --- резидент: TrayControl поверх LiveControl --------------------------------


def _write_config(root, data: dict) -> None:
    path = root / "meet" / "config.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


class _Queue:
    def __init__(self):
        self.submitted = []

    def submit(self, kind, folder, options=None):
        self.submitted.append((kind, folder))
        return jobs.Job(id="j1", kind=kind, folder=folder)

    def active_for(self, folder, kinds):
        return None

    def listing(self):
        return []

    def stop(self):
        pass


@pytest.fixture
def resident(monkeypatch, tmp_path):
    from meet.llm import detect

    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.delenv("MEET_DATA_DIR", raising=False)
    _write_config(tmp_path, {
        "auto_record": {"enabled": False, "processes": []},
        "recording": {"out_dir": str(tmp_path / "recordings")},
        "llm": {"provider": "auto"},
    })
    monkeypatch.setattr(detect, "available",
                        lambda base_url=None, **kw: {"codex": {"found": True}})
    # Запись резидента — поддельная (без устройств), с настоящим отводом звука:
    # «запись с ассистентом» — это она плюс подключённый к ней ассистент.
    folder = tmp_path / "recordings" / "2026-10-01_10-00"

    def fake_record(out_root, stop_event=None, *, bus, pcm_tap=None):
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "sys.opus").write_bytes(b"x")
        feed = pcm_tap.begin(2)
        feed.configure(0, "sys.opus", 48000, 2)
        feed.configure(1, "mic.opus", 16000, 1)
        # Устройства открыты — как у настоящей записи (_Session.start).
        bus.emit(events.RECORD_STARTED, folder=str(folder))
        stop_event.wait(60)
        feed.end()
        return folder

    monkeypatch.setattr(tray, "record", fake_record)
    app = tray.TrayApp()
    monkeypatch.setattr(app, "_current_folder", lambda: str(folder))
    stub = Stub(tmp_path)
    queue = _Queue()
    state = tray_control.TrayControl(
        app, queue=queue, llm_queue=_Queue(),
        live=live_control.LiveControl(app.bus, spawn=stub, stop_timeout=5))
    state.stub = stub
    state.folder = folder
    try:
        yield state
    finally:
        app.stop_recording()
        state.live.stop(wait=True)
        stub.cleanup()


def test_live_start_is_a_recording_with_the_assistant_attached(resident, tmp_path):
    """«Запись с ассистентом» — обычная запись резидента и ассистент,
    подключённый к ней с первой секунды (отвод звука, как «Включить ассистента»)."""
    assert resident.snapshot()["live"]["active"] is False
    reply = resident.live_start()
    assert reply["starting"] is True and reply["attached"] is True
    _wait_for(lambda: resident.snapshot()["live"]["active"])
    snap = resident.snapshot()
    assert snap["status"] == "recording" and snap["source"] == tray_control.LIVE
    assert snap["live"]["folder"] == str(resident.folder)
    argv = resident.stub.argv
    assert argv[argv.index("--attach-to") + 1] == str(resident.folder)
    assert json.loads(resident.stub.note("tap_header")[0])["tracks"][0]["name"] == "sys.opus"


def test_start_recording_while_live_is_refused(resident, monkeypatch):
    resident.live_start()
    _wait_for(lambda: resident.live.status()["active"])
    reply = resident.start_recording()
    assert reply["ok"] is False and reply["action"] == "already-recording"
    assert resident.tray.recording is True
    # И меню/автозапись трея не поднимут вторую запись поверх живой.
    assert resident.tray.start_recording(tray_control.AUTO) is False


def test_live_start_twice_is_bad_request(resident):
    resident.live_start()
    with pytest.raises(control.BadRequest):
        resident.live_start()


def test_live_start_during_normal_recording_is_bad_request(resident):
    resident.tray.recording = True
    try:
        with pytest.raises(control.BadRequest):
            resident.live_start()
        assert resident.stub.argv is None
    finally:
        resident.tray.recording = False


def test_live_start_without_provider_is_conflict(resident, monkeypatch):
    from meet.llm import detect

    monkeypatch.setattr(detect, "available", lambda base_url=None, **kw: {})
    with pytest.raises(control.Conflict) as e:
        resident.live_start()
    assert "Подключите Claude Code, Codex, OpenCode или Antigravity CLI" in str(e.value)
    assert resident.stub.argv is None
    assert resident.tray.recording is False  # записи без ассистента не начали


def test_live_start_keeps_recording_when_the_assistant_cannot_attach(resident, monkeypatch):
    """Ассистента не подключить (отвод так и не открылся) — запись уже идёт и
    идёт дальше, окно получает причину."""
    monkeypatch.setattr(tray_control, "LIVE_RECORD_WAIT_S", 0.2)
    monkeypatch.setattr(resident.tray.pcm_tap, "active", lambda: False)
    reply = resident.live_start()
    assert reply["ok"] is False
    assert reply["error"].startswith("Ассистент не запустился — запись продолжается: ")
    assert resident.tray.recording is True and resident.stub.argv is None


def test_live_stop_stops_the_recording_and_queues_it(resident):
    resident.live_start()
    _wait_for(lambda: resident.live.status()["active"])
    reply = resident.live_stop()
    assert reply["ok"] is True
    _wait_for(lambda: resident.queue.submitted)
    folder = resident.folder
    assert resident.queue.submitted == [(jobs.TRANSCRIBE, str(folder))]
    from pathlib import Path
    assert library.read_meta(Path(folder))["source"] == "live"
    assert library.describe(Path(folder)).source == "live"
    assert resident.stub.note("stop_body") == ["{}"]  # ассистента дождались, не выключили
    assert resident.tray.recording is False and not resident.live.busy()


def test_live_stop_when_idle(resident):
    reply = resident.live_stop()
    assert reply["ok"] is False and reply["action"] == "not-live"


def test_crashed_assistant_leaves_the_recording_going(resident):
    resident.live_start()
    _wait_for(lambda: resident.live.status()["active"])
    urllib.request.urlopen(urllib.request.Request(
        f"http://127.0.0.1:{resident.live._port}/crash", data=b"{}", method="POST"),
        timeout=5).close()
    _wait_for(lambda: resident.live.status()["error"])
    assert resident.snapshot()["live"]["error"] == \
        "Ассистент упал — запись продолжается: RuntimeError: устройство пропало"
    assert resident.tray.recording is True and resident.queue.submitted == []
    resident.tray.stop_recording()  # запись сохраняется и расшифровывается как обычная
    assert resident.queue.submitted == [(jobs.TRANSCRIBE, str(resident.folder))]


def test_shutdown_stops_live_mode(resident, monkeypatch):
    exits = []
    monkeypatch.setattr(resident.tray, "request_exit", lambda: exits.append(True))
    resident.live_start()
    _wait_for(lambda: resident.live.status()["active"])
    assert resident.shutdown() == {"ok": True}
    assert resident.stub.note("stop") == [""]
    assert exits == [True]


def test_shutdown_waits_until_live_finalizes(resident, monkeypatch):
    """После ответа /shutdown оболочка даёт резиденту 10 с и гасит его вместе
    с ребёнком — поэтому дописать сводку ассистент должен до ответа."""
    monkeypatch.setattr(resident.tray, "request_exit", lambda: None)
    resident.stub.mode = "slow-finalize"
    resident.live_start()
    _wait_for(lambda: resident.live.status()["active"])
    began = time.monotonic()
    resident.shutdown()
    assert time.monotonic() - began >= 1.0  # ждал финального прохода
    assert not resident.live.busy()
    assert resident.queue.submitted == [(jobs.TRANSCRIBE, str(resident.folder))]


def test_shutdown_wait_is_bounded(resident, monkeypatch):
    monkeypatch.setattr(resident.tray, "request_exit", lambda: None)
    monkeypatch.setattr(live_control, "SHUTDOWN_WAIT_S", 0.5)
    resident.stub.mode = "hang"
    resident.live_start()
    _wait_for(lambda: resident.live.status()["active"])
    began = time.monotonic()
    resident.shutdown()
    assert time.monotonic() - began < 15
    assert not resident.live.busy()


def test_killed_assistant_does_not_touch_the_recording(resident):
    resident.stub.mode = "hang"
    resident.live._stop_timeout = 0.5
    resident.live_start()
    _wait_for(lambda: resident.live.status()["active"])
    resident.live.stop(wait=True)
    assert "не успел сохранить сводку" in resident.snapshot()["live"]["error"]
    assert resident.tray.recording is True and resident.queue.submitted == []


def test_assistant_stop_error_is_shown_and_the_recording_goes_on(resident):
    resident.stub.mode = "stop-error"
    resident.live_start()
    _wait_for(lambda: resident.live.status()["active"])
    resident.live.stop(wait=True)
    assert resident.snapshot()["live"]["error"] == "RuntimeError: финальный проход упал"
    assert resident.tray.recording is True


def test_live_ask_validates_question(resident):
    with pytest.raises(control.BadRequest):
        resident.live_ask({"question": "  "})
    with pytest.raises(control.Conflict):
        resident.live_ask({"question": "что решили?"})


def test_live_ask_validates_quick_actions(resident):
    for bad in ({"quick": "dance"}, {"quick": "missed", "since_t": -1},
                {"quick": "missed", "since_t": "вчера"}, {"quick": "missed", "since_t": True},
                {"question": 5, "quick": "brief"}):
        with pytest.raises(control.BadRequest):
            resident.live_ask(bad)
    with pytest.raises(control.Conflict):  # проверка прошла — дальше «не запущен»
        resident.live_ask({"quick": "missed", "since_t": 120})


def test_live_hint_validates(resident, monkeypatch):
    for bad in ({"id": "h1", "action": "delete"}, {"id": "p1", "action": "pin"},
                {"id": 3, "action": "pin"}, {"action": "pin"}, {"id": "h1"}):
        with pytest.raises(control.BadRequest):
            resident.live_hint(bad)
    with pytest.raises(control.Conflict):
        resident.live_hint({"id": "h1", "action": "pin"})
    calls = []
    monkeypatch.setattr(resident.live, "hint", lambda *a: calls.append(a) or {"ok": True})
    assert resident.live_hint({"id": "h12", "action": "unpin"}) == {"ok": True}
    assert calls == [("h12", "unpin")]


def test_live_hint_forwards_restore(resident, monkeypatch):
    """«Вернуть» в панели: резидент пропускает restore к ассистенту."""
    calls = []
    monkeypatch.setattr(resident.live, "hint", lambda *a: calls.append(a) or {"ok": True, "changed": True})
    assert resident.live_hint({"id": "h3", "action": "restore"}) == {"ok": True, "changed": True}
    assert calls == [("h3", "restore")]


def test_restore_reaches_the_assistant_through_the_window_route(resident, monkeypatch, tmp_path):
    """Весь путь окна: резидент (`/live/hint`) → ребёнок (`/hint`, assist.web) →
    LiveState: скрыть и вернуть подсказку."""
    import asyncio
    import threading

    from aiohttp import web

    from meet.assist.app import AssistState
    from meet.assist.bus import TranscriptBus
    from meet.assist.live_state import LiveState
    from meet.assist.web import build_app

    state_live = LiveState()
    state_live.apply({"ops": [{"op": "add", "section": "hints", "kind": "risk", "text": "Нет владельца",
                               "why": "", "t": "00:00:05"}]})
    state = AssistState(bus=TranscriptBus(), live=state_live, glossary="", vault=None, cwd=tmp_path)
    loop = asyncio.new_event_loop()
    ready = threading.Event()
    box = {}

    def serve():
        asyncio.set_event_loop(loop)
        runner = web.AppRunner(build_app(state))
        loop.run_until_complete(runner.setup())
        site = web.TCPSite(runner, "127.0.0.1", 0)
        loop.run_until_complete(site.start())
        box["port"] = runner.addresses[0][1]
        box["runner"] = runner
        ready.set()
        loop.run_forever()
        loop.run_until_complete(runner.cleanup())

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    assert ready.wait(10)
    try:
        monkeypatch.setattr(resident.live, "_active_port", lambda: box["port"])
        assert resident.live_hint({"id": "h1", "action": "dismiss"}) == {"ok": True, "changed": True}
        assert state_live.to_dict()["hints"] == []
        assert resident.live_hint({"id": "h1", "action": "restore"}) == {"ok": True, "changed": True}
        assert [h["id"] for h in state_live.to_dict()["hints"]] == ["h1"]
    finally:
        loop.call_soon_threadsafe(loop.stop)
        thread.join(10)


def test_live_ask_forwards_quick_and_since(resident, monkeypatch):
    calls = []
    monkeypatch.setattr(resident.live, "ask", lambda *a: calls.append(a) or {"answer": "ок"})
    assert resident.live_ask({"quick": "reply"}) == {"answer": "ок"}
    resident.live_ask({"question": " срок? ", "quick": None, "since_t": 30})
    assert calls == [("", "reply", None), ("срок?", None, 30)]


def test_delete_refuses_live_folder(resident):
    resident.live_start()
    _wait_for(lambda: resident.live.status()["active"])
    with pytest.raises(control.BadRequest):
        resident.delete_recording("2026-10-01_10-00")


class _FakeLive:
    def __init__(self, calls):
        self.calls = calls

    def stop(self, wait=False, timeout=None):
        self.calls.append(("live.stop", wait, timeout))
        return {"ok": True}


class _FakeQueue:
    def __init__(self, calls, name):
        self.calls, self.name = calls, name

    def stop(self):
        self.calls.append(self.name)


class _FakeApi:
    def __init__(self, calls):
        self.calls = calls
        self.state = type("S", (), {})()
        self.state.live = _FakeLive(calls)
        self.state.queue = _FakeQueue(calls, "queue.stop")
        self.state.llm_queue = _FakeQueue(calls, "llm_queue.stop")

    def stop(self, pid=None):
        self.calls.append("api.stop")


def test_resident_exit_stops_live_before_api(monkeypatch, tmp_path):
    """Выход резидента (смерть оболочки, /shutdown, request_exit) гасит живой
    режим штатно — и до остановки API, пока очередь ещё принимает расшифровку."""
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.delenv("MEET_DATA_DIR", raising=False)
    app = tray.TrayApp(start_now=False)
    calls: list = []
    monkeypatch.setattr(app, "_start_control_api", lambda: _FakeApi(calls))
    monkeypatch.setattr(app, "_tick", lambda: None)
    monkeypatch.setattr(tray, "TICK_S", 0.01)
    monkeypatch.setattr(tray, "_pid_alive", lambda pid: False)
    app.run_headless(parent_pid=999999)  # оболочка «умерла»
    assert calls == [("live.stop", True, live_control.SHUTDOWN_WAIT_S),
                     "queue.stop", "llm_queue.stop", "api.stop"]
    # Запись сохраняет её остановка; хвосту ассистента — не больше 10 с.
    assert live_control.SHUTDOWN_WAIT_S == 10.0


# --- сквозь control API ------------------------------------------------------


def _call(srv, path, payload=None, method="POST", headers=None):
    body = json.dumps(payload).encode("utf-8") if payload is not None else b""
    req = urllib.request.Request(f"http://127.0.0.1:{srv.port}{path}",
                                 data=body if method != "GET" else None,
                                 method=method, headers=headers or {})
    req.add_header("Authorization", f"Bearer {srv.token}")
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode("utf-8") or "{}")
        finally:
            e.close()


def test_live_routes_end_to_end(resident, monkeypatch):
    srv = control.ControlServer(resident)
    srv.start(publish=False)
    try:
        status, reply = _call(srv, "/live/start")
        assert status == 200 and reply["starting"] is True
        assert _call(srv, "/live/start")[0] == 400
        _wait_for(lambda: _call(srv, "/state", method="GET")[1]["live"]["active"])
        status, reply = _call(srv, "/live/ask", {"question": "что решили?"})
        assert status == 200 and reply == {"answer": "ответ: что решили?"}
        assert _call(srv, "/live/task", {"task": "Ревью"}) == (200, {"ok": True})
        url = f"http://127.0.0.1:{srv.port}/live/events?token={srv.token}"
        req = urllib.request.Request(url, headers={"Last-Event-ID": "1",
                                                   "Origin": "tauri://localhost"})
        with urllib.request.urlopen(req, timeout=10) as r:
            assert "text/event-stream" in r.headers["Content-Type"]
            seen = []
            while len(seen) < 5:
                line = r.readline().decode("utf-8")
                assert line, "поток закрылся раньше событий"
                if line.startswith("event: "):
                    seen.append(line.strip())
                if line.startswith("id: "):
                    seen.append(line.strip())
            assert seen == ["event: state", "event: qa", "event: qa_partial", "event: voices",
                            "event: line"]
            assert r.readline().decode("utf-8").strip() == "id: 2"
        assert resident.stub.note("last_event_id") == ["1"]
        status, reply = _call(srv, "/live/stop")
        assert status == 200 and reply["ok"] is True
        _wait_for(lambda: not _call(srv, "/state", method="GET")[1]["live"]["active"])
        _wait_for(lambda: _call(srv, "/state", method="GET")[1]["status"] == "idle")
        assert _call(srv, "/live/ask", {"question": "ещё?"})[0] == 409
        assert _call(srv, "/live/events", method="GET")[0] == 409
    finally:
        srv.stop()


def test_spawn_process_passes_proxy_env(monkeypatch, tmp_path):
    from meet import netproxy

    for name in ("HTTPS_PROXY", "HTTP_PROXY", "https_proxy", "http_proxy"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(netproxy, "read_registry",
                        lambda: {"ProxyEnable": 1, "ProxyServer": "127.0.0.1:3067"})
    seen = {}

    def fake_popen(argv, **kwargs):
        seen.update(kwargs)
        return object()

    monkeypatch.setattr(live_control.subprocess, "Popen", fake_popen)
    live_control._spawn_process(["x"], None)
    env = {k.upper(): v for k, v in seen["env"].items()}
    assert env["HTTPS_PROXY"] == "http://127.0.0.1:3067"
    assert env["PYTHONIOENCODING"] == "utf-8"


def test_device_fallback_of_child_is_reported_while_live(make_live, tmp_path):
    """Живой режим пишет с системного вместо выбранного — резидент знает об
    этом из файла эндпоинта и показывает, пока ассистент слушает."""
    live, _, _ = make_live("fallback")
    assert live.devices_fallback() == []
    live.start(tmp_path / "recordings")
    _wait_for(lambda: _active(live))
    assert live.devices_fallback() == [
        {"kind": "mic", "name": "USB-микрофон", "device": "Микрофон"}]
    live.stop()
    _wait_for(lambda: _idle(live))
    assert live.devices_fallback() == []


def test_no_fallback_from_ordinary_child(make_live, tmp_path):
    live, _, _ = make_live()
    live.start(tmp_path / "recordings")
    _wait_for(lambda: _active(live))
    assert live.devices_fallback() == []
    live.stop()
    _wait_for(lambda: _idle(live))


def test_fallback_reason_from_the_endpoint_file_is_kept():
    from meet.live_control import _fallback_of

    assert _fallback_of({"devices_fallback": [
        {"kind": "output", "name": "AirPods", "device": "Системный звук", "reason": "same_as_mic"},
        {"kind": "mic", "name": "USB", "device": "Микрофон", "reason": "что-то своё"},
    ]}) == [
        {"kind": "output", "name": "AirPods", "device": "Системный звук", "reason": "same_as_mic"},
        {"kind": "mic", "name": "USB", "device": "Микрофон"},
    ]


# --- «Запись с ассистентом» целиком (обычная запись + подключённый ассистент) ---


def test_recording_with_a_failed_assistant_is_saved_transcribed_and_hooked_once(
        resident, monkeypatch):
    """Ассистент отказал до готовности — запись идёт дальше; «Стоп» сохраняет
    её, ставит в расшифровку и зовёт пост-хук ровно один раз."""
    hooks = []
    monkeypatch.setattr(tray, "_run_post_hook", hooks.append)
    titled = []
    monkeypatch.setattr(resident, "_live_title", titled.append)
    monkeypatch.setattr(resident, "_background", lambda fn, name=None: fn())
    resident.stub.mode = "fatal"
    resident.live_start()
    _wait_for(lambda: resident.live.status()["error"])
    assert resident.live.status()["error"] == (
        "Ассистент не запустился — запись продолжается: "
        "Авторизация Claude не прошла: войдите заново")
    assert len(resident.stub.processes) == 1  # отказ — без повтора
    assert resident.tray.recording is True
    resident.live_stop()  # «Стоп» записи с ассистентом — остановка самой записи
    _wait_for(lambda: hooks)
    folder = str(resident.folder)
    assert hooks == [folder]
    assert resident.queue.submitted == [(jobs.TRANSCRIBE, folder)]
    assert library.read_meta(resident.folder)["source"] == "live"
    # Черновое название по теме ассистента — при сохранении записи.
    assert [str(f) for f in titled] == [folder]


def test_live_start_reports_the_recording_error_when_the_recording_fails(resident, monkeypatch):
    def failing_record(out_root, stop_event=None, *, bus, pcm_tap=None):
        raise SystemExit("Запись уже идёт (папка D:/rec/x)")

    monkeypatch.setattr(tray, "record", failing_record)
    reply = resident.live_start()
    assert reply["ok"] is False
    assert reply["error"] == "Запись не началась: Запись уже идёт (папка D:/rec/x)"
    assert "продолжается" not in reply["error"]
    assert resident.stub.argv is None


def test_stop_while_the_recording_opens_is_not_reported_as_going_on(resident, monkeypatch):
    import threading

    def opening_record(out_root, stop_event=None, *, bus, pcm_tap=None):
        # Устройства всё ещё открываются, когда нажали «Стоп».
        resident.folder.mkdir(parents=True, exist_ok=True)
        feed = pcm_tap.begin(2)
        stop_event.wait(60)
        feed.end()
        return resident.folder

    monkeypatch.setattr(tray, "record", opening_record)
    monkeypatch.setattr(tray_control, "LIVE_RECORD_WAIT_S", 5.0)
    threading.Timer(0.3, resident.tray.stop_recording).start()
    reply = resident.live_start()
    assert reply["ok"] is True and reply["action"] == "stopped"
    assert not reply.get("error")
    assert resident.stub.argv is None


# --- хвост ассистента после остановки записи ------------------------------


def _hooks_and_titles(resident, monkeypatch):
    hooks, titled = [], []
    monkeypatch.setattr(tray, "_run_post_hook", hooks.append)
    monkeypatch.setattr(resident, "_live_title", titled.append)
    monkeypatch.setattr(resident, "_background", lambda fn, name=None: fn())
    return hooks, titled


def test_stop_with_the_assistant_still_attached_saves_at_once(resident, monkeypatch):
    """Ассистент подключён и слушает: «Стоп» сохраняет запись сразу (source,
    расшифровка, хук и название — по разу), его хвост идёт после, в фоне."""
    hooks, titled = _hooks_and_titles(resident, monkeypatch)
    resident.stub.mode = "slow-finalize"  # дописывает сводку ≥ 1 с
    resident.live_start()
    _wait_for(lambda: resident.live.status()["ready"])
    began = time.monotonic()
    resident.tray.stop_recording()
    assert time.monotonic() - began < 1.0  # не ждали ассистента
    folder = str(resident.folder)
    assert hooks == [folder] and [str(f) for f in titled] == [folder]
    assert resident.queue.submitted == [(jobs.TRANSCRIBE, folder)]
    assert library.read_meta(resident.folder)["source"] == "live"
    status = resident.live.status()
    assert status["finishing"] is True and status["active"] is False
    assert resident.live.busy() is False
    _wait_for(lambda: not resident.live.finishing())
    assert resident.stub.note("stop") == [""]  # штатно дописал
    assert hooks == [folder]  # и ничего не повторилось
    # Хвост дописал последнюю сводку — черновое название ещё раз, по ней.
    _wait_for(lambda: len(titled) == 2)
    assert [str(f) for f in titled] == [folder, folder]


def test_new_recording_starts_while_the_old_tail_runs(resident, monkeypatch):
    resident.stub.mode = "hang"  # хвост держится до дедлайна (5 с в фикстуре)
    resident.live_start()
    _wait_for(lambda: resident.live.status()["active"])
    resident.tray.stop_recording()
    assert resident.live.finishing()
    reply = resident.start_recording()
    assert reply["ok"] is True and resident.tray.recording is True
    # Хвост прошлого ассистента пишет только в свою папку и не подключён к новой.
    assert resident.live.status()["attached"] is False
    assert resident.live.status()["finishing"] is True
    resident.tray.stop_recording()


def test_cancel_of_a_new_recording_during_the_tail_is_immediate(resident, monkeypatch):
    resident.stub.mode = "hang"
    resident.live_start()
    _wait_for(lambda: resident.live.status()["active"])
    resident.tray.stop_recording()
    assert resident.live.finishing()
    assert resident.start_recording()["ok"] is True
    began = time.monotonic()
    resident.tray.stop_recording(discard=True)
    assert time.monotonic() - began < 3.0
    assert not resident.folder.exists()  # удалена сразу
    assert resident.live.finishing()  # чужой хвост отмена не трогает


def test_quit_gives_the_tail_a_short_grace_then_kills_it(resident, monkeypatch):
    monkeypatch.setattr(resident.tray, "request_exit", lambda: None)
    monkeypatch.setattr(live_control, "SHUTDOWN_WAIT_S", 0.5)
    resident.stub.mode = "hang"
    resident.live_start()
    _wait_for(lambda: resident.live.status()["active"])
    began = time.monotonic()
    resident.shutdown()
    assert time.monotonic() - began < 10
    assert resident.queue.submitted == [(jobs.TRANSCRIBE, str(resident.folder))]
    assert not resident.live.finishing() and not resident.live.busy()


def _saved_summary(folder, topic="Бюджет на квартал"):
    """live_state.json, как его сохраняет ассистент после каждой сводки."""
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "live_state.json").write_text(json.dumps(
        {"summary": {"topic": topic}, "hints": [], "covered_t": 30.0},
        ensure_ascii=False), encoding="utf-8")


def _next_recording(resident, monkeypatch, tmp_path):
    """Следующая запись — в свою папку (у фикстуры папка одна на всех)."""
    folder = tmp_path / "recordings" / "2026-10-01_11-00"

    def fake_record(out_root, stop_event=None, *, bus, pcm_tap=None):
        folder.mkdir(parents=True, exist_ok=True)
        feed = pcm_tap.begin(2)
        feed.configure(0, "sys.opus", 48000, 2)
        feed.configure(1, "mic.opus", 16000, 1)
        bus.emit(events.RECORD_STARTED, folder=str(folder))
        stop_event.wait(60)
        feed.end()
        return folder

    monkeypatch.setattr(tray, "record", fake_record)
    monkeypatch.setattr(resident.tray, "_current_folder", lambda: str(folder))
    return folder


def test_a_tail_cut_by_a_new_assistant_marks_its_summary_partial(resident, monkeypatch,
                                                                tmp_path):
    """Новая «Запись с ассистентом» обрывает хвост прошлого: его сводка
    (сохранённая по ходу встречи) помечается неполной — как это сделал бы
    финальный проход, — а ошибка обрыва не всплывает над новой записью."""
    from meet.assist.live_state import load_saved

    monkeypatch.setattr(tray_control, "TAIL_CUT_WAIT_S", 0.5)
    resident.stub.mode = "hang"  # хвост не дописывается сам
    resident.live_start()
    _wait_for(lambda: resident.live.status()["ready"])
    _saved_summary(resident.folder)
    resident.tray.stop_recording()
    assert resident.live.finishing()
    second = _next_recording(resident, monkeypatch, tmp_path)
    reply = resident.live_start()
    assert reply["ok"] is True and reply["attached"] is True
    saved = json.loads((resident.folder / "live_state.json").read_text(encoding="utf-8"))
    assert saved["partial"] is True and "tail_cut" in saved["partial_reasons"]
    assert saved["summary"]["topic"] == "Бюджет на квартал"  # сводка цела
    assert "неполн" in load_saved(resident.folder)["markdown"].lower()
    status = resident.live.status()
    assert status["error"] is None  # старт нового сбросил, а пометка — в папке
    assert status["folder"] == str(second)
    resident.tray.stop_recording()


def test_a_tail_killed_at_its_deadline_marks_its_summary_and_its_error(resident, monkeypatch):
    """Хвост не уложился в дедлайн (новой записи нет): сводка помечена
    неполной, ошибка привязана к своей папке (`error_folder`) — окно не
    покажет её над чужой записью."""
    resident.stub.mode = "hang"
    resident.live_start()
    _wait_for(lambda: resident.live.status()["ready"])
    _saved_summary(resident.folder)
    resident.tray.stop_recording()
    _wait_for(lambda: not resident.live.finishing(), timeout=15)
    saved = json.loads((resident.folder / "live_state.json").read_text(encoding="utf-8"))
    assert saved["partial"] is True and saved["partial_reasons"] == ["tail_cut"]
    status = resident.live.status()
    assert "не успел сохранить сводку" in status["error"]
    assert status["error_folder"] == str(resident.folder)


def test_a_folder_whose_tail_still_runs_says_why_it_cannot_be_deleted(resident, monkeypatch):
    """Запись уже сохранена, а ассистент дописывает её сводку: удалить её
    пока нельзя, и причина — не «запись ещё идёт»."""
    resident.stub.mode = "hang"
    resident.live_start()
    _wait_for(lambda: resident.live.status()["ready"])
    resident.tray.stop_recording()
    assert resident.live.finishing()
    with pytest.raises(control.BadRequest) as e:
        resident.delete_recording(resident.folder.name)
    assert "ассистент дописывает сводку этой встречи — подождите немного" in str(e.value)
    assert "запись ещё идёт" not in str(e.value)
    assert resident.folder.is_dir()


def test_a_tail_without_a_saved_summary_is_not_given_one(resident, monkeypatch):
    """Сводки не было — пометку писать некуда: пустой live_state.json не
    создаётся (черновик итогов из ничего хуже, чем никакого)."""
    resident.stub.mode = "hang"
    resident.live_start()
    _wait_for(lambda: resident.live.status()["ready"])
    resident.tray.stop_recording()
    _wait_for(lambda: not resident.live.finishing(), timeout=15)
    assert not (resident.folder / "live_state.json").exists()


def test_a_cancelled_recording_tail_is_not_marked(resident, monkeypatch):
    """Отмена: ассистента убивают сразу, папку удаляют — ни пометки, ни
    воскрешённой папки."""
    resident.stub.mode = "hang"
    resident.live_start()
    _wait_for(lambda: resident.live.status()["ready"])
    _saved_summary(resident.folder)
    resident.tray.stop_recording(discard=True)
    _wait_for(lambda: not resident.live.busy() and not resident.live.finishing())
    assert not resident.folder.exists()
    assert resident.live.status()["error"] is None


def test_auto_start_right_after_stop_is_not_blocked_by_the_tail(resident, monkeypatch):
    resident.stub.mode = "hang"
    resident.live_start()
    _wait_for(lambda: resident.live.status()["active"])
    resident.tray.stop_recording()
    assert resident.live.finishing()
    resident.tray._auto_start()
    assert resident.tray.recording is True and resident.tray.source == tray_control.AUTO
    resident.tray.stop_recording()


def test_auto_start_refused_by_a_running_assistant_keeps_the_call(resident, monkeypatch):
    released = []
    monkeypatch.setattr(resident.tray.watcher, "release", lambda: released.append(True))
    monkeypatch.setattr(resident.tray, "live_busy", lambda: True)
    resident.tray._auto_start()
    assert resident.tray.recording is False
    assert released == [True]  # START не съеден: следующий такт попробует снова


def _device_failing_record(folder, delay):
    """Порядок настоящего recorder.record: папка и lock, отвод (`hub.begin()`),
    и только потом устройства (`first_open`) — их нет, сбой через `delay` с;
    `session.close()` в finally закрывает отвод."""

    def failing_record(out_root, stop_event=None, *, bus, pcm_tap=None):
        folder.mkdir(parents=True, exist_ok=True)
        feed = pcm_tap.begin(2)
        time.sleep(delay)  # PyAudio, выбор и открытие устройства
        feed.end()
        raise OSError("Устройство записи не найдено")

    return failing_record


@pytest.mark.parametrize("ticker", [False, True], ids=["no-ticker", "ticker"])
@pytest.mark.parametrize("delay", [0.2, 0.5, 1.0])
def test_live_start_reports_a_device_that_fails_after_the_tap_opened(resident, monkeypatch,
                                                                    delay, ticker):
    """Отвод и папка уже есть, а устройства не открылись: ассистента не
    подключают, ответ — ошибка самой записи, без «запись продолжается».
    Тикер (`_collect_error`) может забрать ошибку из общего `result` раньше."""
    monkeypatch.setattr(tray, "record", _device_failing_record(resident.folder, delay))
    timer = threading.Timer(delay + 0.3, resident.tray._collect_error) if ticker else None
    if timer is not None:
        timer.start()
    reply = resident.live_start()
    if timer is not None:
        timer.join()
    assert reply["ok"] is False, reply
    assert reply["error"] == "Запись не началась: Устройство записи не найдено"
    assert resident.stub.argv is None  # ассистента не запускали
    assert not reply.get("attached")


def test_live_start_attaches_only_after_the_devices_opened(resident, monkeypatch):
    """Ассистент подключается после `record.started` этой записи (устройства
    открыты), а не когда появились отвод и папка."""
    seen: list = []

    def slow_record(out_root, stop_event=None, *, bus, pcm_tap=None):
        resident.folder.mkdir(parents=True, exist_ok=True)
        feed = pcm_tap.begin(2)
        feed.configure(0, "sys.opus", 48000, 2)
        feed.configure(1, "mic.opus", 16000, 1)
        time.sleep(0.5)
        seen.append(resident.stub.argv is None)
        bus.emit(events.RECORD_STARTED, folder=str(resident.folder))
        stop_event.wait(60)
        feed.end()
        return resident.folder

    monkeypatch.setattr(tray, "record", slow_record)
    reply = resident.live_start()
    assert seen == [True]  # до открытия устройств ассистента не было
    assert reply["ok"] is True and reply["attached"] is True


def test_live_start_does_not_attach_while_the_devices_are_still_opening(resident, monkeypatch):
    """Устройства не открылись за отведённое время: ассистента не подключают
    вслепую, запись идёт (и скажет о себе сама)."""
    def opening_record(out_root, stop_event=None, *, bus, pcm_tap=None):
        resident.folder.mkdir(parents=True, exist_ok=True)
        feed = pcm_tap.begin(2)
        stop_event.wait(60)
        feed.end()
        return resident.folder

    monkeypatch.setattr(tray, "record", opening_record)
    monkeypatch.setattr(tray_control, "LIVE_RECORD_WAIT_S", 0.3)
    reply = resident.live_start()
    assert reply["ok"] is False
    assert "не открыла устройства" in reply["error"]
    assert resident.stub.argv is None
    assert resident.tray.recording is True


def test_stop_clicked_while_the_devices_open_is_not_reported_as_going_on(resident,
                                                                        monkeypatch):
    """«Стоп», пока открываются устройства: `record.started` всё равно
    приходит (открытие не прерывается), а запись уже останавливается —
    ответ «остановлена», без «запись продолжается», ассистента не запускали."""
    def opening_record(out_root, stop_event=None, *, bus, pcm_tap=None):
        resident.folder.mkdir(parents=True, exist_ok=True)
        feed = pcm_tap.begin(2)
        feed.configure(0, "sys.opus", 48000, 2)
        feed.configure(1, "mic.opus", 16000, 1)
        time.sleep(0.4)  # PyAudio и first_open — не прерываются
        bus.emit(events.RECORD_STARTED, folder=str(resident.folder))
        stop_event.wait(60)
        time.sleep(0.5)  # session.close(): потоки, финал opus
        feed.end()
        return resident.folder

    monkeypatch.setattr(tray, "record", opening_record)
    threading.Timer(0.1, resident.tray.stop_recording).start()
    reply = resident.live_start()
    _wait_for(lambda: not resident.tray.recording)
    assert reply["ok"] is True and reply["action"] == "stopped", reply
    assert not reply.get("error")
    assert resident.stub.argv is None


def test_stop_during_the_tail_cut_spawns_no_assistant(resident, monkeypatch, tmp_path):
    """Новая «Запись с ассистентом» обрывает хвост прошлого (до 5 + 5 с), а её
    саму тем временем остановили: ассистента для остановленной записи не
    запускают, ответ — «остановлена»."""
    resident.stub.mode = "hang"
    resident.live_start()
    _wait_for(lambda: resident.live.status()["ready"])
    resident.tray.stop_recording()
    assert resident.live.finishing()
    second = _next_recording(resident, monkeypatch, tmp_path)
    out = {}
    starter = threading.Thread(target=lambda: out.setdefault("reply", resident.live_start()))
    starter.start()
    _wait_for(lambda: resident.tray.recording)
    time.sleep(1.0)  # внутри end_tail
    resident.tray.stop_recording()
    starter.join(30)
    reply = out["reply"]
    assert reply["ok"] is True and reply["action"] == "stopped", reply
    # Ошибка в ответе, если есть, — об оборванном хвосте прошлой записи, не об этой.
    assert reply.get("error_folder") != str(second)
    assert "продолжается" not in (reply.get("error") or "")
    assert len(resident.stub.processes) == 1  # второго ребёнка нет
    assert not resident.live.busy()


def test_plain_attach_refuses_when_the_recording_stopped_during_the_tail_cut(
        resident, monkeypatch, tmp_path):
    """«Включить ассистента» в новой записи, пока обрывается хвост прошлого, а
    запись остановили: отказ, ребёнка нет."""
    resident.stub.mode = "hang"
    resident.live_start()
    _wait_for(lambda: resident.live.status()["ready"])
    resident.tray.stop_recording()
    _next_recording(resident, monkeypatch, tmp_path)
    assert resident.start_recording()["ok"] is True
    _wait_for(lambda: resident.tray.pcm_tap.active())
    threading.Timer(1.0, resident.tray.stop_recording).start()
    with pytest.raises(control.BadRequest, match="Запись не идёт|останавливается"):
        resident.live_attach()
    assert len(resident.stub.processes) == 1


def test_attach_during_the_tail_answers_within_the_shell_timeout(resident, monkeypatch,
                                                                 tmp_path):
    """«Включить ассистента» в новой записи во время хвоста прошлого: хвост
    обрывается (до 5 + 5 с), ответ — в пределах 30 с оболочки, ассистент
    подключён к новой записи."""
    resident.stub.mode = "hang"
    resident.live_start()
    _wait_for(lambda: resident.live.status()["ready"])
    resident.tray.stop_recording()
    assert resident.live.finishing()
    second = _next_recording(resident, monkeypatch, tmp_path)
    assert resident.start_recording()["ok"] is True
    _wait_for(lambda: resident.tray.pcm_tap.active())
    began = time.monotonic()
    reply = resident.live_attach()
    assert time.monotonic() - began < 30.0
    assert reply["ok"] is True and reply["attached"] is True
    assert resident.live.status()["folder"] == str(second)
    resident.tray.stop_recording()


def test_record_started_of_another_recording_does_not_count(resident, monkeypatch):
    """`record.started` из чужого потока (доживающая прошлая запись) — не
    сигнал этой попытки."""
    def failing_record(out_root, stop_event=None, *, bus, pcm_tap=None):
        resident.folder.mkdir(parents=True, exist_ok=True)
        feed = pcm_tap.begin(2)
        other = threading.Thread(
            target=lambda: bus.emit(events.RECORD_STARTED, folder="D:/rec/old"))
        other.start()
        other.join()
        time.sleep(0.3)
        feed.end()
        raise OSError("Устройство записи не найдено")

    monkeypatch.setattr(tray, "record", failing_record)
    reply = resident.live_start()
    assert reply["ok"] is False
    assert reply["error"] == "Запись не началась: Устройство записи не найдено"
    assert resident.stub.argv is None
