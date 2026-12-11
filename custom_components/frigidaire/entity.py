"""Base class shared by every Frigidaire entity."""

from __future__ import annotations

import time
from collections.abc import Awaitable, Callable, Iterable
from typing import TypedDict, Unpack

from homeassistant.components.climate.const import HVACMode
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from frigidaire import Appliance, AsyncFrigidaire, AuthenticationError, CommandRejectedError, FrigidaireException

from .const import DOMAIN
from .coordinator import FrigidaireCoordinator

OPTIMISTIC_WINDOW = 5  # seconds


def suggest_area(hass: HomeAssistant, nickname: str) -> str | None:
    """The longest area name that appears in the appliance nickname, or None."""
    nickname_lower = nickname.lower()
    areas = (area.name for area in ar.async_get(hass).areas.values() if area.name.lower() in nickname_lower)
    return max(areas, key=len, default=None)


def async_add_appliance_entities(
    coordinator: FrigidaireCoordinator,
    async_add_entities: AddEntitiesCallback,
    build: Callable[[Appliance], Iterable[Entity]],
) -> None:
    """Create a platform's entities for every appliance now, and for any that joins the account later.

    Each appliance is offered to ``build`` once, when first seen, so an appliance that drops off
    the account and returns keeps its existing entities. Removing its device forgets it (see
    ``FrigidaireCoordinator.async_forget_appliance``), so it gets new entities if it comes back.
    """
    known = coordinator.async_track_known_appliances()

    @callback
    def add_new() -> None:
        entities: list[Entity] = []
        for appliance_id, appliance in (coordinator.data or {}).items():
            if appliance_id in known:
                continue
            known.add(appliance_id)
            entities.extend(build(appliance))
        if entities:
            async_add_entities(entities)

    add_new()
    assert coordinator.config_entry is not None
    coordinator.config_entry.async_on_unload(coordinator.async_add_listener(add_new))


class OptimisticValues(TypedDict, total=False):
    """The commanded values an entity can hold while the cloud catches up."""

    temperature: float
    hvac_mode: HVACMode
    fan_mode: str
    swing_mode: str
    preset_mode: str
    value: float


class Optimistic:
    """Holds commanded values for a few seconds so the UI does not snap back before the cloud catches up."""

    def __init__(self) -> None:
        self._values: OptimisticValues = {}
        self._until = 0.0

    def hold(self, values: OptimisticValues) -> None:
        self._values.update(values)
        self._until = time.monotonic() + OPTIMISTIC_WINDOW

    @property
    def values(self) -> OptimisticValues:
        """The values held now; empty once the window has passed."""
        return self._values if time.monotonic() < self._until else {}

    def expire(self) -> None:
        if time.monotonic() >= self._until:
            self._values = {}


class FrigidaireEntity(CoordinatorEntity[FrigidaireCoordinator]):
    """An entity for one appliance, reading its latest snapshot from the coordinator.

    Names follow the device: ``translation_key`` names the entity in ``translations/en.json``'s
    ``entity`` section, and Home Assistant puts the device name in front of it. Without one, the
    entity is the appliance's main entity and takes the device name alone.
    """

    _attr_has_entity_name = True
    _available_when_disconnected = False

    def __init__(
        self,
        coordinator: FrigidaireCoordinator,
        appliance: Appliance,
        *,
        unique_id: str,
        translation_key: str | None = None,
    ) -> None:
        super().__init__(coordinator)
        self.appliance_id = appliance.appliance_id
        self._appliance = appliance
        self._attr_unique_id = unique_id
        self._optimistic = Optimistic()
        if translation_key is None:
            self._attr_name = None
        else:
            self._attr_translation_key = translation_key
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, appliance.appliance_id)},
            name=appliance.nickname,
            manufacturer="Frigidaire",
            model=appliance.appliance_type,
            suggested_area=suggest_area(coordinator.hass, appliance.nickname),
        )

    @property
    def appliance(self) -> Appliance:
        """The latest snapshot, or the last one seen if the appliance has left the account."""
        current = (self.coordinator.data or {}).get(self.appliance_id)
        if current is not None:
            self._appliance = current
        return self._appliance

    @property
    def client(self) -> AsyncFrigidaire:
        return self.coordinator.client

    @property
    def available(self) -> bool:
        if not super().available or self.appliance_id not in (self.coordinator.data or {}):
            return False
        # The cloud keeps serving a disconnected appliance's last values, which are stale by
        # then. Its Connectivity sensor stays available to say so.
        return self._available_when_disconnected or self.appliance.is_connected is not False

    async def async_command(
        self,
        command: Awaitable[None],
        *,
        rejected: str = "command_rejected",
        **optimistic: Unpack[OptimisticValues],
    ) -> None:
        """Send one library command, then hold ``optimistic`` values and refresh this appliance.

        Every setter goes through here. A failed command raises before anything is held, so the
        UI never shows a value the appliance did not accept. An appliance refusing the command in
        its current state raises a translated error the user sees; ``rejected`` names its message
        in ``translations/en.json``'s ``exceptions``. The appliance is still refreshed then, since
        the earlier steps of a sequence (such as the mode change before a humidity target) may
        have been applied. A command that does not reach the appliance raises a translated
        ``HomeAssistantError``; rejected credentials also start reauth.
        """
        try:
            await command
        except CommandRejectedError as err:
            await self.coordinator.async_refresh_appliance(self.appliance)
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key=rejected,
                translation_placeholders={"device_name": self.appliance.nickname},
            ) from err
        except AuthenticationError as err:
            self.coordinator.async_start_reauth()
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="command_auth_failed",
                translation_placeholders={"device_name": self.appliance.nickname},
            ) from err
        except FrigidaireException as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="command_failed",
                translation_placeholders={"device_name": self.appliance.nickname, "error": str(err)},
            ) from err
        if optimistic:
            self._optimistic.hold(optimistic)
        if optimistic and self.hass is not None:
            self.async_write_ha_state()
        await self.coordinator.async_refresh_appliance(self.appliance)

    async def async_update(self) -> None:
        """Fetch now, for the update_entity service."""
        if self.enabled:
            await self.coordinator.async_refresh()

    @callback
    def _handle_coordinator_update(self) -> None:
        self._optimistic.expire()
        super()._handle_coordinator_update()
