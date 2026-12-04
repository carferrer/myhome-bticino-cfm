import asyncio
import datetime
from unittest.mock import AsyncMock, Mock

import pytest

from ownd.connection import OWNGateway, OWNSession
from ownd.discovery import SSDPResponse, SimpleServiceDiscoveryProtocol
from ownd.message import (
    OWNMessage, OWNSignaling, OWNEnergyCommand, OWNGatewayCommand,
    OWNLightingCommand, OWNAutomationCommand,
)


@pytest.mark.parametrize("frame", ["*#*1##", "*#*0##", "*98*1##", "*98*2##", "*99*0##", "*99*1##"])
def test_signals_have_safe_base_properties(frame):
    signal = OWNSignaling(frame)
    assert signal.is_valid
    assert signal.event_content["family"] == "Signaling"
    assert signal.nonce is None
    assert signal.sha_version == (frame[4] if frame.startswith("*98*") else None)


def test_monthly_energy_date():
    event = OWNMessage.parse("*#18*51*52#26#12*1234##")
    assert event.monthly_consumption == {"date": datetime.date(2026, 12, 1), "value": 1234}


def test_energy_dimension_request_parameters_are_not_lost():
    command = OWNEnergyCommand.get_monthly_consumption("51", 2026, 12)
    assert command.is_valid and command.is_request
    assert OWNMessage.parse(str(command)).dimension == 52


def test_energy_actuator_address_is_idempotent():
    assert str(OWNEnergyCommand.get_total_consumption("71#0")) == "*#18*71#0*51##"


def test_non_state_light_message_is_not_a_state():
    assert OWNMessage.parse("*#1*11*6*100##").is_on is None


def test_temperature_sign_is_preserved():
    assert OWNMessage.parse("*#4*1*0*1055##").main_temperature == -5.5


def test_heating_active_when_only_heating_fan_is_off():
    event = OWNMessage.parse("*#4*1*19*6*5##")
    assert event.is_active() and event.is_cooling() and not event.is_heating()


def test_cen_press_properties_do_not_raise():
    event = OWNMessage.parse("*15*1*11##")
    assert event.is_pressed and not event.is_held
    assert not event.is_released_after_short_press and not event.is_released_after_long_press


@pytest.mark.parametrize("factory,args", [(OWNLightingCommand.set_brightness, ("11", -1)), (OWNAutomationCommand.set_shutter_level, ("11", 101))])
def test_invalid_control_values_are_rejected(factory, args):
    with pytest.raises(ValueError):
        factory(*args)


def test_gateway_dimension_query_is_supported():
    assert OWNMessage.parse("*#13**0##").is_request


def test_ssdp_multiword_reason():
    assert SSDPResponse.parse("HTTP/1.1 503 Service Unavailable\r\n\r\n").reason == "Service Unavailable"


def test_ssdp_headers_case_insensitive_and_malformed_ignored():
    queue = asyncio.Queue()
    protocol = SimpleServiceDiscoveryProtocol(queue, asyncio.Queue())
    for data in (b"\xff", b"HTTP/1.1 200 OK\r\n\r\n"):
        protocol.datagram_received(data, ("192.0.2.1", 1900))
    protocol.datagram_received(b"HTTP/1.1 200 OK\r\nusn: uuid:pnp-webserver-test\r\nlocation: http://192.0.2.1/device.xml\r\nst: upnp:rootdevice\r\n\r\n", ("192.0.2.1", 1900))
    assert queue.qsize() == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("frames", [[b"*#*0##", b"*#*1##"], [b"*#*1##", b"*98*1##", b"*#*1##"], [b"*#*1##", b"*#123##", b"*99*0##"]])
async def test_authentication_never_accepts_unexpected_responses(frames):
    session = OWNSession(OWNGateway({"address": "192.0.2.1", "port": 20000, "password": "12345"}))
    session._stream_reader = Mock(readuntil=AsyncMock(side_effect=frames))
    session._stream_writer = Mock(drain=AsyncMock())
    assert not (await session._negotiate())["Success"]
