"""Resolve footprint instances, pin bindings and renderable PCB entities."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from math import atan2, degrees

from .geometry import Box, Grid, Point, curve, distance, inside, offset, polygon_paths, turn
from .source import Row, Section

COPPER = {1, 2, *range(15, 47)}
SILK = {3,4}


def xy(d, x="x", y="y") -> Point | None:
    a,b = d.get(x),d.get(y)
    return (float(a),float(b)) if isinstance(a,(int,float)) and isinstance(b,(int,float)) else None


@dataclass
class Shape:
    id: str
    kind: str
    layer: int
    points: list[Point]
    width: float = 0
    net: str = ""
    name: str = ""
    angle: float = 0
    rings: list[list[Point]] = field(default_factory=list)
    owner: str = ""
    pin: str = ""
    through: bool = False
    row: Row | None = None

    @property
    def box(self) -> Box:
        if self.kind == "文本":
            return text_box(self.points[0],self.name,self.width,self.angle,self.row.data if self.row else {})
        if self.kind == "过孔":
            return Box.enclosing(self.points).inflate(self.width/2)
        return Box.enclosing(self.points).inflate(self.width/2 if self.kind in ("走线","圆弧","轮廓","图形","板框") else 0)

    def view(self):
        return dict(id=self.id, kind=self.kind, layer=self.layer, p=self.points, width=self.width,
                    net=self.net, name=self.name, angle=self.angle, rings=self.rings,
                    origin=self.row.data.get("origin", "LEFT_BOTTOM") if self.row else "LEFT_BOTTOM")


def text_box(p: Point, text: str, height: float, angle: float, data: dict) -> Box:
    lines = text.splitlines() or [""]
    def advance(c):
        if ord(c)>255:
            return 1.1
        if c in "1Iil":
            return .38
        if c in "MWmw":
            return .85
        return .61
    w = height*max(sum(advance(c) for c in line) for line in lines)
    h = height*1.05*len(lines)
    origin = str(data.get("origin", "LEFT_BOTTOM"))
    x = -w if "RIGHT" in origin else -w/2 if "CENTER" in origin else 0
    y = -h if "TOP" in origin else -h/2 if "MIDDLE" in origin else 0
    corners = [(x,y),(x+w,y),(x+w,y+h),(x,y+h)]
    if data.get("mirror") or data.get("layerId") == 4:
        rotated = [offset(p,turn((-a,b),angle)) for a,b in corners]
    else:
        rotated = [offset(p,turn(q,angle)) for q in corners]
    return Box.enclosing(rotated).inflate(float(data.get("strokeWidth") or 1)/2)


@dataclass
class Part:
    id: str
    ref: str
    name: str
    at: Point
    layer: int
    pads: list[Shape]
    pins: dict[str,str]
    title: str = ""
    footprint: str = ""
    description: str = ""
    schematic_ref: str = ""


class Board:
    def __init__(self, sections: list[Section], schematic: list[Section] = (), index: int = 0):
        self.sections = sections
        self.section = [s for s in sections if s.family == "PCB"][index]
        self.title = next((r.data.get("title") for r in self.section.rows if r.kind == "META"), None) or "未命名板卡"
        self.rows = {r.key:r for r in self.section.rows if r.key and r.data}
        self.parts: dict[str, Part] = {}
        self.blocks: dict[str, str] = {}
        self.ambiguous_refs = []
        self.shapes: list[Shape] = []
        self.unreadable = 0
        library = {s.uuid:s for s in [*schematic,*sections] if s.uuid}
        bindings: dict[str, dict[tuple[str,str],str]] = defaultdict(dict)
        for r in self.rows.values():
            if r.kind == "PAD_NET" and len(k := r.keys()) >= 4:
                bindings[str(k[1])][(str(k[2]),str(k[3]))] = str(r.data.get("padNet") or "")
        # An explicit deletion may leave its cached copper fill in the record stream.
        # A missing parent without a deletion record is instead an unresolved obstacle.
        deleted_pours = {r.key for r in self.section.rows
                         if r.kind == "POUR" and not r.data and r.raw.endswith("|||")
                         and r.key not in self.rows}
        attrs = self.section.attributes()
        by_uid, by_ref = schematic_index(schematic)
        for r in self.rows.values():
            if r.kind != "COMPONENT" or (p := xy(r.data)) is None:
                continue
            a = {**(r.data.get("attrs") or {}), **attrs.get(r.key,{})}
            ref = a.get("Designator") or r.key
            uid = a.get("Unique ID")
            matches = by_uid.get(uid, []) if uid else []
            if not matches:
                matches = by_ref.get(ref, [])
                if uid and matches and any(source.get("Unique ID") for source, _ in matches):
                    # A reused designator cannot override conflicting explicit identities.
                    self.ambiguous_refs.append(ref)
                    matches = []
            if len(matches) > 1:
                self.ambiguous_refs.append(ref)
            sch, block = matches[0] if len(matches) == 1 else ({}, "")
            if block:
                self.blocks[ref] = block
            device = library.get(a.get("Device") or sch.get("Device"))
            meta = next((q.data for q in device.rows if q.kind == "META"),{}) if device else {}
            info = meta.get("attributes") or {}
            footprint = library.get(a.get("Footprint") or info.get("Footprint"))
            foot_title = next((q.data.get("title") for q in footprint.rows if q.kind == "META"), "") if footprint else ""
            symbol = library.get(sch.get("Symbol") or info.get("Symbol") or a.get("Symbol"))
            pins = {v["Pin Number"]:v["Pin Name"] for v in symbol.attributes().values()
                    if v.get("Pin Name") and v.get("Pin Number")} if symbol else {}
            layer = r.data.get("layerId",1)
            title = meta.get("title") or a.get("Name") or ""
            part = Part(r.key, ref, a.get("Manufacturer Part") or info.get("Manufacturer Part") or title or ref, p, layer, [], pins,
                        title, foot_title or "", info.get("Description") or a.get("Description") or "",
                        sch.get("Designator", ""))
            self.parts[r.key] = part
            if footprint:
                for q in footprint.rows:
                    if not q.data:
                        continue
                    if q.kind == "PAD":
                        net = bindings[r.key].get((str(q.data.get("num")),q.key),"")
                        shape = make_pad(q,part,r.data.get("angle") or 0,net)
                        if shape:
                            part.pads.append(shape); self.shapes.append(shape)
                        else:
                            self.unreadable += 1
                    elif q.kind in ("POLY", "FILL", "LINE", "ARC") and q.data.get("layerId") in (3,4,48,49):
                        item = make_shape(q,self.rows)
                        if item:
                            item.layer = swap(item.layer,layer)
                            item.points = [transform(v,part,r.data.get("angle") or 0) for v in item.points]
                            item.rings = [[transform(v,part,r.data.get("angle") or 0) for v in ring] for ring in item.rings]
                            item.id = r.key+q.key; item.owner = r.key; self.shapes.append(item)
                        else:
                            self.unreadable += 1
            else:
                self.unreadable += 1
        for row in self.rows.values():
            if row.kind == "POURED" and len(key := row.keys()) > 1 and key[1] in deleted_pours:
                continue
            if row.kind == "PAD":
                shape = make_pad(row,None,0,row.data.get("netName",""))
            else:
                shape = make_shape(row,self.rows)
            if shape:
                self.shapes.append(shape)
            elif row.kind in {"PAD","VIA","LINE","ARC","POLY","FILL","REGION","TEARDROP","POURED"}:
                self.unreadable += 1
        self.outlines = [ring for s in self.shapes if s.kind == "板框" for ring in (s.rings or [s.points]) if len(ring)>2]
        non_plane = [s.box for s in self.shapes if s.kind not in ("覆铜","铺铜边界","禁区")]
        self.bounds = Box.enclosing(v for box in non_plane for v in box.vertices) if non_plane else Box(0,0,1000,700)
        self.grid = Grid(160)
        for s in self.shapes:
            self.grid.add(s.box,s)

    def copper_stack(self) -> list[int]:
        # Empty enabled inner layers still separate other layers physically.
        layers = {s.layer for s in self.shapes if s.layer in COPPER}
        layers.update(p.layer for p in self.parts.values() if p.layer in COPPER)
        for row in self.rows.values():
            if row.kind == "LAYER" and row.data.get("use") and len(keys := row.keys()) > 1:
                if keys[1] in COPPER:
                    layers.add(keys[1])
        return sorted(layers, key=lambda n: (n == 2, n))

    def on_board(self, p: Point) -> bool:
        return sum(inside(p,r) for r in self.outlines)%2 == 1 if self.outlines else self.bounds.contains(p)

    def view(self):
        return {"title":self.title,"bounds":list(self.bounds.vertices[0]+self.bounds.vertices[2]),
                "shapes":[s.view() for s in self.shapes],"parts":len(self.parts),"unreadable":self.unreadable}



def schematic_index(schematic):
    # Keep symbols and frame titles together, even when the PCB was renamed.
    by_uid, by_ref = defaultdict(list), defaultdict(list)
    for page in schematic:
        if page.family != "SCH_PAGE":
            continue
        titles = [(p, r.data["value"]) for r in page.rows if r.kind == "TEXT"
                  and isinstance(r.data.get("value"), str) and (p := xy(r.data)) is not None]
        zones = []
        for row in page.rows:
            d = row.data
            if row.kind != "RECT" or d.get("rotation"):
                continue
            a, b = xy(d,"dotX1","dotY1"), xy(d,"dotX2","dotY2")
            if a is None or b is None:
                continue
            box = Box.enclosing((a,b))
            # In framed sheets, headings commonly sit along a horizontal edge.
            nearby = [(abs(p[1]-box.bottom), text) for p,text in titles
                      if box.left <= p[0] <= box.right and box.bottom-3 <= p[1] <= box.bottom+15]
            if nearby:
                zones.append((box, min(nearby)[1]))
        attrs = page.attributes()
        for row in page.rows:
            if row.kind != "COMPONENT":
                continue
            attributes = {**(row.data.get("attrs") or {}), **attrs.get(row.key, {})}
            p = xy(row.data)
            valid = [(box,title) for box,title in zones if p and box.contains(p)]
            title = ""
            if valid:
                _, title = min(valid, key=lambda item: (item[0].right-item[0].left)*(item[0].top-item[0].bottom))
            if uid := attributes.get("Unique ID"):
                by_uid[uid].append((attributes, title))
            if ref := attributes.get("Designator"):
                by_ref[ref].append((attributes, title))
    return by_uid, by_ref


def swap(layer: int, side: int) -> int:
    return {1:2,2:1,3:4,4:3,48:49,49:48}.get(layer,layer) if side==2 else layer


def transform(p: Point, part: Part, angle: float) -> Point:
    return offset(part.at,turn((-p[0],p[1]) if part.layer==2 else p,angle))


def make_pad(row: Row, part: Part | None, angle: float, net: str) -> Shape | None:
    d = row.data
    p = xy(d,"centerX","centerY")
    if p is None:
        return None
    pad = d.get("defaultPad") or {}
    overrides = [q.get("pad") or q for q in d.get("specialPad",[]) if isinstance(q,dict)]
    w = max([float(q.get("width") or 0) for q in [pad,*overrides]])
    h = max([float(q.get("height") or 0) for q in [pad,*overrides]])
    pad_angle = float(d.get("padAngle") or 0) + float(d.get("relativeAngle") or 0)
    rings = polygon_paths(pad.get("path"))
    if rings:
        local = rings[0]
    elif w > 0 and h > 0:
        local = list(Box(-w/2,-h/2,w/2,h/2).vertices)
    else:
        return None
    off = (float(d.get("padOffsetX") or 0),float(d.get("padOffsetY") or 0))
    vertices = [offset(p,turn(offset(q,off),pad_angle)) for q in local]
    if part:
        vertices = [transform(q,part,angle) for q in vertices]
    return Shape(part.id+row.key if part else row.key,"焊盘",swap(d.get("layerId",1),part.layer if part else 1),
                 vertices,net=net,owner=part.id if part else "",pin=str(d.get("num","")),
                 through=d.get("layerId")==12 or any(((d.get("hole") or {}).get(key) or 0) > 0 for key in ("width","height")),row=row)


def make_shape(row: Row, rows: dict[str,Row]) -> Shape | None:
    d = row.data
    k = row.kind
    layer = d.get("layerId",12)
    net = d.get("netName") or ""
    if k in ("LINE","ARC"):
        a,b = xy(d,"startX","startY"),xy(d,"endX","endY")
        if a is not None and b is not None:
            pts = curve(a,b,d.get("angle") or 0) if k=="ARC" else [a,b]
            if k=="ARC" and len(pts)==2 and float(d.get("angle") or 0):
                return None
            kind = "板框" if layer==11 else "圆弧" if k=="ARC" else "走线" if layer in COPPER else "轮廓"
            return Shape(row.key,kind,layer,pts,float(d.get("width") or 0),net,row=row)
    if k=="VIA" and (p:=xy(d,"centerX","centerY")) is not None:
        return Shape(row.key,"过孔",12,[p],float(d.get("viaDiameter") or 0),net,through=True,row=row)
    if k in ("STRING","ATTR") and layer in SILK and (p:=xy(d)) is not None:
        name = d.get("text") if k=="STRING" else " ".join(str(d.get(field) or "") for flag,field in [("keyVisible","key"),("valueVisible","value")] if d.get(flag))
        if name:
            return Shape(row.key,"文本",layer,[p],float(d.get("fontSize") or 25),name=str(name),angle=float(d.get("angle") or 0),owner=d.get("parentId") or "",row=row)
    kind = {"POLY":"轮廓","FILL":"图形","TEARDROP":"图形","REGION":"禁区","POUR":"铺铜边界","POURED":"覆铜"}.get(k)
    if kind:
        paths = polygon_paths(d.get("path"))
        if k == "POURED":
            keys = row.keys()
            parent = rows.get(str(keys[1])) if len(keys)>1 else None
            if not parent:
                return None
            layer,net = parent.data.get("layerId",12),parent.data.get("netName") or ""
            paths = []
            for fill in d.get("pourFill",[]):
                if fill.get("fill"):
                    paths.extend([[(x*10,y*10) for x,y in p] for p in polygon_paths(fill.get("path"))])
        if paths:
            if layer==11:
                kind="板框"
            return Shape(row.key,kind,layer,[p for ring in paths for p in ring],float(d.get("width") or 0),net,rings=paths,row=row)
    return None


def centroid(s: Shape) -> Point:
    b=s.box
    return ((b.left+b.right)/2,(b.top+b.bottom)/2)


def length(s: Shape) -> float:
    if s.kind=="圆弧" and s.row:
        from math import radians, sin
        theta=abs(radians(float(s.row.data.get("angle") or 0)))
        if theta and abs(sin(theta/2))>1e-6:
            return distance(s.points[0],s.points[-1])*theta/(2*sin(theta/2))
    return sum(distance(a,b) for a,b in zip(s.points,s.points[1:]))
