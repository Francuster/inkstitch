# Authors: see git history
#
# Copyright (c) 2026 Authors
# Licensed under the GNU GPL version 3.0 or later.  See the file LICENSE for details.

from __future__ import annotations

from typing import Callable, List, NamedTuple, Optional

import wx

SWATCH = 14
PADDING = 4
EYE_WIDTH = 24


class ListItem(NamedTuple):
    color: str
    text: str
    in_progress: bool = False
    hidden: Optional[bool] = None     # None: no eye button on this row


class ShapeList(wx.VListBox):
    """A list of shapes or colors, each with a swatch of its thread color.

    With on_toggle_eye, every row gets an eye button that shows or hides the shape.
    """

    def __init__(self, parent, on_toggle_eye: Optional[Callable[[int], None]] = None, **kwargs):
        super().__init__(parent, style=wx.LB_MULTIPLE | wx.BORDER_THEME, **kwargs)
        self.items: List[ListItem] = []
        self.on_toggle_eye = on_toggle_eye
        self.SetBackgroundColour(wx.SystemSettings.GetColour(wx.SYS_COLOUR_LISTBOX))
        # the row clicked last: the main selection when several rows are selected
        self.clicked_row = wx.NOT_FOUND
        self.Bind(wx.EVT_LEFT_DOWN, self._on_left_down)
        self.Bind(wx.EVT_LEFT_DCLICK, self._on_left_down)

    def _on_left_down(self, event):
        row = self.VirtualHitTest(event.GetY())
        if (self.on_toggle_eye is not None and row != wx.NOT_FOUND and event.GetX() < EYE_WIDTH
                and self.items[row].hidden is not None):
            # the eye button: show / hide without changing the selection
            self.on_toggle_eye(row)
            return
        self.clicked_row = row
        event.Skip()

    def set_items(self, items: List[ListItem]):
        if items != self.items:
            self.items = list(items)
            self.SetItemCount(len(self.items))
            self.Refresh()

    def selected_rows(self) -> List[int]:
        rows = []
        item, cookie = self.GetFirstSelected()
        while item != wx.NOT_FOUND:
            rows.append(item)
            item, cookie = self.GetNextSelected(cookie)
        return rows

    def select_rows(self, rows):
        self.DeselectAll()
        for row in sorted(rows):
            if 0 <= row < self.GetItemCount():
                self.Select(row, True)
        self.Refresh()

    def OnMeasureItem(self, n):
        return max(SWATCH, self.GetCharHeight()) + 2 * PADDING

    def OnDrawItem(self, dc, rect, n):
        item = self.items[n]
        selected = self.IsSelected(n)
        text_colour = wx.SystemSettings.GetColour(wx.SYS_COLOUR_HIGHLIGHTTEXT if selected
                                                  else wx.SYS_COLOUR_LISTBOXTEXT)
        x = rect.x + PADDING
        if self.on_toggle_eye is not None:
            if item.hidden is not None:
                _draw_eye(dc, x, rect.y + rect.height // 2, item.hidden, text_colour)
            x = rect.x + EYE_WIDTH

        swatch_y = rect.y + (rect.height - SWATCH) // 2
        dc.SetPen(wx.Pen(wx.Colour(60, 60, 60)))
        colour = wx.Colour(item.color)
        if item.hidden:
            # faded swatch for hidden shapes
            colour = wx.Colour(colour.Red(), colour.Green(), colour.Blue()).ChangeLightness(170)
        dc.SetBrush(wx.Brush(colour))
        dc.DrawRectangle(x, swatch_y, SWATCH, SWATCH)

        font = self.GetFont()
        if item.in_progress or item.hidden:
            font = font.Italic()
        dc.SetFont(font)
        if item.hidden and not selected:
            text_colour = wx.SystemSettings.GetColour(wx.SYS_COLOUR_GRAYTEXT)
        dc.SetTextForeground(text_colour)
        text_y = rect.y + (rect.height - dc.GetCharHeight()) // 2
        dc.DrawText(item.text, x + PADDING + SWATCH, text_y)


def _draw_eye(dc, left: int, center_y: int, hidden: bool, colour: wx.Colour):
    """A small eye; crossed out when the shape is hidden."""
    width, height = 16, 9
    if hidden:
        colour = wx.Colour(150, 150, 150)
    dc.SetPen(wx.Pen(colour, 1))
    dc.SetBrush(wx.TRANSPARENT_BRUSH)
    dc.DrawEllipse(left, center_y - height // 2, width, height)
    if not hidden:
        dc.SetBrush(wx.Brush(colour))
        dc.DrawCircle(left + width // 2, center_y, 2)
    else:
        dc.SetPen(wx.Pen(colour, 2))
        dc.DrawLine(left + 1, center_y + height // 2 + 1, left + width - 1, center_y - height // 2 - 1)
