# Authors: see git history
#
# Copyright (c) 2026 Authors
# Licensed under the GNU GPL version 3.0 or later.  See the file LICENSE for details.

"""Find the image to trace and map its pixels to document coordinates."""

from __future__ import annotations

import base64
import json
import os
import re
from math import sqrt
from typing import List, Optional, Tuple
from urllib.parse import unquote, urlparse
from urllib.request import url2pathname

import inkex

from ..svg import PIXELS_PER_MM
from ..svg.path import get_node_transform
from ..svg.tags import SVG_IMAGE_TAG, XLINK_HREF
from .attributes import TRACE_DATA, TRACE_GROUP

SODIPODI_ABSREF = inkex.addNS('absref', 'sodipodi')


class ImageLoadError(Exception):
    pass


def _traced_image_id(node) -> Optional[str]:
    """The picture a traced path or traced group was made from."""
    image_id = node.get(TRACE_GROUP)
    if image_id:
        return image_id
    data = node.get(TRACE_DATA)
    if data:
        try:
            return json.loads(data).get("img")
        except (ValueError, AttributeError):
            return None
    return None


def find_trace_image(svg) -> Optional[inkex.BaseElement]:
    """Return the selected image (or the image of a selected traced shape), or the only image."""
    for node in svg.selection:
        if node.tag == SVG_IMAGE_TAG:
            return node
        # an image inside a selected group
        images = node.findall('.//' + SVG_IMAGE_TAG)
        if images:
            return images[0]
        # a traced shape (or its group) was selected: reopen its picture
        for candidate in [node] + list(node.iterancestors()):
            image_id = _traced_image_id(candidate)
            if image_id:
                image = svg.getElementById(image_id)
                if image is not None and image.tag == SVG_IMAGE_TAG:
                    return image

    images = svg.findall('.//' + SVG_IMAGE_TAG)
    if len(images) == 1:
        return images[0]
    if images and not svg.selection:
        # several images and nothing selected: use the topmost one
        return images[-1]
    return None


def _href(node) -> str:
    return (node.get(XLINK_HREF) or node.get('href') or "").strip()


def read_image_bytes(node, document_folder: Optional[str] = None) -> bytes:
    """Return the raw file contents (PNG, JPEG...) of an embedded or linked image."""
    href = _href(node)
    if not href:
        raise ImageLoadError("The image has no picture data (missing href).")

    if href.startswith("data:"):
        return _decode_data_uri(href)

    for candidate in _file_candidates(node, href, document_folder):
        if candidate and os.path.isfile(candidate):
            with open(candidate, "rb") as image_file:
                return image_file.read()

    raise ImageLoadError("The linked image file could not be found: %s" % href)


def _decode_data_uri(href: str) -> bytes:
    match = re.match(r"data:[^,]*?(;base64)?,(.*)", href, re.DOTALL)
    if not match:
        raise ImageLoadError("The embedded image data could not be read.")
    payload = match.group(2)
    if match.group(1):
        return base64.b64decode(re.sub(r"\s+", "", payload))
    return unquote(payload).encode("latin-1")


def _file_candidates(node, href: str, document_folder: Optional[str]) -> List[str]:
    candidates = []
    if href.startswith("file:"):
        candidates.append(url2pathname(urlparse(href).path))
    else:
        path = unquote(href)
        if os.path.isabs(path):
            candidates.append(path)
        if document_folder:
            candidates.append(os.path.join(document_folder, path))
        candidates.append(path)
    absref = node.get(SODIPODI_ABSREF)
    if absref:
        candidates.append(absref)
    return candidates


def _float(node, attribute: str, default: Optional[float]) -> Optional[float]:
    value = node.get(attribute)
    if value is None:
        return default
    try:
        # the units of an image's x/y/width/height are user units
        return float(re.sub(r"[a-z%]+$", "", value.strip()))
    except ValueError:
        return default


class ImagePlacement:
    """Maps image pixel coordinates to Ink/Stitch document coordinates (px at 96 dpi).

    The traced paths are written in document coordinates and placed next to the
    image with a correction transform, the same way other Ink/Stitch tools add
    new paths.
    """

    def __init__(self, node, pixel_width: int, pixel_height: int):
        self.node = node
        self.pixel_width = pixel_width
        self.pixel_height = pixel_height

        x = _float(node, 'x', 0.0) or 0.0
        y = _float(node, 'y', 0.0) or 0.0
        width = _float(node, 'width', None) or float(pixel_width)
        height = _float(node, 'height', None) or float(pixel_height)

        scale_x = width / pixel_width
        scale_y = height / pixel_height
        offset_x = offset_y = 0.0

        aspect = (node.get('preserveAspectRatio') or 'xMidYMid meet').split()
        align = aspect[0] if aspect else 'xMidYMid'
        if align != 'none':
            slice_mode = len(aspect) > 1 and aspect[1] == 'slice'
            scale = max(scale_x, scale_y) if slice_mode else min(scale_x, scale_y)
            spare_x = width - pixel_width * scale
            spare_y = height - pixel_height * scale
            offset_x = spare_x * _align_factor(align, 'x')
            offset_y = spare_y * _align_factor(align, 'y')
            scale_x = scale_y = scale

        pixel_to_local = inkex.Transform(
            (scale_x, 0.0, 0.0, scale_y, x + offset_x, y + offset_y))
        self.transform = get_node_transform(node) @ pixel_to_local
        self.inverse = -self.transform

    def to_document(self, point: Tuple[float, float]) -> Tuple[float, float]:
        result = self.transform.apply_to_point(point)
        return (result.x, result.y)

    def to_pixel(self, point: Tuple[float, float]) -> Tuple[float, float]:
        result = self.inverse.apply_to_point(point)
        return (result.x, result.y)

    @property
    def image_id(self) -> str:
        return self.node.get_id()

    @property
    def document_px_per_pixel(self) -> float:
        """Average size of one image pixel in document px."""
        a, b, c, d = self.transform.a, self.transform.b, self.transform.c, self.transform.d
        return sqrt(abs(a * d - b * c)) or 1.0

    @property
    def pixels_per_mm(self) -> float:
        return PIXELS_PER_MM / self.document_px_per_pixel


def _align_factor(align: str, axis: str) -> float:
    token = align[1:4] if axis == 'x' else align[5:8]
    return {'Min': 0.0, 'Mid': 0.5, 'Max': 1.0}.get(token, 0.5)
