"""Viewport UV diagnostics and a temporary image-texture checker preview."""

import hashlib
import math
import time
from array import array
from pathlib import Path

from types import SimpleNamespace

import bpy
import bmesh
import numpy as np
from mathutils import Vector


_DISPLAY_ATTR_KEY = "_model_checker_display_attribute"
_DISPLAY_SIGNATURE_KEY = "_model_checker_display_signature"
_DISPLAY_MATRIX_KEY = "_model_checker_display_matrix"
_COLOR_WRITE_TIME_KEY = "_model_checker_color_write_time"
_COLOR_ECHO_TOKEN_KEY = "_model_checker_color_echo_token"
_STATS_STRETCH_KEY = "_model_checker_stats_stretch"
_STATS_FLIPPED_KEY = "_model_checker_stats_flipped"
_STATS_MATRIX_KEY = "_model_checker_stats_matrix"
_STATS_UV_KEY = "_model_checker_stats_uv"
_STATS_COUNT_KEY = "_model_checker_stats_count"
_STATS_FLAGS_KEY = "_model_checker_stats_flags"
_STATS_STRETCH_VALID = 1
_STATS_ORIENTATION_VALID = 2
_PREVIOUS_COLOR_KEY = "_model_checker_previous_color_attribute"
_PREVIOUS_COLOR_HAD_KEY = "_model_checker_previous_color_had_value"
_DISPLAY_ATTR_BASE = "__ModelChecker_UVDisplay"
_LEGACY_GROUP_PREFIX = ".Model Checker UV -"
_CHECKER_FILE_IMAGE_TAG = "_model_checker_file_checker_image"
_CHECKER_FILE_IMAGE_PATH = "_model_checker_file_checker_path"
_REFRESH_BUDGET_SECONDS = 0.008
_DIAGNOSTIC_TRIANGLE_BATCH_SIZE = 65536
_REFRESH_RETRY_SECONDS = 0.01
_DIRECTION_CHECKER_PATH = Path(__file__).resolve().parent.parent / 'textures' / 'uv_checker_direction.png'
CHECKER_PATTERN_ITEMS = (
    ('CLASSIC', "经典棋盘", "按密度与 A/B 颜色生成的棋盘格"),
    ('DIRECTION', "方向检查", "带 A0-H7 编号与方向箭头的方向检查图"),
    ('CUSTOM', "自定义图片", "使用自定义图片作为棋盘格（在 UV 0-1 范围内平铺）"),
)
_LEGACY_MESH_KEYS = (
    "_model_checker_stretch_attribute",
    "_model_checker_flipped_attribute",
)


def _feature_enabled(prefs):
    return any((prefs.uv_show_stretch, prefs.uv_show_checker, prefs.uv_show_orientation))


def visible_meshes(scene, view_layer):
    """Return mesh objects currently visible in the active view layer."""
    return tuple(
        obj for obj in scene.objects
        if obj.type == 'MESH' and obj.visible_get(view_layer=view_layer)
    )


def _legacy_preview_modifier(obj):
    return next((
        mod for mod in obj.modifiers
        if mod.type == 'NODES'
        and mod.node_group is not None
        and mod.node_group.name.startswith(_LEGACY_GROUP_PREFIX)
    ), None)


def _new_attribute_name(mesh, base_name):
    name = base_name
    suffix = 1
    while mesh.color_attributes.get(name) is not None:
        name = f"{base_name}.{suffix:03d}"
        suffix += 1
    return name


def _ensure_display_attribute(mesh, edit_mode=False, domain='CORNER'):
    if _PREVIOUS_COLOR_HAD_KEY not in mesh:
        previous = mesh.color_attributes.active_color
        mesh[_PREVIOUS_COLOR_HAD_KEY] = previous is not None
        mesh[_PREVIOUS_COLOR_KEY] = previous.name if previous is not None else ""
    name = mesh.get(_DISPLAY_ATTR_KEY, "")
    attribute = mesh.color_attributes.get(name) if name else None
    if attribute is None or attribute.domain != domain or attribute.data_type != 'FLOAT_COLOR':
        if attribute is not None:
            mesh.color_attributes.remove(attribute)
        name = _new_attribute_name(mesh, _DISPLAY_ATTR_BASE)
        if edit_mode:
            bm = bmesh.from_edit_mesh(mesh)
            if domain == 'POINT':
                bm.verts.layers.float_color.new(name)
            else:
                bm.loops.layers.float_color.new(name)
            bmesh.update_edit_mesh(mesh, loop_triangles=True, destructive=False)
            attribute = mesh.color_attributes.get(name)
        else:
            attribute = mesh.color_attributes.new(name=name, type='FLOAT_COLOR', domain=domain)
        mesh[_DISPLAY_ATTR_KEY] = name
    if mesh.color_attributes.active_color != attribute:
        mesh.color_attributes.active_color = attribute
    return name, attribute


def _triangle_stretch(coords, uvs):
    edge_1 = coords[1] - coords[0]
    edge_2 = coords[2] - coords[0]
    length_1 = edge_1.length
    if length_1 < 1e-6:
        return 1.0
    axis_x = edge_1 / length_1
    projected_x = edge_2.dot(axis_x)
    orthogonal = edge_2 - axis_x * projected_x
    length_y = orthogonal.length
    if length_y < 1e-6:
        return 1.0
    uv_1 = uvs[1] - uvs[0]
    uv_2 = uvs[2] - uvs[0]
    a = uv_1.x / length_1
    b = uv_2.x / length_y - uv_1.x * projected_x / (length_1 * length_y)
    c = uv_1.y / length_1
    d = uv_2.y / length_y - uv_1.y * projected_x / (length_1 * length_y)
    xx = a * a + c * c
    yy = b * b + d * d
    xy = a * b + c * d
    discriminant = math.sqrt(max((xx - yy) ** 2 + 4.0 * xy * xy, 0.0))
    largest = math.sqrt(max((xx + yy + discriminant) * 0.5, 1e-16))
    smallest = math.sqrt(max((xx + yy - discriminant) * 0.5, 1e-16))
    signed_area = uv_1.x * uv_2.y - uv_1.y * uv_2.x
    if abs(signed_area) < 1e-12:
        return 1.0
    return min(abs(math.log2(largest / smallest)) / 4.0, 1.0)


def _stretch_color(amount, prefs):
    threshold = min(max(float(prefs.uv_stretch_threshold), 0.0), 0.999)
    if amount <= threshold + 1e-6:
        amount = 0.0
    else:
        amount = (amount - threshold) / max(1.0 - threshold, 1e-6)
    strength = max(float(prefs.uv_stretch_strength), 0.25)
    factor = min(max(amount, 0.0), 1.0) ** (1.0 / strength)
    stops = (
        tuple(prefs.uv_stretch_base_color),
        (0.0, 0.82, 1.0),
        (0.12, 1.0, 0.08),
        (1.0, 0.92, 0.0),
        tuple(prefs.uv_stretch_max_color),
    )
    position = factor * (len(stops) - 1)
    index = min(int(position), len(stops) - 2)
    return _mix_colors(stops[index], stops[index + 1], position - index)


def _mix_colors(first, second, factor):
    return tuple(a + (b - a) * factor for a, b in zip(first, second))


def _face_base_color(stretch, flipped, prefs):
    # Keep the face's diagnostic category unambiguous when both checks are on:
    # flipped faces use the orientation color, while all other faces use the
    # stretch heatmap.
    if prefs.uv_show_orientation and flipped:
        base = _mix_colors(
            (0.38, 0.38, 0.38),
            prefs.uv_orientation_back_color,
            float(prefs.uv_orientation_opacity),
        )
    elif prefs.uv_show_stretch:
        base = _mix_colors(
            (0.38, 0.38, 0.38),
            _stretch_color(stretch, prefs),
            float(prefs.uv_stretch_opacity),
        )
    elif prefs.uv_show_orientation:
        base = _mix_colors(
            (0.38, 0.38, 0.38),
            prefs.uv_orientation_front_color,
            float(prefs.uv_orientation_opacity),
        )
    else:
        base = (0.38, 0.38, 0.38)
    return base


def _loop_display_color(base):
    return (*base, 1.0)


def _update_edit_mesh_colors(obj, layer_name, display_name, prefs, source_mesh=None):
    from . import native_preview

    mesh = obj.data
    bm = bmesh.from_edit_mesh(mesh)
    point_domain = bool(prefs.uv_show_stretch)
    color_layer = (
        bm.verts.layers.float_color.get(display_name)
        if point_domain
        else bm.loops.layers.float_color.get(display_name)
    )
    if color_layer is None:
        return False

    snapshot = source_mesh if source_mesh is not None else native_preview._mesh_snapshot(mesh)
    uv_layer = snapshot.uv_layers.get(layer_name)
    if uv_layer is None:
        return False
    proxy = SimpleNamespace(data=snapshot, matrix_world=obj.matrix_world)
    stretch, flipped = _object_face_stats(proxy, uv_layer, prefs, stats_dirty=True, write_cache=False)
    face_colors = _face_base_colors_array(stretch, flipped, prefs)
    if point_domain:
        totals = np.empty(len(snapshot.polygons), dtype=np.int32)
        snapshot.polygons.foreach_get("loop_total", totals)
        loop_vertices = _corner_vertices(snapshot)
        loop_faces = np.repeat(np.arange(len(totals), dtype=np.int32), totals)
        point_colors = _average_face_colors_at_points(
            face_colors, loop_vertices, loop_faces, len(snapshot.vertices))
        for vert, color in zip(bm.verts, point_colors):
            vert[color_layer] = _loop_display_color(color)
    else:
        for face, color in zip(bm.faces, face_colors):
            rgba = _loop_display_color(color)
            for loop in face.loops:
                loop[color_layer] = rgba
    # Set the echo guard before the BMesh write as well: depending on the
    # depsgraph flush point the handler can observe the update synchronously.
    # The token is an exact monotonic integer string (never a 32-bit RNA float).
    mesh[_COLOR_ECHO_TOKEN_KEY] = str(time.monotonic_ns())
    mesh[_COLOR_WRITE_TIME_KEY] = time.monotonic()
    # Only custom color data changed; keep Blender from rebuilding loop
    # triangles on every diagnostic refresh.
    bmesh.update_edit_mesh(mesh, loop_triangles=False, destructive=False)
    # Edit-mode writes need the same echo guard as object-mode writes: without
    # it the resulting depsgraph update re-marks the mesh dirty and the checker
    # rewrites its colours forever, which also invalidated the UV-bounds scan.
    mesh[_COLOR_WRITE_TIME_KEY] = time.monotonic()
    mesh[_COLOR_ECHO_TOKEN_KEY] = str(time.monotonic_ns())
    return True


def _uv_finding_faces(obj, bm, prefs):
    """Return UV-problem faces without changing mesh or selection state."""
    check_stretch = bool(prefs.uv_show_stretch)
    check_flipped = bool(prefs.uv_show_orientation)
    if not (check_stretch or check_flipped):
        return ()

    bm.verts.ensure_lookup_table()
    bm.edges.ensure_lookup_table()
    bm.faces.ensure_lookup_table()
    bm.faces.index_update()
    active_uv = obj.data.uv_layers.active
    uv_layer = bm.loops.layers.uv.get(active_uv.name) if active_uv is not None else None
    if uv_layer is None:
        return ()

    max_stretch = [0.0] * len(bm.faces)
    flipped_votes = [0] * len(bm.faces)
    triangle_counts = [0] * len(bm.faces)
    for triangle in bm.calc_loop_triangles():
        loops = tuple(triangle)
        face_index = loops[0].face.index
        world_coords = tuple(obj.matrix_world @ loop.vert.co for loop in loops)
        uvs = tuple(Vector(loop[uv_layer].uv) for loop in loops)
        max_stretch[face_index] = max(
            max_stretch[face_index],
            _triangle_stretch(world_coords, uvs),
        )
        uv_a = uvs[1] - uvs[0]
        uv_b = uvs[2] - uvs[0]
        if uv_a.x * uv_b.y - uv_a.y * uv_b.x < -1e-12:
            flipped_votes[face_index] += 1
        triangle_counts[face_index] += 1

    findings = []
    for face in bm.faces:
        index = face.index
        stretched = check_stretch and max_stretch[index] > float(prefs.uv_stretch_threshold) + 1e-6
        flipped = (
            check_flipped
            and triangle_counts[index] > 0
            and flipped_votes[index] * 2 >= triangle_counts[index]
        )
        if stretched or flipped:
            findings.append(face)
    return tuple(findings)


def count_uv_findings(objects, prefs):
    """Count UV problem faces without changing mode or selection."""
    unique_meshes = {}
    for obj in objects:
        if obj.type == 'MESH':
            unique_meshes.setdefault(obj.data, obj)

    found_faces = 0
    for mesh, obj in unique_meshes.items():
        if obj.mode == 'EDIT':
            bm = bmesh.from_edit_mesh(mesh)
            found_faces += len(_uv_finding_faces(obj, bm, prefs))
        else:
            bm = bmesh.new()
            try:
                bm.from_mesh(mesh)
                found_faces += len(_uv_finding_faces(obj, bm, prefs))
            finally:
                bm.free()
    return found_faces


def select_uv_findings_in_edit_mode(objects, prefs):
    """Select UV issue faces across the supplied edit-mode meshes."""
    unique_meshes = {}
    for obj in objects:
        if obj.type == 'MESH':
            unique_meshes.setdefault(obj.data, obj)

    # A zero-result check must not clear a user's existing component selection.
    if count_uv_findings(tuple(unique_meshes.values()), prefs) == 0:
        return 0

    found_faces = 0
    for mesh, obj in unique_meshes.items():
        bm = bmesh.from_edit_mesh(mesh)
        bm.verts.ensure_lookup_table()
        bm.edges.ensure_lookup_table()
        bm.faces.ensure_lookup_table()
        for face in bm.faces:
            face.select_set(False)
        for edge in bm.edges:
            edge.select_set(False)
        for vertex in bm.verts:
            vertex.select_set(False)

        findings = _uv_finding_faces(obj, bm, prefs)
        for face in findings:
            face.select_set(True)
        found_faces += len(findings)
        bmesh.update_edit_mesh(mesh, loop_triangles=False, destructive=False)
    return found_faces


def _triangle_stretch_array(coords, uvs, include_flipped=True):
    """Vectorised equivalent of _triangle_stretch for every loop triangle.

    coords: (T, 3, 3) world-space corners, uvs: (T, 3, 2) corner UVs.
    Returns (stretch, flipped) arrays with one entry per triangle.
    """
    edge_1 = coords[:, 1] - coords[:, 0]
    edge_2 = coords[:, 2] - coords[:, 0]
    length_1 = np.linalg.norm(edge_1, axis=1)
    safe_1 = np.maximum(length_1, 1e-12)
    axis_x = edge_1 / safe_1[:, None]
    projected_x = np.einsum("ij,ij->i", edge_2, axis_x)
    orthogonal = edge_2 - axis_x * projected_x[:, None]
    length_y = np.linalg.norm(orthogonal, axis=1)
    safe_y = np.maximum(length_y, 1e-12)

    uv_1 = uvs[:, 1] - uvs[:, 0]
    uv_2 = uvs[:, 2] - uvs[:, 0]
    a = uv_1[:, 0] / safe_1
    b = uv_2[:, 0] / safe_y - uv_1[:, 0] * projected_x / (safe_1 * safe_y)
    c = uv_1[:, 1] / safe_1
    d = uv_2[:, 1] / safe_y - uv_1[:, 1] * projected_x / (safe_1 * safe_y)

    xx = a * a + c * c
    yy = b * b + d * d
    xy = a * b + c * d
    discriminant = np.sqrt(np.maximum((xx - yy) ** 2 + 4.0 * xy * xy, 0.0))
    largest = np.sqrt(np.maximum((xx + yy + discriminant) * 0.5, 1e-16))
    smallest = np.sqrt(np.maximum((xx + yy - discriminant) * 0.5, 1e-16))
    with np.errstate(divide="ignore", invalid="ignore"):
        stretch = np.minimum(np.abs(np.log2(largest / smallest)) / 4.0, 1.0)

    signed_area = uv_1[:, 0] * uv_2[:, 1] - uv_1[:, 1] * uv_2[:, 0]
    degenerate = (
        (length_1 < 1e-6)
        | (length_y < 1e-6)
        | (np.abs(signed_area) < 1e-12)
    )
    stretch = np.where(degenerate, 1.0, stretch)
    if include_flipped:
        flipped = signed_area < -1e-12
    else:
        flipped = None
    return stretch, flipped


def _triangle_flipped_array(uvs):
    """Return flipped UV triangles without reading or measuring mesh geometry."""
    uv_1 = uvs[:, 1] - uvs[:, 0]
    uv_2 = uvs[:, 2] - uvs[:, 0]
    signed_area = uv_1[:, 0] * uv_2[:, 1] - uv_1[:, 1] * uv_2[:, 0]
    return signed_area < -1e-12


def _face_base_colors_array(stretch, flipped, prefs):
    """Vectorised equivalent of _face_base_color for all faces at once."""
    count = len(stretch)
    background = 0.38
    threshold = min(max(float(prefs.uv_stretch_threshold), 0.0), 0.999)
    strength = max(float(prefs.uv_stretch_strength), 0.25)
    stretch_opacity = float(prefs.uv_stretch_opacity)
    orientation_opacity = float(prefs.uv_orientation_opacity)

    amount = np.where(
        stretch <= threshold + 1e-6,
        0.0,
        (stretch - threshold) / max(1.0 - threshold, 1e-6),
    )
    factor = np.clip(amount, 0.0, 1.0) ** (1.0 / strength)
    heatmap_stops = np.asarray((
        prefs.uv_stretch_base_color,
        (0.0, 0.82, 1.0),
        (0.12, 1.0, 0.08),
        (1.0, 0.92, 0.0),
        prefs.uv_stretch_max_color,
    ), dtype=np.float64)
    position = factor * (len(heatmap_stops) - 1)
    segment = np.minimum(position.astype(np.intp), len(heatmap_stops) - 2)
    blend = (position - segment)[:, None]
    stretch_color = (
        heatmap_stops[segment]
        + (heatmap_stops[segment + 1] - heatmap_stops[segment]) * blend
    )
    stretch_mix = background + (stretch_color - background) * stretch_opacity

    if prefs.uv_show_orientation:
        back = np.asarray(prefs.uv_orientation_back_color, dtype=np.float64)
        front = np.asarray(prefs.uv_orientation_front_color, dtype=np.float64)
        back_mix = background + (back - background) * orientation_opacity
        front_mix = background + (front - background) * orientation_opacity
        if prefs.uv_show_stretch:
            return np.where(flipped[:, None], back_mix, stretch_mix)
        return np.where(flipped[:, None], back_mix, front_mix)
    if prefs.uv_show_stretch:
        return stretch_mix
    return np.full((count, 3), background, dtype=np.float64)


def _average_face_colors_at_points(face_colors, loop_vertices, loop_faces, vertex_count):
    """Average neighboring face colors into point-domain values."""
    point_counts = np.bincount(loop_vertices, minlength=vertex_count)
    point_colors = np.full((vertex_count, 3), 0.38, dtype=np.float64)
    for channel in range(3):
        channel_sums = np.bincount(
            loop_vertices,
            weights=face_colors[loop_faces, channel],
            minlength=vertex_count,
        )
        np.divide(
            channel_sums,
            point_counts,
            out=point_colors[:, channel],
            where=point_counts > 0,
        )
    return point_colors


def _ensure_stats_attributes(mesh):
    stretch_attr = mesh.attributes.get(_STATS_STRETCH_KEY)
    if stretch_attr is None or stretch_attr.domain != 'FACE' or stretch_attr.data_type != 'FLOAT':
        if stretch_attr is not None:
            mesh.attributes.remove(stretch_attr)
        stretch_attr = mesh.attributes.new(_STATS_STRETCH_KEY, 'FLOAT', 'FACE')
    flipped_attr = mesh.attributes.get(_STATS_FLIPPED_KEY)
    if flipped_attr is None or flipped_attr.domain != 'FACE' or flipped_attr.data_type != 'INT':
        if flipped_attr is not None:
            mesh.attributes.remove(flipped_attr)
        flipped_attr = mesh.attributes.new(_STATS_FLIPPED_KEY, 'INT', 'FACE')
    return stretch_attr, flipped_attr


def _read_stats_cache(
    mesh,
    uv_name,
    matrix_values,
    *,
    need_stretch,
    need_orientation,
):
    """Return cached per-face stretch/flip stats when geometry is unchanged."""
    if mesh.get(_STATS_UV_KEY, "") != uv_name:
        return None
    if int(mesh.get(_STATS_COUNT_KEY, -1)) != len(mesh.polygons):
        return None
    valid_flags = int(mesh.get(_STATS_FLAGS_KEY, 0))
    if need_stretch and not (valid_flags & _STATS_STRETCH_VALID):
        return None
    if need_orientation and not (valid_flags & _STATS_ORIENTATION_VALID):
        return None
    stretch_attr = mesh.attributes.get(_STATS_STRETCH_KEY)
    flipped_attr = mesh.attributes.get(_STATS_FLIPPED_KEY)
    if stretch_attr is None or flipped_attr is None:
        return None
    if stretch_attr.domain != 'FACE' or stretch_attr.data_type != 'FLOAT':
        return None
    if flipped_attr.domain != 'FACE' or flipped_attr.data_type != 'INT':
        return None
    stored_matrix = tuple(mesh.get(_STATS_MATRIX_KEY, ()))
    if need_stretch and stored_matrix and not _conformal_delta(stored_matrix, matrix_values):
        return None

    count = len(mesh.polygons)
    stretch = np.empty(count, dtype=np.float32)
    stretch_attr.data.foreach_get("value", stretch)
    flipped = np.empty(count, dtype=np.intc)
    flipped_attr.data.foreach_get("value", flipped)
    if stored_matrix and stored_matrix != matrix_values:
        mesh[_STATS_MATRIX_KEY] = list(matrix_values)
    return stretch.astype(np.float64), flipped.astype(bool)


def _write_stats_cache(
    mesh,
    max_stretch,
    face_flipped,
    uv_name,
    matrix_values,
    valid_flags,
):
    stretch_attr, flipped_attr = _ensure_stats_attributes(mesh)
    stretch_attr.data.foreach_set("value", max_stretch.astype(np.float32))
    flipped_attr.data.foreach_set("value", face_flipped.astype(np.intc))
    mesh[_STATS_UV_KEY] = uv_name
    mesh[_STATS_MATRIX_KEY] = list(matrix_values)
    mesh[_STATS_COUNT_KEY] = len(mesh.polygons)
    mesh[_STATS_FLAGS_KEY] = int(valid_flags)


def _corner_vertices(mesh):
    # RNA expects a C int buffer. On Windows, np.int32 can expose a C long
    # buffer and send foreach_get through its per-element conversion path.
    values = np.empty(len(mesh.loops), dtype=np.intc)
    if values.size:
        attribute = mesh.attributes.get('.corner_vert')
        if attribute is None:
            mesh.loops.foreach_get("vertex_index", values)
        else:
            attribute.data.foreach_get("value", values)
    return values


def _object_face_stats(obj, uv_layer, prefs, stats_dirty=False, *, write_cache=True):
    mesh = obj.data
    matrix = np.asarray(obj.matrix_world, dtype=np.float64)
    matrix_values = tuple(value for row in obj.matrix_world for value in row)
    polygon_count = len(mesh.polygons)
    if polygon_count == 0:
        return np.zeros(0), np.zeros(0, dtype=bool)

    need_stretch = bool(prefs.uv_show_stretch)
    need_orientation = bool(prefs.uv_show_orientation)
    cached = None if stats_dirty else _read_stats_cache(
        mesh,
        uv_layer.name,
        matrix_values,
        need_stretch=need_stretch,
        need_orientation=need_orientation,
    )
    if cached is not None:
        max_stretch, face_flipped = cached
    else:
        mesh.calc_loop_triangles()
        triangle_count = len(mesh.loop_triangles)
        if triangle_count == 0:
            return np.zeros(polygon_count), np.zeros(polygon_count, dtype=bool)

        if len(uv_layer.uv) != len(mesh.loops):
            # A scene switch / save / undo can expose an edit mesh whose UV
            # layer is momentarily detached; skip this refresh instead of
            # raising from the timer callback.
            return np.zeros(polygon_count), np.zeros(polygon_count, dtype=bool)
        uv_values = np.empty(len(mesh.loops) * 2, dtype=np.float32)
        uv_layer.uv.foreach_get("vector", uv_values)
        loop_uvs = uv_values.reshape(-1, 2).astype(np.float64)

        triangle_loops = np.empty(triangle_count * 3, dtype=np.int32)
        mesh.loop_triangles.foreach_get("loops", triangle_loops)
        triangle_loops = triangle_loops.reshape(-1, 3)
        triangle_polygons = np.empty(triangle_count, dtype=np.intc)
        triangle_owners = getattr(mesh, "loop_triangle_polygons", None)
        if triangle_owners is None:
            mesh.loop_triangles.foreach_get("polygon_index", triangle_polygons)
        else:
            triangle_owners.foreach_get("value", triangle_polygons)

        triangle_counts = np.bincount(triangle_polygons, minlength=polygon_count)
        max_stretch = np.zeros(polygon_count, dtype=np.float64)
        flipped_votes = (
            np.zeros(polygon_count, dtype=np.int32)
            if need_orientation else None
        )
        if need_stretch:
            vertices = np.empty(len(mesh.vertices) * 3, dtype=np.float32)
            mesh.vertices.foreach_get("co", vertices)
            local_coords = vertices.reshape(-1, 3).astype(np.float64)
            world_coords = local_coords @ matrix[:3, :3].T + matrix[:3, 3]
            loop_vertices = _corner_vertices(mesh)
        for start in range(0, triangle_count, _DIAGNOSTIC_TRIANGLE_BATCH_SIZE):
            end = min(start + _DIAGNOSTIC_TRIANGLE_BATCH_SIZE, triangle_count)
            batch_loops = triangle_loops[start:end]
            batch_uvs = loop_uvs[batch_loops]
            batch_polygons = triangle_polygons[start:end]
            polygon_starts = np.flatnonzero(np.r_[True, batch_polygons[1:] != batch_polygons[:-1]])
            batch_face_indices = batch_polygons[polygon_starts]

            if need_stretch:
                batch_coords = world_coords[loop_vertices[batch_loops]]
                batch_stretch, batch_flipped = _triangle_stretch_array(
                    batch_coords,
                    batch_uvs,
                    include_flipped=need_orientation,
                )
                batch_face_stretch = np.maximum.reduceat(batch_stretch, polygon_starts)
                np.maximum.at(max_stretch, batch_face_indices, batch_face_stretch)
            elif need_orientation:
                batch_flipped = _triangle_flipped_array(batch_uvs)
            else:
                batch_flipped = None

            if need_orientation:
                batch_face_flipped = np.add.reduceat(
                    batch_flipped.astype(np.int32), polygon_starts,
                )
                np.add.at(
                    flipped_votes,
                    batch_face_indices,
                    batch_face_flipped,
                )

        face_flipped = (
            (triangle_counts > 0) & (flipped_votes * 2 >= triangle_counts)
            if need_orientation
            else np.zeros(polygon_count, dtype=bool)
        )
        valid_flags = (
            ( _STATS_STRETCH_VALID if need_stretch else 0)
            | (_STATS_ORIENTATION_VALID if need_orientation else 0)
        )
        if write_cache:
            _write_stats_cache(
                mesh, max_stretch, face_flipped, uv_layer.name, matrix_values, valid_flags,
            )

    return max_stretch, face_flipped


def _update_object_mesh_colors(obj, uv_layer, display_attr, prefs, stats_dirty=False):
    mesh = obj.data
    polygon_count = len(mesh.polygons)
    if polygon_count == 0:
        return True
    max_stretch, face_flipped = _object_face_stats(obj, uv_layer, prefs, stats_dirty)
    face_colors = _face_base_colors_array(max_stretch, face_flipped, prefs)

    loop_totals = np.empty(polygon_count, dtype=np.int32)
    mesh.polygons.foreach_get("loop_total", loop_totals)
    if int(loop_totals.sum()) == len(mesh.loops):
        loop_faces = np.repeat(np.arange(polygon_count, dtype=np.int32), loop_totals)
    else:
        loop_faces = np.empty(len(mesh.loops), dtype=np.int32)
        for polygon in mesh.polygons:
            loop_faces[polygon.loop_indices] = polygon.index

    if display_attr.domain == 'POINT':
        loop_vertices = _corner_vertices(mesh)
        point_colors = _average_face_colors_at_points(
            face_colors,
            loop_vertices,
            loop_faces,
            len(mesh.vertices),
        )
        rgba = np.ones((len(mesh.vertices), 4), dtype=np.float32)
        rgba[:, :3] = point_colors.astype(np.float32)
    else:
        rgba = np.ones((len(mesh.loops), 4), dtype=np.float32)
        rgba[:, :3] = face_colors[loop_faces].astype(np.float32)
    display_attr.data.foreach_set("color", rgba.ravel())
    # Attribute writes invalidate the depsgraph; remember when so the handler
    # does not mistake our own output for a user geometry edit.
    mesh[_COLOR_WRITE_TIME_KEY] = time.monotonic()
    return True


def _remove_legacy_preview(obj):
    for modifier in tuple(obj.modifiers):
        if (modifier.type == 'NODES' and modifier.node_group is not None
                and modifier.node_group.name.startswith(_LEGACY_GROUP_PREFIX)):
            # Undo memfiles can still reference the node group and material.
            obj.modifiers.remove(modifier)


def _resolved_checker_path(path_value):
    if not path_value:
        return None
    resolved = Path(bpy.path.abspath(path_value))
    return resolved if resolved.is_file() else None


def checker_custom_image_available(settings):
    """True when the custom checker path is usable (or not selected)."""
    if getattr(settings, 'uv_checker_pattern', 'CLASSIC') != 'CUSTOM':
        return True
    return _resolved_checker_path(getattr(settings, 'uv_checker_custom_image', '')) is not None


def _file_checker_image(path_value):
    resolved = _resolved_checker_path(path_value)
    if resolved is None:
        return None
    filepath = str(resolved)
    for image in bpy.data.images:
        if (image.get(_CHECKER_FILE_IMAGE_TAG, False)
                and image.get(_CHECKER_FILE_IMAGE_PATH, "") == filepath):
            return image
    try:
        image = bpy.data.images.load(filepath, check_existing=False)
    except RuntimeError:
        return None
    image[_CHECKER_FILE_IMAGE_TAG] = True
    image[_CHECKER_FILE_IMAGE_PATH] = filepath
    image.colorspace_settings.name = 'sRGB'
    return image


def checker_overlay_image(prefs):
    if prefs.uv_checker_pattern == 'DIRECTION':
        return _file_checker_image(str(_DIRECTION_CHECKER_PATH))
    if prefs.uv_checker_pattern == 'CUSTOM':
        return _file_checker_image(prefs.uv_checker_custom_image)
    return None


def _restore_active_color_attribute(mesh, display_name):
    current = mesh.color_attributes.active_color
    if current is not None and current.name != display_name:
        return
    had_previous = bool(mesh.get(_PREVIOUS_COLOR_HAD_KEY, False))
    previous_name = mesh.get(_PREVIOUS_COLOR_KEY, "")
    previous = mesh.color_attributes.get(previous_name) if had_previous else None
    if previous is not None:
        mesh.color_attributes.active_color = previous


def _remove_diagnostic_attributes(mesh):
    display_name = mesh.get(_DISPLAY_ATTR_KEY, "")
    if display_name:
        _restore_active_color_attribute(mesh, display_name)
        attribute = mesh.color_attributes.get(display_name)
        if attribute is not None:
            mesh.color_attributes.remove(attribute)
    for key in (
        _DISPLAY_ATTR_KEY,
        _DISPLAY_SIGNATURE_KEY,
        _DISPLAY_MATRIX_KEY,
        _COLOR_WRITE_TIME_KEY,
        _COLOR_ECHO_TOKEN_KEY,
        _PREVIOUS_COLOR_KEY,
        _PREVIOUS_COLOR_HAD_KEY,
    ):
        if key in mesh:
            del mesh[key]
    for key in _LEGACY_MESH_KEYS:
        name = mesh.get(key)
        attribute = mesh.attributes.get(name) if name else None
        if attribute is not None:
            mesh.attributes.remove(attribute)
        if key in mesh:
            del mesh[key]
    for name in (_STATS_STRETCH_KEY, _STATS_FLIPPED_KEY):
        attribute = mesh.attributes.get(name)
        if attribute is not None:
            mesh.attributes.remove(attribute)
    for key in (_STATS_MATRIX_KEY, _STATS_UV_KEY, _STATS_COUNT_KEY, _STATS_FLAGS_KEY):
        if key in mesh:
            del mesh[key]


def _conformal_delta(old_values, new_values, tolerance=1e-4):
    """True when new = (uniform scale + rotation + translation) * old.

    Such a transform preserves every world-space length ratio, so the stretch
    heatmap and the flipped-face classification stay valid without recomputing.
    """
    if len(old_values) != 16 or len(new_values) != 16:
        return False
    from mathutils import Matrix

    old = Matrix((old_values[0:4], old_values[4:8], old_values[8:12], old_values[12:16]))
    new = Matrix((new_values[0:4], new_values[4:8], new_values[8:12], new_values[12:16]))
    try:
        delta = new @ old.inverted()
    except (ValueError, ZeroDivisionError):
        return False
    linear = delta.to_3x3()
    columns = [linear.col[index] for index in range(3)]
    lengths = [column.length for column in columns]
    longest = max(lengths)
    if longest < 1e-9 or min(lengths) < longest * (1.0 - tolerance):
        return False
    if abs(longest - min(lengths)) > longest * tolerance:
        return False
    for first in range(3):
        for second in range(first + 1, 3):
            if abs(columns[first].dot(columns[second])) > longest * longest * tolerance:
                return False
    return linear.determinant() > 0.0


def transform_requires_stretch_refresh(mesh, matrix_values, show_stretch):
    """Only object transforms that change world-space stretch need a refresh."""
    if not show_stretch:
        return False
    stored_matrix = tuple(mesh.get(_DISPLAY_MATRIX_KEY, ()))
    return not stored_matrix or not _conformal_delta(stored_matrix, matrix_values)


def _ensure_preview(obj, prefs, force_update=False):
    from . import native_preview
    mesh = obj.data
    active_uv = mesh.uv_layers.active
    native_enabled = getattr(prefs, 'uv_display_mode', 'CLASSIC') == 'MATERIAL'
    if active_uv is not None and native_enabled:
        _remove_legacy_preview(obj)
        if mesh_has_diagnostic(mesh):
            _remove_diagnostic_attributes(mesh)
        return native_preview.ensure_preview(obj, prefs, force_update)
    native_preview.remove_preview(obj)
    active_uv = mesh.uv_layers.active
    if active_uv is None:
        _remove_legacy_preview(obj)
        _remove_diagnostic_attributes(mesh)
        return False
    active_uv_name = active_uv.name
    needs_color_diagnostics = bool(prefs.uv_show_stretch or prefs.uv_show_orientation)
    display_recreated = False
    if needs_color_diagnostics:
        display_domain = 'POINT' if prefs.uv_show_stretch else 'CORNER'
        previous_display = mesh.color_attributes.get(mesh.get(_DISPLAY_ATTR_KEY, ""))
        display_recreated = (
            previous_display is None or previous_display.domain != display_domain
            or previous_display.data_type != 'FLOAT_COLOR'
        )
        display_name, display_attr = _ensure_display_attribute(
            mesh,
            edit_mode=obj.mode == 'EDIT',
            domain=display_domain,
        )
    else:
        display_name = ""
        display_attr = None
        _remove_diagnostic_attributes(mesh)
    signature = repr((
        active_uv_name,
        bool(prefs.uv_show_stretch),
        bool(prefs.uv_show_checker),
        bool(prefs.uv_show_orientation),
        tuple(prefs.uv_stretch_base_color),
        tuple(prefs.uv_stretch_max_color),
        float(prefs.uv_stretch_strength),
        float(prefs.uv_stretch_threshold),
        float(prefs.uv_stretch_opacity),
        float(prefs.uv_checker_opacity),
        int(prefs.uv_checker_density),
        tuple(prefs.uv_checker_color_a),
        tuple(prefs.uv_checker_color_b),
        float(prefs.uv_orientation_opacity),
        tuple(prefs.uv_orientation_front_color),
        tuple(prefs.uv_orientation_back_color),
    ))
    matrix_values = tuple(value for row in obj.matrix_world for value in row)
    stored_signature = mesh.get(_DISPLAY_SIGNATURE_KEY, "")
    stored_matrix = tuple(mesh.get(_DISPLAY_MATRIX_KEY, ()))
    if not needs_color_diagnostics:
        updated = True
    elif force_update or display_recreated:
        updated = False
    elif stored_signature == signature and stored_matrix:
        # Same look; only skip when the object moved by a conformal transform.
        updated = _conformal_delta(stored_matrix, matrix_values)
    else:
        updated = False
    if not updated:
        state = bpy.context.scene.model_checker_state
        entry = _find_mesh_state(state, mesh)
        if entry is None:
            entry = state.uv_mesh_states.add()
            entry.mesh_uid = str(mesh.session_uid)
        snapshot = native_preview._mesh_snapshot(mesh) if obj.mode == 'EDIT' else mesh
        # Compare inputs to drop depsgraph notifications caused by our own output.
        source = mesh_source_signature(snapshot, include_positions=prefs.uv_show_stretch)
        stats_changed = source != entry.source_signature
        same_display = (
            stored_signature == signature and bool(stored_matrix)
            and (not prefs.uv_show_stretch or _conformal_delta(stored_matrix, matrix_values))
        )
        if not stats_changed and same_display and not display_recreated:
            updated = True
        elif obj.mode == 'EDIT':
            updated = _update_edit_mesh_colors(
                obj, active_uv_name, display_name, prefs, source_mesh=snapshot)
        else:
            current_uv = mesh.uv_layers.get(active_uv_name)
            updated = current_uv is not None and _update_object_mesh_colors(
                obj, current_uv, display_attr, prefs, stats_dirty=stats_changed)
        if updated:
            entry.source_signature = source
    if updated and needs_color_diagnostics:
        if stored_signature != signature:
            mesh[_DISPLAY_SIGNATURE_KEY] = signature
        if stored_matrix != matrix_values:
            mesh[_DISPLAY_MATRIX_KEY] = matrix_values
    _remove_legacy_preview(obj)
    return updated


def refresh_timer():
    from . import checker_texture, native_preview
    context = bpy.context
    scene = context.scene
    if scene is None or not hasattr(scene, "model_checker_state"):
        return None
    state = scene.model_checker_state
    addon = context.preferences.addons.get(__package__.split('.')[0])
    if addon is None:
        cleanup_all()
        return None
    prefs = addon.preferences
    active = _feature_enabled(prefs)
    if not state.uv_display_dirty:
        if not active:
            restore_viewport_mode(scene)
        return None
    window = context.window
    transform_active = _edit_transform_active(window)
    defer_preview_refresh = (
        state.uv_display_dirty
        and (
            time.monotonic() < state.uv_display_defer_until
            or transform_active
        )
    )
    if defer_preview_refresh:
        return 0.25

    full_refresh = state.uv_display_full_refresh
    dirty_entries = tuple(item for item in state.uv_mesh_states if item.dirty)
    if not full_refresh and not dirty_entries:
        mark_full_refresh(state)
        full_refresh = True

    state.refresh_in_progress = True
    try:
        if full_refresh:
            scene_objects = tuple(scene.objects)
            visible_objects = set(visible_meshes(scene, context.view_layer)) if active else set()
            visible_mesh_data = {obj.data for obj in visible_objects}
            cursor = max(0, min(int(state.uv_display_refresh_cursor), len(scene_objects)))
            if prefs.uv_show_checker and cursor == 0:
                checker_texture.refresh(visible_objects, prefs)
            if cursor == 0 and (not active or getattr(prefs, 'uv_display_mode', 'CLASSIC') != 'MATERIAL'):
                state.uv_mesh_states.clear()
                state.uv_native_delta_key = ''
            deadline = time.perf_counter() + _REFRESH_BUDGET_SECONDS
            for index in range(cursor, len(scene_objects)):
                obj = scene_objects[index]
                if obj.type != 'MESH':
                    state.uv_display_refresh_cursor = index + 1
                    continue
                if obj in visible_objects:
                    _ensure_preview(obj, prefs, force_update=False)
                elif (mesh_has_diagnostic(obj.data) or _legacy_preview_modifier(obj) is not None
                      or native_preview.modifier_for(obj) is not None):
                    native_preview.remove_preview(obj)
                    _remove_legacy_preview(obj)
                    if obj.data not in visible_mesh_data:
                        _remove_diagnostic_attributes(obj.data)
                state.uv_display_refresh_cursor = index + 1
                if (index + 1 < len(scene_objects)
                        and time.perf_counter() >= deadline):
                    return _REFRESH_RETRY_SECONDS
            state.uv_display_refresh_cursor = 0
            state.uv_display_full_refresh = False
            state.uv_display_dirty = False
        else:
            dirty_meshes = {item.mesh_uid for item in dirty_entries}
            objects_by_mesh = {}
            for obj in scene.objects:
                if obj.type != 'MESH':
                    continue
                mesh_uid = str(obj.data.session_uid)
                if mesh_uid in dirty_meshes and obj.visible_get(view_layer=context.view_layer):
                    objects_by_mesh.setdefault(mesh_uid, []).append(obj)

            deadline = time.perf_counter() + _REFRESH_BUDGET_SECONDS
            for index, item in enumerate(dirty_entries):
                for obj in objects_by_mesh.get(item.mesh_uid, ()):
                    _ensure_preview(obj, prefs, force_update=not item.transform_only)
                item.dirty = False
                item.transform_only = False
                if (index + 1 < len(dirty_entries)
                        and time.perf_counter() >= deadline):
                    break
            state.uv_display_dirty = any(item.dirty for item in state.uv_mesh_states)
    finally:
        state.refresh_in_progress = False
    if state.uv_display_dirty:
        return _REFRESH_RETRY_SECONDS
    if active:
        return None
    restore_viewport_mode(scene)
    return None


def mesh_source_signature(mesh, *, include_positions=True):
    """Hash only the mesh inputs used by UV diagnostics, excluding display colors."""
    digest = hashlib.blake2b(digest_size=16)
    active_uv = mesh.uv_layers.active
    active_uv_name = active_uv.name if active_uv is not None else ""
    digest.update(active_uv_name.encode('utf-8'))
    digest.update(str((len(mesh.vertices), len(mesh.loops), len(mesh.polygons))).encode('ascii'))

    if include_positions and len(mesh.vertices):
        coordinates = array('f', [0.0]) * (len(mesh.vertices) * 3)
        mesh.vertices.foreach_get("co", coordinates)
        digest.update(coordinates)

    digest.update(_corner_vertices(mesh))

    loop_totals = array('i', [0]) * len(mesh.polygons)
    if loop_totals:
        mesh.polygons.foreach_get("loop_total", loop_totals)
        digest.update(loop_totals)
        if not include_positions and len(mesh.loops) != len(mesh.polygons) * 3:
            # Shape changes can re-tessellate n-gons and alter their UV votes.
            mesh.calc_loop_triangles()
            triangle_loops = array('i', [0]) * (len(mesh.loop_triangles) * 3)
            if triangle_loops:
                mesh.loop_triangles.foreach_get("loops", triangle_loops)
                digest.update(triangle_loops)

    if active_uv is not None:
        uv_coordinates = array('f', [0.0]) * (len(active_uv.uv) * 2)
        if uv_coordinates:
            active_uv.uv.foreach_get("vector", uv_coordinates)
            digest.update(uv_coordinates)
    return digest.hexdigest()


def _find_mesh_state(state, mesh):
    mesh_uid = str(mesh.session_uid)
    return next((
        item for item in state.uv_mesh_states
        if item.mesh_uid == mesh_uid
    ), None)


def _store_mesh_source_signature(state, mesh):
    item = _find_mesh_state(state, mesh)
    if item is None:
        item = state.uv_mesh_states.add()
        item.mesh_uid = str(mesh.session_uid)
    item.source_signature = mesh_source_signature(mesh)
    item.dirty = False
    return item


def mark_full_refresh(state):
    state.uv_display_dirty = True
    state.uv_display_full_refresh = True
    state.uv_display_refresh_cursor = 0


def mark_mesh_dirty(state, mesh, force=False, transform_only=False):
    if state.uv_display_full_refresh:
        return False
    if not force:
        last_write = float(mesh.get(_COLOR_WRITE_TIME_KEY, 0.0))
        if last_write and time.monotonic() - last_write < 0.25:
            # Depsgraph echo of our own colour-attribute write.
            return False
    item = _find_mesh_state(state, mesh)
    if item is None:
        item = state.uv_mesh_states.add()
        item.mesh_uid = str(mesh.session_uid)
    item.dirty = True
    # `force` bypasses the output-write echo guard. `transform_only` separately
    # tells the refresh to reuse cached UV statistics if the mesh is unchanged.
    item.transform_only = transform_only
    state.uv_display_dirty = True
    return True


def mesh_has_diagnostic(mesh):
    return bool(mesh.get(_DISPLAY_ATTR_KEY)) or any(mesh.get(key) for key in _LEGACY_MESH_KEYS)


def start_refresh_timer():
    if not bpy.app.timers.is_registered(refresh_timer):
        bpy.app.timers.register(refresh_timer, first_interval=0.1)


def stop_refresh_timer():
    if bpy.app.timers.is_registered(refresh_timer):
        bpy.app.timers.unregister(refresh_timer)


def _edit_transform_active(window):
    if window is None:
        return False
    return any(
        getattr(operator, "bl_idname", "").startswith("TRANSFORM_OT_")
        for operator in window.modal_operators
    )


def set_viewport_mode(context, enabled, display_color_type='VERTEX',
                      shading_type='SOLID'):
    if context.area is None or context.area.type != 'VIEW_3D' or context.scene is None:
        return
    state = context.scene.model_checker_state
    shading = context.area.spaces.active.shading
    if enabled:
        desired_type = shading_type
        if (shading.type != desired_type or shading.color_type != display_color_type) and not state.preview_shading_saved:
            state.preview_area_pointer = str(context.area.as_pointer())
            state.preview_shading_type = shading.type
            state.preview_shading_color_type = shading.color_type
            state.preview_shading_saved = True
        shading.type = desired_type
        shading.color_type = display_color_type
        return
    restore_viewport_mode(context.scene, context.area)


def sync_viewport_mode(scene, enabled, display_color_type='VERTEX',
                       shading_type='SOLID'):
    """Update the viewport that entered diagnostics outside an operator context."""
    state = scene.model_checker_state if hasattr(scene, 'model_checker_state') else None
    if state is None or not state.preview_shading_saved:
        return
    if not enabled:
        restore_viewport_mode(scene)
        return
    target_pointer = state.preview_area_pointer
    manager = bpy.context.window_manager
    if manager is None:
        return
    for window in manager.windows:
        if window.screen is None:
            continue
        for area in window.screen.areas:
            if area.type != 'VIEW_3D' or str(area.as_pointer()) != target_pointer:
                continue
            shading = area.spaces.active.shading
            shading.type = shading_type
            shading.color_type = display_color_type
            area.tag_redraw()
            return


def remove_checker_previews():
    """Remove temporary checker modifiers without changing material slots."""
    for obj in tuple(bpy.data.objects):
        if obj.type == 'MESH':
            _remove_legacy_preview(obj)


def restore_viewport_mode(scene, preferred_area=None):
    state = scene.model_checker_state if hasattr(scene, 'model_checker_state') else None
    if state is None or not state.preview_shading_saved:
        return
    target_pointer = state.preview_area_pointer
    areas = []
    if preferred_area is not None:
        areas.append(preferred_area)
    manager = bpy.context.window_manager
    if manager is not None:
        for window in manager.windows:
            if window.screen is not None:
                areas.extend(area for area in window.screen.areas if area.type == 'VIEW_3D')
    for area in areas:
        if str(area.as_pointer()) == target_pointer and area.type == 'VIEW_3D':
            shading = area.spaces.active.shading
            shading.type = state.preview_shading_type
            shading.color_type = state.preview_shading_color_type
            break
    state.preview_shading_saved = False
    state.preview_area_pointer = ""


def cleanup_all():
    from . import checker_texture, native_preview
    checker_texture.clear()
    native_preview.suspend_for_save()
    stop_refresh_timer()
    for obj in tuple(bpy.data.objects):
        if obj.type != 'MESH':
            continue
        _remove_legacy_preview(obj)
        if mesh_has_diagnostic(obj.data):
            _remove_diagnostic_attributes(obj.data)
    for scene in bpy.data.scenes:
        restore_viewport_mode(scene)
