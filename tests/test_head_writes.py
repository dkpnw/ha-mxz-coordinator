"""head_writes.py called directly: no pytest-homeassistant.

MXZ's memory of its own mode and setpoint writes, field by field: what a head shows for a
field, how a report compares with a write (the mode as it is, a setpoint on the head's grid),
and the three moments the memory changes (a write going out, a report, a person's change the
adopt hold took). Each expectation is worked by hand from invented values.
"""

from __future__ import annotations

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


# Review fix 8: a value whose write can no longer land (``ParkedSetpointGuard.due``) has every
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
