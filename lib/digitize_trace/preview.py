# Authors: see git history
#
# Copyright (c) 2026 Authors
# Licensed under the GNU GPL version 3.0 or later.  See the file LICENSE for details.

"""Stitch preview for the tracing window: the real Ink/Stitch stitches of each shape."""

from __future__ import annotations

import copy
from typing import Dict, List, Optional, Tuple

import inkex

from ..elements import nodes_to_elements
from .attributes import TRACE_DATA
from .image import ImagePlacement
from .shapes import TracedShape
from .svg_output import STITCH_TYPE_ATTRIBUTES, write_shape

Point = Tuple[float, float]
# one run of stitches without a jump, in image pixels
StitchRun = List[Point]

# a document without viewBox scaling, so document px are the identity
_EMPTY_SVG = ('<svg xmlns="http://www.w3.org/2000/svg" '
              'xmlns:inkstitch="http://inkstitch.org/namespace" '
              'width="1000px" height="1000px" viewBox="0 0 1000 1000"></svg>')

INKSTITCH_PREFIX = "{%s}" % inkex.NSS['inkstitch']


class StitchPreview:
    """Computes stitches for traced shapes, with a cache so unchanged shapes are not redone."""

    def __init__(self, placement: ImagePlacement, svg=None):
        self.placement = placement
        self.svg = svg
        self._cache: Dict[tuple, List[StitchRun]] = {}

    def _user_params(self, shape: TracedShape) -> Dict[str, str]:
        """Ink/Stitch settings the user changed later on a reloaded path (fill angle, spacing...)."""
        if self.svg is None or not shape.source_id or shape.stitch_type != shape.loaded_stitch_type:
            return {}
        node = self.svg.getElementById(shape.source_id)
        if node is None:
            return {}
        skip = set(STITCH_TYPE_ATTRIBUTES) | {TRACE_DATA}
        return {key: value for key, value in node.attrib.items()
                if key.startswith(INKSTITCH_PREFIX) and key not in skip}

    def key(self, shape: TracedShape) -> tuple:
        return (shape.signature(), tuple(sorted(self._user_params(shape).items())))

    def cached(self, shape: TracedShape) -> Optional[List[StitchRun]]:
        return self._cache.get(self.key(shape))

    def stitches(self, shape: TracedShape) -> List[StitchRun]:
        key = self.key(shape)
        if key not in self._cache:
            if len(self._cache) > 500:
                self._cache.clear()
            self._cache[key] = self._compute(shape)
        return self._cache[key]

    def _compute(self, shape: TracedShape) -> List[StitchRun]:
        if shape.stitch_type == "path_only":
            return []
        root = inkex.load_svg(_EMPTY_SVG).getroot()
        node = inkex.PathElement()
        node.set('id', "preview")
        root.append(node)
        try:
            # work on a copy: writing cleans up the points, the window's shape must not change
            if not write_shape(node, copy.deepcopy(shape), self.placement, lambda point: point, is_new=True):
                return []
            for key, value in self._user_params(shape).items():
                node.set(key, value)
            runs: List[StitchRun] = []
            for element in nodes_to_elements([node]):
                if type(element).__name__.startswith("Sew"):
                    continue
                for group in element.to_stitch_groups(None):
                    run = [self.placement.to_pixel((stitch.x, stitch.y)) for stitch in group.stitches]
                    if len(run) >= 2:
                        runs.append(run)
            return runs
        except Exception:
            # a shape Ink/Stitch can't stitch yet (e.g. while it is being edited): show no stitches
            return []
