"""Switch entities for opt-in on/off settings."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from homeassistant.components.switch import SwitchDeviceClass, SwitchEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from frigidaire import Appliance, AsyncFrigidaire

from .coordinator import FrigidaireConfigEntry, FrigidaireCoordinator
from .entity import FrigidaireEntity, async_add_appliance_entities

PARALLEL_UPDATES = 0  # see humidifier.py


@dataclass(frozen=True, kw_only=True)
class SwitchDescription:
    key: str  # must match a SWITCH_OPTIONS key in const.py; also the translation key of its name and icon
    is_on: Callable[[Appliance], bool | None]
    set: Callable[[AsyncFrigidaire, Appliance, bool], Awaitable[None]]
    device_class: SwitchDeviceClass | None = None


SWITCH_DESCRIPTIONS = (
    SwitchDescription(
        key="clean_air_mode",
        is_on=lambda appliance: appliance.clean_air_mode,
        set=lambda client, appliance, on: client.set_clean_air_mode(appliance, on),
    ),
    SwitchDescription(
        key="display_light",
        is_on=lambda appliance: appliance.display_light,
        set=lambda client, appliance, on: client.set_display_light(appliance, on),
    ),
    SwitchDescription(
        key="ui_lock",
        is_on=lambda appliance: appliance.ui_locked,
        set=lambda client, appliance, on: client.set_ui_lock(appliance, on),
        device_class=SwitchDeviceClass.SWITCH,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant, entry: FrigidaireConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    """Create the switches enabled per device in the entry options."""
    async_add_appliance_entities(
        entry.runtime_data,
        async_add_entities,
        lambda appliance: [
            FrigidaireSwitch(entry.runtime_data, appliance, description)
            for description in SWITCH_DESCRIPTIONS
            if entry.options.get(appliance.appliance_id, {}).get(description.key, False)
        ],
    )


class FrigidaireSwitch(FrigidaireEntity, SwitchEntity):
    """A switch for a single on/off setting."""

    def __init__(self, coordinator: FrigidaireCoordinator, appliance: Appliance, description: SwitchDescription):
        super().__init__(
            coordinator,
            appliance,
            unique_id=f"{appliance.appliance_id}_{description.key}",
            translation_key=description.key,
        )
        self._description = description
        self._attr_device_class = description.device_class

    @property
    def is_on(self) -> bool | None:
        return self._description.is_on(self.appliance)

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self.async_command(self._description.set(self.client, self.appliance, True))

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.async_command(self._description.set(self.client, self.appliance, False))
