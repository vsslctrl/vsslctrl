import asyncio
from unittest.mock import AsyncMock, Mock, patch
from vsslctrl import Vssl
import pytest


@pytest.fixture(autouse=True)
def isolate_event_bus(monkeypatch):
    bus = Mock()
    monkeypatch.setattr("vsslctrl.core.event_bus", lambda: bus)
    monkeypatch.setattr("vsslctrl.zone.event_bus", lambda: bus)


@pytest.mark.asyncio
async def test_quiet_idle():
    core = Vssl(quiet_idle=True)
    zones = [core.add_zone(f"192.0.2.{i}") for i in range(1, 7)]
    for zone in zones:
        for api in (zone.api_alpha, zone.api_bravo):
            api.connection_event.set()
            api._writer = Mock()
            api._writer.get_extra_info.return_value = None
        zone._poller._timer.function()
        assert zone.api_alpha._writer_queue.qsize() == 5
        assert zone.api_bravo._writer_queue.qsize() == 1
    core.initialisation.set()
    z = zones[0]
    for zone in zones:
        for _ in range(20):
            zone._poller._timer.function()
        assert zone.api_alpha._writer_queue.qsize() == 5
        assert zone.api_bravo._writer_queue.qsize() == 1
    for state in (1, 2, 0):
        zones[5].transport._state = zones[5].transport.States(state)
        for zone in zones:
            zone._poller._timer.function()
    assert all(zone.api_alpha._writer_queue.qsize() == 15 for zone in zones)
    for api, n in ((z.api_alpha, 5), (z.api_bravo, 1)):
        api.reconnect = AsyncMock()
        initial = api._writer_queue.qsize()
        with patch(
            "asyncio.sleep",
            new=AsyncMock(side_effect=[None] * 20 + [asyncio.CancelledError()]),
        ):
            try:
                await api._send_keepalive_base()
            except asyncio.CancelledError:
                pass
        assert api._writer_queue.qsize() == initial + n
        api.reconnect.assert_not_awaited()
        zones[1].transport._state = zones[1].transport.States.PLAY
        with patch(
            "asyncio.sleep", new=AsyncMock(side_effect=[None, AssertionError()])
        ):
            await api._send_keepalive_base()
        api.reconnect.assert_awaited_once()
        zones[1].transport._state = zones[1].transport.States.STOP
    for zone in zones:
        for api in (zone.api_alpha, zone.api_bravo):
            api._writer = None
            api._task_group.add(api._send_keepalive_base())
        zone._poller.start()
    await core.shutdown()
    await asyncio.sleep(0)
    assert all(not zone.connected and not zone._poller._timer.running for zone in zones)


@pytest.mark.asyncio
async def test_default_preserves_polling():
    core = Vssl()
    zone = core.add_zone("192.0.2.1")
    core.initialisation.set()
    for api in (zone.api_alpha, zone.api_bravo):
        api.connection_event.set()
    zone._poller._timer.function()
    assert zone.api_alpha._writer_queue.qsize() == 5
    await core.shutdown()


@pytest.mark.asyncio
async def test_transition_during_watchdog_interval():
    """Do not require a reply for an interval that began or ended quiet."""
    core = Vssl(quiet_idle=True)
    zone = core.add_zone("192.0.2.1")
    core.initialisation.set()
    api = zone.api_bravo
    api.connection_event.set()
    api._writer = Mock()
    api.reconnect = AsyncMock()
    states = zone.transport.States
    steps = iter([states.PLAY, states.STOP, None])

    async def change_state(_delay):
        state = next(steps)
        if state is None:
            api.connection_event.clear()
        else:
            zone.transport._state = state

    with patch("asyncio.sleep", new=change_state):
        await api._send_keepalive_base()
    api.reconnect.assert_not_awaited()
    # One initial registration and one active refresh.
    assert api._writer_queue.qsize() == 2
    api._writer = None
    await core.shutdown()
