// The head keeps showing the old speed until the command lands.
const SPEED: Record<string, string> = { auto: "auto", r0: "low", r1: "medium", r2: "high" };

const fanAuto = (v: any) => (v.fanRestore !== "none" ? v.fanRestore === "free" : !v.fanLatched);

export const title = "A person's fan pick and Fan auto";

export const state = (v: any) => {
  if (v.fanCmd === "none" && v.fanRestore === "none") return "No fan command yet";
  const status = fanAuto(v) ? "Fan auto on" : "Fan auto off";
  const waiting = v.fanPending === "none" ? "" : `, awaiting ${SPEED[v.fanPending]}`;
  const start = v.fanRestore === "none" ? "" : ", starting up";
  return `${status}, head shows ${SPEED[v.fanShown]}${waiting}${start}`;
};

export const group = (v: any) =>
  v.fanOverwritten || v.falseHold || v.twoBehind || v.falseHoldTwoBehind ? "broken"
    : v.fanRestore !== "none" ? "starting" : fanAuto(v) ? "driving" : "held";

export const colors = { driving: "blue", held: "orange", starting: "purple", broken: "pink" };

export const step = (action: string, from: any, to: any) => {
  switch (action) {
    case "Decide":
      if (to.fanLatched && !from.fanLatched) return "MXZ holds the pick";
      if (to.fanPending !== "none" && from.fanPending === "none") return `MXZ sends ${SPEED[to.fanPending]}`;
      if (to.fanDeferred) return "MXZ waits for confirmation";
      if (!to.fanLatched && from.fanLatched) return "auto ends the hold";
      return to.fanShown !== from.fanShown ? `MXZ writes ${SPEED[to.fanShown]}` : "MXZ recognizes the speed";
    case "PersonFan":
      return `a person picks ${SPEED[to.fanShown]}`;
    case "FanAutoOnGesture":
      return "Fan auto on";
    case "FanAutoOffGesture":
      return "Fan auto off";
    case "HeadReports":
      return "the command lands";
    case "Restart":
      return "Home Assistant restarts";
    case "Crash":
      return "Home Assistant crashes and restarts";
    case "Dump":
      return "Home Assistant saves restore data";
    case "Reading":
      return "the room's temperature changes";
    default:
      return action;
  }
};
