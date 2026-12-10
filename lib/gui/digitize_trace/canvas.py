# Authors: see git history
#
# Copyright (c) 2026 Authors
# Licensed under the GNU GPL version 3.0 or later.  See the file LICENSE for details.

"""The drawing area of the Digitize Trace window.

Two modes:

* Trace: left click adds a corner point, right click adds a curve point.  The
  curve through the points is recomputed after every click
  (see lib/utils/trace_spline).
* Select: click or drag a box to select shapes, drag them to move them all
  together, arrow keys nudge them.
* Edit points: click a shape to select it, drag its points, click its outline
  to add a point, right click a point to switch corner/curve, Delete removes
  the selected point.

A shape can have several outlines: holes in a fill, or several lines of one
running stitch.  Outline 0 is the main one; "Add hole / line" traces another.
"""

from __future__ import annotations

import copy
import math
import time
from typing import Callable, List, Optional, Set, Tuple

import wx
from shapely import geometry as shgeo

from ...digitize_trace.shapes import (FILL, LINE, SATIN, TracedShape, TracePart,
                                      can_combine, combine_shapes,
                                      get_stitch_type, split_shape)
from ...utils.trace_spline import (CORNER, SMOOTH, TracePoint, build_segments,
                                   clean_points, flatten)

SELECT = "select"
TRACE = "trace"
EDIT = "edit"

# views
VECTOR = "vector"
STITCHES = "stitches"

THREAD_WIDTH_MM = 0.4

CLOSE_DISTANCE = 9      # screen pixels: clicking this close to the first point closes the shape
NODE_SIZE = 7           # screen pixels
HIT_DISTANCE = 6        # screen pixels: how close a click must be to a point or outline
MIN_ZOOM = 0.02
MAX_ZOOM = 64.0
UNDO_LIMIT = 200


class TraceSettings:
    """Stitch settings for the next shape (and for the selected one)."""

    def __init__(self, stitch_type: str = "running_stitch", color: str = "#000000", width_mm: float = 3.0):
        self.stitch_type = stitch_type
        self.color = color
        self.width_mm = width_mm


class TraceCanvas(wx.Panel):
    def __init__(self, parent, image: wx.Image, pixels_per_mm: float,
                 get_settings: Callable[[], TraceSettings],
                 on_change: Callable[[], None],
                 on_pick_color: Callable[[str], None],
                 shapes: Optional[List[TracedShape]] = None,
                 stitch_preview=None):
        super().__init__(parent, style=wx.WANTS_CHARS | wx.FULL_REPAINT_ON_RESIZE)
        self.SetBackgroundStyle(wx.BG_STYLE_PAINT)
        self.SetMinSize((400, 300))

        self.image = image
        self.pixels_per_mm = pixels_per_mm
        self.get_settings = get_settings
        self.on_change = on_change
        self.on_pick_color = on_pick_color
        self._build_mipmaps()

        self.shapes: List[TracedShape] = list(shapes or [])
        self.current: Optional[TracedShape] = None
        self.selected: Optional[int] = None
        # more shapes selected with Shift (for Combine)
        self.extra_selection: Set[int] = set()
        # (outline, point) of the selected shape
        self.selected_node: Optional[Tuple[int, int]] = None
        # while tracing a hole / extra line: the shape it belongs to
        self.part_target: Optional[int] = None

        self.mode = TRACE
        self.undo_stack: List[tuple] = []
        self.redo_stack: List[tuple] = []

        self.zoom = 1.0
        self.offset = (0.0, 0.0)
        self.mouse: Optional[Tuple[float, float]] = None   # screen position
        self.pan_start: Optional[Tuple[int, int, float, float]] = None
        self.drag_node: Optional[Tuple[int, int, int, bool]] = None   # shape, outline, point, undo saved
        # Select mode: moving shapes (last image position, undo saved) and the selection box (screen)
        self.move_drag: Optional[Tuple[float, float, bool]] = None
        self.marquee: Optional[Tuple[float, float, float, float, bool]] = None
        self.space_down = False
        # keep the picture fitted to the window until the user zooms or pans
        self._auto_fit = True

        # Vector or Stitches view, and how opaque shapes / stitches are drawn over the picture
        self.view = VECTOR
        self.opacity = 1.0
        self.stitch_preview = stitch_preview
        self._stitch_timer: Optional[wx.CallLater] = None

        self.Bind(wx.EVT_PAINT, self.on_paint)
        self.Bind(wx.EVT_SIZE, self.on_size)
        self.Bind(wx.EVT_LEFT_DOWN, self.on_left_down)
        self.Bind(wx.EVT_LEFT_DCLICK, self.on_left_dclick)
        self.Bind(wx.EVT_LEFT_UP, self.on_button_up)
        self.Bind(wx.EVT_RIGHT_DOWN, self.on_right_down)
        self.Bind(wx.EVT_RIGHT_DCLICK, self.on_right_down)
        self.Bind(wx.EVT_MIDDLE_DOWN, self.on_middle_down)
        self.Bind(wx.EVT_MIDDLE_UP, self.on_button_up)
        self.Bind(wx.EVT_MOTION, self.on_motion)
        self.Bind(wx.EVT_MOUSEWHEEL, self.on_wheel)
        self.Bind(wx.EVT_LEAVE_WINDOW, self.on_leave)
        self.Bind(wx.EVT_ENTER_WINDOW, lambda event: self.SetFocus())
        self.Bind(wx.EVT_KEY_DOWN, self.on_key_down)
        self.Bind(wx.EVT_KEY_UP, self.on_key_up)
        self.Bind(wx.EVT_MOUSE_CAPTURE_LOST, self.on_capture_lost)
        self.Bind(wx.EVT_CONTEXT_MENU, lambda event: None)

    # ------------------------------------------------------------------ image

    def _build_mipmaps(self):
        """Pre-scaled copies of the picture so that drawing stays fast when zoomed out."""
        self.mipmaps: List[Tuple[float, wx.Bitmap]] = []
        image = self.image
        scale = 1.0
        while True:
            self.mipmaps.append((scale, wx.Bitmap(image)))
            if image.GetWidth() < 256 or image.GetHeight() < 256:
                break
            image = image.Scale(max(1, image.GetWidth() // 2), max(1, image.GetHeight() // 2),
                                wx.IMAGE_QUALITY_BOX_AVERAGE)
            scale /= 2

    def _bitmap_for_zoom(self) -> wx.Bitmap:
        best = self.mipmaps[0][1]
        for scale, bitmap in self.mipmaps:
            if scale >= self.zoom:
                best = bitmap
        return best

    # ------------------------------------------------------------ coordinates

    def to_image(self, x: float, y: float) -> Tuple[float, float]:
        return ((x - self.offset[0]) / self.zoom, (y - self.offset[1]) / self.zoom)

    def to_screen(self, x: float, y: float) -> Tuple[float, float]:
        return (x * self.zoom + self.offset[0], y * self.zoom + self.offset[1])

    def fit(self):
        width, height = self.GetClientSize()
        if width < 10 or height < 10:
            return
        image_width, image_height = self.image.GetWidth(), self.image.GetHeight()
        self.zoom = min((width - 40) / image_width, (height - 40) / image_height)
        self.zoom = max(MIN_ZOOM, min(MAX_ZOOM, self.zoom))
        self.offset = ((width - image_width * self.zoom) / 2, (height - image_height * self.zoom) / 2)
        self._auto_fit = True
        self.Refresh()

    def zoom_by(self, factor: float, center: Optional[Tuple[float, float]] = None):
        if center is None:
            width, height = self.GetClientSize()
            center = (width / 2, height / 2)
        self._auto_fit = False
        new_zoom = max(MIN_ZOOM, min(MAX_ZOOM, self.zoom * factor))
        image_x, image_y = self.to_image(*center)
        self.zoom = new_zoom
        self.offset = (center[0] - image_x * new_zoom, center[1] - image_y * new_zoom)
        self.Refresh()

    # ------------------------------------------------------------- undo/redo

    def _state(self) -> tuple:
        return (copy.deepcopy(self.shapes), copy.deepcopy(self.current), self.selected, self.selected_node,
                self.part_target)

    def push_undo(self):
        """Remember the current state.  Call before every change."""
        self.undo_stack.append(self._state())
        del self.undo_stack[:-UNDO_LIMIT]
        self.redo_stack.clear()

    def _restore(self, state: tuple):
        shapes, current, selected, selected_node, part_target = state
        self.shapes = shapes
        self.current = current
        self.selected = selected if selected is not None and selected < len(shapes) else None
        self.selected_node = selected_node if self.selected is not None else None
        self.part_target = part_target if current is not None else None
        self.extra_selection = set()
        self.drag_node = None
        self._changed()

    def undo(self):
        if not self.undo_stack:
            wx.Bell()
            return
        self.redo_stack.append(self._state())
        self._restore(self.undo_stack.pop())

    def redo(self):
        if not self.redo_stack:
            wx.Bell()
            return
        self.undo_stack.append(self._state())
        self._restore(self.redo_stack.pop())

    # ------------------------------------------------------------ tracing

    def _new_shape(self) -> TracedShape:
        if self.part_target is not None:
            # a draft for the hole / extra line, looking like the shape it belongs to
            target = self.shapes[self.part_target]
            return TracedShape(target.stitch_type, target.color, target.width_mm)
        settings = self.get_settings()
        return TracedShape(settings.stitch_type, settings.color, settings.width_mm)

    def add_point(self, screen_x: float, screen_y: float, kind: str):
        self.push_undo()
        if self.current is None:
            self.current = self._new_shape()
            if self.part_target is None:
                self.selected = None
                self.extra_selection = set()
            self.selected_node = None

        points = self.current.points
        if len(points) >= 2:
            first_x, first_y = self.to_screen(points[0].x, points[0].y)
            if math.hypot(screen_x - first_x, screen_y - first_y) <= CLOSE_DISTANCE:
                if kind == SMOOTH:
                    points[0].kind = SMOOTH
                self._finish(closed=True)
                return

        x, y = self.to_image(screen_x, screen_y)
        points.append(TracePoint(x, y, kind))
        self._changed()

    def finish(self, closed: bool = False):
        """End the shape being traced.  Fills are always closed."""
        if self.current is None:
            if closed and self.mode == EDIT and self.selected is not None:
                # close the selected open shape
                self.push_undo()
                self.shapes[self.selected].closed = True
                self._changed()
            return
        self.push_undo()
        self._finish(closed)

    def _finish(self, closed: bool):
        shape = self.current
        self.current = None
        if shape is None:
            return
        if self.part_target is not None:
            self._finish_part(shape, closed)
            return
        if closed:
            shape.closed = True
        shape.clean()
        if shape.is_valid():
            self.shapes.append(shape)
            # keep the new shape selected, so a hole can be added right away (H)
            self.selected = len(self.shapes) - 1
            self.extra_selection = set()
        else:
            wx.Bell()
        self._changed()

    def _finish_part(self, draft: TracedShape, closed: bool):
        target_index = self.part_target
        self.part_target = None
        if target_index is None:
            return
        target = self.shapes[target_index]
        closed = closed or target.category == FILL
        points = clean_points(draft.points, closed)
        minimum = 3 if closed else 2
        if len({(round(p.x, 6), round(p.y, 6)) for p in points}) >= minimum:
            target.parts.append(TracePart(points, closed))
        else:
            wx.Bell()
        self.selected = target_index
        self.selected_node = None
        self._changed()

    def can_add_part(self) -> bool:
        shape = self._selected_shape()
        return shape is not None and shape.category in (FILL, LINE)

    def start_part(self):
        """Trace a hole in the selected fill, or one more line of the selected running stitch."""
        if self.current is not None and self.part_target is None:
            self.finish()
        if not self.can_add_part():
            wx.Bell()
            return False
        self.part_target = self.selected
        self.extra_selection = set()
        self.selected_node = None
        self.mode = TRACE
        self._update_cursor()
        self._changed()
        return True

    def undo_point(self):
        """Backspace: remove the last traced point, or the selected point when editing."""
        if self.mode == EDIT and self.current is None:
            self.delete_node()
            return
        if self.current is not None:
            self.push_undo()
            self.current.points.pop()
            if not self.current.points:
                self.current = None
            self._changed()
        elif self.shapes and self.selected is None:
            # reopen the last shape to keep tracing it, like undo in Hatch
            self.push_undo()
            self.current = self.shapes.pop()
            self.current.closed = False
            self._changed()

    def discard_current(self):
        if self.current is not None:
            self.push_undo()
            self.current = None
            self.part_target = None
        elif self.part_target is not None:
            self.part_target = None
        elif self.selected_node is not None:
            self.selected_node = None
        else:
            self.selected = None
            self.extra_selection = set()
        self._changed()

    def delete_shape(self, index: Optional[int] = None):
        if index is None:
            index = self.selected if self.selected is not None else len(self.shapes) - 1
        if 0 <= index < len(self.shapes):
            self.push_undo()
            del self.shapes[index]
            self.selected = None
            self.extra_selection = set()
            self.selected_node = None
            self.part_target = None
            self._changed()

    def move_shape(self, index: int, direction: int) -> Optional[int]:
        target = index + direction
        if not (0 <= index < len(self.shapes) and 0 <= target < len(self.shapes)):
            return None
        self.push_undo()
        self.shapes[index], self.shapes[target] = self.shapes[target], self.shapes[index]
        self.selected = target
        self.extra_selection = set()
        self.selected_node = None
        self._changed()
        return target

    def select(self, index: Optional[int], extra: Optional[Set[int]] = None):
        if self.current is not None:
            # finish what's being traced before editing another shape
            self.finish()
        self.part_target = None
        if index is not None and not 0 <= index < len(self.shapes):
            index = None
        self.selected = index
        self.extra_selection = {i for i in (extra or set()) if 0 <= i < len(self.shapes) and i != index}
        self.selected_node = None
        self.Refresh()

    def selected_indices(self) -> List[int]:
        if self.selected is None:
            return []
        return sorted({self.selected} | self.extra_selection)

    def can_combine(self) -> bool:
        return can_combine([self.shapes[i] for i in self.selected_indices()])

    def combine_selected(self) -> bool:
        """Join the selected running stitch shapes into one shape."""
        indices = self.selected_indices()
        if not can_combine([self.shapes[i] for i in indices]):
            wx.Bell()
            return False
        self.push_undo()
        combined = combine_shapes([self.shapes[i] for i in indices])
        for i in reversed(indices[1:]):
            del self.shapes[i]
        self.shapes[indices[0]] = combined
        self.selected = indices[0]
        self.extra_selection = set()
        self.selected_node = None
        self._changed()
        return True

    def can_split(self) -> bool:
        shape = self._selected_shape()
        return shape is not None and bool(shape.parts) and shape.category == LINE and not self.extra_selection

    def split_selected(self) -> bool:
        if not self.can_split():
            wx.Bell()
            return False
        index = self.selected
        if index is None:
            return False
        self.push_undo()
        self.shapes[index:index + 1] = split_shape(self.shapes[index])
        self.selected_node = None
        self._changed()
        return True

    def active_shape(self) -> Optional[TracedShape]:
        """The shape that the stitch settings in the toolbar apply to."""
        if self.part_target is not None and self.part_target < len(self.shapes):
            return self.shapes[self.part_target]
        if self.current is not None:
            return self.current
        if self.mode in (EDIT, SELECT) and self.selected is not None and 0 <= self.selected < len(self.shapes):
            # while tracing, the toolbar is for the next shape, even if the last one is still highlighted
            return self.shapes[self.selected]
        return None

    def all_shapes(self) -> List[TracedShape]:
        return list(self.shapes)

    def _changed(self):
        self.Refresh()
        self.on_change()

    # ------------------------------------------------------------- editing

    def set_mode(self, mode: str):
        if mode == self.mode:
            return
        if mode in (EDIT, SELECT) and self.current is not None:
            self.finish()
            if self.shapes and self.selected is None:
                self.selected = len(self.shapes) - 1
        self.part_target = None
        self.mode = mode
        if mode != EDIT:
            self.selected_node = None
        if mode == EDIT:
            # points are edited one shape at a time
            self.extra_selection = set()
        self.drag_node = None
        self.move_drag = None
        self.marquee = None
        self._update_cursor()
        self._changed()

    def _selected_shape(self) -> Optional[TracedShape]:
        if self.selected is not None and 0 <= self.selected < len(self.shapes):
            return self.shapes[self.selected]
        return None

    def _hit_node(self, screen_x, screen_y) -> Optional[Tuple[int, int]]:
        shape = self._selected_shape()
        if shape is None:
            return None
        best, best_distance = None, HIT_DISTANCE + 1.0
        for loop_index in range(shape.loop_count()):
            points, _closed = shape.loop(loop_index)
            for index, point in enumerate(points):
                x, y = self.to_screen(point.x, point.y)
                distance = math.hypot(screen_x - x, screen_y - y)
                if distance < best_distance:
                    best, best_distance = (loop_index, index), distance
        return best

    def _hit_segment(self, shape: TracedShape, screen_x, screen_y) -> Optional[Tuple[int, int]]:
        """(outline, segment) of shape under the mouse, or None."""
        image_point = shgeo.Point(self.to_image(screen_x, screen_y))
        best, best_distance = None, HIT_DISTANCE / self.zoom
        for loop_index in range(shape.loop_count()):
            for index, segment in enumerate(shape.segments(loop_index)):
                line = shgeo.LineString(flatten([segment], tolerance=0.5 / self.zoom))
                distance = line.distance(image_point)
                if distance <= best_distance:
                    best, best_distance = (loop_index, index), distance
        return best

    def _shape_geometry(self, shape: TracedShape):
        tolerance = 0.5 / self.zoom
        lines = []
        for loop_index, (points, closed) in enumerate(shape.loops()):
            line = flatten(shape.segments(loop_index), tolerance=tolerance)
            if len(line) >= 2:
                lines.append(line)
        return lines

    def _hit_shape(self, screen_x, screen_y) -> Optional[int]:
        image_point = shgeo.Point(self.to_image(screen_x, screen_y))
        tolerance = HIT_DISTANCE / self.zoom
        # the topmost (last stitched) shape wins
        for index in reversed(range(len(self.shapes))):
            shape = self.shapes[index]
            if shape.hidden:
                continue
            lines = self._shape_geometry(shape)
            if not lines:
                continue
            reach = tolerance
            if shape.category == SATIN:
                reach += shape.width_mm * self.pixels_per_mm / 2
            if shape.category == FILL and len(lines[0]) >= 3:
                holes = [line for line in lines[1:] if len(line) >= 3]
                if shgeo.Polygon(lines[0], holes).buffer(0).contains(image_point):
                    return index
            if any(shgeo.LineString(line).distance(image_point) <= reach for line in lines):
                return index
        return None

    def _insert_node(self, loop_index: int, segment_index: int, screen_x, screen_y, kind: str) -> Tuple[int, int]:
        shape = self._selected_shape()
        assert shape is not None
        shape.clean()
        points, _closed = shape.loop(loop_index)
        x, y = self.to_image(screen_x, screen_y)
        index = segment_index + 1
        points.insert(index, TracePoint(x, y, kind))
        return (loop_index, index)

    def delete_node(self):
        shape = self._selected_shape()
        if shape is None:
            return
        if self.selected_node is None:
            self.delete_shape()
            return
        loop_index, node_index = self.selected_node
        points, closed = shape.loop(loop_index)
        minimum = 3 if closed else 2
        if len(points) <= minimum:
            if loop_index == 0:
                # a shape needs a few points; delete the whole shape with the Delete shape button
                wx.Bell()
                return
            # too small to be a hole / line any more: remove it
            self.push_undo()
            del shape.parts[loop_index - 1]
            self.selected_node = None
            self._changed()
            return
        self.push_undo()
        del points[node_index]
        self.selected_node = (loop_index, min(node_index, len(points) - 1))
        self._changed()

    def can_remove_outline(self) -> bool:
        """A point of a hole (or of an extra line) is selected."""
        return (self.mode == EDIT and self._selected_shape() is not None and self.selected_node is not None
                and self.selected_node[0] > 0)

    def remove_outline(self):
        """Fill the hole (or remove the line) that the selected point belongs to."""
        shape = self._selected_shape()
        if not self.can_remove_outline() or shape is None or self.selected_node is None:
            wx.Bell()
            return
        self.push_undo()
        del shape.parts[self.selected_node[0] - 1]
        self.selected_node = None
        self._changed()

    def toggle_node_kind(self, node: Tuple[int, int]):
        shape = self._selected_shape()
        if shape is None:
            return
        self.push_undo()
        points, _closed = shape.loop(node[0])
        point = points[node[1]]
        point.kind = CORNER if point.kind == SMOOTH else SMOOTH
        self.selected_node = node
        self._changed()

    def _select_by_click(self, hit: Optional[int], additive: bool):
        if additive and hit is not None and self.selected is not None:
            if hit == self.selected:
                return
            if hit in self.extra_selection:
                self.extra_selection.discard(hit)
            else:
                self.extra_selection.add(hit)
        else:
            self.selected = hit
            self.extra_selection = set()
        self.selected_node = None
        self._changed()

    def _edit_left_down(self, event):
        x, y = event.GetX(), event.GetY()
        if event.ShiftDown():
            self._select_by_click(self._hit_shape(x, y), additive=True)
            return
        node = self._hit_node(x, y)
        if node is not None:
            self.selected_node = node
            self.drag_node = (self.selected, node[0], node[1], False)
            # e.g. enables "Fill hole" for a point of a hole
            self.on_change()
        else:
            shape = self._selected_shape()
            segment = self._hit_segment(shape, x, y) if shape is not None else None
            if segment is not None:
                self.push_undo()
                node = self._insert_node(segment[0], segment[1], x, y, CORNER)
                self.selected_node = node
                self.drag_node = (self.selected, node[0], node[1], True)
                self._changed()
            else:
                hit = self._hit_shape(x, y)
                if hit is not None:
                    self._select_by_click(hit, additive=False)
                else:
                    self.selected_node = None
                    self._start_pan(event)
        if self.drag_node is not None and not self.HasCapture():
            self.CaptureMouse()
        self.Refresh()

    def _edit_right_down(self, event):
        x, y = event.GetX(), event.GetY()
        node = self._hit_node(x, y)
        if node is not None:
            self.toggle_node_kind(node)
            return
        shape = self._selected_shape()
        segment = self._hit_segment(shape, x, y) if shape is not None else None
        if segment is not None:
            self.push_undo()
            self.selected_node = self._insert_node(segment[0], segment[1], x, y, SMOOTH)
            self._changed()
            return
        hit = self._hit_shape(x, y)
        if hit is not None:
            self._select_by_click(hit, additive=False)

    def _drag_to(self, screen_x, screen_y):
        shape_index, loop_index, node_index, undo_saved = self.drag_node
        if not undo_saved:
            self.push_undo()
            self.drag_node = (shape_index, loop_index, node_index, True)
        points, _closed = self.shapes[shape_index].loop(loop_index)
        point = points[node_index]
        point.x, point.y = self.to_image(screen_x, screen_y)

    # ------------------------------------------------------------ views

    def set_view(self, view: str):
        if view == STITCHES and self.stitch_preview is None:
            wx.Bell()
            return
        self.view = view
        self._changed()

    def set_opacity(self, opacity: float):
        self.opacity = max(0.0, min(1.0, opacity))
        self.Refresh()

    def _schedule_stitches(self):
        if self._stitch_timer is None or not self._stitch_timer.IsRunning():
            self._stitch_timer = wx.CallLater(250, self._compute_stitches)

    def _compute_stitches(self):
        """Work out the stitches of shapes that changed, a little at a time to keep the window responsive."""
        if self.view != STITCHES or self.stitch_preview is None:
            return
        if self.drag_node is not None or self.move_drag is not None:
            # wait until the mouse is released
            self._schedule_stitches()
            return
        started = time.monotonic()
        missing = False
        wx.BeginBusyCursor()
        try:
            for shape in self.shapes:
                if shape.hidden or self.stitch_preview.cached(shape) is not None:
                    continue
                if time.monotonic() - started > 0.4:
                    missing = True
                    break
                self.stitch_preview.stitches(shape)
        finally:
            wx.EndBusyCursor()
        self.Refresh()
        if missing:
            self._schedule_stitches()

    # ------------------------------------------------------- select / move

    def select_many(self, indices):
        indices = sorted(i for i in set(indices) if 0 <= i < len(self.shapes))
        self.selected = indices[0] if indices else None
        self.extra_selection = set(indices[1:])
        self.selected_node = None
        self._changed()

    def select_all(self):
        if self.current is not None:
            return
        self.select_many(i for i, shape in enumerate(self.shapes) if not shape.hidden)

    def delete_selected(self):
        indices = self.selected_indices()
        if not indices:
            wx.Bell()
            return
        self.push_undo()
        for index in reversed(indices):
            del self.shapes[index]
        self.selected = None
        self.extra_selection = set()
        self.selected_node = None
        self._changed()

    def move_selected_by(self, dx: float, dy: float):
        """Move the selected shapes (image pixels).  Pushes one undo step."""
        indices = self.selected_indices()
        if not indices:
            return
        self.push_undo()
        for index in indices:
            self.shapes[index].translate(dx, dy)
        self._changed()

    def apply_order(self, order: List[int]):
        """Put the shapes in a new stitch order, given as old indices."""
        if order == list(range(len(self.shapes))):
            return
        if self.current is not None:
            self.finish()
        self.push_undo()
        selected = set(self.selected_indices())
        self.shapes = [self.shapes[index] for index in order]
        new_selection = [new for new, old in enumerate(order) if old in selected]
        self.selected = new_selection[0] if new_selection else None
        self.extra_selection = set(new_selection[1:])
        self.selected_node = None
        self._changed()

    def toggle_hidden(self, index: int):
        if not 0 <= index < len(self.shapes):
            return
        shape = self.shapes[index]
        shape.hidden = not shape.hidden
        if shape.hidden:
            # a hidden shape can't be edited or moved
            remaining = [i for i in self.selected_indices() if i != index]
            self.selected = remaining[0] if remaining else None
            self.extra_selection = set(remaining[1:])
            self.selected_node = None
            if self.part_target == index:
                self.discard_current()
        self._changed()

    def _select_left_down(self, event):
        x, y = event.GetX(), event.GetY()
        hit = self._hit_shape(x, y)
        if hit is None:
            # drag a box to select shapes
            self.marquee = (x, y, x, y, event.ShiftDown())
        elif event.ShiftDown():
            self._select_by_click(hit, additive=True)
            return
        else:
            if hit not in self.selected_indices():
                self._select_by_click(hit, additive=False)
            image_x, image_y = self.to_image(x, y)
            self.move_drag = (image_x, image_y, False)
        if not self.HasCapture():
            self.CaptureMouse()
        self.Refresh()

    def _move_to(self, screen_x, screen_y):
        last_x, last_y, undo_saved = self.move_drag
        image_x, image_y = self.to_image(screen_x, screen_y)
        if not undo_saved:
            self.push_undo()
        for index in self.selected_indices():
            self.shapes[index].translate(image_x - last_x, image_y - last_y)
        self.move_drag = (image_x, image_y, True)

    def _finish_marquee(self):
        x0, y0, x1, y1, additive = self.marquee
        self.marquee = None
        left, top = self.to_image(min(x0, x1), min(y0, y1))
        right, bottom = self.to_image(max(x0, x1), max(y0, y1))
        if abs(x1 - x0) < 3 and abs(y1 - y0) < 3:
            # a plain click on empty space
            if not additive:
                self.select_many([])
            return
        inside = [index for index, shape in enumerate(self.shapes)
                  if not shape.hidden and shape.all_points() and
                  all(left <= p.x <= right and top <= p.y <= bottom for p in shape.all_points())]
        if additive:
            inside += self.selected_indices()
        self.select_many(inside)

    def _nudge(self, dx: int, dy: int, big: bool):
        if self.mode != SELECT or not self.selected_indices():
            return False
        # one screen pixel, or ten with Shift
        step = (10 if big else 1) / self.zoom
        self.move_selected_by(dx * step, dy * step)
        return True

    # ------------------------------------------------------------ mouse/keys

    def _panning_requested(self) -> bool:
        return self.space_down

    def _start_pan(self, event):
        self._auto_fit = False
        self.pan_start = (event.GetX(), event.GetY(), self.offset[0], self.offset[1])
        if not self.HasCapture():
            self.CaptureMouse()
        self.SetCursor(wx.Cursor(wx.CURSOR_SIZING))

    def on_left_down(self, event):
        self.SetFocus()
        if self._panning_requested():
            self._start_pan(event)
            return
        if event.ControlDown() or event.CmdDown():
            self._pick_color(event.GetX(), event.GetY())
            return
        if self.mode == EDIT:
            self._edit_left_down(event)
        elif self.mode == SELECT:
            self._select_left_down(event)
        else:
            self.add_point(event.GetX(), event.GetY(), CORNER)

    def on_left_dclick(self, event):
        # the first click of the double click already added the last point
        if self._panning_requested():
            return
        if self.mode == TRACE:
            self.finish()
        elif self.mode == SELECT:
            # double click a shape to edit its points
            hit = self._hit_shape(event.GetX(), event.GetY())
            if hit is not None:
                self.selected = hit
                self.set_mode(EDIT)
        else:
            self._edit_left_down(event)

    def on_right_down(self, event):
        self.SetFocus()
        if self.mode == EDIT:
            self._edit_right_down(event)
        elif self.mode == SELECT:
            hit = self._hit_shape(event.GetX(), event.GetY())
            if hit is not None and hit not in self.selected_indices():
                self._select_by_click(hit, additive=False)
        else:
            self.add_point(event.GetX(), event.GetY(), SMOOTH)

    def on_middle_down(self, event):
        self.SetFocus()
        self._start_pan(event)

    def on_button_up(self, event):
        if self.move_drag is not None:
            moved = self.move_drag[2]
            self.move_drag = None
            if moved:
                self._changed()
        if self.marquee is not None:
            self._finish_marquee()
        if self.drag_node is not None:
            moved = self.drag_node[3]
            self.drag_node = None
            if moved:
                self._changed()
        if self.pan_start is not None:
            self.pan_start = None
            self._update_cursor()
        if self.HasCapture():
            self.ReleaseMouse()

    def on_capture_lost(self, event):
        self.pan_start = None
        self.drag_node = None
        self.move_drag = None
        self.marquee = None

    def on_motion(self, event):
        self.mouse = (event.GetX(), event.GetY())
        if event.Dragging() and self.drag_node is not None:
            self._drag_to(event.GetX(), event.GetY())
        elif event.Dragging() and self.move_drag is not None:
            self._move_to(event.GetX(), event.GetY())
        elif event.Dragging() and self.marquee is not None:
            x0, y0, _x1, _y1, additive = self.marquee
            self.marquee = (x0, y0, event.GetX(), event.GetY(), additive)
        elif event.Dragging() and self.pan_start is not None:
            start_x, start_y, offset_x, offset_y = self.pan_start
            self.offset = (offset_x + event.GetX() - start_x, offset_y + event.GetY() - start_y)
        elif self.mode == EDIT and self.pan_start is None:
            self._update_edit_cursor(event.GetX(), event.GetY())
        elif self.mode == SELECT and self.pan_start is None and not self.space_down:
            over_shape = self._hit_shape(event.GetX(), event.GetY()) is not None
            self.SetCursor(wx.Cursor(wx.CURSOR_SIZING if over_shape else wx.CURSOR_ARROW))
        self.Refresh()

    def _update_edit_cursor(self, x, y):
        if self.space_down:
            return
        shape = self._selected_shape()
        if self._hit_node(x, y) is not None:
            self.SetCursor(wx.Cursor(wx.CURSOR_HAND))
        elif shape is not None and self._hit_segment(shape, x, y) is not None:
            self.SetCursor(wx.Cursor(wx.CURSOR_CROSS))
        else:
            self.SetCursor(wx.Cursor(wx.CURSOR_ARROW))

    def on_leave(self, event):
        self.mouse = None
        self.Refresh()

    def on_wheel(self, event):
        rotation = event.GetWheelRotation()
        if not rotation:
            return
        if event.ShiftDown() or event.GetWheelAxis() == wx.MOUSE_WHEEL_HORIZONTAL:
            # sideways scroll
            self._auto_fit = False
            self.offset = (self.offset[0] + rotation / 2, self.offset[1])
            self.Refresh()
            return
        factor = 1.2 ** (rotation / max(1, event.GetWheelDelta()))
        self.zoom_by(factor, (event.GetX(), event.GetY()))

    def on_key_down(self, event):
        key = event.GetKeyCode()
        if key == wx.WXK_SPACE:
            if not self.space_down:
                self.space_down = True
                self._update_cursor()
            return
        if not self.handle_shortcut(event):
            event.Skip()

    def handle_shortcut(self, event) -> bool:
        """Shared by the canvas and the window, so shortcuts work wherever the focus is."""
        key = event.GetKeyCode()
        ctrl = event.ControlDown() or event.CmdDown()
        action: Optional[Callable[[], None]]
        if ctrl:
            if key == ord('Z') and event.ShiftDown():
                action = self.redo
            else:
                action = {ord('Z'): self.undo, ord('Y'): self.redo, ord('A'): self.select_all}.get(key)
        else:
            if key == wx.WXK_DELETE and event.ShiftDown() and self.mode == EDIT:
                self.remove_outline()
                return True
            arrows = {wx.WXK_LEFT: (-1, 0), wx.WXK_RIGHT: (1, 0), wx.WXK_UP: (0, -1), wx.WXK_DOWN: (0, 1)}
            if key in arrows and self._nudge(*arrows[key], big=event.ShiftDown()):
                return True
            action = self._shortcuts().get(key)
        if action is None:
            return False
        action()
        return True

    def _shortcuts(self):
        return {
            wx.WXK_RETURN: self.finish,
            wx.WXK_NUMPAD_ENTER: self.finish,
            wx.WXK_ESCAPE: self.discard_current,
            wx.WXK_BACK: self.undo_point,
            wx.WXK_DELETE: self._delete_key,
            ord('C'): lambda: self.finish(closed=True),
            ord('F'): self.fit,
            ord('S'): lambda: self.set_mode(SELECT),
            ord('T'): lambda: self.set_mode(TRACE),
            ord('E'): lambda: self.set_mode(EDIT),
            ord('H'): self.start_part,
            ord('V'): lambda: self.set_view(VECTOR if self.view == STITCHES else STITCHES),
            ord('+'): lambda: self.zoom_by(1.25),
            ord('='): lambda: self.zoom_by(1.25),
            wx.WXK_NUMPAD_ADD: lambda: self.zoom_by(1.25),
            ord('-'): lambda: self.zoom_by(0.8),
            wx.WXK_NUMPAD_SUBTRACT: lambda: self.zoom_by(0.8),
        }

    def _delete_key(self):
        if self.mode == EDIT:
            self.delete_node()
        elif self.mode == SELECT:
            self.delete_selected()
        else:
            self.delete_shape()

    def on_key_up(self, event):
        if event.GetKeyCode() == wx.WXK_SPACE:
            self.space_down = False
            self._update_cursor()
        event.Skip()

    def _update_cursor(self):
        if self._panning_requested():
            self.SetCursor(wx.Cursor(wx.CURSOR_HAND))
        elif self.mode in (EDIT, SELECT):
            self.SetCursor(wx.Cursor(wx.CURSOR_ARROW))
        else:
            self.SetCursor(wx.Cursor(wx.CURSOR_CROSS))

    def _pick_color(self, screen_x, screen_y):
        x, y = self.to_image(screen_x, screen_y)
        x, y = int(x), int(y)
        if 0 <= x < self.image.GetWidth() and 0 <= y < self.image.GetHeight():
            color = "#%02x%02x%02x" % (self.image.GetRed(x, y), self.image.GetGreen(x, y), self.image.GetBlue(x, y))
            self.on_pick_color(color)

    # ---------------------------------------------------------------- drawing

    def on_size(self, event):
        if self._auto_fit:
            self.fit()
        event.Skip()

    def on_paint(self, event):
        dc = wx.AutoBufferedPaintDC(self)
        dc.SetBackground(wx.Brush(wx.Colour(96, 96, 96)))
        dc.Clear()
        gc = wx.GraphicsContext.Create(dc)
        if gc is None:
            return

        # picture
        gc.SetInterpolationQuality(wx.INTERPOLATION_FAST if self.zoom > 2 else wx.INTERPOLATION_GOOD)
        width = self.image.GetWidth() * self.zoom
        height = self.image.GetHeight() * self.zoom
        gc.DrawBitmap(self._bitmap_for_zoom(), self.offset[0], self.offset[1], width, height)
        gc.SetPen(wx.Pen(wx.Colour(0, 0, 0, 80), 1))
        gc.SetBrush(wx.TRANSPARENT_BRUSH)
        gc.DrawRectangle(self.offset[0], self.offset[1], width, height)

        gc.SetAntialiasMode(wx.ANTIALIAS_DEFAULT)
        # all shapes in one see-through layer: the opacity slider
        gc.BeginLayer(self.opacity)
        for shape in self.shapes:
            if shape.hidden:
                continue
            if self.view == STITCHES and self.stitch_preview is not None:
                self._draw_stitches(gc, shape)
            else:
                self._draw_shape(gc, shape, shape.loops())
        gc.EndLayer()

        if self.current is None or self.part_target is not None:
            self._draw_selection(gc)

        if self.current is not None:
            self._draw_current(gc)

        if self.marquee is not None:
            x0, y0, x1, y1, _additive = self.marquee
            gc.SetPen(wx.Pen(wx.Colour(30, 110, 255), 1, wx.PENSTYLE_SHORT_DASH))
            gc.SetBrush(wx.Brush(wx.Colour(30, 110, 255, 40)))
            gc.DrawRectangle(min(x0, x1), min(y0, y1), abs(x1 - x0), abs(y1 - y0))

    def _draw_stitches(self, gc, shape: TracedShape):
        runs = self.stitch_preview.cached(shape)
        if runs is None:
            # not worked out yet: show the outline until the stitches are ready
            for points, closed in shape.loops():
                self._draw_outline(gc, points, closed, wx.Colour(shape.color), 1, dashed=True)
            self._schedule_stitches()
            return

        color = wx.Colour(shape.color)
        width = max(1.0, THREAD_WIDTH_MM * self.pixels_per_mm * self.zoom)
        screen_runs = [[self.to_screen(x, y) for x, y in run] for run in runs]
        # a darker thread with a light highlight down its middle, so single rows of stitches can be told apart
        shades = [(color.ChangeLightness(70), width)]
        if width >= 3:
            shades.append((color.ChangeLightness(125), width * 0.4))
        for shade, shade_width in shades:
            pen = wx.Pen(shade, 1)
            pen.SetWidth(max(1, int(round(shade_width))))
            pen.SetJoin(wx.JOIN_ROUND)
            pen.SetCap(wx.CAP_ROUND)
            gc.SetPen(pen)
            for run in screen_runs:
                gc.StrokeLines(run)

        if shape.category == LINE:
            # needle holes, when they are far enough apart to see
            dot = max(1.5, width * 0.9)
            gc.SetPen(wx.TRANSPARENT_PEN)
            gc.SetBrush(wx.Brush(color.ChangeLightness(60)))
            for run in screen_runs:
                if len(run) > 1 and math.dist(run[0], run[1]) > 4 * dot:
                    for x, y in run:
                        gc.DrawEllipse(x - dot, y - dot, 2 * dot, 2 * dot)

    def _draw_selection(self, gc):
        highlight = wx.Colour(255, 160, 0)
        for index in self.selected_indices():
            shape = self.shapes[index]
            if shape.hidden:
                continue
            for points, closed in shape.loops(include_parts=True):
                self._draw_outline(gc, points, closed, highlight, 2, dashed=True)
            if self.mode == EDIT and index == self.selected and not self.extra_selection:
                for loop_index in range(shape.loop_count()):
                    points, _closed = shape.loop(loop_index)
                    node = self.selected_node[1] if self.selected_node and self.selected_node[0] == loop_index else None
                    self._draw_nodes(gc, points, selected_node=node)

    def _path(self, gc, loops):
        """One graphics path with a subpath for every (points, closed) outline."""
        path = None
        for points, closed in loops:
            segments = build_segments(points, closed=closed)
            if not segments:
                continue
            if path is None:
                path = gc.CreatePath()
            path.MoveToPoint(*self.to_screen(*segments[0][0]))
            for _start, c1, c2, end in segments:
                path.AddCurveToPoint(*self.to_screen(*c1), *self.to_screen(*c2), *self.to_screen(*end))
            if closed:
                path.CloseSubpath()
        return path

    def _draw_shape(self, gc, shape: TracedShape, loops, preview: bool = False):
        stitch_type = get_stitch_type(shape.stitch_type)
        path = self._path(gc, loops)
        if path is None:
            return
        color = wx.Colour(shape.color)
        # see-through, so the picture stays visible while tracing
        alpha = 90 if preview else 120

        if stitch_type.closed:
            gc.SetBrush(wx.Brush(wx.Colour(color.Red(), color.Green(), color.Blue(), alpha)))
            # dark edge so the fill stays visible on top of a picture of the same color
            gc.SetPen(wx.Pen(wx.Colour(0, 0, 0, 150), 1))
            # holes stay empty whichever way they were traced
            gc.DrawPath(path, wx.ODDEVEN_RULE)
            return

        gc.SetBrush(wx.TRANSPARENT_BRUSH)
        if stitch_type.uses_width:
            band = max(2.0, shape.width_mm * self.pixels_per_mm * self.zoom)
            pen = wx.Pen(wx.Colour(color.Red(), color.Green(), color.Blue(), alpha), int(round(band)))
            pen.SetJoin(wx.JOIN_MITER)
            pen.SetCap(wx.CAP_BUTT)
            gc.SetPen(pen)
            gc.StrokePath(path)
            gc.SetPen(wx.Pen(wx.Colour(255, 255, 255, 160), 1))
            gc.StrokePath(path)
        else:
            width = 4 if stitch_type.key == "bean_stitch" else 2
            gc.SetPen(wx.Pen(color, width))
            gc.StrokePath(path)

    def _draw_outline(self, gc, points, closed, colour, width, dashed=False):
        path = self._path(gc, [(points, closed)])
        if path is None:
            return
        pen = wx.Pen(colour, width, wx.PENSTYLE_SHORT_DASH if dashed else wx.PENSTYLE_SOLID)
        gc.SetPen(pen)
        gc.SetBrush(wx.TRANSPARENT_BRUSH)
        gc.StrokePath(path)

    def _draw_nodes(self, gc, points: List[TracePoint], highlight_first: bool = False,
                    selected_node: Optional[int] = None):
        for index, point in enumerate(points):
            x, y = self.to_screen(point.x, point.y)
            size = NODE_SIZE + 4 if (index == 0 and highlight_first) or index == selected_node else NODE_SIZE
            half = size / 2
            gc.SetPen(wx.Pen(wx.Colour(0, 0, 0), 1))
            if index == selected_node:
                fill = wx.Colour(255, 120, 0)
            elif index == 0:
                fill = wx.Colour(255, 220, 0)
            else:
                fill = wx.Colour(255, 255, 255)
            gc.SetBrush(wx.Brush(fill))
            if point.kind == CORNER:
                gc.DrawRectangle(x - half, y - half, size, size)
            else:
                gc.DrawEllipse(x - half, y - half, size, size)

    def _draw_current(self, gc):
        shape = self.current
        points = shape.points
        closing = False
        preview_points = list(points)

        if self.mouse is not None and self.mode == TRACE and not self.space_down:
            if len(points) >= 2:
                first_x, first_y = self.to_screen(points[0].x, points[0].y)
                closing = math.hypot(self.mouse[0] - first_x, self.mouse[1] - first_y) <= CLOSE_DISTANCE
            if not closing:
                # show where the next click would go, as a corner
                x, y = self.to_image(*self.mouse)
                preview_points.append(TracePoint(x, y, CORNER))

        closed = shape.is_closed or closing
        if self.part_target is None:
            self._draw_shape(gc, shape, [(preview_points, closed)], preview=True)
        else:
            # a hole or extra line: show it with the shape it belongs to
            target = self.shapes[self.part_target]
            self._draw_shape(gc, target, target.loops() + [(preview_points, closed)], preview=True)
        self._draw_outline(gc, preview_points, closed, wx.Colour(0, 0, 0, 180), 1, dashed=True)
        self._draw_nodes(gc, points, highlight_first=closing)
