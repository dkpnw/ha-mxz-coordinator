"""Version-neutral climate attribute and service-argument keys.

Home Assistant 2027.1 deprecates the top-level ``ATTR_*`` constants in
``homeassistant.components.climate`` and ``homeassistant.components.climate.const``
(scheduled for removal in 2028.2.0) in favor of
``ClimateEntityCapabilityAttribute``, ``ClimateEntityStateAttribute``, and
``ClimateServiceArgument``. MXZ supports HA 2024.12.0+, where those enums do
not yet exist (the first two arrived by 2026.9, the third in 2026.11).

Each key resolves its enum member when the running core defines it and
otherwise uses the identical plain string, without ever touching a deprecated
``ATTR_*`` name on any HA version. Every member is a ``StrEnum`` that compares
and hashes equal to its string value.
"""

from __future__ import annotations

from typing import Final

from homeassistant.components.climate import const as climate_const


def _member(enum_name: str, member: str, fallback: str) -> str:
    """Return HA's enum member when this core defines it, else the identical string."""
    enum = getattr(climate_const, enum_name, None)
    value = getattr(enum, member, None) if enum is not None else None
    return value if isinstance(value, str) else fallback


ATTR_FAN_MODES: Final[str] = _member(
    "ClimateEntityCapabilityAttribute", "FAN_MODES", "fan_modes"
)
ATTR_HVAC_MODES: Final[str] = _member(
    "ClimateEntityCapabilityAttribute", "HVAC_MODES", "hvac_modes"
)
ATTR_HVAC_ACTION: Final[str] = _member(
    "ClimateEntityStateAttribute", "HVAC_ACTION", "hvac_action"
)
ATTR_HVAC_MODE: Final[str] = _member(
    "ClimateServiceArgument", "HVAC_MODE", "hvac_mode"
)
ATTR_TARGET_TEMP_HIGH: Final[str] = _member(
    "ClimateServiceArgument", "TARGET_TEMP_HIGH", "target_temp_high"
)
ATTR_TARGET_TEMP_LOW: Final[str] = _member(
    "ClimateServiceArgument", "TARGET_TEMP_LOW", "target_temp_low"
)
