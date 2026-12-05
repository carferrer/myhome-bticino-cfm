""" MyHOME integration. """

from homeassistant.util.yaml import load_yaml

from .ownd.message import OWNCommand, OWNGatewayCommand

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers import device_registry as dr, config_validation as cv, service
from homeassistant.const import CONF_MAC, EVENT_HOMEASSISTANT_STOP

from .const import (
    ATTR_GATEWAY,
    ATTR_MESSAGE,
    CONF_PLATFORMS,
    CONF_ENTITY,
    CONF_WORKER_COUNT,
    CONF_FILE_PATH,
    CONF_GENERATE_EVENTS,
    DOMAIN,
    LOGGER,
)
from .validate import config_schema, format_mac
from .gateway import MyHOMEGatewayHandler
from .sensor import POWER_DURATION_SCHEMA, SERVICE_SEND_INSTANT_POWER

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)
PLATFORMS = ["light", "switch", "cover", "climate", "binary_sensor", "sensor"]


async def async_setup(hass, config):
    """Set up the MyHOME component."""
    if DOMAIN in config:
        LOGGER.error("configuration.yaml not supported for this component!")
        return False

    hass.data[DOMAIN] = {}

    service.async_register_platform_entity_service(
        hass,
        DOMAIN,
        SERVICE_SEND_INSTANT_POWER,
        entity_domain="sensor",
        entity_device_classes={"power"},
        schema=POWER_DURATION_SCHEMA,
        func="start_sending_instant_power",
    )
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry):
    if entry.data[CONF_MAC] not in hass.data[DOMAIN]:
        hass.data[DOMAIN][entry.data[CONF_MAC]] = {}

    _config_file_path = (
        str(entry.options[CONF_FILE_PATH])
        if CONF_FILE_PATH in entry.options
        else "/config/myhome.yaml"
    )
    _generate_events = (
        entry.options[CONF_GENERATE_EVENTS]
        if CONF_GENERATE_EVENTS in entry.options
        else False
    )

    try:
        _validated_config = config_schema(
            await hass.async_add_executor_job(load_yaml, _config_file_path)
        )
    except FileNotFoundError:
        LOGGER.error(f"Configartion file '{_config_file_path}' is not present!")
        return False

    if entry.data[CONF_MAC] in _validated_config:
        hass.data[DOMAIN][entry.data[CONF_MAC]] = _validated_config[
            entry.data[CONF_MAC]
        ]
    else:
        return False

    hass.data[DOMAIN][entry.data[CONF_MAC]][CONF_ENTITY] = MyHOMEGatewayHandler(
        hass=hass, config_entry=entry, generate_events=_generate_events
    )

    try:
        tests_results = await hass.data[DOMAIN][entry.data[CONF_MAC]][
            CONF_ENTITY
        ].test()
    except (OSError, EOFError) as ose:
        _gateway_handler = hass.data[DOMAIN][entry.data[CONF_MAC]].pop(CONF_ENTITY)
        _host = _gateway_handler.gateway.host
        raise ConfigEntryNotReady(
            f"Gateway cannot be reached at {_host}, make sure its address is correct."
        ) from ose

    if not tests_results["Success"]:
        if (
            tests_results["Message"] == "password_error"
            or tests_results["Message"] == "password_required"
        ):
            entry.async_start_reauth(hass)
        del hass.data[DOMAIN][entry.data[CONF_MAC]][CONF_ENTITY]
        return False

    _command_worker_count = (
        int(entry.options[CONF_WORKER_COUNT])
        if CONF_WORKER_COUNT in entry.options
        else 1
    )

    device_registry = dr.async_get(hass)

    manufacturer_value = hass.data[DOMAIN][entry.data[CONF_MAC]][CONF_ENTITY].manufacturer
    if isinstance(manufacturer_value, list):
        manufacturer_value = manufacturer_value[0]  # Si es un dict o lista solo da el primer valor, sino el valor.

    sw_version_value = hass.data[DOMAIN][entry.data[CONF_MAC]][CONF_ENTITY].firmware
    if isinstance(sw_version_value, list):
        sw_version_value = sw_version_value[0]  # Si es un dict o lista solo da el primer valor, sino el valor.
    
    
    device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, entry.data[CONF_MAC])},
        identifiers={
            (DOMAIN, hass.data[DOMAIN][entry.data[CONF_MAC]][CONF_ENTITY].unique_id)
        },
        manufacturer=manufacturer_value,
        name=hass.data[DOMAIN][entry.data[CONF_MAC]][CONF_ENTITY].name,
        model=hass.data[DOMAIN][entry.data[CONF_MAC]][CONF_ENTITY].model,
        sw_version=sw_version_value,
    )

    await hass.config_entries.async_forward_entry_setups(
        entry, hass.data[DOMAIN][entry.data[CONF_MAC]][CONF_PLATFORMS].keys()
    )

    hass.data[DOMAIN][entry.data[CONF_MAC]][CONF_ENTITY].listening_worker = (
        hass.loop.create_task(
            hass.data[DOMAIN][entry.data[CONF_MAC]][CONF_ENTITY].listening_loop()
        )
    )
    for i in range(_command_worker_count):
        hass.data[DOMAIN][entry.data[CONF_MAC]][CONF_ENTITY].sending_workers.append(
            hass.loop.create_task(
                hass.data[DOMAIN][entry.data[CONF_MAC]][CONF_ENTITY].sending_loop(i)
            )
        )

    # Keep registry records across upgrades, disabled entities and partial YAML.
    # Removing a configured device is an explicit user action in Home Assistant.

    # Defining the services
    async def handle_sync_time(call):
        gateway = call.data.get(ATTR_GATEWAY, None)
        if gateway is None:
            gateway = list(hass.data[DOMAIN].keys())[0]
        else:
            mac = format_mac(gateway)
            if mac is None:
                LOGGER.error(
                    "Invalid gateway mac `%s`, could not send time synchronisation message.",
                    gateway,
                )
                return False
            else:
                gateway = mac
        timezone = hass.config.as_dict()["time_zone"]
        if gateway in hass.data[DOMAIN]:
            # pytz may load timezone data from disk on its first use.
            command = await hass.async_add_executor_job(
                OWNGatewayCommand.set_datetime_to_now, timezone
            )
            await hass.data[DOMAIN][gateway][CONF_ENTITY].send(
                command
            )
        else:
            LOGGER.error(
                "Gateway `%s` not found, could not send time synchronisation message.",
                gateway,
            )
            return False

    hass.services.async_register(DOMAIN, "sync_time", handle_sync_time)

    async def handle_send_message(call):
        gateway = call.data.get(ATTR_GATEWAY, None)
        message = call.data.get(ATTR_MESSAGE, None)
        if gateway is None:
            gateway = list(hass.data[DOMAIN].keys())[0]
        else:
            mac = format_mac(gateway)
            if mac is None:
                LOGGER.error(
                    "Invalid gateway mac `%s`, could not send message `%s`.",
                    gateway,
                    message,
                )
                return False
            else:
                gateway = mac
        LOGGER.debug("Handling message `%s` to be sent to `%s`", message, gateway)
        if gateway in hass.data[DOMAIN]:
            if message is not None:
                own_message = OWNCommand.parse(message)
                if own_message is not None:
                    if own_message.is_valid:
                        LOGGER.debug(
                            "%s Sending valid OpenWebNet Message: `%s`",
                            hass.data[DOMAIN][gateway][CONF_ENTITY].log_id,
                            own_message,
                        )
                        await hass.data[DOMAIN][gateway][CONF_ENTITY].send(own_message)
                else:
                    LOGGER.error(
                        "Could not parse message `%s`, not sending it.", message
                    )
                    return False
        else:
            LOGGER.error(
                "Gateway `%s` not found, could not send message `%s`.", gateway, message
            )
            return False

    hass.services.async_register(DOMAIN, "send_message", handle_send_message)

    entry.async_on_unload(entry.add_update_listener(async_reload_entry))

    async def async_stop(event):
        await hass.data[DOMAIN][entry.data[CONF_MAC]][CONF_ENTITY].close_listener()

    entry.async_on_unload(hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, async_stop))

    return True


async def async_unload_entry(hass, entry):
    """Unload a config entry."""

    LOGGER.info("Unloading MyHome entry.")

    gateway_data = hass.data[DOMAIN][entry.data[CONF_MAC]]
    if not await hass.config_entries.async_unload_platforms(
        entry, tuple(gateway_data[CONF_PLATFORMS])
    ):
        return False

    await gateway_data[CONF_ENTITY].close_listener()

    del hass.data[DOMAIN][entry.data[CONF_MAC]]

    if not hass.data[DOMAIN]:
        hass.services.async_remove(DOMAIN, "sync_time")
        hass.services.async_remove(DOMAIN, "send_message")

    return True


async def async_reload_entry(hass: HomeAssistant, entry: ConfigEntry):
    """Apply data and options changes after they have been saved."""
    await hass.config_entries.async_reload(entry.entry_id)
