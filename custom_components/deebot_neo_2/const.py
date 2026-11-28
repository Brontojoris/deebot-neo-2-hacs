"""Constants for the DEEBOT NEO 2 integration."""

from __future__ import annotations

from homeassistant.const import Platform

DOMAIN = "deebot_neo_2"
NAME = "DEEBOT NEO 2"
VERSION = "0.3.0"

SUPPORTED_DEVICE_CLASSES = frozenset({"q287s6"})
SUPPORTED_MODELS = {"DEEBOT NEO 2.0", "DEEBOT NEO 2.0 PLUS"}

CONF_DEVICE_DID = "device_did"
CONF_DEVICE_NAME = "device_name"
CONF_DEVICE_RESOURCE = "device_resource"
CONF_ACCOUNT_CREDENTIALS = "account_credentials"
CONF_VERIFICATION_CODE = "verification_code"
CONF_ECOVACS_ENTRY_ID = "ecovacs_entry_id"

ECOVACS_DOMAIN = "ecovacs"

PLATFORMS: tuple[Platform, ...] = (
    Platform.VACUUM,
    Platform.SENSOR,
    Platform.BUTTON,
)

SUCTION_OPTIONS = ["quiet mode", "standard", "strong", "max"]
