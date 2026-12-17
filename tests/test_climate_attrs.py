"""Climate attribute/argument compatibility across Home Assistant versions.

Home Assistant 2027.1 deprecates the top-level ``ATTR_*`` climate constants in
favor of ``ClimateEntityCapabilityAttribute``, ``ClimateEntityStateAttribute``,
and ``ClimateServiceArgument`` (introduced across 2026.9 and 2026.11; old names
scheduled for removal in 2028.2.0). MXZ supports HA 2024.12.0+, so
``climate_attrs.py`` resolves each new enum member when the running core defines
it and otherwise uses the identical plain string, without ever touching a
deprecated HA constant.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest
from homeassistant.components.climate import const as climate_const

from custom_components.mxz_coordinator import climate_attrs

EXPECTED = (
    ("ATTR_FAN_MODES", "ClimateEntityCapabilityAttribute", "FAN_MODES", "fan_modes"),
    ("ATTR_HVAC_MODES", "ClimateEntityCapabilityAttribute", "HVAC_MODES", "hvac_modes"),
    ("ATTR_HVAC_ACTION", "ClimateEntityStateAttribute", "HVAC_ACTION", "hvac_action"),
    ("ATTR_HVAC_MODE", "ClimateServiceArgument", "HVAC_MODE", "hvac_mode"),
    ("ATTR_TARGET_TEMP_HIGH", "ClimateServiceArgument", "TARGET_TEMP_HIGH", "target_temp_high"),
    ("ATTR_TARGET_TEMP_LOW", "ClimateServiceArgument", "TARGET_TEMP_LOW", "target_temp_low"),
)


@pytest.mark.parametrize(("name", "enum_name", "member", "raw"), EXPECTED)
def test_exported_constant_matches_string_and_enum(
    name: str, enum_name: str, member: str, raw: str,
) -> None:
    """Each exported name equals the plain string, looks up string dict keys, and
    resolves to the HA enum member whenever the running core defines that enum."""
    value = getattr(climate_attrs, name)
    assert isinstance(value, str)
    assert value == raw
    assert hash(value) == hash(raw)
    assert {raw: "ok"}.get(value) == "ok"
    assert {value: "ok"}.get(raw) == "ok"

    enum = getattr(climate_const, enum_name, None)
    if enum is not None:
        assert value is getattr(enum, member)


def test_target_temp_range_keys_also_match_state_attributes_when_present() -> None:
    """When HA defines ClimateEntityStateAttribute, TARGET_TEMP_HIGH/LOW match it too."""
    state_enum = getattr(climate_const, "ClimateEntityStateAttribute", None)
    if state_enum is not None:
        assert climate_attrs.ATTR_TARGET_TEMP_HIGH == state_enum.TARGET_TEMP_HIGH
        assert climate_attrs.ATTR_TARGET_TEMP_LOW == state_enum.TARGET_TEMP_LOW


FRESH_IMPORT = """
import logging
logging.basicConfig(level=logging.WARNING, format="%(name)s: %(message)s")
import custom_components.mxz_coordinator.capabilities
import custom_components.mxz_coordinator.climate
import custom_components.mxz_coordinator.climate_attrs
import custom_components.mxz_coordinator.config_flow
import custom_components.mxz_coordinator.coordinator
import custom_components.mxz_coordinator.diagnostics
"""


def test_importing_climate_attrs_and_callers_logs_no_deprecation() -> None:
    """Importing climate_attrs and every module that reads climate constants
    emits no HA deprecation warning in a fresh interpreter."""
    result = subprocess.run(
        [sys.executable, "-c", FRESH_IMPORT],
        cwd=Path(__file__).parents[1],
        env={"PATH": "/usr/bin:/bin", "PYTHONPATH": "."},
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    assert result.returncode == 0, result.stderr
    ha_warnings = [
        line for line in result.stderr.splitlines()
        if line.startswith("homeassistant.") or "deprecated constant" in line.lower()
    ]
    assert ha_warnings == []
