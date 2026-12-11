"""The frigidaire integration."""

from __future__ import annotations

import logging

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryError, ConfigEntryNotReady
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.typing import ConfigType

import frigidaire

from .auth import METHODS
from .const import DOMAIN, PLATFORMS
from .coordinator import FrigidaireConfigEntry, FrigidaireCoordinator, translated_error
from .services import async_setup_services

_LOGGER = logging.getLogger(__name__)

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

# Entries from before minor version 2 carry no auth_method; they all signed in with a password.
LEGACY_AUTH_METHOD = "password"


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register the integration's actions, which exist whether or not an entry is loaded."""
    async_setup_services(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: FrigidaireConfigEntry) -> bool:
    """Set up frigidaire from a config entry."""
    method = entry.data.get("auth_method")
    if not isinstance(method, str) or (module := METHODS.get(method)) is None:
        raise ConfigEntryError(
            translation_domain=DOMAIN,
            translation_key="auth_method_unavailable",
            translation_placeholders={"method": repr(method)},
        )

    client: frigidaire.AsyncFrigidaire | None = None
    try:
        client = frigidaire.AsyncFrigidaire(module.create_backend(hass, entry))
        await client.connect()
    except frigidaire.AuthenticationError as err:
        if client is not None:
            await client.close()
        raise ConfigEntryAuthFailed(
            translation_domain=DOMAIN, translation_key="auth_failed", translation_placeholders={"error": str(err)}
        ) from err
    except frigidaire.FrigidaireException as err:
        if client is not None:
            await client.close()
        raise translated_error(ConfigEntryNotReady, err, module.RATE_LIMIT_ERRORS) from err

    coordinator = FrigidaireCoordinator(hass, entry, client, module)
    try:
        # A failed first fetch raises ConfigEntryNotReady carrying the coordinator's translated message.
        await coordinator.async_config_entry_first_refresh()
    except Exception:
        await client.close()
        raise
    entry.runtime_data = coordinator
    entry.async_on_unload(client.close)
    if client.supports_live_updates:
        coordinator.async_start_live_updates()

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: FrigidaireConfigEntry) -> bool:
    """Unload a config entry."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_config_entry_device(
    hass: HomeAssistant, entry: FrigidaireConfigEntry, device_entry: dr.DeviceEntry
) -> bool:
    """Let the user delete an appliance's device once it is no longer on the account.

    Devices are never removed automatically: a fetch can skip an appliance the backend could not
    read this time, and it comes back on a later one. An appliance in the latest fetch keeps its
    device; one that returns after its device was deleted gets new entities.
    """
    appliance_ids = {identifier for domain, identifier in device_entry.identifiers if domain == DOMAIN}
    if (coordinator := getattr(entry, "runtime_data", None)) is None:
        # Not loaded, so there is no fetch to check against; a device still on the account is
        # created again the next time the entry loads.
        return True
    if appliance_ids & set(coordinator.data or {}):
        return False
    for appliance_id in appliance_ids:
        coordinator.async_forget_appliance(appliance_id)
    return True


async def async_migrate_entry(hass: HomeAssistant, entry: FrigidaireConfigEntry) -> bool:
    """Bring an entry's data up to the current version.

    Minor version 2 records the sign-in method. Entities, options, the unique id and session
    files are untouched.
    """
    if entry.version > 1:
        return False
    if entry.minor_version < 2:
        hass.config_entries.async_update_entry(
            entry, data={**entry.data, "auth_method": LEGACY_AUTH_METHOD}, minor_version=2
        )
        _LOGGER.debug("Migrated entry %s to minor version 2", entry.entry_id)
    return True


async def async_remove_entry(hass: HomeAssistant, entry: FrigidaireConfigEntry) -> None:
    """Clean up what the entry's sign-in method left behind, such as a session file."""
    if (module := METHODS.get(entry.data.get("auth_method", LEGACY_AUTH_METHOD))) is not None:
        await module.async_remove(hass, entry)
