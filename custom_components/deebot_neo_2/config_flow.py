"""Config flow for the DEEBOT NEO 2 integration."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict
import logging
from typing import Any

from aiohttp import ClientError
from deebot_client.authentication import Authenticator
from deebot_client.exceptions import (
    AuthenticationError,
    DeviceVerificationRequiredError,
    InvalidAuthenticationError,
    InvalidVerificationCodeError,
)
from deebot_client.models import ApiDeviceInfo
import probatio

from homeassistant.config_entries import SOURCE_REAUTH, ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_COUNTRY, CONF_DEVICE_ID, CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import callback
from homeassistant.helpers import selector

from .const import (
    CONF_ACCOUNT_CREDENTIALS,
    CONF_DEVICE_DID,
    CONF_DEVICE_NAME,
    CONF_DEVICE_RESOURCE,
    CONF_VERIFICATION_CODE,
    DOMAIN,
)
from .controller import create_authenticator, generate_client_device_id, get_supported_api_devices

_LOGGER = logging.getLogger(__name__)


class _FlowError(Exception):
    """Error shown on the current form as errors["base"]."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _device_label(info: Mapping[str, Any]) -> str:
    return str(info.get("nick") or info.get("deviceName") or info.get("name") or info["did"])


class DeebotNeo2ConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for DEEBOT NEO 2."""

    VERSION = 1

    def __init__(self) -> None:
        self._input: dict[str, Any] = {}
        self._devices: list[ApiDeviceInfo] = []
        self._authenticator: Authenticator | None = None

    async def _async_teardown_authenticator(self) -> None:
        """Tear down the authenticator to cancel its token refresh timer."""
        if self._authenticator is not None:
            await self._authenticator.teardown()
            self._authenticator = None

    @callback
    def async_remove(self) -> None:
        """Tear down the authenticator when the flow is abandoned."""
        super().async_remove()
        if self._authenticator is not None:
            self.hass.async_create_background_task(
                self._async_teardown_authenticator(),
                name="deebot_neo_2_config_flow_authenticator_teardown",
            )

    async def _async_login(self) -> ConfigFlowResult:
        """Log in with self._input and continue to the next step."""
        await self._async_teardown_authenticator()
        # Keep one client ID per flow, so a verified ID is reused on retry.
        self._input.setdefault(CONF_DEVICE_ID, generate_client_device_id())
        self._authenticator = create_authenticator(self.hass, self._input)
        try:
            await self._authenticator.authenticate()
        except DeviceVerificationRequiredError:
            return await self._async_request_verification_code()
        except InvalidAuthenticationError:
            raise _FlowError("invalid_auth")
        except ClientError:
            _LOGGER.debug("Cannot connect to Ecovacs", exc_info=True)
            raise _FlowError("cannot_connect")
        except Exception:  # noqa: BLE001
            _LOGGER.exception("Unexpected exception during Ecovacs login")
            raise _FlowError("unknown")
        return await self._async_discover()

    async def _async_request_verification_code(self) -> ConfigFlowResult:
        assert self._authenticator is not None
        try:
            await self._authenticator.request_device_verification_code()
        except ClientError:
            _LOGGER.debug("Cannot request Ecovacs verification code", exc_info=True)
            raise _FlowError("cannot_connect")
        except AuthenticationError:
            # Ecovacs answers 0003 "Parameter error" unless the username is
            # the account's email address; an Ecovacs ID can log in but not
            # receive a verification email.
            _LOGGER.warning(
                "Ecovacs rejected the verification email request", exc_info=True
            )
            raise _FlowError("verification_email_failed")
        except Exception:  # noqa: BLE001
            _LOGGER.exception("Unexpected exception requesting verification code")
            raise _FlowError("unknown")
        return await self.async_step_device_verification()

    async def _async_discover(self) -> ConfigFlowResult:
        """Find q287s6 vacuums after a successful login."""
        assert self._authenticator is not None
        if account := self._authenticator.account_credentials:
            self._input[CONF_ACCOUNT_CREDENTIALS] = asdict(account)

        if self.source == SOURCE_REAUTH:
            await self._async_teardown_authenticator()
            return self.async_update_reload_and_abort(
                self._get_reauth_entry(), data_updates=self._input
            )

        try:
            self._devices = await get_supported_api_devices(self._authenticator)
        except Exception:  # noqa: BLE001
            _LOGGER.exception("Unexpected exception during Ecovacs device discovery")
            raise _FlowError("cannot_connect")
        finally:
            await self._async_teardown_authenticator()

        if not self._devices:
            raise _FlowError("no_supported_vacuums")
        if len(self._devices) == 1:
            return await self._async_create_entry(self._devices[0])
        return await self.async_step_select_device()

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle Ecovacs account details."""
        errors: dict[str, str] = {}

        if user_input is not None:
            user_input[CONF_USERNAME] = user_input[CONF_USERNAME].strip()
            self._input = {**self._input, **user_input}
            try:
                return await self._async_login()
            except _FlowError as err:
                errors["base"] = err.code

        defaults = dict(user_input or {CONF_COUNTRY: self.hass.config.country})
        if errors:
            defaults.pop(CONF_PASSWORD, None)
        schema = probatio.Schema(
            {
                probatio.Required(CONF_USERNAME): selector.TextSelector(
                    selector.TextSelectorConfig(type=selector.TextSelectorType.TEXT)
                ),
                probatio.Required(probatio.Secret(CONF_PASSWORD)): selector.TextSelector(
                    selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)
                ),
                probatio.Required(CONF_COUNTRY): selector.CountrySelector(),
            }
        )
        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(schema, defaults),
            errors=errors,
        )

    async def async_step_device_verification(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Verify this client with the code Ecovacs emailed to the account."""
        errors: dict[str, str] = {}

        if user_input is not None and self._authenticator is not None:
            try:
                await self._authenticator.verify_device(user_input[CONF_VERIFICATION_CODE])
            except InvalidVerificationCodeError:
                errors["base"] = "invalid_verification_code"
            except ClientError:
                _LOGGER.debug("Cannot verify Ecovacs device", exc_info=True)
                errors["base"] = "cannot_connect"
            except Exception:  # noqa: BLE001
                _LOGGER.exception("Unexpected exception verifying Ecovacs device")
                errors["base"] = "unknown"
            else:
                try:
                    return await self._async_discover()
                except _FlowError as err:
                    errors["base"] = err.code

        return self.async_show_form(
            step_id="device_verification",
            data_schema=probatio.Schema(
                {
                    probatio.Required(CONF_VERIFICATION_CODE): selector.TextSelector(
                        selector.TextSelectorConfig(type=selector.TextSelectorType.TEXT)
                    )
                }
            ),
            description_placeholders={"username": self._input[CONF_USERNAME]},
            errors=errors,
        )

    async def async_step_select_device(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Let the user choose a q287s6 vacuum."""
        if user_input is not None:
            selected = next(
                device for device in self._devices if device["did"] == user_input[CONF_DEVICE_DID]
            )
            return await self._async_create_entry(selected)

        return self.async_show_form(
            step_id="select_device",
            data_schema=probatio.Schema(
                {
                    probatio.Required(CONF_DEVICE_DID): selector.SelectSelector(
                        selector.SelectSelectorConfig(
                            options=[
                                selector.SelectOptionDict(
                                    value=device["did"], label=_device_label(device)
                                )
                                for device in self._devices
                            ],
                            mode=selector.SelectSelectorMode.DROPDOWN,
                        )
                    )
                }
            ),
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Start reauth when Ecovacs rejects the stored login."""
        self._input = dict(entry_data)
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Confirm the password and, if needed, verify the client again."""
        errors: dict[str, str] = {}

        if user_input is not None:
            self._input.pop(CONF_ACCOUNT_CREDENTIALS, None)
            self._input[CONF_PASSWORD] = user_input[CONF_PASSWORD]
            try:
                return await self._async_login()
            except _FlowError as err:
                errors["base"] = err.code

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=probatio.Schema(
                {
                    probatio.Required(probatio.Secret(CONF_PASSWORD)): selector.TextSelector(
                        selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)
                    )
                }
            ),
            description_placeholders={"username": self._input[CONF_USERNAME]},
            errors=errors,
        )

    async def _async_create_entry(self, device: ApiDeviceInfo) -> ConfigFlowResult:
        await self.async_set_unique_id(device["did"])
        self._abort_if_unique_id_configured()
        data = dict(self._input)
        data[CONF_DEVICE_DID] = device["did"]
        data[CONF_DEVICE_RESOURCE] = device.get("resource")
        data[CONF_DEVICE_NAME] = _device_label(device)
        return self.async_create_entry(title=_device_label(device), data=data)
