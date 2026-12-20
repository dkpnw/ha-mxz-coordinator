"""Cloud heads (beta): the per-head write record and setpoint math.

A cloud head reaches Home Assistant through an integration that polls a
vendor cloud (MELCloud, Kumo Cloud): its reports trail a command by up to
minutes, a burst of writes can be dropped, and it can't take MXZ's room
sensor as its own. So MXZ writes it in batches (mode, one setpoint, fan), at
most one per write interval, and after each batch holds it "pending" for a
confirm wait: MXZ re-sends nothing it already sent, and a report of an older
state inside that wait is stale, not a person's change. While a room runs, the
setpoint is pushed past the target by a drive offset so the head's own
thermistor doesn't stop it early; the room sensor still decides when the room
is done. The offset is @mikepell007's (mxz_coordinator_blueprint, MIT).

A generic head (beta: any other climate entity with heat and cool) takes the
same path and the same record, with ``generic`` set: only unavailability puts
it out of control, never silence.

No Home Assistant dependency, so the math is tested directly.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from .const import MODE_COOL, MODE_HEAT

# What a cloud row's plan status reads.
CLOUD_PENDING = "pending"
CLOUD_CONFIRMED = "confirmed"
CLOUD_UNCONFIRMED = "unconfirmed"
CLOUD_NOT_CONTROLLABLE = "not_controllable"


@dataclass
class CloudHead:
    """Rate limits and transport health for a cloud or generic head."""

    write_interval: float
    confirm_wait: float
    last_batch: float | None = None
    # The last fan boost step written, for the one-rung-per-step limit.
    fan_at: float | None = None
    # When the next batch may go out, while one waits on the write interval or
    # a fan step waits on its limit; None otherwise.
    release_at: float | None = None
    # Not controllable: unavailable or silent past the limit.
    unresponsive: bool = False
    # A generic head (beta): silence never makes it unresponsive.
    generic: bool = False

    def note_batch(self, clock: float) -> None:
        """Charge the rate slot even if a later call in this batch fails."""
        self.last_batch = clock
        self.release_at = None

    def note_refused(self, clock: float) -> None:
        self.release_at = clock + self.wait_for_slot(clock)

    def wait_for_slot(self, clock: float) -> float:
        """Seconds until the write interval lets the next batch out (0 = now)."""
        if self.last_batch is None:
            return 0.0
        return max(0.0, self.last_batch + self.write_interval - clock)


class CloudRecords(Protocol):
    """Where a controller looks up a head's cloud write record (``heads.HeadDrivers``)."""

    def cloud(self, climate_id: str) -> CloudHead | None:
        """This head's cloud write record; None for a local head."""
        ...


def drive_setpoint(*, act: str, target: float, offset: float) -> float:
    """The setpoint a running cloud head gets: past the target by ``offset``.

    Heat drives above the target and cool below it; ``offset`` 0 is the bare
    target. Any other act has no setpoint to drive and returns ``target``.
    """
    if act == MODE_HEAT:
        return target + offset
    if act == MODE_COOL:
        return target - offset
    return target
