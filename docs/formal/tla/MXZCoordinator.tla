--------------------------- MODULE MXZCoordinator ---------------------------
(***************************************************************************)
(* The coordinator's cool/heat arbitration, the hold between mode changes, *)
(* the door/window pause, the manual fan hold, and what comes back after a *)
(* reload, restart or crash, as one machine.                               *)
(*                                                                         *)
(* docs/formal/STATECHART.md is the same machine as a chart, and           *)
(* docs/formal/README.md says what is and isn't modeled. Every action      *)
(* names the code it stands for, under custom_components/mxz_coordinator/. *)
(* verification/modehold/MXZModeHold.tla goes deeper on one part: hands-   *)
(* off votes, wall-clock steps across restarts and finish-first's wait     *)
(* clock. None is repeated here: a waiting call may cut in at any Decide   *)
(* (see DecideAs).                                                         *)
(*                                                                         *)
(* Decide is one MXZCoordinator._compute plus its _apply, taken as a step. *)
(* With WithSplit, Decide is the compute and the mode's record, with no    *)
(* await between them as in _apply, and each head's command is its own     *)
(* later step (Deliver, Refuse), so inputs and starts can land between.    *)
(* WithAdopt adds room 1's setpoint as the head shows it and the changes   *)
(* made at the head (Accept changes made at the head).                     *)
(* Time is whole ticks on one clock. Rooms are in priority order, enabled, *)
(* with Allowed drift 1 and Mode switch threshold 3 as multiples of one    *)
(* reading position (see Demand and Engage). Room 1 is the room with the   *)
(* door/window and the fan under study: FanHold's rung, latch and echo     *)
(* memory (FanEcho) and the door/window records (OpeningPause) are         *)
(* per head and never read another head's.                                 *)
(* WithLeave (ci-leave) gives every room Leave the head on at target; see  *)
(* `alone` and Decide.                                                     *)
(***************************************************************************)
EXTENDS Integers, Sequences

CONSTANTS
    H,            \* mode_hysteresis, ticks (> 0)
    MaxReal,      \* the model ends time here
    Rooms,        \* coordinated rooms
    Readings,     \* the reading positions a room can be at (see Demand and Engage)
    Resting,      \* resting_mode_bias: "last", "cool" or "heat"
    OpenDelay,    \* zone.opening_open_delay, ticks
    CloseDelay,   \* zone.opening_close_delay, ticks
    FanMaxIdx,    \* the ladder index of fan_boost_max: rungs above it are never written
    WithFan,      \* a person can touch room 1's fan
    WithLag,      \* room 1's head reports a fan write later, not at once
    WithWindow,   \* room 1 has the door/window pause
    WithSelect,   \* a person picks the shared mode
    WithReload,   \* a config entry reload
    WithRestart,  \* Home Assistant stops, a person may touch the fan, it starts
    WithCrash,    \* Home Assistant dies without its stop
    WithSplit,    \* the heads' commands are steps after the decision, and can be refused
    WithAdopt,    \* room 1's setpoint, a lagging head, and changes made at the head
    QueueMax      \* WithAdopt: MXZ's setpoint writes a head can be behind by

None == "none"
\* "No time": no record, no stamp. Outside every time the model reaches.
NoTime == -1000
NoIdx == -1
Modes == {"cool", "heat"}
RoomIds == 1..Rooms
\* What a config's Readings can be (a .cfg file can't write a negative number).
AllReadings == {-3, -2, -1, 1, 2, 3}
CoolingReadings == {1, 2, 3}
FarReadings == {-3, -1, 1, 3}
FarCooling == {3}
Rungs == <<"r0", "r1", "r2">>    \* one head's fan ladder (fan_ladder.FanLadder), cut to three rungs
RungSet == {"r0", "r1", "r2"}
Tokens == {"auto"} \cup RungSet
RungIdx(t) == CASE t = "r0" -> 0 [] t = "r1" -> 1 [] t = "r2" -> 2
Min(a, b) == IF a < b THEN a ELSE b
Max(a, b) == IF a > b THEN a ELSE b

\* What a door/window reads, and the states of logic.opening_state.
Closed == "closed"     Opening == "opening"     Paused == "paused"
Closing == "closing"   Overridden == "overridden"
OpeningStates == {Closed, Opening, Paused, Closing, Overridden}
PausedStates == {Paused, Closing}   \* const.OPENING_PAUSED_STATES

\* A person's standing fan pick, by how the code can read it.
\*   strict    the rule binds with no exception
\*   echo      one of the last two speeds commanded, or an older write while the head
\*             hasn't reported the last one (the known exception)
\*   outage    made before MXZ read it, across a stop or before the first read
\*   crash     a crash came before the hold's record reached disk
\*   seed      made with no command memory (the seed's documented adoption)
\*   inflight  a Fan auto off with a write of MXZ's already sent, which can still land
PickKinds == {"strict", "echo", "outage", "crash", "seed", "inflight"}

\* WithAdopt: setpoints as three values. A person sets 1 or 2 as the room's target in
\* Home Assistant; 3 is pressed only at the head, so a target of 3 was adopted.
Targets == {1, 2}
Setpoints == {1, 2, 3}
\* WithGiveUp: a head that shows no setpoint (an ESPHome head before its first climate state, or
\* one that blanks it while off) shows NoSp, which is no setpoint and no write's value.
NoSp == 0
\* A head MXZ parks with a setpoint: refused setpoint calls, each value's echo wait (no write of
\* it can land after it ends), the step that then takes back its copies and forgets it, and a
\* head that shows no setpoint until its first report (NoSp). Off
\* here; ci-adopt-giveup turns it on (its CONSTANTS say WithGiveUp <- On), so ci-adopt and
\* ci-adopt-restart stay the machine they were.
WithGiveUp == FALSE
On == TRUE
\* Leave the head on at target, for every room (planner.decide, planner.may_leave,
\* planner.left_alone). A room whose own run in the shared mode ends with its head showing that
\* mode, or whose head a resumed start finds on in that mode with the room satisfied, is left
\* alone in it: its head stays in the mode, idling at its own thermostat, and the room asks
\* nothing of arbitration. A pause, a flip, a call or a run takes it out and parks the head; after
\* a park it waits for its next run to end. A person's fan_only at the head takes it out too
\* (planner.keeps_fan_only keeps that pick, which the idle action here, fan_only, already is).
\* The state is in memory only: a start forgets it, and the start's seed reads a left-on head's
\* run from its own action, running or idling (_seed_latch). Off here; ci-leave turns it on (its
\* CONSTANTS say WithLeave <- On), so every other config stays the machine it was. Hands-off
\* votes, and so the stamp of a votes-only flip that reverses a left-alone head
\* (ReversalStamped), are verification/modehold/MXZModeHold.tla's.
WithLeave == FALSE
WriteKinds == {"mxz", "start", "echo", "seen", "forgot"}

VARIABLES
    real, boot,         \* true time, this coordinator's start
    pos,                \* each room's reading: see Demand, Engage, FanDelta
    latch,              \* coordinator._engage_latch: "", "cool" or "heat"
    head,               \* each head's hvac mode
    mode,               \* coordinator.current_shared_mode
    stamp,              \* coordinator._last_mode_change_ts, or NoTime
    storedMode,         \* the Store record's mode, or None
    storedStamp,        \* the Store record's change time, or NoTime
    restoredOn,         \* coordinator._restored_coordinator_on
    \* Room 1's fan.
    fanShown,           \* the fan_mode its head reports
    fanSent,            \* a write the head hasn't reported yet, or None (WithLag)
    fanCmd, fanPrev,    \* FanEcho.last, FanEcho.prior, or None
    fanOlder,           \* FanEcho.older, as a set: it never repeats a speed
    fanIdx,             \* FanHold._idx, or NoIdx
    fanLatched,         \* FanHold._latched
    fanRestore,         \* FanHold._restore: None, "held" or "free"
    saved,              \* the fan record a start reads (room state store); has = FALSE: none yet
    \* Room 1's door/window (openings.OpeningPause).
    winRead,            \* "open", "closed" or None (unavailable)
    winChanged,         \* when that reading began
    winState,           \* record["state"]
    winOverride,        \* record["override"]: None, "switch" or "manual"
    storedWin,          \* the store's state
    storedOverride,     \* the store's override
    \* Ghosts: what the world knows, not the code.
    lastChange,         \* when the last real mode change happened, or NoTime
    decided,            \* the step just taken was a Decide
    pick, pickKind,     \* a person's standing pick (None: none), and its kind
    pickSeen,           \* a Decide has read it
    gesture,            \* a person has touched the fan since it last read auto
    flipInDwell,        \* a Decide changed the mode inside the hold
    flipLate,           \* a Decide held the mode with the hold over and only the other mode called, no run waited for
    fanOverwritten,     \* MXZ wrote over a strict pick
    exceptionLost,      \* MXZ wrote over a pick the exceptions cover
    falseHold,          \* a live read latched with no gesture, the head at most one write behind
    twoBehind,          \* MXZ sent a second, different fan before the head reported the first
    falseHoldTwoBehind, \* the same latch with the head two or more writes behind (F1, fixed)
    restoreBroken,      \* a start brought back something other than what was running
    pauseBroken,        \* a paused room's head got a fan write, or its call counted
    overrideBroken,     \* a live override was parked or dropped with the window not closed
    \* WithSplit: the apply in flight (_apply's queued deliveries).
    phase,              \* "idle", or "applying" while a command is still to go
    want,               \* each head's command in the apply (logic.head_action)
    left,               \* the heads whose command hasn't run yet
    refused,            \* the heads whose command raised in the last apply
    fresh,              \* no input since the decision: the apply is current
    picked,             \* ghost: a person picked a mode since the decision
    trailing,           \* ghost: a head was sent a direction the record doesn't hold
    cutShort,           \* ghost: a start landed inside an apply
    \* WithAdopt: room 1's setpoint.
    target,             \* the room's target (its number entity)
    spShown,            \* the setpoint the head shows
    spQueue,            \* MXZ's writes the head hasn't shown yet, oldest first, with ghost kinds
    spMem,              \* logic.HeadWriteMemory for it, in hass.data: oldest first
    holding,            \* the adopt hold is armed (the clock's heal wait, kind "adopt")
    quiet,              \* coordinator._startup_quiet
    shownKind,          \* ghost: while a hold counts, what put spShown there: "person", or a
                        \* queued write's kind. Only AdoptFires reads it, and only Report arms a
                        \* hold, setting it, so with no hold it is dead and kept at "person".
    adopted,            \* ghost: the kinds of MXZ's own writes the target took. "echo" and
                        \* "seen" are read only with pressedQueued FALSE (QueuedWriteKept), so once
                        \* it is TRUE they are dead and not kept.
    writeInHold,        \* ghost: MXZ wrote room 1's setpoint while a hold counted
    pressedQueued,      \* ghost: a person pressed a value MXZ still had queued at the head
    \* WithGiveUp: a head MXZ parks with a setpoint (ParkedSetpointGuard.watch).
    spDue,              \* values whose echo wait has ended, not yet expired (ParkedSetpointGuard.lapsed)
    stolen,             \* ghost: a press of such a value was read as MXZ's own
    pressedUnqueued,    \* ghost: a press of a value the memory holds as to come, not queued
    spBlank,            \* ghost: values MXZ wrote while the head showed no setpoint and the memory
                        \* held no entry of, not shown since and still in the memory
    shownLost,          \* ghost: a refusal or an echo wait's end took the value the head showed
    \* Ghosts for a refused call (WithGiveUp), which on an ESPHome head never went out.
    refusedKept,        \* a refused call left a copy in the memory (main's store rule broken)
    onlyRefused,        \* values the memory holds only for refused calls, not shown since
    refusedStolen,      \* a press of such a value was read as MXZ's own
    pressedRefused,     \* a person pressed such a value
    \* WithLeave: Leave the head on at target, in memory only (`left` is the apply's heads).
    alone,              \* each room: the mode it is left alone in, or None (Decision.left_alone)
    resumed,            \* each room: a start's seed is read at the next Decide
    parked,             \* ghost: each room's head was parked by MXZ and no person turned it on since
    aloneWoke,          \* ghost: a Decide left alone a room whose head MXZ had parked
    offLeftOn           \* ghost: a Decide parked a head on in the shared mode in a room that
                        \* is left alone in it or calls or runs in it, with no pause (never_off.py)

splitVars == <<phase, want, left, refused, fresh, picked, trailing, cutShort>>
refusedVars == <<refusedKept, onlyRefused, refusedStolen>>
lateVars == <<spDue, stolen, spBlank, shownLost, refusedVars>>
\* Ghosts that say what the step just taken was (a press of such a value), for the covers alone:
\* each step but that press sets them back to FALSE (Next), so they split no state but the one
\* right after the press.
pulses == <<pressedUnqueued, pressedRefused>>
leaveVars == <<alone, resumed, parked, aloneWoke, offLeftOn>>
adoptVars == <<target, spShown, spQueue, spMem, holding, quiet, shownKind, adopted, writeInHold,
               pressedQueued, lateVars>>
fanVars == <<fanShown, fanSent, fanCmd, fanPrev, fanOlder, fanIdx, fanLatched, fanRestore, saved>>
winVars == <<winRead, winChanged, winState, winOverride, storedWin, storedOverride>>
ghosts == <<lastChange, decided, pick, pickKind, pickSeen, gesture, flipInDwell, flipLate,
            fanOverwritten, exceptionLost, falseHold, twoBehind, falseHoldTwoBehind, twoBehind, falseHoldTwoBehind, restoreBroken,
            pauseBroken, overrideBroken>>
vars == <<real, boot, pos, latch, head, mode, stamp, storedMode, storedStamp, restoredOn,
          fanVars, winVars, ghosts, splitVars, adoptVars, pulses, leaveVars>>

\* logic.room_call: a demand past the threshold, band = max(threshold, drift).
Demand(p) == IF p = 3 THEN "cool" ELSE IF p = -3 THEN "heat" ELSE None

\* logic.engage_with_latch: engaged runs to the target, else starts past drift.
Engage(prior, p) ==
    IF prior \in Modes
    THEN LET raw == IF p > 0 THEN "cool" ELSE "heat"
         IN IF raw = prior THEN prior ELSE ""
    ELSE IF p >= 2 THEN "cool" ELSE IF p <= -2 THEN "heat" ELSE ""

\* logic.shared_mode with no votes, through logic.arbitrate's `running`: a room
\* engaged in the shared mode keeps Resting mode waiting.
SharedMode(ds, current, allowed, running) ==
    LET rest == IF Resting \in Modes /\ ~running THEN Resting ELSE current
        anyCool == \E k \in 1..Len(ds) : ds[k] = "cool"
        anyHeat == \E k \in 1..Len(ds) : ds[k] = "heat"
        standoff == anyCool /\ anyHeat
        proposed == IF standoff THEN ds[1]
                    ELSE IF anyCool THEN "cool"
                    ELSE IF anyHeat THEN "heat"
                    ELSE rest
        still == (current = "cool" /\ anyCool) \/ (current = "heat" /\ anyHeat)
    IN IF proposed # current /\ allowed /\ (standoff \/ ~still)
       THEN proposed ELSE current

\* logic.opening_state, branch for branch.
OpeningState(raw, age, prior, override) ==
    LET wasPaused == prior \in PausedStates
    IN  IF raw = "closed"
        THEN IF wasPaused /\ ~override
             THEN IF age >= CloseDelay THEN Closed ELSE Closing
             ELSE Closed
        ELSE IF override
        THEN IF raw = "open" \/ wasPaused \/ prior = Overridden THEN Overridden ELSE Closed
        ELSE IF raw = "open"
        THEN IF wasPaused THEN Paused
             ELSE IF age >= OpenDelay THEN Paused ELSE Opening
        ELSE IF wasPaused THEN Paused ELSE Closed

\* logic.range_delta in tenths of a degree, at a representative temperature of
\* each reading position, against FAN_BOOST_UP_AT / FAN_BOOST_DOWN_AT.
FanDelta(p) == CASE p \in {1, -1} -> 7 [] p \in {2, -2} -> 22 [] p \in {3, -3} -> 40
UpAt(i) == CASE i = 0 -> 10 [] i = 1 -> 20
DownAt(i) == CASE i = 0 -> 5 [] i = 1 -> 15

\* logic.fan_for_delta.
RECURSIVE StepUp(_, _)
StepUp(delta, i) ==
    IF i < 2 /\ i < FanMaxIdx /\ delta >= UpAt(i) THEN StepUp(delta, i + 1) ELSE i
RECURSIVE StepDown(_, _)
StepDown(delta, i) ==
    IF i > 0 /\ delta < DownAt(i - 1) THEN StepDown(delta, i - 1) ELSE i
FanFor(delta, i) == Min(StepDown(delta, StepUp(delta, i)), FanMaxIdx)

Memory == [cmd |-> fanCmd, prev |-> fanPrev, older |-> fanOlder, idx |-> fanIdx, latched |-> fanLatched]

\* fan_latch.hold_at
HoldAt(f, o) == [f EXCEPT !.latched = TRUE, !.prev = o, !.cmd = o, !.older = {}]
\* fan_latch.adopt; `i` NoIdx resumes from the ceiling, as the switch does.
Adopt(f, o, i) ==
    [f EXCEPT !.latched = FALSE, !.prev = IF f.cmd = None THEN o ELSE f.cmd, !.cmd = o, !.older = {},
              !.idx = IF i = NoIdx THEN FanMaxIdx ELSE i]
\* The first branch of fan_latch.observe_fan and of fan_latch.reconcile_restored_hold.
AtAuto(f) ==
    [f EXCEPT !.latched = FALSE,
              !.prev = IF f.cmd = None THEN "auto" ELSE f.prev,
              !.cmd = IF f.cmd = None THEN "auto" ELSE f.cmd]
InCeiling(t) == t \in RungSet /\ RungIdx(t) <= FanMaxIdx

\* fan_latch.reconcile_restored_hold
Reconcile(f, o, restoredHeld, act) ==
    IF o = "auto" THEN [f |-> AtAuto(f), held |-> FALSE]
    ELSE IF restoredHeld THEN [f |-> HoldAt(f, o), held |-> TRUE]
    ELSE LET remembered == o \in {f.cmd, f.prev} \cup f.older
             ours == InCeiling(o) /\ (f.cmd = None \/ remembered \/ act = "fan_only")
         IN IF ~ours THEN [f |-> HoldAt(f, o), held |-> TRUE]
            ELSE LET g == [f EXCEPT !.latched = FALSE,
                                    !.prev = IF remembered THEN f.prev ELSE o,
                                    !.cmd = IF remembered THEN f.cmd ELSE o,
                                    !.older = IF remembered THEN f.older ELSE {}]
                     h == IF act \in Modes /\ o \in RungSet
                          THEN [g EXCEPT !.idx = Min(RungIdx(o), FanMaxIdx)] ELSE g
                 IN [f |-> h, held |-> FALSE]

\* fan_latch.seed_is_own_idle (idle action fan_only, an entry past its first minutes).
SeedIsOwnIdle(o, act) == act = "fan_only" /\ restoredOn /\ InCeiling(o)
\* fan_latch.seed_matches_boost
SeedMatchesBoost(o, act, delta) ==
    act \in Modes /\ InCeiling(o) /\ FanFor(delta, RungIdx(o)) = RungIdx(o)

\* fan_latch.observe_fan (fan_on_pending is not modeled: the head always
\* reports a speed here).
Observe(f0, o, act, delta) ==
    \* FanEcho.caught_up: a report of the last command ends the lag.
    LET f == IF o = f0.cmd THEN [f0 EXCEPT !.older = {}] ELSE f0 IN
    IF fanRestore # None THEN Reconcile(f, o, fanRestore = "held", act)
    ELSE IF o = "auto" THEN [f |-> AtAuto(f), held |-> FALSE]
    ELSE IF f.cmd = None
    THEN IF SeedIsOwnIdle(o, act)
         THEN [f |-> [f EXCEPT !.latched = FALSE, !.prev = o, !.cmd = o], held |-> FALSE]
         ELSE IF SeedMatchesBoost(o, act, delta)
         THEN [f |-> Adopt(f, o, RungIdx(o)), held |-> FALSE]
         ELSE [f |-> HoldAt(f, o), held |-> TRUE]
    ELSE IF o \notin {f.cmd, f.prev} \cup f.older
    THEN [f |-> HoldAt(f, o), held |-> TRUE]
    ELSE [f |-> f, held |-> f.latched]

\* FanHold.async_apply (fan_latch.fan_step) on what observe_fan left; `token` is None for no write.
ApplyFan(act, delta) ==
    LET ob == Observe(Memory, fanShown, act, delta)
        g == ob.f
    IN  IF ob.held THEN [f |-> g, token |-> None]
        ELSE IF act \in Modes
        THEN LET i == FanFor(delta, IF g.idx = NoIdx THEN 0 ELSE g.idx)
                 t == Rungs[i + 1]
             IN [f |-> [g EXCEPT !.idx = i], token |-> IF t = fanShown THEN None ELSE t]
        ELSE IF act = "fan_only"
        THEN [f |-> [g EXCEPT !.idx = NoIdx], token |-> IF fanShown = "auto" THEN None ELSE "auto"]
        ELSE [f |-> [g EXCEPT !.idx = NoIdx], token |-> None]

\* FanEcho.wrote: a rewrite of the token already commanded rolls nothing.
Rolled(f, t) ==
    IF t = None \/ t = f.cmd THEN f
    ELSE [f EXCEPT !.prev = IF f.cmd = None THEN t ELSE f.cmd, !.cmd = t,
                   !.older = (f.older \cup ({f.prev} \cap RungSet)) \ {t, f.cmd}]

\* FanHold.auto_is_on (fan_latch.FanLatch.holds)
FanAutoOn == IF fanRestore # None THEN fanRestore = "free" ELSE ~fanLatched

\* The fan record the room state store writes (FanHold.record, fan_latch.fan_record; the switch's restore data too).
Dumped == [has |-> TRUE, held |-> ~FanAutoOn, last |-> fanCmd, prior |-> fanPrev, older |-> fanOlder]
NoDump == [has |-> FALSE, held |-> FALSE, last |-> None, prior |-> None, older |-> {}]

\* switch.py's restore eligibility in FanHold.restore.
Eligible(t) == IF InCeiling(t) THEN t ELSE "auto"

\* The mode a start would read from the record (restore_shared_mode, no restore data).
Recorded == IF storedMode = None THEN "cool" ELSE storedMode

\* logic.HeadWriteMemory: own, seen, wrote and caught_up. Each entry is a value and its
\* copies, the writes of it the head hasn't been seen to show. The model's head is at most
\* QueueMax writes behind, so a count past that is QueueMax: a bounded memory, as the
\* code's is. Every report in the model moves the setpoint.
Own(mem, v) == \E i \in 1..Len(mem) : mem[i].v = v
Seen(mem, v) == IF Len(mem) = 0 THEN <<[v |-> v, n |-> 0]>>
                ELSE IF mem[1].n > 0 THEN <<[v |-> v, n |-> 0]>> \o mem
                ELSE <<[v |-> v, n |-> 0]>> \o Tail(mem)
\* A head that shows no setpoint (NoSp) shows nothing to remember, so a write into an empty memory
\* then sits first (HeadWriteMemory.wrote with shown None). The memory with what the head shows
\* first, as a write finds it:
Showing(mem, shown) == IF shown = NoSp \/ Own(mem, shown) THEN mem ELSE Seen(mem, shown)
\* With WithGiveUp the memory is the parked setpoint's (HeadWriteMemory apart): a write of the
\* value the head showed (the first, with no copy) follows it as an entry of its own, so taking
\* the write back leaves what the head showed. Without, it merges, as on main.
Wrote(mem, v, shown) ==
    LET m == Showing(mem, shown)
    IN IF Len(m) > 0 /\ m[Len(m)].v = v /\ (~WithGiveUp \/ Len(m) > 1 \/ m[1].n > 0)
       THEN [m EXCEPT ![Len(m)].n = IF @ < QueueMax THEN @ + 1 ELSE @]
       ELSE Append(m, [v |-> v, n |-> 1])
\* With WithGiveUp (HeadWriteMemory.caught_up with landing, ParkedSetpointGuard.landing), a report
\* that would pass an older write that still counts a copy and whose echo wait has not ended
\* (spDue holds the values whose wait ended) is not taken as MXZ's write of v landing: v goes
\* first, with no copy counted, and every write from the first such one on stays in its order.
\* Otherwise one copy of v is shown now; a write of v that followed it as an entry of its own
\* (Wrote, WithGiveUp: v's entry counts no copy and the next is v) is v's copies too. With WithGiveUp v goes first with no copy and its
\* copies still to come after it, so a first entry that counts a copy is always a write the head
\* never showed; without, they stay on it, as on main. CaughtUpAs is the same with the values
\* whose echo wait has ended given (due) and whether the setpoint moved (moved): a report that
\* moved nothing (the start's look, Start) shows a copy only of a write it passed.
CaughtUpAs(mem, v, due, moved) ==
    IF ~Own(mem, v) THEN mem
    ELSE LET i == CHOOSE i \in 1..Len(mem) : mem[i].v = v /\ \A j \in 1..i - 1 : mem[j].v # v
             kept == IF WithGiveUp THEN SelectSeq(SubSeq(mem, 1, i - 1), LAMBDA e : e.n > 0 /\ e.v \notin due)
                     ELSE <<>>
             rest == SubSeq(mem, i + 1, Len(mem))
             fold == mem[i].n = 0 /\ Len(rest) > 0 /\ rest[1].v = v
             after == IF fold THEN Tail(rest) ELSE rest
             n == mem[i].n + (IF fold THEN rest[1].n ELSE 0)
             c == IF n > 0 /\ (moved \/ i > 1) THEN n - 1 ELSE n
         IN IF kept = <<>>
            THEN IF WithGiveUp /\ c > 0 THEN <<[v |-> v, n |-> 0], [v |-> v, n |-> c]>> \o after
                 ELSE <<[v |-> v, n |-> c]>> \o after
            ELSE <<[v |-> v, n |-> 0]>> \o kept \o SubSeq(mem, i, Len(mem))
CaughtUp(mem, v) == CaughtUpAs(mem, v, spDue, TRUE)
\* The start's look (MXZCoordinator._head_writes_started, WithGiveUp: the parked setpoint's memory):
\* the memory catches up with what the head shows at the start, as a report that moved nothing,
\* before any report. A guard that starts afresh times every value from before the start from it,
\* so none of their echo waits has ended (due is empty).
StartLook(mem, shown) == IF WithGiveUp /\ shown # NoSp THEN CaughtUpAs(mem, shown, {}, FALSE) ELSE mem

\* HeadWriteMemory.refused: a write's copy is taken back, from the last entry of v that counts
\* one, and the value stays remembered. Main does this for a refused call
\* (DeliveryQueue._async_call); on an ESPHome head a refused setpoint call never went out and is
\* withdrawn instead (Withdraw, HeadDrivers.unsent), and mutant A11 puts main's rule back. The
\* look's Expire takes back a value's copies the same way once its echo wait has ended.
RECURSIVE LastCopy(_, _, _)
LastCopy(mem, v, i) == IF i = 0 THEN 0 ELSE IF mem[i].v = v /\ mem[i].n > 0 THEN i ELSE LastCopy(mem, v, i - 1)
Refused(mem, v) == LET i == LastCopy(mem, v, Len(mem)) IN IF i = 0 THEN mem ELSE [mem EXCEPT ![i].n = @ - 1]
\* HeadWriteMemory.withdrawn: a call that never went out. Its copy is taken back, and an entry it
\* leaves with no copy is forgotten unless it is the first and the head shows it (spShown, the
\* head as MXZ has read it): the first is what the head last showed, or a write into an empty
\* memory while it showed no setpoint, which the head never showed.
Withdraw(mem, v) == LET i == LastCopy(mem, v, Len(mem)) IN
    IF i = 0 THEN mem
    ELSE IF (i > 1 \/ mem[i].v # spShown) /\ mem[i].n = 1 THEN SubSeq(mem, 1, i - 1) \o SubSeq(mem, i + 1, Len(mem))
    ELSE [mem EXCEPT ![i].n = @ - 1]
\* The copies the memory counts for v.
RECURSIVE CopySum(_, _)
CopySum(mem, v) == IF Len(mem) = 0 THEN 0 ELSE (IF Head(mem).v = v THEN Head(mem).n ELSE 0) + CopySum(Tail(mem), v)
\* head_writes.writes_outstanding: the values the memory still waits on or holds as MXZ's, every
\* one after what the head last showed, and that one while it counts a copy.
Outstanding(mem) == IF Len(mem) = 0 THEN {}
                    ELSE {v \in Setpoints : (mem[1].v = v /\ mem[1].n > 0) \/ \E i \in 2..Len(mem) : mem[i].v = v}
\* head_writes.writes_expired (HeadWriteMemory.expired), for each value in vs: every copy taken
\* back, then forgotten (HeadWriteMemory.abandoned), the first entry kept, unless the first was
\* itself a write still waited on (it counted a copy) that the head does not show (spShown, the
\* head as MXZ has read it: for a report, the state before it).
Abandon(mem, vs) == IF Len(mem) = 0 THEN mem ELSE <<mem[1]>> \o SelectSeq(Tail(mem), LAMBDA e : e.v \notin vs)
Expire(mem, vs, shown) ==
    LET e == Abandon([i \in 1..Len(mem) |-> IF mem[i].v \in vs THEN [mem[i] EXCEPT !.n = 0] ELSE mem[i]], vs)
    IN IF Len(mem) > 0 /\ mem[1].v \in vs /\ mem[1].n > 0 /\ mem[1].v # shown THEN Tail(e) ELSE e
\* The values the memory holds.
Values(mem) == {mem[i].v : i \in 1..Len(mem)}
InQueue(queue, v) == \E i \in 1..Len(queue) : queue[i].v = v
\* The queued writes of values the memory forgot (ghost).
Forgot(queue, vs) == [i \in 1..Len(queue) |-> IF queue[i].kind = "mxz" /\ queue[i].v \in vs
                                             THEN [queue[i] EXCEPT !.kind = "forgot"] ELSE queue[i]]
\* A look at the head (heads._look): before a report is read and before a write is remembered,
\* at a park, and at the guard's wakeup. Each outstanding value whose echo wait has ended has its
\* copies taken back and is forgotten (ParkedSetpointGuard.lapsed, MXZCoordinator.expire_head_write).
\* It judges the first entry by the head as MXZ has read it (spShown): for the look a report makes,
\* the state before that report (HeadDrivers.observe_parked's before), which may be a press.
Gone(mem) == spDue \cap Outstanding(mem)
LookAs(mem, shown) == Expire(mem, Gone(mem), shown)
Look(mem) == LookAs(mem, spShown)
\* After a step that takes writes back (a look, a refusal), the memory still holds what the head
\* showed: its first entry before the step, unless that was a write the head never showed (spBlank).
KeptShown(before, after) == Len(before) = 0 \/ before[1].v \in spBlank \/ Own(after, before[1].v)

\* A process start: the writes still queued are from before it (ghost).
Prior(queue) == [i \in 1..Len(queue) |-> [queue[i] EXCEPT !.pre = TRUE]]

\* The queued writes the memory no longer holds, filed under what dropped them.
Orphan(queue, mem, cause) ==
    [i \in 1..Len(queue) |-> IF queue[i].kind = "mxz" /\ ~Own(mem, queue[i].v)
                              THEN [queue[i] EXCEPT !.kind = cause] ELSE queue[i]]

TypeOK ==
    /\ real \in 0..MaxReal /\ boot \in 0..MaxReal
    /\ pos \in [RoomIds -> Readings]
    /\ latch \in [RoomIds -> {""} \cup Modes]
    /\ head \in [RoomIds -> {"off", "fan_only"} \cup Modes]
    /\ mode \in Modes /\ storedMode \in {None} \cup Modes
    /\ fanShown \in Tokens /\ fanSent \in {None} \cup Tokens
    /\ fanCmd \in {None} \cup Tokens /\ fanPrev \in {None} \cup Tokens
    /\ fanOlder \subseteq RungSet
    /\ fanIdx \in {NoIdx} \cup 0..2 /\ fanLatched \in BOOLEAN
    /\ fanRestore \in {None, "held", "free"}
    /\ winRead \in {"open", "closed", None}
    /\ winState \in OpeningStates /\ storedWin \in OpeningStates
    /\ winOverride \in {None, "switch", "manual"}
    /\ storedOverride \in {None, "switch", "manual"}
    /\ pick \in {None} \cup Tokens /\ pickKind \in {None} \cup PickKinds
    /\ phase \in {"idle", "applying"} /\ left \subseteq RoomIds /\ refused \subseteq RoomIds
    /\ want \in [RoomIds -> {"off", "fan_only"} \cup Modes]
    /\ target \in Setpoints /\ spShown \in Setpoints \cup {NoSp} /\ Len(spQueue) <= QueueMax
    /\ shownKind \in WriteKinds \cup {"person"} /\ adopted \subseteq WriteKinds
    /\ pressedQueued \in BOOLEAN
    /\ spDue \subseteq Setpoints /\ stolen \in BOOLEAN
    /\ pressedUnqueued \in BOOLEAN /\ spBlank \subseteq Setpoints /\ shownLost \in BOOLEAN
    /\ refusedKept \in BOOLEAN /\ onlyRefused \subseteq Setpoints /\ refusedStolen \in BOOLEAN
    /\ pressedRefused \in BOOLEAN
    /\ alone \in [RoomIds -> {None} \cup Modes] /\ resumed \in [RoomIds -> BOOLEAN]
    /\ parked \in [RoomIds -> BOOLEAN] /\ aloneWoke \in BOOLEAN /\ offLeftOn \in BOOLEAN

Init ==
    /\ real = 0 /\ boot = 0
    /\ pos \in [RoomIds -> Readings]
    /\ latch = [r \in RoomIds |-> ""]
    /\ head = [r \in RoomIds |-> "off"]
    /\ mode = "cool"                      \* a fresh install, _arbitration_mode
    /\ stamp = NoTime /\ storedStamp = NoTime /\ storedMode = None
    /\ restoredOn = FALSE
    /\ fanShown = "auto" /\ fanSent = None /\ fanCmd = None /\ fanPrev = None /\ fanOlder = {}
    /\ fanIdx = NoIdx /\ fanLatched = FALSE /\ fanRestore = None /\ saved = NoDump
    /\ winRead = "closed" /\ winChanged = 0 /\ winState = Closed /\ winOverride = None
    /\ storedWin = Closed /\ storedOverride = None
    /\ lastChange = NoTime /\ decided = FALSE
    /\ pick = None /\ pickKind = None /\ pickSeen = FALSE /\ gesture = FALSE
    /\ flipInDwell = FALSE /\ flipLate = FALSE
    /\ fanOverwritten = FALSE /\ exceptionLost = FALSE /\ falseHold = FALSE
    /\ twoBehind = FALSE /\ falseHoldTwoBehind = FALSE
    /\ restoreBroken = FALSE /\ pauseBroken = FALSE /\ overrideBroken = FALSE
    /\ phase = "idle" /\ want = head /\ left = {} /\ refused = {} /\ fresh = TRUE
    /\ picked = FALSE /\ trailing = FALSE /\ cutShort = FALSE
    \* With WithGiveUp the head may show no setpoint until its first report.
    /\ target = 1 /\ spShown \in IF WithGiveUp THEN {1, NoSp} ELSE {1}
    /\ spQueue = <<>> /\ spMem = <<>> /\ holding = FALSE
    /\ quiet = FALSE /\ shownKind = "person" /\ adopted = {} /\ writeInHold = FALSE
    /\ pressedQueued = FALSE
    /\ spDue = {} /\ stolen = FALSE /\ pressedUnqueued = FALSE /\ spBlank = {} /\ shownLost = FALSE
    /\ refusedKept = FALSE /\ onlyRefused = {} /\ refusedStolen = FALSE /\ pressedRefused = FALSE
    /\ alone = [r \in RoomIds |-> None] /\ resumed = [r \in RoomIds |-> FALSE]
    /\ parked = [r \in RoomIds |-> TRUE] /\ aloneWoke = FALSE   \* every head starts off
    /\ offLeftOn = FALSE

(***************************************************************************)
(* Decide: MXZCoordinator._compute then _apply.                            *)
(*   _compute : each room's demand and engage (room_call,                  *)
(*              engage_with_latch); OpeningPause.step (a closed reading    *)
(*              ends an override; logic.opening_state; saved at once); a   *)
(*              paused room has no demand, no engage and an empty latch;   *)
(*              then logic.arbitrate with `allowed` and `running`, and     *)
(*              planner.decide's finish-first: a room whose run held the   *)
(*              mode going in and still holds it (planner.runs_on) keeps   *)
(*              the mode against a call the other way unless `cut` is set. *)
(*              `cut` is planner.cut_in (Longest wait for a running room,  *)
(*              the distance cap, a heat-anyway or cool-anyway call), a    *)
(*              free choice here.                                          *)
(*   _apply   : a paused head goes to off with its fan only read           *)
(*              (FanHold.read); any other head gets                        *)
(*              logic.head_action, then FanHold.async_apply; a changed     *)
(*              mode is stamped (_stamp_mode_change) and stored            *)
(*              (_record_mode).                                            *)
(* Idle action is fan_only; eco, standby, floors, Dry and lost heads are   *)
(* out of this model.                                                      *)
(***************************************************************************)
DecideAs(cut) ==
    LET override0 == IF winRead = "closed" THEN None ELSE winOverride
        newWin == IF WithWindow
                  THEN OpeningState(winRead, real - Max(winChanged, boot), winState, override0 # None)
                  ELSE Closed
        isPaused == newWin \in PausedStates
        \* A leave-alone head already running the new call needs no coast on reversal.
        raw == [r \in RoomIds |->
                  IF WithLeave /\ Demand(pos[r]) \in Modes /\ head[r] = Demand(pos[r])
                  THEN head[r] ELSE Engage(latch[r], pos[r])]
        nl == [r \in RoomIds |-> IF r = 1 /\ isPaused THEN "" ELSE raw[r]]
        dem == [r \in RoomIds |-> IF r = 1 /\ isPaused THEN None ELSE Demand(pos[r])]
        allowed == stamp = NoTime \/ real - stamp >= H
        running == \E r \in RoomIds : nl[r] = mode
        cmd == SelectSeq([k \in 1..Rooms |-> dem[k]], LAMBDA d : d # None)
        finishing == \E r \in RoomIds : latch[r] = mode /\ nl[r] = mode
        waiting == finishing /\ SharedMode(cmd, mode, allowed, running) # mode
        ranked == IF waiting /\ ~cut THEN SelectSeq(cmd, LAMBDA d : d = mode) ELSE cmd
        state == SharedMode(ranked, mode, allowed, running)
        changed == state # mode
        \* planner.left_alone's `ended` and `seeded`: the room's own run in the mode going in ends
        \* in this Decide (its latch held that mode), or a start's seed is read (resumed).
        ended == [r \in RoomIds |-> latch[r] = mode \/ resumed[r]]
        \* planner.may_leave and planner.left_alone (WithLeave), read once the mode is decided: a
        \* room with no call and no run, not paused, its head not in fan_only. One left alone
        \* already stays so, in the decided mode if its head shows that one (a person pressed
        \* it there before the switch), else in the mode it was left in. Another enters as its
        \* run ends or its seed is read: at a switch with its head already showing the decided
        \* mode, otherwise with its head showing the mode going in. It is kept only if that is
        \* the decided mode (newAl). The code also keeps a head MXZ parked that a person turned
        \* on in the decided mode before a switch, with Accept changes made at the head on; a
        \* person's turn-on of a parked head is not taken here (NoWakeToIdle), with or without
        \* a switch.
        candAl == [r \in RoomIds |->
                     IF WithLeave /\ ~(r = 1 /\ isPaused) /\ nl[r] = "" /\ dem[r] = None
                        /\ head[r] # "fan_only"
                     THEN IF alone[r] \in Modes THEN IF head[r] = state THEN state ELSE alone[r]
                          ELSE IF changed /\ head[r] = state /\ ended[r] THEN state
                          ELSE IF head[r] = mode /\ ended[r] THEN mode
                          ELSE None
                     ELSE None]
        newAl == [r \in RoomIds |-> IF candAl[r] = state THEN state ELSE None]
        act1 == IF isPaused THEN "off" ELSE IF nl[1] = state THEN state ELSE "fan_only"
        fan == IF ~WithFan THEN [f |-> Memory, token |-> None]
               ELSE IF isPaused
                    THEN LET ob == Observe(Memory, fanShown, "off", 0)
                         IN [f |-> ob.f, token |-> None]
                    ELSE ApplyFan(act1, FanDelta(pos[1]))
        written == fan.token # None
        rolled == Rolled(fan.f, fan.token)
        lands == written /\ ~WithLag
        overwritesPick == written /\ pick # None /\ fan.token # pick
        strict == pickKind = "strict"
        \* Ghost oracles, from true time and the rules' own sentences.
        tooSoon == lastChange # NoTime /\ real - lastChange < H
        hasCalled == Len(cmd) > 0
        over == lastChange = NoTime \/ real - lastChange >= H
        first == IF hasCalled THEN cmd[1] ELSE None
        otherCalls == hasCalled /\ first # mode
        newHold == rolled.latched /\ ~fanLatched /\ ~gesture /\ fanRestore = None /\ fanCmd # None
        \* A start's first read of a head still behind. A speed boost could never write is the
        \* README's conservative hold (S11b), so it isn't one of these.
        startHoldBehind == rolled.latched /\ ~fanLatched /\ ~gesture /\ fanRestore = "free"
                           /\ fanCmd # None /\ twoBehind /\ InCeiling(fanShown)
        \* logic.head_action for each head.
        runs == [r \in RoomIds |->
                  IF r = 1 /\ isPaused THEN "off"
                  ELSE IF nl[r] = state THEN state ELSE "fan_only"]
        \* A left-alone head is sent the shared mode (its fan, act1, is handed back as for a park:
        \* planner.fan_act). A paused room is never left alone.
        acts == [r \in RoomIds |-> IF newAl[r] = state THEN state ELSE runs[r]]
    IN
    /\ phase = "idle"
    /\ latch' = nl
    /\ head' = IF WithSplit THEN head ELSE acts
    /\ want' = IF WithSplit THEN acts ELSE want
    /\ left' = IF WithSplit THEN {r \in RoomIds : acts[r] # head[r]} ELSE {}
    /\ phase' = IF left' = {} THEN "idle" ELSE "applying"
    /\ refused' = {} /\ fresh' = TRUE /\ picked' = FALSE
    /\ mode' = state
    /\ stamp' = IF changed THEN real ELSE stamp
    /\ storedMode' = IF changed THEN state ELSE storedMode
    /\ storedStamp' = IF changed THEN real ELSE storedStamp
    /\ fanShown' = IF lands THEN fan.token ELSE fanShown
    /\ fanSent' = IF written /\ WithLag THEN fan.token ELSE fanSent
    /\ fanCmd' = rolled.cmd /\ fanPrev' = rolled.prev
    /\ fanOlder' = IF lands THEN {} ELSE rolled.older
    /\ fanIdx' = rolled.idx /\ fanLatched' = rolled.latched
    /\ fanRestore' = IF WithFan THEN None ELSE fanRestore
    /\ winState' = newWin /\ winOverride' = override0
    /\ storedWin' = newWin /\ storedOverride' = override0
    /\ lastChange' = IF changed THEN real ELSE lastChange
    /\ decided' = (left' = {})
    /\ pick' = IF overwritesPick THEN None ELSE pick
    /\ pickKind' = IF overwritesPick THEN None ELSE pickKind
    /\ pickSeen' = IF WithFan THEN pick # None ELSE pickSeen
    /\ flipInDwell' = (flipInDwell \/ (changed /\ tooSoon))
    /\ flipLate' = (flipLate \/ (~changed /\ over /\ otherCalls /\ ~waiting))
    /\ fanOverwritten' = (fanOverwritten \/ (overwritesPick /\ strict))
    /\ exceptionLost' = (exceptionLost \/ (overwritesPick /\ ~strict))
    /\ falseHold' = (falseHold \/ (newHold /\ ~twoBehind))
    /\ falseHoldTwoBehind' = (falseHoldTwoBehind \/ (newHold /\ twoBehind) \/ startHoldBehind)
    /\ twoBehind' = (fanSent' # None /\ (twoBehind \/ (written /\ fanSent # None /\ fan.token # fanSent)))
    /\ pauseBroken' = (pauseBroken \/ (isPaused /\ (written \/ acts[1] # "off"
                                       \/ (changed /\ Rooms = 1 /\ state # Resting))))
    /\ overrideBroken' = (overrideBroken \/ (winOverride # None /\ winRead # "closed"
                                             /\ (override0 = None \/ isPaused \/ acts[1] = "off")))
    /\ alone' = newAl
    /\ resumed' = [r \in RoomIds |-> FALSE]
    \* The head MXZ commands: parked unless it runs or is left alone.
    /\ parked' = IF WithLeave THEN [r \in RoomIds |-> acts[r] \notin Modes] ELSE parked
    /\ aloneWoke' = (aloneWoke \/ \E r \in RoomIds : newAl[r] # None /\ alone[r] = None /\ parked[r])
    \* The never-off rule (never_off.verdict): this Decide parks (fan_only, or the pause's off) a
    \* head showing the mode it decides. The guard reads the head and the shared mode as the
    \* park goes out, not the plan's memory, so the ghost does too: the room calls or runs in
    \* that mode, or it has no call and no run and its head was left on (in either mode: a
    \* person can press a left-on head into the mode a switch then chooses), its run ends in
    \* this Decide, or a start's seed is read, with or without a switch, even if newAl missed
    \* it. Nothing a person does in this model asks for such a park, and none of its safety
    \* rules is modeled.
    /\ offLeftOn' = (offLeftOn \/ \E r \in RoomIds :
           /\ WithLeave /\ head[r] = state /\ acts[r] \notin Modes
           /\ ~(r = 1 /\ isPaused)
           /\ (newAl[r] = state
               \/ (/\ dem[r] \in {None, state} /\ nl[r] \in {"", state}
                   /\ (alone[r] \in Modes \/ dem[r] = state \/ nl[r] = state
                       \/ resumed[r] \/ latch[r] = mode))))
    /\ UNCHANGED <<real, boot, pos, restoredOn, saved, winRead, winChanged, restoreBroken, gesture>>
    /\ UNCHANGED <<trailing, cutShort, adoptVars>>

Decide == \E cut \in BOOLEAN : DecideAs(cut)

(***************************************************************************)
(* WithSplit: one head's command from the apply in flight, as              *)
(* DeliveryQueue._deliver runs it once the head's lock is free. The mode   *)
(* was recorded by the Decide that queued it (_write_back_mode runs before *)
(* DeliveryQueue.async_wait). Refuse is a head whose handler raised: since *)
(* DeliveryQueue._async_issue, whatever it raised is that room's alone,    *)
(* and the next update tries again. The apply is over once no command is   *)
(* left; it counts as a decision only if nothing came in since (`fresh`).  *)
(***************************************************************************)
Finish(r) ==
    /\ left' = left \ {r}
    /\ phase' = IF left' = {} THEN "idle" ELSE "applying"
    /\ decided' = (left' = {} /\ fresh)

Deliver == WithSplit /\ \E r \in left :
    /\ phase = "applying"
    /\ head' = [head EXCEPT ![r] = want[r]]
    /\ Finish(r)
    /\ trailing' = (trailing \/ (want[r] \in Modes /\ want[r] # Recorded /\ ~picked))
    /\ UNCHANGED <<real, boot, pos, latch, mode, stamp, storedMode, storedStamp, restoredOn, fanVars, winVars>>
    /\ UNCHANGED <<lastChange, pick, pickKind, pickSeen, gesture, flipInDwell, flipLate, fanOverwritten,
                   exceptionLost, falseHold, twoBehind, falseHoldTwoBehind, restoreBroken, pauseBroken, overrideBroken>>
    /\ UNCHANGED <<want, refused, fresh, picked, cutShort, adoptVars>>
    /\ UNCHANGED leaveVars

Refuse == WithSplit /\ \E r \in left :
    /\ phase = "applying"
    /\ refused' = refused \cup {r}
    /\ Finish(r)
    /\ UNCHANGED <<real, boot, pos, latch, head, mode, stamp, storedMode, storedStamp, restoredOn, fanVars, winVars>>
    /\ UNCHANGED <<lastChange, pick, pickKind, pickSeen, gesture, flipInDwell, flipLate, fanOverwritten,
                   exceptionLost, falseHold, twoBehind, falseHoldTwoBehind, restoreBroken, pauseBroken, overrideBroken>>
    /\ UNCHANGED <<want, fresh, picked, trailing, cutShort, adoptVars>>
    /\ UNCHANGED leaveVars

\* The room's reading changes (a sensor reports).
Reading == \E r \in RoomIds, p \in Readings :
    /\ p # pos[r] /\ pos' = [pos EXCEPT ![r] = p]
    /\ decided' = FALSE
    /\ fresh' = IF phase = "applying" THEN FALSE ELSE fresh
    /\ UNCHANGED <<phase, want, left, refused, picked, trailing, cutShort, adoptVars, leaveVars>>
    /\ UNCHANGED <<real, boot, latch, head, mode, stamp, storedMode, storedStamp, restoredOn, fanVars, winVars>>
    /\ UNCHANGED <<lastChange, pick, pickKind, pickSeen, gesture, flipInDwell, flipLate,
                   fanOverwritten, exceptionLost, falseHold, twoBehind, falseHoldTwoBehind, restoreBroken, pauseBroken, overrideBroken>>

Tick ==
    /\ real < MaxReal /\ real' = real + 1
    /\ decided' = FALSE
    /\ UNCHANGED <<splitVars, adoptVars, leaveVars>>
    /\ UNCHANGED <<boot, pos, latch, head, mode, stamp, storedMode, storedStamp, restoredOn, fanVars, winVars>>
    /\ UNCHANGED <<lastChange, pick, pickKind, pickSeen, gesture, flipInDwell, flipLate,
                   fanOverwritten, exceptionLost, falseHold, twoBehind, falseHoldTwoBehind, restoreBroken, pauseBroken, overrideBroken>>

\* select.async_select_option, then coordinator.async_select_shared_mode: a changed
\* direction stamps the hold and writes the record.
Select == WithSelect /\ \E m \in Modes :
    /\ m # mode
    /\ mode' = m /\ stamp' = real /\ storedMode' = m /\ storedStamp' = real
    /\ lastChange' = real /\ decided' = FALSE
    /\ fresh' = IF phase = "applying" THEN FALSE ELSE fresh
    /\ picked' = (picked \/ phase = "applying")
    /\ UNCHANGED <<phase, want, left, refused, trailing, cutShort, adoptVars>>
    /\ UNCHANGED <<real, boot, pos, latch, head, restoredOn, fanVars, winVars>>
    \* The next Decide takes any room left alone in the old mode out of it, unless its head
    \* already shows the picked mode (candAl). No config checks a pick with WithLeave (ci-leave
    \* has WithSelect = FALSE). The code reads a run's end and a start's seed against the mode
    \* the heads were planned in (planner.planned_mode), which a pick leaves behind; Decide
    \* here reads them against `mode`, which the pick has changed. tests/test_never_off.py and
    \* the never-off property check a pick with the option on the real integration.
    /\ UNCHANGED leaveVars
    /\ UNCHANGED <<pick, pickKind, pickSeen, gesture, flipInDwell, flipLate,
                   fanOverwritten, exceptionLost, falseHold, twoBehind, falseHoldTwoBehind, restoreBroken, pauseBroken, overrideBroken>>

\* A person picks a speed on the head (its remote: not a service call of MXZ's).
\* Picking the speed already showing changes nothing that can be read, so it is
\* not a step: fan_latch.observe_fan's docstring accepts that.
PersonFan == WithFan /\ \E t \in Tokens :
    /\ fresh' = IF phase = "applying" THEN FALSE ELSE fresh
    /\ UNCHANGED <<phase, want, left, refused, picked, trailing, cutShort, adoptVars, leaveVars>>
    /\ t # fanShown
    /\ fanShown' = t /\ fanSent' = None
    /\ pick' = IF t = "auto" THEN None ELSE t
    /\ pickKind' = IF t = "auto" THEN None
                   ELSE IF fanRestore # None THEN "outage"
                   ELSE IF fanCmd = None THEN "seed"
                   ELSE IF ~fanLatched /\ t \in {fanCmd, fanPrev} THEN "echo"
                   ELSE IF ~fanLatched /\ fanShown # fanCmd /\ t \in fanOlder THEN "echo"
                   ELSE "strict"
    /\ pickSeen' = FALSE
    /\ gesture' = (t # "auto")
    /\ fanOlder' = IF t = fanCmd THEN {} ELSE fanOlder
    /\ decided' = FALSE
    /\ UNCHANGED <<real, boot, pos, latch, head, mode, stamp, storedMode, storedStamp, restoredOn,
                   fanCmd, fanPrev, fanIdx, fanLatched, fanRestore, saved, winVars>>
    /\ twoBehind' = FALSE
    /\ UNCHANGED <<lastChange, flipInDwell, flipLate, fanOverwritten, exceptionLost, falseHold, falseHoldTwoBehind,
                   restoreBroken, pauseBroken, overrideBroken>>

\* A lagging head reports the last fan MXZ sent it.
HeadReports ==
    /\ fresh' = IF phase = "applying" THEN FALSE ELSE fresh
    /\ UNCHANGED <<phase, want, left, refused, picked, trailing, cutShort, adoptVars, leaveVars>>
    /\ WithLag
    /\ fanSent # None
    /\ fanShown' = fanSent /\ fanSent' = None
    /\ pick' = IF pick = fanSent THEN pick ELSE None
    /\ pickKind' = IF pick = fanSent THEN pickKind ELSE None
    /\ fanOlder' = IF fanSent = fanCmd THEN {} ELSE fanOlder
    /\ twoBehind' = FALSE
    /\ decided' = FALSE
    /\ UNCHANGED <<real, boot, pos, latch, head, mode, stamp, storedMode, storedStamp, restoredOn,
                   fanCmd, fanPrev, fanIdx, fanLatched, fanRestore, saved, winVars>>
    /\ UNCHANGED <<lastChange, pickSeen, gesture, flipInDwell, flipLate,
                   fanOverwritten, exceptionLost, falseHold, falseHoldTwoBehind, restoreBroken, pauseBroken, overrideBroken>>

\* FanHold.async_set_auto(on=True): hand back and adopt the showing speed.
FanAutoOnGesture ==
    /\ fresh' = IF phase = "applying" THEN FALSE ELSE fresh
    /\ UNCHANGED <<phase, want, left, refused, picked, trailing, cutShort, adoptVars, leaveVars>>
    /\ WithFan
    /\ fanRestore' = None
    /\ LET a == Adopt(Memory, fanShown, NoIdx)
       IN fanCmd' = a.cmd /\ fanPrev' = a.prev /\ fanOlder' = a.older
          /\ fanIdx' = a.idx /\ fanLatched' = a.latched
    /\ pick' = None /\ pickKind' = None /\ pickSeen' = FALSE
    \* A write still unreported can land after this and read as a new speed.
    /\ gesture' = (fanSent # None)
    /\ decided' = FALSE
    /\ UNCHANGED <<real, boot, pos, latch, head, mode, stamp, storedMode, storedStamp, restoredOn,
                   fanShown, fanSent, saved, winVars>>
    /\ UNCHANGED <<lastChange, flipInDwell, flipLate, fanOverwritten, exceptionLost, falseHold, twoBehind, falseHoldTwoBehind,
                   restoreBroken, pauseBroken, overrideBroken>>

\* FanHold.async_set_auto(on=False): hold the showing speed. At auto, a no-op
\* (it only drops a pending restore, as its code does).
FanAutoOffGesture ==
    /\ fresh' = IF phase = "applying" THEN FALSE ELSE fresh
    /\ UNCHANGED <<phase, want, left, refused, picked, trailing, cutShort, adoptVars, leaveVars>>
    /\ WithFan
    /\ fanShown # "auto"
    /\ fanRestore' = None
    /\ fanPrev' = IF fanCmd = None THEN fanShown ELSE fanCmd
    /\ fanCmd' = fanShown /\ fanLatched' = TRUE /\ fanOlder' = {}
    /\ pick' = fanShown /\ pickSeen' = TRUE /\ gesture' = TRUE
    /\ pickKind' = IF fanSent # None THEN "inflight" ELSE "strict"
    /\ decided' = FALSE
    /\ UNCHANGED <<real, boot, pos, latch, head, mode, stamp, storedMode, storedStamp, restoredOn,
                   fanShown, fanSent, fanIdx, saved, winVars>>
    /\ UNCHANGED <<lastChange, flipInDwell, flipLate, fanOverwritten, exceptionLost, falseHold, twoBehind, falseHoldTwoBehind,
                   restoreBroken, pauseBroken, overrideBroken>>

\* The fan record reaches disk. The store writes it at once; this step lets it lag a change, as
\* restore data's 15-minute dump did, so a crash in between is checked too.
Dump ==
    /\ WithCrash
    /\ UNCHANGED <<splitVars, adoptVars, leaveVars>>
    /\ saved' = Dumped
    /\ saved # Dumped
    /\ decided' = FALSE
    /\ UNCHANGED <<real, boot, pos, latch, head, mode, stamp, storedMode, storedStamp, restoredOn,
                   fanShown, fanSent, fanCmd, fanPrev, fanOlder, fanIdx, fanLatched, fanRestore, winVars>>
    /\ UNCHANGED <<lastChange, pick, pickKind, pickSeen, gesture, flipInDwell, flipLate,
                   fanOverwritten, exceptionLost, falseHold, twoBehind, falseHoldTwoBehind, restoreBroken, pauseBroken, overrideBroken>>

\* The door/window reads something else (OpeningPause.on_change's recompute
\* is a later Decide).
WindowReads == WithWindow /\ \E x \in {"open", "closed", None} :
    /\ fresh' = IF phase = "applying" THEN FALSE ELSE fresh
    /\ UNCHANGED <<phase, want, left, refused, picked, trailing, cutShort, adoptVars, leaveVars>>
    /\ x # winRead /\ winRead' = x /\ winChanged' = real
    /\ decided' = FALSE
    /\ UNCHANGED <<real, boot, pos, latch, head, mode, stamp, storedMode, storedStamp, restoredOn, fanVars,
                   winState, winOverride, storedWin, storedOverride>>
    /\ UNCHANGED <<lastChange, pick, pickKind, pickSeen, gesture, flipInDwell, flipLate,
                   fanOverwritten, exceptionLost, falseHold, twoBehind, falseHoldTwoBehind, restoreBroken, pauseBroken, overrideBroken>>

\* A person changes room 1's head mode. coordinator._on_head_change: a real change to
\* anything but off, on a paused room, is a takeover, saved at once.
PersonMode == WithWindow /\ \E m \in {"off", "fan_only"} \cup Modes :
    /\ fresh' = IF phase = "applying" THEN FALSE ELSE fresh
    /\ UNCHANGED <<phase, want, left, refused, picked, trailing, cutShort, adoptVars>>
    \* WithLeave: a head a person turns on is not one MXZ parked. The next Decide reads the rest.
    /\ parked' = IF WithLeave /\ m \in Modes THEN [parked EXCEPT ![1] = FALSE] ELSE parked
    /\ UNCHANGED <<alone, resumed, aloneWoke, offLeftOn>>
    /\ m # head[1]
    /\ head' = [head EXCEPT ![1] = m]
    /\ IF m # "off" /\ winState \in PausedStates
       THEN winOverride' = "manual" /\ storedOverride' = "manual"
       ELSE UNCHANGED <<winOverride, storedOverride>>
    /\ decided' = FALSE
    /\ UNCHANGED <<real, boot, pos, latch, mode, stamp, storedMode, storedStamp, restoredOn, fanVars,
                   winRead, winChanged, winState, storedWin>>
    /\ UNCHANGED <<lastChange, pick, pickKind, pickSeen, gesture, flipInDwell, flipLate,
                   fanOverwritten, exceptionLost, falseHold, twoBehind, falseHoldTwoBehind, restoreBroken, pauseBroken, overrideBroken>>

\* coordinator.async_set_window_override: on while the reading is not closed; off always.
OverrideSwitch == WithWindow /\ \E on \in BOOLEAN :
    LET new == IF on /\ winRead # "closed" THEN "switch" ELSE None
    IN /\ new # winOverride
       /\ ~(on /\ winOverride # None)
       /\ fresh' = IF phase = "applying" THEN FALSE ELSE fresh
       /\ UNCHANGED <<phase, want, left, refused, picked, trailing, cutShort, adoptVars, leaveVars>>
       /\ winOverride' = new /\ storedOverride' = new
       /\ decided' = FALSE
       /\ UNCHANGED <<real, boot, pos, latch, head, mode, stamp, storedMode, storedStamp, restoredOn, fanVars,
                      winRead, winChanged, winState, storedWin>>
       /\ UNCHANGED <<lastChange, pick, pickKind, pickSeen, gesture, flipInDwell, flipLate,
                      fanOverwritten, exceptionLost, falseHold, twoBehind, falseHoldTwoBehind, restoreBroken, pauseBroken, overrideBroken>>

(***************************************************************************)
(* A new coordinator: __init__ reads the Store record (mode and the time   *)
(* of the last change: async_load_mode_record, mode_change_stamp,          *)
(* restore_shared_mode), the door/window store (async_load_openings); the  *)
(* room state store hands the Fan auto truth to FanHold.restore and puts   *)
(* each room in _startup_resume, so the first compute seeds its latch from *)
(* the head's mode. A reload or a stop writes the fan record; a crash      *)
(* leaves the last one that reached disk (Dump). `outage` is the fan the   *)
(* head shows when this start first reads it.                              *)
(***************************************************************************)
Start(process, crash, outage) ==
    LET record == IF crash THEN saved ELSE Dumped
        heldBack == record.has /\ record.held
        carries == record.has /\ ~record.held /\ record.last # None
        moved == outage # fanShown
        newMode == IF storedMode = None THEN "cool" ELSE storedMode
    IN
    /\ boot' = real
    \* WithLeave: a left-on head's run is read from its own action, running or idling.
    /\ \E idle \in IF WithLeave THEN [RoomIds -> BOOLEAN] ELSE {[r \in RoomIds |-> FALSE]} :
         latch' = [r \in RoomIds |-> IF head[r] \in Modes /\ ~idle[r] THEN head[r] ELSE ""]
    \* Left alone is in memory only: forgotten, and each room's seed is read at the next Decide.
    /\ alone' = [r \in RoomIds |-> None] /\ resumed' = [r \in RoomIds |-> WithLeave]
    /\ UNCHANGED <<parked, aloneWoke, offLeftOn>>
    /\ mode' = newMode
    /\ stamp' = storedStamp
    /\ restoredOn' = TRUE
    /\ fanShown' = outage
    /\ fanSent' = IF moved THEN None ELSE fanSent
    /\ fanLatched' = FALSE
    /\ fanIdx' = NoIdx
    /\ fanRestore' = IF ~record.has THEN None ELSE IF record.held THEN "held" ELSE "free"
    /\ fanCmd' = IF carries THEN Eligible(record.last) ELSE None
    /\ fanPrev' = IF carries THEN Eligible(IF record.prior = None THEN record.last ELSE record.prior)
                  ELSE None
    /\ fanOlder' = IF carries THEN {t \in record.older : InCeiling(t)} \ {fanCmd', fanPrev'} ELSE {}
    /\ saved' = record
    /\ winState' = storedWin /\ winOverride' = storedOverride
    /\ decided' = FALSE
    /\ pick' = IF moved THEN (IF outage = "auto" THEN None ELSE outage) ELSE pick
    /\ pickKind' =
         IF moved THEN (IF outage = "auto" THEN None ELSE "outage")
         ELSE IF pick = None THEN None
         ELSE IF pickKind # "strict" THEN pickKind
         ELSE IF ~pickSeen THEN "outage"
         ELSE IF crash /\ ~heldBack THEN "crash"
         ELSE "strict"
    /\ pickSeen' = (~moved /\ pickSeen)
    /\ gesture' = (gesture \/ (moved /\ outage # "auto") \/ crash)
    /\ restoreBroken' = (restoreBroken \/ newMode # mode \/ storedStamp # stamp
                         \/ storedWin # winState \/ storedOverride # winOverride)
    \* A retired apply sends nothing more (DeliveryQueue.owned); what it sent stays sent.
    /\ phase' = "idle" /\ left' = {} /\ refused' = {} /\ fresh' = TRUE /\ picked' = FALSE
    /\ cutShort' = (cutShort \/ phase = "applying")
    /\ UNCHANGED <<want, trailing>>
    \* The head write memory is in the room state store, written at once: every start
    \* keeps it. No hold is saved, and a process start is quiet until STARTUP_RECOVER_DELAY.
    \* WithGiveUp: the oldest write still queued may land while MXZ is not running (landed), so
    \* the head shows it at the start with no report read; the start looks at the head
    \* (StartLook), so a write it shows is what it showed, not a write it never showed.
    /\ \E landed \in IF WithGiveUp /\ spQueue # <<>> THEN BOOLEAN ELSE {FALSE} :
         LET shown == IF landed THEN Head(spQueue).v ELSE spShown
             queue == IF landed THEN Tail(spQueue) ELSE spQueue
             mem == StartLook(spMem, shown)
         IN /\ spShown' = shown
            /\ spMem' = mem
            /\ spQueue' = Orphan(IF process THEN Prior(queue) ELSE queue, spMem', "start")
            /\ spBlank' = IF shown = NoSp THEN spBlank ELSE (spBlank \ {shown}) \cap Values(spMem')
            /\ onlyRefused' = onlyRefused \ {shown}
    /\ holding' = FALSE /\ shownKind' = "person"
    /\ quiet' = (WithAdopt /\ process)
    \* The parked setpoint guard starts afresh and looks at the head at once (HeadDrivers.start:
    \* an ESPHome head is watched from its start, whatever it shows or its room does). A value
    \* kept from before the start was sent before it: its echo wait ends once none of it is
    \* queued (LateEnds), ECHO_TIMEOUT after the start in the code.
    /\ spDue' = {}
    /\ UNCHANGED <<target, adopted, writeInHold, pressedQueued, stolen,
                   shownLost, refusedKept, refusedStolen>>
    /\ UNCHANGED <<real, pos, head, storedMode, storedStamp, winRead, winChanged, storedWin, storedOverride>>
    /\ UNCHANGED <<lastChange, flipInDwell, flipLate, fanOverwritten, exceptionLost, falseHold, twoBehind, falseHoldTwoBehind,
                   pauseBroken, overrideBroken>>

Reload == WithReload /\ Start(FALSE, FALSE, fanShown)
Restart == WithRestart /\ \E t \in (IF WithFan THEN Tokens ELSE {fanShown}) : Start(TRUE, FALSE, t)
Crash == WithCrash /\ \E t \in (IF WithFan THEN Tokens ELSE {fanShown}) : Start(TRUE, TRUE, t)

(***************************************************************************)
(* WithAdopt: room 1's setpoint and changes made at its head               *)
(* (planner.report_steps, _head_adoption, planner.head_moved,              *)
(* planner.adopt_head_change, _async_adopt_head_change;                    *)
(* logic.HeadWriteMemory). The head is running,                            *)
(* so its setpoint field is fixed; only the setpoint moves. A head that    *)
(* lags shows MXZ's writes in order, each later (spQueue). Gates other     *)
(* than startup quiet are out of this model. Each queued write carries a   *)
(* ghost kind: "mxz" while the memory still holds its value, else what     *)
(* dropped it: a process start, a person's press of a remembered value     *)
(* ("echo"), or HeadWriteMemory.seen in an adoption or a write ("seen").  *)
(***************************************************************************)
others == <<real, boot, pos, latch, head, mode, stamp, storedMode, storedStamp, restoredOn,
            fanVars, winVars, ghosts, splitVars, leaveVars>>

\* The adopted kinds a rule still reads: "echo" and "seen" only until pressedQueued.
Kept(kinds, pressed) == IF pressed THEN kinds \ {"echo", "seen"} ELSE kinds

\* A report that moves the setpoint (_on_head_change): the parked setpoint guard looks first
\* (HeadDrivers.observe_parked runs before report_steps), the memory catches up, then the hold
\* is armed if the report is a change to adopt, and dropped if not.
Report(v, by) ==
    LET mem == Look(spMem)
        own == Own(mem, v)
        holds == ~own /\ v # target /\ ~quiet
    IN /\ spShown' = v /\ shownKind' = IF holds THEN by ELSE "person"
       /\ spMem' = IF own THEN CaughtUp(mem, v) ELSE mem
       /\ holding' = holds
       /\ spDue' = spDue \cap Outstanding(spMem')
       /\ onlyRefused' = onlyRefused \ {v}
       /\ spBlank' = (spBlank \ {v}) \cap Values(spMem')
       /\ shownLost' = (shownLost \/ ~KeptShown(spMem, mem))

\* number.async_set_native_value: a person sets the target in Home Assistant, which
\* ends a hold (target_written): the later change wins.
SetTarget == WithAdopt /\ \E v \in Targets :
    /\ v # target /\ target' = v /\ holding' = FALSE /\ shownKind' = "person"
    /\ UNCHANGED <<spShown, spQueue, spMem, quiet, adopted, writeInHold, pressedQueued,
                   lateVars, others>>

\* The apply's setpoint write (LocalDriver._async_apply, DeliveryQueue._async_issue; a parked
\* one, LocalDriver._async_park_setpoint): skipped while a hold counts (_head_change_settling),
\* looked at first (HeadDrivers.note_write, ParkedSetpointGuard.allow), remembered before it
\* goes out, and timed afresh (ParkedSetpointGuard.wrote): its value's echo wait starts again.
\* The head takes the call ("taken"), or (WithGiveUp, an ESPHome head) refuses it ("refused"):
\* Home Assistant's ESPHome integration raises only before the command is written to the
\* device, so a refused call never went out, and MXZ's write memory keeps nothing of it
\* (HeadDrivers.unsent, HeadWriteMemory.withdrawn). Or the call goes out with no error and the
\* head never shows it ("lost": a write it ignores, or one cancelled before it was sent): its
\* copy stays until the value's echo wait ends, and no report passes it before then.
WriteSp == WithAdopt /\ \E outcome \in IF WithGiveUp THEN {"taken", "refused", "lost"} ELSE {"taken"} :
    LET m0 == Look(spMem)
        m1 == Wrote(m0, target, spShown)
        never == outcome = "refused"
        m2 == IF never /\ CopySum(m1, target) > CopySum(m0, target) THEN Withdraw(m1, target) ELSE m1
        q1 == Orphan(Forgot(spQueue, Gone(spMem)), m2, "seen")
    IN
    /\ ~holding /\ spShown # target /\ Len(spQueue) < QueueMax
    \* The model writes only while the memory holds at most QueueMax + 1 entries. Without
    \* WithGiveUp no write is ever enabled with more, so this cuts nothing there; with it, a
    \* lost write leaves an entry that only its echo wait ends, and this keeps the model
    \* finite. The code's bound (HEAD_WRITES_REMEMBERED, 26 entries) is never near.
    /\ Len(spMem) <= QueueMax + 1
    /\ spMem' = m2
    /\ spQueue' = IF outcome = "taken" THEN Append(q1, [v |-> target, kind |-> "mxz", pre |-> FALSE]) ELSE q1
    \* A refused call never went out, so its value's echo wait is what it was before it
    \* (ParkedSetpointGuard.unsent). How long the wait is, is timing, outside this model.
    /\ spDue' = (spDue \ (IF never THEN {} ELSE {target})) \cap Outstanding(m2)
    /\ spBlank' = (IF spShown = NoSp /\ ~Own(m0, target) THEN spBlank \cup {target} ELSE spBlank) \cap Values(m2)
    /\ shownLost' = (shownLost \/ ~KeptShown(spMem, m0) \/ ~KeptShown(Showing(m0, spShown), m2))
    /\ writeInHold' = (writeInHold \/ holding)
    \* Main's store rule: a refused call leaves no copy in the memory.
    /\ refusedKept' = (refusedKept \/ (never /\ CopySum(m2, target) > CopySum(m0, target)))
    \* A call that never went out: its value is held only for it unless the memory held it
    \* before for another reason. A call that went out ends that.
    /\ onlyRefused' = IF never /\ (~Own(m0, target) \/ target \in onlyRefused)
                      THEN onlyRefused \cup {target} ELSE IF never THEN onlyRefused ELSE onlyRefused \ {target}
    /\ UNCHANGED <<target, spShown, holding, quiet, shownKind, adopted, pressedQueued, stolen,
                   refusedStolen, others>>

\* The lagging head shows the oldest write it hasn't shown yet.
HeadShows ==
    /\ WithAdopt /\ Len(spQueue) > 0
    /\ IF Head(spQueue).v = spShown
       THEN /\ spQueue' = Tail(spQueue)
            /\ UNCHANGED <<spShown, spMem, holding, shownKind, spDue, onlyRefused, spBlank, shownLost>>
       ELSE /\ spQueue' = Tail(Forgot(spQueue, Gone(spMem)))
            /\ Report(Head(spQueue).v, Head(spQueue).kind)
    /\ UNCHANGED <<target, quiet, adopted, writeInHold, pressedQueued, stolen,
                   refusedKept, refusedStolen, others>>

\* The guard looks with nothing to send: a park that finds the head at the target, and its
\* wakeup at the end of an echo wait (LocalDriver._async_park_setpoint, heads._on_parked_due).
\* A parked write the guard stops waiting for (the head woke, left off or was stopped, or MXZ
\* ran it) changes nothing in the memory: its copy stays until its value's echo wait ends.
ParkLook ==
    /\ WithGiveUp /\ WithAdopt /\ Gone(spMem) # {}
    /\ spMem' = Look(spMem) /\ spQueue' = Forgot(spQueue, Gone(spMem))
    /\ spDue' = spDue \cap Outstanding(spMem')
    /\ spBlank' = spBlank \cap Values(spMem')
    /\ shownLost' = (shownLost \/ ~KeptShown(spMem, spMem'))
    /\ UNCHANGED <<target, spShown, holding, quiet, shownKind, adopted, writeInHold,
                   pressedQueued, stolen, refusedVars, others>>

\* WithGiveUp: the head, parked off with nothing of MXZ's still on its way, shows no setpoint (an
\* ESPHome head that blanks it while off, or one that goes unknown), and reports so. MXZ looks at
\* it first, as for any report; nothing in the memory is shown, so nothing is caught up, and no
\* hold is armed. A later report from NoSp is the head showing a setpoint again: MXZ's write
\* landing (HeadShows), or a turn-on or press at the wall (PersonPress), which may be at the very
\* setpoint the head showed before it went blank.
HeadBlanks ==
    /\ WithGiveUp /\ WithAdopt /\ spShown # NoSp /\ spQueue = <<>> /\ ~holding
    /\ spShown' = NoSp
    /\ spMem' = Look(spMem)
    /\ spDue' = spDue \cap Outstanding(spMem')
    /\ spBlank' = spBlank \cap Values(spMem')
    /\ shownLost' = (shownLost \/ ~KeptShown(spMem, spMem'))
    /\ UNCHANGED <<target, spQueue, holding, quiet, shownKind, adopted, writeInHold,
                   pressedQueued, stolen, refusedVars, others>>

\* A value's echo wait ends, ECHO_TIMEOUT after MXZ last sent it (after the start, for one sent
\* before it). The guard's own assumption, as for an ignored write: by then a write the head
\* will show has shown, so none of the value is still queued.
LateEnds == WithGiveUp /\ WithAdopt /\ \E v \in Outstanding(spMem) \ spDue :
    /\ ~InQueue(spQueue, v)
    /\ spDue' = spDue \cup {v}
    /\ UNCHANGED <<target, spShown, spQueue, spMem, holding, quiet, shownKind, adopted, writeInHold,
                   pressedQueued, stolen, spBlank, shownLost, refusedVars, others>>

\* A person at the head's remote. Writes still queued at the head can land after it.
PersonPress == WithAdopt /\ \E v \in Setpoints :
    /\ v # spShown /\ Report(v, "person")
    /\ spQueue' = Orphan(Forgot(spQueue, Gone(spMem)), spMem', "echo")
    /\ pressedQueued' = (pressedQueued \/ \E i \in 1..Len(spQueue) : spQueue[i].v = v)
    /\ adopted' = Kept(adopted, pressedQueued')
    \* A due value the look forgets: not the one the head last showed (the first entry), which
    \* MXZ never forgets (a press back to it is no change, as on main). A write MXZ made while
    \* the head showed no setpoint, not shown since, is no value the head showed.
    /\ stolen' = (stolen \/ (v \in spDue /\ Len(Look(spMem)) > 0
                             /\ (Look(spMem)[1].v # v \/ v \in spBlank) /\ Own(spMem', v)))
    /\ pressedUnqueued' = (WithGiveUp /\ ~InQueue(spQueue, v)
                           /\ \E i \in 2..Len(Look(spMem)) : Look(spMem)[i].v = v)
    \* A press of a value held only for a refused call that never went out: a person's, unless
    \* it is what the head last showed (a press back to it is no change).
    /\ pressedRefused' = (v \in onlyRefused)
    /\ refusedStolen' = (refusedStolen \/ (v \in onlyRefused /\ Own(Look(spMem), v)
                                            /\ (Look(spMem)[1].v # v \/ v \in spBlank)))
    /\ UNCHANGED <<target, quiet, writeInHold, refusedKept, others>>

\* The hold ends (ADOPT_DELAY): a change that still counts becomes the room's target.
\* The ghost files an adopted write of MXZ's by how it got past the memory.
AdoptFires ==
    /\ WithAdopt /\ holding
    /\ holding' = FALSE
    /\ IF ~Own(spMem, spShown) /\ spShown # target /\ ~quiet
       THEN /\ target' = spShown
            /\ spMem' = IF Len(spMem) > 0 THEN Seen(spMem, spShown) ELSE spMem
            /\ spQueue' = Orphan(spQueue, spMem', "seen")
            /\ adopted' = Kept(adopted \cup (IF shownKind = "person" THEN {} ELSE {shownKind}), pressedQueued)
       ELSE UNCHANGED <<target, spMem, spQueue, adopted>>
    /\ shownKind' = "person"
    /\ UNCHANGED <<spShown, quiet, writeInHold, pressedQueued, lateVars, others>>

\* coordinator._on_startup_timer, STARTUP_RECOVER_DELAY after Home Assistant starts.
QuietEnds ==
    /\ WithAdopt /\ quiet
    /\ quiet' = FALSE
    /\ UNCHANGED <<target, spShown, spQueue, spMem, holding, shownKind, adopted, writeInHold,
                   pressedQueued, lateVars, others>>

\* Every step but a person's press sets the pulses back to FALSE.
Next ==
    \/ PersonPress
    \/ /\ \/ Decide \/ Reading \/ Tick \/ Select
          \/ PersonFan \/ HeadReports \/ FanAutoOnGesture \/ FanAutoOffGesture \/ Dump
          \/ WindowReads \/ PersonMode \/ OverrideSwitch
          \/ Reload \/ Restart \/ Crash
          \/ Deliver \/ Refuse
          \/ SetTarget \/ WriteSp \/ HeadShows \/ AdoptFires \/ QuietEnds
          \/ ParkLook \/ HeadBlanks \/ LateEnds
       /\ pressedUnqueued' = FALSE /\ pressedRefused' = FALSE

Spec == Init /\ [][Next]_vars

(***************************************************************************)
(* The rules. docs/formal/README.md says each in words and names the       *)
(* Hypothesis property on the real code that enforces the same rule.       *)
(***************************************************************************)

\* A manual fan choice is never written over. The exceptions are explicit, by name in
\* PickKinds: only a pick of kind "strict" is bound with none.
ManualFanKept == ~fanOverwritten

\* A strict pick MXZ has read is a hold, and shows as one, across every start.
ManualFanShown == (pick # None /\ pickKind = "strict" /\ pickSeen) => ~FanAutoOn

\* Read live, MXZ never holds a speed no person touched. (A start can: see the README's exceptions.)
NoFalseHold == ~falseHold

\* F1 (docs/formal/PARKED-FINDINGS.md): a head two or more different writes behind isn't a
\* person's pick either. fanOlder keeps those writes until the head reports the last one.
NoFalseHoldTwoBehind == ~falseHoldTwoBehind

\* No mode flip inside the dwell window, from any path, across any start.
NoFlipInDwell == ~flipInDwell

\* With the hold over and only the other mode calling, a Decide changes the mode, unless a
\* room's run in the mode is under way (finish-first; MXZModeHold.tla's WaitCapped bounds that).
NoExtraWait == ~flipLate

\* The hold's clock is the last real change: a start neither restarts nor forgets it.
HoldClockKept == stamp = lastChange

\* A start brings back the shared mode, the hold, the door/window state and an override.
RestartRestores == ~restoreBroken

\* After a Decide no head runs against the shared mode, apart from a head that refused
\* its command (the README's exceptions).
HeadsFollowMode == decided => \A r \in RoomIds \ refused : head[r] \in {mode, "fan_only", "off"}

\* After a Decide a paused head is off, and in a pause no fan is written and its call counts for nothing.
PauseStopsHead == /\ (decided /\ winState \in PausedStates /\ 1 \notin refused) => head[1] = "off"
                  /\ ~pauseBroken

\* A person's override holds until the window reads closed.
OverrideHolds == ~overrideBroken

\* A head is never sent a direction the record doesn't hold, unless a person has picked
\* a mode since that apply's decision: nothing a head does can leave the record behind.
RecordLeadsHeads == ~trailing

\* The target never takes a value that only MXZ's own writes put on the head. The ways
\* past the memory found in docs/STATE-MACHINES.md are each a rule of their own: a write
\* from before a process start (SM-1, fixed, checked), and a write still queued that a
\* person's press of a remembered value, or an adoption, dropped from the memory (SM-10).
OwnWriteNeverAdopted == "mxz" \notin adopted
StartWriteNeverAdopted == "start" \notin adopted

\* Not a checked property: SM-10's strict rule, which breaks after a person presses a value
\* MXZ still has queued (paths (b) and (c), an accepted known cost in
\* docs/formal/PARKED-FINDINGS.md). No config lists it and no cover needs it to break. It
\* stays only as the part QueuedWriteKept is built from.
QueuedWriteNeverAdopted == adopted \cap {"echo", "seen"} = {}

\* The part of SM-10 a report can tell apart: until a person presses a value MXZ still has
\* queued at the head, no queued write leaves the memory and is adopted. It is main's formula,
\* with no excuse for either SM-11 path. Path (i), MXZ taking back the copy of a write the head
\* may still show, is closed since fix round 8: no copy is taken back before its value's echo
\* wait ends (mutant A12, fix round 7's hand-back, breaks this rule). Path (ii) is closed since
\* fix round 9 and has its own rule, below.
QueuedWriteKept == pressedQueued \/ QueuedWriteNeverAdopted

\* SM-11 path (ii) (docs/formal/PARKED-FINDINGS.md), fixed in fix round 9: a press of a value the
\* memory holds as a write still to come, inside its echo wait, that the head lost, reads as that
\* write landing, as SM-10 (b) accepts, but passes none of MXZ's earlier writes that can still
\* land (CaughtUp's kept writes; mutant A15 breaks this rule). A refused call never went out and
\* leaves no entry to press (Withdraw). Once a value's echo wait has ended it is forgotten, so a
\* press of it passes nothing (GivenUpPressIsAPerson). ci-adopt-giveup checks it as an invariant.
QueuedWriteKeptOnAPressOfAnUnqueuedWrite == pressedQueued \/ QueuedWriteNeverAdopted

\* No setpoint write to a head while a change made at it holds.
HoldBlocksWrite == ~writeInHold

\* Main's store rule (test_a_refused_write_leaves_no_copy_in_the_store): a call the head
\* refused leaves no copy in MXZ's write memory, at no time and across every start.
RefusedLeavesNoCopy == ~refusedKept

\* A press of a value whose only write was refused, and so never went out, is a person's: it
\* is never read as MXZ's own write landing.
RefusedPressIsAPerson == ~refusedStolen

\* A look forgets every value whose echo wait has ended, all but the entry the head last
\* showed (HeadWriteMemory.abandoned, the model's Abandon): none is left waited on or held.
LookForgetsEveryDueValue == Gone(Look(spMem)) = {}

\* An entry the memory keeps first with no copy is a value the head has shown: a write MXZ made
\* while the head showed no setpoint, refused (HeadWriteMemory.withdrawn) or with its echo wait
\* over (HeadWriteMemory.expired), is forgotten, never left as what the head last showed.
UnshownWriteNotKeptAsShown == (Len(spMem) > 0 /\ spMem[1].n = 0) => spMem[1].v \notin spBlank

\* Review 11 finding 1: the other way round, a first entry that counts a copy is a write the head
\* never showed. The value the head showed is first with no copy, and MXZ's writes of it after it
\* (Wrote and CaughtUp, WithGiveUp), so the forget steps, which may take a first entry only when it
\* counts a copy, never take it. Mutant A22 (a report leaves the copies on it) breaks this.
CopiedFirstIsUnshown == (Len(spMem) > 0 /\ spMem[1].n > 0) => spMem[1].v \in spBlank

\* The value the head showed (the memory's first entry, unless that is a write the head never
\* showed) is never forgotten by a refusal or an echo wait's end, even while the head shows no
\* setpoint: a later turn-on at it is no change, as on main. Mutant A21 (a write of the shown
\* value while the head shows none merges into it, as at f944ab1) breaks this.
ShownValueNeverForgotten == ~shownLost

\* (a) A write MXZ forgot is never adopted when it lands: the memory forgets a value only once
\* its echo wait has ended.
ForgottenWriteNeverAdopted == "forgot" \notin adopted

\* (b) Once a value's echo wait has ended, a person's press of it is never read as MXZ's own,
\* across reloads and restarts, unless it is the value the head last showed (the memory's first
\* entry, never forgotten). Inside the echo wait the press still reads as MXZ's (SM-10 (b)).
GivenUpPressIsAPerson == ~stolen

\* Leave the head on at target (WithLeave). After a Decide a room is left alone only in the
\* shared mode: a flip, or a person's pick of the mode, takes it out at the next Decide unless
\* its head already shows the new mode, and then it is left alone in that one.
AloneInSharedMode == decided => \A r \in RoomIds : alone[r] \in {None, mode}

\* After a Decide a left-alone room has no call and no run: it asks nothing of arbitration.
AloneHasNoCall == decided => \A r \in RoomIds : alone[r] # None => latch[r] = "" /\ Demand(pos[r]) = None

\* After MXZ parks a head, its room is left alone again only once its next run ends, or a start
\* finds the head on in the shared mode: MXZ never turns a parked head on to idle it.
NoWakeToIdle == ~aloneWoke

\* MXZ never parks a head that is on in the mode a Decide chooses while its room is left alone
\* (in that mode, or in the old one with its head pressed into the new one before a flip) or
\* calls or runs in it, unless a pause or a call the other way takes it out
\* (never_off.py; #198, #199). The code also lets a park out for a person's disable, the
\* Coordinator switch, a floor, a lost reading and the overrun check, none of which is modeled.
NoOffWhileLeftOn == ~offLeftOn

(***************************************************************************)
(* Reachability. Each of these is expected to BREAK, in the config named   *)
(* for it: a path to the thing exists, so the rule above it isn't vacuous. *)
(***************************************************************************)
NeverFlips == mode = "cool"
NeverHoldBlocksACall == ~(decided /\ stamp # NoTime /\ real - stamp < H
                          /\ \E r \in RoomIds : Demand(pos[r]) \in Modes /\ Demand(pos[r]) # mode)
NeverStrictHoldAcrossAStart == ~(pick # None /\ pickKind = "strict" /\ pickSeen /\ fanRestore = "held")
NeverKnownExceptionLosesAPick == ~exceptionLost
NeverPaused == ~(decided /\ winState = Paused)
NeverOverrideRunning == ~(decided /\ winOverride = "manual" /\ winRead = "open" /\ head[1] \in Modes)
NeverPauseRestored == ~(~decided /\ boot > 0 /\ winState = Paused)
NeverLagEcho == ~(fanSent # None /\ fanCmd = fanSent /\ fanShown = fanPrev /\ fanShown # fanCmd)
NeverTwoBehindEcho == ~(decided /\ twoBehind /\ fanShown \in fanOlder /\ ~fanLatched)
NeverRefused == refused = {}
NeverCutShort == ~cutShort
NeverAdopts == target \in Targets
NeverLatePreStartWrite == ~(~quiet /\ \E i \in 1..Len(spQueue) : spQueue[i].pre)
NeverForgets == Gone(spMem) = {}
NeverPressesUnqueued == ~pressedUnqueued
NeverPressesARefusedValue == ~pressedRefused
NeverWritesWithNoSetpointShown == spBlank = {}
NeverKeepsAShownValueApart == ~(Len(spMem) > 1 /\ spMem[1].v = spMem[2].v)
NeverLeftAlone == \A r \in RoomIds : alone[r] = None
=============================================================================
