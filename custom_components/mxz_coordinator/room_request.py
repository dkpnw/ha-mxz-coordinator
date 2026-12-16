"""One request to change a room, read whole before any of it is applied. No Home Assistant.

A room is changed from its thermostat (``climate.set_temperature``, ``set_hvac_mode``,
``turn_on``, ``turn_off``), its target number, its heat-to and cool-to numbers and its enable
switch, by a person, an automation or a script, and by MXZ when it adopts a change made at the
head. Each of those is one :class:`RoomRequest`, however many things it asks for.

:func:`checked` reads the whole request against the room as it is now and returns the
:class:`RoomChange` to apply, or raises :class:`Refused` before anything is changed: a refused
request leaves the room exactly as it was, its mode included. This is the one place a target is
rounded, by the room's grid (``Grid.room_target``: inside the room's bounds, on a setpoint its
head holds, a tie half up). A dual-setpoint room's edges follow the range rules
(``logic.resolve_range``, ``logic.shift_range``).

``MXZCoordinator.async_request_room`` applies the change in one step, saves once and asks for
one plan.
"""

from __future__ import annotations

from dataclasses import dataclass

from .grid import Grid
from .logic import RangeError, resolve_range, shift_range


@dataclass(frozen=True, slots=True)
class RoomRequest:
    """What one request asks of a room. None leaves that part of the room as it is.

    ``enable``: the room on or off. ``dry``: True for Dry picked on the thermostat, False for
    Heat/Cool or Off picked there (which takes a room out of a Dry it was in). ``target``: the
    room's target; in a dual-setpoint room, the center its range moves to. ``low`` and
    ``high``: a dual-setpoint room's Heat to and Cool to; an edge left None stays where it is.
    """

    enable: bool | None = None
    dry: bool | None = None
    target: float | None = None
    low: float | None = None
    high: float | None = None


@dataclass(frozen=True, slots=True)
class RoomChange:
    """A checked request: what the room takes. None leaves that part as it is.

    ``target`` is a single-target room's, already on its grid. ``span`` is a dual-setpoint
    room's (Heat to, Cool to), already inside the range rules.
    """

    enable: bool | None = None
    dry: bool | None = None
    target: float | None = None
    span: tuple[float, float] | None = None


class Refused(ValueError):
    """A request that changes nothing. ``reason`` is its translation key.

    ``of_range``: the reason is a range rule's (``logic.RangeError``), whose message names the
    room's bounds and minimum gap.
    """

    def __init__(self, reason: str, *, of_range: bool = False) -> None:
        super().__init__(reason)
        self.reason = reason
        self.of_range = of_range


def checked(
    request: RoomRequest,
    *,
    grid: Grid,
    dual: bool,
    low: float | None,
    high: float | None,
    gap: float,
    dry_refusal: str | None,
) -> RoomChange:
    """The change ``request`` makes to a room, or :class:`Refused`.

    ``grid`` is the room's head as it is now; ``dual`` whether the room keeps a range, ``low``
    and ``high`` that range (None until it is restored) and ``gap`` its minimum width;
    ``dry_refusal`` why Dry can't be picked on this room now (None when it can).

    A single-target room takes ``request.target`` on its grid and has no edges to move. A
    dual-setpoint room takes its edges when either is asked for, else its range centered on
    ``request.target``; before its range is restored there is nothing to move, and neither is
    taken.
    """
    if request.dry and dry_refusal is not None:
        raise Refused(dry_refusal)
    target: float | None = None
    span: tuple[float, float] | None = None
    if not dual:
        if request.target is not None:
            target = grid.room_target(request.target)
    elif low is not None and high is not None:
        bounds, step = grid.target_bounds(), grid.target_step
        try:
            if request.low is not None or request.high is not None:
                span = resolve_range(
                    low=low, high=high,
                    new_low=low if request.low is None else request.low,
                    new_high=high if request.high is None else request.high,
                    gap=gap, bounds=bounds, step=step,
                )
            elif request.target is not None:
                span = shift_range(
                    width=high - low, center=request.target, bounds=bounds, step=step,
                )
        except RangeError as err:
            raise Refused(err.reason, of_range=True) from err
    return RoomChange(enable=request.enable, dry=request.dry, target=target, span=span)
