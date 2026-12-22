"""Build one portable, anonymous MXZ fixture offline.

Run with --in BACKUP --out FILE. BACKUP contains .storage. Only the output
belongs in a checkout. Refuse ambiguous input and identifier collisions
before opening FILE. Never report source values or exception text.
"""

import argparse
import json
import math
import re
import sys
from datetime import datetime
from pathlib import Path

DOMAIN = "mxz_coordinator"
ENTRY = "mxz_entry_01"
DEVICE = "mxz_device_01"
TITLE = "MXZ Coordinator"
STRINGS = Path(__file__).resolve().parents[1] / "custom_components" / DOMAIN / "strings.json"

# Rebuild references separately from scalar settings. A new option is private
# until its format has been checked and included here.
GLOBAL = {
    "notify_service": "notify.phone", "changeover_entity": "select.outdoor_changeover",
    "inhibit_entity": "binary_sensor.outdoor_inhibit",
}
ROOM = {
    "climate": "climate.head_{n}", "sensor": "sensor.room_{letter}_temp",
    "vane_vertical": "select.head_{n}_vane_v", "vane_horizontal": "select.head_{n}_vane_h",
    "stage_sensor": "sensor.head_{n}_stage", "safety_priority_entity": "binary_sensor.room_{letter}_safety",
    "comfort_priority_entity": "binary_sensor.room_{letter}_comfort",
    "opening_entity": "binary_sensor.room_{letter}_window",
    "opening_notify_service": "notify.room_{letter}_phone",
}
SETTINGS = """
saved_temp_unit demand_threshold engage_deadband drift_cooler_by drift_warmer_by
mode_hysteresis finish_wait finish_distance lost_vote_ttl comfort_priority_stale_hours
eco_cool_max eco_heat_min eco_drift clamp_min clamp_max resting_mode_bias heat_lockout_floor
cool_lockout_ceiling changeover_heat_above changeover_cool_below accept_head_changes
fan_boost_enable fan_boost_max inhibit_active_state inhibit_action idle_action coil_dry_minutes
"""
ZONE = """
report_interval max_age startup_grace evidence_basis hands_off hands_off_vote_basis
floor_low floor_high drift_cooler_by drift_warmer_by fan_boost_min fan_boost_max
dual_setpoint allow_dry leave_alone opening_pause_enable opening_open_delay opening_close_delay
opening_notify head_type drive_offset drive_offset_unit write_interval confirm_wait
"""
CAPABILITIES = (
    "hvac_modes fan_modes min_temp max_temp target_temp_step temperature_unit "
    "preset_modes swing_modes swing_horizontal_modes"
)
FAN = """
held last_fan_command prior_fan_command older_fan_commands fan_on_pending own_fan_speeds
fan_picked fan_queue fan_upgrade_writes_left
"""
ROOM_VALUES = """
target target_low target_high target_source target_set_at drift enable hands_off_released
disabled_at_head turn_on_waits reading lost_at pending_start_at startup_until valid_since recovery_until
"""
MODE = "mode mode_at mode_by_votes last_mode_change finish_wait_since finish_wait_mode"
WRITE = "hvac_mode temperature target_temp_low target_temp_high fan"
ENUMS = {
    "eco", "off_after_dry", "delivery", "cloud_batch", "parked_setpoint", "floor_safety",
    "floor_handback", "manual_dry", "vane_kick", "switch", "home_assistant", "°f", "°c", "heat", "cool",
    "heat_cool", "dry", "fan_only", "off", "on", "auto", "low", "medium", "middle", "high",
    "quiet", "silent", "max", "min", "highest", "lowest", "powerful", "strong", "very_low",
    "very_high", "diffused", "natural", "full", "normal", "low_mid", "mid", "medium_low",
    "medium_high", "swing", "horizontal", "vertical", "wide", "unavailable", "unknown", "closed",
    "opening", "paused", "closing", "overridden", "action", "mode", "last", "local", "generic",
    "cloud", "ha_state_write", "sample_timestamp", "box", "slider", "config", "diagnostic",
    "user", "integration", "device", "config_entry", "area", "temperature", "power", "window",
    "door", "safety", "restore", "restored", "default", "person", "automation", "head",
    "coordinator", "external", "manual", "set", "adopted", "target", "park", "drive", "stop",
    "hvac_mode", "target_temp_low", "target_temp_high", "fan", "true", "false", "none", "?",
}
ICONS = {"mdi:" + icon for icon in [
    "thermostat", "arrow-expand-vertical", "fire", "snowflake", "bed", "sofa",
    "home-thermometer-outline", "fan-auto", "hvac", "leaf", "fire-off", "snowflake-off",
    "window-open-variant", "swap-horizontal", "head-cog", "home-thermometer", "backup-restore",
    "fan", "star", "thermometer",
]}
SLOT = r"primary|secondary|zone_[3-8]"
SUFFIX = re.compile(
    rf"(?:(?P<slot>{SLOT}|reordering_[0-7])_(?P<field>target(?:_low|_high)?|drift(?:_follow_global)?"
    r"|enable|fan_auto|thermostat|window_override|paused_open)"
    r"|coordinator_enable|eco_idle|heat_lockout|cool_lockout|shared_mode|plan)"
)


def allowed(value):
    """Nested mappings require their own field list, even inside a list."""
    if isinstance(value, list):
        return all(allowed(item) for item in value)
    if isinstance(value, str):
        return value.lower() in ENUMS or bool(re.fullmatch(r"-?[0-9]{1,5}(?:\.[0-9]{1,6})?", value))
    return value is None or (isinstance(value, (int, float)) and math.isfinite(value))


def fields(source, keys):
    return {k: source[k] for k in keys.split() if k in source and allowed(source[k])}


def mode(data):
    result = fields(data, MODE)
    if "finish_wait_for" in data:
        result["finish_wait_for"] = [s for s in data["finish_wait_for"] if re.fullmatch(SLOT, s)]
    return result


def floor(data):
    return {key: fields(data[key], keys) for key, keys in (
        ("floor_run", "direction mark worst driven stalled window"),
        ("floor_prior", "mode low high"), ("floor_yield", "direction at"),
    ) if key in data}


def writes(data):
    result = fields(data, "v confirmed_wall parked dropped_fan")
    for key in ("confirmed", "preempted", "refused", "expired", "late"):
        if key in data:
            result[key] = fields(data[key], WRITE)
    if "pending" in data:
        pending = data["pending"]
        result["pending"] = fields(pending, "unconfirmed sent_wall kind unsent_fields baseline_cleared")
        for key in ("written", "baseline", "copies"):
            if key in pending:
                result["pending"][key] = fields(pending[key], WRITE)
    return result


def slug(text):
    return re.sub("[^a-z0-9]+", "_", text.lower()).strip("_")


class Fixture:
    """One set of replacement names shared by config, registries and stores."""

    def __init__(self, entry):
        self.source = entry["entry_id"]
        if not re.fullmatch("[a-zA-Z0-9_-]+", self.source):
            raise ValueError
        self.private = {self.source}
        self.refs = {}
        self.names = {}
        self.areas = {}
        self.entities = {}
        self.object_ids = set()
        self.by_id = {}
        self.templates = json.loads(STRINGS.read_text())["entity"]
        self.data = self.config(entry["data"])
        self.options = self.config(entry.get("options", {}))

    def remember(self, *values):
        for value in values:
            if value:
                self.private.add(value)

    def area(self, source):
        if source:
            self.remember(source)
            return self.areas.setdefault(source, f"area_{len(self.areas) + 1}")
        return None

    def reference(self, source, replacement):
        if not source:
            return None
        self.remember(source, source.partition(".")[2])
        return self.refs.setdefault(source, replacement)

    def zone(self, zone, index):
        name = "Room " + chr(65 + index)
        if original := zone.get("name"):
            self.names[original] = name
            tokens = (t for t in re.findall(r"[^\W_]{3,}", original) if t.casefold() != "room")
            self.remember(original, *tokens)
        result = {**fields(zone, ZONE), "name": name}
        for key, template in ROOM.items():
            if key in zone:
                dest = template.format(n=index + 1, letter=chr(97 + index))
                result[key] = self.reference(zone[key], dest)
        return result

    def config(self, data):
        result = fields(data, SETTINGS)
        for key, replacement in GLOBAL.items():
            if key in data:
                result[key] = self.reference(data[key], replacement)
        if "zones" in data:
            result["zones"] = [self.zone(z, i) for i, z in enumerate(data["zones"])]
        for index, prefix in enumerate(("primary_", "secondary_")):
            flat = {k.removeprefix(prefix): v for k, v in data.items() if k.startswith(prefix)}
            if flat:
                if "stage" in flat:
                    flat["stage_sensor"] = flat.pop("stage")
                for key, value in self.zone(flat, index).items():
                    if key != "name" or key in flat:
                        result[prefix + ("stage" if key == "stage_sensor" else key)] = value
        return result

    def config_entry(self, entry):
        merged = {**self.data, **self.options}
        heads = [z["climate"] for z in merged.get("zones", [])] or [
            merged[k] for k in ("primary_climate", "secondary_climate") if k in merged
        ]
        if not heads or len(heads) > 8 or len(set(heads)) != len(heads):
            raise ValueError
        if entry.get("title") != TITLE:
            self.remember(entry.get("title"))
        return {
            **fields(entry, "version minor_version disabled_by"), "entry_id": ENTRY,
            "title": TITLE if entry.get("title") == TITLE else "MXZ Unit 1",
            "domain": DOMAIN, "unique_id": "|".join(heads), "data": self.data, "options": self.options,
        }

    def device(self, row):
        self.remember(row["id"], row.get("name_by_user"))
        return {
            **fields(row, "disabled_by"), "id": DEVICE, "config_entries": [ENTRY],
            "identifiers": [[DOMAIN, ENTRY]], "name": TITLE, "manufacturer": TITLE,
            "model": "Multi-zone mini-split coordinator",
            "configuration_url": "https://github.com/dkpnw/ha-mxz-coordinator#removing",
            "name_by_user": "Custom MXZ Unit" if row.get("name_by_user") else None,
            "area_id": self.area(row.get("area_id")),
        }

    def suffix(self, uid):
        if uid and uid.startswith(self.source + "_"):
            return SUFFIX.fullmatch(uid[len(self.source) + 1:])
        return None

    def entity(self, row):
        match = self.suffix(row["unique_id"])
        if not match or row["platform"] != DOMAIN:
            raise ValueError
        previous = self.suffix(row.get("previous_unique_id"))
        eid = row["entity_id"]
        domain, obj = eid.split(".", 1)
        key = row["translation_key"]
        template = self.templates[domain][key]["name"]
        slot = match["slot"]
        room = TITLE
        if slot:
            index = {"primary": 0, "secondary": 1}.get(slot)
            if index is None:
                index = int(slot.split("_")[1]) - int(slot.startswith("zone_"))
            room = "Room " + chr(65 + index)
        original = template.format(zone=room)
        suffix = match["field"] or match[0]
        custom = f"Custom {room} {suffix}"
        default = slug(TITLE + " " + (row.get("original_name") or ""))
        if obj == default:
            new_obj = slug(TITLE + " " + original)
            # Global names often have no personal component and match verbatim.
            if new_obj == obj:
                new_obj = "mxz_unit_1_" + slug(original)
        else:
            new_obj = "my_custom_" + suffix
        if (domain, new_obj) in self.object_ids:
            new_obj = f"my_custom_{slug(room)}_{suffix}"
        if (domain, new_obj) in self.object_ids:
            raise ValueError
        self.object_ids.add((domain, new_obj))
        aliases = row.get("aliases_v2") if "aliases_v2" in row else row.get("aliases")
        aliases = aliases or []
        compat = (row.get("compat_aliases") if "compat_aliases" in row
                  else row.get("aliases") if "aliases_v2" in row else []) or []
        labels = row.get("labels") or []
        self.remember(row.get("suggested_object_id"), row.get("device_id"), *labels)
        self.remember(eid, obj, row["id"], row.get("name"), row.get("compat_name"), *aliases, *compat)
        has_name = row.get("has_entity_name", True) is True
        options = row.get("options", {})
        result = {
            **fields(row, "disabled_by hidden_by entity_category supported_features unit_of_measurement "
                          "original_unit_of_measurement original_device_class device_class"),
            "id": f"mxz_ent_{len(self.entities) + 1:02}", "config_entry_id": ENTRY,
            "device_id": DEVICE, "platform": DOMAIN, "domain": domain,
            "unique_id": ENTRY + "_" + match[0],
            "previous_unique_id": ENTRY + "_" + previous[0] if previous else None,
            "entity_id": f"{domain}.{new_obj}",
            "suggested_object_id": new_obj if row.get("suggested_object_id") else None,
            "translation_key": key, "has_entity_name": has_name,
            "original_name": original, "object_id_base": original,
            "original_name_unprefixed": None if has_name else original,
            "name": custom if row.get("name") else None,
            "compat_name": custom if row.get("compat_name") else None,
            "aliases": [room + " alias 1"] if any(aliases) else [],
            "compat_aliases": [room + " compat alias 1"] if any(compat) else [],
            "labels": ["label_1"] if row.get("labels") else [],
            "area_id": self.area(row.get("area_id")),
            "capabilities": fields(row.get("capabilities") or {}, CAPABILITIES + " min max step mode options") or None,
            "options": {k: fields(options[k], "display_precision") for k in ("number", "sensor") if k in options},
        }
        for k in ("icon", "original_icon"):
            result[k] = row[k] if row.get(k) in ICONS else None
        self.entities[eid] = self.by_id[row["id"]] = result
        return result

    def external(self, registry, states):
        rows = {e["entity_id"]: e for e in registry if e["entity_id"] in self.refs}
        saved = {s["state"]["entity_id"]: s["state"] for s in states}
        result = []
        for source, dest in self.refs.items():
            if dest.startswith("notify."):
                continue
            row = rows.get(source, {})
            state = saved.get(source, {})
            attributes = {**(row.get("capabilities") or {}), **row, **state.get("attributes", {})}
            result.append({
                "entity_id": dest, "state": "unknown", **fields(state, "state"),
                "attributes": fields(attributes, CAPABILITIES + " supported_features unit_of_measurement"),
                **({"platform": "melcloud"} if row.get("platform") == "melcloud" else {}),
            })
        return result

    def restore(self, records):
        result = []
        for record in records:
            raw = record["state"]
            rid = record.get("entity_registry_id")
            entity = self.by_id.get(rid) if rid else self.entities.get(raw["entity_id"])
            if not entity:
                continue
            attrs = raw.get("attributes", {})
            clean = fields(attrs, CAPABILITIES + " last_fan_command prior_fan_command")
            if "friendly_name" in attrs:
                clean["friendly_name"] = entity["original_name"]
            for key in ("waiting_for", "paused_rooms"):
                if key in attrs:
                    clean[key] = [self.names[n] for n in attrs[key] if n in self.names]
            if "zones" in attrs:
                clean["zones"] = [{"name": self.names[z["name"]]} for z in attrs["zones"]
                                  if z.get("name") in self.names]
            state = {"entity_id": entity["entity_id"], **fields(raw, "state"), "attributes": clean}
            for key in ("last_changed", "last_updated"):
                if key in raw:
                    state[key] = datetime.fromisoformat(raw[key]).isoformat()
            extra = record.get("extra_data") or {}
            result.append({
                **({"last_seen": datetime.fromisoformat(record["last_seen"]).isoformat()}
                   if "last_seen" in record else {}),
                "state": state, "entity_registry_id": entity["id"],
                "extra_data": {**fields(extra, FAN + ROOM_VALUES + " native_value native_unit_of_measurement"),
                               **floor(extra)},
            })
        return result

    def heads(self, records, convert):
        return {self.refs[k]: convert(v) for k, v in records.items()
                if self.refs.get(k, "").startswith("climate.")}

    def openings(self, data):
        def opening(raw):
            result = fields(raw, "state override paused_at notified")
            if snapshot := raw.get("snapshot"):
                vanes = {self.refs[k]: v for k, v in snapshot.get("vanes", {}).items()
                         if self.refs.get(k, "").startswith("select.") and allowed(v)}
                result["snapshot"] = {**fields(snapshot, "hvac_mode fan_mode fan_held dry"), "vanes": vanes}
            return result

        return {"rooms": self.heads(data["rooms"], opening)}

    def room_state(self, data):
        result = fields(data, "saved_at unit fan_queues")
        for section, convert in (
            ("fan", lambda v: fields(v, FAN)), ("rooms", lambda v: fields(v, ROOM_VALUES)),
            ("floor", floor), ("head_write_state", writes), ("head_writes", lambda v: fields(v, WRITE)),
        ):
            if section in data:
                result[section] = self.heads(data[section], convert)
        if "mode" in data:
            result["mode"] = mode(data["mode"])
        if "openings" in data:
            result["openings"] = self.openings(data["openings"])
        if "switches" in data:
            result["switches"] = fields(data["switches"], "coordinator_enable eco_idle heat_lockout cool_lockout")
        return result


def sanitize(storage):
    def read(key):
        return json.loads((storage / key).read_text(encoding="utf-8"))["data"]

    entry, = (e for e in read("core.config_entries")["entries"] if e["domain"] == DOMAIN)
    fixture = Fixture(entry)
    device, = (d for d in read("core.device_registry")["devices"]
               if d.get("config_entry_id") == fixture.source
               or fixture.source in (d.get("config_entries") or [])
               or fixture.source in (d.get("config_entries_subentries") or {}))
    registry = read("core.entity_registry")["entities"]
    data = {"entry": fixture.config_entry(entry), "device": fixture.device(device),
            "entities": [fixture.entity(e) for e in registry if e.get("config_entry_id") == fixture.source]}
    stores = {}
    for section, convert in (("room_state", fixture.room_state), ("openings", fixture.openings),
                             ("mode_change", mode)):
        key = f"{DOMAIN}.{fixture.source}.{section}"
        if (storage / key).is_file():
            stores[section] = convert(read(key))
    states = []
    if (storage / "core.restore_state").is_file():
        states = read("core.restore_state")
        stores["core.restore_state"] = fixture.restore(states)
    data["external_entities"] = fixture.external(registry, states)
    data["stores"] = stores
    text = json.dumps(data, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
    folded = text.casefold()
    if any(token.casefold() in folded for token in fixture.private):
        raise ValueError
    return text, len(data["entities"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--in", dest="backup", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    try:
        text, count = sanitize(args.backup / ".storage")
        args.out.write_text(text, encoding="utf-8")
    except (OSError, KeyError, TypeError, ValueError, AttributeError, OverflowError, RecursionError):
        sys.exit("Cannot safely export this fixture.")
    print(f"1 entry, 1 device, {count} entities, 0 leaks")


if __name__ == "__main__":
    main()
