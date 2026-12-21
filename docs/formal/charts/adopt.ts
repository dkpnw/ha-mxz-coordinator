// The display and the target are visible. Pending describes what MXZ still
// expects, even when a matching press could have been the echo.
export const title = "A change made at the head becomes the room's target";

export const state = (v: any) =>
  (v.holding ? "Waiting to adopt a change" : v.spShown === v.target ? "Head shows the target" : "Head shows another value") +
  (v.spPending !== 0 ? ", awaiting confirmation" : "") +
  (v.quiet ? ", starting up" : "");

export const group = (v: any) =>
  v.spOverlap || v.writeInHold || v.adopted.length ? "broken" : v.holding ? "holding" : v.quiet ? "starting" : "watching";

export const colors = { watching: "blue", holding: "orange", starting: "purple", broken: "pink" };

export const step = (action: string, from: any, to: any) => {
  switch (action) {
    case "SetTarget":
      return "target edit";
    case "WriteSp":
      return "MXZ sends the target";
    case "HeadShows":
      return "the write lands";
    case "PersonPress":
      return from.spPending === to.spShown ? "a press matches the write" : "a person changes the setpoint";
    case "AdoptFires":
      return to.target !== from.target ? "the room takes the new target" : "the hold ends";
    case "QuietEnds":
      return "startup quiet ends";
    case "Reload":
      return "the entry reloads";
    case "Restart":
      return "Home Assistant restarts";
    default:
      return action;
  }
};
