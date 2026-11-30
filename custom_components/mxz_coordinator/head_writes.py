"""MXZ's memory of its own mode and setpoint writes to one head, field by field. No Home Assistant.

Each field MXZ writes (``HEAD_WRITE_FIELDS``) has its own ``logic.HeadWriteMemory``. A write is
remembered just before it goes out (:func:`issue_steps`, :func:`remember_writes`), a call the head
refuses takes back what it counted (:func:`writes_refused`; one that never went out leaves
nothing of its own: :func:`writes_withdrawn`), a head's report passes the writes before it
(:func:`writes_caught_up`) but one that can still land, a person's change the adopt hold took
replaces what the head last showed (:func:`writes_pressed`), and a value MXZ gave up on
(:func:`writes_given_up`) is forgotten once its write can no longer land
(:func:`writes_abandoned`). On an ESPHome head, a value no write of which can land any more
(:func:`writes_outstanding`, timed by the parked setpoint guard) has its copies taken back as well
(:func:`writes_expired`). Either forgets the first entry too when it was itself a write the
head does not show (:func:`field_shows`): one into an empty memory while the head showed no
setpoint. Such a field's memory keeps what the head showed apart from MXZ's writes of it, so
neither ever forgets a value the head showed. A report of a setpoint compares with a write on the head's own grid
(``grid.Grid.already_at``); the mode compares as it is.
"""

from __future__ import annotations

import operator
from collections.abc import Callable, Collection, Mapping, MutableMapping
from dataclasses import dataclass
from functools import partial
from typing import Any

from .const import UNAVAILABLE_STATES
from .grid import Grid
from .logic import HeadWriteMemory, as_float

HEAD_WRITE_MODE = "hvac_mode"
HEAD_WRITE_FIELDS = (HEAD_WRITE_MODE, "temperature", "target_temp_low", "target_temp_high")


def field_shown(mode: str | None, attributes: Mapping[str, Any] | None, name: str) -> Any:
    """What a head showing ``mode`` and ``attributes`` shows for this field; None if nothing
    usable (no state, or unavailable)."""
    if mode is None or mode in UNAVAILABLE_STATES:
        return None
    if name == HEAD_WRITE_MODE:
        return mode
    return as_float((attributes or {}).get(name))


def same_as(name: str, grid: Grid) -> Callable[[Any, Any], bool]:
    """How a report of this field compares with a write of it."""
    return operator.eq if name == HEAD_WRITE_MODE else grid.already_at


def field_shows(
    mode: str | None, attributes: Mapping[str, Any] | None, grid: Grid, name: str, value: Any,
) -> bool:
    """Whether a head showing ``mode`` and ``attributes`` shows ``value`` for this field
    (:func:`field_shown`, compared as :func:`same_as` does); never when it shows nothing."""
    shown = field_shown(mode, attributes, name)
    return shown is not None and same_as(name, grid)(shown, value)


def remember_writes(
    memories: MutableMapping[str, HeadWriteMemory],
    payload: Mapping[str, Any],
    *,
    mode: str | None,
    attributes: Mapping[str, Any] | None,
    grid: Grid,
    size: int,
    apart: Collection[str] = (),
) -> dict[str, Any]:
    """Keep each field a call's ``payload`` writes, while the head shows ``mode`` and
    ``attributes``; return the fields that counted a copy (``HeadWriteMemory.wrote``), which a
    refusal takes back. A field in ``apart`` is one whose writes a refusal or an echo wait's
    end takes back (:func:`writes_withdrawn`, :func:`writes_expired`): its new memory keeps what
    the head showed apart from MXZ's writes of it (``HeadWriteMemory`` ``apart``)."""
    counted: dict[str, Any] = {}
    for name in HEAD_WRITE_FIELDS:
        if name in payload:
            remembered = memories.setdefault(name, HeadWriteMemory(size, apart=name in apart))
            if remembered.wrote(
                payload[name], field_shown(mode, attributes, name), same_as(name, grid),
            ):
                counted[name] = payload[name]
    return counted


def writes_refused(memories: Mapping[str, HeadWriteMemory], counted: Mapping[str, Any]) -> None:
    """The head refused a call: the copies it counted (:func:`remember_writes`) will never
    show (``HeadWriteMemory.refused``)."""
    for name, value in counted.items():
        if name in memories:
            memories[name].refused(value)


def writes_withdrawn(
    memories: Mapping[str, HeadWriteMemory], counted: Mapping[str, Any],
    *, shows: Callable[[str, Any], bool] | None = None,
) -> None:
    """The head refused a call that never went out: the copies it counted, and the entries
    they made, are gone (``HeadWriteMemory.withdrawn``). ``shows(name, value)``: whether the
    head shows that value of the field now (:func:`field_shows`)."""
    for name, value in counted.items():
        if name in memories:
            memories[name].withdrawn(value, None if shows is None else partial(shows, name))


@dataclass(frozen=True, slots=True)
class RememberWrites:
    """MXZ's write memory keeps each mode and setpoint field ``payload`` writes
    (:func:`remember_writes`), and what it counted, for a refusal."""

    payload: Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class SendCall:
    """The call goes to the head. One the head refuses never shows: the copies
    :class:`RememberWrites` counted are taken back (:func:`writes_refused`)."""


def issue_steps(payload: Mapping[str, Any]) -> tuple[RememberWrites, SendCall]:
    """One call to a head with ``payload``, in order: its writes are remembered first, because
    the head's report can arrive while the call runs, then it is sent."""
    return (RememberWrites(payload), SendCall())


def writes_caught_up(
    memories: Mapping[str, HeadWriteMemory],
    *,
    old_mode: str | None,
    old_attributes: Mapping[str, Any] | None,
    mode: str | None,
    attributes: Mapping[str, Any] | None,
    grid: Grid,
    landing: Callable[[str, Any], bool] | None = None,
) -> None:
    """A head's report: the writes before what it shows now are behind it for good
    (``HeadWriteMemory.caught_up``), for each field it shows; ``moved`` is whether the field
    changed since the report before. ``landing(name, value)``: a write of that field's value
    can still land, so the report does not pass it."""
    for name, memory in memories.items():
        shown = field_shown(mode, attributes, name)
        if shown is not None:
            memory.caught_up(
                shown, same_as(name, grid),
                moved=shown != field_shown(old_mode, old_attributes, name),
                landing=None if landing is None else partial(landing, name),
            )


def writes_pressed(
    memories: Mapping[str, HeadWriteMemory],
    names: Collection[str],
    *,
    mode: str | None,
    attributes: Mapping[str, Any] | None,
    grid: Grid,
) -> None:
    """A person's change the adopt hold took (``planner.AdoptEnd.seen``): for each of these
    fields, what the head shows replaces what it last showed (``HeadWriteMemory.pressed``)."""
    for name in names:
        if name in memories:
            memories[name].pressed(field_shown(mode, attributes, name), same_as(name, grid))


def writes_given_up(memories: Mapping[str, HeadWriteMemory], name: str) -> tuple[Any, ...]:
    """The values of this field MXZ gave up on (``HeadWriteMemory.given_up``)."""
    memory = memories.get(name)
    return memory.given_up() if memory is not None else ()


def writes_abandoned(memories: Mapping[str, HeadWriteMemory], name: str, value: Any) -> bool:
    """Forget a value of this field MXZ gave up on, now that its write can no longer land
    (``HeadWriteMemory.abandoned``); whether it was forgotten."""
    memory = memories.get(name)
    return memory is not None and memory.abandoned(value)


def writes_outstanding(memories: Mapping[str, HeadWriteMemory], name: str) -> tuple[Any, ...]:
    """The values of this field the memory still waits on or holds as MXZ's, each once, oldest
    first: every one after what the head last showed, and that one while it counts a copy."""
    memory = memories.get(name)
    if memory is None:
        return ()
    found: list[Any] = []
    for index, (value, copies) in enumerate(memory.record()):
        if (index or copies) and value not in found:
            found.append(value)
    return tuple(found)


def writes_expired(
    memories: Mapping[str, HeadWriteMemory], name: str, value: Any,
    *, shows: Callable[[str, Any], bool] | None = None,
) -> bool:
    """No write of this value can land any more: every copy the memory still counts for it is
    taken back, and it is forgotten unless the head shows it (``HeadWriteMemory.expired``).
    ``shows(name, value)``: whether the head shows that value of the field now
    (:func:`field_shows`). Whether anything changed."""
    memory = memories.get(name)
    return memory is not None and memory.expired(value, None if shows is None else partial(shows, name))


def write_is_own(
    memories: Mapping[str, HeadWriteMemory], name: str, shown: Any, grid: Grid
) -> bool:
    """Whether MXZ's own writes of this field explain what the head shows."""
    memory = memories.get(name)
    return memory is not None and memory.own(shown, same_as(name, grid))
