"""DEEBOT NEO 2 custom integration."""

from __future__ import annotations

from homeassistant.config_entries import (
    SIGNAL_CONFIG_ENTRY_CHANGED,
    ConfigEntry,
    ConfigEntryChange,
    ConfigEntryState,
)
from homeassistant.const import CONF_DEVICE_ID
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect

from .const import CONF_ECOVACS_ENTRY_ID, PLATFORMS
from .controller import Neo2Controller, generate_client_device_id

__all__ = ["Neo2Controller"]


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Set up DEEBOT NEO 2 from a config entry."""
    if ecovacs_entry_id := entry.data.get(CONF_ECOVACS_ENTRY_ID):

        @callback
        def _async_ecovacs_entry_changed(
            change: ConfigEntryChange, changed: ConfigEntry
        ) -> None:
            # The shared login and MQTT connection close when the Ecovacs
            # entry unloads; reload so setup waits for it to be loaded again.
            if changed.entry_id == ecovacs_entry_id and (
                change is ConfigEntryChange.REMOVED
                or changed.state is not ConfigEntryState.LOADED
            ):
                hass.config_entries.async_schedule_reload(entry.entry_id)

        entry.async_on_unload(
            async_dispatcher_connect(
                hass, SIGNAL_CONFIG_ENTRY_CHANGED, _async_ecovacs_entry_changed
            )
        )
    elif CONF_DEVICE_ID not in entry.data:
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
