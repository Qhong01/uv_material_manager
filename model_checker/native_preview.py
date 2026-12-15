"""UV metrics for the material-mode viewport overlay."""

import time
from array import array
from types import SimpleNamespace

import bmesh
import bpy
import numpy as np

from . import diagnostic

PREFIX = '.UVMM Material Preview'
STRETCH = PREFIX + ' Stretch'
FLIPPED = PREFIX + ' Flipped'
_DELTA_ARRAYS = ('uv', 'position', 'corner_vertex', 'face_size', 'stretch', 'flipped')
_DELTA_CACHE = {}


def clear_runtime_caches():
    _DELTA_CACHE.clear()


def modifier_for(obj):
    return next((m for m in obj.modifiers if m.type == 'NODES'
                 and m.node_group is not None
                 and m.node_group.get('uvmm_native_preview', False)), None)


def remove_preview(obj):
    for modifier in tuple(obj.modifiers):
        if (modifier.type == 'NODES' and modifier.node_group is not None
                and modifier.node_group.get('uvmm_native_preview', False)):
            # Keep orphan IDs alive for Blender's undo memfiles.
            obj.modifiers.remove(modifier)


def remove_all():
    for obj in bpy.data.objects:
        if obj.type == 'MESH':
            remove_preview(obj)


def suspend_for_save():
    cancel_edit_publish()
    clear_runtime_caches()
    remove_all()
    # Orphan groups still hold user references to materials. Release those
    # references without freeing IDs that Blender's undo history may retain.
    for group in bpy.data.node_groups:
        if group.get('uvmm_native_preview', False) and group.users == 0:
            group['uvmm_binding'] = ''
            for node in group.nodes:
                if node.type == 'SET_MATERIAL':
                    node.inputs['Material'].default_value = None
    for mesh in bpy.data.meshes:
        if mesh.get('uvmm_native_delta', False):
            for name in _DELTA_ARRAYS:
                if name in mesh:
                    del mesh[name]
        for name in (STRETCH, FLIPPED):
            if mesh.is_editmode:
                bm = bmesh.from_edit_mesh(mesh)
                if not getattr(bm, 'is_valid', True):
                    continue
                layers = bm.verts.layers.float if name == STRETCH else bm.loops.layers.float
                layer = layers.get(name)
                if layer is not None:
                    layers.remove(layer)
                    bmesh.update_edit_mesh(mesh, loop_triangles=False, destructive=True)
            else:
                attr = mesh.attributes.get(name)
                if attr is not None:
                    mesh.attributes.remove(attr)
    for scene in bpy.data.scenes:
        if hasattr(scene, 'model_checker_state'):
            scene.model_checker_state.uv_native_scratch = ''
            scene.model_checker_state.uv_native_delta_key = ''
            for item in scene.model_checker_state.uv_mesh_states:
                item.native_signature = ''


def _mesh_snapshot(mesh, destination=None):
    """Use Blender's bulk BMesh export instead of Python triangle traversal."""
    if not mesh.is_editmode:
        return mesh
    state = bpy.context.scene.model_checker_state
    snapshot = destination
    if snapshot is None:
        snapshot = bpy.data.meshes.get(state.uv_native_scratch)
        if snapshot is None or not snapshot.get('uvmm_native_scratch', False) or snapshot.users:
            snapshot = next((mesh for mesh in bpy.data.meshes
                             if mesh.get('uvmm_native_scratch', False) and not mesh.users), None)
            if snapshot is None:
                snapshot = bpy.data.meshes.new(PREFIX + ' Scratch')
                snapshot['uvmm_native_scratch'] = True
            state.uv_native_scratch = snapshot.name
    bm = bmesh.from_edit_mesh(mesh)
    if not getattr(bm, 'is_valid', True):
        return snapshot
    bm.verts.ensure_lookup_table()
    bm.edges.ensure_lookup_table()
    bm.faces.ensure_lookup_table()
    bm.verts.index_update()
    bm.faces.index_update()
    bm.to_mesh(snapshot)
    active_uv = mesh.uv_layers.active
    if active_uv is not None:
        snapshot.uv_layers.active = snapshot.uv_layers.get(active_uv.name)
    return snapshot


def source_signature(mesh):
    return diagnostic.mesh_source_signature(_mesh_snapshot(mesh))


def _bulk(collection, property_name, size, dtype):
    values = np.empty(size, dtype=dtype)
    collection.foreach_get(property_name, values.ravel())
    return values


def _delta_inputs(mesh):
    if mesh.uv_layers.active is None or not len(mesh.polygons):
        return None
    uv = mesh.uv_layers.active.uv
    if len(uv) != len(mesh.loops):
        return None
    position = mesh.attributes.get('position')
    coords = _bulk(
        position.data if position is not None else mesh.vertices,
        'vector' if position is not None else 'co',
        (len(mesh.vertices), 3), np.float32,
    )
    return (
        _bulk(uv, 'vector', (len(uv), 2), np.float32),
        coords,
        diagnostic._corner_vertices(mesh),
        _bulk(mesh.polygons, 'loop_total', len(mesh.polygons), np.int32),
    )


def _delta_snapshot(state):
    snapshot = bpy.data.meshes.get(state.uv_native_delta_scratch)
    if snapshot is not None and snapshot.get('uvmm_native_delta', False) and not snapshot.users:
        return snapshot
    state.uv_native_delta_key = ''
    # An unlinked scratch mesh may survive undo or scene removal. Reuse it
    # when it is not owned by another current scene.
    owned = {scene.model_checker_state.uv_native_delta_scratch
             for scene in bpy.data.scenes if hasattr(scene, 'model_checker_state')}
    snapshot = next((mesh for mesh in bpy.data.meshes if not mesh.users
                     and mesh.get('uvmm_native_delta', False) and mesh.name not in owned), None)
    if snapshot is None:
        snapshot = bpy.data.meshes.new(PREFIX + ' Delta Scratch')
        snapshot['uvmm_native_delta'] = True
    state.uv_native_delta_scratch = snapshot.name
    return snapshot


def _varying_face_offsets(before, after, starts, corners=None):
    varying = np.zeros(len(starts), dtype=bool)
    for axis in range(before.shape[1]):
        if np.array_equal(before[:, axis], after[:, axis]):
            continue
        offsets = np.subtract(after[:, axis], before[:, axis], dtype=np.float64)
        if corners is not None:
            offsets = offsets[corners]
        varying |= np.minimum.reduceat(offsets, starts) != np.maximum.reduceat(offsets, starts)
    return varying


def _face_match_keys(coords, corners, totals, starts, use_vertex_indices):
    # These keys only find candidates. Exact ordered corner data verifies
    # every match, including when a topology edit renumbers the vertices.
    if use_vertex_indices:
        points = corners.astype(np.uint64)
    else:
        bits = coords.view(np.uint32)
        vertex_keys = (bits[:, 0].astype(np.uint64) * 0x9E3779B185EBCA87
                       ^ bits[:, 1].astype(np.uint64) * 0xC2B2AE3D27D4EB4F
                       ^ bits[:, 2].astype(np.uint64) * 0x165667B19E3779F9)
        points = vertex_keys[corners]
    return (points[starts]
            ^ points[starts + 1] * 0x9E3779B185EBCA87
            ^ points[starts + totals - 1] * 0xC2B2AE3D27D4EB4F
            ^ totals.astype(np.uint64) * 0x165667B19E3779F9)


def _match_topology_faces(previous, current):
    old_uv, old_coords, old_corners, old_totals = previous
    uv, coords, corners, totals = current
    starts = np.cumsum(totals) - totals
    old_starts = np.cumsum(old_totals) - old_totals
    same_points = np.array_equal(old_coords, coords)
    old_keys = _face_match_keys(old_coords, old_corners, old_totals, old_starts, same_points)
    keys = _face_match_keys(coords, corners, totals, starts, same_points)
    order = np.argsort(old_keys)
    indices = np.searchsorted(old_keys[order], keys)
    matched = order[np.minimum(indices, len(order) - 1)]
    valid = (keys == old_keys[matched]) & (totals == old_totals[matched])
    if np.count_nonzero(~valid) >= _partial_face_limit(totals):
        return None

    # Check the entire loop sequence. Unmatched corners are ignored after
    # reduction, so give them a valid address even if the mesh grew.
    offsets = np.repeat(np.where(valid, old_starts[matched] - starts, 0), totals)
    old_loops = np.minimum(np.arange(len(corners)) + offsets, len(old_corners) - 1)
    old_points = old_corners[old_loops]
    changed = (old_uv[old_loops, 0] != uv[:, 0]) | (old_uv[old_loops, 1] != uv[:, 1])
    if same_points:
        changed |= old_points != corners
    else:
        for axis in range(coords.shape[1]):
            changed |= old_coords[old_points, axis] != coords[corners, axis]
    valid &= ~np.logical_or.reduceat(changed, starts)
    return np.where(valid, matched, -1)


def _partial_face_limit(totals):
    return max(1, min(4096, len(totals) // 4))


def _partial_face_metrics(obj, snapshot, prefs, previous, current, stretch, flipped):
    uv, coords, corner_vertices, totals = current
    if any(not np.array_equal(old, new) for old, new in zip(previous[2:], current[2:])):
        return None
    old_uv, old_coords = previous[:2]
    if old_coords.shape != coords.shape:
        return None
    changed = (old_uv[:, 0] != uv[:, 0]) | (old_uv[:, 1] != uv[:, 1])
    moved = ((old_coords[:, 0] != coords[:, 0])
             | (old_coords[:, 1] != coords[:, 1])
             | (old_coords[:, 2] != coords[:, 2]))
    if np.any(moved):
        moved_corners = moved[corner_vertices]
        if np.count_nonzero(moved) > 4096:
            starts = np.cumsum(totals) - totals
            deformed = _varying_face_offsets(old_coords, coords, starts, corner_vertices)
            # An n-gon's projected tessellation can change with floating
            # point rounding even when every corner translates together.
            deformed |= (totals > 4) & np.logical_or.reduceat(moved_corners, starts)
            changed |= np.repeat(deformed, totals)
        else:
            changed |= moved_corners
    loops = np.flatnonzero(changed)
    if not len(loops):
        return np.empty(0, dtype=np.intp)
    loop_ends = np.cumsum(totals)
    if len(loops) > 16384:
        # A common UV offset within a face leaves all of its UV edge
        # vectors intact. Require exact equality after widening the stored
        # float UVs, so rounded or non-uniform moves still get recalculated.
        loop_starts = loop_ends - totals
        uv_changed = _varying_face_offsets(old_uv, uv, loop_starts)
        if np.any(moved):
            deformed = _varying_face_offsets(old_coords, coords, loop_starts, corner_vertices)
            deformed |= (totals > 4) & np.logical_or.reduceat(moved_corners, loop_starts)
            uv_changed |= deformed
        faces = np.flatnonzero(uv_changed)
    else:
        faces = np.searchsorted(loop_ends, loops, side='right')
        # Changed corners arrive in ascending order, so their face IDs do too.
        faces = faces[np.concatenate(([True], faces[1:] != faces[:-1]))]
    return _recompute_face_metrics(obj, snapshot, prefs, current, stretch, flipped, faces)


def _recompute_face_metrics(obj, snapshot, prefs, current, stretch, flipped, faces):
    uv, coords, corner_vertices, totals = current
    if not len(faces):
        return faces
    if len(faces) >= _partial_face_limit(totals):
        return None

    # Blender emits loop triangles grouped by polygon in polygon order.
    # Compare each accessed triangle's owner before using this indexing.
    loop_ends = np.cumsum(totals)
    ends = loop_ends - 2 * np.arange(1, len(totals) + 1)
    snapshot.calc_loop_triangles()
    if not len(ends) or len(snapshot.loop_triangles) != ends[-1]:
        return None
    starts = ends - (totals - 2)
    triangle_loops = []
    for face in faces.tolist():
        for index in range(starts[face], ends[face]):
            triangle = snapshot.loop_triangles[index]
            if triangle.polygon_index != face:
                return None
            triangle_loops.append(tuple(triangle.loops))
    if not triangle_loops:
        return None
    triangle_loops = np.asarray(triangle_loops, dtype=np.intp)
    triangle_uvs = uv[triangle_loops].astype(np.float64)
    counts = totals[faces] - 2
    offsets = np.cumsum(counts) - counts
    if prefs.uv_show_stretch:
        matrix = np.asarray(obj.matrix_world, dtype=np.float64)
        triangle_coords = coords[corner_vertices[triangle_loops]].astype(np.float64)
        triangle_coords = triangle_coords @ matrix[:3, :3].T + matrix[:3, 3]
        values, votes = diagnostic._triangle_stretch_array(
            triangle_coords, triangle_uvs, include_flipped=prefs.uv_show_orientation)
        stretch[faces] = np.maximum.reduceat(values, offsets)
    else:
        votes = diagnostic._triangle_flipped_array(triangle_uvs)
    if prefs.uv_show_orientation:
        flipped[faces] = np.add.reduceat(votes.astype(np.int32), offsets) * 2 >= counts
    return faces


def _update_edit_metrics(obj, prefs, state, key, force):
    snapshot = _delta_snapshot(state)
    live = bmesh.from_edit_mesh(obj.data)
    if not getattr(live, 'is_valid', True):
        return
    have_layers = (
        (not prefs.uv_show_stretch or live.verts.layers.float.get(STRETCH) is not None)
        and (not prefs.uv_show_orientation or live.loops.layers.float.get(FLIPPED) is not None)
    )
    previous = None
    stretch = flipped = None
    cached_delta = _DELTA_CACHE.get(key)
    if not force and have_layers and state.uv_native_delta_key == key and cached_delta is not None:
        old_uv, old_coords, old_corners, old_totals, old_stretch, old_flipped = cached_delta
        previous = (old_uv, old_coords, old_corners, old_totals)
        stretch = old_stretch.copy()
        flipped = old_flipped.copy()
    state.uv_native_delta_key = ''
    _mesh_snapshot(obj.data, snapshot)
    current = _delta_inputs(snapshot)
    if current is None:
        _DELTA_CACHE.pop(key, None)
        return
    faces = None
    topology_changed = False
    if previous is not None:
        topology_changed = (
            previous[1].shape != current[1].shape
            or any(not np.array_equal(old, new) for old, new in zip(previous[2:], current[2:]))
        )
        if topology_changed:
            matched = _match_topology_faces(previous, current)
            if matched is not None:
                changed = np.flatnonzero(matched < 0)
                retained = np.maximum(matched, 0)
                stretch, flipped = stretch[retained], flipped[retained]
                faces = _recompute_face_metrics(
                    obj, snapshot, prefs, current, stretch, flipped, changed)
        else:
            faces = _partial_face_metrics(obj, snapshot, prefs, previous, current, stretch, flipped)
    if faces is None:
        uv = snapshot.uv_layers.active
        proxy = SimpleNamespace(data=snapshot, matrix_world=obj.matrix_world)
        stretch, flipped = diagnostic._object_face_stats(
            proxy, uv, prefs, stats_dirty=True, write_cache=False)
    if faces is None or len(faces) or topology_changed:
        values = (stretch, flipped)
        _write_metrics(
            obj, prefs, True, snapshot, metrics=values, changed_faces=faces,
            topology_inputs=current if topology_changed and faces is not None else None)
        # Keep the delta base in Python memory instead of stuffing megabyte
        # IDProperty blobs into Blender's undo memfile snapshots.
        _DELTA_CACHE[key] = (
            current[0].copy(),
            current[1].copy(),
            current[2].copy(),
            current[3].copy(),
            stretch.astype(np.float32, copy=True),
            flipped.astype(bool, copy=True),
        )
    state.uv_native_delta_key = key


def _point_stretch(mesh, stretch, topology_inputs=None):
    if topology_inputs is None:
        vertices = diagnostic._corner_vertices(mesh)
        totals = np.empty(len(mesh.polygons), dtype=np.int32)
        mesh.polygons.foreach_get('loop_total', totals)
    else:
        vertices, totals = topology_inputs[2:]
    sums = np.bincount(vertices, weights=np.repeat(stretch, totals), minlength=len(mesh.vertices))
    counts = np.bincount(vertices, minlength=len(mesh.vertices))
    return np.divide(sums, counts, out=sums, where=counts > 0).astype(np.float32)


def _publish_edit_metrics():
    from . import overlay
    if getattr(overlay, '_SUSPENDED', False):
        return None
    context = bpy.context
    scene = context.scene
    if scene is None or context.view_layer is None:
        return None
    if diagnostic._edit_transform_active(context.window):
        return 0.02
    state = scene.model_checker_state
    pending = set()
    for current_scene in bpy.data.scenes:
        for entry in current_scene.model_checker_state.uv_mesh_states:
            if entry.native_pending_publish:
                entry.native_pending_publish = False
                pending.add(entry.mesh_uid)
    if pending:
        # A user edit can land between calculation and publish. Deliver any
        # pending user notifications before suppressing our own.
        context.view_layer.update()
        # Flush the diagnostic-only update after the calculation has yielded.
        # Consuming its notification here prevents scheduling that work again.
        state.refresh_in_progress = True
        try:
            for mesh in bpy.data.meshes:
                if mesh.is_editmode and str(mesh.session_uid) in pending:
                    bmesh.update_edit_mesh(mesh, loop_triangles=False, destructive=False)
            context.view_layer.update()
        finally:
            state.refresh_in_progress = False
    return None


def cancel_edit_publish():
    if bpy.app.timers.is_registered(_publish_edit_metrics):
        bpy.app.timers.unregister(_publish_edit_metrics)
    for scene in bpy.data.scenes:
        if hasattr(scene, 'model_checker_state'):
            for entry in scene.model_checker_state.uv_mesh_states:
                entry.native_pending_publish = False


def _write_metrics(obj, prefs, dirty, source_mesh=None, *, metrics=None,
                   changed_faces=None, topology_inputs=None):
    mesh = obj.data
    if obj.mode == 'EDIT':
        bm = bmesh.from_edit_mesh(mesh)
        if not getattr(bm, 'is_valid', True):
            return
        display_changed = False
        layers_added = False
        stretch_layer = None
        flipped_layer = None
        # Allocate any missing BMesh CustomData layers BEFORE capturing BMFace /
        # BMVert wrappers or building lookup tables, because layers.new()
        # reallocates element CustomData pools.
        if prefs.uv_show_stretch:
            stretch_layer = bm.verts.layers.float.get(STRETCH)
            if stretch_layer is None:
                stretch_layer = bm.verts.layers.float.new(STRETCH)
                display_changed = True
                layers_added = True
        if prefs.uv_show_orientation:
            flipped_layer = bm.loops.layers.float.get(FLIPPED)
            if flipped_layer is None:
                flipped_layer = bm.loops.layers.float.new(FLIPPED)
                display_changed = True
                layers_added = True
        bm.verts.ensure_lookup_table()
        bm.edges.ensure_lookup_table()
        bm.faces.ensure_lookup_table()
        bm.verts.index_update()
        bm.faces.index_update()
        snapshot = source_mesh if source_mesh is not None else _mesh_snapshot(mesh)
        if len(bm.verts) != len(snapshot.vertices) or len(bm.faces) != len(snapshot.polygons):
            return
        if metrics is None:
            proxy = SimpleNamespace(data=snapshot, matrix_world=obj.matrix_world)
            stretch, flipped = diagnostic._object_face_stats(
                proxy, snapshot.uv_layers.active, prefs, stats_dirty=True, write_cache=False)
        else:
            stretch, flipped = metrics
        changed = None if changed_faces is None else [
            bm.faces[index] for index in changed_faces.tolist() if 0 <= index < len(bm.faces)
        ]
        # The object's cached face statistics predate this edit. Its native
        # attributes are current, but a later object-mode style change must
        # not reuse the stale statistics left on the source mesh.
        if mesh.get(diagnostic._STATS_FLAGS_KEY, 0):
            mesh[diagnostic._STATS_FLAGS_KEY] = 0
        if prefs.uv_show_stretch and stretch_layer is not None:
            if topology_inputs is not None:
                values = _point_stretch(snapshot, stretch, topology_inputs)
                attr = snapshot.attributes.get(STRETCH)
                if attr is not None and len(attr.data) == len(values):
                    prior = _bulk(attr.data, 'value', len(values), np.float32)
                    point_indices = np.flatnonzero(np.abs(values - prior) >= 1e-7)
                    point_values = ((bm.verts[index], values[index]) for index in point_indices.tolist())
                else:
                    point_values = zip(bm.verts, values)
            elif changed is None:
                point_values = zip(bm.verts, _point_stretch(snapshot, stretch))
            else:
                affected = {vert for face in changed for vert in face.verts if vert.link_faces}
                point_values = (
                    (vert, np.float32(sum(float(stretch[face.index]) for face in vert.link_faces)
                                      / len(vert.link_faces)))
                    for vert in affected
                )
            for vert, value in point_values:
                value = float(value)
                if vert[stretch_layer] != value:
                    vert[stretch_layer] = value
                    display_changed = True
        if prefs.uv_show_orientation and flipped_layer is not None:
            orientation_faces = bm.faces if changed is None else changed
            if topology_inputs is not None:
                attr = snapshot.attributes.get(FLIPPED)
                totals = topology_inputs[3]
                expected = np.repeat(flipped, totals)
                if attr is not None and len(attr.data) == len(expected):
                    prior = _bulk(attr.data, 'value', len(expected), np.float32)
                    differing = np.logical_or.reduceat(prior != expected, np.cumsum(totals) - totals)
                    orientation_faces = (bm.faces[index] for index in np.flatnonzero(differing).tolist())
                else:
                    orientation_faces = bm.faces
            for face in orientation_faces:
                value = float(flipped[face.index])
                for loop in face.loops:
                    if loop[flipped_layer] != value:
                        loop[flipped_layer] = value
                        display_changed = True
        if not display_changed:
            return
        if layers_added:
            # Adding a CustomData layer reallocates every BMVert/BMLoop block;
            # notify Blender immediately with destructive=True so draw/UV caches
            # never read stale CustomData offsets.
            bmesh.update_edit_mesh(mesh, loop_triangles=False, destructive=True)
        else:
            state = bpy.context.scene.model_checker_state
            entry = diagnostic._find_mesh_state(state, mesh)
            if state.refresh_in_progress and entry is not None:
                entry.native_pending_publish = True
                if not bpy.app.timers.is_registered(_publish_edit_metrics):
                    bpy.app.timers.register(_publish_edit_metrics, first_interval=0.02)
            else:
                bmesh.update_edit_mesh(mesh, loop_triangles=False, destructive=False)
    else:
        stretch, flipped = diagnostic._object_face_stats(
            obj, mesh.uv_layers.active, prefs, stats_dirty=dirty)
        if prefs.uv_show_stretch:
            values = _point_stretch(mesh, stretch)
            attr = mesh.attributes.get(STRETCH) or mesh.attributes.new(STRETCH, 'FLOAT', 'POINT')
            attr.data.foreach_set('value', values.astype(np.float32))
        if prefs.uv_show_orientation:
            totals = np.empty(len(mesh.polygons), dtype=np.int32)
            mesh.polygons.foreach_get('loop_total', totals)
            attr = mesh.attributes.get(FLIPPED) or mesh.attributes.new(FLIPPED, 'FLOAT', 'CORNER')
            attr.data.foreach_set('value', np.repeat(flipped, totals).astype(np.float32))
    mesh[diagnostic._COLOR_WRITE_TIME_KEY] = time.monotonic()
    mesh[diagnostic._COLOR_ECHO_TOKEN_KEY] = str(time.monotonic_ns())
    mesh[diagnostic._DISPLAY_MATRIX_KEY] = tuple(v for row in obj.matrix_world for v in row)


def ensure_preview(obj, prefs, dirty=False):
    state = bpy.context.scene.model_checker_state
    mesh = obj.data
    entry = diagnostic._find_mesh_state(state, mesh)
    if entry is None:
        entry = state.uv_mesh_states.add()
        entry.mesh_uid = str(mesh.session_uid)
    signature = repr((mesh.uv_layers.active.name, prefs.uv_show_stretch,
                      prefs.uv_show_orientation, tuple(v for row in obj.matrix_world for v in row)))
    changed_style_or_transform = entry.native_signature != signature
    needs_metrics = prefs.uv_show_stretch or prefs.uv_show_orientation
    if needs_metrics and (dirty or changed_style_or_transform or entry.native_force_refresh):
        if obj.mode == 'EDIT':
            key = repr((obj.session_uid, mesh.session_uid, signature))
            _update_edit_metrics(obj, prefs, state, key,
                                 changed_style_or_transform or entry.native_force_refresh)
            entry.native_source_signature = ''
        else:
            source = diagnostic.mesh_source_signature(mesh, include_positions=prefs.uv_show_stretch)
            changed_inputs = source != entry.native_source_signature
            if changed_inputs or changed_style_or_transform or entry.native_force_refresh:
                _write_metrics(obj, prefs, changed_inputs or entry.native_force_refresh, mesh)
            entry.native_source_signature = source
            state.uv_native_delta_key = ''
        entry.native_signature = signature
        entry.native_force_refresh = False
    elif not needs_metrics:
        # The surface overlay samples the active UV map directly for checker only.
        entry.native_source_signature = ''
        state.uv_native_delta_key = ''
        entry.native_signature = signature
        entry.native_force_refresh = False
    return True


def prepare_display(context, prefs):
    """Detach preview modifiers left behind by an older plug-in version."""
    for obj in tuple(context.scene.objects):
        if obj.type == 'MESH':
            diagnostic._remove_legacy_preview(obj)
            remove_preview(obj)
