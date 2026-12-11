"""Binary sensor entities for frigidaire integration."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from frigidaire import Appliance, Destination, Detail

from .const import CONF_BUCKET_STATUS_SENSOR, CONF_CHECK_FILTER_SENSOR, CONF_COMPRESSOR_ESTIMATE
from .coordinator import FrigidaireConfigEntry, FrigidaireCoordinator
from .entity import FrigidaireEntity, async_add_appliance_entities

PARALLEL_UPDATES = 0  # read-only; the coordinator fetches for every entity


@dataclass(frozen=True, kw_only=True)
class BinarySensorDescription:
    """A binary sensor derived from the appliance snapshot (and, for the estimate, the coordinator).

    Sensors without an ``option`` are created only when the appliance reports the value.
    Opt-in sensors are created when their option is on and show unknown while the value is
    missing, so models that never report it show that rather than a misleading "off".
    """

    key: str  # also the translation key of its name, states and icon
    is_on: Callable[[FrigidaireCoordinator, Appliance], bool | None]
    device_class: BinarySensorDeviceClass | None = None
    entity_category: EntityCategory | None = EntityCategory.DIAGNOSTIC
    attributes_fn: Callable[[Appliance], Mapping[str, Any] | None] | None = None
    destination: Destination | None = None
    option: str | None = None


def _filter_state(appliance: Appliance) -> Mapping[str, Any] | None:
    raw = appliance.get(Detail.FILTER_STATE)
    return None if raw is None else {"filter_state": str(raw).upper()}


BINARY_SENSOR_DESCRIPTIONS = (
    # Stays available while the appliance is disconnected, when every other entity is not.
    BinarySensorDescription(
        key="connectivity",
        is_on=lambda _coordinator, appliance: appliance.is_connected,
        device_class=BinarySensorDeviceClass.CONNECTIVITY,
        attributes_fn=lambda appliance: (
            None if appliance.connection_state is None else {"connection_state": appliance.connection_state.value}
        ),
    ),
    # Real telemetry some dehumidifiers report (Husky/Eagle). Created only when present.
    BinarySensorDescription(
        key="compressor_state",
        is_on=lambda _coordinator, appliance: appliance.compressor_running,
        device_class=BinarySensorDeviceClass.RUNNING,
        entity_category=None,
    ),
    BinarySensorDescription(
        key="condensate_pump",
        is_on=lambda _coordinator, appliance: appliance.condensate_pump_running,
        device_class=BinarySensorDeviceClass.RUNNING,
    ),
    BinarySensorDescription(
        key="hepa_filter",
        is_on=lambda _coordinator, appliance: appliance.hepa_filter_inserted,
    ),
    BinarySensorDescription(
        key="check_filter",
        is_on=lambda _coordinator, appliance: appliance.filter_needs_attention,
        device_class=BinarySensorDeviceClass.PROBLEM,
        attributes_fn=_filter_state,
        option=CONF_CHECK_FILTER_SENSOR,
    ),
    # No device_class so its translation renders Full/Empty.
    BinarySensorDescription(
        key="bucket_status",
        is_on=lambda _coordinator, appliance: appliance.bucket_full,
        destination=Destination.DEHUMIDIFIER,
        option=CONF_BUCKET_STATUS_SENSOR,
    ),
    BinarySensorDescription(
        key="compressor",
        is_on=lambda coordinator, appliance: coordinator.compressor_estimate(appliance.appliance_id),
        device_class=BinarySensorDeviceClass.RUNNING,
        destination=Destination.AIR_CONDITIONER,
        option=CONF_COMPRESSOR_ESTIMATE,
    ),
)


def _wanted(
    description: BinarySensorDescription,
    coordinator: FrigidaireCoordinator,
    appliance: Appliance,
    options: Mapping[str, Any],
) -> bool:
    if description.destination is not None and appliance.destination is not description.destination:
        return False
    if description.option is not None:
        return bool(options.get(description.option, False))
    return description.is_on(coordinator, appliance) is not None


async def async_setup_entry(
    hass: HomeAssistant, entry: FrigidaireConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    """Set up frigidaire binary sensor entities from a config entry."""
    coordinator = entry.runtime_data
    async_add_appliance_entities(
        coordinator,
        async_add_entities,
        lambda appliance: [
            FrigidaireBinarySensor(coordinator, appliance, description)
            for description in BINARY_SENSOR_DESCRIPTIONS
            if _wanted(description, coordinator, appliance, entry.options.get(appliance.appliance_id, {}))
        ],
    )


class FrigidaireBinarySensor(FrigidaireEntity, BinarySensorEntity):
    """A binary sensor backed by one derived value."""

    def __init__(
        self, coordinator: FrigidaireCoordinator, appliance: Appliance, description: BinarySensorDescription
    ) -> None:
        super().__init__(
            coordinator,
            appliance,
            unique_id=f"{appliance.appliance_id}_{description.key}",
            translation_key=description.key,
        )
        self._description = description
        self._available_when_disconnected = description.key == "connectivity"
        self._attr_device_class = description.device_class
        self._attr_entity_category = description.entity_category

    @property
    def is_on(self) -> bool | None:
        return self._description.is_on(self.coordinator, self.appliance)

    @property
    def extra_state_attributes(self) -> Mapping[str, Any] | None:
        if self._description.attributes_fn is None:
            return None
        return self._description.attributes_fn(self.appliance)
