"""Each head's fan boost ladder: which of its own fan speeds boost may write, slowest first.

Standard library only, so the simulator and the tests call it without Home Assistant.

A head lists its fan speeds in Home Assistant's ``fan_modes``, in no particular order and in its
own words. MXZ never guesses an order from that list. It recognizes two families: the named
Mitsubishi speeds, ``quiet < low < medium < middle < high`` (``middle`` is faster than
``medium``), matched without regard to case; and numbered speeds, ``1 < 2 < 3 …``. When a head
lists both, the named ones are its ladder. Any other speed (``powerful``, ``turbo``, ``silent``)
can be picked at the head or on the room thermostat and is held like any pick, but boost never
writes it: nothing says where it sits. The head's own auto is the speed whose name is "auto",
in any case.

Each speed boost can write sits at a position on the standard five-step scale: a named speed at
its index (quiet 0 … high 4), numbered speeds spread evenly from 0 to 4. Boost steps up into a
speed once the room is as far off target as the unit profile's ``fan_up_at`` says for that
position, and back down below ``fan_down_at`` (interpolated between the standard positions,
and below low's position between 0 at the slowest speed and low's own threshold). A
head that lacks a named speed covers its band with the speed below it, so every other speed
keeps the band it has on a full head. Five numbered speeds get exactly the standard bands.

The limits cut one run out of the head's speeds: a room's lowest boost speed, and its highest,
else the entry's maximum fan speed (a named position, kept for every head). Thresholds are cut
from the whole head, so a limit never moves another speed's band. A room's lowest speed above an
inherited maximum wins, being the more specific setting. A room limit the head doesn't list is
not applied (``unlisted``).
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from .const import FAN_AUTO, FAN_LADDER


@dataclass(frozen=True, slots=True)
class FanLadder:
    """What fan boost may write to one head.

    ``auto`` is the head's own auto token as it writes it, None for a head with none. ``rungs``
    are the speeds boost may write, as the head writes them, slowest first. ``up_at[i]`` is how
    far off target the room must be to step up from ``rungs[i]`` to ``rungs[i + 1]``, and
    ``down_at[i]`` how close it must come to step back down; one fewer of each than rungs.
    ``speeds`` are all the head's speeds boost knows the order of, slowest first, the limits
    aside: ``rungs`` is one run of them. They only place a speed outside the limits
    (``rung_for``), so two ladders that write the same speeds on the same bands are equal
    whatever they were cut from.
    """

    auto: str | None
    rungs: tuple[str, ...]
    up_at: tuple[float, ...]
    down_at: tuple[float, ...]
    speeds: tuple[str, ...] = field(default=(), compare=False)

    @property
    def top(self) -> int | None:
        """Index of the fastest speed boost may write, None with none."""
        return len(self.rungs) - 1 if self.rungs else None

    def rung_for(self, token: str) -> int | None:
        """The rung boost goes on from while the head shows ``token``.

        Its own rung, or for a speed of the head outside the limits the nearer end of the
        ladder: the slowest below them, the fastest above. None for a speed boost doesn't know
        the order of, or no ladder.
        """
        if token in self.rungs:
            return self.rungs.index(token)
        if not self.rungs or token not in self.speeds:
            return None
        below = self.speeds.index(token) < self.speeds.index(self.rungs[0])
        return 0 if below else len(self.rungs) - 1

    def reading(self, shown: Any) -> str | None:
        """A fan the head shows, as the fan hold reads it: its auto is ``FAN_AUTO``.

        None for no speed (or anything that isn't a token). The hold keeps one name for the
        hand-back, whatever the head calls it; every other token is the head's own.
        """
        if not isinstance(shown, str):
            return None
        return FAN_AUTO if shown == self.auto else shown

    def command(self, token: str) -> str:
        """A token the fan hold decided, as the head is sent it (``reading`` turned around)."""
        return self.auto if token == FAN_AUTO and self.auto is not None else token


NO_LADDER = FanLadder(None, (), (), ())


def auto_token(modes: Sequence[str] | None) -> str | None:
    """The head's own auto, as it writes it, or None when it lists none."""
    return next((mode for mode in modes or () if _key(mode) == FAN_AUTO), None)


def head_speeds(modes: Sequence[str] | None) -> tuple[tuple[str, float], ...]:
    """The speeds of the head boost knows the order of, slowest first, each at its position.

    A position is on the standard scale, quiet 0 to high 4. A speed listed twice in different
    case counts once, as first listed.
    """
    named: dict[int, str] = {}
    numbered: dict[int, str] = {}
    for mode in modes or ():
        key = _key(mode)
        if key in FAN_LADDER:
            named.setdefault(FAN_LADDER.index(key), mode)
        elif key.isascii() and key.isdigit():
            numbered.setdefault(int(key), mode)
    if named:
        return tuple((mode, float(position)) for position, mode in sorted(named.items()))
    ordered = [numbered[number] for number in sorted(numbered)]
    steps = len(FAN_LADDER) - 1
    spread = max(len(ordered) - 1, 1)
    return tuple((mode, steps * index / spread) for index, mode in enumerate(ordered))


def boost_speeds(modes: Sequence[str] | None) -> tuple[str, ...]:
    """The speeds of the head boost can write, slowest first, as the head writes them."""
    return tuple(mode for mode, _ in head_speeds(modes))


def fan_ladder(
    modes: Sequence[str] | None,
    *,
    up_at: Sequence[float],
    down_at: Sequence[float],
    ceiling: str,
    floor: str | None = None,
    top: str | None = None,
) -> FanLadder:
    """The ladder boost drives this head on (see the module docstring).

    ``modes`` is the head's ``fan_modes`` (None or empty: no fan control). ``up_at`` and
    ``down_at`` are the unit profile's thresholds for the standard five. ``ceiling`` is the
    entry's maximum fan speed (a standard name; anything else is high). ``floor`` and ``top`` are
    the room's own lowest and highest boost speeds, as the head writes them, or None.
    """
    if not modes:
        return NO_LADDER
    speeds = head_speeds(modes)
    tokens = [mode for mode, _ in speeds]
    rises = [_threshold(up_at, position) for _, position in speeds[1:]]
    falls = [_threshold(down_at, position) for _, position in speeds[1:]]
    low = tokens.index(floor) if floor in tokens else 0
    if top in tokens:
        high = tokens.index(top)
    else:
        cap = FAN_LADDER.index(ceiling) if ceiling in FAN_LADDER else len(FAN_LADDER) - 1
        high = max((i for i, (_, position) in enumerate(speeds) if position <= cap), default=0)
    high = max(high, low)
    return FanLadder(
        auto_token(modes), tuple(tokens[low:high + 1]), tuple(rises[low:high]), tuple(falls[low:high]),
        tuple(tokens),
    )


def unlisted(modes: Sequence[str] | None, *limits: str | None) -> tuple[str, ...]:
    """The room limits set that this head lists no boost speed for (they aren't applied)."""
    speeds = boost_speeds(modes)
    return tuple(limit for limit in limits if limit is not None and limit not in speeds)


def _key(mode: Any) -> str:
    return mode.strip().casefold() if isinstance(mode, str) else ""


def _threshold(thresholds: Sequence[float], position: float) -> float:
    """The threshold into a speed at ``position`` (above 0) on the standard scale.

    ``thresholds[i]`` is the standard one into position ``i + 1``. Between two standard
    positions it is linear. Below position 1 it runs from 0 at position 0, the slowest speed,
    which a room at target sits on, so every speed above the slowest has a band edge above 0
    and boost can always come back down to the slowest.
    """
    if position < 1:
        return position * thresholds[0]
    index = position - 1
    if index == math.floor(index) and index < len(thresholds):
        return thresholds[int(index)]
    base = min(math.floor(index), len(thresholds) - 2)
    return thresholds[base] + (index - base) * (thresholds[base + 1] - thresholds[base])
