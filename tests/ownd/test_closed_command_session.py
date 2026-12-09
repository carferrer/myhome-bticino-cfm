"""Distinguish a known stale stream from an uncertain transmitted command."""
import asyncio
from unittest.mock import AsyncMock, Mock

import pytest

from ownd.connection import OWNCommandNotSent, OWNCommandSession, OWNGateway


def command_session():
    session = OWNCommandSession(OWNGateway({"address": "192.0.2.1", "port": 20000}))
    reader = asyncio.StreamReader()
    writer = Mock(drain=AsyncMock(), wait_closed=AsyncMock(), is_closing=Mock(return_value=False))
    session._stream_reader, session._stream_writer = reader, writer
    return session, reader, writer


@pytest.mark.asyncio
@pytest.mark.parametrize("state", ["eof", "reset", "closing", "no_reader", "no_writer"])
async def test_stale_session_never_writes_a_command(state):
    session, reader, writer = command_session()
    if state == "eof":
        reader.feed_eof()
    elif state == "reset":
        reader.set_exception(ConnectionResetError())
    elif state == "closing":
        writer.is_closing.return_value = True
    elif state == "no_reader":
        session._stream_reader = None
    else:
        session._stream_writer = None
    with pytest.raises(OWNCommandNotSent):
        await session.send("*1*1*11##")
    writer.write.assert_not_called()
    assert session._stream_reader is session._stream_writer is None


@pytest.mark.asyncio
async def test_connection_is_checked_after_waiting_for_command_lock():
    session, reader, writer = command_session()
    await session._command_lock.acquire()
    task = asyncio.create_task(session.send("*1*1*11##"))
    try:
        await asyncio.sleep(0)
        reader.feed_eof()
        session._command_lock.release()
        with pytest.raises(OWNCommandNotSent):
            await asyncio.wait_for(task, 1)
        writer.write.assert_not_called()
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["drain", "read", "write"])
async def test_failure_after_write_is_never_classified_as_not_sent(failure):
    session, reader, writer = command_session()
    if failure == "drain":
        writer.drain.side_effect = ConnectionResetError()
    elif failure == "read":
        writer.write.side_effect = lambda _: reader.feed_eof()
    else:
        writer.write.side_effect = BrokenPipeError()
    with pytest.raises((OSError, EOFError)) as caught:
        await session.send("*1*1*11##")
    assert not isinstance(caught.value, OWNCommandNotSent)
    writer.write.assert_called_once()
    writer.close.assert_called_once()
