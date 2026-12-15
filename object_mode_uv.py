"""Direct UV editing in Object Mode without changing the target object's mode."""

import json
import math

import bpy
import gpu
import numpy as np
from bpy.app.handlers import persistent
from bpy.props import BoolProperty, EnumProperty, StringProperty
from bpy.types import Operator, PropertyGroup
from gpu_extras.batch import batch_for_shader


_DRAW_HANDLE = None
_VIEW_DRAW_HANDLE = None
_SHADER_UNIFORM = None
_SHADER_POINT = None
_GPU_MESH_CACHE = {}
_UV_CACHE_GEN = 0
_SELECTION_CACHE_RAW = None
_SELECTION_CACHE_PARSED = {}
_UV_SELECT_MODES = (
    ('VERTEX', "点", "选择 UV 点", 'UV_VERTEXSEL', 0),
    ('EDGE', "边", "选择 UV 边", 'UV_EDGESEL', 1),
    ('FACE', "面", "选择 UV 面", 'UV_FACESEL', 2),
    ('ISLAND', "岛", "选择 UV 岛", 'UV_ISLANDSEL', 3),
)


def _settings(scene):
    return getattr(scene, "um_object_mode_uv", None) if scene else None


def _selected_uv_meshes(context):
    objects = list(getattr(context, "selected_objects", ()))
    active = getattr(context, "active_object", None)
    if active is not None and active not in objects:
        objects.append(active)
    result = []
    seen_meshes = set()
    for obj in objects:
        if obj is None or obj.type != 'MESH' or obj.data is None:
            continue
        layer = obj.data.uv_layers.active
        if layer is None:
            continue
        marker = (obj.data.as_pointer(), layer.name)
        if marker in seen_meshes:
            continue
        seen_meshes.add(marker)
        result.append((obj, obj.data, layer))
    return result


def _selection_key(obj, layer):
    return f"{obj.name_full}\x1f{layer.name}"


def _read_selection(settings):
    global _SELECTION_CACHE_RAW, _SELECTION_CACHE_PARSED
    raw = settings.selection_json
    if raw == _SELECTION_CACHE_RAW:
        return dict(_SELECTION_CACHE_PARSED)
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        value = {}
    parsed = value if isinstance(value, dict) else {}
    _SELECTION_CACHE_RAW = raw
    _SELECTION_CACHE_PARSED = parsed
    return dict(parsed)


def _invalidate_gpu_cache(mesh=None):
    global _UV_CACHE_GEN
    _UV_CACHE_GEN += 1
    if mesh is None:
        _GPU_MESH_CACHE.clear()
        return
    try:
        ptr = mesh.as_pointer()
    except (ReferenceError, AttributeError):
        _GPU_MESH_CACHE.clear()
        return
    for key in [k for k in _GPU_MESH_CACHE if k[0] == ptr]:
        _GPU_MESH_CACHE.pop(key, None)


def _clear_runtime_caches():
    global _SHADER_UNIFORM, _SHADER_POINT, _SELECTION_CACHE_RAW, _SELECTION_CACHE_PARSED
    _GPU_MESH_CACHE.clear()
    _SHADER_UNIFORM = None
    _SHADER_POINT = None
    _SELECTION_CACHE_RAW = None
    _SELECTION_CACHE_PARSED = {}


def _write_selection(settings, selections):
    settings.selection_json = json.dumps(
        selections, ensure_ascii=False, separators=(",", ":"),
    )
    _invalidate_gpu_cache()


def _tag_image_areas():
    for screen in bpy.data.screens:
        for area in screen.areas:
            if area.type == 'IMAGE_EDITOR':
                area.tag_redraw()


def _region_to_view(region, point):
    try:
        value = region.view2d.region_to_view(float(point[0]), float(point[1]))
        return float(value[0]), float(value[1])
    except (AttributeError, ReferenceError, RuntimeError, TypeError, ValueError):
        return None


def _loop_uv(layer, loop_index):
    return layer.data[loop_index].uv


def _poly_loop_indices(poly):
    return range(poly.loop_start, poly.loop_start + poly.loop_total)


def _point_in_polygon(point, vertices):
    x, y = point
    inside = False
    previous = len(vertices) - 1
    for current, (x1, y1) in enumerate(vertices):
        x0, y0 = vertices[previous]
        if ((y1 > y) != (y0 > y)):
            cross_x = (x0 - x1) * (y - y1) / (y0 - y1) + x1
            if x < cross_x:
                inside = not inside
        previous = current
    return inside


def _vertex_group(mesh, layer, loop_index):
    uv = _uv_array(layer)
    vertices = np.empty(len(uv), dtype=np.int32)
    mesh.loops.foreach_get("vertex_index", vertices)
    same_vertex = np.flatnonzero(vertices == vertices[loop_index])
    matching = np.all(np.abs(uv[same_vertex] - uv[loop_index]) < 1e-6, axis=1)
    return same_vertex[matching].tolist()


def _edge_group(mesh, layer, index, next_index):
    uv = _uv_array(layer)
    edge_indices = np.empty(len(uv), dtype=np.int32)
    mesh.loops.foreach_get("edge_index", edge_indices)
    starts, totals = _polygon_loop_ranges(mesh)
    successors = _successor_loops(len(uv), starts, totals)
    sides = np.flatnonzero(edge_indices == edge_indices[index])
    start, end = uv[sides], uv[successors[sides]]
    same = np.all(np.abs(start - uv[index]) < 1e-6, axis=1)
    same &= np.all(np.abs(end - uv[next_index]) < 1e-6, axis=1)
    opposite = np.all(np.abs(start - uv[next_index]) < 1e-6, axis=1)
    opposite &= np.all(np.abs(end - uv[index]) < 1e-6, axis=1)
    matches = sides[same | opposite]
    return np.concatenate((matches, successors[matches])).tolist()


def _island_loop_indices(mesh, layer, start_poly_indices):
    edge_faces = {}
    for poly in mesh.polygons:
        for loop_index in _poly_loop_indices(poly):
            next_index = poly.loop_start + ((loop_index - poly.loop_start + 1) % poly.loop_total)
            edge_index = mesh.loops[loop_index].edge_index
            edge_faces.setdefault(edge_index, []).append((poly.index, loop_index, next_index))

    adjacency = {poly.index: set() for poly in mesh.polygons}
    for entries in edge_faces.values():
        for i, (face_a, loop_a, next_a) in enumerate(entries):
            for face_b, loop_b, next_b in entries[i + 1:]:
                a0 = mesh.loops[loop_a].vertex_index
                a1 = mesh.loops[next_a].vertex_index
                b0 = mesh.loops[loop_b].vertex_index
                b1 = mesh.loops[next_b].vertex_index
                if a0 == b0 and a1 == b1:
                    pairs = ((loop_a, loop_b), (next_a, next_b))
                elif a0 == b1 and a1 == b0:
                    pairs = ((loop_a, next_b), (next_a, loop_b))
                else:
                    continue
                if all(
                    abs(_loop_uv(layer, left).x - _loop_uv(layer, right).x) < 1e-6
                    and abs(_loop_uv(layer, left).y - _loop_uv(layer, right).y) < 1e-6
                    for left, right in pairs
                ):
                    adjacency[face_a].add(face_b)
                    adjacency[face_b].add(face_a)

    linked_faces = set(start_poly_indices)
    pending = list(linked_faces)
    while pending:
        current = pending.pop()
        for neighbor in adjacency.get(current, ()):
            if neighbor not in linked_faces:
                linked_faces.add(neighbor)
                pending.append(neighbor)
    result = set()
    for poly_index in linked_faces:
        result.update(_poly_loop_indices(mesh.polygons[poly_index]))
    return result


def _nearest_component(mesh, layer, region, mode, mouse, linked):
    points = _uv_pixels(layer, region)
    if points is None or not len(points):
        return float("inf"), None
    starts, totals = _polygon_loop_ranges(mesh)
    if linked or mode in {'FACE', 'ISLAND'}:
        lower = np.minimum.reduceat(points, starts, axis=0)
        upper = np.maximum.reduceat(points, starts, axis=0)
        candidates = np.flatnonzero(np.all((lower <= mouse) & (upper >= mouse), axis=1))
        for i in candidates.tolist():
            if _point_in_polygon(mouse, points[starts[i]:starts[i] + totals[i]]):
                return 0.0, (mesh.polygons[i], None)
        return float("inf"), None

    delta = np.asarray(mouse, dtype=np.float32) - points
    radius = 10.0
    if mode == 'EDGE':
        successors = _successor_loops(len(points), starts, totals)
        vectors = points[successors] - points
        length_sq = np.einsum('ij,ij->i', vectors, vectors)
        along = np.einsum('ij,ij->i', delta, vectors)
        fraction = np.divide(along, length_sq, out=np.zeros_like(along), where=length_sq >= 1e-6)
        delta -= np.clip(fraction, 0.0, 1.0)[:, None] * vectors
        radius = 7.0
    distance_sq = np.einsum('ij,ij->i', delta, delta)
    index = int(np.argmin(distance_sq))
    if distance_sq[index] > radius * radius:
        return float("inf"), None
    poly_index = int(np.searchsorted(starts, index, side='right') - 1)
    return math.sqrt(distance_sq[index]), (mesh.polygons[poly_index], index)


def _apply_hit(context, mouse, extend=False, subtract=False, linked=False):
    settings = _settings(context.scene)
    mode = settings.select_mode
    selection = _read_selection(settings)
    hits = {}
    nearest = None
    nearest_distance = float("inf")
    for obj, mesh, layer in _selected_uv_meshes(context):
        distance, component = _nearest_component(mesh, layer, context.region, mode, mouse, linked)
        if component is not None and distance < nearest_distance:
            nearest = (obj, mesh, layer, *component)
            nearest_distance = distance
    if nearest is not None:
        obj, mesh, layer, poly, index = nearest
        if linked or mode == 'ISLAND':
            loops = _island_loop_indices(mesh, layer, (poly.index,))
        elif mode == 'FACE':
            loops = _poly_loop_indices(poly)
        elif mode == 'VERTEX':
            loops = _vertex_group(mesh, layer, index)
        else:
            next_index = poly.loop_start + ((index - poly.loop_start + 1) % poly.loop_total)
            loops = _edge_group(mesh, layer, index, next_index)
        hits[_selection_key(obj, layer)] = loops
    if not extend and not subtract:
        selection = {}
    for key, loops in hits.items():
        current = {int(index) for index in selection.get(key, ())}
        if subtract:
            current.difference_update(loops)
        else:
            current.update(loops)
        if current:
            selection[key] = sorted(current)
        else:
            selection.pop(key, None)
    if hits or (not extend and not subtract):
        _write_selection(settings, selection)
        _tag_image_areas()


def _box_select(context, start, end, extend=False, subtract=False):
    settings = _settings(context.scene)
    mode = settings.select_mode
    lower, upper = np.minimum(start, end), np.maximum(start, end)
    hits = {}
    for obj, mesh, layer in _selected_uv_meshes(context):
        points = _uv_pixels(layer, context.region)
        if points is None or not len(points):
            continue
        starts, totals = _polygon_loop_ranges(mesh)
        centers = points
        if mode == 'EDGE':
            successors = _successor_loops(len(points), starts, totals)
            centers = (points + points[successors]) * 0.5
        elif mode in {'FACE', 'ISLAND'}:
            centers = np.add.reduceat(points, starts, axis=0) / totals[:, None]
        inside = np.all((centers >= lower) & (centers <= upper), axis=1)
        indices = np.flatnonzero(inside)
        if not len(indices):
            continue
        if mode == 'EDGE':
            loops = np.concatenate((indices, successors[indices])).tolist()
        elif mode == 'FACE':
            loops = np.flatnonzero(np.repeat(inside, totals)).tolist()
        elif mode == 'ISLAND':
            loops = _island_loop_indices(mesh, layer, indices.tolist())
        else:
            loops = indices.tolist()
        hits[_selection_key(obj, layer)] = loops

    selection = _read_selection(settings)
    if not extend and not subtract:
        selection = {}
    for key, loops in hits.items():
        current = {int(index) for index in selection.get(key, ())}
        if subtract:
            current.difference_update(loops)
        else:
            current.update(loops)
        if current:
            selection[key] = sorted(current)
        else:
            selection.pop(key, None)
    _write_selection(settings, selection)
    settings.box_json = ""
    _tag_image_areas()


def _ensure_contiguous_f32(positions):
    if isinstance(positions, np.ndarray):
        if positions.dtype != np.float32 or not positions.flags['C_CONTIGUOUS']:
            return np.ascontiguousarray(positions, dtype=np.float32)
        return positions
    return positions


def _get_shaders(need_point=False):
    global _SHADER_UNIFORM, _SHADER_POINT
    if _SHADER_UNIFORM is None:
        _SHADER_UNIFORM = gpu.shader.from_builtin('UNIFORM_COLOR')
    if need_point and _SHADER_POINT is None:
        _SHADER_POINT = gpu.shader.from_builtin('POINT_UNIFORM_COLOR')
    return _SHADER_UNIFORM, (_SHADER_POINT if need_point else None)


def _draw_batch(shader, primitive, positions, color):
    if not len(positions):
        return
    batch = batch_for_shader(shader, primitive, {"pos": _ensure_contiguous_f32(positions)})
    shader.bind()
    shader.uniform_float("color", color)
    batch.draw(shader)


def _draw_uv_points(shader, positions, color, size):
    if not len(positions):
        return
    batch = batch_for_shader(shader, 'POINTS', {'pos': _ensure_contiguous_f32(positions)})
    shader.bind()
    shader.uniform_float('color', color)
    gpu.state.point_size_set(size)
    batch.draw(shader)


def _uv_array(layer):
    values = np.empty((len(layer.uv), 2), dtype=np.float32)
    layer.uv.foreach_get("vector", values.ravel())
    return values


def _uv_pixels(layer, region):
    origin = np.asarray(region.view2d.region_to_view(0, 0), dtype=np.float32)
    top_right = np.asarray(region.view2d.region_to_view(region.width, region.height),
                           dtype=np.float32)
    span = top_right - origin
    if np.any(np.abs(span) < 1e-6):
        return None
    scale = np.asarray((region.width, region.height), dtype=np.float32) / span
    return (_uv_array(layer) - origin) * scale


def _polygon_loop_ranges(mesh):
    starts = np.empty(len(mesh.polygons), dtype=np.int32)
    totals = np.empty_like(starts)
    mesh.polygons.foreach_get("loop_start", starts)
    mesh.polygons.foreach_get("loop_total", totals)
    return starts, totals


def _successor_loops(count, starts, totals):
    successors = np.arange(1, count + 1, dtype=np.int32)
    successors[starts + totals - 1] = starts
    return successors


def _overlay_geometry(mesh, points, selection, mode):
    if not len(points):
        return ()
    starts, totals = _polygon_loop_ranges(mesh)
    successors = _successor_loops(len(points), starts, totals)
    selected = np.zeros(len(points), dtype=bool)
    selected_indices = np.asarray(selection, dtype=np.intp)
    selected[selected_indices[(selected_indices >= 0) & (selected_indices < len(points))]] = True

    faces = points[:0]
    selected_edges = selected & selected[successors]
    if mode in {'FACE', 'ISLAND'}:
        selected_polys = np.logical_and.reduceat(selected, starts)
        selected_edges = np.repeat(selected_polys, totals)
        if selected_polys.any():
            if not len(mesh.loop_triangles) and len(mesh.polygons):
                mesh.calc_loop_triangles()
            triangles = mesh.loop_triangles
            if len(triangles):
                corners = np.empty((len(triangles), 3), dtype=np.int32)
                polygon_ids = np.empty(len(triangles), dtype=np.int32)
                triangles.foreach_get("loops", corners.ravel())
                triangles.foreach_get("polygon_index", polygon_ids)
                faces = np.ascontiguousarray(
                    points[corners[selected_polys[polygon_ids]]].reshape(-1, 2),
                    dtype=np.float32,
                )

    segments = np.stack((points, points[successors]), axis=1)
    batches = [
        ('TRIS', _ensure_contiguous_f32(faces), (1.0, 0.32, 0.04, 0.22), None),
        ('LINES', np.ascontiguousarray(segments[~selected_edges].reshape(-1, 2), dtype=np.float32), (0.035, 0.035, 0.035, 0.95), None),
        ('LINES', np.ascontiguousarray(segments[selected_edges].reshape(-1, 2), dtype=np.float32), (1.0, 0.32, 0.04, 1.0), None),
    ]
    if mode == 'VERTEX':
        batches.extend((
            ('POINTS', np.ascontiguousarray(points[~selected], dtype=np.float32), (0.02, 0.02, 0.02, 1.0), 3.0),
            ('POINTS', np.ascontiguousarray(points[selected], dtype=np.float32), (1.0, 0.34, 0.02, 1.0), 6.0),
        ))
    return batches


def _build_cached_mesh_batches(obj, mesh, layer, selection_indices, mode, shader, point_shader):
    points = _uv_array(layer)
    if not len(points):
        return ()
    built = []
    for primitive, positions, color, point_size in _overlay_geometry(
        mesh, points, selection_indices, mode,
    ):
        if not len(positions):
            continue
        target_shader = point_shader if primitive == 'POINTS' else shader
        if target_shader is None:
            continue
        batch = batch_for_shader(target_shader, primitive, {'pos': _ensure_contiguous_f32(positions)})
        built.append((primitive, batch, color, point_size))
    return tuple(built)


def _draw_uv_view_overlay():
    context = bpy.context
    area = getattr(context, "area", None)
    region = getattr(context, "region", None)
    settings = _settings(getattr(context, "scene", None))
    active_space = getattr(getattr(area, "spaces", None), "active", None) if area is not None else None
    if (settings is None or not settings.enabled or context.mode != 'OBJECT'
            or area is None or area.type != 'IMAGE_EDITOR'
            or active_space is None or active_space.mode != 'UV'
            or region is None or region.type != 'WINDOW'):
        return

    selection = _read_selection(settings)
    select_mode = settings.select_mode
    selection_raw = settings.selection_json
    try:
        shader, point_shader = _get_shaders(need_point=(select_mode == 'VERTEX'))
        gpu.state.blend_set('ALPHA')
        active_keys = set()
        for obj, mesh, layer in _selected_uv_meshes(context):
            cache_key = (mesh.as_pointer(), layer.name)
            active_keys.add(cache_key)
            sig = (
                len(mesh.loops),
                len(mesh.polygons),
                select_mode,
                selection_raw,
                _UV_CACHE_GEN,
            )
            cached = _GPU_MESH_CACHE.get(cache_key)
            if cached is None or cached.get("sig") != sig:
                batches = _build_cached_mesh_batches(
                    obj, mesh, layer,
                    selection.get(_selection_key(obj, layer), ()),
                    select_mode, shader, point_shader,
                )
                cached = {"sig": sig, "batches": batches}
                _GPU_MESH_CACHE[cache_key] = cached
            else:
                batches = cached["batches"]

            for primitive, batch, color, point_size in batches:
                if primitive == 'POINTS':
                    if point_shader is None:
                        continue
                    point_shader.bind()
                    point_shader.uniform_float('color', color)
                    gpu.state.point_size_set(point_size)
                    batch.draw(point_shader)
                else:
                    shader.bind()
                    shader.uniform_float('color', color)
                    batch.draw(shader)

        if len(_GPU_MESH_CACHE) > len(active_keys):
            for stale_key in [k for k in _GPU_MESH_CACHE if k not in active_keys]:
                _GPU_MESH_CACHE.pop(stale_key, None)
    except (AttributeError, ReferenceError, RuntimeError, TypeError, ValueError):
        return
    finally:
        try:
            gpu.state.line_width_set(1.0)
            gpu.state.point_size_set(1.0)
            gpu.state.blend_set('NONE')
        except (AttributeError, RuntimeError):
            pass


def _draw_uv_overlay():
    context = bpy.context
    area = getattr(context, "area", None)
    region = getattr(context, "region", None)
    settings = _settings(getattr(context, "scene", None))
    active_space = getattr(getattr(area, "spaces", None), "active", None) if area is not None else None
    if (settings is None or not settings.enabled or not settings.box_json
            or context.mode != 'OBJECT'
            or area is None or area.type != 'IMAGE_EDITOR'
            or active_space is None or active_space.mode != 'UV'
            or region is None or region.type != 'WINDOW'):
        return

    try:
        x1, y1, x2, y2 = json.loads(settings.box_json)
    except (TypeError, ValueError):
        return

    try:
        shader, _ = _get_shaders(need_point=False)
        gpu.state.blend_set('ALPHA')
        rect = ((x1, y1), (x2, y1), (x2, y2), (x1, y2))
        outline = [point for index, start in enumerate(rect)
                   for point in (start, rect[(index + 1) % 4])]
        fill = (rect[0], rect[1], rect[2], rect[0], rect[2], rect[3])
        _draw_batch(shader, 'TRIS', fill, (0.18, 0.48, 0.9, 0.12))
        _draw_batch(shader, 'LINES', outline, (0.28, 0.62, 1.0, 0.95))
    except (AttributeError, ReferenceError, RuntimeError, TypeError, ValueError):
        return
    finally:
        try:
            gpu.state.line_width_set(1.0)
            gpu.state.point_size_set(1.0)
            gpu.state.blend_set('NONE')
        except (AttributeError, RuntimeError):
            pass


def _mode_poll(context):
    area = getattr(context, "area", None)
    space = getattr(context, "space_data", None)
    settings = _settings(getattr(context, "scene", None))
    return bool(
        settings is not None and settings.enabled and context.mode == 'OBJECT'
        and area is not None and area.type == 'IMAGE_EDITOR'
        and space is not None and space.mode == 'UV'
        and _selected_uv_meshes(context)
    )


class UM_PG_ObjectModeUV(PropertyGroup):
    enabled: BoolProperty(
        name="物体模式 UV 编辑",
        description="在 UV 编辑器中直接编辑所选网格的 UV，目标物体保持物体模式",
        default=True,
    )
    select_mode: EnumProperty(
        name="UV 选择模式",
        items=_UV_SELECT_MODES,
        default='VERTEX',
        update=lambda self, _context: _tag_image_areas(),
    )
    selection_json: StringProperty(
        name="物体模式 UV 选择",
        default="{}",
        options={'HIDDEN', 'SKIP_SAVE'},
    )
    box_json: StringProperty(
        name="框选预览",
        default="",
        options={'HIDDEN', 'SKIP_SAVE'},
    )


class UVMM_OT_ObjectUVSelect(Operator):
    bl_idname = "uvmm.object_uv_select"
    bl_label = "物体模式 UV 选择"
    bl_description = "在 UV 编辑器中选取 UV；拖动鼠标可框选"
    bl_options = {'REGISTER', 'UNDO'}

    linked: BoolProperty(default=False, options={'HIDDEN'})

    @classmethod
    def poll(cls, context):
        return _mode_poll(context)

    def invoke(self, context, event):
        if self.linked or event.value != 'CLICK_DRAG':
            _apply_hit(
                context, (event.mouse_region_x, event.mouse_region_y),
                extend=event.shift, subtract=event.ctrl,
                linked=self.linked or event.value == 'DOUBLE_CLICK',
            )
            return {'FINISHED'}
        self._area_pointer = context.area.as_pointer()
        self._start = (
            event.mouse_region_x + event.mouse_prev_press_x - event.mouse_x,
            event.mouse_region_y + event.mouse_prev_press_y - event.mouse_y,
        )
        self._end = (event.mouse_region_x, event.mouse_region_y)
        self._button = event.type
        self._extend = event.shift
        self._subtract = event.ctrl
        _settings(context.scene).box_json = json.dumps((*self._start, *self._end))
        _tag_image_areas()
        context.window_manager.modal_handler_add(self)
        return {'RUNNING_MODAL'}

    def modal(self, context, event):
        if context.area is None or context.area.as_pointer() != self._area_pointer:
            return {'PASS_THROUGH'}
        if event.type == 'MOUSEMOVE':
            self._end = (event.mouse_region_x, event.mouse_region_y)
            _settings(context.scene).box_json = json.dumps((*self._start, *self._end))
            _tag_image_areas()
            return {'RUNNING_MODAL'}
        if event.type == self._button and event.value == 'RELEASE':
            end = (event.mouse_region_x, event.mouse_region_y)
            _box_select(context, self._start, end, self._extend, self._subtract)
            return {'FINISHED'}
        if event.value == 'PRESS' and (event.type == 'ESC' or
                                       (event.type == 'RIGHTMOUSE' and self._button != 'RIGHTMOUSE')):
            _settings(context.scene).box_json = ""
            _tag_image_areas()
            return {'CANCELLED'}
        return {'PASS_THROUGH'}


class UVMM_OT_ObjectUVBoxSelect(Operator):
    bl_idname = "uvmm.object_uv_box_select"
    bl_label = "物体模式 UV 框选"
    bl_description = "在 UV 编辑器中框选 UV 元素"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return _mode_poll(context)

    def invoke(self, context, _event):
        self._area_pointer = context.area.as_pointer()
        self._start = None
        self._extend = False
        self._subtract = False
        context.window_manager.modal_handler_add(self)
        return {'RUNNING_MODAL'}

    def modal(self, context, event):
        if context.area is None or context.area.as_pointer() != self._area_pointer:
            return {'PASS_THROUGH'}
        if event.type == 'LEFTMOUSE' and event.value == 'PRESS':
            self._start = (event.mouse_region_x, event.mouse_region_y)
            self._end = self._start
            self._extend = event.shift
            self._subtract = event.ctrl
            return {'RUNNING_MODAL'}
        if self._start is not None and event.type == 'MOUSEMOVE':
            self._end = (event.mouse_region_x, event.mouse_region_y)
            _settings(context.scene).box_json = json.dumps((*self._start, *self._end))
            _tag_image_areas()
            return {'RUNNING_MODAL'}
        if self._start is not None and event.type == 'LEFTMOUSE' and event.value == 'RELEASE':
            _box_select(context, self._start, self._end, self._extend, self._subtract)
            return {'FINISHED'}
        if event.type in {'ESC', 'RIGHTMOUSE'} and event.value == 'PRESS':
            _settings(context.scene).box_json = ""
            _tag_image_areas()
            return {'CANCELLED'}
        return {'PASS_THROUGH'}


def _collect_transform_targets(context):
    selection = _read_selection(_settings(context.scene))
    for obj, mesh, layer in _selected_uv_meshes(context):
        indices = np.asarray(selection.get(_selection_key(obj, layer), ()), dtype=np.intp)
        indices = indices[(indices >= 0) & (indices < len(layer.uv))]
        if len(indices):
            yield mesh, layer, indices


def _write_uv_coordinates(mesh, layer, indices, coordinates):
    if len(indices) >= 128:
        values = _uv_array(layer)
        values[indices] = coordinates
        layer.uv.foreach_set("vector", values.ravel())
    else:
        for index, uv in zip(indices, coordinates):
            layer.uv[int(index)].vector = uv
    mesh.update_tag()
    _invalidate_gpu_cache(mesh)


class UVMM_OT_ObjectUVTransform(Operator):
    bl_idname = "uvmm.object_uv_transform"
    bl_label = "物体模式 UV 变换"
    bl_description = "直接变换所选 UV；目标物体保持物体模式"
    bl_options = {'REGISTER', 'UNDO', 'BLOCKING'}

    operation: EnumProperty(
        name="变换",
        items=(('MOVE', "移动", ""), ('ROTATE', "旋转", ""), ('SCALE', "缩放", "")),
        default='MOVE',
        options={'HIDDEN'},
    )

    @classmethod
    def poll(cls, context):
        return _mode_poll(context) and next(_collect_transform_targets(context), None) is not None

    def invoke(self, context, event):
        self._area_pointer = context.area.as_pointer()
        self._region = context.region
        self._targets = []
        for mesh, layer, indices in _collect_transform_targets(context):
            if len(indices) >= 128:
                original = _uv_array(layer)[indices]
            else:
                original = np.asarray([tuple(layer.uv[int(i)].vector) for i in indices],
                                      dtype=np.float32)
            self._targets.append((mesh, layer.name, indices, original))
        if not self._targets:
            return {'CANCELLED'}
        self._start_mouse = (event.mouse_region_x, event.mouse_region_y)
        self._start_uv = _region_to_view(self._region, self._start_mouse)
        if self._start_uv is None:
            return {'CANCELLED'}
        count = sum(len(uv) for _, _, _, uv in self._targets)
        self._pivot = sum(uv.sum(axis=0, dtype=np.float64) for _, _, _, uv in self._targets) / count
        space = context.space_data
        if getattr(space, "pivot_point", '') == 'CURSOR':
            self._pivot = tuple(space.cursor_location)
        self._axis = None
        self._numeric = ""
        self._current_mouse = self._start_mouse
        context.window_manager.modal_handler_add(self)
        return {'RUNNING_MODAL'}

    def _write(self, transform):
        for mesh, layer_name, indices, original in self._targets:
            layer = mesh.uv_layers.get(layer_name)
            if layer is not None:
                _write_uv_coordinates(mesh, layer, indices, transform(original))

    def _apply(self):
        current_uv = _region_to_view(self._region, self._current_mouse)
        if current_uv is None:
            return
        dx = current_uv[0] - self._start_uv[0]
        dy = current_uv[1] - self._start_uv[1]
        if self.operation == 'MOVE':
            if self._axis == 'X':
                dy = 0.0
            elif self._axis == 'Y':
                dx = 0.0
            self._write(lambda uv: uv + (dx, dy))
            return
        start = np.asarray(self._start_uv) - self._pivot
        current = np.asarray(current_uv) - self._pivot
        start_length = math.hypot(*start)
        current_length = math.hypot(*current)
        if self.operation == 'ROTATE':
            angle = 0.0
            if start_length >= 1e-6 and current_length >= 1e-6:
                angle = math.atan2(current[1], current[0]) - math.atan2(start[1], start[0])
            self._apply_numeric_rotation(angle)
        else:
            self._apply_numeric_scale(current_length / start_length if start_length >= 1e-6 else 1.0)

    def _apply_numeric_move(self, value):
        offset = (0.0, value) if self._axis == 'Y' else (value, 0.0)
        self._write(lambda uv: uv + offset)

    def modal(self, context, event):
        if context.area is None or context.area.as_pointer() != self._area_pointer:
            return {'PASS_THROUGH'}
        if event.type == 'MOUSEMOVE':
            self._current_mouse = (event.mouse_region_x, event.mouse_region_y)
            self._apply()
            _tag_image_areas()
            return {'RUNNING_MODAL'}
        if event.type in {'X', 'Y'} and event.value == 'PRESS':
            self._axis = event.type
            self._current_mouse = (event.mouse_region_x, event.mouse_region_y)
            self._apply()
            return {'RUNNING_MODAL'}
        if event.type in {'ONE', 'TWO', 'THREE', 'FOUR', 'FIVE', 'SIX', 'SEVEN', 'EIGHT', 'NINE', 'ZERO', 'PERIOD', 'NUMPAD_PERIOD', 'MINUS'} and event.value == 'PRESS':
            char = event.unicode
            if not char and event.type == 'MINUS':
                char = '-'
            if char and (char.isdigit() or char in '.-'):
                self._numeric += char
            return {'RUNNING_MODAL'}
        if event.type in {'RET', 'NUMPAD_ENTER'} and event.value == 'PRESS':
            if self._numeric:
                value = float(self._numeric)
                if self.operation == 'MOVE':
                    self._apply_numeric_move(value)
                elif self.operation == 'ROTATE':
                    angle = math.radians(value)
                    self._apply_numeric_rotation(angle)
                else:
                    self._apply_numeric_scale(value)
            _tag_image_areas()
            return {'FINISHED'}
        if event.type == 'LEFTMOUSE' and event.value == 'PRESS':
            return {'RUNNING_MODAL'}
        if ((event.type == 'ESC' and event.value == 'PRESS')
                or (event.type == 'RIGHTMOUSE' and event.value == 'PRESS')):
            self._write(lambda uv: uv)
            _tag_image_areas()
            return {'CANCELLED'}
        if event.type in {'LEFTMOUSE', 'RET', 'NUMPAD_ENTER'} and event.value == 'RELEASE':
            return {'FINISHED'}
        return {'RUNNING_MODAL'}

    def _apply_numeric_rotation(self, angle):
        cos_a, sin_a = math.cos(angle), math.sin(angle)
        rotation = np.asarray(((cos_a, sin_a), (-sin_a, cos_a)))
        self._write(lambda uv: self._pivot + (uv - self._pivot) @ rotation)

    def _apply_numeric_scale(self, factor):
        self._write(lambda uv: self._pivot + (uv - self._pivot) * factor)


class UVMM_OT_ObjectUVSelectAll(Operator):
    bl_idname = "uvmm.object_uv_select_all"
    bl_label = "选择 UV"
    bl_options = {'REGISTER', 'UNDO'}

    action: EnumProperty(
        name="操作",
        items=(('SELECT', "全选", ""), ('DESELECT', "取消选择", ""), ('INVERT', "反选", "")),
        default='SELECT',
        options={'HIDDEN'},
    )

    @classmethod
    def poll(cls, context):
        return _mode_poll(context)

    def execute(self, context):
        settings = _settings(context.scene)
        selection = _read_selection(settings)
        for obj, mesh, layer in _selected_uv_meshes(context):
            key = _selection_key(obj, layer)
            all_loops = set(range(len(mesh.loops)))
            current = {int(index) for index in selection.get(key, ())}
            if self.action == 'SELECT':
                current = all_loops
            elif self.action == 'DESELECT':
                current.clear()
            else:
                current = all_loops.difference(current)
            if current:
                selection[key] = sorted(current)
            else:
                selection.pop(key, None)
        _write_selection(settings, selection)
        _tag_image_areas()
        return {'FINISHED'}


class UVMM_OT_ObjectUVSetSelectMode(Operator):
    bl_idname = "uvmm.object_uv_set_select_mode"
    bl_label = "UV 选择模式"
    bl_options = {'REGISTER', 'UNDO'}

    mode: EnumProperty(name="模式", items=_UV_SELECT_MODES, default='VERTEX')

    @classmethod
    def poll(cls, context):
        return _mode_poll(context)

    def execute(self, context):
        _settings(context.scene).select_mode = self.mode
        _tag_image_areas()
        return {'FINISHED'}


classes = (
    UM_PG_ObjectModeUV,
    UVMM_OT_ObjectUVSelect,
    UVMM_OT_ObjectUVBoxSelect,
    UVMM_OT_ObjectUVTransform,
    UVMM_OT_ObjectUVSelectAll,
    UVMM_OT_ObjectUVSetSelectMode,
)


def _add_keymap_item(keymap, idname, event_type, event_value='PRESS', **modifiers):
    item = keymap.keymap_items.new(
        idname, event_type, event_value,
        shift=modifiers.get('shift', False),
        ctrl=modifiers.get('ctrl', False),
        alt=modifiers.get('alt', False),
        oskey=modifiers.get('oskey', False),
        key_modifier=modifiers.get('key_modifier', 'NONE'),
        head=True,
    )
    return item


def _remove_keymaps():
    wm = getattr(bpy.context, "window_manager", None)
    keyconfig = getattr(wm, "keyconfigs", None) if wm else None
    addon_keyconfig = getattr(keyconfig, "addon", None) if keyconfig else None
    if addon_keyconfig is None:
        return
    for keymap in tuple(addon_keyconfig.keymaps):
        if keymap.name not in {"UV Editor", "Image", "Image Editor"}:
            continue
        for item in tuple(keymap.keymap_items):
            if item.idname.startswith("uvmm.object_uv_"):
                keymap.keymap_items.remove(item)


def _mirror_user_bindings(keymap, registered_signatures):
    wm = getattr(bpy.context, "window_manager", None)
    keyconfigs = getattr(wm, "keyconfigs", None) if wm else None
    user_keyconfig = getattr(keyconfigs, "user", None) if keyconfigs else None
    source = user_keyconfig.keymaps.get("UV Editor") if user_keyconfig else None
    if source is None:
        return
    transform_operations = {
        'uv.translate': 'MOVE', 'transform.translate': 'MOVE',
        'uv.rotate': 'ROTATE', 'transform.rotate': 'ROTATE',
        'uv.scale': 'SCALE', 'transform.resize': 'SCALE',
    }
    mapping = {
        **dict.fromkeys(transform_operations, 'uvmm.object_uv_transform'),
        'uv.select': 'uvmm.object_uv_select',
        'uv.select_box': 'uvmm.object_uv_box_select',
        'uv.select_linked_pick': 'uvmm.object_uv_select',
        'uv.select_all': 'uvmm.object_uv_select_all',
        'uv.select_mode': 'uvmm.object_uv_set_select_mode',
    }
    for source_item in source.keymap_items:
        target_id = mapping.get(source_item.idname)
        if target_id is None or not source_item.active:
            continue
        if target_id == 'uvmm.object_uv_transform' and (
            source_item.value != 'PRESS' or getattr(source_item.properties, 'cursor_transform', False)
        ):
            continue
        if source_item.idname == 'uv.select_box' and getattr(source_item.properties, 'pinned', False):
            continue
        event_value = source_item.value
        if (source_item.idname == 'uv.select' and source_item.type in {'LEFTMOUSE', 'RIGHTMOUSE'}
                and event_value == 'PRESS'):
            event_value = 'CLICK'
        signature = (
            target_id, source_item.type, event_value,
            source_item.shift, source_item.ctrl, source_item.alt,
            source_item.oskey, source_item.key_modifier,
        )
        if signature in registered_signatures:
            continue
        target = _add_keymap_item(
            keymap, target_id, source_item.type, event_value,
            shift=source_item.shift, ctrl=source_item.ctrl, alt=source_item.alt,
            oskey=source_item.oskey, key_modifier=source_item.key_modifier,
        )
        if target_id == 'uvmm.object_uv_select' and source_item.idname == 'uv.select_linked_pick':
            target.properties.linked = True
        elif target_id == 'uvmm.object_uv_select_all':
            try:
                target.properties.action = source_item.properties.action
            except (AttributeError, TypeError, ValueError):
                pass
        elif target_id == 'uvmm.object_uv_transform':
            target.properties.operation = transform_operations[source_item.idname]
        elif target_id == 'uvmm.object_uv_set_select_mode':
            try:
                target.properties.mode = source_item.properties.type
            except (AttributeError, TypeError, ValueError):
                pass
        registered_signatures.add(signature)


def _register_keymap(keymap_name, space_type):
    wm = getattr(bpy.context, "window_manager", None)
    keyconfigs = getattr(wm, "keyconfigs", None) if wm else None
    addon_keyconfig = getattr(keyconfigs, "addon", None) if keyconfigs else None
    if addon_keyconfig is None:
        return
    keymap = addon_keyconfig.keymaps.new(name=keymap_name, space_type=space_type)
    signatures = set()
    defaults = (
        ('uvmm.object_uv_select', 'LEFTMOUSE', 'CLICK', {}),
        ('uvmm.object_uv_select', 'LEFTMOUSE', 'CLICK_DRAG', {}),
        ('uvmm.object_uv_box_select', 'B', 'PRESS', {}),
        ('uvmm.object_uv_transform', 'G', 'PRESS', {'operation': 'MOVE'}),
        ('uvmm.object_uv_transform', 'R', 'PRESS', {'operation': 'ROTATE'}),
        ('uvmm.object_uv_transform', 'S', 'PRESS', {'operation': 'SCALE'}),
        ('uvmm.object_uv_select_all', 'A', 'PRESS', {'action': 'SELECT'}),
        ('uvmm.object_uv_select_all', 'A', 'PRESS', {'action': 'DESELECT', 'alt': True}),
        ('uvmm.object_uv_select_all', 'I', 'PRESS', {'action': 'INVERT', 'ctrl': True}),
    )
    for idname, event_type, event_value, values in defaults:
        modifiers = {key: value for key, value in values.items()
                     if key in {'shift', 'ctrl', 'alt', 'oskey', 'key_modifier'}}
        item = _add_keymap_item(keymap, idname, event_type, event_value, **modifiers)
        for name, value in values.items():
            if name not in modifiers:
                setattr(item.properties, name, value)
        signatures.add((idname, event_type, event_value,
                        modifiers.get('shift', False), modifiers.get('ctrl', False),
                        modifiers.get('alt', False), modifiers.get('oskey', False),
                        modifiers.get('key_modifier', 'NONE')))
    _mirror_user_bindings(keymap, signatures)


def _register_keymaps():
    # Blender routes Object Mode Image Editor events through the Image map
    # whose space type is IMAGE_EDITOR. UV Editor / EMPTY is reserved for the
    # native mesh-Edit-Mode keymap and is not active for this feature.
    _register_keymap("Image", 'IMAGE_EDITOR')


@persistent
def _on_depsgraph_update(scene, depsgraph):
    if not _GPU_MESH_CACHE:
        return
    settings = _settings(scene)
    if settings is None or not settings.enabled:
        _GPU_MESH_CACHE.clear()
        return
    cached_ptrs = {key[0] for key in _GPU_MESH_CACHE}
    for update in depsgraph.updates:
        if not update.is_updated_geometry:
            continue
        try:
            orig = update.id.original or update.id
        except (ReferenceError, AttributeError):
            continue
        mesh = orig if isinstance(orig, bpy.types.Mesh) else (
            orig.data if isinstance(orig, bpy.types.Object) and orig.type == 'MESH' else None
        )
        if mesh is not None and mesh.as_pointer() in cached_ptrs:
            _invalidate_gpu_cache(mesh)


@persistent
def _on_cache_reset(*_args):
    _invalidate_gpu_cache()


_CACHE_HANDLERS = (
    (bpy.app.handlers.depsgraph_update_post, _on_depsgraph_update),
    (bpy.app.handlers.undo_post, _on_cache_reset),
    (bpy.app.handlers.redo_post, _on_cache_reset),
    (bpy.app.handlers.load_post, _on_cache_reset),
)


def _remove_owned_draw_handler():
    global _DRAW_HANDLE, _VIEW_DRAW_HANDLE
    if _VIEW_DRAW_HANDLE is not None:
        try:
            bpy.types.SpaceImageEditor.draw_handler_remove(_VIEW_DRAW_HANDLE, 'WINDOW')
        except (ReferenceError, RuntimeError, ValueError):
            pass
        _VIEW_DRAW_HANDLE = None
    if _DRAW_HANDLE is not None:
        try:
            bpy.types.SpaceImageEditor.draw_handler_remove(_DRAW_HANDLE, 'WINDOW')
        except (ReferenceError, RuntimeError, ValueError):
            pass
        _DRAW_HANDLE = None


def register():
    global _DRAW_HANDLE, _VIEW_DRAW_HANDLE
    for cls in classes:
        bpy.utils.register_class(cls)
    if not hasattr(bpy.types.Scene, "um_object_mode_uv"):
        bpy.types.Scene.um_object_mode_uv = bpy.props.PointerProperty(type=UM_PG_ObjectModeUV)
    _remove_keymaps()
    _register_keymaps()
    _remove_owned_draw_handler()
    for handler_list, handler in _CACHE_HANDLERS:
        if handler not in handler_list:
            handler_list.append(handler)
    if not bpy.app.background:
        _VIEW_DRAW_HANDLE = bpy.types.SpaceImageEditor.draw_handler_add(
            _draw_uv_view_overlay, (), 'WINDOW', 'POST_VIEW',
        )
        _DRAW_HANDLE = bpy.types.SpaceImageEditor.draw_handler_add(
            _draw_uv_overlay, (), 'WINDOW', 'POST_PIXEL',
        )


def unregister():
    for handler_list, handler in _CACHE_HANDLERS:
        if handler in handler_list:
            handler_list.remove(handler)
    _remove_keymaps()
    _remove_owned_draw_handler()
    _clear_runtime_caches()
    if hasattr(bpy.types.Scene, "um_object_mode_uv"):
        del bpy.types.Scene.um_object_mode_uv
    for cls in reversed(classes):
        try:
            bpy.utils.unregister_class(cls)
        except (RuntimeError, ValueError):
            pass
