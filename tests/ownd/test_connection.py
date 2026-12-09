import asyncio
import hashlib
from unittest.mock import AsyncMock, Mock, patch

import pytest

from ownd import connection as c


def session(cls=c.OWNSession, frames=(), password="12345"):
    result = cls(c.OWNGateway({"address": "192.0.2.1", "port": 20000, "password": password}))
    reader = asyncio.StreamReader(limit=4096)
    for frame in frames:
        reader.feed_data(frame.encode())
    reader.feed_eof()
    writer = Mock(drain=AsyncMock(), wait_closed=AsyncMock(), is_closing=Mock(return_value=False))
    result._stream_reader, result._stream_writer = reader, writer
    return result, reader, writer


def wire(hex_string):
    return "".join(f"{int(char, 16):02d}" for char in hex_string)


@pytest.mark.asyncio
@pytest.mark.parametrize("algorithm,version", [("sha1", 1), ("sha256", 2)])
@pytest.mark.parametrize("valid", [True, False])
async def test_hmac_handshake_with_independent_digest(algorithm, version, valid):
    digest = lambda value: hashlib.new(algorithm, value.encode()).hexdigest()
    ra = "a0" * hashlib.new(algorithm).digest_size
    rb = "b1" * hashlib.new(algorithm).digest_size
    server = wire(digest(ra + rb + digest("12345"))) if valid else "00" * len(ra)
    s, _, writer = session(frames=["*#*1##", f"*98*{version}##", f"*#{wire(ra)}##", f"*#{server}##"])
    with patch.object(c.secrets, "token_hex", return_value=rb):
        result = await s._negotiate()
    assert result["Success"] is valid
    sent = [args.args[0].decode() for args in writer.write.call_args_list]
    assert sent == ["*99*1##", "*#*1##", f"*#{wire(rb)}*{wire(digest(ra + rb + '736F70653E636F70653E' + digest('12345')))}##", "*#*1##" if valid else "*#*0##"]


@pytest.mark.asyncio
@pytest.mark.parametrize("frames,password,success,reason", [
    (["*#*1##", "*#*1##"], None, True, None),
    (["*#*0##"], "12345", False, "cannot_connect"),
    (["*#*1##", "*98*9##"], "12345", False, "cannot_connect"),
    (["*#*1##", "*#123##"], None, False, "password_required"),
    (["*#*1##", "*98*1##"], None, False, "password_required"),
    (["*#*1##", "*#123##", "*#*0##"], "12345", False, "password_error"),
    (["*#*1##", "*#123##", "*#*1##"], "12345", True, None),
    (["*#*1##", "*#123##"], "not-numeric", False, "password_error"),
])
async def test_connect_sequence(frames, password, success, reason):
    s, reader, writer = session(frames=frames, password=password)
    s._stream_reader = s._stream_writer = None
    with patch.object(c.asyncio, "open_connection", AsyncMock(return_value=(reader, writer))):
        result = await s.connect()
    assert result == {"Success": success, "Message": reason}
    assert writer.close.call_count == (0 if success else 1)
    await s.close()
    assert writer.close.call_count == 1


@pytest.mark.parametrize("nonce", ["1", "2", "3", "4", "5", "6", "7", "8", "9"])
def test_legacy_rotations_and_permutations(nonce, capsys):
    s = c.OWNSession()
    value = 0x12345678
    n = int(nonce)
    if n <= 3:
        shift = {1: 7, 2: 4, 3: 3}[n]
        expected = ((value >> shift) | (value << (32 - shift))) & 0xFFFFFFFF
    elif n <= 6:
        shift = {4: 1, 5: 5, 6: 12}[n]
        expected = ((value << shift) | (value >> (32 - shift))) & 0xFFFFFFFF
    elif n == 7:
        expected = int.from_bytes(bytes.fromhex("78125634"), "big")
    elif n == 8:
        expected = int.from_bytes(bytes.fromhex("56783412"), "big")
    else:
        expected = value ^ 0xFFFFFFFF
    assert s._get_own_password(value, nonce, test=True) == expected
    assert not capsys.readouterr().out


@pytest.mark.parametrize("value", ["", "0", "16", "9900", "xx", "１２"])
def test_bad_encoded_nonce_rejected(value):
    with pytest.raises(ValueError):
        c.OWNSession()._int_string_to_hex_string(value)


@pytest.mark.asyncio
async def test_oversized_frame_becomes_connection_error():
    s, _, _ = session(c.OWNEventSession, ["1" * 5000 + "##"])
    with pytest.raises(ConnectionError, match="limit"):
        await s.get_next()


@pytest.mark.asyncio
async def test_command_ack_and_nack_recovery():
    s, _, writer = session(c.OWNCommandSession, ["*#*0##", "*#1*11*1*150*0##", "*#*1##"])
    with patch.object(c.asyncio, "sleep", AsyncMock()):
        assert await s.send("*1*1*11##")
    assert writer.write.call_count == 2


@pytest.mark.asyncio
async def test_concurrent_commands_have_one_reader():
    s, _, writer = session(c.OWNCommandSession, ["*#*1##", "*#*1##"])
    original = s._read_frame
    in_read = False
    async def read():
        nonlocal in_read
        assert not in_read
        in_read = True
        await asyncio.sleep(0)
        result = await original()
        in_read = False
        return result
    s._read_frame = read
    assert await asyncio.gather(s.send("*1*1*11##"), s.send("*1*0*12##")) == [True, True]
    assert writer.write.call_count == 2


@pytest.mark.asyncio
async def test_eof_closes_and_never_replays():
    s, _, writer = session(c.OWNCommandSession)
    # The peer disappears AFTER the command is written: delivery is uncertain.
    s._stream_reader = asyncio.StreamReader()
    writer.write.side_effect = lambda _: s._stream_reader.feed_eof()
    with pytest.raises(EOFError):
        await s.send("*1*1*11##")
    writer.write.assert_called_once()
    writer.close.assert_called_once()
    assert s._stream_reader is s._stream_writer is None


@pytest.mark.asyncio
@pytest.mark.parametrize("factory", [c.OWNEventSession, c.OWNCommandSession])
async def test_connection_factory_returns_session_or_raises(factory):
    with patch.object(factory, "connect", AsyncMock(return_value={"Success": True})):
        assert isinstance(await factory.connect_to_gateway(Mock()), factory)
    with patch.object(factory, "connect", AsyncMock(return_value={"Success": False})), patch.object(factory, "close", AsyncMock()) as close:
        with pytest.raises(ConnectionError):
            await factory.connect_to_gateway(Mock())
        close.assert_awaited_once()


@pytest.mark.asyncio
async def test_one_shot_send_always_closes():
    fake = Mock(send=AsyncMock(side_effect=EOFError), close=AsyncMock())
    with patch.object(c.OWNCommandSession, "connect_to_gateway", AsyncMock(return_value=fake)):
        with pytest.raises(EOFError):
            await c.OWNCommandSession.send_to_gateway("*1*1*11##", Mock())
    fake.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_gateway_build_preserves_password_and_input():
    info = {"address": "192.0.2.1", "password": "secret"}
    with patch.object(c, "get_gateway", AsyncMock(return_value={"address": "192.0.2.1", "port": 20000})):
        result = await c.OWNGateway.build_from_discovery_info(info)
    assert result.password == "secret" and result.port == 20000
    assert "port" not in info
    with patch.object(c, "find_gateways", AsyncMock(return_value=[])):
        with pytest.raises(ConnectionError):
            await c.OWNGateway.get_first_available_gateway()


@pytest.mark.asyncio
@pytest.mark.parametrize("cancel", [False, True])
async def test_connect_interrupt_closes_socket(cancel):
    s, reader, writer = session()
    s._stream_reader = s._stream_writer = None
    entered = asyncio.Event()
    async def blocked():
        entered.set()
        await asyncio.Event().wait()
    original_timeout = asyncio.timeout
    with patch.object(c.asyncio, "open_connection", AsyncMock(return_value=(reader, writer))), patch.object(s, "_negotiate", blocked), patch.object(c.asyncio, "timeout", side_effect=lambda seconds: original_timeout(0.01)):
        task = asyncio.create_task(s.connect())
        await entered.wait()
        if cancel:
            task.cancel()
        with pytest.raises(asyncio.CancelledError if cancel else TimeoutError):
            await task
    writer.close.assert_called_once()
    assert s._stream_reader is s._stream_writer is None


@pytest.mark.asyncio
@pytest.mark.parametrize("nonce", ["16" * 40, "01", "*#*1"])
async def test_invalid_sha_challenge_never_authenticates(nonce):
    s, reader, writer = session(frames=["*#*1##", "*98*1##", f"*#{nonce}##"])
    s._stream_reader = s._stream_writer = None
    with patch.object(c.asyncio, "open_connection", AsyncMock(return_value=(reader, writer))):
        try:
            result = await s.connect()
            assert result["Success"] is False
        except ConnectionError:
            pass
    writer.close.assert_called_once()


@pytest.mark.asyncio
async def test_nack_retry_limit():
    s, _, writer = session(c.OWNCommandSession, ["*#*0##"] * 3)
    with patch.object(c.asyncio, "sleep", AsyncMock()):
        assert await s.send("*1*1*11##") is False
    assert writer.write.call_count == 3


@pytest.mark.asyncio
@pytest.mark.parametrize("frame", ["garbage##", "*#4*1*0*9999##"])
async def test_unparseable_event_preserves_raw_frame(frame):
    s, _, _ = session(c.OWNEventSession, [frame])
    assert await s.get_next() == frame


@pytest.mark.asyncio
async def test_multiple_frames_not_written_as_one_command():
    s, _, writer = session(c.OWNCommandSession)
    with pytest.raises(ValueError):
        await s.send("*1*1*11##*1*0*11##")
    writer.write.assert_not_called()
