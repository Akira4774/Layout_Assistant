"""Small geometry primitives, in PCB file mil units with positive Y up."""
from __future__ import annotations

from dataclasses import dataclass
from math import atan2, ceil, cos, floor, hypot, pi, radians, sin, tan

Point = tuple[float, float]


def distance(a: Point, b: Point) -> float:
    return hypot(a[0] - b[0], a[1] - b[1])


def turn(p: Point, degrees: float) -> Point:
    c, s = cos(radians(degrees)), sin(radians(degrees))
    return (p[0] * c - p[1] * s, p[0] * s + p[1] * c)


def offset(p: Point, q: Point) -> Point:
    return (p[0] + q[0], p[1] + q[1])


def between(a: Point, b: Point, t: float) -> Point:
    return (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t)


def projection(p: Point, a: Point, b: Point) -> float:
    dx, dy = b[0] - a[0], b[1] - a[1]
    return max(0, min(1, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / (dx*dx + dy*dy))) if a != b else 0


def point_segment(p: Point, a: Point, b: Point) -> float:
    return distance(p, between(a, b, projection(p, a, b)))


def cross(a: Point, b: Point, c: Point) -> float:
    return (b[0]-a[0])*(c[1]-a[1]) - (b[1]-a[1])*(c[0]-a[0])


def separation(a: Point, b: Point, c: Point, d: Point) -> float:
    if cross(a,b,c)*cross(a,b,d) < 0 and cross(c,d,a)*cross(c,d,b) < 0:
        return 0
    return min(point_segment(a,c,d), point_segment(b,c,d), point_segment(c,a,b), point_segment(d,a,b))


@dataclass(frozen=True)
class Box:
    left: float
    bottom: float
    right: float
    top: float

    @classmethod
    def enclosing(cls, points):
        xs, ys = zip(*points)
        return cls(min(xs), min(ys), max(xs), max(ys))

    def inflate(self, mil: float) -> Box:
        return Box(self.left-mil, self.bottom-mil, self.right+mil, self.top+mil)

    def intersects(self, other: Box) -> bool:
        return self.left <= other.right and self.right >= other.left and self.bottom <= other.top and self.top >= other.bottom

    def contains(self, p: Point) -> bool:
        return self.left <= p[0] <= self.right and self.bottom <= p[1] <= self.top

    @property
    def vertices(self) -> tuple[Point, ...]:
        return ((self.left,self.bottom),(self.right,self.bottom),(self.right,self.top),(self.left,self.top))


def edges(points):
    return zip(points, (*points[1:], points[0]))


def inside(p: Point, ring: list[Point] | tuple[Point, ...]) -> bool:
    if not ring:
        return False
    x,y = p
    hit = False
    for a,b in edges(ring):
        if point_segment(p,a,b) < 1e-7:
            return True
        if (a[1] > y) != (b[1] > y) and x < (b[0]-a[0])*(y-a[1])/(b[1]-a[1])+a[0]:
            hit = not hit
    return hit


def curve(a: Point, b: Point, degrees: float) -> list[Point]:
    theta = radians(degrees)
    if abs(theta) < 1e-6 or abs(theta) >= 2*pi-1e-6 or a == b:
        return [a,b]
    m = between(a,b,.5)
    factor = .5 / tan(theta/2)
    center = (m[0] - (b[1]-a[1])*factor, m[1] + (b[0]-a[0])*factor)
    alpha = atan2(a[1]-center[1],a[0]-center[0])
    r = distance(a,center)
    count = max(2, ceil(abs(degrees)/5))
    return [a, *((center[0]+r*cos(alpha+theta*i/count),center[1]+r*sin(alpha+theta*i/count)) for i in range(1,count)), b]


def polygon_paths(raw) -> list[list[Point]]:
    """Flatten common rectangular, circular and L/ARC path forms."""
    if not isinstance(raw, list) or not raw:
        return []
    if isinstance(raw[0], list):
        return [ring for sub in raw for ring in polygon_paths(sub)]
    if raw[0] == "R" and len(raw) >= 6:
        x,y,w,h,rot = map(float,raw[1:6])
        r = min(abs(w)/2,abs(h)/2,abs(float(raw[6]))) if len(raw)>6 else 0
        if r:
            corners = ((r,-r,90), (r,-h+r,180), (w-r,-h+r,270), (w-r,-r,0)) if w>=0 and h>=0 else ()
            if corners:
                return [[offset((x,y),turn((cx+r*cos(radians(ang+i)),cy+r*sin(radians(ang+i))),rot)) for cx,cy,ang in corners for i in range(0,91,15)]]
        return [[offset((x,y),turn(p,rot)) for p in [(0,0),(w,0),(w,-h),(0,-h)]]]
    if raw[0] == "CIRCLE" and len(raw)>=4:
        x,y,r = map(float,raw[1:4]); return [[(x+r*cos(i*pi/24),y+r*sin(i*pi/24)) for i in range(48)]]
    if len(raw) < 2 or not all(isinstance(x,(int,float)) for x in raw[:2]):
        return []
    points = [tuple(raw[:2])]
    i = 2
    while i < len(raw):
        token = raw[i]
        if token == "L":
            i += 1
        elif token in ("ARC", "A") and i+3 < len(raw):
            sweep,x,y = raw[i+1:i+4]
            if not all(isinstance(v,(int,float)) for v in (sweep,x,y)):
                return []
            points.extend(curve(points[-1],(x,y),sweep)[1:]); i += 4
        elif isinstance(token,(int,float)) and i+1<len(raw) and isinstance(raw[i+1],(int,float)):
            points.append((token,raw[i+1])); i += 2
        else:
            return []
    return [points] if len(points)>=2 else []


class Grid:
    def __init__(self, size: float = 100):
        self.size = size
        self.cells: dict[tuple[int,int], set[int]] = {}
        self.entries: list[tuple[Box, object]] = []

    def _tiles(self, box: Box):
        return ((i,j) for i in range(floor(box.left/self.size),floor(box.right/self.size)+1)
                for j in range(floor(box.bottom/self.size),floor(box.top/self.size)+1))

    def add(self, box: Box, value):
        index = len(self.entries)
        self.entries.append((box,value))
        for cell in self._tiles(box):
            self.cells.setdefault(cell,set()).add(index)

    def find(self, box: Box):
        matched = set().union(*(self.cells.get(c, ()) for c in self._tiles(box)))
        return [v for i in sorted(matched) for b,v in [self.entries[i]] if b.intersects(box)]
