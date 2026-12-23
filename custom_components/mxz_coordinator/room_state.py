"""Each room's state, kept by the coordinator in one store per entry.

What a reload, a restart or a crash must not change: each room's target, Heat to and Cool to,
drift override, enable, hands-off release, the mark that a disable was MXZ's mirror of an off
at the head, the mark that a person's turn-on waits in its adopt hold, and last good reading
(``rooms``), the Coordinator, eco and lockout
switches (``switches``), each head's fan hold and echo memory (``fan``), a disabled room's
floor run (``floor``), the shared mode and its last change (``mode``), each door/window
pause (``openings``) and each head's memory of MXZ's mode and setpoint writes, which a head
can still show after a restart (``head_write_state``). Each section is its owner's record, by head where it is per room: a
reorder moves a room's slot, never its head. The file also holds when it was taken
(``saved_at``, wall clock), the unit its temperatures are in (``unit``), and that its fan records
keep the writes a head has yet to show (``fan_queues``, below). A start reads it as a
``resume.SavedState``; the section names are ``resume``'s, which reads them.

A change is written at once, so a crash loses only a write still on its way to disk; HA's
``Store`` folds changes made together into one write. Each room's last good reading rides in
``rooms`` too (a start with no usable reading holds it, ``logic.dropout_hold``); a change of it
alone is written without moving ``saved_at`` (``RoomStateStore.track``), and not at once: once,
``READINGS_SAVE_DELAY`` after the first refresh with a change, with the newest reading.
Reports update the snapshot even between refreshes. If a reload or clean shutdown comes
before the refresh can start a batch, ``retire`` or ``async_final_write`` hands that snapshot
to the store. Writing every report to disk would rewrite the file every few seconds. Any
other change is written at once and carries the newest reading with it, and a reading never
moves a write already waiting; Home Assistant writes a reading still waiting when it stops, and
serves it to a reload's start, so only a crash can lose up to that delay of it. One reading
does not wait: the report that ends a loss a start held (``logic.SensorDropout.reading``,
``changed(at_once=True)``). The next start decides on it whether the loss it finds is a new one
with its own startup hold, so a crash must not lose it. The mode and
door/window records are written even when the rest is unchanged (``save_now``): a head is only sent what the record
already holds. Another section is one more ``track`` call and one more read at the start.

For one release the old channels stay current, so an earlier release finds its own data after
a rollback: the mode and door/window records are also written to their own files at the same
moments as before, and the entities keep their restore data. A start reads those as well
(docs/MIGRATION.md).
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from homeassistant.const import UnitOfTemperature
from homeassistant.core import Event, HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .const import DOMAIN
from .logic import finite_number
from .resume import SavedState

_LOGGER = logging.getLogger(__name__)

ROOM_STATE_VERSION = 1
# How long a change of readings alone waits to be written (module docstring): at most one such
# write per five minutes, and a reading at most this old after a crash.
READINGS_SAVE_DELAY = 300.0
SAVED_AT_KEY = "saved_at"
UNIT_KEY = "unit"
# True in every store this release writes: each head's fan record keeps the writes the head has
# yet to show (fan_latch.FanRecord.queue), so a record with no such list had none. A release
# before those lists wrote no such key, and its records say nothing of them
# (resume.SavedState.fan_queues). An earlier release that reads this store skips the key, and
# its own next write leaves it out, so a start after a rollback reads that release's records
# as what they are.
FAN_QUEUES_KEY = "fan_queues"
_UNITS = (UnitOfTemperature.CELSIUS, UnitOfTemperature.FAHRENHEIT)


def _room_state_store(hass: HomeAssistant, entry_id: str) -> Store[dict[str, Any]]:
    """This entry's store, one instance per Home Assistant run.

    Shared by every coordinator incarnation of the entry, so a reload reads a
    write that is still waiting (Store serves pending data).
    """
    stores: dict[str, Store[dict[str, Any]]] = hass.data.setdefault(
        f"{DOMAIN}_room_state_stores", {}
    )
    if entry_id not in stores:
        stores[entry_id] = Store(hass, ROOM_STATE_VERSION, f"{DOMAIN}.{entry_id}.room_state")
    return stores[entry_id]


async def async_load_room_state(hass: HomeAssistant, entry_id: str) -> SavedState:
    """The entry's room state; empty when there is none or none of it is readable."""
    try:
        stored = await _room_state_store(hass, entry_id).async_load()
    except (HomeAssistantError, NotImplementedError) as err:
        _LOGGER.warning(
            "MXZ: the room state store can't be read (%s), perhaps because a later release "
            "wrote it; this one neither reads nor writes it, and rooms resume from Home "
            "Assistant's restore data",
            err,
        )
        return SavedState(readable=False)
    if not isinstance(stored, dict):
        return SavedState()
    saved_at: Any = stored.get(SAVED_AT_KEY)
    unit = stored.get(UNIT_KEY)
    return SavedState(
        saved_at=float(saved_at) if finite_number(saved_at) else None,
        unit=unit if unit in _UNITS else None,
        sections={
            key: value for key, value in stored.items()
            if key not in (SAVED_AT_KEY, UNIT_KEY) and isinstance(value, dict)
        },
        fan_queues=stored.get(FAN_QUEUES_KEY) is True,
    )


async def async_remove_room_state(hass: HomeAssistant, entry_id: str) -> None:
    """Delete a removed entry's room state; a re-added entry starts with none."""
    await _room_state_store(hass, entry_id).async_remove()
    hass.data.get(f"{DOMAIN}_room_state_stores", {}).pop(entry_id, None)


class RoomStateStore:
    """Writes every section's record when one changes.

    Nothing is written before ``go_live`` (the start has settled every value)
    or after ``retire``.
    """

    def __init__(
        self, hass: HomeAssistant, entry_id: str, unit: str, *, writable: bool = True
    ) -> None:
        self._store = _room_state_store(hass, entry_id)
        self._unit = unit
        self._writable = writable
        self._sections: dict[str, Callable[[], dict[str, Any] | None]] = {}
        self._stamped: dict[str, Callable[[dict[str, Any]], dict[str, Any]]] = {}
        self._legacy: dict[str, Store[dict[str, Any]]] = {}
        self._live = False
        self._retired = False
        self._now: set[str] = set()
        self._last: dict[str, Any] | None = None
        self._last_stamped: dict[str, Any] | None = None
        self._saved_at: float | None = None
        # A write is waiting to land (``_write``).
        self._write_due = False
        # A report arrived before the refresh that starts a reading batch.
        self._staged = False

    def track(
        self,
        name: str,
        record: Callable[[], dict[str, Any] | None],
        legacy: Store[dict[str, Any]] | None = None,
        *,
        stamped: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
    ) -> None:
        """Keep ``record()`` as section ``name``; None leaves the section out.

        ``legacy`` is the section's own file from before this store, kept current
        by ``save_now`` for one release. ``stamped`` gives the part of the record
        whose change moves ``saved_at`` (None: all of it). ``saved_at`` is what a
        start weighs against an entity's restore data (``SavedState.outranks``), so
        a value with no restore data of its own, like a room's last good reading,
        is written when it changes but leaves the store as old as the values that
        have some.
        """
        self._sections[name] = record
        if legacy is not None:
            self._legacy[name] = legacy
        if stamped is not None:
            self._stamped[name] = stamped

    def go_live(self) -> None:
        """The start is done: write what it settled, and every change from now on.

        A section the start already changed (the shared mode, when restore data
        was newer than its record) is written at once.
        """
        if self._retired:
            return
        self._live = True
        if not self._now:
            self.changed()
        for name in sorted(self._now):
            self.save_now(name)
        self._now.clear()

    def retire(self) -> None:
        """This coordinator is unloaded or replaced: it writes nothing more.

        A write already waiting still lands, with what it was given.
        """
        if self._staged:
            # The replacement coordinator reads this pending write on reload.
            self._write(READINGS_SAVE_DELAY)
        self._live = False
        self._retired = True

    def stage_reading(self) -> None:
        """Refresh the snapshot immediately. Leave the batch timer to the normal refresh."""
        self._save(force=False, stage=True)

    async def async_final_write(self, _event: Event) -> None:
        """HA flushes scheduled writes itself. Save a report still waiting for its first batch."""
        if self._staged:
            self._staged = False
            await self._store.async_save(self._data())

    def changed(self, *, at_once: bool = False) -> None:
        """Something may have changed: write it if it did. With ``at_once`` a change of
        readings alone is written now, still without moving ``saved_at`` (module docstring)."""
        self._save(force=False, at_once=at_once)

    def save_now(self, name: str) -> None:
        """Section ``name`` changed: write it with its own file, whatever else changed.

        Before ``go_live`` it is written when the start is done.
        """
        if not self._live:
            if not self._retired:
                self._now.add(name)
            return
        if (legacy := self._legacy.get(name)) is not None and (
            data := self._sections[name]()
        ) is not None:
            legacy.async_delay_save(lambda: data, 0)
        self._save(force=True)

    def record(self) -> dict[str, Any]:
        """Every section's record as it stands."""
        return {
            name: value for name, read in self._sections.items()
            if (value := read()) is not None
        }

    def _save(self, *, force: bool, stage: bool = False, at_once: bool = False) -> None:
        if not self._live or not self._writable:
            return
        record = self.record()
        if record == self._last and not force and not self._staged:
            return
        self._last = record
        stamped = {
            name: self._stamped[name](value) if name in self._stamped else value
            for name, value in record.items()
        }
        if force or self._saved_at is None or stamped != self._last_stamped:
            self._saved_at = dt_util.utcnow().timestamp()
            self._last_stamped = stamped
            self._write(0)
        elif at_once:
            self._write(0)
        elif not self._write_due:
            if stage:
                self._staged = True
            else:
                self._write(READINGS_SAVE_DELAY)

    def _write(self, delay: float) -> None:
        """Write the record ``delay`` from now, as it stands when the write lands.

        Only one write waits at a time. A change that moves ``saved_at`` brings it forward to now;
        a change of readings alone leaves a waiting write where it is, since that write carries
        the newest reading, so it never pushes back a change still on its way to disk (module
        docstring).
        """
        self._staged = False
        self._write_due = True
        self._store.async_delay_save(self._data, delay)

    def _data(self) -> dict[str, Any]:
        self._write_due = False
        return {
            SAVED_AT_KEY: self._saved_at, UNIT_KEY: self._unit, FAN_QUEUES_KEY: True,
            **(self._last or {}),
        }
