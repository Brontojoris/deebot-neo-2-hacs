"""Standalone deebot_client controller for q287s6 devices."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import asdict
from functools import partial
import logging
import random
import string
from typing import Any

from deebot_client.api_client import ApiClient
from deebot_client.authentication import Authenticator, create_rest_config
from deebot_client.device import Device
from deebot_client.exceptions import (
    DeebotError,
    DeviceVerificationRequiredError,
    InvalidAuthenticationError,
)
from deebot_client.models import AccountCredentials, ApiDeviceInfo, DeviceInfo
from deebot_client.mqtt_client import MqttClient, create_mqtt_config
from deebot_client.util import md5

from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import CONF_COUNTRY, CONF_DEVICE_ID, CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    ConfigEntryError,
    ConfigEntryNotReady,
)
from homeassistant.helpers import aiohttp_client

from . import q287s6_profile
from .const import (
    CONF_ACCOUNT_CREDENTIALS,
    CONF_DEVICE_DID,
    CONF_ECOVACS_ENTRY_ID,
    ECOVACS_DOMAIN,
    SUPPORTED_DEVICE_CLASSES,
)

_LOGGER = logging.getLogger(__name__)


def generate_client_device_id() -> str:
    """Return a random Ecovacs client device ID."""
    return "".join(random.choice(string.ascii_uppercase + string.digits) for _ in range(8))


def create_authenticator(hass: HomeAssistant, config: Mapping[str, Any]) -> Authenticator:
    """Create an Ecovacs authenticator from config entry or flow data."""
    return Authenticator(
        create_rest_config(
            aiohttp_client.async_get_clientsession(hass),
            device_id=config[CONF_DEVICE_ID],
            alpha_2_country=config[CONF_COUNTRY],
        ),
        config[CONF_USERNAME],
        md5(config[CONF_PASSWORD]),
        # Renewing with stored account credentials avoids the password login,
        # which can keep asking for email device verification.
        account_credentials=(
            AccountCredentials(**account)
            if (account := config.get(CONF_ACCOUNT_CREDENTIALS))
            else None
        ),
    )


def get_ecovacs_session(
    hass: HomeAssistant, entry_id: str
) -> tuple[Authenticator, Callable[[], Awaitable[MqttClient]]]:
    """Return the login and MQTT client getter of a loaded Ecovacs entry.

    Ecovacs refuses to email device verification codes to new clients
    (error 0003), so an already verified Ecovacs integration login is reused.
    This reads private attributes of the core EcovacsController.
    """
    entry = hass.config_entries.async_get_entry(entry_id)
    if entry is None or entry.domain != ECOVACS_DOMAIN:
        raise ConfigEntryError("The Ecovacs integration entry was removed")
    if entry.state is not ConfigEntryState.LOADED:
        raise ConfigEntryNotReady("The Ecovacs integration is not loaded")
    core = entry.runtime_data
    authenticator = getattr(core, "_authenticator", None)
    get_mqtt_client = getattr(core, "_get_mqtt_client", None)
    if not isinstance(authenticator, Authenticator) or get_mqtt_client is None:
        raise ConfigEntryError(
            "This Home Assistant version's Ecovacs integration cannot be shared"
        )
    return authenticator, get_mqtt_client


def is_supported_device(info: ApiDeviceInfo) -> bool:
    """Return True if the API device info is a supported NEO 2 vacuum."""
    return info.get("class") in SUPPORTED_DEVICE_CLASSES


async def get_supported_api_devices(authenticator: Authenticator) -> list[ApiDeviceInfo]:
    """Return the supported vacuums on the account."""
    devices = await ApiClient(authenticator).get_devices()
    # q287s6 is unknown to deebot_client, so it is listed as not supported.
    discovered = [device.api for device in devices.mqtt] + devices.not_supported
    for info in discovered:
        _LOGGER.debug(
            "Ecovacs discovery saw device class=%s deviceName=%s",
            info.get("class"),
            info.get("deviceName"),
        )
    return [info for info in discovered if is_supported_device(info)]


class Neo2Controller:
    """Connect the selected q287s6 vacuum through deebot_client."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self._hass = hass
        self._entry = entry
        config = entry.data
        self._devices: list[Device] = []
        self._authenticator: Authenticator | None = None
        self._get_shared_mqtt_client: Callable[[], Awaitable[MqttClient]] | None = None
        self._unsubscribe_account_credentials: Callable[[], None] | None = None
        self._mqtt_client: MqttClient | None = None
        if CONF_ECOVACS_ENTRY_ID in config:
            # The Ecovacs entry owns the login and MQTT connection.
            return
        self._authenticator = create_authenticator(hass, config)
        self._unsubscribe_account_credentials = (
            self._authenticator.subscribe_account_credentials(
                self._async_store_account_credentials
            )
        )
        self._mqtt_config_fn = partial(
            create_mqtt_config,
            device_id=config[CONF_DEVICE_ID],
            country=config[CONF_COUNTRY],
        )

    @property
    def devices(self) -> list[Device]:
        """Return devices."""
        return self._devices

    async def initialize(self) -> None:
        """Log in, then connect the selected q287s6 vacuum."""
        selected_did = self._entry.data.get(CONF_DEVICE_DID)
        if ecovacs_entry_id := self._entry.data.get(CONF_ECOVACS_ENTRY_ID):
            authenticator, self._get_shared_mqtt_client = get_ecovacs_session(
                self._hass, ecovacs_entry_id
            )
        else:
            assert self._authenticator is not None
            authenticator = self._authenticator
        try:
            api_devices = [
                info
                for info in await get_supported_api_devices(authenticator)
                if selected_did is None or info["did"] == selected_did
            ]
            if not api_devices:
                raise ConfigEntryNotReady("No selected q287s6 device found")

            if self._get_shared_mqtt_client is not None:
                mqtt = await self._get_shared_mqtt_client()
            else:
                config = await self._hass.async_add_executor_job(self._mqtt_config_fn)
                mqtt = MqttClient(config, authenticator)
                await mqtt.verify_config()
                self._mqtt_client = mqtt

            static_info = q287s6_profile.get_device_info()
            for info in api_devices:
                device = Device(DeviceInfo(info, static_info), authenticator)
                await device.initialize(mqtt)
                self._devices.append(device)
        except (DeviceVerificationRequiredError, InvalidAuthenticationError) as ex:
            if self._get_shared_mqtt_client is not None:
                # The Ecovacs entry starts its own reauth for a shared login.
                raise ConfigEntryNotReady(f"Ecovacs login failed: {ex}") from ex
            if isinstance(ex, DeviceVerificationRequiredError):
                raise ConfigEntryAuthFailed("Ecovacs device verification required") from ex
            raise ConfigEntryAuthFailed("Invalid Ecovacs authentication") from ex
        except DeebotError as ex:
            raise ConfigEntryNotReady(f"Error setting up Ecovacs: {ex}") from ex

        _LOGGER.debug("Initialized %s q287s6 device(s)", len(self._devices))

    async def _async_store_account_credentials(self, account: AccountCredentials) -> None:
        """Persist renewed account credentials in the config entry."""
        self._hass.config_entries.async_update_entry(
            self._entry,
            data={**self._entry.data, CONF_ACCOUNT_CREDENTIALS: asdict(account)},
        )

    async def teardown(self) -> None:
        """Disconnect devices, and MQTT and authenticator unless shared."""
        if self._unsubscribe_account_credentials is not None:
            self._unsubscribe_account_credentials()
        for device in self._devices:
            await device.teardown()
        if self._mqtt_client is not None:
            await self._mqtt_client.disconnect()
        if self._authenticator is not None:
            await self._authenticator.teardown()
