# Authors: see git history
#
# Copyright (c) 2026 Authors
# Licensed under the GNU GPL version 3.0 or later.  See the file LICENSE for details.

"""Data model for the Digitize Trace tool (no GUI or SVG code here)."""

from __future__ import annotations

from typing import List, Optional, Sequence, Tuple

from ..i18n import N_, _
from ..utils.trace_spline import (CubicSegment, TracePoint, build_segments,
                                  clean_points)

# what a stitch type does with extra outlines
LINE = "line"      # running stitch: every outline is stitched as a line
FILL = "fill"      # fills: extra outlines are holes
SATIN = "satin"    # satin columns: one outline only


class StitchType:
    def __init__(self, key: str, label: str, category: str = LINE):
        self.key = key
        # label is translated at display time, so keep the untranslated string here
        self.label = label
        self.category = category

    @property
    def closed(self) -> bool:
        # fills always need a closed outline
        return self.category == FILL

    @property
    def uses_width(self) -> bool:
        # satin columns need a width
        return self.category == SATIN


STITCH_TYPES: List[StitchType] = [
    StitchType("running_stitch", N_("Running stitch")),
    StitchType("bean_stitch", N_("Bean stitch (triple run)")),
    StitchType("satin_column", N_("Satin column"), SATIN),
    StitchType("tatami_fill", N_("Tatami fill"), FILL),
    StitchType("contour_fill", N_("Contour fill"), FILL),
    StitchType("path_only", N_("Path only (no stitch settings)")),
]


def get_stitch_type(key: str) -> StitchType:
    for stitch_type in STITCH_TYPES:
        if stitch_type.key == key:
            return stitch_type
    raise KeyError(key)


def stitch_type_label(key: str) -> str:
    return _(get_stitch_type(key).label)


def _distinct_count(points: Sequence[TracePoint]) -> int:
    return len({(round(p.x, 6), round(p.y, 6)) for p in points})


class TracePart:
    """An extra outline of a shape: a hole in a fill, or one more line of a running stitch."""

    def __init__(self, points: Optional[List[TracePoint]] = None, closed: bool = True):
        self.points: List[TracePoint] = list(points or [])
        self.closed = closed


class TracedShape:
    """One traced shape, in image pixel coordinates.

    The main outline is `points`; `parts` holds extra outlines (holes of a fill,
    further lines of a running stitch).  Shapes reloaded from the document
    remember which path they came from (source_id) and what they looked like
    then (loaded_signature), so untouched shapes are left exactly as they are.
    """

    def __init__(self, stitch_type: str = "running_stitch", color: str = "#000000",
                 width_mm: float = 3.0, points: Optional[List[TracePoint]] = None,
                 closed: bool = False, parts: Optional[List[TracePart]] = None):
        self.stitch_type = stitch_type
        self.color = color
        self.width_mm = width_mm
        self.points: List[TracePoint] = list(points or [])
        self.closed = closed
        self.parts: List[TracePart] = list(parts or [])

        # hidden in the tracing window only (still stitched)
        self.hidden = False

        self.source_id: Optional[str] = None
        self.loaded_stitch_type: Optional[str] = None
        self.loaded_signature: Optional[tuple] = None

    # ------------------------------------------------------------ outlines

    @property
    def category(self) -> str:
        return get_stitch_type(self.stitch_type).category

    @property
    def is_closed(self) -> bool:
        return self.closed or self.category == FILL

    def loop_count(self) -> int:
        return 1 + len(self.parts)

    def loop(self, index: int) -> Tuple[List[TracePoint], bool]:
        """Outline number index (0 is the main outline) and whether it is closed."""
        if index == 0:
            return self.points, self.is_closed
        part = self.parts[index - 1]
        return part.points, part.closed or self.category == FILL

    def loops(self, include_parts: Optional[bool] = None) -> List[Tuple[List[TracePoint], bool]]:
        """All outlines that are stitched.  Satin columns use the main outline only."""
        if include_parts is None:
            include_parts = self.category != SATIN
        count = self.loop_count() if include_parts else 1
        return [self.loop(index) for index in range(count)]

    def all_points(self) -> List[TracePoint]:
        points = list(self.points)
        for part in self.parts:
            points.extend(part.points)
        return points

    def translate(self, dx: float, dy: float):
        for point in self.all_points():
            point.x += dx
            point.y += dy

    def segments(self, index: int = 0) -> List[CubicSegment]:
        points, closed = self.loop(index)
        return build_segments(points, closed=closed)

    def clean(self):
        """Drop doubled points (so point i is where segment i starts) and broken extra outlines."""
        self.points = clean_points(self.points, self.is_closed)
        kept = []
        for index, part in enumerate(self.parts, start=1):
            points, closed = self.loop(index)
            part.points = clean_points(points, closed)
            if _distinct_count(part.points) >= (3 if closed else 2):
                kept.append(part)
        self.parts = kept

    def is_valid(self) -> bool:
        minimum = 3 if self.is_closed else 2
        return _distinct_count(self.points) >= minimum

    # ------------------------------------------------------------ reloading

    def signature(self) -> tuple:
        def points_signature(points):
            return tuple((round(p.x, 3), round(p.y, 3), p.kind) for p in points)
        return (
            points_signature(self.points), self.is_closed, self.stitch_type, self.color.lower(),
            round(self.width_mm, 3),
            tuple((points_signature(part.points), part.closed) for part in self.parts),
        )

    def mark_loaded(self, source_id: str):
        self.source_id = source_id
        self.loaded_stitch_type = self.stitch_type
        self.loaded_signature = self.signature()

    @property
    def is_modified(self) -> bool:
        return self.loaded_signature is None or self.signature() != self.loaded_signature

    def can_change_type_to(self, key: str) -> bool:
        """Shapes with extra outlines can't switch between line, fill and satin."""
        return not self.parts or get_stitch_type(key).category == self.category

    def describe(self) -> str:
        text = stitch_type_label(self.stitch_type)
        if get_stitch_type(self.stitch_type).uses_width:
            text += f" {self.width_mm:g} mm"
        if self.closed and not get_stitch_type(self.stitch_type).closed:
            text += " " + _("(closed)")
        if self.parts:
            if self.category == FILL:
                text += " + " + (_("1 hole") if len(self.parts) == 1 else _("%d holes") % len(self.parts))
            else:
                text += " + " + (_("1 line") if len(self.parts) == 1 else _("%d lines") % len(self.parts))
        return text


# ------------------------------------------------------------ combine / split

def can_combine(shapes: Sequence[TracedShape]) -> bool:
    return len(shapes) >= 2 and all(shape.category == LINE for shape in shapes)


def combine_shapes(shapes: Sequence[TracedShape]) -> TracedShape:
    """Join running stitch shapes into one shape; the first one gives the settings."""
    first = shapes[0]
    combined = TracedShape(first.stitch_type, first.color, first.width_mm,
                           list(first.points), first.closed, list(first.parts))
    combined.source_id = first.source_id
    combined.loaded_stitch_type = first.loaded_stitch_type
    combined.loaded_signature = first.loaded_signature
    for shape in shapes[1:]:
        combined.parts.append(TracePart(list(shape.points), shape.closed))
        combined.parts.extend(TracePart(list(part.points), part.closed) for part in shape.parts)
    return combined


def split_shape(shape: TracedShape) -> List[TracedShape]:
    """The opposite of combine: every line becomes its own shape (the first keeps the identity)."""
    first = TracedShape(shape.stitch_type, shape.color, shape.width_mm, list(shape.points), shape.closed)
    first.source_id = shape.source_id
    first.loaded_stitch_type = shape.loaded_stitch_type
    first.loaded_signature = shape.loaded_signature
    result = [first]
    for part in shape.parts:
        result.append(TracedShape(shape.stitch_type, shape.color, shape.width_mm, list(part.points), part.closed))
    return result


# ------------------------------------------------------------ color order

def color_blocks(shapes: Sequence[TracedShape]) -> List[Tuple[str, List[int]]]:
    """Runs of shapes with the same thread color, in stitch order: (color, shape indices).

    Every block is one thread change on the machine.
    """
    blocks: List[Tuple[str, List[int]]] = []
    for index, shape in enumerate(shapes):
        color = shape.color.lower()
        if blocks and blocks[-1][0] == color:
            blocks[-1][1].append(index)
        else:
            blocks.append((color, [index]))
    return blocks


def group_by_color_order(shapes: Sequence[TracedShape]) -> List[int]:
    """A stitch order that sews every color in one go.

    Colors keep the order in which they first appear, and shapes keep their
    order within a color.  Returns the old indices in the new order.
    """
    order: List[str] = []
    by_color: dict = {}
    for index, shape in enumerate(shapes):
        color = shape.color.lower()
        if color not in by_color:
            order.append(color)
            by_color[color] = []
        by_color[color].append(index)
    return [index for color in order for index in by_color[color]]


def move_color_block_order(shapes: Sequence[TracedShape], block: int, direction: int) -> Optional[List[int]]:
    """Stitch order with color block number `block` swapped with its neighbour, or None."""
    blocks = color_blocks(shapes)
    other = block + direction
    if not (0 <= block < len(blocks) and 0 <= other < len(blocks)):
        return None
    blocks[block], blocks[other] = blocks[other], blocks[block]
    return [index for _color, indices in blocks for index in indices]
