# Authors: see git history
#
# Copyright (c) 2026 Authors
# Licensed under the GNU GPL version 3.0 or later.  See the file LICENSE for details.

"""Read traced shapes back from the document and write them into it.

Every traced path carries its clicked points (inkstitch:digitize_trace), so the
tool can show and edit it again later.  The points are stored in the path's own
coordinate system, which keeps them valid when the path or its group is moved.
"""

from __future__ import annotations

import json
import re
from itertools import chain
from typing import Callable, Iterable, List, Optional, Sequence, Set, Tuple

import inkex
from shapely import geometry as shgeo
from shapely.geometry.base import JOIN_STYLE

from ..elements.utils.stroke_to_satin import (convert_path_to_satin,
                                              set_first_node)
from ..i18n import _
from ..svg import PIXELS_PER_MM, get_correction_transform, get_node_transform
from ..svg.tags import INKSCAPE_LABEL, SODIPODI_NODETYPES
from ..utils.trace_spline import (CORNER, SMOOTH, CubicSegment, TracePoint,
                                  flatten, node_types, segments_to_svg_d)
from .attributes import TRACE_DATA, TRACE_GROUP
from .image import ImagePlacement
from .shapes import STITCH_TYPES, TracedShape, TracePart, get_stitch_type

# the visible outline width of running stitch and satin rails, in document px
LINE_WIDTH = 1.0
DATA_VERSION = 1

# attributes that decide the stitch type; replaced when the stitch type changes
STITCH_TYPE_ATTRIBUTES = [inkex.addNS(name, 'inkstitch') for name in
                          ("satin_column", "stroke_method", "bean_stitch_repeats", "fill_method")]

Point = Tuple[float, float]
PointMapper = Callable[[Point], Point]


# --------------------------------------------------------------------- geometry

def _map_segments(segments: Sequence[CubicSegment], mapper: PointMapper) -> List[CubicSegment]:
    # Bézier curves survive affine transforms, so transforming the control points is exact
    result = []
    for segment in segments:
        p0, p1, p2, p3 = (mapper(point) for point in segment)
        result.append((p0, p1, p2, p3))
    return result


def _filtered_rungs(rails, rungs):
    """Keep only rungs that cross both rails exactly once (same as Stroke to Satin)."""
    rails_geometry = shgeo.MultiLineString(rails)
    filtered = []
    for rung in shgeo.MultiLineString(rungs).geoms:
        intersection = rung.intersection(rails_geometry)
        if intersection.geom_type == "MultiPoint" and len(intersection.geoms) == 2:
            filtered.append(list(rung.coords))
    return filtered


def _polyline_d(polylines) -> str:
    d = []
    for polyline in polylines:
        d.append("M " + " ".join("%.4f,%.4f" % (x, y) for x, y in polyline))
    return " ".join(d)


def _satin_d(document_segments: List[CubicSegment], closed: bool, width_px: float,
             to_local: PointMapper) -> Optional[str]:
    centerline = flatten(document_segments, tolerance=0.1)
    if closed and centerline[0] != centerline[-1]:
        centerline.append(centerline[0])
    paths = [centerline]
    if closed:
        set_first_node(paths, width_px)
    style_args = {'join_style': JOIN_STYLE.mitre, 'mitre_limit': 4.0}
    satin = convert_path_to_satin(paths[0], width_px, style_args)
    if satin is None:
        return None
    rails, rungs = list(satin)
    rungs = _filtered_rungs(rails, rungs)
    return _polyline_d([to_local(point) for point in line] for line in chain(rails, rungs))


# ------------------------------------------------------------------ writing

def _local_mapper(node_or_parent) -> PointMapper:
    """Maps document px to the coordinate system of paths placed in/at this node."""
    inverse = -get_node_transform(node_or_parent)

    def mapper(point: Point) -> Point:
        result = inverse.apply_to_point(point)
        return (result.x, result.y)
    return mapper


def _set_style(node, shape: TracedShape, is_new: bool):
    stitch_type = get_stitch_type(shape.stitch_type)
    style = inkex.Style() if is_new else node.style
    if stitch_type.closed:
        style['fill'] = shape.color
        style['stroke'] = 'none'
        # holes show as holes in Inkscape whichever way they were traced
        style['fill-rule'] = 'evenodd'
    else:
        style['fill'] = 'none'
        style['stroke'] = shape.color
        if is_new or 'stroke-width' not in style:
            style['stroke-width'] = f"{LINE_WIDTH}px"
    node.style = style


def _set_stitch_type(node, shape: TracedShape):
    for attribute in STITCH_TYPE_ATTRIBUTES:
        node.attrib.pop(attribute, None)

    key = shape.stitch_type
    if key == "satin_column":
        node.set("inkstitch:satin_column", "true")
    elif key in ("running_stitch", "bean_stitch"):
        node.set("inkstitch:stroke_method", "running_stitch")
        if key == "bean_stitch":
            node.set("inkstitch:bean_stitch_repeats", "1")
    elif key in ("tatami_fill", "contour_fill"):
        node.set("inkstitch:fill_method", key)


def _points_data(points, to_local_from_pixel) -> list:
    data = []
    for point in points:
        x, y = to_local_from_pixel(point.as_tuple())
        data.append([round(x, 4), round(y, 4), "s" if point.kind == SMOOTH else "c"])
    return data


def _trace_data(node_id: str, image_id: str, shape: TracedShape, to_local_from_pixel: PointMapper) -> str:
    data = {
        "v": DATA_VERSION,
        "id": node_id,
        "img": image_id,
        "type": shape.stitch_type,
        "color": shape.color,
        "w": round(shape.width_mm, 3),
        "closed": shape.closed,
        "pts": _points_data(shape.points, to_local_from_pixel),
    }
    if shape.parts:
        data["parts"] = [{"closed": part.closed, "pts": _points_data(part.points, to_local_from_pixel)}
                         for part in shape.parts]
    return json.dumps(data, separators=(",", ":"))


def write_shape(node, shape: TracedShape, placement: ImagePlacement, to_local: PointMapper,
                is_new: bool) -> bool:
    """Write the shape's geometry and settings into node.  Returns False if it can't be built."""
    shape.clean()
    if not shape.is_valid():
        return False

    if shape.stitch_type == "satin_column":
        document_segments = _map_segments(shape.segments(), placement.to_document)
        d = _satin_d(document_segments, shape.is_closed, shape.width_mm * PIXELS_PER_MM, to_local)
        if d is None:
            return False
        node.attrib.pop(SODIPODI_NODETYPES, None)
    else:
        # every outline becomes a subpath: holes of a fill, or the lines of a running stitch
        subpaths = []
        types = []
        for index, (points, closed) in enumerate(shape.loops()):
            segments = _map_segments(shape.segments(index), placement.to_document)
            subpaths.append(segments_to_svg_d(_map_segments(segments, to_local), closed))
            types.append(node_types(points, closed))
        d = " ".join(subpaths)
        node.set(SODIPODI_NODETYPES, "".join(types))

    node.set('d', d)
    _set_style(node, shape, is_new)
    if is_new or shape.stitch_type != shape.loaded_stitch_type:
        _set_stitch_type(node, shape)

    def to_local_from_pixel(point: Point) -> Point:
        return to_local(placement.to_document(point))

    node.set(TRACE_DATA, _trace_data(node.get_id(), placement.image_id, shape, to_local_from_pixel))
    return True


LABEL_PATTERN = re.compile(r"^\d+: ")


def _label(node, number: int, shape: TracedShape, is_new: bool):
    # keep labels the user wrote themselves
    label = node.get(INKSCAPE_LABEL) or ""
    if is_new or not label or LABEL_PATTERN.match(label):
        node.set(INKSCAPE_LABEL, f"{number}: {shape.describe()}")


def apply_traced_shapes(svg, shapes: Sequence[TracedShape], loaded_ids: Iterable[str],
                        placement: ImagePlacement, make_id: Callable[[str], str]) -> bool:
    """Bring the document in line with the shapes from the tracing window.

    * new shapes are added to the traced group above the picture
    * reloaded shapes that were changed are rewritten in place, keeping any other
      Ink/Stitch settings they have
    * reloaded shapes that were deleted in the window are removed
    * untouched shapes are left alone (only their order may change)

    Returns True if the document changed.
    """
    changed = _delete_removed(svg, shapes, loaded_ids)
    target = _find_target_group(svg, shapes, placement)
    created_group = None

    for number, shape in enumerate(shapes, start=1):
        node = svg.getElementById(shape.source_id) if shape.source_id else None
        if node is not None:
            if shape.is_modified:
                if write_shape(node, shape, placement, _local_mapper(node), is_new=False):
                    _label(node, number, shape, is_new=False)
                    changed = True
            if target is not None and node.getparent() is target:
                # keep the stitch order of the list
                target.append(node)
            continue

        if target is None:
            target = created_group = _new_group(svg, placement, make_id)
        node = inkex.PathElement()
        node.set('id', make_id("trace"))
        if write_shape(node, shape, placement, _local_mapper(target), is_new=True):
            _label(node, number, shape, is_new=True)
            target.append(node)
            changed = True

    return _remove_empty_group(target, created_group) or changed


def _delete_removed(svg, shapes: Sequence[TracedShape], loaded_ids: Iterable[str]) -> bool:
    """Remove the paths of reloaded shapes that were deleted in the window."""
    changed = False
    keep: Set[str] = {shape.source_id for shape in shapes if shape.source_id}
    for node_id in set(loaded_ids) - keep:
        node = svg.getElementById(node_id)
        if node is not None:
            node.delete()
            changed = True
    return changed


def _remove_empty_group(target, created_group) -> bool:
    if created_group is not None and len(created_group) == 0:
        created_group.delete()
    elif target is not None and len(target) == 0 and target.get(TRACE_GROUP):
        target.delete()
        return True
    return False


def _find_target_group(svg, shapes, placement: ImagePlacement):
    for shape in shapes:
        if shape.source_id:
            node = svg.getElementById(shape.source_id)
            if node is not None:
                parent = node.getparent()
                if parent is not None and parent.get(TRACE_GROUP) == placement.image_id:
                    return parent
    return None


def _new_group(svg, placement: ImagePlacement, make_id: Callable[[str], str]):
    image = placement.node
    group = inkex.Group()
    group.set('id', make_id("traced"))
    group.set(INKSCAPE_LABEL, _("Traced shapes"))
    group.set(TRACE_GROUP, placement.image_id)
    group.set('transform', get_correction_transform(image))
    parent = image.getparent()
    parent.insert(parent.index(image) + 1, group)
    return group


def shapes_to_svg_group(shapes: Sequence[TracedShape], placement: ImagePlacement,
                        make_id: Callable[[str], str]):
    """Add new shapes above the picture and return the group (None if nothing was added)."""
    before = {id(group) for group in placement.node.getparent()}
    apply_traced_shapes(placement.node.getroottree().getroot(), shapes, [], placement, make_id)
    for group in placement.node.getparent():
        if id(group) not in before and group.get(TRACE_GROUP):
            return group
    return None


# ------------------------------------------------------------------ reading

def _color_from_style(node, stitch_type_key: str, fallback: str) -> str:
    stitch_type = get_stitch_type(stitch_type_key)
    value = node.style.get('fill' if stitch_type.closed else 'stroke')
    try:
        color = inkex.Color(value)
        if value and value != 'none':
            return str(color.to_rgb()).lower()
    except (inkex.colors.ColorError, TypeError, ValueError):
        pass
    return fallback


def _pixel_mapper(node, placement: ImagePlacement) -> PointMapper:
    to_document = get_node_transform(node)

    def mapper(point: Point) -> Point:
        document_point = to_document.apply_to_point(point)
        return placement.to_pixel((document_point.x, document_point.y))
    return mapper


def _read_points(raw_points, to_pixel: PointMapper) -> List[TracePoint]:
    points = []
    for x, y, kind in raw_points:
        pixel = to_pixel((float(x), float(y)))
        points.append(TracePoint(pixel[0], pixel[1], SMOOTH if kind == "s" else CORNER))
    return points


def load_traced_shapes(svg, placement: ImagePlacement) -> List[TracedShape]:
    """All shapes traced from this picture earlier, in document order."""
    shapes = []
    valid_types = {stitch_type.key for stitch_type in STITCH_TYPES}
    for node in svg.iter():
        raw = node.get(TRACE_DATA) if isinstance(node.tag, str) else None
        if not raw:
            continue
        try:
            data = json.loads(raw)
            # copied settings (e.g. Duplicate Params) carry another path's id: skip those
            if data.get("img") != placement.image_id or data.get("id") != node.get_id():
                continue
            stitch_type = data.get("type") if data.get("type") in valid_types else "path_only"
            to_pixel = _pixel_mapper(node, placement)
            points = _read_points(data["pts"], to_pixel)
            parts = [TracePart(_read_points(part["pts"], to_pixel), bool(part.get("closed", True)))
                     for part in data.get("parts", [])]
        except (ValueError, TypeError, KeyError, AttributeError):
            continue

        shape = TracedShape(stitch_type,
                            _color_from_style(node, stitch_type, data.get("color") or "#000000"),
                            float(data.get("w", 3.0)), points, bool(data.get("closed", False)), parts)
        if not shape.is_valid():
            continue
        shape.mark_loaded(node.get_id())
        shapes.append(shape)
    return shapes
