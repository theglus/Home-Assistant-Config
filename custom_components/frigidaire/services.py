"""The integration's own actions, registered once when the integration loads (see ``async_setup``)."""

from __future__ import annotations

import probatio
from homeassistant.components.humidifier import DOMAIN as HUMIDIFIER_DOMAIN
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import service

from .const import DOMAIN

SERVICE_SET_FAN_MODE = "set_fan_mode"
ATTR_FAN_MODE = "fan_mode"
# A dehumidifier's fan speeds; the humidifier platform has no fan mode of its own.
DEHUMIDIFIER_FAN_MODES = ["low", "medium", "high"]


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    """Register the actions of the Frigidaire integration."""
    service.async_register_platform_entity_service(
        hass,
        DOMAIN,
        SERVICE_SET_FAN_MODE,
        entity_domain=HUMIDIFIER_DOMAIN,
        schema={probatio.Required(ATTR_FAN_MODE): probatio.In(DEHUMIDIFIER_FAN_MODES)},
        func="async_set_fan_mode",
    )
