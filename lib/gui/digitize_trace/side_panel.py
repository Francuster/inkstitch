# Authors: see git history
#
# Copyright (c) 2026 Authors
# Licensed under the GNU GPL version 3.0 or later.  See the file LICENSE for details.

"""The tabs beside the picture: the shapes in stitch order, and the thread colors in order."""

from __future__ import annotations

from typing import Callable, List

import wx

from ...digitize_trace.shapes import (color_blocks, group_by_color_order,
                                      move_color_block_order)
from ...i18n import _
from .canvas import EDIT, SELECT, TraceCanvas
from .shape_list import ListItem, ShapeList


class ShapesNotebook(wx.Notebook):
    def __init__(self, parent, canvas: TraceCanvas, run: Callable[[Callable], None]):
        super().__init__(parent, size=(280, -1))
        self.canvas = canvas
        self.run = run
        self._syncing = False

        self.AddPage(self._build_stitch_page(), _("Stitch order"))
        self.AddPage(self._build_color_page(), _("Color order"))
        self.Bind(wx.EVT_NOTEBOOK_PAGE_CHANGED, lambda event: (self.refresh(), event.Skip()))

    # ------------------------------------------------------------ layout

    def _buttons(self, page, specs) -> wx.BoxSizer:
        sizer = wx.BoxSizer(wx.HORIZONTAL)
        buttons = []
        for label, tip, action in specs:
            button = wx.Button(page, label=label, style=wx.BU_EXACTFIT)
            if tip:
                button.SetToolTip(tip)
            button.Bind(wx.EVT_BUTTON, lambda event, action=action: self.run(action))
            sizer.Add(button, 1, wx.RIGHT, 4)
            buttons.append(button)
        self._last_buttons = buttons
        return sizer

    def _build_stitch_page(self):
        page = wx.Panel(self)
        sizer = wx.BoxSizer(wx.VERTICAL)
        self.shape_list = ShapeList(page, on_toggle_eye=self.toggle_eye)
        self.shape_list.SetToolTip(_("The shapes in the order they are stitched. Click the eye to hide or show "
                                     "a shape here (it is still stitched). Ctrl+click or Shift+click to select "
                                     "several shapes."))
        self.shape_list.Bind(wx.EVT_LISTBOX, self.on_shape_selected)
        sizer.Add(self.shape_list, 1, wx.EXPAND | wx.ALL, 4)

        sizer.Add(self._buttons(page, (
            (_("Up"), _("Stitch the selected shape earlier"), lambda: self.move_selected(-1)),
            (_("Down"), _("Stitch the selected shape later"), lambda: self.move_selected(1)),
            (_("Delete"), _("Delete the selected shapes"), self.canvas.delete_selected),
        )), 0, wx.EXPAND | wx.LEFT | wx.RIGHT, 4)
        sizer.Add(self._buttons(page, (
            (_("Combine"), _("Join the selected running stitch shapes into one shape "
                             "(one color, one stitch object)."), self.canvas.combine_selected),
            (_("Split"), _("Turn the lines of the selected running stitch back into separate shapes."),
             self.canvas.split_selected),
        )), 0, wx.EXPAND | wx.ALL, 4)
        self.combine_button, self.split_button = self._last_buttons
        page.SetSizer(sizer)
        return page

    def _build_color_page(self):
        page = wx.Panel(self)
        sizer = wx.BoxSizer(wx.VERTICAL)
        self.color_summary = wx.StaticText(page)
        sizer.Add(self.color_summary, 0, wx.EXPAND | wx.ALL, 4)
        self.color_list = ShapeList(page)
        self.color_list.SetToolTip(_("Thread colors in the order they are sewn. Every row is one thread change. "
                                     "Click a color to select all its shapes."))
        self.color_list.Bind(wx.EVT_LISTBOX, self.on_color_selected)
        sizer.Add(self.color_list, 1, wx.EXPAND | wx.LEFT | wx.RIGHT, 4)

        sizer.Add(self._buttons(page, (
            (_("Up"), _("Sew this color earlier (moves all its shapes)"), lambda: self.move_color(-1)),
            (_("Down"), _("Sew this color later (moves all its shapes)"), lambda: self.move_color(1)),
        )), 0, wx.EXPAND | wx.ALL, 4)
        sizer.Add(self._buttons(page, (
            (_("Group same colors"),
             _("Change the stitch order so every color is sewn in one go. Colors keep the order in which they "
               "first appear. Note: shapes that overlap may then be stitched in a different stacking order."),
             self.group_colors),
        )), 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 4)
        self.group_button = self._last_buttons[0]
        page.SetSizer(sizer)
        return page

    # ------------------------------------------------------------ refresh

    def refresh(self):
        self._syncing = True
        try:
            self._refresh_shapes()
            self._refresh_colors()
            self.combine_button.Enable(self.canvas.can_combine())
            self.split_button.Enable(self.canvas.can_split())
        finally:
            self._syncing = False

    def _refresh_shapes(self):
        canvas = self.canvas
        items = [ListItem(shape.color, f"{number}. {shape.describe()}", False, shape.hidden)
                 for number, shape in enumerate(canvas.shapes, start=1)]
        if canvas.part_target is not None and canvas.part_target < len(items):
            item = items[canvas.part_target]
            items[canvas.part_target] = item._replace(text=item.text + "  " + _("(tracing hole / line...)"),
                                                      in_progress=True)
        elif canvas.current is not None:
            items.append(ListItem(canvas.current.color, _("(tracing...) ") + canvas.current.describe(), True, None))
        self.shape_list.set_items(items)

        if canvas.current is not None and canvas.part_target is None:
            wanted = {len(items) - 1}
        else:
            wanted = set(canvas.selected_indices())
        if wanted != set(self.shape_list.selected_rows()):
            self.shape_list.select_rows(wanted)
            if wanted:
                self.shape_list.ScrollToRow(min(wanted))

    def _blocks(self):
        return color_blocks(self.canvas.shapes)

    def _refresh_colors(self):
        blocks = self._blocks()
        seen = set()
        items = []
        for number, (color, indices) in enumerate(blocks, start=1):
            count = len(indices)
            text = f"{number}. {color.upper()}  —  " + (_("1 shape") if count == 1 else _("%d shapes") % count)
            if color in seen:
                # sewing this color again means one more thread change than needed
                text += "  " + _("(again)")
            seen.add(color)
            items.append(ListItem(color, text))
        self.color_list.set_items(items)

        changes = max(0, len(blocks) - 1)
        colors_text = _("1 color") if len(seen) == 1 else _("%d colors") % len(seen)
        changes_text = _("1 thread change") if changes == 1 else _("%d thread changes") % changes
        summary = f"{colors_text}, {changes_text}"
        if len(blocks) > len(seen):
            summary += "\n" + _("Some colors are sewn more than once.")
        if self.color_summary.GetLabel() != summary:
            self.color_summary.SetLabel(summary)
            self.color_summary.GetParent().Layout()
        self.group_button.Enable(len(blocks) > len(seen))

        selected = set(self.canvas.selected_indices())
        wanted = {row for row, (_color, indices) in enumerate(blocks) if selected and set(indices) <= selected}
        if wanted != set(self.color_list.selected_rows()):
            self.color_list.select_rows(wanted)

    # ------------------------------------------------------------ actions

    def toggle_eye(self, row: int):
        if row < len(self.canvas.shapes):
            self.canvas.toggle_hidden(row)
            self.canvas.SetFocus()

    def on_shape_selected(self, event):
        if self._syncing:
            return
        rows = [row for row in self.shape_list.selected_rows() if row < len(self.canvas.shapes)]
        if self.canvas.current is not None and not rows:
            return
        primary = self.shape_list.clicked_row
        if primary not in rows:
            primary = rows[0] if rows else None
        self.canvas.select(primary, set(rows))
        if self.canvas.selected is not None and self.canvas.mode not in (EDIT, SELECT):
            # picking a shape in the list means: I want to change it
            self.canvas.set_mode(EDIT if len(rows) == 1 else SELECT)
        elif len(rows) > 1 and self.canvas.mode == EDIT:
            self.canvas.set_mode(SELECT)
            self.canvas.select(primary, set(rows))
        self.canvas._changed()

    def on_color_selected(self, event):
        if self._syncing:
            return
        blocks = self._blocks()
        indices: List[int] = []
        for row in self.color_list.selected_rows():
            if row < len(blocks):
                indices.extend(blocks[row][1])
        if self.canvas.current is not None:
            self.canvas.finish()
        # a color's shapes are selected together, ready to be moved or recolored
        self.canvas.set_mode(SELECT)
        self.canvas.select_many(indices)

    def move_selected(self, direction: int):
        index = self.canvas.selected
        if index is None or self.canvas.extra_selection:
            wx.Bell()
            return
        self.canvas.move_shape(index, direction)

    def move_color(self, direction: int):
        rows = self.color_list.selected_rows()
        if len(rows) != 1:
            wx.Bell()
            return
        order = move_color_block_order(self.canvas.shapes, rows[0], direction)
        if order is None:
            wx.Bell()
            return
        self.canvas.apply_order(order)

    def group_colors(self):
        self.canvas.apply_order(group_by_color_order(self.canvas.shapes))
