"""Запасной путь слежения на Mac (помощника нет) в простое: когда ни одна
программа звонка не запущена, проверка запущенных процессов идёт не чаще
раза в MAC_POLL_S, а не на каждом опросе детектора."""

from meet import watch


def test_no_call_program_is_checked_at_most_once_per_poll_period(monkeypatch):
    monkeypatch.setattr(watch, "_mac_watch", None)
    monkeypatch.setattr(watch, "_mac_programs", ("Zoom.exe", "Telemost.exe"))
    monkeypatch.setattr(watch, "_mac_users_cache", None)
    checks = []

    def running(name, log=None):
        checks.append(name)
        return False

    monkeypatch.setattr(watch, "process_running", running)
    for second in range(9):  # опрос каждую секунду в пределах одного периода
        assert watch._mac_users(now=100.0 + second) == []
    assert len(checks) == 2  # по разу на программу — один проход за период
    watch._mac_users(now=100.0 + watch.MAC_POLL_S)
    assert len(checks) == 4  # период прошёл — новый проход
