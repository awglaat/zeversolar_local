"""integrates a Zeversolar inverter to Home Assistant using its local API."""
from __future__ import annotations

from datetime import timedelta
import logging

from typing import cast
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.typing import ConfigType

from .const import (
    CONF_SERIAL_NO,
    DOMAIN,
    ENTRY_COORDINATOR,
    ENTRY_DEVICE_INFO,
    OPT_DATA_INTERVAL,
    OPT_DATA_INTERVAL_VALUE,
    PLATFORMS,
    STARTUP_MESSAGE,
)
from .coordinator import ZeversolarApiCoordinator
from .zever_local import ZeverSolarApiClient

_LOGGER = logging.getLogger(__name__)
ATTR_CONFIG_ENTRY_ID = "config_entry_id"
ATTR_LIMITED = "limited"
SERVICE_SET_EXPORT_LIMIT = "set_export_limit"

async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up this integration using UI."""
    if hass.data.get(DOMAIN) is None:
        hass.data.setdefault(DOMAIN, {})
        _LOGGER.info(STARTUP_MESSAGE)

    # Set up Zeversolar Inverter local from a config entry.
    host = entry.data.get(CONF_HOST)
    # zever_id = entry.data.get(CONF_SERIAL_NO)

    data_interval = entry.options.get(OPT_DATA_INTERVAL, OPT_DATA_INTERVAL_VALUE)

    try:
        client = ZeverSolarApiClient(host)
        await client.inverter.async_connect()
        coordinator = ZeversolarApiCoordinator(hass, client=client)
        coordinator.update_interval = timedelta(seconds=data_interval)
        coordinator.logger = _LOGGER

        # Fetch initial data so we have data when entities subscribe
        await coordinator.async_config_entry_first_refresh()

        if not coordinator.last_update_success:
            raise ConfigEntryNotReady

    except Exception as err:
        raise ConfigEntryNotReady from err

    serial_number = entry.data[CONF_SERIAL_NO]

    inverter_data = await coordinator.client.async_get_data()
    hardware_version = inverter_data.hardware_version
    software_version = inverter_data.software_version

    device_info = DeviceInfo(
        configuration_url=f"http://{host}",
        # default_manufacturer: str
        # default_model: str
        # default_name: str
        # entry_type: DeviceEntryType | None
        identifiers={(DOMAIN, serial_number)},
        manufacturer="Zeversolar",
        # model: str | None
        name=f"Zeversolar inverter '{serial_number}'",
        # suggested_area: str | None
        sw_version=software_version,
        hw_version=hardware_version,
        # via_device: tuple[str, str]
    )

    # Store the deviceinfo and coordinator object for the platforms to access
    hass.data[DOMAIN][entry.entry_id] = {
        ENTRY_COORDINATOR: coordinator,
        ENTRY_DEVICE_INFO: device_info,
    }

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    # Wait to install the reload listener until everything was successfully initialized
    entry.async_on_unload(entry.add_update_listener(async_options_update_listener))

    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Handle removal of an entry."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)

    if unload_ok:
        hass.data[DOMAIN].pop(entry.entry_id)

    return unload_ok


async def async_options_update_listener(hass: HomeAssistant, config_entry: ConfigEntry) -> None:
    """Handle options update."""
    await hass.config_entries.async_reload(config_entry.entry_id)

    @callback
    async def async_handle_set_export_limit(call: ServiceCall) -> None:
        """Handle service: set_export_limit."""
        entry_id = call.data[ATTR_CONFIG_ENTRY_ID]
        limited = bool(call.data[ATTR_LIMITED])

        entry: ConfigEntry | None = hass.config_entries.async_get_entry(entry_id)

        if entry is None:
            raise ServiceValidationError(f"Config entry {entry_id} not found")

        if entry.domain != DOMAIN:
            raise ServiceValidationError("Config entry does not belong to zeversolar_local")

        if entry.state is not ConfigEntryState.LOADED:
            raise ServiceValidationError("Config entry is not loaded")

        host = entry.data.get("host")
        if not host:
            raise ServiceValidationError("No host stored in config entry")

        await _async_set_export_limit(hass, host, limited)

    hass.services.async_register(
        DOMAIN,
        SERVICE_SET_EXPORT_LIMIT,
        async_handle_set_export_limit,
    )

    return True

async def _async_set_export_limit(
    hass: HomeAssistant,
    host: str,
    limited: bool,
) -> None:
    """Enable or disable export limiting via local API."""
    # Basis-payload (zoals je trace):
    # ac_sys=6300&ac_mode=1&ac_value1=100&ac_value2=X&em_ml=0&ac_value3=60&drm_sp=16.67
    # Aanpassing: enlim=on bij beperking, enlim=off bij vrije levering.

    if limited:
        # Beperking actief → 0% leveren
        ac_value1 = "0"
        enlim = "on"
    else:
        # Geen beperking → vrije levering (100% of wat de omvormer zelf wil)
        ac_value1 = "100"
        enlim = "off"

    payload = {
        "ac_mode": "1",
        "ac_value1": ac_value1,
        "ac_value2": "0",
        "em_ml": "0",
        "ac_value3": "60",
        "drm_sp": "16.67",
        "enlim": enlim,
    }

    url = f"http://{host}/pwrlim.cgi"
    session = async_get_clientsession(hass)

    try:
        async with session.post(url, data=payload) as resp:
            if resp.status != 200:
                text = await resp.text()
                raise ServiceValidationError(
                    f"Failed to set export limit: HTTP {resp.status} - {text}"
                )
    except ClientError as err:
        raise ServiceValidationError(f"HTTP error while setting export limit: {err}") from err
