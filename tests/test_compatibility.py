"""Exercise integration behavior using the real HA APIs, without gateway traffic."""

import asyncio
import importlib
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest

pytest.importorskip("homeassistant", reason="HA compatibility tests run in the CI matrix")

from homeassistant.config_entries import OptionsFlow
from homeassistant.const import CONF_MAC
from custom_components import myhome
from custom_components.myhome import config_flow, gateway, validate
from custom_components.myhome.const import (
    CONF_ENTITY, CONF_FILE_PATH, CONF_GENERATE_EVENTS, CONF_PLATFORMS,
    CONF_WORKER_COUNT, DOMAIN,
)
from custom_components.myhome.myhome_device import MyHOMEEntity

MAC = "00:03:50:01:0c:37"


@pytest.mark.parametrize("module", [
    "binary_sensor", "button", "climate", "cover", "light", "sensor", "switch",
])
def test_platform_imports(module):
    assert importlib.import_module(f"custom_components.myhome.{module}")


def test_options_flow_uses_real_ha_property():
    entry = SimpleNamespace(options={}, data={})
    flow = config_flow.MyhomeFlowHandler.async_get_options_flow(entry)
    assert isinstance(flow, OptionsFlow)
    assert flow.options[CONF_WORKER_COUNT] == 1


@pytest.mark.asyncio
async def test_options_saved_together_before_reload(tmp_path):
    config_path = tmp_path / "myhome.yaml"
    config_path.write_text("{}", encoding="utf-8")
    entry = SimpleNamespace(entry_id="entry-1", options={}, data={"host": "192.0.2.1", "password": "old"})
    flow = config_flow.MyhomeOptionsFlowHandler(entry)
    flow.hass = Mock()
    flow.hass.async_add_executor_job = AsyncMock(side_effect=lambda fn, *args: fn(*args))
    flow.hass.config_entries.async_get_known_entry.return_value = entry
    flow.handler = entry.entry_id
    flow.async_create_entry = Mock(return_value={"type": "create_entry"})
    await flow.async_step_user({
        "address": "192.0.2.2", "password": "new", CONF_FILE_PATH: str(config_path),
        CONF_WORKER_COUNT: 3, CONF_GENERATE_EVENTS: True,
    })
    call = flow.hass.config_entries.async_update_entry.call_args
    assert call.kwargs["data"]["host"] == "192.0.2.2"
    assert call.kwargs["options"][CONF_WORKER_COUNT] == 3
    assert call.kwargs["options"][CONF_FILE_PATH] == str(config_path)
    flow.hass.config_entries.async_reload.assert_not_called()


@pytest.mark.asyncio
async def test_discovery_uses_async_timeout_and_filters_existing():
    flow = config_flow.MyhomeFlowHandler()
    flow._async_current_ids = Mock(return_value={MAC})
    flow.async_show_form = Mock(side_effect=lambda **kwargs: kwargs)
    discovered = [{"serialNumber": MAC, "modelName": "F452", "address": "192.0.2.1"}]
    with patch.object(config_flow, "find_gateways", AsyncMock(return_value=discovered)):
        result = await flow.async_step_user()
    assert result["step_id"] == "user"
    assert flow.discovered_gateways == {}


@pytest.mark.asyncio
async def test_discovery_timeout_has_translated_abort():
    flow = config_flow.MyhomeFlowHandler()
    flow.async_abort = Mock(side_effect=lambda **kwargs: kwargs)
    with patch.object(config_flow, "find_gateways", AsyncMock(side_effect=TimeoutError)):
        assert await flow.async_step_user() == {"reason": "discover_timeout"}


@pytest.mark.asyncio
async def test_discovery_network_error_still_allows_manual_entry():
    flow = config_flow.MyhomeFlowHandler()
    flow._async_current_ids = Mock(return_value=set())
    flow.async_show_form = Mock(side_effect=lambda **kwargs: kwargs)
    with patch.object(config_flow, "find_gateways", AsyncMock(side_effect=OSError)):
        result = await flow.async_step_user()
    assert result["step_id"] == "user" and flow.discovered_gateways == {}


@pytest.mark.asyncio
async def test_discovery_ignores_invalid_gateway_identity():
    flow = config_flow.MyhomeFlowHandler()
    flow._async_current_ids = Mock(return_value=set())
    flow.async_show_form = Mock(side_effect=lambda **kwargs: kwargs)
    discovered = [{"serialNumber": "invalid", "modelName": "F452", "address": "192.0.2.1"}]
    with patch.object(config_flow, "find_gateways", AsyncMock(return_value=discovered)):
        result = await flow.async_step_user()
    assert result["step_id"] == "user" and flow.discovered_gateways == {}


@pytest.mark.asyncio
async def test_manual_input_can_be_corrected_after_error():
    flow = config_flow.MyhomeFlowHandler()
    flow.async_show_form = Mock(side_effect=lambda **kwargs: kwargs)
    flow.async_set_unique_id = AsyncMock()
    flow._abort_if_unique_id_configured = Mock()
    flow.async_step_test_connection = AsyncMock(return_value="connected")
    first = await flow.async_step_custom({"address": "invalid", "port": 20000, "serialNumber": MAC, "modelName": "F452"})
    assert first["errors"] == {"address": "invalid_ip"}
    result = await flow.async_step_custom({"address": "192.0.2.1", "port": 20000, "serialNumber": MAC, "modelName": "F452"})
    assert result == "connected"
    assert flow.gateway_handler.manufacturer == "BTicino S.p.A."


def test_probatio_runs_nested_device_transformations():
    result = validate.config_schema({"test": {"mac": MAC, "light": {
        "lamp": {"where": "11", "name": "Lamp"},
    }, "sensor": {"meter": {"where": "51", "name": "Meter", "class": "power"}}}})
    platforms = result[MAC][CONF_PLATFORMS]
    assert "1-11" in platforms["light"]
    assert "1-11" in platforms["button"]
    assert set(platforms["sensor"]["18-51"]["entities"]) == {
        "power", "daily-energy", "monthly-energy", "total-energy",
    }


def test_entity_links_to_gateway_with_config_entry_identifier():
    handler = SimpleNamespace(mac=MAC, unique_id=MAC, config_entry=SimpleNamespace(entry_id="entry-1"))
    registry = Mock()
    registry.async_get_device_by_identifier.return_value = SimpleNamespace(id="gateway-device")
    with patch("homeassistant.helpers.device_registry.async_get", return_value=registry):
        entity = MyHOMEEntity(Mock(), "Lamp", "light", "1-11", "1", "11", None, None, handler)
    registry.async_get_device_by_identifier.assert_called_once_with((DOMAIN, MAC), "entry-1")
    assert entity.device_info.via_device_id == "gateway-device"


def make_handler():
    handler = gateway.MyHOMEGatewayHandler.__new__(gateway.MyHOMEGatewayHandler)
    handler.gateway = SimpleNamespace(log_id="test", serial=MAC)
    handler.hass = SimpleNamespace(data={DOMAIN: {MAC: {CONF_PLATFORMS: {}}}})
    handler.generate_events = False
    handler._terminate_listener = False
    handler._terminate_sender = False
    handler.is_connected = False
    handler.listening_worker = None
    handler.sending_workers = []
    handler.send_buffer = asyncio.Queue()
    return handler


@pytest.mark.asyncio
async def test_unload_cancels_blocked_workers_and_closes_sockets():
    handler = make_handler()
    event_started = asyncio.Event()
    command_started = asyncio.Event()
    async def read_message():
        event_started.set()
        await asyncio.Event().wait()
    async def connect_command():
        command_started.set()
        return {"Success": True}
    event_session = SimpleNamespace(connect=AsyncMock(return_value={"Success": True}), get_next=read_message, close=AsyncMock())
    command_session = SimpleNamespace(connect=connect_command, close=AsyncMock())
    with patch.object(gateway, "OWNEventSession", return_value=event_session), patch.object(gateway, "OWNCommandSession", return_value=command_session):
        listener = handler.listening_worker = asyncio.create_task(handler.listening_loop())
        sender = asyncio.create_task(handler.sending_loop(0))
        handler.sending_workers.append(sender)
        await asyncio.wait_for(event_started.wait(), 1)
        await asyncio.wait_for(command_started.wait(), 1)
        assert await asyncio.wait_for(handler.close_listener(), 1)
    assert listener.done() and sender.done()
    event_session.close.assert_awaited_once()
    command_session.close.assert_awaited_once()
    assert not handler.is_connected
    assert handler.sending_workers == []


@pytest.mark.asyncio
async def test_sender_completes_queue_and_debug_logging(caplog):
    handler = make_handler()
    session = SimpleNamespace(connect=AsyncMock(return_value={"Success": True}), close=AsyncMock(), send=AsyncMock())
    caplog.set_level("DEBUG", logger="custom_components.myhome")
    with patch.object(gateway, "OWNCommandSession", return_value=session):
        sender = asyncio.create_task(handler.sending_loop(0))
        handler.sending_workers.append(sender)
        await handler.send("*1*1*11##")
        await asyncio.wait_for(handler.send_buffer.join(), 1)
        await handler.close_listener()
    session.send.assert_awaited_once_with(message="*1*1*11##", is_status_request=False)
    assert "successfully unqueued" in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("success", [False, True])
async def test_unload_respects_platform_failure_and_other_gateways(success):
    handler = SimpleNamespace(close_listener=AsyncMock())
    entry = SimpleNamespace(data={CONF_MAC: MAC})
    hass = Mock()
    hass.data = {DOMAIN: {MAC: {CONF_ENTITY: handler, CONF_PLATFORMS: {"light": {}}}, "other": {}}}
    hass.config_entries.async_unload_platforms = AsyncMock(return_value=success)
    assert await myhome.async_unload_entry(hass, entry) is success
    assert (MAC in hass.data[DOMAIN]) is (not success)
    hass.services.async_remove.assert_not_called()
    assert handler.close_listener.await_count == int(success)


def test_disabled_entities_are_kept_without_runtime_instances():
    configured = validate.config_schema({"test": {"mac": MAC,
        "light": {"lamp": {"where": "11", "name": "Lamp"}},
        "binary_sensor": {"door": {"where": "31", "name": "Door", "class": "door"}},
        "sensor": {"temperature": {"where": "2", "name": "Temperature", "class": "temperature"}},
    }})
    ids = myhome.configured_entity_ids(MAC, configured[MAC][CONF_PLATFORMS])
    assert ids == {f"{MAC}-{suffix}" for suffix in [
        "1-11", "1-11-disable", "1-11-enable", "25-31-door", "4-2-temperature",
    ]}


@pytest.mark.parametrize("interface", ["0", "1", "9", "00", "10", "15"])
def test_bus_interface_accepts_full_documented_range(interface):
    assert validate.BusInterface()(interface) == interface


@pytest.mark.parametrize("interface", ["16", "-1", "1.5", "000", "x"])
def test_bus_interface_rejects_invalid_values(interface):
    with pytest.raises(validate.Invalid):
        validate.BusInterface()(interface)


@pytest.mark.asyncio
async def test_switch_status_keeps_bus_interface():
    from custom_components.myhome.switch import MyHOMESwitch
    switch = MyHOMESwitch.__new__(MyHOMESwitch)
    switch._where = "11"
    switch._full_where = "11#4#10"
    switch._gateway_handler = SimpleNamespace(send_status_request=AsyncMock())
    await switch.async_update()
    command = switch._gateway_handler.send_status_request.call_args.args[0]
    assert "11#4#10" in str(command)


@pytest.mark.asyncio
async def test_unconfigured_brightness_preset_does_not_stop_listener():
    from custom_components.myhome.ownd.message import OWNLightingEvent
    handler = make_handler()
    message = Mock(spec=OWNLightingEvent)
    message.is_translation = False
    message.is_general = message.is_area = message.is_group = False
    message.brightness_preset = True
    message.entity = "1-11"
    async def next_message():
        handler._terminate_listener = True
        return message
    session = SimpleNamespace(connect=AsyncMock(return_value={"Success": True}), close=AsyncMock(), get_next=next_message)
    with patch.object(gateway, "OWNEventSession", return_value=session):
        await handler.listening_loop()
    session.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_gateway_oserror_becomes_retryable_entry_error():
    from homeassistant.exceptions import ConfigEntryNotReady
    hass = Mock()
    hass.data = {DOMAIN: {}}
    hass.async_add_executor_job = AsyncMock(return_value={"test": {"mac": MAC}})
    entry = SimpleNamespace(data={CONF_MAC: MAC}, options={}, unique_id=MAC)
    handler = SimpleNamespace(test=AsyncMock(side_effect=OSError), gateway=SimpleNamespace(host="192.0.2.1"))
    with patch.object(myhome, "MyHOMEGatewayHandler", return_value=handler):
        with pytest.raises(ConfigEntryNotReady, match="192.0.2.1"):
            await myhome.async_setup_entry(hass, entry)
    assert CONF_ENTITY not in hass.data[DOMAIN][MAC]
