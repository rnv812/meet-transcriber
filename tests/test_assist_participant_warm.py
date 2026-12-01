"""Прогрев агента-участника на старте встречи: сеанс модели поднимается
сразу, без хода; сообщение, отправленное до готовности агента, не теряется и
уходит ему один раз, когда он готов; сбой прогрева виден, а ход всё равно
пробует поднять сеанс сам. Модель — поддельный диалог (`FakeConversation`)."""

import asyncio
import itertools

from test_assist_participant import FakeConversation, _make, _wait_for, run, say


class WarmConversation(FakeConversation):
    """Диалог с прогревом: `warm()` ждёт `gate` и отвечает `error`."""

    def __init__(self, script, ids, gate, error=None, **kwargs):
        super().__init__(script, ids, **kwargs)
        self.gate = gate
        self.error = error
        self.warms = 0

    async def warm(self):
        self.warms += 1
        await self.gate.wait()
        return self.error


def _warming(h, gate, error=None):
    made = []
    ids = (f"warm-{n}" for n in itertools.count(1))

    def factory(**kwargs):
        conv = WarmConversation(h.script, ids, gate, error, **kwargs)
        made.append(conv)
        return conv

    h.p._conversation = factory
    return made


def test_message_before_the_agent_is_ready_goes_to_it_once_after_the_warm_up(tmp_path):
    async def main():
        h = _make(tmp_path, script=[say("Бюджет согласован")])
        gate = asyncio.Event()
        made = _warming(h, gate)
        stop = asyncio.Event()
        loop = asyncio.ensure_future(h.p.run(stop))
        await _wait_for(lambda: made and made[0].warms == 1)
        assert h.p.warm_view() == {"state": "loading"}
        posted = await h.p.post_user_message("Что было на прошлой встрече?")
        await asyncio.sleep(0.1)
        sent_early = list(made[0].sent)
        gate.set()
        await _wait_for(lambda: made[0].sent and h.p._turn is None)
        stop.set()
        await loop
        return h, made, posted, sent_early

    h, made, posted, sent_early = run(main())
    assert posted["id"] and sent_early == []   # принято, но агент ещё не готов
    assert len(made) == 1 and made[0].warms == 1     # один процесс, один прогрев
    assert len(made[0].sent) == 1 and "Что было на прошлой встрече?" in made[0].sent[0][0]
    assert h.p.warm_view() == {"state": "ready"}


def test_failed_warm_up_is_shown_and_the_turn_still_tries(tmp_path):
    async def main():
        h = _make(tmp_path, script=[say("Отвечаю")])
        gate = asyncio.Event()
        gate.set()
        made = _warming(h, gate, error="не удалось запустить Claude Code: нет файла")
        stop = asyncio.Event()
        loop = asyncio.ensure_future(h.p.run(stop))
        await _wait_for(lambda: h.p.warm_view() and h.p.warm_view()["state"] != "loading")
        view = h.p.warm_view()
        await h.p.post_user_message("Ты здесь?")
        await _wait_for(lambda: made[0].sent and h.p._turn is None)
        stop.set()
        await loop
        return h, made, view

    h, made, view = run(main())
    assert view == {"state": "error", "error": "не удалось запустить Claude Code: нет файла"}
    assert len(made[0].sent) == 1 and "Ты здесь?" in made[0].sent[0][0]


def test_runner_providers_are_ready_without_a_process(tmp_path):
    from test_assist_participant import FakeRunner

    async def main():
        h = _make(tmp_path, provider="codex", runner=FakeRunner([say("ок")]))
        await h.p.start()
        await _wait_for(lambda: h.p.warm_view() and h.p.warm_view()["state"] != "loading")
        return h

    h = run(main())
    assert h.p.warm_view() == {"state": "ready"}
