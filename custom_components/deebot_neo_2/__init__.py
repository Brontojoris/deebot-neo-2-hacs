"""DEEBOT NEO 2 custom integration."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_DEVICE_ID
from homeassistant.core import HomeAssistant

from .const import PLATFORMS
from .controller import Neo2Controller, generate_client_device_id

__all__ = ["Neo2Controller"]


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Set up DEEBOT NEO 2 from a config entry."""
    if CONF_DEVICE_ID not in entry.data:
        # Entries from 0.1.x had no stable client ID; a new one may need
        # email verification, which surfaces as a reauth flow.
        hass.config_entries.async_update_entry(
            entry, data={**entry.data, CONF_DEVICE_ID: generate_client_device_id()}
        )

    controller = Neo2Controller(hass, entry)
    # Also runs when setup fails, so a partial connection is closed.
    entry.async_on_unload(controller.teardown)
    await controller.initialize()
    entry.runtime_data = controller
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Unload a config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)
