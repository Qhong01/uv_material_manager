"""Viewport visualization for the active UV layer."""

import bpy
import bmesh
import blf
import gpu
import numpy as np
import time
from gpu_extras.batch import batch_for_shader
from mathutils import Vector
from bpy.app.handlers import persistent

_DRAW_HANDLE = None
_FEEDBACK_DRAW_HANDLE = None
_FEEDBACK_SHADER = None
_DRAW_CACHE = {}
_FEEDBACK_DURATION = 4.5


def _surface_shader():
    varying = gpu.types.GPUStageInterfaceInfo('uvmm_surface')
    varying.smooth('VEC3', 'viewNormal')
    varying.smooth('VEC2', 'checks')
    info = gpu.types.GPUShaderCreateInfo()
    info.vertex_in(0, 'VEC3', 'position')
    info.vertex_in(1, 'VEC3', 'normal')
    info.vertex_in(2, 'VEC2', 'metrics')
    info.vertex_out(varying)
    info.push_constant('MAT4', 'projection')
    info.push_constant('MAT3', 'normalMatrix')
    info.typedef_source('''struct UVMMStyle {
        vec4 fronts; vec4 backs; vec4 heatBase; vec4 heatMax; vec4 heat;
    };''')
    info.uniform_buf(0, 'UVMMStyle', 'style')
    info.fragment_out(0, 'VEC4', 'color')
    info.vertex_source('''void main() {
        gl_Position = projection * vec4(position, 1.0);
        gl_Position.z -= 0.000001 * gl_Position.w;
        viewNormal = normalMatrix * normal;
        checks = metrics;
    }''')
    info.fragment_source('''void main() {
        vec4 diagnostic = vec4(0.0);
        if (style.heat.z > 0.5) {
            float amount = clamp((checks.x - style.heat.x) / max(1e-6, 1.0 - style.heat.x), 0.0, 1.0);
            float heat = pow(amount, 1.0 / style.heat.y) * 4.0;
            if (heat < 1.0) diagnostic.rgb = mix(style.heatBase.rgb, vec3(0.0, .82, 1.0), heat);
            else if (heat < 2.0) diagnostic.rgb = mix(vec3(0.0, .82, 1.0), vec3(.12, 1.0, .08), heat - 1.0);
            else if (heat < 3.0) diagnostic.rgb = mix(vec3(.12, 1.0, .08), vec3(1.0, .92, 0.0), heat - 2.0);
            else diagnostic.rgb = mix(vec3(1.0, .92, 0.0), style.heatMax.rgb, heat - 3.0);
            diagnostic.a = mix(style.heatBase.a, style.heatMax.a, heat / 4.0);
        }
        if (style.heat.w > 0.5) {
            if (checks.y >= .5) diagnostic = style.backs;
            else if (style.heat.z < .5) diagnostic = style.fronts;
        }
        if (diagnostic.a < 1e-6) discard;
        vec3 n = normalize(viewNormal);
        if (!gl_FrontFacing) n = -n;
        float light = .40 + .60 * max(0.0, dot(n, normalize(vec3(-.35, .5, 1.0))));
        color = vec4(diagnostic.rgb * light, diagnostic.a);
    }''')
    return gpu.shader.create_from_info(info)


def _surface_batch(obj, depsgraph, cached_indices):
    from . import native_preview

    evaluated = obj.evaluated_get(depsgraph)
    mesh = evaluated.data
    temporary = mesh.is_editmode
    if temporary:
        mesh = evaluated.to_mesh()
        if mesh is None:
            return None, None
    try:
        count = len(mesh.loops)
        if not count:
            return None, None
        bulk = native_preview._bulk
        corners = bulk(mesh.loops, 'vertex_index', count, np.int32)
        triangles = bulk(mesh.loop_triangles, 'loops', (len(mesh.loop_triangles), 3), np.int32)
        if obj.mode == 'EDIT':
            hidden = bulk(mesh.polygons, 'hide', len(mesh.polygons), np.bool_)
            if np.any(hidden):
                faces = bulk(mesh.loop_triangles, 'polygon_index', len(triangles), np.int32)
                triangles = triangles[~hidden[faces]]
        if not len(triangles):
            return None, None
        coordinates = bulk(mesh.vertices, 'co', (len(mesh.vertices), 3), np.float32)
        metrics = np.zeros((count, 2), dtype=np.float32)
        for column, name in enumerate((native_preview.STRETCH, native_preview.FLIPPED)):
            attr = mesh.attributes.get(name)
            if attr is None:
                continue
            values = bulk(attr.data, 'value', len(attr.data), np.float32)
            if attr.domain == 'POINT' and len(values) == len(coordinates):
                metrics[:, column] = values[corners]
            elif attr.domain == 'CORNER' and len(values) == count:
                metrics[:, column] = values
        old_triangles, indices = cached_indices or (None, None)
        if not np.array_equal(triangles, old_triangles):
            indices = gpu.types.GPUIndexBuf(type='TRIS', seq=triangles)
        vertex_format = gpu.types.GPUVertFormat()
        vertex_format.attr_add(id='position', comp_type='F32', len=3, fetch_mode='FLOAT')
        vertex_format.attr_add(id='normal', comp_type='F32', len=3, fetch_mode='FLOAT')
        vertex_format.attr_add(id='metrics', comp_type='F32', len=2, fetch_mode='FLOAT')
        vertices = gpu.types.GPUVertBuf(vertex_format, count)
        vertices.attr_fill(id='position', data=coordinates[corners])
        vertices.attr_fill(id='normal', data=bulk(mesh.corner_normals, 'vector', (count, 3), np.float32))
        vertices.attr_fill(id='metrics', data=metrics)
        batch = gpu.types.GPUBatch(type='TRIS', buf=vertices, elem=indices)
        return batch, (triangles, indices)
    finally:
        if temporary:
            evaluated.to_mesh_clear()


def _draw_surface_checks(context, scene, state):
    cache_key = (scene.as_pointer(), 'surface')
    material = state.uv_display_mode == 'MATERIAL'
    show_metrics = material and (state.uv_show_stretch or state.uv_show_orientation)
    if not show_metrics:
        _DRAW_CACHE.pop(cache_key, None)
        return
    if context.space_data.shading.type not in {'SOLID', 'MATERIAL'}:
        return
    addon = context.preferences.addons.get(__package__.split('.')[0])
    if addon is None:
        return
    prefs = addon.preferences
    cached = _DRAW_CACHE.get(cache_key)
    if cached is None:
        cached = {'shader': _surface_shader(), 'batches': {}}
        _DRAW_CACHE[cache_key] = cached
    shader = cached['shader']
    batches = cached['batches']
    style = np.array((
        tuple(prefs.uv_material_front_color), tuple(prefs.uv_material_back_color),
        tuple(prefs.uv_material_base_color), tuple(prefs.uv_material_max_color),
        (prefs.uv_stretch_threshold, prefs.uv_stretch_strength,
         float(show_metrics and state.uv_show_stretch), float(show_metrics and state.uv_show_orientation)),
    ), dtype=np.float32)
    depsgraph = context.evaluated_depsgraph_get()
    shader.bind()
    style_buffer = gpu.types.GPUUniformBuf(style)
    shader.uniform_block('style', style_buffer)
    gpu.state.depth_test_set('LESS_EQUAL')
    gpu.state.depth_mask_set(False)
    gpu.state.blend_set('ALPHA')
    try:
        for obj in context.visible_objects:
            if obj.type != 'MESH' or not obj.visible_get(view_layer=context.view_layer, viewport=context.space_data):
                continue
            active_uv = obj.data.uv_layers.active
            if active_uv is None:
                continue
            key = obj.session_uid
            signature = (obj.data.session_uid, obj.mode, active_uv.name)
            entry = batches.get(key)
            if entry is None or entry[0] != signature or entry[3]:
                buffers = entry[2] if entry is not None and entry[0] == signature else None
                batch, buffers = _surface_batch(obj, depsgraph, buffers)
                entry = signature, batch, buffers, False
                batches[key] = entry
            if entry[1] is not None:
                world = obj.matrix_world
                shader.uniform_float('projection', context.region_data.perspective_matrix @ world)
                shader.uniform_float('normalMatrix', (context.region_data.view_matrix @ world).to_3x3().inverted_safe().transposed())
                entry[1].draw(shader)
    finally:
        gpu.state.depth_mask_set(True)
        gpu.state.depth_test_set('NONE')
        gpu.state.blend_set('NONE')


def _active_uv_layer(obj, bm):
    """Resolve the mesh's active UV map explicitly, including in Edit Mode."""
    active_layer = obj.data.uv_layers.active
    if active_layer is None:
        return None
    return bm.loops.layers.uv.get(active_layer.name)


def _edit_transform_active(window):
    if window is None:
        return False
    return any(
        getattr(operator, "bl_idname", "").startswith("TRANSFORM_OT_")
        for operator in window.modal_operators
    )


def _collect_boundary_edges(obj, lines):
    mesh = obj.data
    if mesh.uv_layers.active is None:
        return
    bm = bmesh.from_edit_mesh(mesh) if obj.mode == 'EDIT' else bmesh.new()
    if obj.mode != 'EDIT':
        bm.from_mesh(mesh)
    bm.normal_update()
    uv_layer = _active_uv_layer(obj, bm)
    if uv_layer is None:
        if obj.mode != 'EDIT':
            bm.free()
        return
    matrix = obj.matrix_world
    normal_matrix = matrix.to_3x3().inverted_safe().transposed()
    # Keep boundary lines just in front of the mesh surface.
    offset = max(obj.dimensions.length * 3e-4, 1e-5)
    for edge in bm.edges:
        loops = tuple(edge.link_loops)
        if not loops:
            continue
        is_boundary = len(loops) == 1
        if not is_boundary:
            def edge_uvs(loop):
                next_loop = loop.link_loop_next
                if loop.vert == edge.verts[0]:
                    return loop[uv_layer].uv, next_loop[uv_layer].uv
                return next_loop[uv_layer].uv, loop[uv_layer].uv

            first_a, first_b = edge_uvs(loops[0])
            for other in loops[1:]:
                other_a, other_b = edge_uvs(other)
                if (first_a - other_a).length_squared > 1e-12 or (first_b - other_b).length_squared > 1e-12:
                    is_boundary = True
                    break
        if is_boundary:
            normal = Vector((0.0, 0.0, 0.0))
            for loop in loops:
                normal += normal_matrix @ loop.face.normal
            if normal.length < 1e-6:
                normal = normal_matrix @ edge.verts[0].normal
            if normal.length >= 1e-6:
                normal.normalize()
            lines.extend((
                matrix @ edge.verts[0].co + normal * offset,
                matrix @ edge.verts[1].co + normal * offset,
            ))
    if obj.mode != 'EDIT':
        bm.free()


def _draw_overlay():
    context = bpy.context
    scene = getattr(context, "scene", None)
    # The handler is registered on SpaceView3D/WINDOW; draw callbacks may expose
    # restricted context data while scripts are reloaded. Only access scene
    # collections once Blender exposes a fully usable scene again.
    if (scene is None or not hasattr(scene, "objects")
            or not hasattr(scene, "model_checker_state")
            or context.region_data is None):
        return
    state = scene.model_checker_state
    scene_key = scene.as_pointer()
    _draw_surface_checks(context, scene, state)
    if not state.overlay_active or not state.uv_show_boundaries:
        _DRAW_CACHE.pop(scene_key, None)
        return
    objects = tuple(
        obj for obj in scene.objects
        if obj.type == 'MESH' and obj.visible_get(view_layer=context.view_layer)
    )
    signature = _overlay_signature(context.mode, objects, state)
    cached = _DRAW_CACHE.get(scene_key)
    if cached is None or state.overlay_cache_dirty or cached[0] != signature:
        window = context.window
        modal_active = _edit_transform_active(window)
        if modal_active:
            if cached is None:
                return
        else:
            signature = _overlay_signature(context.mode, objects, state)
            cached = _build_overlay_batches(objects, state, signature)
            _DRAW_CACHE[scene_key] = cached
            state.overlay_cache_dirty = False
    _, line_shader, line_batch = cached
    if line_batch is None:
        return
    try:
        gpu.state.depth_test_set('LESS_EQUAL')
        gpu.state.depth_mask_set(False)
        if line_batch is not None:
            gpu.state.blend_set('ALPHA')
            line_shader.bind()
            line_shader.uniform_float("viewportSize", gpu.state.viewport_get()[2:])
            line_shader.uniform_float("lineWidth", state.uv_boundary_width)
            line_shader.uniform_float("color", (*state.uv_boundary_color, 1.0))
            line_batch.draw(line_shader)
    finally:
        gpu.state.depth_mask_set(True)
        gpu.state.depth_test_set('NONE')
        gpu.state.blend_set('NONE')


def _draw_check_feedback():
    global _FEEDBACK_SHADER
    context = bpy.context
    scene = context.scene
    region = context.region
    if scene is None or region is None or not hasattr(scene, "model_checker_state"):
        return
    state = scene.model_checker_state
    message = state.check_feedback_message
    if not message or time.monotonic() >= state.check_feedback_until:
        return

    font_id = 0
    blf.size(font_id, 14)
    text_width, text_height = blf.dimensions(font_id, message)
    padding_x = 14
    padding_y = 10
    margin = 18
    max_width = max(80, region.width - margin * 2)
    box_width = min(text_width + padding_x * 2, max_width)
    box_height = max(36, text_height + padding_y * 2)
    x = max(margin, (region.width - box_width) * 0.5)
    y = margin * 2 + 4
    vertices = (
        (x, y),
        (x + box_width, y),
        (x, y + box_height),
        (x + box_width, y + box_height),
    )
    indices = ((0, 1, 2), (2, 1, 3))
    shader = _FEEDBACK_SHADER
    if shader is None:
        shader = gpu.shader.from_builtin('UNIFORM_COLOR')
        _FEEDBACK_SHADER = shader
    batch = batch_for_shader(shader, 'TRIS', {"pos": vertices}, indices=indices)
    background = (
        (0.07, 0.25, 0.46, 0.94)
        if state.check_feedback_level == 'INFO'
        else (0.50, 0.25, 0.04, 0.96)
    )
    previous_blend = gpu.state.blend_get()
    try:
        gpu.state.blend_set('ALPHA')
        shader.bind()
        shader.uniform_float("color", background)
        batch.draw(shader)
        blf.position(font_id, x + padding_x, y + padding_y, 0)
        blf.color(font_id, 1.0, 1.0, 1.0, 1.0)
        blf.draw(font_id, message)
    finally:
        gpu.state.blend_set(previous_blend)


def _check_feedback_timer():
    now = time.monotonic()
    visible = False
    for scene in bpy.data.scenes:
        if not hasattr(scene, "model_checker_state"):
            continue
        state = scene.model_checker_state
        if not state.check_feedback_message:
            continue
        if now >= state.check_feedback_until:
            state.check_feedback_message = ""
            state.check_feedback_until = 0.0
            state.check_feedback_level = 'INFO'
        else:
            visible = True

    window_manager = bpy.context.window_manager
    if window_manager is not None:
        for window in window_manager.windows:
            if window.screen is None:
                continue
            for area in window.screen.areas:
                if area.type == 'VIEW_3D':
                    area.tag_redraw()
    return 0.2 if visible else None


def show_check_feedback(context, message, level='INFO'):
    scene = context.scene
    if scene is None or not hasattr(scene, "model_checker_state"):
        return
    state = scene.model_checker_state
    state.check_feedback_message = str(message)
    state.check_feedback_level = level if level in {'INFO', 'WARNING'} else 'INFO'
    state.check_feedback_until = time.monotonic() + _FEEDBACK_DURATION
    if context.screen is not None:
        for area in context.screen.areas:
            if area.type == 'VIEW_3D':
                area.tag_redraw()
    if not bpy.app.timers.is_registered(_check_feedback_timer):
        bpy.app.timers.register(_check_feedback_timer, first_interval=0.2)


def _overlay_signature(mode, objects, state):
    object_signature = []
    for obj in objects:
        active_uv = obj.data.uv_layers.active
        matrix_signature = tuple(value for row in obj.matrix_world for value in row)
        object_signature.append((
            obj.as_pointer(),
            obj.data.as_pointer(),
            active_uv.name if active_uv else None,
            obj.data.uv_layers.active_index,
            matrix_signature,
        ))
    return (
        mode,
        tuple(object_signature),
        state.uv_show_boundaries,
        tuple(state.uv_boundary_color),
    )


def _build_overlay_batches(objects, state, signature):
    boundary_positions = []
    for obj in objects:
        if state.uv_show_boundaries:
            _collect_boundary_edges(obj, boundary_positions)
    line_shader = None
    line_batch = None
    if boundary_positions:
        line_shader = gpu.shader.from_builtin('POLYLINE_UNIFORM_COLOR')
        line_batch = batch_for_shader(line_shader, 'LINES', {"pos": boundary_positions})
    return signature, line_shader, line_batch


@persistent
def _invalidate_overlay_cache(scene, depsgraph):
    if scene is None or not hasattr(scene, "model_checker_state"):
        return
    state = scene.model_checker_state
    if not state.overlay_active:
        return
    changed_meshes = set()
    changed_objects = []
    transformed_objects = {}
    visibility_event = False
    for update in depsgraph.updates:
        updated_id = update.id.original or update.id
        if isinstance(updated_id, (bpy.types.Scene, bpy.types.Collection)):
            visibility_event = True
        elif isinstance(updated_id, bpy.types.Mesh):
            if update.is_updated_geometry and updated_id.users:
                changed_meshes.add(updated_id)
        elif isinstance(updated_id, bpy.types.Object) and updated_id.type == 'MESH':
            if update.is_updated_geometry:
                changed_meshes.add(updated_id.data)
                if state.uv_show_checker:
                    changed_objects.append(updated_id)
            if update.is_updated_transform:
                transformed_objects.setdefault(updated_id.data, []).append(updated_id)
    if not changed_meshes and not transformed_objects and not visibility_event:
        return

    surface = _DRAW_CACHE.get((scene.as_pointer(), 'surface'))
    if surface is not None and (changed_meshes or visibility_event):
        changed_ids = {mesh.session_uid for mesh in changed_meshes}
        batches = surface['batches']
        scene_ids = {obj.session_uid for obj in scene.objects} if visibility_event else None
        for key, entry in tuple(batches.items()):
            if scene_ids is not None and key not in scene_ids:
                del batches[key]
            elif entry[0][0] in changed_ids and not entry[3]:
                batches[key] = entry[0], entry[1], entry[2], True
    if state.refresh_in_progress:
        return
    state.overlay_cache_dirty = True
    from . import diagnostic
    if (state.uv_show_checker and not state.uv_display_full_refresh
            and bpy.context.scene == scene and bpy.context.view_layer is not None):
        from . import checker_texture
        candidates = (diagnostic.visible_meshes(scene, bpy.context.view_layer)
                      if visibility_event else changed_objects)
        if any(checker_texture.needs_preview(obj) for obj in candidates):
            diagnostic.mark_full_refresh(state)
            diagnostic.start_refresh_timer()
    if not (state.uv_show_stretch or state.uv_show_orientation):
        return

    addon = bpy.context.preferences.addons.get(__package__.split('.')[0])
    native_display = addon is not None and addon.preferences.uv_display_mode == 'MATERIAL'
    needs_refresh = False
    if visibility_event and not state.uv_display_full_refresh and bpy.context.scene == scene:
        for obj in diagnostic.visible_meshes(scene, bpy.context.view_layer):
            if obj.data.uv_layers.active is None or obj.data in changed_meshes:
                continue
            if native_display:
                entry = diagnostic._find_mesh_state(state, obj.data)
                preview_missing = entry is None or not entry.native_signature
            else:
                preview_missing = not diagnostic.mesh_has_diagnostic(obj.data)
            if preview_missing:
                needs_refresh = diagnostic.mark_mesh_dirty(state, obj.data, force=True) or needs_refresh

    for mesh in changed_meshes:
        needs_refresh = diagnostic.mark_mesh_dirty(
            state,
            mesh,
            # Native input comparison is deferred to its refresh timer, so
            # depsgraph notifications during an edit remain inexpensive.
            force=native_display,
            transform_only=False,
        ) or needs_refresh
    for mesh, objects in transformed_objects.items():
        if mesh in changed_meshes or not state.uv_show_stretch:
            # Orientation and checker output do not depend on object transforms.
            continue
        requires_refresh = any(
            diagnostic.transform_requires_stretch_refresh(
                mesh,
                tuple(value for row in obj.matrix_world for value in row),
                state.uv_show_stretch,
            )
            for obj in objects
        )
        if not requires_refresh:
            continue
        needs_refresh = diagnostic.mark_mesh_dirty(
            state,
            mesh,
            force=True,
            transform_only=True,
        ) or needs_refresh
        state.uv_display_defer_until = time.monotonic() + 0.15
    if needs_refresh:
        if bpy.context.mode == 'EDIT_MESH':
            state.uv_display_defer_until = time.monotonic() + 0.6
        diagnostic.start_refresh_timer()


@persistent
def _clear_overlay_cache(_dummy):
    _DRAW_CACHE.clear()


def register_draw_handler():
    global _DRAW_HANDLE, _FEEDBACK_DRAW_HANDLE
    if _invalidate_overlay_cache not in bpy.app.handlers.depsgraph_update_post:
        bpy.app.handlers.depsgraph_update_post.append(_invalidate_overlay_cache)
    if _clear_overlay_cache not in bpy.app.handlers.load_pre:
        bpy.app.handlers.load_pre.append(_clear_overlay_cache)
    if _DRAW_HANDLE is None:
        _DRAW_HANDLE = bpy.types.SpaceView3D.draw_handler_add(_draw_overlay, (), 'WINDOW', 'POST_VIEW')
    if _FEEDBACK_DRAW_HANDLE is None:
        _FEEDBACK_DRAW_HANDLE = bpy.types.SpaceView3D.draw_handler_add(
            _draw_check_feedback, (), 'WINDOW', 'POST_PIXEL',
        )


def unregister_draw_handler():
    global _DRAW_HANDLE, _FEEDBACK_DRAW_HANDLE, _FEEDBACK_SHADER
    if _invalidate_overlay_cache in bpy.app.handlers.depsgraph_update_post:
        bpy.app.handlers.depsgraph_update_post.remove(_invalidate_overlay_cache)
    if _clear_overlay_cache in bpy.app.handlers.load_pre:
        bpy.app.handlers.load_pre.remove(_clear_overlay_cache)
    _DRAW_CACHE.clear()
    if bpy.app.timers.is_registered(_check_feedback_timer):
        bpy.app.timers.unregister(_check_feedback_timer)
    for scene in bpy.data.scenes:
        if hasattr(scene, "model_checker_state"):
            state = scene.model_checker_state
            state.check_feedback_message = ""
            state.check_feedback_until = 0.0
            state.check_feedback_level = 'INFO'
    if _DRAW_HANDLE is not None:
        bpy.types.SpaceView3D.draw_handler_remove(_DRAW_HANDLE, 'WINDOW')
        _DRAW_HANDLE = None
    if _FEEDBACK_DRAW_HANDLE is not None:
        bpy.types.SpaceView3D.draw_handler_remove(_FEEDBACK_DRAW_HANDLE, 'WINDOW')
        _FEEDBACK_DRAW_HANDLE = None
    _FEEDBACK_SHADER = None
