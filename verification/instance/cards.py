"""The one markdown card each filmed row shows, by name (scenes.py names it per row).

Home Assistant renders every value on a card from live states and attributes:
the equipment's (`invented_house`) and MXZ's own entities. Nothing here
computes a result. Stdlib only: film.py saves the card, and the suite reads it.

A card and a journey name MXZ's entities by key (`plan`, `primary_target`);
`resolve_mxz_ids` finds the entity behind each key, for both.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Any

HEAD = """{%- macro head(e, fan, drying=false) -%}
{%- set mode = states(e) -%}{%- set doing = state_attr(e, 'hvac_action') -%}
{%- if mode == 'off' -%}Off
{%- elif mode == 'fan_only' -%}Fan only{{ ' · drying the coil' if drying }}
{%- elif state_attr(e, 'standby') -%}{{ mode | capitalize }} · waiting in standby
{%- elif doing in ['heating', 'cooling'] -%}{{ doing | capitalize }}{{ ' · fan ' ~ state_attr(e, 'fan_mode') if fan }}
{%- else -%}{{ mode | capitalize }} · idle{%- endif -%}
{%- endmacro -%}
{%- macro reads(key) -%}{{ '%.1f' | format(states('sensor.' ~ key ~ '_temperature') | float(0)) }} °F{%- endmacro -%}
"""

DOMAIN = "mxz_coordinator"
ROOMS = (("studio", "Studio"), ("loft", "Loft"), ("den", "Den"))
SLUGS = ("primary", "secondary", "zone_3")  # the key of each room's entities, by the room's place in the house
THERMOSTAT = "_thermostat"
OUTDOOR = "outdoor unit: {{ states('sensor.outdoor_unit') }}"


def resolve_mxz_ids(registry: Iterable[dict[str, Any]], entry_id: str, names: Iterable[str]) -> dict[str, str]:
    """One MXZ entry's entity ids by key, from Home Assistant's entity registry listing.

    An entity of the entry itself keeps the key its unique_id ends in (`plan`, `shared_mode`).
    A room's entity is keyed by the room's place in ``names``, the house's rooms in order:
    `primary_target` is the first room's target. The unique_id cannot say the place: it holds
    the room's id, which is the place only on an install migrated from entry v2.3
    (`primary`, `secondary`, `zone_3`) and is a minted `r_<8 hex>` on one set up since. The
    room is found by name instead, as the journeys find its row in the plan: MXZ calls a
    room's thermostat "<room name> thermostat" (`original_name`, which a person's rename in
    Home Assistant does not change), and that thermostat's unique_id holds the room's id.

    An MXZ room that ``names`` does not hold has no place, so its entities are under no key.
    """
    prefix = f"{entry_id}_"
    found = {row["unique_id"].removeprefix(prefix): row for row in registry
             if row["platform"] == DOMAIN and row["unique_id"].startswith(prefix)}
    room_called = {row["original_name"]: key.removesuffix(THERMOSTAT)
                   for key, row in found.items() if key.endswith(THERMOSTAT)}
    place = {room_called[title]: slug for name, slug in zip(names, SLUGS, strict=False)
             if (title := f"{name} thermostat") in room_called}
    ids: dict[str, str] = {}
    for key, row in found.items():
        room = next((room for room in room_called.values() if key.startswith(f"{room}_")), None)
        if room is None:
            ids[key] = row["entity_id"]
        elif room in place:
            ids[place[room] + key.removeprefix(room)] = row["entity_id"]
    return ids


def stock_card(ids: dict[str, str] | None = None) -> str:
    """The stock row: each head's own setpoint, and the outdoor unit that decides who waits."""
    lines = [HEAD, f"### Stock · {OUTDOOR}", "",
             "| Room | Reads | Head set to | Head |", "|:--|--:|--:|:--|"]
    for key, name in ROOMS:
        head = f"climate.{key}_head"
        setpoint = (f"{{%- set m = states('{head}') -%}}{{{{ (state_attr('{head}', 'target_temp_low') if m == 'heat' "
                    f"else state_attr('{head}', 'target_temp_high')) | int(0) if m in ['heat', 'cool'] else '–' }}}}"
                    f"{{{{ ' °F' if m in ['heat', 'cool'] }}}}")
        lines.append(f"| **{name}** | {{{{ reads('{key}') }}}} | {setpoint} | {{{{ head('{head}', false) }}}} |")
    lines.append("")
    lines.extend(standby_alert(key, name) for key, name in ROOMS)
    return "\n".join(lines)


def standby_alert(key: str, name: str) -> str:
    """A warning box under the stock table while the room's head waits in standby.

    The equipment's own `standby` attribute decides it; the box only says it in words.
    """
    head = f"climate.{key}_head"
    return (f"{{% if state_attr('{head}', 'standby') %}}<ha-alert alert-type=\"warning\">{name} waits in standby. "
            f"Its head is set to {{{{ states('{head}') }}}}, and the outdoor unit is running "
            f"{{{{ states('sensor.outdoor_unit') }}}}.</ha-alert>{{% endif %}}")


def mxz_card(ids: dict[str, str], header: tuple[str, ...] = ()) -> str:
    """The MXZ row: each room's one target, the shared mode, and a running head's fan.

    Anything a scene adds goes on its own line under the heading, never in a column and never
    on the heading line: four columns keep the widest head cell, "Fan only · drying the coil",
    on one line in film.py's 440 px card, and the title alone fits the heading's line there.

    A head on fan only is drying its coil when MXZ's plan publishes the idle action that does
    that (`off_after_dry`, the default): under it MXZ parks a head on fan only only for the
    coil-dry run after cooling (`planner.idle_park`), and treats a head it finds on fan only at
    a start as mid-run (`planner.rebuilt_last_run`)."""
    title = f"### MXZ Coordinator · shared mode: {{{{ states('{ids['shared_mode']}') }}}}"
    drying = f"{{%- set drying = state_attr('{ids['plan']}', 'idle_action') == 'off_after_dry' -%}}"
    fact = (" · ".join(header),) if header else ()
    lines = [HEAD + drying, title, *fact, "",
             "| Room | Reads | Target | Head |", "|:--|--:|--:|:--|"]
    for (key, name), slug in zip(ROOMS, SLUGS, strict=True):
        target = f"{{{{ states('{ids[slug + '_target']}') | int(0) }}}} °F"
        lines.append(f"| **{name}** | {{{{ reads('{key}') }}}} | {target} | {{{{ head('climate.{key}_head', true, drying) }}}} |")
    return "\n".join(lines)


def mode_wait(ids: dict[str, str]) -> str:
    """The mode-change hold as MXZ's room thermostat publishes it (the same on every room)."""
    thermostat = ids["primary_thermostat"]
    return (f"{{% set left = state_attr('{thermostat}', 'mode_change_hold_remaining') | int(0) -%}}"
            "{{ 'can switch in %d:%02d' | format(left // 60, left % 60) if left > 0 else 'can switch now' }}")


def fan_auto(ids: dict[str, str]) -> str:
    """Each room whose Fan auto switch is off, or that every room's is on."""
    switches = ", ".join(f"('{name}', '{ids[slug + '_fan_auto']}')" for (_, name), slug in zip(ROOMS, SLUGS, strict=True))
    return (f"fan auto:{{%- for name, switch in [{switches}] if states(switch) == 'off' %}} {{{{ name }}}} off"
            "{%- else %} all on{%- endfor %}")


def comfort_priority(ids: dict[str, str]) -> str:
    """Each room with a Comfort priority entity, and its comfort_priority_status from MXZ's plan row."""
    return (f"comfort priority:{{%- for row in state_attr('{ids['plan']}', 'zones') or [] "
            "if row.comfort_priority_status != 'not_set' %} {{ row.name }} {{ row.comfort_priority_status }}"
            "{%- endfor %}")


CARDS: dict[str, Callable[[dict[str, str]], str]] = {
    "stock": stock_card,
    "mxz": mxz_card,
    "mxz-outdoor": lambda ids: mxz_card(ids, header=(OUTDOOR,)),
    "mxz-fan": lambda ids: mxz_card(ids, header=(fan_auto(ids),)),
    "mxz-wait": lambda ids: mxz_card(ids, header=(mode_wait(ids),)),
    "mxz-comfort": lambda ids: mxz_card(ids, header=(comfort_priority(ids),)),
}
