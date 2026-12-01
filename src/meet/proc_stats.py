"""Процессы Meet для «Диагностики»: память и доля процессора по ролям.

Обход — дерево `psutil` от двух корней: оболочки (её pid резидент получает в
`--parent-pid`) и самого резидента. Каждый процесс получает роль по имени и
аргументам: «Окно», «Служба Meet», «Ассистент», «Задачи», «Нейросеть: …»,
«Сервер инструментов Meet», «Встроенный браузер окна». Процесс без своей роли
(ffmpeg записи, команда агента, запускалка `meet-tray.exe`) считается за
ближайшего узнанного предка. Строки — по ролям: число процессов, память,
процессор.

Процессор — разница `cpu_times` между соседними замерами, в процентах от всей
машины (как в диспетчере задач); процесс без прошлого замера — без процессора.
Процесс, который исчез или не отдал сведения, пропускается.

Наружу уходят только роли и числа: командные строки, имена файлов и пути
пользователя в ответ не попадают."""

from __future__ import annotations

import os
import re
import threading
import time

# Роли в постоянном порядке строк таблицы.
WINDOW, RESIDENT, ASSIST, JOBS, AGENT, MCP, WEBVIEW = (
    "window", "resident", "assist", "jobs", "agent", "mcp", "webview")
ORDER = (WINDOW, RESIDENT, ASSIST, JOBS, AGENT, MCP, WEBVIEW)
LABELS = {
    WINDOW: "Окно",
    RESIDENT: "Служба Meet",
    ASSIST: "Ассистент",
    JOBS: "Задачи",
    MCP: "Сервер инструментов Meet",
    WEBVIEW: "Встроенный браузер окна",
}
# CLI агентов: (начало имени файла, название). Порядок — и порядок строк.
AGENTS = (
    ("claude", "Claude Code"),
    ("codex", "Codex"),
    ("opencode", "OpenCode"),
    ("agy", "Antigravity CLI"),
    ("antigravity", "Antigravity CLI"),
)
_AGENT_ORDER = ("Claude Code", "Codex", "OpenCode", "Antigravity CLI")
_EXT = re.compile(r"\.(exe|cmd|bat|ps1|js|mjs|cjs)$")


def _stem(token: str) -> str:
    """Имя файла без папок и расширения, строчными."""
    return _EXT.sub("", re.split(r"[\\/]", token)[-1].lower())


def _module(args: list[str]) -> str | None:
    """`python -m <модуль>` → модуль."""
    for i, arg in enumerate(args[:-1]):
        if arg == "-m":
            return args[i + 1]
    return None


def _agent(name: str, args: list[str]) -> str | None:
    """Название CLI агента по имени процесса и первым аргументам (node + скрипт)."""
    heads = [name, *args[:2]]
    for token in heads:
        if "claude-code" in re.split(r"[\\/]", token.lower()):
            return "Claude Code"
    for token in heads:
        stem = _stem(token)
        for prefix, title in AGENTS:
            if stem == prefix or stem.startswith(prefix + "-"):
                return title
    return None


def classify(name: str, args: list[str]) -> tuple[str, str] | None:
    """Роль процесса по имени и аргументам: (вид, подпись) или None — своей нет."""
    module = _module(args)
    if module == "meet.assist.meet_mcp":
        return MCP, LABELS[MCP]
    if module == "meet.job_worker":
        return JOBS, LABELS[JOBS]
    if module == "meet.cli" and "assist" in args:
        return ASSIST, LABELS[ASSIST]
    if args and _stem(args[0]) == "meet" and args[1:2] == ["assist"]:
        return ASSIST, LABELS[ASSIST]
    if _stem(name) == "msedgewebview2":
        return WEBVIEW, LABELS[WEBVIEW]
    agent = _agent(name, args)
    if agent:
        return AGENT, f"Нейросеть: {agent}"
    return None


def _sort_key(item: dict) -> tuple:
    kind, label = item["kind"], item["role"]
    sub = 0
    if kind == AGENT:
        title = label.split(": ", 1)[-1]
        sub = _AGENT_ORDER.index(title) if title in _AGENT_ORDER else len(_AGENT_ORDER)
    return ORDER.index(kind), sub, label


def _psutil_process(pid: int):
    import psutil

    return psutil.Process(pid)


def _gone_errors() -> tuple:
    try:
        import psutil

        return (psutil.Error, OSError)
    except ImportError:  # pragma: no cover — psutil в зависимостях
        return (OSError,)


class Sampler:
    """Замеры между запросами: прошлые `cpu_times` по (pid, время создания).

    `process` — фабрика pid → объект с методами `psutil.Process` (в тестах —
    подмена), `clock` — монотонные часы."""

    def __init__(self, *, process=None, clock=time.monotonic, cpu_count: int | None = None):
        self._process = process or _psutil_process
        self._clock = clock
        if cpu_count is None:
            cpu_count = os.cpu_count() or 1
        self._cpus = max(1, int(cpu_count))
        self._prev: dict[tuple, tuple[float, float]] = {}
        self._lock = threading.Lock()

    def _collect(self, roots: list[int]) -> tuple[dict, dict]:
        """pid → процесс и pid → pid родителя по деревьям корней (без повторов)."""
        errors = _gone_errors()
        procs: dict = {}
        parent: dict = {}
        for root in roots:
            if root in procs:
                continue
            try:
                proc = self._process(root)
                children = proc.children(recursive=True)
            except errors:
                continue
            procs[root] = proc
            for child in children:
                if child.pid in procs:
                    continue
                try:
                    parent[child.pid] = child.ppid()
                except errors:
                    continue
                procs[child.pid] = child
        return procs, parent

    def _roles(self, procs: dict, parent: dict, resident: int, shell: int | None) -> dict:
        """pid → (вид, подпись): своя роль или роль ближайшего узнанного предка."""
        errors = _gone_errors()
        roles: dict = {}
        # Между оболочкой и резидентом — запускалка `meet-tray.exe` и
        # перенаправитель venv: это та же служба.
        service = {resident}
        pid = resident
        while pid in parent and parent[pid] in procs and parent[pid] != shell:
            pid = parent[pid]
            service.add(pid)

        def role(pid: int, depth: int = 0) -> tuple[str, str]:
            if pid in roles:
                return roles[pid]
            if pid == shell:
                found = (WINDOW, LABELS[WINDOW])
            elif pid in service:
                found = (RESIDENT, LABELS[RESIDENT])
            else:
                proc = procs[pid]
                try:
                    name = proc.name() or ""
                except errors:
                    name = ""
                try:
                    args = [str(a) for a in (proc.cmdline() or [])]
                except errors:
                    args = []
                found = classify(name, args)
                if found is None:
                    up = parent.get(pid)
                    if up in procs and depth < 64:
                        found = role(up, depth + 1)
                    else:
                        found = (RESIDENT, LABELS[RESIDENT])
            roles[pid] = found
            return found

        for pid in procs:
            role(pid)
        return roles

    def sample(self, resident_pid: int, shell_pid: int | None = None) -> dict:
        """Строки по ролям в постоянном порядке и итог: число процессов,
        память (байты), процессор (% всей машины; None — нет прошлого замера)."""
        errors = _gone_errors()
        roots = [p for p in (shell_pid, resident_pid) if p]
        with self._lock:
            procs, parent = self._collect(roots)
            roles = self._roles(procs, parent, resident_pid, shell_pid)
            now = self._clock()
            seen: dict[tuple, tuple[float, float]] = {}
            rows: dict[tuple[str, str], dict] = {}
            for pid, proc in procs.items():
                try:
                    with proc.oneshot():
                        memory = int(proc.memory_info().rss)
                        times = proc.cpu_times()
                        key = (pid, proc.create_time())
                except errors:
                    continue  # исчез или не отдал сведения — строку пропускаем
                used = float(times.user) + float(times.system)
                seen[key] = (used, now)
                cpu = None
                prev = self._prev.get(key)
                if prev is not None and now > prev[1]:
                    cpu = max(0.0, (used - prev[0]) / (now - prev[1]) / self._cpus * 100.0)
                kind, label = roles[pid]
                row = rows.setdefault((kind, label), {"kind": kind, "role": label, "count": 0,
                                                      "memory": 0, "cpu": None})
                row["count"] += 1
                row["memory"] += memory
                if cpu is not None:
                    row["cpu"] = (row["cpu"] or 0.0) + cpu
            self._prev = seen
        items = sorted(rows.values(), key=_sort_key)
        cpus = [i["cpu"] for i in items if i["cpu"] is not None]
        for item in items:
            if item["cpu"] is not None:
                item["cpu"] = round(item["cpu"], 1)
        total = {
            "count": sum(i["count"] for i in items),
            "memory": sum(i["memory"] for i in items),
            "cpu": round(sum(cpus), 1) if cpus else None,
        }
        return {"items": items, "total": total}


_DEFAULT = Sampler()


def sample(resident_pid: int, shell_pid: int | None = None) -> dict:
    """Замер общим счётчиком резидента: процессор — от прошлого запроса окна."""
    return _DEFAULT.sample(resident_pid, shell_pid)
