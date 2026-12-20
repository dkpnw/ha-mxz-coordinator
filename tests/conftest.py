"""Pytest fixtures and configuration.

The pure-logic tests (``test_logic.py``) need no Home Assistant. The integration
tests need a Home Assistant test plugin (``tests/ha_test.py``) and the ``hass`` fixture; for
those we enable loading the custom integration. We only pull in
``enable_custom_integrations`` for tests that actually request ``hass`` so the pure
tests still run on a bare ``pytest`` (and don't spin up Home Assistant needlessly).

``pytest_configure`` defaults pytest-asyncio to auto-mode so the HA async fixtures
(``hass`` et al.) resolve without contributors needing a separate pytest.ini.

Every test is also a check of the never-off rule (``never_off.py``): the guard is a backstop, so
a test in which it refuses a park fails at teardown, unless the test is marked
``never_off_refusal`` (the guard's own tests). Without this, a refusal that leaves a room on
would hide the upstream mistake that queued the park.
"""

from __future__ import annotations

import logging

import pytest

# The never-off guard's refusal WARNING (never_off.NeverOff._refuse), named as text so this file
# needs nothing of the integration. tests/test_never_off.py checks that a refusal reaches it.
NEVER_OFF_LOGGER = "custom_components.mxz_coordinator"
NEVER_OFF_REFUSED = "MXZ: not sending "


class NeverOffWatch(logging.Handler):
    """Every test is also a check that the plan never queues a park the never-off guard has to
    refuse: one refused fails the test at teardown, unless it is marked ``never_off_refusal``.
    The handler only reads; the record still reaches the test's own log capture."""

    def __init__(self) -> None:
        super().__init__(logging.WARNING)
        self.found: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        if record.name == NEVER_OFF_LOGGER and record.getMessage().startswith(NEVER_OFF_REFUSED):
            self.found.append(record.getMessage())

    @pytest.hookimpl(tryfirst=True)
    def pytest_runtest_setup(self, item: pytest.Item) -> None:
        self.found.clear()

    @pytest.hookimpl(trylast=True)
    def pytest_runtest_teardown(self, item: pytest.Item) -> None:
        found = list(self.found)
        self.found.clear()
        if found and item.get_closest_marker("never_off_refusal") is None:
            pytest.fail(
                "the never-off guard refused a park the plan queued, in a test not marked as "
                f"making it refuse one: {found}",
                pytrace=False,
            )


NEVER_OFF_WATCH = NeverOffWatch()


def pytest_configure(config: pytest.Config) -> None:
    """Run async tests and fixtures without per-test markers."""
    if hasattr(config.option, "asyncio_mode"):
        config.option.asyncio_mode = "auto"
    config.addinivalue_line(
        "markers", "never_off_refusal: the test makes the never-off guard refuse a park on purpose",
    )
    never_off = logging.getLogger(NEVER_OFF_LOGGER)
    if NEVER_OFF_WATCH not in never_off.handlers:
        never_off.addHandler(NEVER_OFF_WATCH)
    if not config.pluginmanager.is_registered(NEVER_OFF_WATCH):
        config.pluginmanager.register(NEVER_OFF_WATCH, "mxz_never_off_watch")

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
