"""ClimateEntity for frigidaire integration."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any

from homeassistant.components.climate import ClimateEntity
from homeassistant.components.climate.const import (
    FAN_AUTO,
    FAN_HIGH,
    FAN_LOW,
    FAN_MEDIUM,
    PRESET_NONE,
    PRESET_SLEEP,
    SWING_OFF,
    SWING_VERTICAL,
    ClimateEntityFeature,
    HVACAction,
    HVACMode,
)
from homeassistant.const import ATTR_TEMPERATURE, UnitOfTemperature
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from frigidaire import Appliance, ApplianceState, Destination, Detail, FanSpeed, Mode, Setting, Unit

from .const import CONF_HEAT_SUPPORTED
from .coordinator import FrigidaireConfigEntry, FrigidaireCoordinator
from .entity import FrigidaireEntity, async_add_appliance_entities

PARALLEL_UPDATES = 0  # see humidifier.py

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant, entry: FrigidaireConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    """Set up frigidaire from a config entry."""
    async_add_appliance_entities(
        entry.runtime_data,
        async_add_entities,
        lambda appliance: (
            [FrigidaireClimate(entry.runtime_data, appliance)]
            if appliance.destination is Destination.AIR_CONDITIONER
            else []
        ),
    )


# Keyed by X | None throughout: the library returns None for a value a model does not report,
# and looking that up falls through to the default.
FRIGIDAIRE_TO_HA_UNIT: dict[Unit | None, UnitOfTemperature] = {
    Unit.FAHRENHEIT: UnitOfTemperature.FAHRENHEIT,
    Unit.CELSIUS: UnitOfTemperature.CELSIUS,
}
HA_TO_FRIGIDAIRE_UNIT: dict[str, Unit] = {v: k for k, v in FRIGIDAIRE_TO_HA_UNIT.items() if k is not None}

FRIGIDAIRE_TO_HA_MODE: dict[Mode | None, HVACMode] = {
    Mode.OFF: HVACMode.OFF,
    Mode.COOL: HVACMode.COOL,
    Mode.HEAT: HVACMode.HEAT,
    Mode.FAN: HVACMode.FAN_ONLY,
    Mode.ECO: HVACMode.AUTO,
    Mode.AUTO: HVACMode.AUTO,
    Mode.SMART: HVACMode.AUTO,
    Mode.DRY: HVACMode.DRY,
}

# The library sends an air conditioner's AUTO as ECO, or as SMART on a unit whose capabilities
# list SMART and not ECO (a Telica portable AC).
HA_TO_FRIGIDAIRE_HVAC_MODE = {
    HVACMode.AUTO: Mode.AUTO,
    HVACMode.FAN_ONLY: Mode.FAN,
    HVACMode.COOL: Mode.COOL,
    HVACMode.HEAT: Mode.HEAT,
    HVACMode.OFF: Mode.OFF,
    HVACMode.DRY: Mode.DRY,
}

# mode_state is the mode the appliance reports it is actually running. Only the concrete
# running modes map to an action; ECO/AUTO/SMART are settings and fall through to the
# mode-derived fallback in hvac_action.
MODE_STATE_TO_HA_ACTION: dict[Mode | None, HVACAction] = {
    Mode.COOL: HVACAction.COOLING,
    Mode.HEAT: HVACAction.HEATING,
    Mode.FAN: HVACAction.FAN,
    Mode.DRY: HVACAction.DRYING,
}

# Home Assistant has no constant for it.
FAN_QUIET = "quiet"

FRIGIDAIRE_TO_HA_FAN_SPEED: dict[FanSpeed | None, str] = {
    FanSpeed.AUTO: FAN_AUTO,
    FanSpeed.QUIET: FAN_QUIET,
    FanSpeed.LOW: FAN_LOW,
    FanSpeed.MEDIUM: FAN_MEDIUM,
    FanSpeed.HIGH: FAN_HIGH,
}
HA_TO_FRIGIDAIRE_FAN_MODE: dict[str, FanSpeed] = {v: k for k, v in FRIGIDAIRE_TO_HA_FAN_SPEED.items() if k is not None}

BASE_FEATURES = (
    ClimateEntityFeature.TARGET_TEMPERATURE
    | ClimateEntityFeature.FAN_MODE
    | ClimateEntityFeature.PRESET_MODE
    | ClimateEntityFeature.TURN_OFF
    | ClimateEntityFeature.TURN_ON
)


class FrigidaireClimate(FrigidaireEntity, ClimateEntity):
    """A Frigidaire air conditioner."""

    _attr_hvac_modes = [HVACMode.OFF, HVACMode.COOL, HVACMode.AUTO, HVACMode.FAN_ONLY, HVACMode.DRY]
    _attr_preset_modes = [PRESET_NONE, PRESET_SLEEP]
    _attr_target_temperature_step = 1

    def __init__(self, coordinator: FrigidaireCoordinator, appliance: Appliance) -> None:
        super().__init__(coordinator, appliance, unique_id=appliance.appliance_id)
        # Explicit per-appliance opt-in, never inferred from the model name.
        assert coordinator.config_entry is not None
        options = coordinator.config_entry.options.get(self.appliance_id, {})
        self._heat_supported = options.get(CONF_HEAT_SUPPORTED, False) is True
        if self._heat_supported:
            self._attr_hvac_modes = [*self._attr_hvac_modes, HVACMode.HEAT]
        self._quiet_supported = False
        self._update_fan_modes()
        self._update_swing_support()

    def _update_fan_modes(self) -> None:
        """Offer quiet only on models that list it in their capabilities or have reported it.

        Once seen it stays offered, so the list does not change when the reported speed does.
        """
        appliance = self.appliance
        listed = appliance.capability_values(Setting.FAN_SPEED) or frozenset()
        self._quiet_supported |= FanSpeed.QUIET.value in listed or appliance.fan_speed is FanSpeed.QUIET
        quiet = [FAN_QUIET] if self._quiet_supported else []
        self._attr_fan_modes = [FAN_AUTO, *quiet, FAN_LOW, FAN_MEDIUM, FAN_HIGH]

    def _update_swing_support(self) -> None:
        """Advertise swing only on models with a motorised louver; the others omit the key."""
        if self.appliance.vertical_swing is not None:
            self._attr_supported_features = BASE_FEATURES | ClimateEntityFeature.SWING_MODE
            self._attr_swing_modes = [SWING_OFF, SWING_VERTICAL]
        else:
            self._attr_supported_features = BASE_FEATURES
            self._attr_swing_modes = None

    @property
    def available(self) -> bool:
        # Some portable models omit applianceState, so a reported mode is enough.
        appliance = self.appliance
        return super().available and (appliance.state is not None or appliance.mode is not None)

    @property
    def native_temperature_unit(self) -> str:
        return FRIGIDAIRE_TO_HA_UNIT.get(self.appliance.temperature_unit, UnitOfTemperature.FAHRENHEIT)

    @property
    def min_temp(self) -> float:
        return 60 if self.native_temperature_unit == UnitOfTemperature.FAHRENHEIT else 16

    @property
    def max_temp(self) -> float:
        return 90 if self.native_temperature_unit == UnitOfTemperature.FAHRENHEIT else 32

    @property
    def native_current_temperature(self) -> float | None:
        return self.appliance.ambient_temperature

    @property
    def native_target_temperature(self) -> float | None:
        if (temperature := self._optimistic.values.get("temperature")) is not None:
            return temperature
        return self.appliance.target_temperature

    # Home Assistant before 2026.11 only reads the old names. From 2026.11 on, core uses the native_*
    # ones and does not warn about the old names when a class provides both. Drop these once
    # hacs.json's minimum is 2026.11 or later.
    temperature_unit = native_temperature_unit
    current_temperature = native_current_temperature
    target_temperature = native_target_temperature

    @property
    def hvac_mode(self) -> HVACMode | None:
        if (hvac_mode := self._optimistic.values.get("hvac_mode")) is not None:
            return hvac_mode
        appliance = self.appliance
        if appliance.state is ApplianceState.OFF:
            return HVACMode.OFF
        # Heat on a device that has not opted in is unsupported, like any unmapped mode.
        hvac_mode = FRIGIDAIRE_TO_HA_MODE.get(appliance.mode)
        if hvac_mode not in self.hvac_modes:
            if appliance.get(Detail.MODE) is not None:
                _LOGGER.warning("Unsupported HVAC mode '%s' reported by device.", appliance.get(Detail.MODE))
            return None
        return hvac_mode

    @property
    def hvac_action(self) -> HVACAction | None:
        hvac_mode = self.hvac_mode
        if hvac_mode == HVACMode.OFF:
            return HVACAction.OFF
        appliance = self.appliance
        if appliance.state is not ApplianceState.RUNNING:
            return HVACAction.IDLE
        heating = hvac_mode == HVACMode.HEAT or Mode.HEAT in (appliance.mode, appliance.mode_state)
        if heating and not self._heat_supported:
            # Heat on a device that has not opted in: unknown, never a cooling fallback.
            return None
        # Real compressor telemetry, on models that report it, beats every inference below.
        compressor = appliance.compressor_running
        if compressor is True:
            if heating:
                # mode_state can still show the unit cooling or drying while Heat is selected.
                if appliance.mode_state in (Mode.COOL, Mode.DRY):
                    return MODE_STATE_TO_HA_ACTION[appliance.mode_state]
                return HVACAction.HEATING
            return HVACAction.DRYING if hvac_mode == HVACMode.DRY else HVACAction.COOLING
        if compressor is False:
            fan_running = appliance.mode_state is Mode.FAN or hvac_mode == HVACMode.FAN_ONLY
            return HVACAction.FAN if fan_running else HVACAction.IDLE
        # The reported running mode wins: in ECO the requested mode says nothing about
        # whether the unit is cooling or just running the fan right now. hvac_mode stays on
        # the requested mode, which is the user's selection and must not flap.
        if (action := MODE_STATE_TO_HA_ACTION.get(appliance.mode_state)) is not None:
            return action
        if hvac_mode == HVACMode.HEAT:
            # Heating has no temperature-based estimate. Without telemetry the activity is
            # unknown; "idle" is not a library Mode, so it is matched on the raw value.
            return HVACAction.IDLE if str(appliance.get(Detail.MODE_STATE)).lower() in ("idle", "off") else None
        if hvac_mode == HVACMode.FAN_ONLY:
            return HVACAction.FAN
        # The opt-in temperature-based estimate only refines models without mode_state.
        if self.coordinator.compressor_estimate(self.appliance_id) is False:
            return HVACAction.IDLE
        if hvac_mode == HVACMode.DRY:
            return HVACAction.DRYING
        return HVACAction.COOLING

    @property
    def fan_mode(self) -> str | None:
        if (fan_mode := self._optimistic.values.get("fan_mode")) is not None:
            return fan_mode
        return FRIGIDAIRE_TO_HA_FAN_SPEED.get(self.appliance.fan_speed)

    @property
    def swing_mode(self) -> str | None:
        if not self._attr_supported_features & ClimateEntityFeature.SWING_MODE:
            return None
        if (swing_mode := self._optimistic.values.get("swing_mode")) is not None:
            return swing_mode
        return SWING_VERTICAL if self.appliance.vertical_swing else SWING_OFF

    @property
    def preset_mode(self) -> str | None:
        if (preset_mode := self._optimistic.values.get("preset_mode")) is not None:
            return preset_mode
        return PRESET_SLEEP if self.appliance.sleep_mode else PRESET_NONE

    @property
    def extra_state_attributes(self) -> Mapping[str, Any] | None:
        appliance = self.appliance
        attributes: dict[str, Any] = {"check_filter": appliance.filter_needs_attention or False}
        # The reported speed can resolve an AUTO setting to a concrete level, but may hold
        # its last value while the appliance is off. Unknown speeds pass through lowercased.
        if (raw_speed := appliance.get(Detail.FAN_SPEED_STATE)) is not None:
            reported = FRIGIDAIRE_TO_HA_FAN_SPEED.get(appliance.fan_speed_state, str(raw_speed).lower())
            attributes["reported_fan_speed"] = reported
            attributes["current_fan_speed"] = reported  # legacy alias for existing templates
        if appliance.alerts is not None:
            attributes["active_alerts"] = appliance.alerts
        return attributes

    async def async_set_temperature(self, **kwargs: Any) -> None:
        if (temperature := kwargs.get(ATTR_TEMPERATURE)) is None:
            return
        unit = HA_TO_FRIGIDAIRE_UNIT[self.native_temperature_unit]
        await self.async_command(
            self.client.set_temperature(self.appliance, int(temperature), unit), temperature=float(int(temperature))
        )

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        if hvac_mode not in self.hvac_modes or (mode := HA_TO_FRIGIDAIRE_HVAC_MODE.get(hvac_mode)) is None:
            return
        await self.async_command(self.client.set_mode(self.appliance, mode), hvac_mode=hvac_mode)

    async def async_set_fan_mode(self, fan_mode: str) -> None:
        if fan_mode not in (self.fan_modes or ()) or (fan_speed := HA_TO_FRIGIDAIRE_FAN_MODE.get(fan_mode)) is None:
            return
        await self.async_command(self.client.set_fan_speed(self.appliance, fan_speed), fan_mode=fan_mode)

    async def async_set_preset_mode(self, preset_mode: str) -> None:
        if preset_mode not in self._attr_preset_modes:
            return
        await self.async_command(
            self.client.set_sleep_mode(self.appliance, preset_mode == PRESET_SLEEP), preset_mode=preset_mode
        )

    async def async_set_swing_mode(self, swing_mode: str) -> None:
        if not self._attr_swing_modes or swing_mode not in self._attr_swing_modes:
            return
        await self.async_command(
            self.client.set_vertical_swing(self.appliance, swing_mode == SWING_VERTICAL), swing_mode=swing_mode
        )

    @callback
    def _handle_coordinator_update(self) -> None:
        self._update_fan_modes()
        self._update_swing_support()
        super()._handle_coordinator_update()
