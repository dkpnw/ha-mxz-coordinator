# Leave the head on at target

A room with Leave the head on at target (beta) on, and a local ESPHome head with one setpoint
that reports its `hvac_action`, keeps its head on in heat or cool at the room's target when its
run ends, instead of parking it. MXZ hands the fan back to auto and sends nothing more, and the
room's thermostat shows the head's own action. A setpoint pressed at the head becomes the room's
target. A reload sends the head nothing. A flip of the shared mode parks the head like any
other, and it stays parked until the room's next run ends.

## Sub-features

- `left-on` the run ends at target with the head still in heat at the target; one fan write.
- `tile-follows-head` the thermostat's `hvac_action` is the head's (`idle`, then `heating`).
- `wall-press` a setpoint pressed at the head is adopted; `target_source` is `head`.
- `reload-quiet` a reload finds the head left on and sends it nothing.
- `flip-parks` a flip to cool parks the head off; nothing relights it.

## How to get to it (user POV)

- Configure → Rooms → the room: turn on Leave the head on at target (shown only for an
  eligible head). Then watch the room's head, its thermostat and its row in
  `sensor.mxz_coordinator_plan` (`left_alone`, `leave_alone_status`).

## Driving it with pytest-homeassistant-custom-component

Preconditions:

- `tests/left_on.py` `house` (two rooms in °C at 21, the first with the option, heads
  `LeftOnHead` registered on ESPHome, idle action Dry the coil then off). Rooms here start at
  21 °C, not 70.
- Journey: `journeys/test_left_on_at_target.py`
  `test_a_head_left_on_at_target_holds_the_room_until_the_house_flips`.

- **Setup.** The first row's `leave_alone_status` is `parked`; the second row has no
  leave-alone fields.
- **Run.** The first room reads 18: its head is sent heat.
- **Left on.** It reads 21 again: the row is `satisfied`, `left_alone: heat`,
  `leave_alone_status: left_alone`; the head shows heat at 21; the only head call is
  `climate.set_fan_mode`; the thermostat's `hvac_action` is `idle`.
- **Head runs.** The head reports `heating`: the thermostat shows `heating`; no head call.
- **Wall press.** 21.5 pressed at the head, held past the adopt delay: the row's target is
  21.5 with `target_source: head`, still left on; no mode or setpoint call.
- **Reload.** The row is still `left_alone: heat`; no head call.
- **Flip.** The second room reads 24: the shared mode is cool, the first head is off and its
  row `parked`. The second room back at 21: the first head stays off.
- **Proof.** The transcript under `<clock>/leave-head-on-at-target/`.

## Gotchas

- The heads are invented. How a real head idles in cool at its own thermostat has not been
  measured; nothing here says it has.
- `LeftOnHead.run` sets what the head reports as its action; it does not change the room
  sensor. The per-head overrun check needs both, and is in `tests/test_leave_alone.py`.
- The journey keeps Accept changes made at the head on (the default); with it off, a wall
  press is written over as during a run.
