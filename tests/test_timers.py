"""Timers must go quiet at shutdown: the loop still turns after the display closes."""

import asyncio

from purplecomputer.ui import Timers


def test_stop_all_silences_repeating_and_one_shot_timers():
    fired = []

    async def go():
        timers = Timers()
        timers.bind(asyncio.get_running_loop())
        timers.every(0.01, lambda: fired.append("every"))
        timers.after(0.01, lambda: fired.append("after"))
        timers.stop_all()
        await asyncio.sleep(0.05)
        assert not timers.active

    asyncio.run(go())
    assert fired == []
