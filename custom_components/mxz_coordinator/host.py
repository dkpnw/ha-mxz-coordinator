"""What every controller split out of the coordinator reaches it for.

Each controller declares its own Protocol on top of this one, naming the rest of
the coordinator members it uses. mypy checks that the coordinator satisfies each.
``HeadCommands`` is the part of the delivery queue a lower controller sends through.
``Effect`` is one thing a compute decided that reaches outside MXZ's memory.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Protocol

from homeassistant.core import HomeAssistant

from .clock import Clock

# A notice, a head command, a store write or a repair issue that a compute
# decided. The compute only collects them; the coordinator makes them right
# after it, in the order they were decided, before the plan's own commands.
type Effect = Callable[[], object]


class ControllerHost(Protocol):
    """Home Assistant, the clock, and the coordinator's notices, redraws and recomputes.

    ``clock`` reads monotonic seconds and holds every wait the controller arms.

    ``retired``: the coordinator was unloaded or replaced, so it writes nothing.
    ``redraw_rooms`` re-renders the room surfaces with no decision.
    ``async_refresh_now`` recomputes at once; ``async_request_refresh`` asks for
    the ordinary debounced recompute. ``wake`` is a wakeup of this name running:
    it asks for what ``timing.WAKEUPS`` says.
    """

    hass: HomeAssistant
    clock: Clock
    retired: bool

    async def notify(self, message: str, target: str | None = None) -> None: ...
    def redraw_rooms(self) -> None: ...
    def wake(self, name: str) -> None: ...
    async def async_refresh_now(self) -> None: ...
    async def async_request_refresh(self) -> None: ...


class HeadCommands(Protocol):
    """Sends a head one climate service call, in turn with MXZ's own commands to it.

    ``manual``: a person's command, which disowns what MXZ's running command
    to that head has not sent yet. ``kind``: what sends it, for the record of MXZ's
    writes (``head_writes.WRITE_KINDS``). A head's refusal raises ``HomeAssistantError``.
    """

    async def async_send(
        self, climate_id: str, service: str, payload: dict[str, Any], *, manual: bool = False,
        kind: str = "delivery",
    ) -> None: ...
