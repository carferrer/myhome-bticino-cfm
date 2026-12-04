"""Check migration APIs against the installed HA version, not stubbed APIs."""

import ast
import importlib
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

pytest.importorskip("homeassistant", reason="HA migration checks run in the CI matrix")

from homeassistant.components.climate import ClimateEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.deprecation import DeprecatedEntityAttr, DeprecatedEntityProperty
from homeassistant.helpers.entity import _entity_class_requires_readd
from custom_components import myhome
from custom_components.myhome.climate import MyHOMEClimate
from custom_components.myhome.ownd.message import OWNMessage

ROOT = Path(__file__).resolve().parents[1] / "custom_components/myhome"


def test_no_imported_deprecated_ha_constants():
    deprecated = []
    for path in ROOT.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.ImportFrom) and node.module and node.module.startswith("homeassistant"):
                module = importlib.import_module(node.module)
                for alias in node.names:
                    if f"_DEPRECATED_{alias.name}" in vars(module):
                        deprecated.append(f"{path.name}:{node.lineno}: {node.module}.{alias.name}")
    assert not deprecated, "\n".join(deprecated)


def test_climate_does_not_use_deprecated_temperature_descriptors():
    names = {name for name, value in vars(ClimateEntity).items() if isinstance(value, (DeprecatedEntityAttr, DeprecatedEntityProperty))}
    tree = ast.parse((ROOT / "climate.py").read_text(encoding="utf-8"))
    references = {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)}
    references.update(node.name for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)))
    assert not names & references


@pytest.mark.parametrize("module_name", ["binary_sensor", "button", "climate", "cover", "light", "sensor", "switch"])
def test_entity_renames_do_not_use_deprecated_remove_and_readd(module_name):
    module = importlib.import_module(f"custom_components.myhome.{module_name}")
    classes = [cls for cls in vars(module).values() if isinstance(cls, type) and cls.__module__ == module.__name__ and issubclass(cls, myhome.gateway.MyHOMEEntity)]
    assert classes
    for cls in classes:
        assert not _entity_class_requires_readd(cls), cls.__name__
        entity = cls.__new__(cls)
        entity._device_id = "unchanged-routing-key"
        with patch.object(myhome.gateway.MyHOMEEntity.__bases__[0], "async_entity_id_changed") as base_hook:
            entity.async_entity_id_changed(f"{module_name}.old")
        base_hook.assert_called_once_with(f"{module_name}.old")
        assert entity._device_id == "unchanged-routing-key"


@pytest.mark.asyncio
async def test_power_service_registered_before_sensor_platform_setup(tmp_path):
    hass = HomeAssistant(str(tmp_path))
    try:
        assert await myhome.async_setup(hass, {})
        assert hass.services.has_service("myhome", "start_sending_instant_power")
        registered = hass.services.async_services()["myhome"]["start_sending_instant_power"]
        data = registered.schema({"entity_id": "sensor.power"})
        assert data["duration"] == 60
        assert "myhome" not in hass.data.get("entity_platform", {})
    finally:
        await hass.async_stop()


def test_temperature_report_updates_native_properties():
    entity = MyHOMEClimate.__new__(MyHOMEClimate)
    entity._gateway_handler = Mock()
    entity.async_schedule_update_ha_state = Mock()
    entity._local_offset = 0
    entity._local_target_temperature = None
    entity.handle_event(OWNMessage.parse("*#4*1*0*0215##"))
    assert entity.native_current_temperature == 21.5
    entity.handle_event(OWNMessage.parse("*#4*1*14*0220*1##"))
    assert entity.native_target_temperature == 22.0
