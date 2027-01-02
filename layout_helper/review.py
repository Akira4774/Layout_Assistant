"""Deterministic inspection. Findings are evidence, not a DRC certification."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import asdict, dataclass, field
import heapq
from itertools import combinations
from math import acos, degrees, inf
import re

from .board import Board, Shape, centroid, length
from .power import (component_role, component_summary, is_capacitor, is_ground, is_power, pin_name,
                    regulator, supply_groups, supply_nets)
from .geometry import Box, Point, between, cross, distance, edges, inside, point_segment, projection, separation

LABELS = {"silk":"丝印检查", "corner":"拐角检查", "decouple":"去耦检查", "pair":"差分检查", "ground":"回流检查"}


@dataclass
class Finding:
    module: str
    title: str
    detail: str
    at: Point
    severity: str = "复核"
    refs: list[str] = field(default_factory=list)

    def view(self):
        return asdict(self)


def silk_blocker(label: Shape, other: Shape) -> bool:
    if label is other or other.kind in ("板框","铺铜边界","覆铜","禁区"):
        return False
    if other.kind in ("焊盘", "过孔"):
        return other.through or other.layer==label.layer-2
    return other.layer==label.layer and other.kind in ("文本","轮廓","圆弧","图形")


def silk_hits(board: Board, label: Shape, box: Box, gap: float = 3) -> list[Shape]:
    return [s for s in board.grid.find(box.inflate(gap)) if silk_blocker(label,s)]


SILK_EDGE_MIL = 8
SILK_PAD_MIL = 4


def designator(shape: Shape) -> bool:
    return bool(shape.kind == "文本" and shape.row and shape.row.kind == "ATTR" and
                shape.row.data.get("key") == "Designator" and shape.row.data.get("valueVisible"))


def silk_inside(board, box, gap=0):
    region = box.inflate(gap)
    if not board.outlines:
        return True
    return all(board.on_board(p) for p in region.vertices) and all(
        not region.contains(ring[0]) and all(separation(a,b,c,d) > .0001 for a,b in edges(region.vertices) for c,d in edges(ring))
        for ring in board.outlines)


def designator_conflicts(board, label, box):
    close = silk_hits(board, label, box, SILK_PAD_MIL)
    pads = [s for s in close if s.kind == "焊盘"]
    text = [s for s in close if s.kind == "文本" and s.box.intersects(box)]
    return pads, text, not silk_inside(board, box, SILK_EDGE_MIL)


@dataclass(frozen=True)
class Corner:
    first: Shape
    second: Shape
    point: Point
    ends: tuple[Point, Point]
    angle: float
    branched: bool


def cross_corners(board: Board, limit: float = 91) -> list[Corner]:
    joints = defaultdict(list)
    for shape in board.shapes:
        if shape.kind not in ("走线", "圆弧") or not shape.net:
            continue
        a, b = shape.points[0], shape.points[-1]
        if distance(a, b) <= .1:
            continue
        for end, far in ((a, b), (b, a)):
            joints[shape.layer, shape.net, round(end[0], 3), round(end[1], 3)].append((shape, end, far))
    result = []
    for (layer, net, _, _), arms in joints.items():
        if len(arms) < 2:
            continue
        point = arms[0][1]
        # A bend inside a same-net land is a pad/via fanout, not a free trace corner.
        if any(s.net == net and (s.through or s.layer == layer) and
               ((s.kind == "焊盘" and inside(point, s.points)) or
                (s.kind == "过孔" and distance(point, s.points[0]) <= s.width/2))
               for s in board.grid.find(Box.enclosing([point]))):
            continue
        sharpest = None
        for (first, o, a), (second, p, b) in combinations(arms, 2):
            if first.kind != "走线" or second.kind != "走线":
                continue
            u, v = (a[0]-o[0], a[1]-o[1]), (b[0]-p[0], b[1]-p[1])
            angle = degrees(acos(max(-1, min(1, (u[0]*v[0]+u[1]*v[1])/(distance(a,o)*distance(b,p))))))
            if 1 < angle <= limit and (sharpest is None or angle < sharpest.angle):
                sharpest = Corner(first, second, o, (a, b), angle, len(arms) > 2)
        if sharpest:
            result.append(sharpest)
    return result


class Network:
    """Topology of a single net with attachment at track projections and plated transitions."""
    def __init__(self, board: Board, net: str, *, centerline: bool = False):
        self.wires=[s for s in board.shapes if s.net==net and s.kind in ("走线","圆弧")]
        graph: dict[tuple,dict[tuple,float]] = defaultdict(dict)
        self.graph = graph
        self.pads: dict[str, tuple] = {}
        self.trace_widths: dict[tuple, float] = {}
        terminals = [s for s in board.shapes if s.net==net and s.kind in ("焊盘","过孔")]
        segments=[(s.layer,a,b,s.width) for s in self.wires for a,b in zip(s.points,s.points[1:]) if a!=b]
        splits=[[(0,None),(1,None)] for _ in segments]
        for terminal in terminals:
            p=centroid(terminal)
            k=(terminal.id,)
            self.pads[terminal.id]=k
            graph[k]
            if centerline:
                # Use a manufacturer's routed centerline; do not shortcut a bend
                # through the copper footprint of an ordinary SMD pad.
                anchors = {}
                for i,(layer,a,b,w) in enumerate(segments):
                    if not terminal.through and terminal.layer != layer:
                        continue
                    for t, end in ((0,a),(1,b)):
                        d = distance(end,p)
                        contact = d <= terminal.width/2+.003 if terminal.kind == "过孔" else terminal.box.inflate(.003).contains(end)
                        if contact and (layer not in anchors or d < anchors[layer][0]):
                            anchors[layer] = (d,i,t)
                for _,i,t in anchors.values():
                    splits[i].append((t,k))
                continue
            for i,(layer,a,b,w) in enumerate(segments):
                if not terminal.through and terminal.layer!=layer:
                    continue
                t=projection(p,a,b); hit=between(a,b,t)
                if terminal.kind=="过孔":
                    linked=distance(p,hit)<=terminal.width/2+w/2+.05
                else:
                    linked=inside(hit,terminal.points) or (terminal.box.inflate(w/2+.05).contains(hit))
                if linked:
                    splits[i].append((t,k))
        for i,(layer,a,b,width) in enumerate(segments):
            prev=None
            for t,terminal in sorted(splits[i],key=lambda x:x[0]):
                q=between(a,b,t); node=(layer,round(q[0],3),round(q[1],3))
                if prev and prev != node:
                    self.link(prev,node,distance(prev[1:],node[1:]))
                    edge = tuple(sorted((prev,node)))
                    self.trace_widths[edge] = max(width,self.trace_widths.get(edge,0))
                if terminal:
                    self.link(terminal,node,0)
                prev=node

    def link(self,a,b,w):
        self.graph[a][b]=min(self.graph[a].get(b,inf),w)
        self.graph[b][a]=self.graph[a][b]

    def paths(self, origin: str, forbidden: str = ""):
        """Return routed distances and predecessors from the specified terminal."""
        start=self.pads.get(origin)
        if start is None:
            return {}, {}
        best={start:0.0}; previous={}; queue=[(0.0,0,start)]; stamp=0
        while queue:
            cost,_,point=heapq.heappop(queue)
            if cost>best[point]:
                continue
            for dest,step in self.graph[point].items():
                if dest==(forbidden,) or cost+step>=best.get(dest,inf):
                    continue
                best[dest]=cost+step; previous[dest]=point; stamp+=1; heapq.heappush(queue,(cost+step,stamp,dest))
        return best, previous

    def shortest(self, origin: str, forbidden: str = ""):
        best, _ = self.paths(origin, forbidden)
        return {k[0]:v for k,v in best.items() if len(k)==1}


def capacitors(board: Board):
    rails = supply_nets(board)
    for part in board.parts.values():
        if is_capacitor(part):
            signal=[p for p in part.pads if p.net in rails or is_power(p.net)]
            ground=[p for p in part.pads if is_ground(p.net)]
            if signal and ground:
                yield part,signal,ground


GROUND_VIA_MM = 3.0


def nearest_ground_via(board: Board, pad: Shape, extra=()):
    return min((distance(centroid(pad), s.points[0])*.0254 for s in (*board.shapes,*extra)
                if s.kind == "过孔" and s.net == pad.net),default=inf)


def ground_via_targets(board: Board):
    caps = [(p,pins) for p,_,pins in capacitors(board)]
    supplies = [(p,[pad for pad in p.pads if is_ground(pad.net)]) for p in board.parts.values() if regulator(p)]
    for kind, parts in (("decouple",caps),("ground",supplies)):
        for part, pads in sorted(parts,key=lambda item:item[0].ref):
            for pad in pads:
                if not pad.through and any(s.kind == "覆铜" and s.net == pad.net and s.layer != pad.layer for s in board.shapes):
                    yield kind,part,pad


def power_sources(board):
    sources=defaultdict(list)
    for part in board.parts.values():
        supply = regulator(part)
        connector = component_role(part) == "连接器"
        for pad in part.pads:
            if not is_power(pad.net):
                continue
            name=pin_name(part,pad)
            if (supply and name in ("OUT","VOUT")) or (connector and pad.net.upper() in ("VBUS","VIN","VBAT")):
                sources[pad.net].append(pad)
    return sources


def power_route(network, paths, target):
    node=(target,)
    usable=[p for p in paths if node in p[0]]
    if not usable:
        return [],set()
    _,previous=min(usable,key=lambda path:path[0][node])
    segments=[]; terminals=set()
    while node in previous:
        if len(node)==1:
            terminals.add(node[0])
        step=previous[node]
        if len(node)==len(step)==3:
            segments.append((node[0],step[1:],node[1:],network.trace_widths.get(tuple(sorted((step,node))),0)))
        node=step
    return segments,terminals


def pad_on_route(pad, route):
    segments,terminals=route
    if pad.id in terminals:
        return True
    return any((pad.through or pad.layer==layer) and
               (inside(a,pad.points) or inside(b,pad.points) or
                any(separation(a,b,c,d)<=width/2+.01 for c,d in edges(pad.points)))
               for layer,a,b,width in segments)


def inspect_decoupling(board: Board, threshold: float) -> list[Finding]:
    findings=[]; caps={}; feeds=power_sources(board); routed={}; closest={}; chains=set()
    for cap, ports, _ in capacitors(board):
        for pad in ports:
            caps.setdefault(pad.net,[]).append((cap,pad))
    for net, sources in feeds.items():
        if net not in caps:
            continue
        graph=Network(board,net)
        paths=[graph.paths(pad.id) for pad in sources]
        routed[net]={pad.id:power_route(graph,paths,pad.id) for _,pad in caps[net]}
    for part in board.parts.values():
        if component_role(part) != "芯片":
            continue
        for pads in supply_groups(part):
            pad = pads[0]
            refs = [p.id for p in pads]
            matches = caps.get(pad.net, [])
            if not matches:
                findings.append(Finding("decouple","未找到同网去耦候选",f"{part.ref} 引脚 {pad.pin} · {pad.net}",centroid(pad),refs=refs))
                continue
            choices = ((distance(centroid(p),centroid(cp)),p,cap,cp) for p in pads for cap,cp in matches)
            d,pad,cap,cp = min(choices,key=lambda item:item[0])
            desc=f"{part.ref}.{pad.pin} → {cap.ref} · {pad.net}"
            if d>threshold:
                findings.append(Finding("decouple","去耦电容距离偏大",f"{desc} · 直线 {d*.0254:.2f} 毫米",centroid(pad),refs=[*refs,cp.id]))
            routes=routed.get(pad.net,{})
            if cp.id in routes and (hit := next((p for p in pads if pad_on_route(p,routes[cp.id])),None)):
                findings.append(Finding("decouple","供电先经过芯片引脚再到去耦电容",desc,centroid(hit),refs=[*refs,cp.id]))
                closest.setdefault((part.id,pad.net),[]).append((d,hit,cap,cp))
    for found in closest.values():
        _,pin,cap,first=min(found,key=lambda item:item[0]); routes=routed[first.net]
        downstream=[(candidate,target) for candidate,target in caps[first.net]
                    if target!=first and pad_on_route(first,routes[target.id])]
        if downstream and first.id not in chains:
            chains.add(first.id)
            names="、".join(sorted({candidate.ref for candidate,_ in downstream}))
            findings.append(Finding("decouple","多个去耦电容共用串接路径",f"{first.net} · {cap.ref} → {names}",
                                    centroid(first),refs=[pin.id,first.id,*(t.id for _,t in downstream)]))
    for kind,part,pad in ground_via_targets(board):
        if kind == "decouple" and (gap := nearest_ground_via(board,pad)) > GROUND_VIA_MM:
            measured = f"最近 {gap:.2f} 毫米" if gap < inf else "未找到同网过孔"
            findings.append(Finding("decouple","去耦地端过孔偏远",f"{part.ref}.{pad.pin} · {pad.net} · {measured}（目标 ≤ {GROUND_VIA_MM:g} 毫米）",centroid(pad),refs=[pad.id]))
    return findings


def signature(text: str):
    n=re.sub(r"[ /]","_",str(text).upper())
    if usb := re.fullmatch(r"((?:.*_)?USB[A-Z0-9]*)[_-]?(?:DATA[_-]?)?D(?:[_-]?)(P|M|N|\+|\-)", n):
        return usb[1], usb[2] in ("P", "+")
    if n in ("CANH","CANL","CAN_H","CAN_L"):
        return "CAN", n[-1]=="H"
    m=re.fullmatch(r"(.*(?:USB|D[PN]|DATA|TX|RX|LVDS|CSI|DSI|CLK|HDMI|PCIE|SATA|ETH|RS485|DIFF|D[0-9])[^+\-]*?)[_\-.]?(PLUS|MINUS|P|N|\+|\-)",n)
    if m:
        return m[1].rstrip("_- ."), m[2] in ("PLUS","P","+")
    if n in ("DP","DM","D+","D-","D_P","D_N","D_Neg".upper()):
        return "USB_DATA",n in ("DP","D+","D_P")
    if n in ("PA12","PA11"):
        return "USB_STM32",n=="PA12"
    return None


def paired_paths(board: Board, positive: str, negative: str):
    """Measure between devices on both nets, excluding taps to duplicate pins."""
    ends = {}
    for part in board.parts.values():
        if re.fullmatch(r"(?:R|C|L|D|FB|TP)\d+[A-Z]?", part.ref, re.I):
            continue  # Parallel protection, termination and test components are taps.
        plus = [p.id for p in part.pads if p.net == positive]
        minus = [p.id for p in part.pads if p.net == negative]
        if plus and minus:
            ends[part.ref] = plus, minus
    if len(ends) != 2:
        return None
    first, second = sorted(ends)
    paths = []
    for i, net in enumerate((positive, negative)):
        graph = Network(board, net, centerline=True)
        best = None
        for start in ends[first][i]:
            costs, previous = graph.paths(start)
            for target in ends[second][i]:
                node = (target,)
                if node not in costs or costs[node] == 0 or (best and costs[node] >= best[0]):
                    continue
                route=[]
                while node in previous:
                    last = previous[node]
                    if len(last) == len(node) == 3 and last != node:
                        route.append((node[0],last[1:],node[1:]))
                    node = last
                best = costs[(target,)], list(reversed(route))
        if best is None:
            return None
        paths.append(best)
    return (first,second), paths


def coupling_summary(positive, negative, threshold_mm=1.5):
    """Project the positive main path onto the negative path on each copper layer."""
    total=linked=spacing=furthest=measured=0.0
    samples=0; runs=[]; current=0.0; previous_layer=None
    opposite=defaultdict(list)
    for layer,a,b in negative:
        opposite[layer].append((a,b))
    for layer,a,b in positive:
        if previous_layer != layer and current:
            runs.append(current); current=0.0
        previous_layer=layer
        count=max(1, int(distance(a,b)*.0254/.2)+1)
        weight=distance(a,b)*.0254/count
        for i in range(count):
            gap=min((point_segment(between(a,b,(i+.5)/count),u,v)*.0254
                     for u,v in opposite[layer]),default=inf)
            samples+=1; total+=weight
            if gap <= threshold_mm:
                linked+=weight
                if current:
                    runs.append(current); current=0.0
            else:
                current+=weight
            if gap != inf:
                measured+=weight; spacing+=gap*weight; furthest=max(furthest,gap)
    if current:
        runs.append(current)
    return dict(threshold_mm=threshold_mm, sample_count=samples, coupled_percent=round(100*linked/total,1) if total else 0,
                average_spacing_mm=round(spacing/measured,3) if measured else None,
                max_spacing_mm=round(furthest,3) if measured else None,
                uncoupled_mm=round(total-linked,3), max_uncoupled_mm=round(max(runs,default=0),3),
                needs_review=total-linked > .0254)


def inspect_pairs(board: Board, tolerance: float):
    pairs=defaultdict(dict)
    for r in board.rows.values():
        if r.kind=="NET" and (name:=r.data.get("differentialName")) and len(k:=r.keys())>1:
            pairs[("显式差分",str(name))][bool(r.data.get("isPositiveNet"))]=str(k[1])
    lengths=defaultdict(float); positions={}
    for item in board.shapes:
        if item.kind in ("走线","圆弧") and item.net:
            lengths[item.net]+=length(item)
            positions[item.net]=item.points[0]
    for net in lengths:
        if s:=signature(net):
            if s[0]!="USB_STM32":
                pairs[("网络命名",s[0])][s[1]]=net
    for part in board.parts.values():
        for pad in part.pads:
            if (sig:=signature(part.pins.get(pad.pin,""))) and pad.net:
                if sig[0]=="USB_STM32" and ("STM32" not in part.name.upper() or not any(re.search(r"USB|(^|[_-])D[PM]($|[_-])",p.net,re.I) for p in part.pads)):
                    continue
                pairs[("引脚语义",part.ref+"·"+sig[0])][sig[1]]=pad.net
    seen=set(); findings=[]; results=[]
    for (evidence,name),nets in pairs.items():
        a,b=nets.get(True),nets.get(False)
        if not a or not b or a==b or tuple(sorted((a,b))) in seen:
            continue
        seen.add(tuple(sorted((a,b))))
        raw_a,raw_b=lengths[a]*.0254,lengths[b]*.0254
        measured=paired_paths(board,a,b)
        la,lb=raw_a,raw_b
        extra={}
        pos=positions.get(a,positions.get(b,board.bounds.vertices[0]))
        if measured:
            endpoints, ((plus, route_a),(minus, route_b)) = measured
            la,lb=plus*.0254,minus*.0254
            extra=dict(endpoints=endpoints, plus_stub_mm=round(max(0,raw_a-la),3),
                       minus_stub_mm=round(max(0,raw_b-lb),3), coupling=coupling_summary(route_a,route_b))
            if extra["coupling"]["needs_review"]:
                findings.append(Finding("pair","差分主路径耦合需复核",
                                        f"{a} / {b} · 同层间距阈值内占比约 {extra['coupling']['coupled_percent']}%",pos))
        delta=abs(la-lb)
        results.append(dict(name=name,source=evidence,positive=a,negative=b,plus_mm=round(la,3),minus_mm=round(lb,3),
                            delta_mm=round(delta,3), threshold_mm=tolerance, length_ok=bool(la and lb and delta<=tolerance), plus_total_mm=round(raw_a,3), minus_total_mm=round(raw_b,3),
                            measurement="主路径" if measured else "未确认端点，按全网统计", **extra))
        if delta>tolerance or not (la and lb):
            findings.append(Finding("pair","差分线长差超限" if la and lb else "差分对缺少可测走线",f"{a} / {b} · 长差 {delta:.3f} 毫米 · {results[-1]['measurement']}",pos))
    return findings,results


def ground_planes(board: Board):
    """Index polygon envelopes so repeated point queries skip unrelated cutouts."""
    seen = set()
    layers = defaultdict(list)
    for shape in board.shapes:
        if shape.kind != "覆铜" or not is_ground(shape.net):
            continue
        key = (shape.layer, shape.net, tuple(tuple(ring) for ring in shape.rings))
        if key in seen:
            continue
        seen.add(key)
        layers[shape.layer].append((shape.net, [(Box.enclosing(ring),ring) for ring in shape.rings]))
    return layers


def covered_intervals(a, b, rings):
    """Clip the trace centreline to a poured polygon, with even-odd cutouts."""
    bounds = Box.enclosing((a,b))
    crossings = []
    for box, ring in rings:
        if not bounds.intersects(box):
            continue
        # Half-open crossings count a shared vertex once and a tangent twice or zero.
        c = ring[-1]
        before = cross(a,b,c)
        for d in ring:
            after = cross(a,b,d)
            if (before > 0) != (after > 0):
                crossings.append(cross(c,d,a) / (after-before))
            c, before = d, after
    crossings.sort()
    for lo,hi in zip(crossings[::2], crossings[1::2]):
        lo,hi = max(0,lo),min(1,hi)
        if hi > lo:
            yield lo,hi


def reference_gaps(trace, groups):
    """Measure only gaps bounded by observed copper, including across arc chords."""
    spans = []
    segments = []
    offset = 0
    for a,b in zip(trace.points, trace.points[1:]):
        size = distance(a,b)
        if not size:
            continue
        segments.append((offset,size,a,b))
        for net,rings in groups:
            for lo,hi in covered_intervals(a,b,rings):
                spans.append((offset+lo*size, offset+hi*size, net))
        offset += size
    end,previous = 0,None
    for lo,hi,net in sorted(spans):
        if previous and (lo > end+1e-6 or (lo >= end-1e-6 and previous != net)):
            middle = (end+lo)/2
            start,size,a,b = next(seg for seg in segments if seg[0]+seg[1] >= middle)
            yield max(0,lo-end)*.0254, between(a,b,(middle-start)/size), previous,net
        if hi > end:
            end,previous = hi,net


def module_return_paths(board: Board, ground_at, reference_layers, planes=None):
    cap_parts = [part for part in board.parts.values() if is_capacitor(part)]
    for part in board.parts.values():
        supply = regulator(part)
        if not supply:
            continue
        pads = [(pin_name(part,pad),pad) for pad in part.pads if pad.net]
        inputs = {pad.net for name,pad in pads if name in ("VIN","IN","VBUS")}
        outputs = {pad.net for name,pad in pads if name in ("VOUT","OUT")}
        ground = [pad for pad in part.pads if is_ground(pad.net)]
        if not ground:
            continue
        title = board.blocks.get(part.ref)
        if supply == "开关电源":
            # In a boost converter, the catch diode connects SW to the output rail.
            switch = next((pad.net for name,pad in pads if name in ("SW","LX","PHASE")), "")
            for diode in board.parts.values():
                if not re.fullmatch(r"D\d+[A-Z]?",diode.ref,re.I) or (title and board.blocks.get(diode.ref)!=title):
                    continue
                anode = next((pad for pad in diode.pads if diode.pins.get(pad.pin, "").upper() in ("A","ANODE")),None)
                cathode = next((pad for pad in diode.pads if diode.pins.get(pad.pin, "").upper() in ("K","CATHODE")),None)
                if switch and anode and cathode and anode.net == switch and cathode.net and cathode.net not in inputs:
                    outputs.add(cathode.net)

        def ports(rails):
            return [(cap,pad) for cap in cap_parts
                    if (not title or board.blocks.get(cap.ref)==title) and any(p.net in rails for p in cap.pads)
                    for pad in cap.pads if any(pad.net==g.net for g in ground) and
                    (title or min(distance(centroid(pad),centroid(g)) for g in ground)*.0254<=8)]

        input_ports = ports(inputs)
        output_ports = ports(outputs-inputs)
        candidates = [(nearest_ground_via(board,pad),cap,pad) for cap,pad in input_ports+output_ports if not pad.through]
        far = [(gap,cap,pad) for gap,cap,pad in candidates if gap > GROUND_VIA_MM]
        if far:
            _, _, worst = max(far,key=lambda item:item[0])
            names = "、".join(f"{cap.ref}({gap:.2f} 毫米)" if gap<inf else f"{cap.ref}(无孔)" for gap,cap,_ in far)
            yield Finding("ground","电源滤波电容地孔偏远",f"{part.ref} · {names}",centroid(worst),refs=[p.id for _,_,p in far])
        routes = [(distance(centroid(g),centroid(pad)),g,cap,pad) for g in ground for cap,pad in output_ports if g.net==pad.net]
        if not routes:
            continue
        size, g, cap, pad = min(routes,key=lambda item:item[0])
        a,b = centroid(g),centroid(pad)
        if size*.0254 > 8:
            yield Finding("ground","电源输出回流距离偏长",f"{part.ref} → {cap.ref} · 地端相距 {size*.0254:.2f} 毫米",a,refs=[g.id,pad.id])
        # A continuous gap must remain on both the component layer and its reference.
        layers = (g.layer, *reference_layers(g.layer))
        if planes is not None and not any(net == g.net for layer in layers for net,_ in planes.get(layer,())):
            continue
        count = max(1, int(size*.0254/.15)+1)
        best = run = 0
        end = 0
        for i in range(count):
            if g.net in ground_at(between(a,b,(i+.5)/count), layers):
                run = 0
            else:
                run += 1
                if run > best:
                    best, end = run, i+1
        gap = size*.0254*best/count
        if gap >= 1:
            yield Finding("ground","电源输出回流疑似被分割",f"{part.ref}.{g.pin} → {cap.ref}.{pad.pin} · 连续缺地约 {gap:.2f} 毫米",
                          between(a,b,(end-best/2)/count),refs=[g.id,pad.id])


def inspect_ground(board: Board, notices=None):
    findings=[]; planes=ground_planes(board)
    active=board.copper_stack()
    regions=[s for s in board.shapes if s.kind=="禁区"]
    domains={net for groups in planes.values() for net,_ in groups}|{p.net for part in board.parts.values() for p in part.pads if is_ground(p.net)}
    if len(domains)>1:
        links=[p for p in board.parts.values() if len({q.net for q in p.pads if is_ground(q.net)})>1]
        if not links:
            findings.append(Finding("ground","多地系统未发现桥接器件"," / ".join(sorted(domains))+" · 请核对单点汇接与网桥",board.bounds.vertices[0]))
        if len(links)>1:
            findings.append(Finding("ground","多地可能出现多点搭接", "候选："+"、".join(p.ref for p in links),links[0].at))
    def ground_at(point, layers):
        return {net for layer in layers for net,rings in planes.get(layer,())
                if sum(box.contains(point) and inside(point,ring) for box,ring in rings)%2}
    adjacent = {layer: tuple(n for j,n in enumerate(active) if abs(i-j)==1)
                for i,layer in enumerate(active)}
    def reference_layers(layer):
        return adjacent.get(layer, ())

    missing = set()
    if planes:
        worst = {}
        rails = supply_nets(board)
        for s in board.shapes:
            if s.kind not in ("走线","圆弧") or not s.net or is_ground(s.net) or is_power(s.net) or s.net in rails:
                continue
            groups = [group for layer in reference_layers(s.layer) for group in planes.get(layer,())]
            if not groups:
                missing.add(s.layer)
                continue
            for gap,at,left,right in reference_gaps(s, groups):
                rank = (left != right, gap)
                if s.net in worst and worst[s.net][0] >= rank:
                    continue
                detail = f"{s.net} · 走线层 {s.layer}"
                if gap > 1e-6:
                    measured = f"{gap:.2f}" if gap >= .01 else "小于 0.01"
                    detail += f" · 相邻层地覆铜连续缺口 {measured} 毫米"
                if left != right:
                    detail += f" · 地网变化 {left} → {right}"
                worst[s.net] = rank, Finding("ground","信号线疑似跨回流分割",detail,at,refs=[s.id])
        findings.extend(item for _,item in worst.values())
    for kind,part,pad in ground_via_targets(board):
        if kind == "ground" and (gap := nearest_ground_via(board,pad)) > GROUND_VIA_MM:
            measured = f"最近 {gap:.2f} 毫米" if gap < inf else "未找到同网过孔"
            findings.append(Finding("ground","稳压器地端过孔偏远",f"{part.ref}.{pad.pin} · {pad.net} · {measured}",centroid(pad),refs=[pad.id]))
    for p in board.parts.values():
        if component_role(p) != "电源模块" and not regulator(p) and not re.search(r"(?:\b(?:LDO|DCDC|DC.DC|BUCK|BOOST)\b|(?:SY808|MT3608|TLV75|LP590|AMS1117|AP2112|MP1584|TPS62|RT80|XC62|LM2596))",p.name,re.I):
            continue
        b=Box.enclosing([v for q in p.pads for v in q.points]) if p.pads else Box.enclosing([p.at]).inflate(30)
        points=[(b.left+(b.right-b.left)*i/6,b.bottom+(b.top-b.bottom)*j/6) for i in range(7) for j in range(7)]
        layers = reference_layers(p.layer)
        details = []
        if any(layer in planes for layer in layers):
            grounds = {pad.net for pad in p.pads if is_ground(pad.net)}
            samples = [ground_at(q,layers) for q in points]
            covered = sum(bool(nets & grounds if grounds else nets) for nets in samples)/len(samples)
            if covered < .8:
                domain = "/".join(sorted(grounds)) or "地"
                details.append(f"相邻层 {domain} 覆铜采样覆盖 {covered:.0%}")
        else:
            missing.add(p.layer)
        if any(r.box.intersects(b) for r in regions):
            details.append("附近存在约束区域")
        if details:
            findings.append(Finding("ground","电源模块下方回流需复核"," · ".join([p.ref,p.name,*details]),p.at))
    if planes:
        findings.extend(module_return_paths(board,ground_at,reference_layers,planes))
        if missing and notices is not None:
            notices.append("层 "+"、".join(map(str,sorted(missing)))+" 未读取到相邻层地覆铜，无法判断该层参考平面连续性。")
    analog=[p for p in board.parts.values() if any(re.search(r"^(?:AGND|AVDD)",x.net,re.I) for x in p.pads)]
    noisy=[p for p in board.parts.values() if re.match(r"L\d",p.ref,re.I) or any(re.search(r"^(?:PGND|SW|LX)$",x.net,re.I) for x in p.pads)]
    for a in analog:
        candidates=[b for b in noisy if a is not b and distance(a.at,b.at)<180]
        if candidates:
            b=min(candidates,key=lambda b:distance(a.at,b.at)); findings.append(Finding("ground","模拟区邻近功率器件",f"{a.ref} / {b.ref} · 中心距 {distance(a.at,b.at)*.0254:.2f} 毫米",a.at))
    return findings


def inspect(board: Board, *, decouple_mm: float=5, pair_mm: float=2, angle: float=91):
    issues=[]; double=set()
    designators=[s for s in board.shapes if designator(s)]
    silk_conflicts = dict(pad=0, text=0, edge=0, orientation=0)
    for s in (designators or [x for x in board.shapes if x.kind=="文本"]):
        if designators:
            pads, texts, outside = designator_conflicts(board,s,s.box)
            for key,hits,title in (("pad",pads,"位号与焊盘间距不足"),("text",texts,"位号与丝印文字重叠")):
                for other in hits:
                    pair=tuple(sorted((s.id,other.id)))
                    if pair not in double:
                        double.add(pair); silk_conflicts[key]+=1
                        issues.append(Finding("silk",title,f"{s.name} · {other.name or other.pin}",s.points[0],refs=[s.id,other.id]))
            if outside:
                silk_conflicts["edge"]+=1
                issues.append(Finding("silk","位号距板边不足",f"{s.name} · 目标 ≥ {SILK_EDGE_MIL} mil",s.points[0],refs=[s.id]))
            if min(s.angle%360,(-s.angle)%360) > .01:
                silk_conflicts["orientation"]+=1
                issues.append(Finding("silk","位号方向未统一",s.name,s.points[0],refs=[s.id]))
        else:
            hits=[x for x in silk_hits(board,s,s.box) if tuple(sorted((s.id,x.id))) not in double]
            if hits:
                double.update(tuple(sorted((s.id,x.id))) for x in hits)
                issues.append(Finding("silk","丝印间距不足",f"{s.name} · 与 {len(hits)} 个对象重叠或过近（包络估计）",s.points[0],refs=[s.id,*[x.id for x in hits]]))
    issues.extend(Finding("corner", "多分支锐角或直角" if turn.branched else "直角或锐角",
                          f"{turn.first.net} · 转点夹角 {turn.angle:.1f}°", turn.point,
                          refs=[turn.first.id,turn.second.id]) for turn in cross_corners(board,angle))
    issues.extend(inspect_decoupling(board,decouple_mm/.0254))
    extra,pairs=inspect_pairs(board,pair_mm); issues.extend(extra)
    notices=[]
    issues.extend(inspect_ground(board, notices))
    components = [component_summary(p) for p in board.parts.values()]
    modules = [c for c in components if c["role"].endswith("模块")]
    if modules:
        pins = sum(len(c["power_inputs"]) for c in modules)
        notices.append(f"识别到 {len(modules)} 个模块、{pins} 个外部供电脚。模块内部去耦不可见，请按规格书核对外部滤波要求。")
    if board.ambiguous_refs:
        notices.append("原理图位号重复或唯一 ID 冲突，未采用对应页的引脚和功能框："+"、".join(board.ambiguous_refs))
    if not any(s.kind=="覆铜" and is_ground(s.net) for s in board.shapes): notices.append("未读取到地覆铜结果，跨分割检查覆盖有限。")
    if board.unreadable: notices.append(f"{board.unreadable} 个对象或封装未完全解析；自动变更仍需在 EDA 中复核。")
    if not board.outlines: notices.append("没有识别到闭合板框；自动变更仅预览，或跳过受影响的位置。")
    return dict(findings=[f.view() for f in issues],counts={k:sum(f.module==k for f in issues) for k in LABELS},pairs=pairs,notices=notices,components=components,
                designators=dict(visible=len(designators),conflicts=sum(silk_conflicts[k] for k in ("pad","text","edge")),**silk_conflicts))
