import math

from lib.utils.trace_spline import (CORNER, SMOOTH, TracePoint, build_segments,
                                    flatten, node_types, segments_to_svg_d)


def _collinear(a, b, c, tol=1e-9):
    return abs((b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])) < tol


def test_corners_give_straight_lines():
    points = [TracePoint(0, 0, CORNER), TracePoint(10, 0, CORNER), TracePoint(10, 10, CORNER)]
    segments = build_segments(points)
    assert len(segments) == 2
    for start, c1, c2, end in segments:
        assert _collinear(start, end, c1)
        assert _collinear(start, end, c2)


def test_curve_point_passes_through_and_is_smooth():
    points = [TracePoint(0, 0, CORNER), TracePoint(10, 10, SMOOTH), TracePoint(20, 0, CORNER)]
    segments = build_segments(points)
    assert len(segments) == 2
    # the curve passes exactly through the clicked point
    assert segments[0][3] == (10, 10)
    assert segments[1][0] == (10, 10)
    # incoming and outgoing handles are collinear with the point: no kink
    assert _collinear(segments[0][2], (10, 10), segments[1][1])
    # the top of the arch is horizontal, like Hatch
    assert segments[0][2][1] == 10 and segments[1][1][1] == 10


def test_closed_all_smooth_is_round():
    # four curve points on a circle of radius 10 should give a near circle
    points = [TracePoint(10, 0, SMOOTH), TracePoint(0, 10, SMOOTH),
              TracePoint(-10, 0, SMOOTH), TracePoint(0, -10, SMOOTH)]
    segments = build_segments(points, closed=True)
    assert len(segments) == 4
    for x, y in flatten(segments, tolerance=0.01):
        assert abs(math.hypot(x, y) - 10) < 0.05


def test_closed_shape_returns_to_start():
    points = [TracePoint(0, 0, CORNER), TracePoint(10, 0, SMOOTH), TracePoint(5, 8, CORNER)]
    segments = build_segments(points, closed=True)
    assert len(segments) == 3
    assert segments[-1][3] == (0, 0)
    d = segments_to_svg_d(segments, closed=True)
    assert d.startswith("M 0,0 C") and d.endswith("Z")


def test_duplicate_clicks_are_ignored():
    points = [TracePoint(0, 0, CORNER), TracePoint(0, 0, SMOOTH), TracePoint(5, 5, SMOOTH),
              TracePoint(5, 5, CORNER), TracePoint(9, 0, CORNER)]
    segments = build_segments(points)
    assert len(segments) == 2
    # the doubled point became a corner, so the second segment is a straight line
    start, c1, c2, end = segments[1]
    assert _collinear(start, end, c1)


def test_open_end_curve_points_and_too_few_points():
    assert build_segments([TracePoint(1, 1, SMOOTH)]) == []
    segments = build_segments([TracePoint(0, 0, SMOOTH), TracePoint(10, 0, SMOOTH)])
    assert len(segments) == 1


def test_node_types():
    points = [TracePoint(0, 0, SMOOTH), TracePoint(5, 5, SMOOTH), TracePoint(9, 0, CORNER)]
    assert node_types(points) == "csc"
    assert node_types(points, closed=True) == "sscs"


def test_flatten_follows_curve():
    points = [TracePoint(0, 0, CORNER), TracePoint(10, 10, SMOOTH), TracePoint(20, 0, CORNER)]
    polyline = flatten(build_segments(points), tolerance=0.1)
    assert polyline[0] == (0, 0)
    assert polyline[-1] == (20, 0)
    assert (10, 10) in polyline
    assert len(polyline) > 10
