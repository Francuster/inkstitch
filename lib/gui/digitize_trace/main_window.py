# Authors: see git history
#
# Copyright (c) 2026 Authors
# Licensed under the GNU GPL version 3.0 or later.  See the file LICENSE for details.

from __future__ import annotations

from typing import Callable, List, Optional

import wx

from ...digitize_trace.shapes import (FILL, STITCH_TYPES, TracedShape,
                                      get_stitch_type)
from ...i18n import N_, _
from .canvas import (EDIT, SELECT, STITCHES, TRACE, VECTOR, TraceCanvas,
                     TraceSettings)
from .side_panel import ShapesNotebook

HELP_TEXT = {
    SELECT: (
        N_("Select:  Click a shape to select it  •  Shift+click: select more  •  Drag a box around shapes  "
           "•  Drag a selected shape to move all selected shapes  •  Arrow keys: nudge (Shift: 10x)"),
        N_("Delete: delete the selected shapes  •  Ctrl+A: select all  •  Double click a shape: edit its points"),
    ),
    TRACE: (
        N_("Trace:  Left click: corner point  •  Right click: curve point  •  Double click or Enter: finish  "
           "•  C or click the first point: close shape  •  Backspace: remove last point"),
        N_("H: trace a hole in the selected fill, or one more line of the selected running stitch"),
    ),
    EDIT: (
        N_("Edit points:  Click a shape to select it  •  Drag a point to move it  •  Click the outline: "
           "add corner  •  Right click the outline: add curve point"),
        N_("Right click a point: corner ↔ curve  •  Delete or Backspace: remove the selected point  "
           "•  Shift+Delete: fill the hole of the selected point  •  C: close an open shape  •  H: add a hole / line"),
    ),
    None: (
        N_("Ctrl+Z / Ctrl+Y: undo / redo  •  Esc: drop shape / deselect  •  Ctrl+click: pick thread color  "
           "•  Wheel: zoom  •  Middle drag or Space+drag: pan  •  F: fit  •  V: vector / stitches view"),
    ),
}


class DigitizeTraceFrame(wx.Frame):
    def __init__(self, image: wx.Image, pixels_per_mm: float,
                 on_apply: Callable[[List[TracedShape]], None],
                 on_cancel: Callable[[], None],
                 settings: Optional[TraceSettings] = None,
                 title: Optional[str] = None,
                 shapes: Optional[List[TracedShape]] = None,
                 stitch_preview=None):
        display = wx.Display(0).GetClientArea()
        size = (int(display.width * 0.85), int(display.height * 0.85))
        super().__init__(None, title=title or _("Ink/Stitch Digitize Trace"), size=size)

        self.on_apply = on_apply
        self.on_cancel = on_cancel
        self.settings = settings or TraceSettings()
        self.finished = False

        panel = wx.Panel(self)
        self.canvas = TraceCanvas(panel, image, pixels_per_mm,
                                  get_settings=lambda: self.settings,
                                  on_change=self.on_canvas_change,
                                  on_pick_color=self.on_pick_color,
                                  shapes=shapes,
                                  stitch_preview=stitch_preview)

        toolbar = self._build_toolbar(panel)
        self.side = ShapesNotebook(panel, self.canvas, run=self._run)
        side = self.side

        self.help = wx.StaticText(panel)
        self.help.SetForegroundColour(wx.Colour(90, 90, 90))
        self.help.SetFont(self.help.GetFont().Smaller())

        cancel_button = wx.Button(panel, wx.ID_CANCEL, _("Cancel"))
        apply_button = wx.Button(panel, wx.ID_OK, _("Insert into Inkscape"))
        apply_button.SetDefault()
        cancel_button.Bind(wx.EVT_BUTTON, lambda event: self.Close())
        apply_button.Bind(wx.EVT_BUTTON, lambda event: self.apply())

        middle = wx.BoxSizer(wx.HORIZONTAL)
        middle.Add(self.canvas, 1, wx.EXPAND)
        middle.Add(side, 0, wx.EXPAND | wx.LEFT, 8)

        bottom = wx.BoxSizer(wx.HORIZONTAL)
        bottom.Add(self.help, 1, wx.ALIGN_CENTER_VERTICAL)
        bottom.Add(cancel_button, 0, wx.LEFT, 8)
        bottom.Add(apply_button, 0, wx.LEFT, 8)

        sizer = wx.BoxSizer(wx.VERTICAL)
        sizer.Add(toolbar, 0, wx.EXPAND | wx.ALL, 8)
        sizer.Add(middle, 1, wx.EXPAND | wx.LEFT | wx.RIGHT, 8)
        sizer.Add(bottom, 0, wx.EXPAND | wx.ALL, 8)
        panel.SetSizer(sizer)
        self.panel = panel

        self.CreateStatusBar()
        self.Bind(wx.EVT_CLOSE, self.on_close)
        self.Bind(wx.EVT_CHAR_HOOK, self.on_char_hook)

        self.on_canvas_change()
        self.Centre()
        wx.CallAfter(self.canvas.fit)
        wx.CallAfter(self.canvas.SetFocus)

    # ----------------------------------------------------------- layout

    def _build_toolbar(self, parent):
        sizer = wx.WrapSizer(wx.HORIZONTAL)

        self.select_button = wx.ToggleButton(parent, label=_("Select (S)"))
        self.select_button.SetToolTip(_("Select shapes and move them. Several selected shapes move together."))
        self.select_button.Bind(wx.EVT_TOGGLEBUTTON, lambda event: self._set_mode(SELECT))
        sizer.Add(self.select_button, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 2)

        self.trace_button = wx.ToggleButton(parent, label=_("Trace (T)"))
        self.trace_button.SetToolTip(_("Add new shapes: left click for corners, right click for curves."))
        self.trace_button.Bind(wx.EVT_TOGGLEBUTTON, lambda event: self._set_mode(TRACE))
        sizer.Add(self.trace_button, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 2)

        self.edit_button = wx.ToggleButton(parent, label=_("Edit points (E)"))
        self.edit_button.SetToolTip(_("Change finished shapes: move, add and delete points."))
        self.edit_button.Bind(wx.EVT_TOGGLEBUTTON, lambda event: self._set_mode(EDIT))
        sizer.Add(self.edit_button, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 12)

        sizer.Add(wx.StaticText(parent, label=_("Stitch type:")), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 4)
        self.stitch_choice = wx.Choice(parent, choices=[_(stitch_type.label) for stitch_type in STITCH_TYPES])
        self.stitch_choice.Bind(wx.EVT_CHOICE, self.on_settings_changed)
        sizer.Add(self.stitch_choice, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 12)

        self.width_label = wx.StaticText(parent, label=_("Satin width (mm):"))
        sizer.Add(self.width_label, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 4)
        self.width_ctrl = wx.SpinCtrlDouble(parent, min=0.5, max=20.0, inc=0.1, initial=self.settings.width_mm,
                                            size=(90, -1))
        self.width_ctrl.SetDigits(1)
        self.width_ctrl.Bind(wx.EVT_SPINCTRLDOUBLE, self.on_settings_changed)
        self.width_ctrl.Bind(wx.EVT_TEXT, self.on_settings_changed)
        sizer.Add(self.width_ctrl, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 12)

        sizer.Add(wx.StaticText(parent, label=_("Thread color:")), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 4)
        self.color_ctrl = wx.ColourPickerCtrl(parent, colour=wx.Colour(self.settings.color))
        self.color_ctrl.SetToolTip(_("Tip: Ctrl+click on the picture to pick a color from it."))
        self.color_ctrl.Bind(wx.EVT_COLOURPICKER_CHANGED, self.on_settings_changed)
        sizer.Add(self.color_ctrl, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 12)

        self.part_button = wx.Button(parent, label=_("Add hole / line (H)"), style=wx.BU_EXACTFIT)
        self.part_button.SetToolTip(_("Trace a hole in the selected fill (for eyes, for example), "
                                      "or one more line of the selected running stitch."))
        self.part_button.Bind(wx.EVT_BUTTON, lambda event: self._run(self.canvas.start_part))
        sizer.Add(self.part_button, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 2)

        self.remove_part_button = wx.Button(parent, label=_("Fill hole"), style=wx.BU_EXACTFIT)
        self.remove_part_button.SetToolTip(_("In Edit points, click a point of a hole, then press this to fill the "
                                             "hole (Shift+Delete). For a combined running stitch it removes "
                                             "that line."))
        self.remove_part_button.Bind(wx.EVT_BUTTON, lambda event: self._run(self.canvas.remove_outline))
        sizer.Add(self.remove_part_button, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 12)

        sizer.Add(wx.StaticText(parent, label=_("View:")), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 4)
        self.view_choice = wx.Choice(parent, choices=[_("Vector"), _("Stitches")])
        self.view_choice.SetToolTip(_("Vector shows the outlines. Stitches shows the stitches Ink/Stitch "
                                      "will sew (V)."))
        self.view_choice.SetSelection(0)
        self.view_choice.Enable(self.canvas.stitch_preview is not None)
        self.view_choice.Bind(wx.EVT_CHOICE, self.on_view_changed)
        sizer.Add(self.view_choice, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 8)

        sizer.Add(wx.StaticText(parent, label=_("Opacity:")), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 4)
        self.opacity_slider = wx.Slider(parent, value=100, minValue=0, maxValue=100, size=(110, -1))
        self.opacity_slider.SetToolTip(_("How solid the shapes and stitches are drawn over the picture."))
        self.opacity_slider.Bind(wx.EVT_SLIDER, self.on_opacity_changed)
        sizer.Add(self.opacity_slider, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 12)

        for label, tip, action in (
            (_("Finish"), _("Finish the shape (Enter or double click)"), lambda: self.canvas.finish()),
            (_("Close shape"), _("Close the shape back to its first point (C)"),
             lambda: self.canvas.finish(closed=True)),
            (_("Undo"), _("Undo (Ctrl+Z)"), self.canvas.undo),
            (_("Redo"), _("Redo (Ctrl+Y)"), self.canvas.redo),
            (_("Fit"), _("Show the whole picture (F)"), self.canvas.fit),
        ):
            button = wx.Button(parent, label=label, style=wx.BU_EXACTFIT)
            button.SetToolTip(tip)
            button.Bind(wx.EVT_BUTTON, lambda event, action=action: self._run(action))
            sizer.Add(button, 0, wx.ALIGN_CENTER_VERTICAL | wx.LEFT, 4)

        return sizer

    def on_view_changed(self, event):
        self.canvas.set_view(STITCHES if self.view_choice.GetSelection() == 1 else VECTOR)
        self.canvas.SetFocus()

    def on_opacity_changed(self, event):
        self.canvas.set_opacity(self.opacity_slider.GetValue() / 100)

    def _run(self, action):
        action()
        self.canvas.SetFocus()

    def _set_mode(self, mode):
        self.canvas.set_mode(mode)
        self.canvas.SetFocus()

    # ---------------------------------------------------------- settings

    def _sync_controls(self):
        """Show the settings of the active shape (or of the next shape) in the toolbar."""
        shape = self.canvas.active_shape()
        source = shape if shape is not None else self.settings
        index = [stitch_type.key for stitch_type in STITCH_TYPES].index(source.stitch_type)
        self.stitch_choice.SetSelection(index)
        if abs(self.width_ctrl.GetValue() - source.width_mm) > 1e-6:
            self.width_ctrl.SetValue(source.width_mm)
        self.color_ctrl.SetColour(wx.Colour(source.color))
        uses_width = get_stitch_type(source.stitch_type).uses_width
        self.width_ctrl.Enable(uses_width)
        self.width_label.Enable(uses_width)

    def on_settings_changed(self, event):
        index = self.stitch_choice.GetSelection()
        if index == wx.NOT_FOUND:
            return
        self.settings.stitch_type = STITCH_TYPES[index].key
        self.settings.width_mm = self.width_ctrl.GetValue()
        self.settings.color = self.color_ctrl.GetColour().GetAsString(wx.C2S_HTML_SYNTAX).lower()

        targets = self._settings_targets()
        new_settings = (self.settings.stitch_type, self.settings.width_mm, self.settings.color)
        if any(not shape.can_change_type_to(self.settings.stitch_type) for shape in targets):
            # e.g. a fill with holes can't become a running stitch
            wx.Bell()
            self.SetStatusText(_("Shapes with holes or several lines can only switch between similar stitch types."))
            self._sync_controls()
            return
        if any((shape.stitch_type, shape.width_mm, shape.color) != new_settings for shape in targets):
            self.canvas.push_undo()
            for shape in self._settings_targets():
                shape.stitch_type, shape.width_mm, shape.color = new_settings

        uses_width = get_stitch_type(self.settings.stitch_type).uses_width
        self.width_ctrl.Enable(uses_width)
        self.width_label.Enable(uses_width)
        self.side.refresh()
        self.canvas.Refresh()
        if not isinstance(event.GetEventObject(), wx.SpinCtrlDouble):
            # give the keyboard back to the picture so shortcuts keep working
            self.canvas.SetFocus()

    def _settings_targets(self) -> List[TracedShape]:
        """The shapes the toolbar settings apply to: the active shape and any other selected shapes."""
        shape = self.canvas.active_shape()
        if shape is None:
            return []
        targets = [shape]
        if self.canvas.current is None:
            targets += [self.canvas.shapes[i] for i in sorted(self.canvas.extra_selection)]
        return targets

    def on_pick_color(self, color: str):
        self.color_ctrl.SetColour(wx.Colour(color))
        event = wx.CommandEvent(wx.wxEVT_COLOURPICKER_CHANGED)
        event.SetEventObject(self.color_ctrl)
        self.on_settings_changed(event)

    # ------------------------------------------------------------ shapes

    def on_canvas_change(self):
        mode = self.canvas.mode
        self.select_button.SetValue(mode == SELECT)
        self.trace_button.SetValue(mode == TRACE)
        self.edit_button.SetValue(mode == EDIT)
        lines = [_(line) for line in HELP_TEXT[mode] + HELP_TEXT[None]]
        label = "\n".join(lines)
        if self.help.GetLabel() != label:
            self.help.SetLabel(label)
            if hasattr(self, "panel"):
                self.panel.Layout()
        if hasattr(self, "side"):
            self.side.refresh()
        self._sync_controls()
        self._update_buttons()

    def _update_buttons(self):
        shape = self.canvas._selected_shape()
        if self.canvas.part_target is not None:
            self.part_button.SetLabel(_("Tracing hole / line..."))
        elif self.canvas.current is None and shape is not None and shape.category == FILL:
            self.part_button.SetLabel(_("Add hole (H)"))
        elif self.canvas.current is None and self.canvas.can_add_part():
            self.part_button.SetLabel(_("Add line (H)"))
        else:
            self.part_button.SetLabel(_("Add hole / line (H)"))
        self.part_button.Enable(self.canvas.can_add_part() and self.canvas.part_target is None)
        selected_shape = self.canvas._selected_shape()
        if selected_shape is not None and selected_shape.category != FILL and selected_shape.parts:
            self.remove_part_button.SetLabel(_("Remove line"))
        else:
            self.remove_part_button.SetLabel(_("Fill hole"))
        self.remove_part_button.Enable(self.canvas.can_remove_outline())
        self.view_choice.SetSelection(1 if self.canvas.view == STITCHES else 0)
        if hasattr(self, "panel"):
            self.panel.Layout()

    # ---------------------------------------------------------- keyboard

    def on_char_hook(self, event):
        focus = wx.Window.FindFocus()
        typing = isinstance(focus, (wx.TextCtrl, wx.SpinCtrlDouble)) or \
            (focus is not None and isinstance(focus.GetParent(), wx.SpinCtrlDouble))
        if focus is self.canvas or typing:
            event.Skip()
            return
        if not self.canvas.handle_shortcut(event):
            event.Skip()

    # ----------------------------------------------------------- closing

    def apply(self):
        if self.canvas.current is not None:
            self.canvas.finish()
        self.finished = True
        self.on_apply(self.canvas.all_shapes())
        self.Destroy()

    def cancel(self):
        self.finished = True
        self.on_cancel()
        self.Destroy()

    def _has_changes(self) -> bool:
        return bool(self.canvas.undo_stack) or self.canvas.current is not None

    def on_close(self, event):
        if self.finished:
            event.Skip()
            return
        if not self._has_changes():
            self.cancel()
            return
        answer = wx.MessageBox(_("Insert the traced shapes into Inkscape?"), _("Digitize Trace"),
                               wx.YES_NO | wx.CANCEL | wx.ICON_QUESTION, self)
        if answer == wx.YES:
            self.apply()
        elif answer == wx.NO:
            self.cancel()
        else:
            event.Veto()
