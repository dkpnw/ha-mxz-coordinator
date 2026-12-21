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
(* memory (HeadWriteState.fan) and the door/window records are             *)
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
\*   echo      one of the last two speeds commanded (the known exception)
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
\* ci-adopt-giveup adds unsent refusals, silent loss, deadlines and blank displays.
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
    fanWire,            \* the speed the head has yet to report (WithLag)
    fanPending,         \* the speed MXZ is waiting for
    fanCmd, fanPrev,    \* HeadWriteState.fan.last and prior
    fanDeferred,        \* ghost: a decision waited on a different speed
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
    twoBehind,          \* MXZ sent a second fan command before the head reported the first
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
    spConfirmed,        \* last confirmed setpoint, or NoSp
    spPending,          \* setpoint MXZ is waiting for, or NoSp
    spWire,             \* ghost: what the head can still show, independent of MXZ's memory
    spOwed,             \* ghost: last accepted send still awaiting evidence or expiry, even if lost
    spOverlap,          \* ghost: a second write went out before the first was resolved
    holding,            \* the adopt hold is armed (the clock's heal wait, kind "adopt")
    quiet,              \* coordinator._startup_quiet
    shownKind,          \* ghost: while a hold counts, what put spShown there: "person", or a
                        \* queued write's kind. Only AdoptFires reads it, and only Report arms a
                        \* hold, setting it, so with no hold it is dead and kept at "person".
    adopted,            \* ghost: the kinds of MXZ's own writes the target took
    writeInHold,        \* ghost: MXZ wrote room 1's setpoint while a hold counted
    pressedQueued,      \* ghost: a person pressed a value MXZ still had queued at the head
    \* WithGiveUp: a head that can refuse or silently lose a setpoint.
    spExpired,          \* deadline reached, before the next look
    stolen,             \* ghost: an expired write explained a person's press
    pressedUnqueued,    \* ghost: a press matched a lost write inside its wait
    unshown,            \* ghost: a write became confirmed without being shown
    shownLost,          \* ghost: a refusal or an echo wait's end took the value the head showed
    \* Ghosts for a refused call (WithGiveUp), which on an ESPHome head never went out.
    refusedKept,        \* a refused call left a copy in the memory (main's store rule broken)
    onlyRefused,        \* values refused and not since shown or sent
    refusedStolen,      \* a press of such a value was read as MXZ's own
    blankWrite,         \* ghost: the value just sent with the display blank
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
lateVars == <<spExpired, stolen, unshown, shownLost, refusedVars>>
\* Ghosts for the press and blank-display covers:
\* Next clears them on other actions, so they split no state but the one
\* right after the press or write.
pulses == <<pressedUnqueued, pressedRefused, blankWrite>>
leaveVars == <<alone, resumed, parked, aloneWoke, offLeftOn>>
adoptVars == <<target, spShown, spConfirmed, spPending, spWire, spOwed, spOverlap, holding, quiet, shownKind, adopted, writeInHold,
               pressedQueued, lateVars>>
fanVars == <<fanShown, fanWire, fanCmd, fanPrev, fanPending, fanDeferred, fanIdx, fanLatched, fanRestore, saved>>
winVars == <<winRead, winChanged, winState, winOverride, storedWin, storedOverride>>
ghosts == <<lastChange, decided, pick, pickKind, pickSeen, gesture, flipInDwell, flipLate,
            fanOverwritten, exceptionLost, falseHold, twoBehind, falseHoldTwoBehind, restoreBroken,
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

Memory == [cmd |-> fanCmd, prev |-> fanPrev, idx |-> fanIdx, latched |-> fanLatched]

\* fan_latch.hold_at
HoldAt(f, o) == [f EXCEPT !.latched = TRUE, !.prev = o, !.cmd = o]
\* fan_latch.adopt; `i` NoIdx resumes from the ceiling, as the switch does.
Adopt(f, o, i) ==
    [f EXCEPT !.latched = FALSE, !.prev = IF f.cmd = None THEN o ELSE f.cmd, !.cmd = o,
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
    ELSE LET remembered == o \in {f.cmd, f.prev}
             ours == InCeiling(o) /\ (f.cmd = None \/ remembered \/ act = "fan_only")
         IN IF ~ours THEN [f |-> HoldAt(f, o), held |-> TRUE]
            ELSE LET g == [f EXCEPT !.latched = FALSE,
                                    !.prev = IF remembered THEN f.prev ELSE o,
                                    !.cmd = IF remembered THEN f.cmd ELSE o]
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
Observe(f, o, act, delta) ==
    IF fanRestore # None THEN Reconcile(f, o, fanRestore = "held", act)
    ELSE IF o = "auto" THEN [f |-> AtAuto(f), held |-> FALSE]
    ELSE IF f.cmd = None
    THEN IF SeedIsOwnIdle(o, act)
         THEN [f |-> [f EXCEPT !.latched = FALSE, !.prev = o, !.cmd = o], held |-> FALSE]
         ELSE IF SeedMatchesBoost(o, act, delta)
         THEN [f |-> Adopt(f, o, RungIdx(o)), held |-> FALSE]
         ELSE [f |-> HoldAt(f, o), held |-> TRUE]
    ELSE IF o \notin {f.cmd, f.prev}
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

\* HeadWriteState.fan_sent keeps the previous token on a retry.
Rolled(f, t) ==
    IF t = None \/ t = f.cmd THEN f
    ELSE [f EXCEPT !.prev = IF f.cmd = None THEN t ELSE f.cmd, !.cmd = t]

\* FanHold.auto_is_on (fan_latch.FanLatch.holds)
FanAutoOn == IF fanRestore # None THEN fanRestore = "free" ELSE ~fanLatched

\* The two records saved together on a clean stop (fan and head_write_state).
Dumped == [has |-> TRUE, held |-> ~FanAutoOn, last |-> fanCmd, prior |-> fanPrev, pending |-> fanPending]
NoDump == [has |-> FALSE, held |-> FALSE, last |-> None, prior |-> None, pending |-> None]

\* switch.py's restore eligibility in FanHold.restore.
Eligible(t) == IF InCeiling(t) THEN t ELSE "auto"

\* The mode a start would read from the record (restore_shared_mode, no restore data).
Recorded == IF storedMode = None THEN "cool" ELSE storedMode

\* A look at the deadline drops only the pending value. A report matches
\* either that live write or the last value already confirmed.
Look == IF spExpired THEN NoSp ELSE spPending
Own(pending, v) == v # NoSp /\ v \in {spConfirmed, pending}

\* NoSp keeps the empty slot the same type as the numeric setpoints.
NoWire == [v |-> NoSp, kind |-> "mxz", pre |-> FALSE]
\* Classify a later echo by the step that first lost track of the write.
Orphan(w, cause) ==
    IF w.v # NoSp /\ w.kind = "mxz" /\ w.v \notin {spConfirmed', spPending'}
    THEN [w EXCEPT !.kind = cause] ELSE w

\* Check the resulting memory against what the head showed. A blank
\* display cannot establish a new value or erase a previous confirmation.
CheckConfirmation(expected) ==
    /\ unshown' = (unshown \/ spConfirmed' \notin {NoSp, spConfirmed, spShown'})
    /\ shownLost' = (shownLost \/ (expected # NoSp /\ spConfirmed' # expected))

TypeOK ==
    /\ real \in 0..MaxReal /\ boot \in 0..MaxReal
    /\ pos \in [RoomIds -> Readings]
    /\ latch \in [RoomIds -> {""} \cup Modes]
    /\ head \in [RoomIds -> {"off", "fan_only"} \cup Modes]
    /\ mode \in Modes /\ storedMode \in {None} \cup Modes
    /\ fanShown \in Tokens /\ fanWire \in {None} \cup Tokens
    /\ fanCmd \in {None} \cup Tokens /\ fanPrev \in {None} \cup Tokens
    /\ fanPending \in {None} \cup Tokens /\ saved.pending \in {None} \cup Tokens
    /\ fanDeferred \in BOOLEAN /\ twoBehind \in BOOLEAN
    /\ fanIdx \in {NoIdx} \cup 0..2 /\ fanLatched \in BOOLEAN
    /\ fanRestore \in {None, "held", "free"}
    /\ winRead \in {"open", "closed", None}
    /\ winState \in OpeningStates /\ storedWin \in OpeningStates
    /\ winOverride \in {None, "switch", "manual"}
    /\ storedOverride \in {None, "switch", "manual"}
    /\ pick \in {None} \cup Tokens /\ pickKind \in {None} \cup PickKinds
    /\ phase \in {"idle", "applying"} /\ left \subseteq RoomIds /\ refused \subseteq RoomIds
    /\ want \in [RoomIds -> {"off", "fan_only"} \cup Modes]
    /\ target \in Setpoints /\ spShown \in Setpoints \cup {NoSp}
    /\ spConfirmed \in Setpoints \cup {NoSp} /\ spPending \in Setpoints \cup {NoSp}
    /\ spWire \in [v : Setpoints \cup {NoSp}, kind : WriteKinds, pre : BOOLEAN]
    /\ spOwed \in Setpoints \cup {NoSp} /\ spOverlap \in BOOLEAN
    /\ shownKind \in WriteKinds \cup {"person"} /\ adopted \subseteq WriteKinds
    /\ pressedQueued \in BOOLEAN
    /\ spExpired \in BOOLEAN /\ stolen \in BOOLEAN
    /\ pressedUnqueued \in BOOLEAN /\ unshown \in BOOLEAN /\ shownLost \in BOOLEAN
    /\ refusedKept \in BOOLEAN /\ onlyRefused \subseteq Setpoints /\ refusedStolen \in BOOLEAN
    /\ pressedRefused \in BOOLEAN /\ blankWrite \in Setpoints \cup {NoSp}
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
    /\ fanShown = "auto" /\ fanWire = None /\ fanCmd = None /\ fanPrev = None
    /\ fanPending = None /\ fanDeferred = FALSE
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
    /\ spWire = NoWire /\ spOwed = NoSp /\ spOverlap = FALSE
    /\ spConfirmed = spShown /\ spPending = NoSp /\ holding = FALSE
    /\ quiet = FALSE /\ shownKind = "person" /\ adopted = {} /\ writeInHold = FALSE
    /\ pressedQueued = FALSE
    /\ spExpired = FALSE /\ stolen = FALSE /\ pressedUnqueued = FALSE /\ unshown = FALSE /\ shownLost = FALSE
    /\ refusedKept = FALSE /\ onlyRefused = {} /\ refusedStolen = FALSE /\ pressedRefused = FALSE /\ blankWrite = NoSp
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
        send == IF fanPending = None THEN fan.token ELSE None
        written == send # None
        rolled == Rolled(fan.f, send)
        lands == written /\ ~WithLag
        overwritesPick == written /\ pick # None /\ send # pick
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
    /\ fanShown' = IF lands THEN send ELSE fanShown
    /\ fanWire' = IF written /\ WithLag THEN send ELSE fanWire
    /\ fanPending' = IF written /\ WithLag THEN send ELSE fanPending
    /\ fanDeferred' = (~written /\ fanWire # None /\ fan.token # None /\ fan.token # fanWire)
    /\ fanCmd' = rolled.cmd /\ fanPrev' = rolled.prev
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
    /\ twoBehind' = (twoBehind \/ (written /\ fanWire # None))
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
    /\ fanShown' = t /\ fanWire' = None
    /\ pick' = IF t = "auto" THEN None ELSE t
    /\ pickKind' = IF t = "auto" THEN None
                   ELSE IF fanRestore # None THEN "outage"
                   ELSE IF fanCmd = None THEN "seed"
                   ELSE IF ~fanLatched /\ t \in {fanCmd, fanPrev} THEN "echo"
                   ELSE "strict"
    /\ pickSeen' = FALSE
    /\ gesture' = (t # "auto")
    /\ fanPending' = None /\ fanDeferred' = FALSE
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
    /\ fanWire # None
    /\ fanShown' = fanWire /\ fanWire' = None
    /\ pick' = IF pick = fanWire THEN pick ELSE None
    /\ pickKind' = IF pick = fanWire THEN pickKind ELSE None
    /\ fanPending' = None /\ fanDeferred' = FALSE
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
       IN fanCmd' = a.cmd /\ fanPrev' = a.prev
          /\ fanIdx' = a.idx /\ fanLatched' = a.latched
    /\ pick' = None /\ pickKind' = None /\ pickSeen' = FALSE
    \* A write still unreported can land after this and read as a new speed.
    /\ gesture' = (fanWire # None)
    /\ decided' = FALSE
    /\ UNCHANGED <<real, boot, pos, latch, head, mode, stamp, storedMode, storedStamp, restoredOn,
                   fanShown, fanWire, fanPending, fanDeferred, saved, winVars>>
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
    /\ fanCmd' = fanShown /\ fanLatched' = TRUE
    /\ pick' = fanShown /\ pickSeen' = TRUE /\ gesture' = TRUE
    /\ pickKind' = IF fanWire # None THEN "inflight" ELSE "strict"
    /\ decided' = FALSE
    /\ UNCHANGED <<real, boot, pos, latch, head, mode, stamp, storedMode, storedStamp, restoredOn,
                   fanShown, fanWire, fanPending, fanDeferred, fanIdx, saved, winVars>>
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
                   fanShown, fanWire, fanCmd, fanPrev, fanPending, fanDeferred, fanIdx, fanLatched, fanRestore, winVars>>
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
    /\ fanWire' = IF moved THEN None ELSE fanWire
    /\ fanLatched' = FALSE
    /\ fanIdx' = NoIdx
    /\ fanRestore' = IF ~record.has THEN None ELSE IF record.held THEN "held" ELSE "free"
    /\ fanCmd' = IF carries THEN Eligible(record.last) ELSE None
    /\ fanPrev' = IF carries THEN Eligible(IF record.prior = None THEN record.last ELSE record.prior)
                  ELSE None
    /\ fanPending' = IF moved THEN None ELSE record.pending
    /\ fanDeferred' = FALSE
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
    \* reconcile_startup needs new evidence. A matching display can
    \* still be the old confirmation after a write to a blank head.
    /\ \E landed \in IF WithGiveUp /\ spWire.v # NoSp THEN BOOLEAN ELSE {FALSE} :
         LET shown == IF landed THEN spWire.v ELSE spShown
             matches == shown # NoSp /\ shown = Look /\ shown # spConfirmed
             restored == IF matches THEN NoSp ELSE Look
             wire == IF landed \/ spWire = NoWire THEN NoWire
                     ELSE IF process THEN [spWire EXCEPT !.pre = TRUE] ELSE spWire
         IN /\ spShown' = shown
            /\ spConfirmed' = IF matches THEN shown ELSE spConfirmed
            /\ spPending' = restored
            /\ spWire' = Orphan(wire, "start")
            \* Judge the observation independently of the restored record.
            /\ spOwed' = IF shown = spOwed /\ shown # spConfirmed THEN NoSp ELSE spOwed
            /\ CheckConfirmation(IF landed /\ spWire.v = spOwed THEN shown ELSE spConfirmed)
            /\ onlyRefused' = onlyRefused \ {shown}
    /\ holding' = FALSE /\ shownKind' = "person"
    /\ quiet' = (WithAdopt /\ process)
    /\ spExpired' = FALSE
    /\ UNCHANGED <<target, adopted, writeInHold, pressedQueued, stolen, spOverlap,
                   refusedKept, refusedStolen>>
    /\ UNCHANGED <<real, pos, head, storedMode, storedStamp, winRead, winChanged, storedWin, storedOverride>>
    /\ UNCHANGED <<lastChange, flipInDwell, flipLate, fanOverwritten, exceptionLost, falseHold, twoBehind, falseHoldTwoBehind,
                   pauseBroken, overrideBroken>>

Reload == WithReload /\ Start(FALSE, FALSE, fanShown)
Restart == WithRestart /\ \E t \in (IF WithFan THEN Tokens ELSE {fanShown}) : Start(TRUE, FALSE, t)
Crash == WithCrash /\ \E t \in (IF WithFan THEN Tokens ELSE {fanShown}) : Start(TRUE, TRUE, t)

(***************************************************************************)
(* WithAdopt: one local setpoint. HeadWriteState holds confirmed and       *)
(* pending values. Only the environment and the oracles see spWire.       *)
(***************************************************************************)
others == <<real, boot, pos, latch, head, mode, stamp, storedMode, storedStamp, restoredOn,
            fanVars, winVars, ghosts, splitVars, leaveVars>>

\* classify_report expires first. Only an own report can change confirmed
\* here. A person's edit must survive the adoption delay first.
Report(v, by) ==
    LET own == Own(Look, v)
        holds == ~own /\ v # target /\ ~quiet
    IN /\ spShown' = v /\ shownKind' = IF holds THEN by ELSE "person"
       /\ spConfirmed' = IF own THEN v ELSE spConfirmed
       /\ spPending' = IF v = Look THEN NoSp ELSE Look
       /\ spOwed' = IF v = spOwed THEN NoSp ELSE spOwed
       /\ spExpired' = FALSE
       /\ holding' = holds
       /\ onlyRefused' = onlyRefused \ {v}
       /\ stolen' = (stolen \/ (by = "person" /\ spExpired /\ v = spPending /\ v # spConfirmed /\ own))
       /\ refusedStolen' = (refusedStolen \/ (by = "person" /\ v \in onlyRefused /\ own))
       /\ UNCHANGED <<target, quiet, writeInHold, refusedKept, spOverlap, unshown, shownLost, others>>

\* A later target edit cancels the hold. The next send uses the latest target.
SetTarget == WithAdopt /\ \E v \in Targets :
    /\ v # target /\ target' = v /\ holding' = FALSE /\ shownKind' = "person"
    /\ UNCHANGED <<spShown, spConfirmed, spPending, spWire, spOwed, spOverlap, quiet, adopted,
                   writeInHold, pressedQueued, lateVars, others>>

\* One ordinary delivery. A refused call never went out. A lost call went
\* out but will never land. Only MXZ's memory gates the send. A matching
\* press counts as confirmation even if the original packet arrives later.
WriteSp == WithAdopt /\ \E outcome \in IF WithGiveUp THEN {"taken", "refused", "lost"} ELSE {"taken"} :
    LET baseline == IF spShown = NoSp THEN spConfirmed ELSE spShown
        never == outcome = "refused"
    IN
    /\ ~holding /\ spShown # target /\ Look = NoSp
    /\ spConfirmed' = baseline
    /\ spPending' = IF never THEN NoSp ELSE target
    /\ spWire' = IF outcome = "taken" THEN [v |-> target, kind |-> "mxz", pre |-> FALSE] ELSE spWire
    \* Observe what went out, even if no packet will ever land.
    /\ spOwed' = IF outcome = "refused" THEN spOwed ELSE target
    /\ spOverlap' = (spOverlap \/ (~never /\ (spOwed # NoSp \/ (spWire.v # NoSp /\ spWire.kind # "echo"))))
    /\ blankWrite' = IF spShown = NoSp /\ ~never THEN target ELSE NoSp
    /\ spExpired' = FALSE /\ writeInHold' = (writeInHold \/ holding)
    /\ refusedKept' = (refusedKept \/ (never /\ spPending' # NoSp))
    /\ onlyRefused' = IF never /\ target # baseline THEN onlyRefused \cup {target}
                      ELSE onlyRefused \ {target}
    /\ UNCHANGED <<target, spShown, holding, quiet, shownKind, adopted, pressedQueued,
                   stolen, refusedStolen, others>>
    /\ CheckConfirmation(IF spShown # NoSp THEN spShown ELSE spConfirmed)

HeadShows ==
    /\ WithAdopt /\ spWire.v # NoSp
    /\ spWire' = NoWire
    /\ IF spWire.v = spShown
       THEN UNCHANGED <<spShown, spConfirmed, spPending, holding, shownKind, lateVars,
                        target, quiet, writeInHold, spOwed, spOverlap, others>>
       ELSE Report(spWire.v, spWire.kind)
    /\ UNCHANGED <<adopted, pressedQueued>>

\* A timeout can run first, or the next report or delivery can do the look.
ParkLook ==
    /\ WithGiveUp /\ WithAdopt /\ spExpired /\ spPending # NoSp
    /\ spPending' = Look /\ spExpired' = FALSE
    /\ spConfirmed' = spConfirmed
    /\ spWire' = Orphan(spWire, "forgot")
    /\ UNCHANGED <<target, spShown, holding, quiet, shownKind, adopted, writeInHold,
                   pressedQueued, spOwed, spOverlap, stolen, refusedVars, others>>
    /\ CheckConfirmation(spConfirmed)

HeadBlanks ==
    /\ WithGiveUp /\ WithAdopt /\ spShown # NoSp /\ spWire = NoWire /\ ~holding
    /\ spShown' = NoSp /\ spPending' = Look /\ spExpired' = FALSE
    /\ UNCHANGED <<target, spWire, spConfirmed, spOwed, spOverlap, holding, quiet, shownKind, adopted,
                   writeInHold, pressedQueued, stolen, unshown, shownLost, refusedVars, others>>

\* Environment assumption: a packet that will land does so before its deadline.
LateEnds == WithGiveUp /\ WithAdopt /\ spPending # NoSp /\ ~spExpired
    /\ spWire.v # spPending
    /\ spExpired' = TRUE /\ spOwed' = NoSp
    /\ UNCHANGED <<target, spShown, spWire, spConfirmed, spPending, spOverlap, holding, quiet,
                   shownKind, adopted, writeInHold, pressedQueued, stolen, unshown, shownLost, refusedVars, others>>

\* A matching press is indistinguishable from confirmation. Keep the possible
\* late packet as an echo until it lands or another accepted send replaces it.
PersonPress == WithAdopt /\ \E v \in Setpoints :
    /\ v # spShown /\ Report(v, "person")
    /\ spWire' = IF spWire.v = v THEN [spWire EXCEPT !.kind = "echo"] ELSE spWire
    /\ pressedQueued' = (pressedQueued \/ spWire.v = v)
    /\ UNCHANGED adopted
    /\ pressedUnqueued' = (WithGiveUp /\ Look = v /\ spWire.v # v)
    /\ pressedRefused' = (v \in onlyRefused)

\* mark_pressed commits the person's value in a field MXZ remembers.
AdoptFires ==
    /\ WithAdopt /\ holding
    /\ holding' = FALSE
    /\ UNCHANGED spPending
    /\ IF ~Own(spPending, spShown) /\ spShown # target /\ ~quiet
       THEN /\ target' = spShown
            /\ spConfirmed' = IF spConfirmed # NoSp \/ spPending # NoSp THEN spShown ELSE spConfirmed
            /\ adopted' = IF shownKind = "person" THEN adopted ELSE adopted \cup {shownKind}
       ELSE UNCHANGED <<target, spConfirmed, adopted>>
    /\ spWire' = Orphan(spWire, "seen")
    /\ shownKind' = "person"
    /\ UNCHANGED <<spShown, quiet, writeInHold, pressedQueued, spOwed, spOverlap, lateVars, others>>

QuietEnds ==
    /\ WithAdopt /\ quiet
    /\ quiet' = FALSE
    /\ UNCHANGED <<target, spShown, spConfirmed, spPending, spWire, spOwed, spOverlap, holding,
                   shownKind, adopted, writeInHold, pressedQueued, lateVars, others>>

\* Each cover pulse lasts just one step.
Next ==
    \/ PersonPress /\ blankWrite' = NoSp
    \/ WriteSp /\ pressedUnqueued' = FALSE /\ pressedRefused' = FALSE
    \/ /\ \/ Decide \/ Reading \/ Tick \/ Select
          \/ PersonFan \/ HeadReports \/ FanAutoOnGesture \/ FanAutoOffGesture \/ Dump
          \/ WindowReads \/ PersonMode \/ OverrideSwitch
          \/ Reload \/ Restart \/ Crash
          \/ Deliver \/ Refuse
          \/ SetTarget \/ HeadShows \/ AdoptFires \/ QuietEnds
          \/ ParkLook \/ HeadBlanks \/ LateEnds
       /\ pressedUnqueued' = FALSE /\ pressedRefused' = FALSE /\ blankWrite' = NoSp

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

\* F1: observe actual sends, independently of MXZ's pending field. A second
\* distinct speed would put the head two behind and could cause a false hold.
AtMostOneFanInFlight == ~twoBehind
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

\* A matching press can stand in for the echo (SM-10). Until then,
\* adoption must preserve any other write that can still land.
QueuedWriteNeverAdopted == adopted \cap {"echo", "seen"} = {}
QueuedWriteKept == "seen" \notin adopted /\ (pressedQueued \/ QueuedWriteNeverAdopted)
AtMostOneWriteInFlight ==
    /\ ~spOverlap /\ (spWire.v # NoSp => QueueMax = 1)
    /\ (spOwed # NoSp => spPending = spOwed /\ ~spExpired)
HoldBlocksWrite == ~writeInHold

\* A refused call went nowhere. A lost call can explain a report only
\* until its deadline. Neither can erase what the head already showed.
RefusedLeavesNoCopy == ~refusedKept
RefusedPressIsAPerson == ~refusedStolen
\* The deadline ends the obligation. The first look must also remove
\* the pending field, unless a new send has started another wait.
LookForgetsEveryDueValue ==
    /\ (spExpired => Look = NoSp)
    /\ (~spExpired /\ spOwed = NoSp => spPending = NoSp)
UnshownWriteNotKeptAsShown == ~unshown
ShownValueNeverForgotten == ~shownLost
ForgottenWriteNeverAdopted == "forgot" \notin adopted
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
NeverLagEcho == ~(fanWire # None /\ fanCmd = fanWire /\ fanShown = fanPrev /\ fanShown # fanCmd)
NeverDefersFanMidFlight == ~(decided /\ fanDeferred)
NeverRefused == refused = {}
NeverCutShort == ~cutShort
NeverAdopts == target \in Targets
NeverLatePreStartWrite == ~(~quiet /\ spWire.v # NoSp /\ spWire.pre)
NeverForgets == ~spExpired
NeverPressesUnqueued == ~pressedUnqueued
NeverPressesARefusedValue == ~pressedRefused
NeverWritesWithNoSetpointShown == ~(blankWrite # NoSp /\ spConfirmed = NoSp)
NeverWritesConfirmedWhileBlank == ~(blankWrite # NoSp /\ blankWrite = spConfirmed)
NeverLeftAlone == \A r \in RoomIds : alone[r] = None
=============================================================================
