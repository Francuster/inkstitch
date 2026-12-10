# Authors: see git history
#
# Copyright (c) 2026 Authors
# Licensed under the GNU GPL version 3.0 or later.  See the file LICENSE for details.

"""Digitize Trace: trace a picture by clicking, Hatch style.

Left click places a corner, right click places a curve point, and the curve is
worked out from the neighbouring points.  Each traced shape gets the stitch type
picked in the window, and all shapes are added above the picture in one go.
"""

import io
import sys

import wx

from ..digitize_trace import (ImagePlacement, apply_traced_shapes,
                              find_trace_image, load_traced_shapes,
                              read_image_bytes)
from ..digitize_trace.image import ImageLoadError
from ..digitize_trace.preview import StitchPreview
from ..digitize_trace.shapes import STITCH_TYPES
from ..gui.abort_message import AbortMessageApp
from ..gui.digitize_trace import DigitizeTraceFrame, TraceSettings
from ..i18n import _
from ..utils.settings import global_settings
from .base import InkstitchExtension

SETTINGS_KEY = "digitize_trace_last_settings"


class DigitizeTrace(InkstitchExtension):
    def __init__(self, *args, **kwargs):
        InkstitchExtension.__init__(self, *args, **kwargs)
        self.traced_shapes = None

    def _abort(self, message):
        app = AbortMessageApp(message, _("https://inkstitch.org/docs/"))
        app.MainLoop()
        # leave the document untouched
        sys.exit(0)

    def effect(self):
        image_node = find_trace_image(self.svg)
        if image_node is None:
            self._abort(_("Please select the picture you want to trace.\n\n"
                          "Import it first with File > Import (embedded or linked both work)."))

        try:
            data = read_image_bytes(image_node, self.svg_path())
        except ImageLoadError as error:
            self._abort(str(error))

        app = wx.App()
        wx_image = wx.Image(io.BytesIO(data))
        if not wx_image.IsOk():
            self._abort(_("Ink/Stitch can't read this picture. "
                          "Please use a PNG, JPEG, BMP or GIF image."))
        if wx_image.HasMask() or wx_image.HasAlpha():
            # draw transparent areas on white, like on fabric
            wx_image = _on_white(wx_image)

        placement = ImagePlacement(image_node, wx_image.GetWidth(), wx_image.GetHeight())
        settings = _load_settings()
        # shapes traced from this picture before, so they can be edited again
        loaded_shapes = load_traced_shapes(self.svg, placement)
        loaded_ids = [shape.source_id for shape in loaded_shapes]

        frame = DigitizeTraceFrame(
            wx_image,
            placement.pixels_per_mm,
            on_apply=self._on_apply,
            on_cancel=self._on_cancel,
            settings=settings,
            shapes=loaded_shapes,
            stitch_preview=StitchPreview(placement, self.svg),
        )
        frame.Show()
        _bring_to_front(frame)
        app.MainLoop()

        _save_settings(settings)

        if self.traced_shapes is None:
            # cancelled: don't touch the document
            sys.exit(0)

        if not apply_traced_shapes(self.svg, self.traced_shapes, loaded_ids, placement, self.uniqueId):
            # nothing changed: no need for an undo step in Inkscape
            sys.exit(0)

    def _on_apply(self, shapes):
        self.traced_shapes = shapes

    def _on_cancel(self):
        self.traced_shapes = None


def _bring_to_front(frame: wx.Frame):
    """Windows often opens a new program's window behind Inkscape: pull it forward."""
    frame.Raise()
    frame.SetWindowStyle(frame.GetWindowStyle() | wx.STAY_ON_TOP)

    def release():
        if frame:
            frame.SetWindowStyle(frame.GetWindowStyle() & ~wx.STAY_ON_TOP)
            frame.Raise()

    wx.CallLater(700, release)


def _on_white(image: wx.Image) -> wx.Image:
    width, height = image.GetWidth(), image.GetHeight()
    background = wx.Bitmap(width, height)
    dc = wx.MemoryDC(background)
    dc.SetBackground(wx.WHITE_BRUSH)
    dc.Clear()
    dc.DrawBitmap(wx.Bitmap(image), 0, 0, True)
    dc.SelectObject(wx.NullBitmap)
    return background.ConvertToImage()


def _load_settings() -> TraceSettings:
    settings = TraceSettings()
    try:
        saved = global_settings[SETTINGS_KEY]
    except KeyError:
        return settings
    try:
        if saved.get("stitch_type") in [stitch_type.key for stitch_type in STITCH_TYPES]:
            settings.stitch_type = saved["stitch_type"]
        if isinstance(saved.get("color"), str) and saved["color"].startswith("#"):
            settings.color = saved["color"]
        settings.width_mm = min(20.0, max(0.5, float(saved.get("width_mm", settings.width_mm))))
    except (AttributeError, TypeError, ValueError):
        pass
    return settings


def _save_settings(settings: TraceSettings):
    try:
        global_settings[SETTINGS_KEY] = {
            "stitch_type": settings.stitch_type,
            "color": settings.color,
            "width_mm": settings.width_mm,
        }
    except OSError:
        pass
