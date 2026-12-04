"""The one markdown card each filmed row shows, by name (scenes.py names it per row).

Home Assistant renders every value on a card from live states and attributes:
the equipment's (`invented_house`) and MXZ's own entities. Nothing here
computes a result. Stdlib only: film.py saves the card, and the suite reads it.
"""

from __future__ import annotations

from collections.abc import Callable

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

ROOMS = (("studio", "Studio"), ("loft", "Loft"), ("den", "Den"))
SLUGS = ("primary", "secondary", "zone_3")  # MXZ's room keys, in the same order
OUTDOOR = "outdoor unit: {{ states('sensor.outdoor_unit') }}"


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
