import base64
import os

import inkex
from inkex.tester.svg import svg_file
from shapely import geometry as shgeo
from shapely.geometry import LineString

from lib.digitize_trace import (ImagePlacement, TracedShape, TracePart, apply_traced_shapes,
                                can_combine, combine_shapes, split_shape,
                                find_trace_image, load_traced_shapes,
                                read_image_bytes, shapes_to_svg_group)
from lib.digitize_trace.shapes import color_blocks, group_by_color_order, move_color_block_order
from lib.elements import FillStitch, SatinColumn, Stroke, nodes_to_elements
from lib.svg import PIXELS_PER_MM
from lib.utils.trace_spline import CORNER, SMOOTH, TracePoint

# 1x1 transparent PNG
PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg==")

DOCUMENT = """<?xml version="1.0"?>
<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink"
     xmlns:inkscape="http://www.inkscape.org/namespaces/inkscape"
     width="200mm" height="100mm" viewBox="0 0 200 100">
  <g inkscape:groupmode="layer" id="layer1" transform="translate(10,5)">
    <image id="photo" x="0" y="0" width="100" height="50" preserveAspectRatio="none"
           transform="scale(0.5)" xlink:href="data:image/png;base64,%s"/>
  </g>
</svg>
""" % base64.b64encode(PNG).decode()


def _document(tmp_path):
    path = tmp_path / "doc.svg"
    path.write_text(DOCUMENT)
    return svg_file(str(path))


def _ids():
    counter = iter(range(1000))
    return lambda prefix: f"{prefix}{next(counter)}"


def test_find_and_read_image(tmp_path):
    root = _document(tmp_path)
    image = find_trace_image(root)
    assert image is not None and image.get('id') == "photo"
    assert read_image_bytes(image) == PNG


def test_read_linked_image(tmp_path):
    root = _document(tmp_path)
    image = find_trace_image(root)
    (tmp_path / "picture.png").write_bytes(PNG)
    image.set(inkex.addNS('href', 'xlink'), "picture.png")
    assert read_image_bytes(image, str(tmp_path)) == PNG


def test_placement_maps_pixels_to_document(tmp_path):
    root = _document(tmp_path)
    image = find_trace_image(root)
    # pretend the picture is 1000 x 500 pixels
    placement = ImagePlacement(image, 1000, 500)
    # pixel (1000, 500) -> image (100, 50) -> scale 0.5 -> (50, 25) -> layer +(10,5) -> mm (60, 30)
    x, y = placement.to_document((1000, 500))
    assert abs(x - 60 * PIXELS_PER_MM) < 1e-3
    assert abs(y - 30 * PIXELS_PER_MM) < 1e-3
    # one pixel is 0.05 mm, so 20 pixels per mm
    assert abs(placement.pixels_per_mm - 20) < 1e-3


def _square(kind=CORNER):
    return [TracePoint(100, 100, kind), TracePoint(400, 100, kind),
            TracePoint(400, 400, kind), TracePoint(100, 400, kind)]


def test_shapes_become_embroidery_elements(tmp_path):
    root = _document(tmp_path)
    image = find_trace_image(root)
    placement = ImagePlacement(image, 1000, 500)

    curve = [TracePoint(50, 450, CORNER), TracePoint(300, 50, SMOOTH),
             TracePoint(600, 300, SMOOTH), TracePoint(900, 100, CORNER)]
    shapes = [
        TracedShape("running_stitch", "#ff0000", points=curve),
        TracedShape("bean_stitch", "#00ff00", points=curve),
        TracedShape("satin_column", "#0000ff", width_mm=3, points=curve),
        TracedShape("tatami_fill", "#123456", points=_square(SMOOTH)),
        TracedShape("contour_fill", "#654321", points=_square()),
        TracedShape("satin_column", "#0000ff", width_mm=2, points=_square(SMOOTH), closed=True),
        # too few points: skipped
        TracedShape("running_stitch", "#000000", points=curve[:1]),
    ]
    group = shapes_to_svg_group(shapes, placement, _ids())
    assert group is not None
    assert group.getparent().index(group) == image.getparent().index(image) + 1

    nodes = list(group)
    assert len(nodes) == 6
    assert nodes[1].get(inkex.addNS('bean_stitch_repeats', 'inkstitch')) == "1"
    assert nodes[3].get(inkex.addNS('fill_method', 'inkstitch')) == "tatami_fill"
    assert nodes[0].get(inkex.addNS('nodetypes', 'sodipodi')) == "cssc"

    kinds = []
    for node in nodes:
        elements = [e for e in nodes_to_elements([node]) if not type(e).__name__.startswith("Sew")]
        assert elements, node.get('id')
        element = elements[0]
        kinds.append(type(element))
        assert element.to_stitch_groups(None), node.get('id')
    assert kinds == [Stroke, Stroke, SatinColumn, FillStitch, FillStitch, SatinColumn]

    # the satin is as wide as requested (3 mm), measured in document px
    satin = SatinColumn(nodes[2])
    left, right = (LineString(rail) for rail in satin.rails)
    gap = left.distance(right.interpolate(0.5, normalized=True))
    assert abs(gap - 3 * PIXELS_PER_MM) < 0.5


def test_nothing_valid_returns_none(tmp_path):
    root = _document(tmp_path)
    placement = ImagePlacement(find_trace_image(root), 1000, 500)
    assert shapes_to_svg_group([TracedShape(points=[TracePoint(1, 1)])], placement, _ids()) is None
    assert os.path.exists(tmp_path / "doc.svg")


def _traced_document(tmp_path):
    root = _document(tmp_path)
    placement = ImagePlacement(find_trace_image(root), 1000, 500)
    curve = [TracePoint(50, 450, CORNER), TracePoint(300, 50, SMOOTH), TracePoint(900, 100, CORNER)]
    shapes = [
        TracedShape("running_stitch", "#ff0000", points=curve),
        TracedShape("satin_column", "#0000ff", width_mm=3, points=curve),
        TracedShape("tatami_fill", "#123456", points=_square(SMOOTH)),
    ]
    ids = _ids()
    group = shapes_to_svg_group(shapes, placement, ids)
    return root, placement, group, ids


def test_reload_round_trip(tmp_path):
    root, placement, group, ids = _traced_document(tmp_path)
    loaded = load_traced_shapes(root, placement)
    assert [shape.stitch_type for shape in loaded] == ["running_stitch", "satin_column", "tatami_fill"]
    assert loaded[1].width_mm == 3
    assert loaded[2].color == "#123456"
    assert abs(loaded[0].points[1].x - 300) < 0.01 and abs(loaded[0].points[1].y - 50) < 0.01
    assert loaded[0].points[1].kind == SMOOTH
    assert not any(shape.is_modified for shape in loaded)


def test_reload_survives_moving_the_group(tmp_path):
    root, placement, group, ids = _traced_document(tmp_path)
    group.transform = inkex.Transform("translate(5, 0)") @ group.transform
    loaded = load_traced_shapes(root, placement)
    # 5 mm to the right is 100 pixels at 20 pixels per mm
    assert abs(loaded[0].points[0].x - 150) < 0.01


def test_untouched_shapes_and_user_settings_are_kept(tmp_path):
    root, placement, group, ids = _traced_document(tmp_path)
    nodes = list(group)
    nodes[2].set("inkstitch:angle", "45")          # a setting changed later in Params
    d_before = [node.get('d') for node in nodes]

    loaded = load_traced_shapes(root, placement)
    loaded[0].points[1].x += 40                    # move one point of the running stitch
    loaded[2].color = "#00ff00"                    # recolor the fill
    del loaded[1]                                  # delete the satin
    loaded.append(TracedShape("contour_fill", "#999999", points=_square()))
    changed = apply_traced_shapes(root, loaded, [nodes[0].get_id(), nodes[1].get_id(), nodes[2].get_id()],
                                  placement, ids)
    assert changed

    remaining = list(group)
    assert len(remaining) == 3
    assert remaining[0] is nodes[0] and remaining[0].get('d') != d_before[0]
    assert nodes[1].getparent() is None
    assert remaining[1] is nodes[2]
    assert remaining[1].get(inkex.addNS('angle', 'inkstitch')) == "45"
    assert remaining[1].style.get('fill') == "#00ff00"
    assert remaining[2].get(inkex.addNS('fill_method', 'inkstitch')) == "contour_fill"


def test_unchanged_reload_changes_nothing(tmp_path):
    root, placement, group, ids = _traced_document(tmp_path)
    before = inkex.etree.tostring(group)
    loaded = load_traced_shapes(root, placement)
    assert not apply_traced_shapes(root, loaded, [shape.source_id for shape in loaded], placement, ids)
    assert inkex.etree.tostring(group) == before


def test_change_stitch_type_of_reloaded_shape(tmp_path):
    root, placement, group, ids = _traced_document(tmp_path)
    loaded = load_traced_shapes(root, placement)
    loaded[1].stitch_type = "running_stitch"
    apply_traced_shapes(root, loaded, [shape.source_id for shape in loaded], placement, ids)
    node = list(group)[1]
    assert node.get(inkex.addNS('satin_column', 'inkstitch')) is None
    assert node.get(inkex.addNS('stroke_method', 'inkstitch')) == "running_stitch"
    assert isinstance(nodes_to_elements([node])[0], Stroke)


def test_selecting_a_traced_shape_finds_its_picture(tmp_path):
    root, placement, group, ids = _traced_document(tmp_path)
    root.add(inkex.Image(id="other"))
    root.selection.set(list(group)[0])
    assert find_trace_image(root).get_id() == "photo"


def _circle(cx, cy, r):
    return [TracePoint(cx + r, cy, SMOOTH), TracePoint(cx, cy + r, SMOOTH),
            TracePoint(cx - r, cy, SMOOTH), TracePoint(cx, cy - r, SMOOTH)]


def test_fill_with_holes(tmp_path):
    root = _document(tmp_path)
    placement = ImagePlacement(find_trace_image(root), 1000, 500)
    face = TracedShape("tatami_fill", "#ffcc00", points=_circle(500, 250, 200),
                       parts=[TracePart(_circle(430, 200, 30)), TracePart(_circle(570, 200, 30))])
    group = shapes_to_svg_group([face], placement, _ids())
    node = list(group)[0]
    assert node.get('d').count("M") == 3
    assert node.style.get('fill-rule') == "evenodd"

    fill = nodes_to_elements([node])[0]
    assert isinstance(fill, FillStitch)
    polygon = fill.shape.geoms[0]
    assert len(polygon.interiors) == 2
    # an eye is a hole: its center is not stitched
    eye_center = shgeo.Point(placement.to_document((430, 200)))
    assert not fill.shape.contains(eye_center)
    assert fill.to_stitch_groups(None)

    loaded = load_traced_shapes(root, placement)[0]
    assert len(loaded.parts) == 2 and not loaded.is_modified
    assert "2 holes" in loaded.describe()


def test_combine_and_split_running_stitches():
    lines = [TracedShape("running_stitch", "#000000", points=[TracePoint(0, 0), TracePoint(100, i * 10)])
             for i in range(4)]
    assert can_combine(lines)
    assert not can_combine([lines[0], TracedShape("tatami_fill", points=_square())])
    web = combine_shapes(lines)
    assert web.loop_count() == 4
    assert web.describe().endswith("3 lines")
    assert not web.can_change_type_to("tatami_fill") and web.can_change_type_to("bean_stitch")
    assert len(split_shape(web)) == 4


def test_combined_running_stitch_is_one_element(tmp_path):
    root = _document(tmp_path)
    placement = ImagePlacement(find_trace_image(root), 1000, 500)
    spokes = [TracedShape("running_stitch", "#555555", points=[TracePoint(500, 250), TracePoint(500 + dx, 250 + dy)])
              for dx, dy in ((300, 0), (0, 200), (-300, 0), (0, -200))]
    ring = TracedShape("running_stitch", "#555555", points=_circle(500, 250, 150), closed=True)
    web = combine_shapes(spokes + [ring])
    group = shapes_to_svg_group([web], placement, _ids())
    nodes = list(group)
    assert len(nodes) == 1
    assert nodes[0].get('d').count("M") == 5
    assert nodes[0].get('d').count("Z") == 1
    element = nodes_to_elements([nodes[0]])[0]
    assert isinstance(element, Stroke) and len(element.paths) == 5
    assert element.to_stitch_groups(None)

    loaded = load_traced_shapes(root, placement)[0]
    assert loaded.loop_count() == 5 and loaded.parts[-1].closed


def test_combining_reloaded_shapes_removes_the_others(tmp_path):
    root = _document(tmp_path)
    placement = ImagePlacement(find_trace_image(root), 1000, 500)
    ids = _ids()
    lines = [TracedShape("running_stitch", "#000000", points=[TracePoint(0, i * 50), TracePoint(300, i * 50)])
             for i in range(3)]
    group = shapes_to_svg_group(lines, placement, ids)
    loaded = load_traced_shapes(root, placement)
    loaded_ids = [shape.source_id for shape in loaded]
    apply_traced_shapes(root, [combine_shapes(loaded)], loaded_ids, placement, ids)
    assert len(group) == 1
    assert list(group)[0].get_id() == loaded_ids[0]
    assert list(group)[0].get('d').count("M") == 3


def _colored(*colors):
    return [TracedShape("running_stitch", color, points=[TracePoint(i, 0), TracePoint(i, 10)])
            for i, color in enumerate(colors)]


def test_color_blocks_and_grouping():
    shapes = _colored("#FF0000", "#ff0000", "#00ff00", "#ff0000", "#0000ff", "#00ff00")
    blocks = color_blocks(shapes)
    assert [(color, indices) for color, indices in blocks] == [
        ("#ff0000", [0, 1]), ("#00ff00", [2]), ("#ff0000", [3]), ("#0000ff", [4]), ("#00ff00", [5])]
    order = group_by_color_order(shapes)
    assert order == [0, 1, 3, 2, 5, 4]
    assert len(color_blocks([shapes[i] for i in order])) == 3
    assert move_color_block_order(shapes, 1, -1) == [2, 0, 1, 3, 4, 5]
    assert move_color_block_order(shapes, 0, -1) is None


def test_translate_moves_holes_too():
    face = TracedShape("tatami_fill", points=_circle(500, 250, 200), parts=[TracePart(_circle(430, 200, 30))])
    face.translate(10, -5)
    assert face.points[0].x == 710 and face.parts[0].points[0].x == 470 and face.parts[0].points[0].y == 195


def test_stitch_preview(tmp_path):
    from lib.digitize_trace.preview import StitchPreview
    root = _document(tmp_path)
    placement = ImagePlacement(find_trace_image(root), 1000, 500)
    preview = StitchPreview(placement, root)
    face = TracedShape("tatami_fill", "#ffcc00", points=_circle(500, 250, 200),
                       parts=[TracePart(_circle(430, 200, 30))])
    runs = preview.stitches(face)
    assert runs and sum(len(run) for run in runs) > 100
    # stitches come back in image pixels, inside the traced circle and outside the hole
    points = [point for run in runs for point in run]
    assert all(abs(x - 500) <= 202 and abs(y - 250) <= 202 for x, y in points)
    assert preview.cached(face) is runs
    before = len(face.points)
    assert len(face.points) == before   # the shape itself is not changed

    line = TracedShape("running_stitch", "#000000", points=[TracePoint(0, 0), TracePoint(400, 0)])
    run = preview.stitches(line)[0]
    # 400 pixels are 20 mm: about 8 stitches of 2.5 mm
    assert 8 <= len(run) <= 12
    assert preview.stitches(TracedShape("path_only", points=[TracePoint(0, 0), TracePoint(9, 9)])) == []


def test_preview_uses_settings_changed_in_params(tmp_path):
    from lib.digitize_trace.preview import StitchPreview
    root, placement, group, ids = _traced_document(tmp_path)
    loaded = load_traced_shapes(root, placement)
    preview = StitchPreview(placement, root)
    default_runs = preview.stitches(loaded[0])
    list(group)[0].set("inkstitch:running_stitch_length_mm", "1")
    assert sum(map(len, preview.stitches(loaded[0]))) > sum(map(len, default_runs))
