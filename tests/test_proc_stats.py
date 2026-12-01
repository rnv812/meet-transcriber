"""Процессы Meet для «Диагностики»: роли, память, процессор по разнице замеров.

Дерево процессов — выдуманное (подмена `psutil.Process`): тест не зависит от
того, что запущено на машине. Один тест — против настоящего psutil: текущий
процесс как резидент.
"""

import contextlib
import os
from types import SimpleNamespace

import psutil
import pytest

from meet import proc_stats

MB = 1024 * 1024


class FakeProc:
    """То, чем proc_stats пользуется у psutil.Process."""

    def __init__(self, table, pid, ppid, name, cmdline, rss_mb=10, cpu=0.0, vanish=False,
                 denied=False):
        self.table, self.pid, self._ppid = table, pid, ppid
        self._name, self._cmdline = name, cmdline
        self.rss = rss_mb * MB
        self.cpu = cpu
        self.vanish, self.denied = vanish, denied
        table[pid] = self

    def _check(self):
        if self.vanish:
            raise psutil.NoSuchProcess(self.pid)
        if self.denied:
            raise psutil.AccessDenied(self.pid)

    def oneshot(self):
        return contextlib.nullcontext()

    def name(self):
        return self._name

    def cmdline(self):
        return list(self._cmdline)

    def ppid(self):
        return self._ppid

    def create_time(self):
        return 1000.0 + self.pid

    def children(self, recursive=False):
        direct = [p for p in self.table.values() if p._ppid == self.pid]
        if not recursive:
            return direct
        out = []
        for child in direct:
            out.append(child)
            out.extend(child.children(recursive=True))
        return out

    def memory_info(self):
        self._check()
        return SimpleNamespace(rss=self.rss)

    def cpu_times(self):
        self._check()
        return SimpleNamespace(user=self.cpu, system=0.0)


class Clock:
    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now


PY = r"C:\Users\Демьян\AppData\Local\meet\engine\0.6.5\Scripts\python.exe"


def _tree():
    """Оболочка → (meet-tray.exe → python резидента) → ассистент → claude.exe → MCP Meet;
    у оболочки — WebView2; у резидента — задача."""
    t: dict = {}
    FakeProc(t, 10, 1, "Meet.exe", [r"C:\Program Files\Meet\Meet.exe"], rss_mb=80)
    FakeProc(t, 11, 10, "msedgewebview2.exe", [r"C:\Program Files\WebView2\msedgewebview2.exe",
                                               "--type=renderer"], rss_mb=120)
    FakeProc(t, 12, 11, "msedgewebview2.exe", ["msedgewebview2.exe", "--type=gpu"], rss_mb=30)
    FakeProc(t, 20, 10, "meet-tray.exe", [r"C:\meet\Scripts\meet-tray.exe", "--headless",
                                          "--parent-pid", "10"], rss_mb=5)
    FakeProc(t, 21, 20, "python.exe", [PY, r"C:\meet\Scripts\meet-tray.exe", "--headless"],
             rss_mb=200)
    FakeProc(t, 22, 21, "ffmpeg.exe", [r"C:\ffmpeg\ffmpeg.exe", "-i", r"D:\Записи\x.opus"],
             rss_mb=15)
    FakeProc(t, 30, 21, "python.exe", [PY, "-m", "meet.cli", "assist", "--no-browser",
                                       "--endpoint-file", r"C:\Users\Демьян\tmp\ep.json"],
             rss_mb=300)
    FakeProc(t, 31, 30, "claude.exe", [r"C:\Users\Демьян\.local\bin\claude.exe", "-p",
                                       "секретный текст встречи"], rss_mb=150)
    FakeProc(t, 32, 31, "python.exe", [PY, "-m", "meet.assist.meet_mcp"], rss_mb=40)
    FakeProc(t, 33, 31, "bash.exe", ["bash.exe", "-lc", "ls D:/kb"], rss_mb=4)
    FakeProc(t, 40, 21, "python.exe", [PY, "-m", "meet.job_worker", "--serve"], rss_mb=900)
    return t


def _sampler(table, clock=None):
    def process(pid):
        if pid not in table:
            raise psutil.NoSuchProcess(pid)
        return table[pid]

    return proc_stats.Sampler(process=process, clock=clock or Clock(), cpu_count=2)


def _roles(reply):
    return {item["role"]: item for item in reply["items"]}


def test_resident_assistant_and_its_claude():
    """Резидент, ребёнок ассистента и его claude.exe — три строки с ролями."""
    t: dict = {}
    FakeProc(t, 21, 1, "python.exe", [PY, "-m", "meet.tray", "--headless"], rss_mb=200)
    FakeProc(t, 30, 21, "python.exe", [PY, "-m", "meet.cli", "assist", "--no-browser"], rss_mb=300)
    FakeProc(t, 31, 30, "claude.exe", ["claude.exe", "-p"], rss_mb=150)
    reply = _sampler(t).sample(21)
    assert [i["role"] for i in reply["items"]] == ["Служба Meet", "Ассистент",
                                                  "Нейросеть: Claude Code"]
    assert [i["memory"] for i in reply["items"]] == [200 * MB, 300 * MB, 150 * MB]
    assert reply["total"]["memory"] == 650 * MB


def test_full_tree_roles_in_fixed_order():
    reply = _sampler(_tree()).sample(21, shell_pid=10)
    assert [i["role"] for i in reply["items"]] == [
        "Окно", "Служба Meet", "Ассистент", "Задачи", "Нейросеть: Claude Code",
        "Сервер инструментов Meet", "Встроенный браузер окна",
    ]
    roles = _roles(reply)
    # Запускалка meet-tray.exe между оболочкой и резидентом — тоже служба; ffmpeg записи —
    # её ребёнок.
    assert roles["Служба Meet"]["count"] == 3
    assert roles["Служба Meet"]["memory"] == (5 + 200 + 15) * MB
    # Команда агента (bash) считается за нейросеть, которая её запустила.
    assert roles["Нейросеть: Claude Code"]["count"] == 2
    assert roles["Встроенный браузер окна"]["count"] == 2
    assert roles["Окно"]["count"] == 1
    assert reply["total"]["count"] == 11


def test_no_command_lines_or_paths_in_reply():
    clock = Clock()
    table = _tree()
    sampler = _sampler(table, clock)
    sampler.sample(21, shell_pid=10)
    clock.now += 1.0
    reply = sampler.sample(21, shell_pid=10)

    def strings(value):
        if isinstance(value, str):
            yield value
        elif isinstance(value, dict):
            for k, v in value.items():
                yield k
                yield from strings(v)
        elif isinstance(value, (list, tuple)):
            for v in value:
                yield from strings(v)

    found = list(strings(reply))
    assert found
    for s in found:
        assert "\\" not in s and "/" not in s and ".exe" not in s, s
        assert "Демьян" not in s and "секретный" not in s and "--" not in s, s
        assert "meet.cli" not in s and "-m" not in s.split(), s


def test_cpu_empty_first_then_number():
    clock = Clock()
    t: dict = {}
    resident = FakeProc(t, 21, 1, "python.exe", [PY, "-m", "meet.tray"], cpu=5.0)
    sampler = _sampler(t, clock)
    first = sampler.sample(21)
    assert first["items"][0]["cpu"] is None
    assert first["total"]["cpu"] is None
    clock.now += 1.0
    resident.cpu += 0.5  # полсекунды процессора за секунду на двух ядрах — 25 %
    second = sampler.sample(21)
    assert second["items"][0]["cpu"] == pytest.approx(25.0)
    assert second["total"]["cpu"] == pytest.approx(25.0)


def test_new_process_has_no_cpu_until_second_sample():
    clock = Clock()
    t: dict = {}
    resident = FakeProc(t, 21, 1, "python.exe", [PY, "-m", "meet.tray"], cpu=1.0)
    sampler = _sampler(t, clock)
    sampler.sample(21)
    FakeProc(t, 40, 21, "python.exe", [PY, "-m", "meet.job_worker", "--serve"], cpu=3.0)
    clock.now += 2.0
    resident.cpu += 0.4
    reply = _roles(sampler.sample(21))
    assert reply["Служба Meet"]["cpu"] == pytest.approx(10.0)
    assert reply["Задачи"]["cpu"] is None


def test_vanished_or_denied_process_is_skipped():
    t = _tree()
    t[40].vanish = True  # задача кончилась между обходом и чтением
    t[11].denied = True  # чужой по правам процесс
    reply = _sampler(t).sample(21, shell_pid=10)
    roles = _roles(reply)
    assert "Задачи" not in roles
    assert roles["Встроенный браузер окна"]["count"] == 1
    assert reply["total"]["count"] == 9


def test_shell_gone_still_shows_resident():
    reply = _sampler(_tree()).sample(21, shell_pid=999)
    assert [i["role"] for i in reply["items"]][0] == "Служба Meet"
    assert "Окно" not in _roles(reply)


@pytest.mark.parametrize("name, cmdline, role", [
    ("node.exe", ["node.exe", r"C:\npm\node_modules\@anthropic-ai\claude-code\cli.js", "-p"],
     "Нейросеть: Claude Code"),
    ("node.exe", ["node", "/usr/lib/node_modules/@openai/codex/bin/codex.js", "exec"],
     "Нейросеть: Codex"),
    ("codex-x86_64-pc-windows-msvc.exe", ["codex-x86_64-pc-windows-msvc.exe", "app-server"],
     "Нейросеть: Codex"),
    ("opencode.exe", ["opencode.exe", "run"], "Нейросеть: OpenCode"),
    ("agy.exe", ["agy.exe", "acp"], "Нейросеть: Antigravity CLI"),
    ("python.exe", [PY, "-m", "meet.job_worker", "transcribe", r"D:\Записи\x"], "Задачи"),
    ("meet.exe", [r"C:\meet\Scripts\meet.exe", "assist", "--no-browser"], "Ассистент"),
])
def test_role_by_name_and_arguments(name, cmdline, role):
    t: dict = {}
    FakeProc(t, 21, 1, "python.exe", [PY, "-m", "meet.tray"])
    FakeProc(t, 50, 21, name, cmdline)
    assert role in _roles(_sampler(t).sample(21))


def test_real_psutil_current_process():
    reply = proc_stats.sample(os.getpid())
    roles = _roles(reply)
    assert roles["Служба Meet"]["memory"] > 0
    assert roles["Служба Meet"]["count"] >= 1
