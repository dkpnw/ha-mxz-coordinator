"""Pytest fixtures and configuration.

The pure-logic tests (``test_logic.py``) need no Home Assistant. The integration
tests need a Home Assistant test plugin (``tests/ha_test.py``) and the ``hass`` fixture; for
those we enable loading the custom integration. We only pull in
``enable_custom_integrations`` for tests that actually request ``hass`` so the pure
tests still run on a bare ``pytest`` (and don't spin up Home Assistant needlessly).

``pytest_configure`` defaults pytest-asyncio to auto-mode so the HA async fixtures
(``hass`` et al.) resolve without contributors needing a separate pytest.ini.

Every test is also a check of the one-write record, which runs beside the legacy write ledgers
in read-only shadow mode (``head_writes.compare_shadow``, ``head_writes.shadow_step``): a test
fails if the record reads a head report apart from the legacy ledgers with no structural
reason, if it reads one apart because a legacy ledger was written directly and the test does
not say it does that (``shadow_direct_mutation``), or if a shadow step raises, unless the test
is marked ``shadow_fault``.
"""

from __future__ import annotations

import json
import logging
import os
from typing import Any

import pytest

# The one-write record's shadow (one-write PR 3) logs here each head report field it reads
# apart from the legacy ledgers, with the mismatch and its structural reason attached
# (``head_writes.shadow_mismatch``), and each shadow step that raised (``head_writes.shadow_step``).
# Named as text so this file needs nothing of the integration.
SHADOW_LOGGER = "custom_components.mxz_coordinator.head_writes.shadow"
SHADOW_UNEXPECTED = "unexpected_shadow_mismatch"
# Every call, refusal, batch and confirmation reaches both memories, so only a test that writes
# or clears a legacy ledger directly, or breaks a shadow step on purpose, can leave one knowing a
# field the other does not. Anywhere else this reason is a shadow step that was missed.
SHADOW_DIRECT_MUTATION = "expected_direct_mutation_shadow"


class ShadowWatch(logging.Handler):
    """Every test is also a check of the one-write record's shadow: a head report field the
    record reads apart from the legacy ledgers with no structural reason fails it at teardown,
    and so does one read apart because a legacy ledger was written directly, unless the test is
    marked ``shadow_direct_mutation`` or ``shadow_fault``, and a shadow step that raised, unless
    the test is marked ``shadow_fault``.
    ``MXZ_SHADOW_LOG=<path>`` appends every mismatch, expected or not, as one JSON line with the
    test's node id.

    A plugin ``pytest_configure`` registers, so a conftest outside ``tests/`` that imports the
    suite's hooks and fixtures watches its replays too."""

    def __init__(self) -> None:
        super().__init__(logging.DEBUG)
        self.found: list[tuple[str, Any]] = []
        self.errors: list[tuple[str, str]] = []

    def emit(self, record: logging.LogRecord) -> None:
        climate_id = getattr(record, "mxz_climate_id", "?")
        mismatch = getattr(record, "mxz_shadow", None)
        if mismatch is not None:
            self.found.append((climate_id, mismatch))
        step = getattr(record, "mxz_shadow_error", None)
        if step is not None:
            self.errors.append((climate_id, step))

    @pytest.hookimpl(tryfirst=True)
    def pytest_runtest_setup(self, item: pytest.Item) -> None:
        self.found.clear()
        self.errors.clear()

    @pytest.hookimpl(trylast=True)
    def pytest_runtest_teardown(self, item: pytest.Item) -> None:
        """After the test's own fixtures are torn down, so what they log counts too."""
        found, errors = list(self.found), list(self.errors)
        self.found.clear()
        self.errors.clear()
        if path := os.environ.get("MXZ_SHADOW_LOG"):
            with open(path, "a", encoding="utf-8") as log:
                for climate_id, mismatch in found:
                    row = {
                        "test": item.nodeid, "head": climate_id, "field": mismatch.field,
                        "value": mismatch.value, "legacy_person": mismatch.legacy_person,
                        "actor": mismatch.actor, "tag": mismatch.tag,
                    }
                    log.write(json.dumps(row) + "\n")
        unexpected = [(climate_id, mismatch) for climate_id, mismatch in found if mismatch.tag == SHADOW_UNEXPECTED]
        if unexpected:
            pytest.fail(
                "the one-write record read a head report apart from the legacy ledgers with no "
                f"structural reason: {unexpected}",
                pytrace=False,
            )
        fault = item.get_closest_marker("shadow_fault") is not None
        direct = [(climate_id, mismatch) for climate_id, mismatch in found if mismatch.tag == SHADOW_DIRECT_MUTATION]
        if direct and not fault and item.get_closest_marker("shadow_direct_mutation") is None:
            pytest.fail(
                "the one-write record and the legacy ledgers know different writes of a field, in a "
                f"test not marked as writing a legacy ledger directly: {direct}",
                pytrace=False,
            )
        if errors and not fault:
            pytest.fail(f"a step of the one-write record's shadow raised: {errors}", pytrace=False)


SHADOW_WATCH = ShadowWatch()


def pytest_configure(config: pytest.Config) -> None:
    """Run async tests/fixtures without per-test markers (pytest-asyncio auto-mode).

    The shadow logger's records go to ``SHADOW_WATCH`` alone, so no test's own log capture
    sees them."""
    if hasattr(config.option, "asyncio_mode"):
        config.option.asyncio_mode = "auto"
    config.addinivalue_line(
        "markers", "shadow_fault: the test makes a step of the one-write record's shadow raise on purpose",
    )
    config.addinivalue_line(
        "markers",
        "shadow_direct_mutation: the test writes or clears a legacy write ledger without a call to the head",
    )
    logger = logging.getLogger(SHADOW_LOGGER)
    logger.setLevel(logging.DEBUG)
    logger.propagate = False
    if SHADOW_WATCH not in logger.handlers:
        logger.addHandler(SHADOW_WATCH)
    if not config.pluginmanager.is_registered(SHADOW_WATCH):
        config.pluginmanager.register(SHADOW_WATCH, "mxz_shadow_watch")


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(request):
    """Enable the custom component, but only for tests that use ``hass``."""
    if "hass" in request.fixturenames:
        if "recorder_mock" in request.fixturenames:
            # The test plugin refuses to make the Recorder's database after hass.
            request.getfixturevalue("recorder_db_url")
        request.getfixturevalue("enable_custom_integrations")
        request.getfixturevalue("mxz_clock")
    yield


@pytest.fixture
def mxz_clock(monkeypatch: pytest.MonkeyPatch):
    """The time every coordinator set up in this test reads on ``coord.clock``.

    Each coordinator's clock (``tests.clocks.Clock``) reads the production
    clock plus whatever time the test makes pass, so a test that never does
    sees exactly the clock a real coordinator reads, and it logs every wait.
    """
    from functools import partial

    from custom_components.mxz_coordinator import coordinator
    from tests.clocks import Clock, Time

    time = Time()
    monkeypatch.setattr(coordinator, "Clock", partial(Clock, time=time))
    return time
