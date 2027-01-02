"""Infer component and supply roles from resolved library and pin data."""
from __future__ import annotations

import re

from .board import Board, Part, Shape

GROUND = re.compile(r"(?:^|[_/-])(?:[ADPSCE]?GND|GROUND|[ADP]?VSS|GND[ADP]|VSS[ADP])(?:[_0-9].*)?$", re.I)
VOLTAGE = r"\+?\d+(?:[.P]\d+V?|V\d*)[AD]?(?:_[\w.-]+)?"
RAIL = r"(?:[ADP]?VDD|[ADP]?VCC|VIO|VIN|VBAT|VBUS|VCORE|VM)(?:A|D|IO|Q|H|L)?(?:[_0-9][\w.-]*)?"
CONTROL = re.compile(r"(?:^|[_-])(?:EN|ENABLE|DET|DETECT|SENSE|PG|PGOOD|OK|MON|CTRL|FB)\d*$", re.I)
POWER = re.compile(rf"(?:{VOLTAGE}|{RAIL}|V(?:OUT|REF|SW)[\w+.\-]*|\+\d+)", re.I)
SUPPLY_PIN = re.compile(rf"(?:{RAIL}|{VOLTAGE}|V\+|VS|VEE)", re.I)
IC_REF = re.compile(r"(?:U|IC)\d+[A-Z]?", re.I)
MODULE = re.compile(r"模块|核心板|最小系统板|开发板|转接板|(?<![A-Z])(?:MODULE|BREAKOUT)(?![A-Z])", re.I)
SWITCHING = re.compile(r"MP1584|LM2596|SY808|MT3608|TPS62|降压|升压|\b(?:BUCK|BOOST|DC-?DC)\b", re.I)


def is_ground(net: str) -> bool:
    return bool(net and GROUND.search(net))


def is_power(net: str) -> bool:
    return bool(net and POWER.fullmatch(net) and not CONTROL.search(net) and not is_ground(net))


def is_capacitor(part: Part) -> bool:
    return any(re.fullmatch(r"C\d+[A-Z]?", ref, re.I) for ref in (part.ref, part.schematic_ref))


def pin_name(part: Part, pad: Shape) -> str:
    return part.pins.get(pad.pin, "").split("/")[0].strip().upper()


def component_role(part: Part) -> str:
    text = f"{part.name} {part.title} {part.footprint}"
    if re.search(r"SW-(?:TH|SMD)|拨动开关|按键开关|轻触开关", text, re.I) or re.search(r"单刀双掷|双刀双掷|开关颜色", part.description):
        return "开关"
    # Sensor model numbers alone also name bare ICs. Require a header-style assembly.
    sensor = (re.search(r"HC-?SR04|MPU-?6050", text, re.I) and 4 <= len(part.pads) <= 12
              and all(p.through for p in part.pads))
    if MODULE.search(text) or sensor:
        if SWITCHING.search(text) or "电源模块" in text:
            return "电源模块"
        if re.search(r"驱动|TB6612|MOTOR", text, re.I):
            return "驱动模块"
        return "模块"
    if (re.search(r"HDR-|CONN-|DC-IN-|排针|排母|端子座", part.footprint, re.I) or "连接器类型" in part.description
            or any(re.match(r"(?:USB|CN|J|P|CON|HDR)\d", ref, re.I) for ref in (part.ref, part.schematic_ref))):
        return "连接器"
    if is_capacitor(part):
        return "电容"
    if any(IC_REF.fullmatch(ref) for ref in (part.ref, part.schematic_ref)):
        return "芯片"
    return "其他"


def regulator(part: Part):
    role = component_role(part)
    if role not in ("芯片", "电源模块", "模块"):
        return None
    names = [pin_name(part, p) for p in part.pads]
    if not {"VIN", "IN", "VBUS"}.intersection(names):
        return None
    if {"SW", "LX", "PHASE"}.intersection(names):
        return "开关电源"
    if (any(n in ("VOUT", "OUT") and is_power(p.net) for n,p in zip(names, part.pads))
            and any(is_ground(p.net) for p in part.pads)):
        if SWITCHING.search(f"{part.name} {part.title} {part.footprint}"):
            return "开关电源"
        return "稳压模块" if role.endswith("模块") else "线性稳压器"
    return None


def supply_groups(part: Part) -> list[list[Shape]]:
    """Do not collapse independent pins on one rail or anonymous physical pads."""
    role = component_role(part)
    if role != "芯片" and not role.endswith("模块"):
        return []
    groups = {}
    for pad in part.pads:
        if not pad.net or is_ground(pad.net):
            continue
        name = pin_name(part, pad)
        if CONTROL.search(name):
            continue
        if not name or name.isdigit():
            if not is_power(pad.net):
                continue
        elif not SUPPLY_PIN.fullmatch(name) and not (name == "IN" and regulator(part)):
            # Control, output and GPIO pins can be strapped directly to a rail.
            continue
        if name == "VBAT" and any(other.net == pad.net and pin_name(part,other).startswith(("VDD","VCC"))
                                  for other in part.pads):
            continue
        groups.setdefault((pad.pin or pad.id, pad.net), []).append(pad)
    return list(groups.values())


def supply_nets(board: Board) -> set[str]:
    return {group[0].net for part in board.parts.values() for group in supply_groups(part)}


def component_summary(part: Part) -> dict:
    inputs = []
    for pads in supply_groups(part):
        name = pin_name(part,pads[0])
        inputs.append(dict(pin=pads[0].pin, name=name, net=pads[0].net, inferred=not name or name.isdigit(),
                           pads=[p.id for p in pads]))
    return dict(ref=part.ref, name=part.name, role=component_role(part),
                schematic_ref=part.schematic_ref, regulator=regulator(part), power_inputs=inputs)
