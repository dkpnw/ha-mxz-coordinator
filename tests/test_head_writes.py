"""head_writes.py called directly: no pytest-homeassistant.

MXZ's memory of its own mode and setpoint writes, field by field: what a head shows for a
field, how a report compares with a write (the mode as it is, a setpoint on the head's grid),
and the three moments the memory changes (a write going out, a report, a person's change the
adopt hold took). Each expectation is worked by hand from invented values.
"""

from __future__ import annotations

from functools import partial
from typing import Any

from custom_components.mxz_coordinator import head_writes
from custom_components.mxz_coordinator.grid import Grid
from custom_components.mxz_coordinator.head_writes import (
    HEAD_WRITE_MODE,
    RememberWrites,
    SendCall,
    field_shown,
    issue_steps,
    remember_writes,
    same_as,
    write_is_own,
    writes_abandoned,
    writes_caught_up,
    writes_given_up,
    writes_pressed,
    writes_refused,
)
from custom_components.mxz_coordinator.logic import HeadWriteMemory

F = "°F"
PLAIN = Grid(system_unit=F, target_step=1.0, clamp_min=59.0, clamp_max=88.0)
# A 0.5 °C head in a °F house: 64.4 °F is where 64 °F latches.
CN105 = Grid(system_unit=F, target_step=1.0, clamp_min=59.0, clamp_max=88.0, native_step=0.5, native_unit="°C")
SHOWS = {"target_temp_low": 68.0, "target_temp_high": "70.0", "temperature": None}


def test_what_a_head_shows_for_each_field() -> None:
    assert field_shown("cool", SHOWS, HEAD_WRITE_MODE) == "cool"
    assert field_shown("cool", SHOWS, "target_temp_low") == 68.0
    assert field_shown("cool", SHOWS, "target_temp_high") == 70.0
    assert field_shown("cool", SHOWS, "temperature") is None
    for mode in (None, "unavailable", "unknown"):
        assert field_shown(mode, SHOWS, HEAD_WRITE_MODE) is None


def test_the_mode_compares_as_it_is_and_a_setpoint_on_the_heads_grid() -> None:
    assert same_as(HEAD_WRITE_MODE, CN105)("cool", "cool")
    assert not same_as(HEAD_WRITE_MODE, CN105)("cool", "heat")
    assert same_as("target_temp_low", CN105)(64.4, 64.0)
    assert not same_as("target_temp_low", PLAIN)(64.6, 64.0)


def test_a_write_is_remembered_per_field_it_carries() -> None:
    memories: dict[str, HeadWriteMemory] = {}
    counted = remember_writes(
        memories, {"hvac_mode": "cool", "target_temp_low": 66.0, "entity": "x"},
        mode="off", attributes=SHOWS, grid=PLAIN, size=4,
    )
    assert counted == {"hvac_mode": "cool", "target_temp_low": 66.0}
    assert set(memories) == {"hvac_mode", "target_temp_low"}
    assert memories["hvac_mode"].values == ("off", "cool")


def test_a_call_remembers_its_writes_before_it_is_sent() -> None:
    payload = {"hvac_mode": "heat", "temperature": 68.0}
    assert issue_steps(payload) == (RememberWrites(payload), SendCall())
    assert issue_steps(payload) != (SendCall(), RememberWrites(payload))


def test_a_refused_call_takes_back_only_the_copies_it_counted() -> None:
    memories: dict[str, HeadWriteMemory] = {}
    shows = {"temperature": 66.0}
    remember_writes(memories, {"temperature": 68.0}, mode="heat", attributes=shows, grid=PLAIN, size=4)
    counted = remember_writes(
        memories, {"hvac_mode": "heat", "temperature": 68.0}, mode="heat", attributes=shows,
        grid=PLAIN, size=4,
    )
    # The mode is what the head shows: no copy. 68 counts its second copy.
    assert counted == {"temperature": 68.0}
    assert memories["temperature"].record() == [[66.0, 0], [68.0, 2]]
    writes_refused(memories, counted)
    assert memories["temperature"].record() == [[66.0, 0], [68.0, 1]]
    assert memories["hvac_mode"].record() == [["heat", 0]]
    # Nothing counted, nothing taken back; a field with no memory is passed over.
    writes_refused(memories, {})
    writes_refused(memories, {"target_temp_low": 60.0})
    assert memories["temperature"].record() == [[66.0, 0], [68.0, 1]]
    assert "target_temp_low" not in memories


def test_a_write_of_what_the_head_shows_counts_no_copy() -> None:
    memories = {"target_temp_low": HeadWriteMemory(4)}
    memories["target_temp_low"].wrote(64.4)
    memories["target_temp_low"].caught_up(64.4, CN105.already_at, moved=True)
    counted = remember_writes(
        memories, {"target_temp_low": 64.0}, mode="cool",
        attributes={"target_temp_low": 64.4}, grid=CN105, size=4,
    )
    assert counted == {}


def test_a_report_passes_the_writes_before_it_and_says_whether_it_moved() -> None:
    memories: dict[str, HeadWriteMemory] = {}
    remember_writes(memories, {"target_temp_low": 66.0}, mode="cool", attributes=SHOWS, grid=PLAIN, size=4)
    remember_writes(memories, {"target_temp_low": 64.0}, mode="cool", attributes=SHOWS, grid=PLAIN, size=4)
    writes_caught_up(
        memories, old_mode="cool", old_attributes=SHOWS,
        mode="cool", attributes={"target_temp_low": 66.0}, grid=PLAIN,
    )
    assert memories["target_temp_low"].values == (66.0, 64.0)
    # A report of nothing usable passes nothing.
    writes_caught_up(memories, old_mode="cool", old_attributes=SHOWS, mode=None, attributes=None, grid=PLAIN)
    assert memories["target_temp_low"].values == (66.0, 64.0)


def test_a_persons_change_replaces_what_the_head_last_showed_in_the_fields_named() -> None:
    memories: dict[str, HeadWriteMemory] = {}
    remember_writes(
        memories, {"hvac_mode": "cool", "target_temp_low": 66.0}, mode="cool",
        attributes={"target_temp_low": 66.0}, grid=PLAIN, size=4,
    )
    writes_pressed(memories, ("target_temp_low", "temperature"), mode="cool",
                   attributes={"target_temp_low": 61.0}, grid=PLAIN)
    assert memories["target_temp_low"].values[0] == 61.0
    assert "temperature" not in memories
    assert memories["hvac_mode"].values == ("cool",)


def test_own_reads_the_fields_memory_on_its_grid() -> None:
    memories: dict[str, HeadWriteMemory] = {}
    remember_writes(memories, {"target_temp_low": 64.0}, mode="cool", attributes=SHOWS, grid=CN105, size=4)
    # 64.6 °F is 18.11 °C, the 18.0 °C 64 °F latches; on whole °F it is 0.6 off.
    assert write_is_own(memories, "target_temp_low", 64.6, CN105)
    assert not write_is_own(memories, "target_temp_low", 64.6, PLAIN)
    assert not write_is_own(memories, "target_temp_high", 70.0, CN105)


# ---------------------------------------------------------------------------
# Writes MXZ gave up on (Discussion #166 Ask 2, review 6 finding 1a): a value whose every copy
# was taken back, a refused call's or a parked write the head never showed, is given up, and
# once nothing of it can still show it is forgotten, so a person's press of it is a press.
# ---------------------------------------------------------------------------


def _refused_after(memory: HeadWriteMemory, value: float, shown: float) -> None:
    """MXZ writes ``value`` while the head shows ``shown``, and takes the copy back."""
    assert memory.wrote(value, shown)
    memory.refused(value)


def test_a_value_every_copy_of_which_was_taken_back_is_given_up() -> None:
    memory = HeadWriteMemory(8)
    _refused_after(memory, 70.0, 74.0)
    assert memory.record() == [[74.0, 0], [70.0, 0]]
    assert memory.given_up() == (70.0,)
    # A later write still waited for is not given up, and 70 still is.
    memory.wrote(68.0, 74.0)
    assert memory.given_up() == (70.0,)
    # Written again, 70 counts a copy: it is no longer given up.
    memory.wrote(70.0, 74.0)
    assert memory.record() == [[74.0, 0], [70.0, 0], [68.0, 1], [70.0, 1]]
    assert memory.given_up() == ()


def test_what_the_head_last_showed_is_never_given_up() -> None:
    memory = HeadWriteMemory(8)
    memory.wrote(70.0, 74.0)
    memory.caught_up(70.0)
    assert memory.record() == [[70.0, 0]]
    assert memory.given_up() == ()
    # The first entry stays given-up-proof even with a copy-less write of it behind another.
    memory.wrote(68.0, 70.0)
    _refused_after(memory, 70.0, 70.0)
    assert memory.record() == [[70.0, 0], [68.0, 1], [70.0, 0]]
    assert memory.given_up() == ()
    assert HeadWriteMemory(8).given_up() == ()


def test_each_value_given_up_is_listed_once_oldest_first() -> None:
    memory = HeadWriteMemory(8)
    _refused_after(memory, 70.0, 74.0)
    _refused_after(memory, 71.0, 74.0)
    _refused_after(memory, 70.0, 74.0)
    assert memory.record() == [[74.0, 0], [70.0, 0], [71.0, 0], [70.0, 0]]
    assert memory.given_up() == (70.0, 71.0)


def test_a_value_given_up_is_forgotten_and_the_rest_keep_their_order() -> None:
    memory = HeadWriteMemory(8)
    _refused_after(memory, 70.0, 74.0)
    memory.wrote(68.0, 74.0)
    _refused_after(memory, 70.0, 74.0)
    assert memory.abandoned(70.0) is True
    assert memory.record() == [[74.0, 0], [68.0, 1]]
    assert not memory.own(70.0)
    assert memory.own(68.0) and memory.own(74.0)
    # Forgotten once; a second call has nothing to forget.
    assert memory.abandoned(70.0) is False
    # The memory a store keeps is what is left, and reads back the same.
    restored = HeadWriteMemory.restored(8, memory.record())
    assert restored is not None and restored.record() == [[74.0, 0], [68.0, 1]]


def test_only_a_value_given_up_is_forgotten() -> None:
    memory = HeadWriteMemory(8)
    memory.wrote(70.0, 74.0)
    # A write still waited for, what the head last showed, and a value never written stay.
    for value in (70.0, 74.0, 66.0):
        assert memory.abandoned(value) is False
    assert memory.record() == [[74.0, 0], [70.0, 1]]
    # A value with a copy-less entry and a copy in another stays too.
    _refused_after(memory, 68.0, 74.0)
    memory.wrote(70.0, 74.0)
    memory.refused(70.0)
    assert memory.record() == [[74.0, 0], [70.0, 1], [68.0, 0], [70.0, 0]]
    assert memory.abandoned(70.0) is False
    assert memory.record() == [[74.0, 0], [70.0, 1], [68.0, 0], [70.0, 0]]


def test_a_report_after_a_value_is_forgotten_passes_what_is_left() -> None:
    memory = HeadWriteMemory(8)
    _refused_after(memory, 70.0, 74.0)
    memory.wrote(68.0, 74.0)
    memory.abandoned(70.0)
    memory.caught_up(68.0)
    assert memory.record() == [[68.0, 0]]


def test_the_fields_given_up_values_are_its_own() -> None:
    memories: dict[str, HeadWriteMemory] = {}
    counted = remember_writes(
        memories, {"hvac_mode": "heat", "temperature": 70.0}, mode="off",
        attributes={"temperature": 74.0}, grid=PLAIN, size=4,
    )
    writes_refused(memories, counted)
    assert writes_given_up(memories, "temperature") == (70.0,)
    assert writes_given_up(memories, HEAD_WRITE_MODE) == ("heat",)
    assert writes_given_up(memories, "target_temp_low") == ()
    assert writes_abandoned(memories, "temperature", 70.0) is True
    assert memories["temperature"].record() == [[74.0, 0]]
    # The mode's memory is its own: forgetting a setpoint leaves it as it was.
    assert memories[HEAD_WRITE_MODE].record() == [["off", 0], ["heat", 0]]
    assert writes_abandoned(memories, "temperature", 70.0) is False
    assert writes_abandoned(memories, "target_temp_low", 70.0) is False


# Review fix 8: a value whose write can no longer land (``ParkedSetpointGuard.lapsed``) has every
# copy still counted taken back and is forgotten, unless the head shows it.


def test_the_outstanding_values_are_each_after_the_shown_one_and_the_shown_one_with_copies() -> None:
    memories: dict[str, HeadWriteMemory] = {}
    assert head_writes.writes_outstanding(memories, "temperature") == ()
    remember_writes(memories, {"temperature": 70.0}, mode="off", attributes={"temperature": 74.0}, grid=PLAIN, size=8)
    remember_writes(memories, {"temperature": 68.0}, mode="off", attributes={"temperature": 74.0}, grid=PLAIN, size=8)
    remember_writes(memories, {"temperature": 70.0}, mode="off", attributes={"temperature": 74.0}, grid=PLAIN, size=8)
    assert memories["temperature"].record() == [[74.0, 0], [70.0, 1], [68.0, 1], [70.0, 1]]
    # Each value once, oldest first; the shown 74 counts no copy, so nothing waits on it.
    assert head_writes.writes_outstanding(memories, "temperature") == (70.0, 68.0)
    memories["temperature"].caught_up(70.0)
    assert memories["temperature"].record() == [[70.0, 0], [68.0, 1], [70.0, 1]]
    assert head_writes.writes_outstanding(memories, "temperature") == (68.0, 70.0)
    shown_twice = HeadWriteMemory.restored(8, [[70.0, 1]])
    assert shown_twice is not None
    assert head_writes.writes_outstanding({"temperature": shown_twice}, "temperature") == (70.0,)


def test_an_expired_value_has_every_copy_taken_back_and_is_forgotten_unless_shown() -> None:
    memory = HeadWriteMemory.restored(8, [[74.0, 0], [70.0, 2], [68.0, 1], [70.0, 1]])
    assert memory is not None
    memories = {"temperature": memory}
    assert head_writes.writes_expired(memories, "temperature", 70.0) is True
    assert memory.record() == [[74.0, 0], [68.0, 1]]
    assert not memory.own(70.0)
    # Nothing left to do: unchanged.
    assert head_writes.writes_expired(memories, "temperature", 70.0) is False
    # The value the head shows stays, its copies taken back.
    shown = HeadWriteMemory.restored(8, [[68.0, 2], [66.0, 1]])
    assert shown is not None
    assert head_writes.writes_expired({"temperature": shown}, "temperature", 68.0) is True
    assert shown.record() == [[68.0, 0], [66.0, 1]]
    # A value never written, another field, or no memory: nothing.
    assert head_writes.writes_expired({"temperature": shown}, "temperature", 60.0) is False
    assert head_writes.writes_expired({"temperature": shown}, "target_temp_low", 66.0) is False
    assert head_writes.writes_expired({}, "temperature", 66.0) is False
    assert shown.record() == [[68.0, 0], [66.0, 1]]


# Review 9. A call that never went out leaves nothing of its own (``HeadWriteMemory.withdrawn``);
# a forgotten value leaves no entry but the first, as the model's Abandon (finding 2); and a
# report never passes a write that still counts a copy and can still land (SM-11 path (ii)).


def test_a_call_that_never_went_out_leaves_no_entry_of_its_own() -> None:
    memory = HeadWriteMemory(8)
    memory.wrote(70.0, 74.0)
    assert memory.record() == [[74.0, 0], [70.0, 1]]
    memory.withdrawn(70.0)
    assert memory.record() == [[74.0, 0]]
    assert not memory.own(70.0)
    # A rewrite of a value still waited for takes back its own copy only.
    memory.wrote(70.0, 74.0)
    memory.wrote(70.0, 74.0)
    memory.withdrawn(70.0)
    assert memory.record() == [[74.0, 0], [70.0, 1]]
    # The value behind a later write: the entry the call added goes, the earlier one stays.
    memory.wrote(68.0, 74.0)
    memory.wrote(70.0, 74.0)
    assert memory.record() == [[74.0, 0], [70.0, 1], [68.0, 1], [70.0, 1]]
    memory.withdrawn(70.0)
    assert memory.record() == [[74.0, 0], [70.0, 1], [68.0, 1]]
    # What the head last showed stays, its copy taken back; a value never counted: nothing.
    shown = HeadWriteMemory.restored(8, [[70.0, 1]])
    assert shown is not None
    shown.withdrawn(70.0)
    shown.withdrawn(66.0)
    assert shown.record() == [[70.0, 0]]


def test_a_call_that_never_went_out_leaves_nothing_in_any_field() -> None:
    memories: dict[str, HeadWriteMemory] = {}
    counted = remember_writes(
        memories, {"hvac_mode": "heat", "temperature": 70.0}, mode="off",
        attributes={"temperature": 74.0}, grid=PLAIN, size=4,
    )
    head_writes.writes_withdrawn(memories, counted)
    assert memories[HEAD_WRITE_MODE].record() == [["off", 0]]
    assert memories["temperature"].record() == [[74.0, 0]]
    # A field the call did not count, or with no memory: nothing.
    head_writes.writes_withdrawn(memories, {"target_temp_low": 68.0})
    assert "target_temp_low" not in memories


def test_a_forgotten_value_leaves_no_entry_but_the_first_even_when_the_head_shows_it() -> None:
    """Review 9 finding 2: the model's Abandon keeps the first entry and drops every later one of
    the value. At 49bd1a8 the value the head showed kept its later entries."""
    memory = HeadWriteMemory.restored(8, [[70.0, 0], [72.0, 0], [70.0, 0]])
    assert memory is not None
    assert memory.abandoned(70.0) is True
    assert memory.record() == [[70.0, 0], [72.0, 0]]
    assert memory.abandoned(72.0) is True
    assert memory.record() == [[70.0, 0]]
    # Only the first is left: nothing to forget.
    assert memory.abandoned(70.0) is False
    # A value one entry of which still counts a copy is never forgotten.
    waited = HeadWriteMemory.restored(8, [[70.0, 0], [70.0, 1]])
    assert waited is not None
    assert waited.abandoned(70.0) is False
    assert waited.record() == [[70.0, 0], [70.0, 1]]


def test_an_expired_write_of_the_shown_value_leaves_only_the_shown_entry() -> None:
    """Review 9 finding 2a on the memory alone: the head shows 70, a parked 72 was ignored and MXZ
    ran the head at 70. Both echo waits end: only the 70 the head shows is left."""
    memory = HeadWriteMemory.restored(8, [[70.0, 0], [72.0, 1], [70.0, 1]])
    assert memory is not None
    memories = {"temperature": memory}
    for value in head_writes.writes_outstanding(memories, "temperature"):
        head_writes.writes_expired(memories, "temperature", value)
    assert memory.record() == [[70.0, 0]]
    assert head_writes.writes_outstanding(memories, "temperature") == ()


def test_a_report_keeps_an_earlier_write_that_can_still_land() -> None:
    """A report of 72 would pass MXZ's 70, which still counts a copy. While a write of 70 can
    still land, the report is not taken as MXZ's 72 landing: 72 goes first as what the head
    shows, and 70 and every write after it stay, in their order, 72's copy uncounted. The 68
    between, which counts no copy, is passed. Without the check, or once 70 cannot land, the
    report passes 70 as before."""
    record = [[74.0, 0], [70.0, 1], [68.0, 0], [72.0, 1], [66.0, 1]]
    kept = HeadWriteMemory.restored(8, record)
    assert kept is not None
    kept.caught_up(72.0, landing=lambda value: True)
    assert kept.record() == [[72.0, 0], [70.0, 1], [72.0, 1], [66.0, 1]]
    # 70 lands: it passes the 72 the head showed, and MXZ's 72 and 66 are still to come.
    kept.caught_up(70.0, landing=lambda value: True)
    assert kept.record() == [[70.0, 0], [72.0, 1], [66.0, 1]]
    kept.caught_up(72.0, landing=lambda value: True)
    assert kept.record() == [[72.0, 0], [66.0, 1]]
    passed = HeadWriteMemory.restored(8, record)
    assert passed is not None
    passed.caught_up(72.0)
    assert passed.record() == [[72.0, 0], [66.0, 1]]
    gone = HeadWriteMemory.restored(8, record)
    assert gone is not None
    gone.caught_up(72.0, landing=lambda value: value != 70.0)
    assert gone.record() == [[72.0, 0], [66.0, 1]]


def test_a_report_checks_only_the_field_it_is_told_to() -> None:
    memories: dict[str, HeadWriteMemory] = {}
    remember_writes(memories, {"hvac_mode": "cool", "temperature": 70.0}, mode="heat",
                    attributes={"temperature": 74.0}, grid=PLAIN, size=8)
    remember_writes(memories, {"hvac_mode": "dry", "temperature": 72.0}, mode="heat",
                    attributes={"temperature": 74.0}, grid=PLAIN, size=8)
    writes_caught_up(
        memories, old_mode="heat", old_attributes={"temperature": 74.0}, mode="dry",
        attributes={"temperature": 72.0}, grid=PLAIN,
        landing=lambda name, value: name == "temperature",
    )
    assert memories["temperature"].record() == [[72.0, 0], [70.0, 1], [72.0, 1]]
    assert memories[HEAD_WRITE_MODE].record() == [["dry", 0]]


def test_a_full_memory_keeps_its_newest_entries() -> None:
    """Review 9 finding 2b: a memory is a fixed number of entries. Full, a write drops the oldest
    entry, as on main, and a report that keeps the writes that can still land keeps the newest of
    them that fit, so the memory never grows past its size."""
    memory = HeadWriteMemory(3)
    for value in (70.0, 72.0, 74.0):
        memory.wrote(value, 68.0)
    assert memory.record() == [[70.0, 1], [72.0, 1], [74.0, 1]]
    memory.caught_up(74.0, landing=lambda value: True)
    assert memory.record() == [[74.0, 0], [72.0, 1], [74.0, 1]]
    restored = HeadWriteMemory.restored(3, [[66.0, 0], *memory.record()])
    assert restored is not None and restored.record() == memory.record()


# Review 10 finding 2. A write into an empty memory while the head shows no setpoint sits first,
# where nothing says the head showed it. Taken back, it is forgotten unless the head shows its
# value now (``shows``); with no ``shows`` given, the first stays, as before.


def _shows(value: float | None) -> Any:
    """What a head showing ``value`` for every field shows (``head_writes.field_shows``)."""
    return partial(head_writes.field_shows, "heat", {"temperature": value}, PLAIN)


def test_a_head_shows_a_field_on_its_grid_and_nothing_with_no_state() -> None:
    assert head_writes.field_shows("off", {"temperature": 70.0}, PLAIN, "temperature", 70.0) is True
    assert head_writes.field_shows("off", {"temperature": 70.2}, PLAIN, "temperature", 70.0) is True
    assert head_writes.field_shows("off", {"temperature": 71.0}, PLAIN, "temperature", 70.0) is False
    assert head_writes.field_shows("off", {"temperature": None}, PLAIN, "temperature", 70.0) is False
    assert head_writes.field_shows("unavailable", {"temperature": 70.0}, PLAIN, "temperature", 70.0) is False
    assert head_writes.field_shows(None, None, PLAIN, "temperature", 70.0) is False
    assert head_writes.field_shows("heat", {}, PLAIN, HEAD_WRITE_MODE, "heat") is True


def test_a_withdrawn_first_write_the_head_never_showed_leaves_nothing() -> None:
    memory = HeadWriteMemory(8)
    assert memory.wrote(70.0, None)
    assert memory.record() == [[70.0, 1]]
    memory.withdrawn(70.0, partial(_shows(None), "temperature"))
    assert memory.record() == []
    assert not memory.own(70.0)


def test_a_withdrawn_first_write_stays_while_the_head_shows_it() -> None:
    memory = HeadWriteMemory.restored(8, [[70.0, 1]])
    assert memory is not None
    memory.withdrawn(70.0, partial(_shows(70.0), "temperature"))
    assert memory.record() == [[70.0, 0]]
    # No ``shows``: the first stays, as before review 10.
    kept = HeadWriteMemory.restored(8, [[70.0, 1]])
    assert kept is not None
    kept.withdrawn(70.0)
    assert kept.record() == [[70.0, 0]]


def test_a_withdrawn_later_write_goes_whatever_the_head_shows() -> None:
    memory = HeadWriteMemory(8)
    memory.wrote(70.0, 74.0)
    memory.withdrawn(70.0, partial(_shows(70.0), "temperature"))
    assert memory.record() == [[74.0, 0]]


def test_a_withdrawn_call_leaves_nothing_of_an_unshown_first_write_in_any_field() -> None:
    memories: dict[str, HeadWriteMemory] = {}
    counted = remember_writes(
        memories, {"hvac_mode": "heat", "temperature": 70.0}, mode="off",
        attributes={"temperature": None}, grid=PLAIN, size=4,
    )
    assert counted == {"hvac_mode": "heat", "temperature": 70.0}
    assert memories["temperature"].record() == [[70.0, 1]]
    shows = partial(head_writes.field_shows, "off", {"temperature": None}, PLAIN)
    head_writes.writes_withdrawn(memories, {"temperature": 70.0}, shows=shows)
    assert memories["temperature"].record() == []


def test_an_expired_first_write_the_head_never_showed_is_forgotten() -> None:
    memory = HeadWriteMemory(8)
    assert memory.wrote(70.0, None)
    memories = {"temperature": memory}
    assert head_writes.writes_outstanding(memories, "temperature") == (70.0,)
    assert head_writes.writes_expired(memories, "temperature", 70.0, shows=_shows(None)) is True
    assert memory.record() == []
    assert head_writes.writes_outstanding(memories, "temperature") == ()
    # The writes after it move up, each still waited on.
    later = HeadWriteMemory.restored(8, [[70.0, 1], [64.0, 1]])
    assert later is not None
    assert head_writes.writes_expired({"temperature": later}, "temperature", 70.0, shows=_shows(None)) is True
    assert later.record() == [[64.0, 1]]


def test_an_expired_first_write_stays_while_the_head_shows_it_and_a_shown_first_always_stays() -> None:
    shown = HeadWriteMemory.restored(8, [[70.0, 1]])
    assert shown is not None
    assert head_writes.writes_expired({"temperature": shown}, "temperature", 70.0, shows=_shows(70.0)) is True
    assert shown.record() == [[70.0, 0]]
    # A first entry that counted no copy is what the head showed: a later lost write of its
    # value is forgotten and the first stays, whatever the head shows now.
    first = HeadWriteMemory.restored(8, [[70.0, 0], [72.0, 1], [70.0, 1]])
    assert first is not None
    assert head_writes.writes_expired({"temperature": first}, "temperature", 70.0, shows=_shows(None)) is True
    assert first.record() == [[70.0, 0], [72.0, 1]]
    # No ``shows``: the first stays, as before review 10.
    kept = HeadWriteMemory.restored(8, [[70.0, 1]])
    assert kept is not None
    assert head_writes.writes_expired({"temperature": kept}, "temperature", 70.0) is True
    assert kept.record() == [[70.0, 0]]


# Review 11 finding 1. In the memory of the parked setpoint (``apart``: the field a refusal or an
# echo wait's end takes back) the first entry is what the head showed and counts no copy; only a
# write into an empty memory while the head showed no setpoint sits first with a copy. A write of
# the shown value while the head shows none follows the shown entry, so taking that write back
# (a refusal, or its echo wait's end) never takes what the head showed. Any other memory merges
# it, as on main.


def _shown(value: float) -> HeadWriteMemory:
    memory = HeadWriteMemory.restored(8, [[value, 0]])
    assert memory is not None
    memory.keep_apart()
    return memory


def test_any_other_memory_merges_a_write_of_the_shown_value_as_on_main() -> None:
    memory = HeadWriteMemory.restored(8, [[70.0, 0]])
    assert memory is not None
    assert memory.wrote(70.0, None) is True
    assert memory.wrote(70.0, None) is True
    assert memory.record() == [[70.0, 2]]
    memory.caught_up(70.0)
    assert memory.record() == [[70.0, 1]]
    # A new memory is the same unless it is told to keep them apart.
    fresh = HeadWriteMemory(8)
    fresh.wrote(70.0, None)
    fresh.caught_up(70.0)
    fresh.wrote(70.0, None)
    assert fresh.record() == [[70.0, 1]]
    kept = HeadWriteMemory(8, apart=True)
    kept.wrote(70.0, None)
    kept.caught_up(70.0)
    kept.wrote(70.0, None)
    assert kept.record() == [[70.0, 0], [70.0, 1]]


def test_a_write_of_the_shown_value_while_the_head_shows_none_follows_the_shown_entry() -> None:
    memory = _shown(70.0)
    assert memory.wrote(70.0, None) is True
    assert memory.record() == [[70.0, 0], [70.0, 1]]
    # A rewrite of it is one more copy of that write.
    assert memory.wrote(70.0, None) is True
    assert memory.record() == [[70.0, 0], [70.0, 2]]
    assert head_writes.writes_outstanding({"temperature": memory}, "temperature") == (70.0,)
    # The store keeps them apart.
    restored = HeadWriteMemory.restored(8, memory.record())
    assert restored is not None and restored.record() == [[70.0, 0], [70.0, 2]]


def test_a_refused_write_of_the_shown_value_leaves_the_shown_entry() -> None:
    withdrawn = _shown(70.0)
    withdrawn.wrote(70.0, None)
    withdrawn.withdrawn(70.0, partial(_shows(None), "temperature"))
    assert withdrawn.record() == [[70.0, 0]]
    refused = _shown(70.0)
    refused.wrote(70.0, None)
    refused.refused(70.0)
    assert refused.record() == [[70.0, 0]]
    # Two writes, one refused: the other is still waited on.
    twice = _shown(70.0)
    twice.wrote(70.0, None)
    twice.wrote(70.0, None)
    twice.withdrawn(70.0, partial(_shows(None), "temperature"))
    assert twice.record() == [[70.0, 0], [70.0, 1]]


def test_a_lost_write_of_the_shown_value_leaves_the_shown_entry_when_its_wait_ends() -> None:
    memory = _shown(70.0)
    memory.wrote(70.0, None)
    memory.wrote(70.0, None)
    memories = {"temperature": memory}
    assert head_writes.writes_expired(memories, "temperature", 70.0, shows=_shows(None)) is True
    assert memory.record() == [[70.0, 0]]
    assert head_writes.writes_outstanding(memories, "temperature") == ()


def test_a_report_of_the_shown_value_counts_off_one_copy_of_the_write_after_it() -> None:
    memory = _shown(70.0)
    memory.wrote(70.0, None)
    memory.wrote(70.0, None)
    memory.caught_up(70.0)
    assert memory.record() == [[70.0, 0], [70.0, 1]]
    # A report that did not move the setpoint shows nothing new.
    memory.caught_up(70.0, moved=False)
    assert memory.record() == [[70.0, 0], [70.0, 1]]
    memory.caught_up(70.0)
    assert memory.record() == [[70.0, 0]]
    memory.caught_up(70.0)
    assert memory.record() == [[70.0, 0]]


def test_a_value_the_head_shows_goes_first_with_no_copy_and_its_writes_still_to_come_after_it() -> None:
    """Review 11 check, added A, on the memory: once the head shows a value, it is first with no
    copy, so a write of it still waited on is never read as a write the head never showed."""
    blank = HeadWriteMemory(8, apart=True)
    blank.wrote(70.0, None)
    blank.wrote(70.0, None)
    assert blank.record() == [[None, 0], [70.0, 2]]
    blank.caught_up(70.0)
    assert blank.record() == [[70.0, 0], [70.0, 1]]
    assert head_writes.writes_expired({"temperature": blank}, "temperature", 70.0, shows=_shows(None)) is True
    assert blank.record() == [[70.0, 0]]
    passed = HeadWriteMemory.restored(8, [[68.0, 0], [70.0, 2], [72.0, 1]])
    assert passed is not None
    passed.keep_apart()
    passed.caught_up(70.0)
    assert passed.record() == [[70.0, 0], [70.0, 1], [72.0, 1]]
    passed.withdrawn(70.0, partial(_shows(None), "temperature"))
    assert passed.record() == [[70.0, 0], [72.0, 1]]


def test_a_call_with_the_shown_setpoint_while_the_head_shows_none_keeps_the_shown_entry() -> None:
    memories = {"temperature": _shown(70.0)}
    counted = remember_writes(
        memories, {"hvac_mode": "heat", "temperature": 70.0}, mode="off",
        attributes={"temperature": None}, grid=PLAIN, size=8, apart=("temperature",),
    )
    assert counted == {"hvac_mode": "heat", "temperature": 70.0}
    assert memories["temperature"].record() == [[70.0, 0], [70.0, 1]]
    # Only the fields named keep them apart: a new memory of the mode merges, as on main.
    modes = {"hvac_mode": HeadWriteMemory.restored(8, [["heat", 0]])}
    remember_writes(
        modes, {"hvac_mode": "heat"}, mode="unavailable", attributes={}, grid=PLAIN, size=8,
        apart=("temperature",),
    )
    assert modes["hvac_mode"] is not None and modes["hvac_mode"].record() == [["heat", 1]]
    fresh: dict[str, HeadWriteMemory] = {}
    remember_writes(
        fresh, {"hvac_mode": "heat", "temperature": 70.0}, mode=None, attributes=None,
        grid=PLAIN, size=8, apart=("temperature",),
    )
    fresh["temperature"].caught_up(70.0)
    fresh["hvac_mode"].caught_up("heat")
    remember_writes(
        fresh, {"hvac_mode": "heat", "temperature": 70.0}, mode=None, attributes=None,
        grid=PLAIN, size=8, apart=("temperature",),
    )
    assert (fresh["temperature"].record(), fresh["hvac_mode"].record()) == (
        [[70.0, 0], [70.0, 1]], [["heat", 1]],
    )
    shows = partial(head_writes.field_shows, "off", {"temperature": None}, PLAIN)
    head_writes.writes_withdrawn(memories, {"temperature": 70.0}, shows=shows)
    assert memories["temperature"].record() == [[70.0, 0]]


# Review 12. The memory of the parked setpoint (``apart``) on a head whose grid is not the house's
# (finding 1), and the reading of a record an earlier version saved (finding 4): such a memory
# records a write into an empty memory while the head shows no setpoint behind a blank entry
# (None: the head showed nothing), so a record whose first entry counts a copy is always main's,
# where that shape is the shown value with a write of it still to come.


def test_a_report_on_the_head_grid_counts_off_a_write_of_the_shown_value_after_it() -> None:
    """Finding 1: 21.0 °C on a 0.5 °C head reads 69.8 °F; MXZ writes 70 °F. The head's report of
    69.8 is MXZ's write of 70 landing, so the write's copy is counted off."""
    assert CN105.already_at(69.8, 70.0) is True
    memory = HeadWriteMemory(8, apart=True)
    memory.seen(69.8)
    assert memory.wrote(70.0, None, CN105.already_at) is True
    assert memory.record() == [[69.8, 0], [70.0, 1]]
    memory.caught_up(69.8, CN105.already_at)
    assert memory.record() == [[69.8, 0]]
    assert head_writes.writes_outstanding({"temperature": memory}, "temperature") == ()


def test_a_write_still_to_come_after_such_a_report_keeps_the_value_it_was_written_as() -> None:
    """Finding 1, two writes of 70 °F: one shows as 69.8, the other is still to come under 70.0,
    the value the parked setpoint guard times its echo wait by."""
    memory = HeadWriteMemory.restored(8, [[69.8, 0], [70.0, 2]])
    assert memory is not None
    memory.keep_apart()
    memory.caught_up(69.8, CN105.already_at)
    assert memory.record() == [[69.8, 0], [70.0, 1]]
    assert head_writes.writes_outstanding({"temperature": memory}, "temperature") == (70.0,)
    # A report that did not move the setpoint shows nothing new.
    memory.caught_up(69.8, CN105.already_at, moved=False)
    assert memory.record() == [[69.8, 0], [70.0, 1]]


def test_any_other_memory_reads_a_report_on_the_head_grid_as_main_does() -> None:
    """Only the parked setpoint's memory folds such a write: a default memory leaves it, as main
    does."""
    memory = HeadWriteMemory.restored(8, [[69.8, 0], [70.0, 1]])
    assert memory is not None
    memory.caught_up(69.8, CN105.already_at)
    assert memory.record() == [[69.8, 0], [70.0, 1]]


def test_a_write_into_an_empty_memory_while_the_head_shows_nothing_is_recorded_behind_a_blank_entry() -> None:
    memory = HeadWriteMemory(8, apart=True)
    assert memory.wrote(70.0, None) is True
    assert memory.record() == [[None, 0], [70.0, 1]]
    assert memory.values == (70.0,)
    assert memory.own(70.0) is True
    assert head_writes.writes_outstanding({"temperature": memory}, "temperature") == (70.0,)
    # A rewrite is one more copy of it.
    assert memory.wrote(70.0, None) is True
    assert memory.record() == [[None, 0], [70.0, 2]]
    # The store keeps it as it is, and a restored memory of the parked setpoint reads it so.
    restored = HeadWriteMemory.restored(8, memory.record())
    assert restored is not None
    restored.keep_apart()
    assert restored.record() == [[None, 0], [70.0, 2]]
    # The head shows it: it is what the head shows, its other copy still to come.
    memory.caught_up(70.0)
    assert memory.record() == [[70.0, 0], [70.0, 1]]


def test_a_blank_entry_is_never_a_value_and_goes_with_the_unshown_write_after_it() -> None:
    withdrawn = HeadWriteMemory(8, apart=True)
    withdrawn.wrote(70.0, None)
    withdrawn.withdrawn(70.0, partial(_shows(None), "temperature"))
    assert withdrawn.record() == []
    expired = HeadWriteMemory(8, apart=True)
    expired.wrote(70.0, None)
    assert head_writes.writes_expired({"temperature": expired}, "temperature", 70.0, shows=_shows(None)) is True
    assert expired.record() == []
    # A report of a person's setpoint replaces it, the write still to come.
    seen = HeadWriteMemory(8, apart=True)
    seen.wrote(70.0, None)
    seen.caught_up(66.0, PLAIN.already_at)
    assert seen.record() == [[None, 0], [70.0, 1]]
    seen.seen(66.0)
    assert seen.record() == [[66.0, 0], [70.0, 1]]
    # A write while the head shows a setpoint puts that first, as before.
    shown = HeadWriteMemory(8, apart=True)
    shown.wrote(70.0, None)
    shown.wrote(72.0, 68.0, PLAIN.already_at)
    assert shown.record() == [[68.0, 0], [70.0, 1], [72.0, 1]]
    # Nothing compares with it.
    assert not HeadWriteMemory.restored(8, [[None, 0], [70.0, 1]]).own(None)  # type: ignore[union-attr]


def test_a_blank_entry_is_restored_only_first_with_no_copy_and_before_an_unshown_write() -> None:
    assert HeadWriteMemory.restored(8, [[None, 0]]) is None
    assert HeadWriteMemory.restored(8, [[None, 0], [70.0, 0]]) is None
    assert HeadWriteMemory.restored(8, [[None, 1], [70.0, 1]]) is None
    assert HeadWriteMemory.restored(8, [[70.0, 0], [None, 0]]) is None
    assert HeadWriteMemory.restored(8, [[None, 0], [None, 0], [70.0, 1]]) is None


def test_a_record_whose_first_entry_counts_a_copy_is_read_as_the_shown_value_with_its_writes_to_come() -> None:
    """Finding 4. Main merges a write of the shown value into the shown entry, so its record of a
    shown 70 with a write of it still to come is ``[[70, 1]]``. The parked setpoint's memory never
    keeps that shape (a write into an empty memory follows a blank entry), so a restored record in
    it is main's, and is read as main reads it: 70 shown, one write of it to come. Taken back,
    the write goes and the 70 stays."""
    memory = HeadWriteMemory.restored(8, [[70.0, 1]])
    assert memory is not None
    memory.keep_apart()
    assert memory.record() == [[70.0, 0], [70.0, 1]]
    assert head_writes.writes_expired({"temperature": memory}, "temperature", 70.0, shows=_shows(None)) is True
    assert memory.record() == [[70.0, 0]]
    later = HeadWriteMemory.restored(8, [[70.0, 2], [68.0, 1]])
    assert later is not None
    later.keep_apart()
    assert later.record() == [[70.0, 0], [70.0, 2], [68.0, 1]]
    later.withdrawn(70.0, partial(_shows(None), "temperature"))
    later.withdrawn(70.0, partial(_shows(None), "temperature"))
    assert later.record() == [[70.0, 0], [68.0, 1]]


def test_a_full_memory_of_the_parked_setpoint_keeps_what_the_head_showed() -> None:
    """Full, a write drops the oldest write, not the shown entry: the first entry never counts a
    copy, so it is never taken for a write the head never showed."""
    memory = HeadWriteMemory(3, apart=True)
    memory.seen(68.0)
    for value in (70.0, 72.0, 74.0):
        memory.wrote(value, None)
    assert memory.record() == [[68.0, 0], [72.0, 1], [74.0, 1]]
    # With nothing shown, the oldest write is first, and goes as on main.
    blank = HeadWriteMemory(3, apart=True)
    for value in (70.0, 72.0, 74.0, 76.0):
        blank.wrote(value, None)
    assert blank.record() == [[None, 0], [72.0, 1], [74.0, 1], [76.0, 1]]
    restored = HeadWriteMemory.restored(3, blank.record())
    assert restored is not None and restored.record() == blank.record()
