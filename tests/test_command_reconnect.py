"""Exercise the HA sender with real OWNd exchanges and simulated transports."""
import asyncio
from unittest.mock import AsyncMock, Mock, call, patch

import pytest

pytest.importorskip("homeassistant", reason="Run in the HA/Python compatibility matrix")

from custom_components.myhome import gateway
from custom_components.myhome.ownd.connection import OWNCommandNotSent, OWNCommandSession
from test_compatibility import make_handler


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["idle", "mid_burst", "ack_lost"])
@pytest.mark.parametrize("status_first", [False, True])
async def test_burst_keeps_order_across_closed_sessions(failure, status_first):
    handler = make_handler()
    session = OWNCommandSession(handler.gateway)
    ready = asyncio.Event()
    received = []
    writers = []

    async def connect():
        await session.close()
        reader = asyncio.StreamReader()

        def write(frame):
            received.append(frame.decode())
            if failure == "ack_lost" and len(received) == 3:
                reader.feed_eof()
                return
            reader.feed_data(b"*#*1##")
            if failure == "mid_burst" and len(received) == 3:
                reader.feed_eof()

        writer = Mock(write=Mock(side_effect=write), drain=AsyncMock(),
                      wait_closed=AsyncMock(), is_closing=Mock(return_value=False))
        writers.append(writer)
        session._stream_reader, session._stream_writer = reader, writer
        ready.set()
        return {"Success": True}

    session.connect = AsyncMock(side_effect=connect)
    frames = (["*#1*11##"] if status_first else ["*1*1*11##"]) + [f"*1*1*{where}##" for where in range(12, 21)]
    with patch.object(gateway, "OWNCommandSession", return_value=session):
        worker = asyncio.create_task(handler.sending_loop(0))
        handler.sending_workers.append(worker)
        try:
            await asyncio.wait_for(ready.wait(), 1)
            if failure == "idle":
                session._stream_reader.feed_eof()
            await asyncio.gather(*(
                handler.send_status_request(frame) if status_first and i == 0 else handler.send(frame)
                for i, frame in enumerate(frames)
            ))
            await asyncio.wait_for(handler.send_buffer.join(), 2)
            assert received == frames  # No lost, duplicated or reordered commands.
            assert session.connect.await_count == 2
            if failure == "idle":
                writers[0].write.assert_not_called()
        finally:
            await handler.close_listener()
    assert worker.done()
    assert all(writer.close.called for writer in writers)


@pytest.mark.asyncio
async def test_unsent_item_waits_through_failed_reconnection():
    handler = make_handler()
    received = []
    sends = 0

    async def send(message, is_status_request):
        nonlocal sends
        sends += 1
        if sends == 1:
            raise OWNCommandNotSent()
        received.append(message)
        return True

    session = Mock(connect=AsyncMock(side_effect=[{"Success": True}, ConnectionRefusedError(),
                   {"Success": False, "Message": "cannot_connect"}, {"Success": True}]),
                   send=send, close=AsyncMock())
    with patch.object(gateway, "OWNCommandSession", return_value=session), \
         patch.object(gateway.asyncio, "sleep", AsyncMock()) as sleep:
        handler.sending_workers.append(asyncio.create_task(handler.sending_loop(0)))
        try:
            await handler.send("first")
            await handler.send("second")
            await asyncio.wait_for(handler.send_buffer.join(), 1)
            assert received == ["first", "second"]
            assert session.connect.await_count == 4
            assert sleep.await_args_list == [call(1), call(2)]
        finally:
            await handler.close_listener()


@pytest.mark.asyncio
async def test_unload_cancels_reconnection_with_an_unsent_item():
    handler = make_handler()
    reconnecting = asyncio.Event()
    connects = 0

    async def connect():
        nonlocal connects
        connects += 1
        if connects == 1:
            return {"Success": True}
        reconnecting.set()
        await asyncio.Event().wait()

    session = Mock(connect=connect, send=AsyncMock(side_effect=OWNCommandNotSent()), close=AsyncMock())
    with patch.object(gateway, "OWNCommandSession", return_value=session):
        worker = asyncio.create_task(handler.sending_loop(0))
        handler.sending_workers.append(worker)
        try:
            await handler.send("first")
            await asyncio.wait_for(reconnecting.wait(), 1)
            await asyncio.wait_for(handler.close_listener(), 1)
            await asyncio.wait_for(handler.send_buffer.join(), 1)
            assert worker.done()
            session.send.assert_awaited_once()
            session.close.assert_awaited()
        finally:
            await handler.close_listener()


@pytest.mark.asyncio
async def test_repeated_prewrite_closure_backs_off_until_cancelled():
    handler = make_handler()
    session = Mock(connect=AsyncMock(return_value={"Success": True}),
                   send=AsyncMock(side_effect=OWNCommandNotSent()), close=AsyncMock())
    delays = []

    async def sleep(delay):
        delays.append(delay)
        if len(delays) == 8:
            raise asyncio.CancelledError

    await handler.send("pending")
    with patch.object(gateway, "OWNCommandSession", return_value=session), \
         patch.object(gateway.asyncio, "sleep", sleep):
        with pytest.raises(asyncio.CancelledError):
            await handler.sending_loop(0)
    assert delays == [1, 2, 4, 8, 16, 32, 60, 60]
    await asyncio.wait_for(handler.send_buffer.join(), 1)
    session.close.assert_awaited()
