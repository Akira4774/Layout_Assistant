"""Generate explicit edits and commit them only after official format validation."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from hashlib import sha256
from math import cos, radians, sin, tan
import os
from pathlib import Path
import re
import secrets
import tempfile

from .board import Board, Shape, centroid, text_box
from .geometry import Box, Point, between, distance, edges, inside, offset, separation
from .review import (GROUND_VIA_MM, SILK_EDGE_MIL, SILK_PAD_MIL, cross_corners, designator,
                     designator_conflicts, ground_via_targets, is_ground, nearest_ground_via, silk_inside,
                     silk_hits)
from .source import Row, Section, encode

ACTIONS = {"silk":"整理字符", "labels":"补齐脚位标注", "chamfer":"修整走线转角", "vias":"补设回流过孔"}


@dataclass
class Changes:
    board: Board
    action: str
    replacements: dict[str,Row] = field(default_factory=dict)
    additions: list[Row] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    locations: list[Point] = field(default_factory=list)
    targets: list[dict] = field(default_factory=list)
    ticket: int = field(init=False)

    def __post_init__(self):
        self.ticket = max((r.header.get("ticket",0) for s in self.board.sections for r in [s.head,*s.rows]),default=0)

    def amend(self,row: Row, **values):
        self.ticket+=1
        self.replacements[row.key]=Row({**row.header,"ticket":self.ticket},{**row.data,**values})

    def add(self,kind: str,data: dict):
        self.ticket+=1
        self.additions.append(Row(dict(type=kind,id=secrets.token_hex(8),ticket=self.ticket),data))

    def result(self, *, original: bytes = b""):
        target=self.board.section
        sections=[Section(s.head,[self.replacements.get(r.key,r) for r in s.rows]+self.additions) if s is target else s for s in self.board.sections]
        return encode(sections, original=original)

    def manifest(self):
        return dict(action=self.action,title=ACTIONS[self.action],updated=len(self.replacements),created=len(self.additions),notes=self.notes,locations=self.locations,targets=self.targets)


def within(b: Board, points):
    if not b.outlines:
        return False
    pts=list(points)
    if not all(b.on_board(p) for p in pts):
        return False
    # Check every boundary, including cutouts wholly contained by the candidate.
    return all(not inside(ring[0], pts) and
               all(separation(a, d, u, v) > .01 for a, d in edges(pts) for u, v in edges(ring))
               for ring in b.outlines)


def around(base, radius, *, pitch=10, increment=30):
    yield base
    for step in range(pitch,radius+1,pitch):
        for a in range(0,360,increment):
            yield tuple(round(v,4) for v in offset(base,(step*cos(radians(a)),step*sin(radians(a)))))


def organize(c: Changes):
    b=c.board
    occupied: dict[int,list[Box]]={3:[],4:[]}
    old_moved=set()
    labels = [s for s in b.shapes if designator(s)]
    if labels:
        arrange_designators(c,labels)
        return
    for s in b.shapes:
        if s.kind!="文本" or not s.row or s.row.data.get("locked") or s.row.key not in b.rows:
            continue
        d=s.row.data; p=s.points[0]; current=s.angle%360
        if current%90<.001 and current in (0,90) and not [x for x in silk_hits(b,s,s.box) if x.id not in old_moved] and not any(box.intersects(s.box) for box in occupied[s.layer]):
            continue
        for q in around(p,160):
            for angle in sorted((0,90),key=lambda a:min((current-a)%360,(a-current)%360)):
                area=text_box(q,s.name,s.width,angle,d).inflate(3)
                if not within(b,area.vertices) or any(box.intersects(area) for box in occupied[s.layer]) or any(x.id not in old_moved for x in silk_hits(b,s,area,0)):
                    continue
                c.amend(s.row,x=q[0],y=q[1],angle=angle)
                c.locations.append(q); occupied[s.layer].append(area); old_moved.add(s.id)
                break
            else:
                continue
            break
        else:
            c.notes.append(f"{s.name}：搜索范围内找不到无碰撞位置")



def arrange_designators(c: Changes, labels):
    board = c.board
    moved = set()
    used = {3:[],4:[]}
    for s in labels:
        d = s.row.data
        if d.get("locked") or s.row.key not in board.rows:
            continue
        pads, texts, outside = designator_conflicts(board,s,s.box)
        if not pads and not outside and not any(x.id not in moved for x in texts) and min(s.angle%360,(-s.angle)%360) <= .01:
            continue
        p=s.points[0]
        # Keep the original visual center when changing orientation; preserve height.
        mid=centroid(s)
        at_zero=centroid(Shape("","文本",s.layer,[(0,0)],s.width,name=s.name,row=s.row))
        aligned=(mid[0]-at_zero[0],mid[1]-at_zero[1])
        candidates=(*around(aligned,180,pitch=5,increment=30),*around(p,180))
        for q in candidates:
            q=tuple(round(v,4) for v in q)
            area=text_box(q,s.name,s.width,0,d)
            if any(a.intersects(area) for a in used[s.layer]):
                continue
            close=silk_hits(board,s,area,SILK_PAD_MIL)
            if any(x.id not in moved and (x.kind=="焊盘" or (x.kind=="文本" and x.box.intersects(area)) or
                     (x.kind in ("过孔","圆弧","图形","轮廓") and x.box.intersects(area))) for x in close):
                continue
            if not board.outlines or not silk_inside(board,area,SILK_EDGE_MIL):
                continue
            c.amend(s.row,x=q[0],y=q[1],angle=0)
            c.locations.append(q); used[s.layer].append(area); moved.add(s.id)
            c.targets.append(dict(ref=s.name,layer=s.layer,at=q,previous_at=p,angle=0,size=s.width))
            break
        else:
            c.notes.append(f"{s.name}：未找到通过丝印间距校验的位号位置")

def pin_labels(board: Board, part):
    title = board.blocks.get(part.ref, "")
    signal = [pad for pad in part.pads if pad.net and not is_ground(pad.net)]
    pins = sorted(part.pads, key=lambda p: (not p.pin.isdecimal(), p.pin.zfill(5)))
    for pad in pins:
        name = part.pins.get(pad.pin, "")
        net = pad.net
        if is_ground(net):
            text = net.upper()  # Keep separate ground domains visible.
        elif re.fullmatch(r"\+\d+(?:[V.]\d+|V)?", net, re.I):
            text = net[1:].upper()
        elif len(signal) == 1 and len(pins) == 2 and "电流输出" in title:
            text = "IOUT"
        elif len(signal) == 1 and len(pins) == 2 and re.search(r"电压(?:采集|输入)",title):
            text = "VIN"
        elif (m := re.fullmatch(r"PA(13|14)",net,re.I)) and any(
                "STM32" in q.name.upper() and any(p.net == net and q.pins.get(p.pin,"").upper().split("-")[0] == net.upper() for p in q.pads)
                for q in board.parts.values()):
            text = "SWDIO" if m[1] == "13" else "SWCLK"
        elif ("OLED" in title.upper() and len(pins) == 4 and len(signal) == 3
              and any(is_ground(p.net) for p in pins) and any(re.fullmatch(r"\+?\d+V\d*",p.net,re.I) for p in pins)
              and [p.net.upper() for p in pins[2:]] == ["PA9", "PA10"]
              and any("STM32" in q.name.upper() and any(p.net == net for p in q.pads) for q in board.parts.values())):
            text = {"PA9": "SCL", "PA10": "SDA"}.get(net.upper(), net)
        elif name and not re.fullmatch(r"(?:PIN)?\s*\d+",name,re.I):
            text = name
        else:
            text = "" if net.startswith("$") else net
        if text and len(text)<=32:
            yield pad,text


def annotate(c: Changes):
    b=c.board
    occupied={3:[],4:[]}
    for part in b.parts.values():
        if not (re.fullmatch(r"(?:J|P|CN|HDR|CON|H)\d+[A-Z]?",part.ref,re.I) or re.search(r"connector|header|排针|排母",part.name,re.I)):
            continue
        layer=4 if part.layer==2 else 3
        pad_centers=Box.enclosing([centroid(p) for p in part.pads]) if part.pads else None
        horizontal=pad_centers and pad_centers.right-pad_centers.left > pad_centers.top-pad_centers.bottom
        for pad,text in pin_labels(b,part):
            p=centroid(pad)
            near=[s for s in b.grid.find(pad.box.inflate(115)) if s.kind=="文本" and s.name==text and s.layer==layer]
            if any(distance(centroid(s),p)<=105 for s in near):
                continue
            d=dict(partitionId="",groupId=0,layerId=layer,text=text,fontFamily="default",fontSize=35,
                   strokeWidth=6,bold=False,italic=False,origin="CENTER_MIDDLE",angle=0,reverse=False,
                   expansion=0,mirror=layer==4,locked=False,zIndex=-1,specialColor=None)
            prototype=Shape("","文本",layer,[p])
            # Prefer text perpendicular to the pin row. If that lane is crowded,
            # consider diagonal offsets and the other orientation on the same pass.
            angle_order = (90,0) if horizontal else (0,90)
            def preference(q):
                x,y=abs(q[0]-p[0]),abs(q[1]-p[1])
                return (x if horizontal else y) * .55 + distance(q,p)
            positions = sorted(around(p,165,pitch=5,increment=15), key=preference)
            for size, gap, q, angle in ((size,gap,q,angle) for size,gap in ((35,4),(35,2),(30,3),(26,3))
                                       for q in positions for angle in angle_order):
                box=text_box(q,text,size,angle,d).inflate(gap)
                if any(a.intersects(box) for a in occupied[layer]) or silk_hits(b,prototype,box,0) or not within(b,box.vertices):
                    continue
                c.add("STRING",{**d,"x":q[0],"y":q[1],"angle":angle,"fontSize":size})
                c.locations.append(q); occupied[layer].append(box)
                c.targets.append(dict(ref=part.ref,pin=pad.pin,net=pad.net,label=text,layer=layer,at=q,angle=angle,size=size))
                break
            else:
                c.notes.append(f"{part.ref}.{pad.pin}：无合适标注位置")


def trace_clear(board, a, b, layer, width, net, ignored, extra=(), cut=None):
    gap=width/2+8
    bbox=Box.enclosing([a,b]).inflate(gap)
    search=bbox if cut is None else Box.enclosing([*bbox.vertices,cut]).inflate(width/2)
    if not within(board,bbox.vertices):
        return False
    for s in [*board.grid.find(search),*extra]:
        if s.id in ignored or s.kind in ("文本","铺铜边界","板框") or not (s.layer==layer or s.through or s.layer==12):
            continue
        if s.kind in ("走线","圆弧"):
            pairs=list(zip(s.points,s.points[1:]))
            if s.net==net and cut is not None and any(separation(c,d,cut,cut)<=s.width/2+.1 for c,d in pairs):
                return False  # Do not strand an unmodeled branch at the removed vertex.
            if s.net==net:
                continue
            if any(separation(a,b,c,d)<=gap+s.width/2 for c,d in pairs): return False
        elif s.kind=="过孔":
            if cut is not None and distance(s.points[0],cut)<=s.width/2+width/2: return False
            if s.net!=net and separation(a,b,s.points[0],s.points[0])<=gap+s.width/2: return False
        else:
            rings=s.rings or [s.points]
            if cut is not None and s.kind=="焊盘" and s.box.inflate(width/2).contains(cut): return False
            if s.net==net and s.kind not in ("禁区",): continue
            if any((len(r)>2 and (inside(a,r) or inside(b,r))) or
                   (len(r)>1 and any(separation(a,b,c,d)<gap+s.width/2 for c,d in edges(r))) for r in rings):
                return False
    return True


def chamfer(c: Changes):
    b=c.board; generated=[]
    protected={str(ref) for row in b.rows.values() if row.kind in ("TEARDROP","PRIMITIVE") for ref in row.data.get("refs",[])}
    for turn in cross_corners(b,91):
        u,v,o,(a,d),angle = turn.first,turn.second,turn.point,turn.ends,turn.angle
        if turn.branched:
            c.notes.append(f"{u.net}：多分支接点，不可直接倒角")
            continue
        # An equal setback yields two 45-degree turns only at an approximately 90-degree corner.
        if abs(angle-90)>.15 or any(s.id in c.replacements or s.id in protected or s.row.data.get("locked") or s.row.data.get("groupId") or s.row.data.get("partitionId") for s in (u,v)) or abs(u.width-v.width)>.01:
            c.notes.append(f"{u.net}：非标准直角、宽度不等、已关联图元或锁定，保留原走线")
            continue
        for cutoff in (30,20,12,8):
            if cutoff>=min(distance(o,a),distance(o,d))*.65:
                continue
            p=between(o,a,cutoff/distance(o,a)); q=between(o,d,cutoff/distance(o,d))
            if not trace_clear(b,p,q,u.layer,u.width,u.net,{u.id,v.id},generated,cut=o):
                continue
            for s,t in ((u,p),(v,q)):
                prefix="start" if distance(s.points[0],o)<.003 else "end"
                c.amend(s.row,**{prefix+"X":round(t[0],4),prefix+"Y":round(t[1],4)})
            c.add("LINE",{**u.row.data,"startX":round(p[0],4),"startY":round(p[1],4),"endX":round(q[0],4),"endY":round(q[1],4)})
            generated.append(Shape("新增","走线",u.layer,[p,q],u.width,u.net)); c.locations.append(o)
            break
        else:
            c.notes.append(f"{u.net}：未找到满足保守间距的倒角")


def stitch(c: Changes):
    b=c.board; vias=[]; generated=[]
    diameter,hole,width=24.016,12.008,12.0
    keep=diameter/2+8
    for _, part, pad in ground_via_targets(b):
        p=centroid(pad)
        if nearest_ground_via(b,pad,vias)<=GROUND_VIA_MM:
            continue
        offsets=[]
        # Start from the land boundary plus the via's copper and clearance.
        for a in range(0,360,15):
            dx,dy=cos(radians(a)),sin(radians(a))
            x = pad.box.right-p[0] if dx>=0 else p[0]-pad.box.left
            y = pad.box.top-p[1] if dy>=0 else p[1]-pad.box.bottom
            minimum=(x*abs(dx) + y*abs(dy)) + keep + .002
            for step in (0,5,10,18,26,36):
                r=minimum+step
                offsets.append((r,a,(round(p[0]+r*dx,4),round(p[1]+r*dy,4))))
        for _,_,q in sorted(offsets, key=lambda item:(item[0]+(5 if item[1]%90 else 0),item[1])):
            ring=Box.enclosing([q]).inflate(keep)
            nearby=b.grid.find(ring)
            def obstructs(shape):
                if shape.kind == "过孔":
                    return distance(q,shape.points[0]) < keep+shape.width/2
                if shape.kind in ("走线","圆弧"):
                    return shape.net != pad.net and any(separation(q,q,u,v)<keep+shape.width/2
                                                        for u,v in zip(shape.points,shape.points[1:]))
                if shape.kind == "图形" and shape.net == pad.net:
                    return False  # Same-net copper (including teardrops) may merge.
                if shape.kind in ("焊盘","禁区","图形"):
                    return any(inside(q,r) or any(separation(q,q,u,v)<keep+shape.width/2 for u,v in edges(r))
                               for r in (shape.rings or [shape.points]))
                return False
            if any(obstructs(s) for s in (*nearby,*vias,*generated) if s is not pad):
                continue
            if obstructs(pad):
                continue
            def touches_boundary(shape):
                return any(ring.contains(points[0]) or
                           any(separation(a,b,c,d)<.01 for a,b in edges(ring.vertices) for c,d in edges(points))
                           for points in shape.rings)
            planes = [s for s in nearby if s.kind=="覆铜"]
            if any(s.net!=pad.net and (sum(inside(q,r) for r in s.rings)%2 or touches_boundary(s)) for s in planes):
                continue
            if not any(s.net==pad.net and s.layer!=pad.layer and sum(inside(q,r) for r in s.rings)%2
                       and not touches_boundary(s) for s in planes):
                continue
            if not within(b,ring.vertices) or not trace_clear(b,p,q,pad.layer,width,pad.net,{pad.id},[*generated,*vias]):
                continue
            c.add("VIA",dict(partitionId="",groupId=0,netName=pad.net,ruleName="",centerX=q[0],centerY=q[1],
                             holeDiameter=hole,viaDiameter=diameter,viaType="NORMAL",topSolderExpansion=None,
                             bottomSolderExpansion=None,locked=False,unusedInnerLayers=[]))
            c.add("LINE",dict(partitionId="",groupId=0,netName=pad.net,layerId=pad.layer,startX=p[0],startY=p[1],endX=q[0],endY=q[1],width=width,locked=False,zIndex=-1))
            vias.append(Shape("新增","过孔",12,[q],diameter,pad.net,through=True)); generated.append(Shape("新增","走线",pad.layer,[p,q],width,pad.net)); c.locations.append(q)
            c.targets.append(dict(ref=part.ref,pin=pad.pin,net=pad.net,layer=pad.layer,at=q,from_pad=p))
            c.notes.append(f"{part.ref}.{pad.pin}：已规划 {pad.net} 回流孔位")
            break
        else:
            c.notes.append(f"{part.ref}.{pad.pin}：附近未找到同时满足间距与异层覆铜条件的孔位")
    if vias:
        c.notes.append("应用后请在嘉立创 EDA 中重建铺铜并运行 DRC。")


def plan(board: Board, action: str) -> Changes:
    jobs={"silk":organize,"labels":annotate,"chamfer":chamfer,"vias":stitch}
    if action not in jobs:
        raise ValueError("未知变更类别")
    c=Changes(board,action)
    if action in ("chamfer", "vias") and board.unreadable:
        c.notes.append("存在未解析图元，无法核对铜间距，已跳过该板的铜层变更。")
        return c
    jobs[action](c)
    return c


def digest(data: bytes) -> str:
    return sha256(data).hexdigest()


def backup(path: Path, data: bytes) -> Path:
    directory=path.parent/".layout-helper"/path.name
    directory.mkdir(parents=True,exist_ok=True)
    name=datetime.now().strftime("%Y%m%d-%H%M%S-%f")+"-"+secrets.token_hex(3)+".epcb2"
    dest=directory/name
    with dest.open("xb") as out:
        out.write(data)
    return dest


def commit(path: Path, expected: str, content: str | bytes, validator) -> Path:
    original = path.read_bytes()
    if digest(original) != expected:
        raise ValueError("工程在预览之后已修改，请重新打开并预览")
    data = content.encode("utf-8") if isinstance(content, str) else content
    with tempfile.TemporaryDirectory(prefix=".layout-helper-", dir=path.parent) as td:
        baseline = Path(td) / "before.epcb2"
        baseline.write_bytes(original)
        draft = Path(td) / "after.epcb2"
        with draft.open("wb") as out:
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
        validator(draft, baseline)
        if digest(path.read_bytes()) != expected:
            raise ValueError("校验期间工程发生变化，已取消写入")
        snap = backup(path, original)
        os.chmod(draft, path.stat().st_mode)
        os.replace(draft, path)
        return snap
