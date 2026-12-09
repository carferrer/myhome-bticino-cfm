"""Regression tests for the bundled protocol and the four remaining defects."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call, patch

import pytest

pytest.importorskip("homeassistant", reason="Run against both real HA releases in CI")

from custom_components.myhome import climate, gateway, sensor, validate
from custom_components.myhome.ownd import connection
from custom_components.myhome.ownd.message import OWNHeatingCommand, OWNMessage
from test_compatibility import make_handler


def make_session(cls=connection.OWNSession):
    session = cls(gateway=SimpleNamespace(address="192.0.2.1", port=20000, log_id="test"))
    reader = SimpleNamespace(readuntil=AsyncMock(), at_eof=Mock(return_value=False), exception=Mock(return_value=None))
    writer = Mock(drain=AsyncMock(), wait_closed=AsyncMock(), is_closing=Mock(return_value=False))
    return session, reader, writer


@pytest.mark.asyncio
@pytest.mark.parametrize("result", [None, {"Success": False, "Message": "password_error"}])
async def test_failed_negotiation_closes_socket(result):
    session, reader, writer = make_session()
    with patch.object(connection.asyncio, "open_connection", AsyncMock(return_value=(reader, writer))), patch.object(session, "_negotiate", AsyncMock(return_value=result)):
        assert not (await session.connect())["Success"]
    writer.close.assert_called_once()
    writer.wait_closed.assert_awaited_once()
    assert session._stream_reader is session._stream_writer is None


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [ConnectionRefusedError(), asyncio.IncompleteReadError(b"", 1), TimeoutError()])
async def test_failed_probe_propagates_transport_error_and_closes(error):
    session, reader, writer = make_session()
    with patch.object(connection.asyncio, "open_connection", AsyncMock(return_value=(reader, writer))), patch.object(session, "_negotiate", AsyncMock(side_effect=error)):
        with pytest.raises(type(error)):
            await session.test_connection()
    writer.close.assert_called_once()
    assert session._stream_writer is None


@pytest.mark.asyncio
async def test_cancelled_handshake_closes_socket():
    session, reader, writer = make_session()
    entered = asyncio.Event()
    async def negotiate():
        entered.set()
        await asyncio.Event().wait()
    with patch.object(connection.asyncio, "open_connection", AsyncMock(return_value=(reader, writer))), patch.object(session, "_negotiate", negotiate):
        task = asyncio.create_task(session.connect())
        await asyncio.wait_for(entered.wait(), 1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    writer.close.assert_called_once()


@pytest.mark.asyncio
async def test_stalled_handshake_has_a_deadline_and_closes():
    session, reader, writer = make_session()
    timeout = asyncio.timeout
    async def stalled():
        await asyncio.Event().wait()
    with patch.object(connection.asyncio, "open_connection", AsyncMock(return_value=(reader, writer))), patch.object(session, "_negotiate", stalled), patch.object(connection.asyncio, "timeout", side_effect=lambda seconds: timeout(0.01 if seconds == 10 else seconds)):
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(session.connect(), 1)
    writer.close.assert_called_once()


@pytest.mark.asyncio
async def test_stalled_ack_has_a_deadline_without_replaying():
    session, reader, writer = make_session(connection.OWNCommandSession)
    session._stream_reader, session._stream_writer = reader, writer
    timeout = asyncio.timeout
    async def stalled(*args):
        await asyncio.Event().wait()
    reader.readuntil.side_effect = stalled
    with patch.object(connection.asyncio, "timeout", side_effect=lambda seconds: timeout(0.01)):
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(session.send("*1*1*11##"), 1)
    writer.write.assert_called_once_with(b"*1*1*11##")


@pytest.mark.asyncio
@pytest.mark.parametrize("result,delays", [
    (None, [1, 2, 4, 8, 16, 32, 60, 60]),
    ({"Success": False, "Message": "password_error"}, [60] * 8),
    (ConnectionRefusedError(), [1, 2, 4, 8, 16, 32, 60, 60]),
])
async def test_reconnect_requires_positive_handshake_and_backs_off(result, delays):
    handler = make_handler()
    session = SimpleNamespace(connect=AsyncMock(side_effect=[result] * 8 + [{"Success": True}]), close=AsyncMock())
    with patch.object(gateway.asyncio, "sleep", AsyncMock()) as sleep:
        await handler._connect_session(session)
    assert sleep.await_args_list == [call(delay) for delay in delays]
    assert session.close.await_count == 8


@pytest.mark.asyncio
async def test_unload_cancels_retry_wait():
    handler = make_handler()
    failed = asyncio.Event()
    async def connect():
        failed.set()
        return None
    session = SimpleNamespace(connect=connect, close=AsyncMock())
    with patch.object(gateway, "OWNEventSession", return_value=session):
        task = handler.listening_worker = asyncio.create_task(handler.listening_loop())
        await asyncio.wait_for(failed.wait(), 1)
        await asyncio.wait_for(handler.close_listener(), 1)
    assert task.done()
    assert not handler.is_connected
    assert session.close.await_count >= 1


@pytest.mark.asyncio
async def test_repeated_eof_backs_off_without_busy_loop():
    handler = make_handler()
    session = SimpleNamespace(connect=AsyncMock(return_value={"Success": True}), close=AsyncMock(), get_next=AsyncMock(side_effect=EOFError))
    delays = []
    async def sleep(delay):
        delays.append(delay)
        if len(delays) == 3:
            raise asyncio.CancelledError
    with patch.object(gateway, "OWNEventSession", return_value=session), patch.object(gateway.asyncio, "sleep", sleep):
        with pytest.raises(asyncio.CancelledError):
            await handler.listening_loop()
    assert delays == [1, 2, 4]
    assert not handler.is_connected


@pytest.mark.asyncio
async def test_ack_loss_does_not_replay_command_and_next_command_recovers():
    handler = make_handler()
    session = SimpleNamespace(connect=AsyncMock(return_value={"Success": True}), close=AsyncMock(), send=AsyncMock(side_effect=[EOFError(), True]))
    with patch.object(gateway, "OWNCommandSession", return_value=session):
        handler.sending_workers.append(asyncio.create_task(handler.sending_loop(0)))
        await handler.send("first")
        await handler.send("second")
        await asyncio.wait_for(handler.send_buffer.join(), 1)
        await handler.close_listener()
    assert session.send.await_args_list == [call(message="first", is_status_request=False), call(message="second", is_status_request=False)]
    assert session.connect.await_count == 2


@pytest.mark.asyncio
async def test_bundled_command_nack_retries_are_bounded():
    session, reader, writer = make_session(connection.OWNCommandSession)
    session._stream_reader, session._stream_writer = reader, writer
    reader.readuntil.return_value = b"*#*0##"
    with patch.object(connection.asyncio, "sleep", AsyncMock()):
        assert await session.send("*1*1*11##") is False
    assert writer.write.call_count == 3


@pytest.mark.asyncio
async def test_bundled_command_eof_does_not_retry_write():
    session, reader, writer = make_session(connection.OWNCommandSession)
    session._stream_reader, session._stream_writer = reader, writer
    reader.readuntil.side_effect = asyncio.IncompleteReadError(b"", 1)
    with pytest.raises(EOFError):
        await session.send("*1*1*11##")
    writer.write.assert_called_once_with(b"*1*1*11##")


@pytest.mark.asyncio
async def test_malformed_event_does_not_prevent_next_valid_event():
    session, reader, _ = make_session(connection.OWNEventSession)
    session._stream_reader = reader
    reader.readuntil.side_effect = [b"*#4*1*11*99##", b"*#4*1*11*2##"]
    assert isinstance(await session.get_next(), str)
    assert (await session.get_next()).fan_speed == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("mode,speed", [("auto", 0), ("low", 1), ("medium", 2), ("high", 3), ("off", 15)])
async def test_fan_write_and_report_update_real_ha_entity(mode, speed):
    entity = climate.MyHOMEClimate.__new__(climate.MyHOMEClimate)
    entity._fan = True
    entity._where = "#0#1"
    entity._attr_fan_mode = None
    entity._attr_hvac_action = climate.HVACAction.IDLE
    entity._gateway_handler = SimpleNamespace(send=AsyncMock(), send_status_request=AsyncMock())
    entity.async_schedule_update_ha_state = Mock()
    await entity.async_set_fan_mode(mode)
    assert str(entity._gateway_handler.send.call_args.args[0]) == f"*#4*1*#11*{speed}##"
    assert str(entity._gateway_handler.send_status_request.call_args.args[0]) == "*#4*1*11##"
    assert entity.fan_mode is None
    entity.handle_event(OWNMessage.parse(f"*#4*1*11*{speed}##"))
    assert entity.fan_mode == mode
    assert entity.hvac_action == climate.HVACAction.IDLE


@pytest.mark.parametrize("zone", ["#0", "0", "100", "x"])
def test_fan_rejects_non_zone_addresses(zone):
    with pytest.raises(ValueError):
        OWNHeatingCommand.set_fan_speed(zone, 1)
    with pytest.raises(validate.Invalid):
        validate.climate_schema({"fan": {"zone": zone, "fan": True}})


@pytest.mark.asyncio
async def test_fan_rejects_unsupported_mode_before_queueing():
    entity = climate.MyHOMEClimate.__new__(climate.MyHOMEClimate)
    entity._fan = True
    with pytest.raises(ValueError):
        await entity.async_set_fan_mode("turbo")


@pytest.mark.asyncio
async def test_power_service_without_duration_uses_default():
    entity = sensor.MyHOMEPowerSensor.__new__(sensor.MyHOMEPowerSensor)
    entity._where = "51"
    entity._gateway_handler = SimpleNamespace(send=AsyncMock())
    data = validate.Schema(sensor.POWER_DURATION_SCHEMA)({})
    assert data == {"duration": 60}
    await entity.start_sending_instant_power(**data)
    assert str(entity._gateway_handler.send.call_args.args[0]) == "*#18*51*#1200#1*60##"


@pytest.mark.parametrize("duration", [0, -1, 256, "invalid"])
def test_power_service_rejects_invalid_duration(duration):
    with pytest.raises(validate.Invalid):
        validate.Schema(sensor.POWER_DURATION_SCHEMA)({"duration": duration})


def test_missing_binary_sensor_class_is_a_validation_error():
    with pytest.raises(validate.Invalid, match="class"):
        validate.binary_sensor_schema({"door": {"where": "31", "name": "Door"}})
