# Authors: see git history
#
# Copyright (c) 2026 Authors
# Licensed under the GNU GPL version 3.0 or later.  See the file LICENSE for details.

"""Turn a list of clicked points into a smooth Bézier path.

This is the curve model behind the Digitize Trace tool.  Every clicked point is
either a *corner* (left click) or a *curve* point (right click).  The user never
drags Bézier handles: they are computed from the neighbouring points.

* Between two corner points the path is a straight line.
* A curve point gets a tangent parallel to the line joining its neighbours
  (Catmull-Rom style).  The handle lengths are scaled by the distance to each
  neighbour, which keeps the curve from overshooting when points are unevenly
  spaced, and are tuned so that bends follow circular arcs.
* A corner point next to a curve point gets a handle pointing halfway towards
  that curve point's handle, so the curve leaves the corner naturally instead of
  starting with a straight stub.
"""

from __future__ import annotations

import math
from typing import List, Optional, Sequence, Tuple

CORNER = "corner"
SMOOTH = "smooth"

PointTuple = Tuple[float, float]
# A cubic Bézier segment: start, control 1, control 2, end
CubicSegment = Tuple[PointTuple, PointTuple, PointTuple, PointTuple]

# Handle length as a fraction of the distance to the neighbouring point, for an
# almost straight segment (see _handle_length).
TENSION = 1.0 / 3.0


class TracePoint:
    __slots__ = ("x", "y", "kind")

    def __init__(self, x: float, y: float, kind: str = CORNER):
        if kind not in (CORNER, SMOOTH):
            raise ValueError(f"unknown point kind: {kind}")
        self.x = float(x)
        self.y = float(y)
        self.kind = kind

    def as_tuple(self) -> PointTuple:
        return (self.x, self.y)

    def __repr__(self) -> str:
        return f"TracePoint({self.x:g}, {self.y:g}, {self.kind!r})"


def _sub(a: PointTuple, b: PointTuple) -> PointTuple:
    return (a[0] - b[0], a[1] - b[1])


def _add(a: PointTuple, b: PointTuple) -> PointTuple:
    return (a[0] + b[0], a[1] + b[1])


def _mul(a: PointTuple, f: float) -> PointTuple:
    return (a[0] * f, a[1] * f)


def _length(a: PointTuple) -> float:
    return math.hypot(a[0], a[1])


def _lerp(a: PointTuple, b: PointTuple, t: float) -> PointTuple:
    return (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t)


def _dedupe(points: Sequence[TracePoint], closed: bool) -> List[TracePoint]:
    """Drop consecutive points that sit on top of each other (double clicks)."""
    result: List[TracePoint] = []
    for point in points:
        if result and _length(_sub(point.as_tuple(), result[-1].as_tuple())) < 1e-9:
            # keep the "stronger" intent: a corner wins over a curve point
            if point.kind == CORNER:
                result[-1].kind = CORNER
            continue
        result.append(TracePoint(point.x, point.y, point.kind))
    if closed and len(result) > 1 and _length(_sub(result[0].as_tuple(), result[-1].as_tuple())) < 1e-9:
        if result[-1].kind == CORNER:
            result[0].kind = CORNER
        result.pop()
    return result


def _handle_length(unit_tangent: PointTuple, chord: PointTuple) -> float:
    """Handle length that makes the segment follow a circular arc.

    For an arc whose tangent makes the angle a with its chord, the ideal Bézier
    handle is chord / (3 * cos(a/2)^2).  That is 1/3 of the chord for nearly
    straight segments and grows for tighter bends, so a few curve points around
    a circle give a round circle instead of a rounded square.
    """
    chord_length = _length(chord)
    if chord_length < 1e-9:
        return 0.0
    cos_a = (unit_tangent[0] * chord[0] + unit_tangent[1] * chord[1]) / chord_length
    # bends of more than 90 degrees per segment get the 90 degree value
    cos_a = max(0.0, min(1.0, cos_a))
    return chord_length * TENSION * 2.0 / (1.0 + cos_a)


def clean_points(points: Sequence[TracePoint], closed: bool = False) -> List[TracePoint]:
    """The points the curve is really built from (double clicks removed).

    Segment i of build_segments() runs from point i to point i + 1 of this list.
    """
    return _dedupe(points, closed)


def _smooth_handles(points: List[TracePoint], closed: bool) -> List[Optional[Tuple[PointTuple, PointTuple]]]:
    """Return (handle_in, handle_out) for every curve point, None for corners and open ends."""
    count = len(points)
    handles: List[Optional[Tuple[PointTuple, PointTuple]]] = [None] * count

    for i, point in enumerate(points):
        if point.kind != SMOOTH:
            continue
        if not closed and (i == 0 or i == count - 1):
            # an open path has nowhere to go beyond its end points
            continue

        here = point.as_tuple()
        prev = points[(i - 1) % count].as_tuple()
        nxt = points[(i + 1) % count].as_tuple()

        direction = _sub(nxt, prev)
        dir_length = _length(direction)
        if dir_length < 1e-9:
            # neighbours coincide (a hairpin): fall back to the perpendicular-free direction
            direction = _sub(nxt, here)
            dir_length = _length(direction)
            if dir_length < 1e-9:
                continue
        unit = _mul(direction, 1.0 / dir_length)

        handle_out = _add(here, _mul(unit, _handle_length(unit, _sub(nxt, here))))
        handle_in = _sub(here, _mul(unit, _handle_length(unit, _sub(here, prev))))
        handles[i] = (handle_in, handle_out)

    return handles


def build_segments(points: Sequence[TracePoint], closed: bool = False) -> List[CubicSegment]:
    """Compute cubic Bézier segments that pass through all points."""
    pts = _dedupe(points, closed)
    count = len(pts)
    if count < 2:
        return []
    if closed and count == 2:
        # a "closed" shape of two points is just a line there and back
        closed = False

    handles = _smooth_handles(pts, closed)
    segment_count = count if closed else count - 1
    segments: List[CubicSegment] = []

    for i in range(segment_count):
        j = (i + 1) % count
        start = pts[i].as_tuple()
        end = pts[j].as_tuple()

        start_handles = handles[i]
        end_handles = handles[j]
        start_handle = start_handles[1] if start_handles is not None else None
        end_handle = end_handles[0] if end_handles is not None else None

        if start_handle is None and end_handle is None:
            # straight line, expressed as a cubic so every segment has the same shape
            c1 = _lerp(start, end, 1.0 / 3.0)
            c2 = _lerp(start, end, 2.0 / 3.0)
        elif start_handle is None:
            assert end_handle is not None
            c2 = end_handle
            c1 = _lerp(start, end_handle, 0.5)
        elif end_handle is None:
            c1 = start_handle
            c2 = _lerp(end, start_handle, 0.5)
        else:
            c1 = start_handle
            c2 = end_handle

        segments.append((start, c1, c2, end))

    return segments


def _fmt(value: float) -> str:
    text = f"{value:.4f}".rstrip("0").rstrip(".")
    return "0" if text in ("-0", "") else text


def segments_to_svg_d(segments: Sequence[CubicSegment], closed: bool = False) -> str:
    if not segments:
        return ""
    parts = [f"M {_fmt(segments[0][0][0])},{_fmt(segments[0][0][1])}"]
    for _start, c1, c2, end in segments:
        parts.append(f"C {_fmt(c1[0])},{_fmt(c1[1])} {_fmt(c2[0])},{_fmt(c2[1])} {_fmt(end[0])},{_fmt(end[1])}")
    if closed:
        parts.append("Z")
    return " ".join(parts)


def node_types(points: Sequence[TracePoint], closed: bool = False) -> str:
    """Inkscape node types (sodipodi:nodetypes) so the node editor keeps curve points smooth."""
    pts = _dedupe(points, closed)
    types = []
    for i, point in enumerate(pts):
        is_open_end = not closed and (i == 0 or i == len(pts) - 1)
        types.append("s" if point.kind == SMOOTH and not is_open_end else "c")
    if closed and types:
        # the closing segment ends on the first node again
        types.append(types[0])
    return "".join(types)


def _cubic_point(segment: CubicSegment, t: float) -> PointTuple:
    p0, p1, p2, p3 = segment
    mt = 1.0 - t
    a = mt * mt * mt
    b = 3 * mt * mt * t
    c = 3 * mt * t * t
    d = t * t * t
    return (a * p0[0] + b * p1[0] + c * p2[0] + d * p3[0],
            a * p0[1] + b * p1[1] + c * p2[1] + d * p3[1])


def flatten(segments: Sequence[CubicSegment], tolerance: float = 0.25) -> List[PointTuple]:
    """Approximate the Bézier segments with a polyline.

    tolerance is roughly the largest allowed distance between the curve and the
    polyline, in the same units as the points.
    """
    if not segments:
        return []
    result: List[PointTuple] = [segments[0][0]]
    for segment in segments:
        p0, p1, p2, p3 = segment
        # the control polygon is never shorter than the curve: use it to pick a step count
        control_length = _length(_sub(p1, p0)) + _length(_sub(p2, p1)) + _length(_sub(p3, p2))
        chord = _length(_sub(p3, p0))
        if control_length - chord < 1e-6:
            result.append(p3)
            continue
        steps = max(2, min(200, int(math.ceil(math.sqrt(control_length / max(tolerance, 1e-6)) * 1.5))))
        for k in range(1, steps + 1):
            result.append(_cubic_point(segment, k / steps))
    return result
