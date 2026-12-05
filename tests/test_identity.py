"""Upgrade identity contracts using real HA registries and synthetic inventory."""

import asyncio
from copy import deepcopy
import importlib
import threading
from types import MappingProxyType, SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest

pytest.importorskip("homeassistant", reason="Registry tests run in the HA CI matrix")

from homeassistant.config_entries import ConfigEntries, ConfigEntry
from homeassistant.const import CONF_MAC
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er
from custom_components import myhome
from custom_components.myhome import config_flow, sensor, validate
from custom_components.myhome.const import CONF_ENTITY, CONF_PLATFORMS, DOMAIN

MAC = "00:03:50:01:0c:37"
CONFIG = {"test": {"mac": MAC,
    "light": {"lamp": {"where": "11", "interface": "00", "name": "Lámpara", "entity_name": "Luz"}},
    "switch": {"relay": {"where": "23", "name": "Relé"}},
    "cover": {"shutter": {"where": "31", "name": "Persiana"}},
    "climate": {"zone": {"zone": "3", "name": "Clima"}},
    "binary_sensor": {
        "door": {"where": "31", "name": "Puerta", "class": "door"},
        "aux": {"who": "9", "where": "1", "name": "Auxiliar", "class": "motion"},
        "pir": {"who": "1", "where": "12", "name": "Presencia", "class": "motion"},
    },
    "sensor": {
        "power": {"where": "51", "name": "Potencia", "class": "power"},
        "energy": {"where": "71", "name": "Energía", "class": "energy"},
        "temperature": {"where": "2", "name": "Temperatura", "class": "temperature"},
        "illuminance": {"where": "11", "name": "Iluminación", "class": "illuminance"},
    },
}}


def entry(unique_id=MAC):
    return ConfigEntry(domain=DOMAIN, title="Gateway personal", data={CONF_MAC: MAC},
        options={}, source="user", version=1, minor_version=1, unique_id=unique_id,
        discovery_keys=MappingProxyType({}), subentries_data=None)


def handler(config_entry):
    return SimpleNamespace(mac=MAC, unique_id=MAC, config_entry=config_entry,
        manufacturer="BTicino S.p.A.", model="F452", name="F452 Gateway", firmware="1.0",
        test=AsyncMock(return_value={"Success": True}), listening_loop=AsyncMock(),
        sending_loop=AsyncMock(), sending_workers=[], listening_worker=None,
        close_listener=AsyncMock(), send_status_request=AsyncMock())


async def prepare(hass, config_entry):
    hass.config_entries = ConfigEntries(hass, {})
    await hass.config_entries.async_initialize()
    hass.config_entries._entries[config_entry.entry_id] = config_entry
    dr.async_setup(hass)
    await dr.async_load(hass)
    await er.async_load(hass)
    await myhome.async_setup(hass, {})
    gateway = dr.async_get(hass).async_get_or_create(config_entry_id=config_entry.entry_id,
        identifiers={(DOMAIN, MAC)}, connections={(dr.CONNECTION_NETWORK_MAC, MAC)},
        name="F452 Gateway", manufacturer="BTicino S.p.A.", model="F452")
    return gateway


async def collect(hass, config_entry):
    entities = []
    for platform in hass.data[DOMAIN][MAC][CONF_PLATFORMS]:
        module = importlib.import_module(f"custom_components.myhome.{platform}")
        await module.async_setup_entry(hass, config_entry,
            lambda values, platform=platform: entities.extend((platform, e) for e in values))
    return entities


def register(hass, config_entry, platform, entity):
    info = entity.device_info
    device = dr.async_get(hass).async_get_or_create(config_entry_id=config_entry.entry_id,
        identifiers=info.identifiers, name=info.name, manufacturer=info.manufacturer,
        model=info.model, via_device_id=info.via_device_id)
    return er.async_get(hass).async_get_or_create(platform, DOMAIN, entity.unique_id,
        config_entry=config_entry, device_id=device.id, original_name=entity.name,
        has_entity_name=entity.has_entity_name, suggested_object_id="original_" + entity._device_id)


def snapshot(hass):
    entities = {e.entity_id: (e.id, e.unique_id, e.device_id, e.name, e.original_name,
        e.disabled_by, e.hidden_by, e.icon, e.area_id, e.labels)
        for e in er.async_get(hass).entities.values()}
    devices = {d.id: (d.identifiers, d.name, d.name_by_user, d.disabled_by, d.area_id)
        for d in dr.async_get(hass).async_get_devices()}
    return entities, devices


@pytest.mark.asyncio
async def test_all_platform_identity_contracts_and_custom_registry_names(tmp_path):
    hass = HomeAssistant(str(tmp_path))
    config_entry = entry()
    try:
        await prepare(hass, config_entry)
        hass.data[DOMAIN][MAC] = validate.config_schema(deepcopy(CONFIG))[MAC]
        hass.data[DOMAIN][MAC][CONF_ENTITY] = handler(config_entry)
        entities = await collect(hass, config_entry)
        expected = {
            ("light", "1-11#4#00"), ("switch", "1-23"), ("cover", "2-31"), ("climate", "4-3"),
            ("binary_sensor", "25-31-door"), ("binary_sensor", "9-1-motion"), ("binary_sensor", "1-12-motion"),
            ("sensor", "18-51-power"), ("sensor", "4-2-temperature"), ("sensor", "1-11-illuminance"),
            *(("sensor", f"18-{where}-{period}-energy") for where in ("51", "71") for period in ("daily", "monthly", "total")),
            *(("button", f"{device}-{action}") for device in ("1-11#4#00", "1-23", "2-31") for action in ("disable", "enable")),
        }
        assert {(p, e.unique_id.removeprefix(MAC + "-")) for p, e in entities} == expected
        names = {
            "1-11#4#00": "Luz", "1-23": None, "2-31": None, "4-3": None,
            "25-31-door": "Door", "9-1-motion": "Motion", "1-12-motion": "Motion",
            "18-51-power": "Potencia Power", "4-2-temperature": "Temperatura Temperature",
            "1-11-illuminance": "Iluminación Illuminance",
        }
        for where, name in (("51", "Potencia"), ("71", "Energía")):
            for period, suffix in (("daily", "Energy (today)"), ("monthly", "Energy (current month)"), ("total", "Energy")):
                names[f"18-{where}-{period}-energy"] = f"{name} {suffix}"
        for device in ("1-11#4#00", "1-23", "2-31"):
            names[f"{device}-disable"] = "Lock"
            names[f"{device}-enable"] = "Unlock"
        assert {e.unique_id.removeprefix(MAC + "-"): e.name for _, e in entities} == names
        for index, (platform, entity) in enumerate(entities):
            registered = register(hass, config_entry, platform, entity)
            er.async_get(hass).async_update_entity(registered.entity_id,
                new_entity_id=f"{platform}.personal_{index}", name=f"Nombre personal {index}",
                disabled_by=er.RegistryEntryDisabler.USER if index % 3 == 0 else None,
                hidden_by=er.RegistryEntryHider.USER if index % 2 == 0 else None)
            dr.async_get(hass).async_update_device(registered.device_id, name_by_user=f"Dispositivo {entity._device_id}")
        before = snapshot(hass)
        for _ in range(2):
            hass.data[DOMAIN][MAC] = validate.config_schema(deepcopy(CONFIG))[MAC]
            hass.data[DOMAIN][MAC][CONF_ENTITY] = handler(config_entry)
            for platform, entity in await collect(hass, config_entry):
                register(hass, config_entry, platform, entity)
            assert snapshot(hass) == before
    finally:
        await hass.async_stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("legacy_unique_id", [MAC, "000350010C37"])
async def test_setup_reload_never_prunes_or_changes_entry_identity(tmp_path, legacy_unique_id):
    hass = HomeAssistant(str(tmp_path))
    config_entry = entry(legacy_unique_id)
    try:
        device = await prepare(hass, config_entry)
        registry = er.async_get(hass)
        for domain, disabled in (("light", None), ("button", er.RegistryEntryDisabler.USER)):
            registered = registry.async_get_or_create(domain, DOMAIN, "legacy_" + domain,
                config_entry=config_entry, device_id=device.id, disabled_by=disabled)
            registry.async_update_entity(registered.entity_id, name="Conservar nombre")
        dr.async_get(hass).async_get_or_create(config_entry_id=config_entry.entry_id,
            identifiers={(DOMAIN, "device_without_loaded_entities")}, name="Conservar dispositivo")
        before = snapshot(hass)
        with patch.object(myhome, "load_yaml", return_value={"test": {"mac": MAC}}), \
             patch.object(myhome, "MyHOMEGatewayHandler", side_effect=lambda **kwargs: handler(config_entry)), \
             patch.object(hass.config_entries, "async_forward_entry_setups", AsyncMock()), \
             patch.object(hass.config_entries, "async_unload_platforms", AsyncMock(return_value=True)):
            for _ in range(2):
                assert await myhome.async_setup_entry(hass, config_entry)
                await asyncio.sleep(0)
                assert config_entry.unique_id == legacy_unique_id
                assert snapshot(hass) == before
                assert await myhome.async_unload_entry(hass, config_entry)
                assert snapshot(hass) == before
    finally:
        await hass.async_stop()


@pytest.mark.asyncio
async def test_sync_time_builds_command_outside_event_loop(tmp_path):
    hass = HomeAssistant(str(tmp_path))
    config_entry = entry()
    gateway = handler(config_entry)
    gateway.send = AsyncMock()
    loop_thread = threading.get_ident()
    command = object()

    def build_command(time_zone):
        assert threading.get_ident() != loop_thread
        assert time_zone == hass.config.time_zone
        return command

    try:
        await prepare(hass, config_entry)
        with patch.object(myhome, "load_yaml", return_value={"test": {"mac": MAC}}), \
             patch.object(myhome, "MyHOMEGatewayHandler", return_value=gateway), \
             patch.object(hass.config_entries, "async_forward_entry_setups", AsyncMock()), \
             patch.object(hass.config_entries, "async_unload_platforms", AsyncMock(return_value=True)), \
             patch.object(myhome.OWNGatewayCommand, "set_datetime_to_now", side_effect=build_command) as build:
            assert await myhome.async_setup_entry(hass, config_entry)
            await hass.services.async_call(DOMAIN, "sync_time", {}, blocking=True)
            build.assert_called_once()
            gateway.send.assert_awaited_once_with(command)
            assert await myhome.async_unload_entry(hass, config_entry)
    finally:
        await hass.async_stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("legacy", ["18-51", f"{MAC}-18-51", "18-51-power"])
@pytest.mark.parametrize("other_entry", [False, True])
async def test_legacy_power_id_is_reused_only_for_its_config_entry(tmp_path, legacy, other_entry):
    hass = HomeAssistant(str(tmp_path))
    config_entry = entry()
    try:
        await prepare(hass, config_entry)
        owner = entry("other") if other_entry else config_entry
        if other_entry:
            hass.config_entries._entries[owner.entry_id] = owner
        registry = er.async_get(hass)
        old = registry.async_get_or_create("sensor", DOMAIN, legacy, config_entry=owner)
        hass.data[DOMAIN][MAC] = validate.config_schema(deepcopy(CONFIG))[MAC]
        hass.data[DOMAIN][MAC][CONF_ENTITY] = handler(config_entry)
        collected = []
        await sensor.async_setup_entry(hass, config_entry, collected.extend)
        power = next(e for e in collected if isinstance(e, sensor.MyHOMEPowerSensor))
        assert power.unique_id == (f"{MAC}-18-51-power" if other_entry else legacy)
        assert registry.async_get(old.entity_id).unique_id == legacy
    finally:
        await hass.async_stop()


@pytest.mark.asyncio
async def test_reauth_uses_existing_entry_instead_of_normalizing_unique_id():
    flow = config_flow.MyhomeFlowHandler()
    config_entry = SimpleNamespace(unique_id="000350010C37", data={CONF_MAC: MAC})
    flow._get_reauth_entry = Mock(return_value=config_entry)
    flow.async_set_unique_id = AsyncMock()
    flow.hass = Mock()
    flow.context = {}
    flow.async_step_password = AsyncMock(return_value="password")
    gateway = SimpleNamespace(host="192.0.2.1", model_name="F452", serial=MAC)
    with patch.object(config_flow, "MyHOMEGatewayHandler", return_value=SimpleNamespace(gateway=gateway)):
        await flow.async_step_reauth(config_entry.data)
    assert flow._existing_entry is config_entry
    flow.async_set_unique_id.assert_not_called()
    assert config_entry.unique_id == "000350010C37"


@pytest.mark.asyncio
@pytest.mark.parametrize("stored_id", [MAC, "000350010C37", "gateway-personal"])
async def test_discovery_matches_existing_gateway_without_migrating_id(stored_id):
    flow = config_flow.MyhomeFlowHandler()
    existing = SimpleNamespace(unique_id=stored_id, data={CONF_MAC: MAC})
    flow._async_current_entries = Mock(return_value=[existing])
    flow.async_set_unique_id = AsyncMock(return_value=existing)
    assert await flow._async_set_gateway_unique_id("000350010C37") is existing
    flow.async_set_unique_id.assert_awaited_once_with(stored_id, raise_on_progress=False)
    assert existing.unique_id == stored_id


@pytest.mark.asyncio
async def test_ssdp_refresh_does_not_replace_gateway_names():
    from homeassistant.data_entry_flow import AbortFlow
    flow = config_flow.MyhomeFlowHandler()
    existing = SimpleNamespace(unique_id="gateway-personal", data={CONF_MAC: MAC, "name": "F452"})
    flow._async_current_entries = Mock(return_value=[existing])
    flow.async_set_unique_id = AsyncMock(return_value=existing)
    flow._abort_if_unique_id_configured = Mock(side_effect=AbortFlow("already_configured"))
    discovery = SimpleNamespace(upnp={"serialNumber": MAC, "modelName": "New model", "friendlyName": "New name"},
        ssdp_st="test", ssdp_location="http://192.0.2.1/description.xml", ssdp_headers={"_host": "192.0.2.1"})
    with pytest.raises(AbortFlow):
        await flow.async_step_ssdp(discovery)
    updates = flow._abort_if_unique_id_configured.call_args.kwargs["updates"]
    assert not {"name", "friendly_name", "mac", "unique_id"} & updates.keys()
    assert updates["host"] == "192.0.2.1"
    assert existing.data["name"] == "F452"


@pytest.mark.asyncio
async def test_successful_reauth_preserves_stored_mac_and_entry_id():
    flow = config_flow.MyhomeFlowHandler()
    existing = SimpleNamespace(entry_id="existing", unique_id="personal-id", options={},
        data={CONF_MAC: "000350010C37", "id": "original-id"})
    flow._existing_entry = existing
    flow.gateway_handler = config_flow.OWNGateway({"address": "192.0.2.1", "port": 20000,
        "serialNumber": MAC, "modelName": "F452", "password": "new"})
    flow.context = {}
    flow.hass = Mock()
    flow.hass.config_entries.async_reload = AsyncMock()
    flow.async_abort = Mock(return_value="updated")
    with patch.object(config_flow.OWNSession, "test_connection", AsyncMock(return_value={"Success": True})):
        assert await flow.async_step_test_connection() == "updated"
    flow.async_abort.assert_called_once_with(reason="reauth_successful")
    call = flow.hass.config_entries.async_update_entry.call_args
    assert call.args == (existing,)
    assert call.kwargs["data"][CONF_MAC] == "000350010C37"
    assert call.kwargs["data"]["id"] == "original-id"
    assert not {"unique_id", "title"} & call.kwargs.keys()
    flow.hass.config_entries.async_reload.assert_awaited_once_with("existing")
