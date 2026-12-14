"""Selection-aware Smart Edge actions for Edit Mode meshes."""

import json

import bpy
import bmesh
from bpy.props import PointerProperty, StringProperty
from bpy.types import Menu, Operator, PropertyGroup


def _is_closed_edge_loop(edges):
    if len(edges) < 3:
        return False

    edge_set = set(edges)
    linked = {}
    for edge in edge_set:
        for vert in edge.verts:
            linked.setdefault(vert, set()).add(edge)
    if any(len(vertex_edges) != 2 for vertex_edges in linked.values()):
        return False

    visited = set()
    stack = [next(iter(edge_set))]
    while stack:
        edge = stack.pop()
        if edge in visited:
            continue
        visited.add(edge)
        for vert in edge.verts:
            stack.extend(linked[vert] - visited)
    return visited == edge_set


def _region_boundary(faces):
    return {
        edge for face in faces for edge in face.edges
        if len(edge.link_faces) == 1 or any(neighbor not in faces for neighbor in edge.link_faces)
    }


def _enclosed_faces(edges):
    ring = set(edges)
    if any(not edge.is_manifold and not edge.is_boundary for edge in ring):
        return set()
    candidates = []
    visited = set()
    for edge in ring:
        for seed in edge.link_faces:
            if seed.hide or seed in visited:
                continue
            region = {seed}
            pending = [seed]
            while pending:
                face = pending.pop()
                for neighbor_edge in face.edges:
                    if neighbor_edge in ring:
                        continue
                    for neighbor in neighbor_edge.link_faces:
                        if not neighbor.hide and neighbor not in region:
                            region.add(neighbor)
                            pending.append(neighbor)
            visited.update(region)
            if _region_boundary(region) == ring and all(
                sum(face in region for face in edge.link_faces) == 1 for edge in ring
            ):
                candidates.append(region)
    return min(candidates, key=lambda region: (len(region), min(f.index for f in region)),
               default=set())


def _select_components(context, bm, mode, components):
    context.tool_settings.mesh_select_mode = tuple(mode == kind for kind in ('VERT', 'EDGE', 'FACE'))
    bm.select_history.clear()
    for sequence in (bm.faces, bm.edges, bm.verts):
        for element in sequence:
            if element.select:
                element.select_set(False)
    for element in components:
        element.select_set(True)
    bm.select_flush_mode()
    bmesh.update_edit_mesh(context.edit_object.data, loop_triangles=False, destructive=False)


class UM_PG_SmartEdgeSelection(PropertyGroup):
    region: StringProperty(options={'HIDDEN', 'SKIP_SAVE'})


def _is_face_diagonal(edge):
    return edge.is_manifold and all(not face.hide for face in edge.link_faces)


def _connect_selected_vertex_path(bm, selected_verts):
    if len(selected_verts) == 2:
        path = selected_verts
    else:
        selected = set(selected_verts)
        path = [vert for vert in bm.select_history if vert in selected]
        if len(path) != len(selected):
            return [], "请按连接顺序逐个点选顶点，框选没有逐点顺序"

    pairs = list(zip(path, path[1:]))
    bm.verts.index_update()
    staged_bm = bm.copy()
    try:
        staged_bm.verts.ensure_lookup_table()
        staged_pairs = [
            (staged_bm.verts[source.index], staged_bm.verts[target.index])
            for source, target in pairs
        ]
        for source, target in staged_pairs:
            if staged_bm.edges.get((source, target)):
                continue
            result = bmesh.ops.connect_vert_pair(staged_bm, verts=[source, target])
            if not result.get("edges"):
                return [], "路径中有两点无法沿网格面连接"
    except (RuntimeError, ValueError):
        return [], "路径中有两点无法沿网格面连接"
    finally:
        staged_bm.free()

    new_edges = []
    for source, target in pairs:
        if bm.edges.get((source, target)):
            continue
        result = bmesh.ops.connect_vert_pair(bm, verts=[source, target])
        new_edges.extend(edge for edge in result.get("edges", ()) if edge.is_valid)
    return new_edges, None


class MESH_OT_uvmm_smart_edge(Operator):
    bl_idname = "mesh.uvmm_smart_edge"
    bl_label = "智能边"
    bl_description = (
        "按当前选择连接顶点、切换对角边或切换环内区域；"
        "未选择或只选一个顶点时启动 Blender 原生切割"
    )
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return (
            context.mode == 'EDIT_MESH'
            and context.edit_object is not None
            and context.edit_object.type == 'MESH'
        )

    def _start_native_knife(self):
        result = bpy.ops.mesh.knife_tool('INVOKE_DEFAULT')
        return {'FINISHED'} if 'RUNNING_MODAL' in result else result

    def _run_action(self, context):
        obj = context.edit_object
        bm = bmesh.from_edit_mesh(obj.data)
        bm.verts.ensure_lookup_table()
        bm.edges.ensure_lookup_table()
        bm.faces.ensure_lookup_table()

        selected_verts = [vert for vert in bm.verts if vert.select and not vert.hide]
        selected_edges = [edge for edge in bm.edges if edge.select and not edge.hide]
        selected_faces = [face for face in bm.faces if face.select and not face.hide]
        vert_mode, edge_mode, face_mode = context.tool_settings.mesh_select_mode

        if not selected_edges and not selected_faces and len(selected_verts) <= 1:
            return self._start_native_knife()

        state = context.scene.um_smart_edge_selection
        vertex_only = vert_mode and not edge_mode and not face_mode
        edge_only = edge_mode and not vert_mode and not face_mode
        if face_mode and selected_faces:
            bm.faces.index_update()
            if state.region:
                mesh_name, face_indices, origin = json.loads(state.region)
                if (mesh_name == obj.data.name_full
                        and face_indices == sorted(face.index for face in selected_faces)):
                    boundary = _region_boundary(set(selected_faces))
                    if _is_closed_edge_loop(boundary):
                        components = ({vert for edge in boundary for vert in edge.verts}
                                      if origin == 'VERT' else boundary)
                        _select_components(context, bm, origin, components)
                        state.region = ""
                        return {'FINISHED'}
            state.region = ""
            return bpy.ops.mesh.region_to_loop()

        if vertex_only or edge_only:
            ring = selected_edges
            if vertex_only:
                vertices = set(selected_verts)
                ring = {edge for vert in vertices for edge in vert.link_edges
                        if not edge.hide and all(v in vertices for v in edge.verts)}
                if not _is_closed_edge_loop(ring) and selected_faces:
                    # Thin patches can have internal edges joining boundary vertices.
                    # Their selected faces distinguish those edges from the perimeter.
                    ring = _region_boundary(set(selected_faces))
                if {vert for edge in ring for vert in edge.verts} != vertices:
                    ring = ()
            if _is_closed_edge_loop(ring):
                bm.faces.index_update()
                region = _enclosed_faces(ring)
                if not region:
                    self.report({'INFO'}, "此闭环无法围出独立的面区域")
                    return {'CANCELLED'}
                _select_components(context, bm, 'FACE', region)
                state.region = json.dumps((obj.data.name_full, sorted(face.index for face in region),
                                           'VERT' if vertex_only else 'EDGE'))
                return {'FINISHED'}

        state.region = ""
        if vert_mode and not edge_mode and not face_mode:
            new_edges, error = _connect_selected_vertex_path(bm, selected_verts)
            if error:
                self.report({'WARNING'}, error)
                return {'CANCELLED'}
            if not new_edges:
                self.report({'INFO'}, "所选路径上的顶点已经连接")
                return {'CANCELLED'}
            for edge in new_edges:
                edge.select_set(True)
            bm.normal_update()
            bmesh.update_edit_mesh(obj.data, loop_triangles=True, destructive=True)
            return {'FINISHED'}

        # An edge loop converted to a region has selected faces; convert that
        # region back to its boundary loop on the next invocation.
        if edge_mode and not face_mode:
            if selected_edges and all(_is_face_diagonal(edge) for edge in selected_edges):
                result = bmesh.ops.rotate_edges(bm, edges=selected_edges, use_ccw=True)
                rotated_edges = result.get('edges', ())
                if not rotated_edges:
                    self.report({'WARNING'}, "当前拓扑无法切换所选对角边")
                    return {'CANCELLED'}
                bm.select_history.clear()
                for vert in selected_verts:
                    vert.select_set(False)
                for edge in rotated_edges:
                    edge.select_set(True)
                    bm.select_history.add(edge)
                bm.select_flush_mode()
                bm.normal_update()
                bmesh.update_edit_mesh(obj.data, loop_triangles=True, destructive=True)
                return {'FINISHED'}

            if selected_faces:
                return bpy.ops.mesh.region_to_loop()

        self.report(
            {'INFO'},
            "请在顶点模式选择多个顶点，或在边模式选择相邻面之间的内部边/闭合边环",
        )
        return {'CANCELLED'}

    def invoke(self, context, event):
        return self._run_action(context)

    def execute(self, context):
        return self._run_action(context)


class MESH_OT_uvmm_smart_edge_shortcut(Operator):
    bl_idname = "mesh.uvmm_smart_edge_shortcut"
    bl_label = "智能边快捷键分发"
    bl_options = {'REGISTER', 'UNDO', 'INTERNAL'}

    @classmethod
    def poll(cls, context):
        return context.mode == 'EDIT_MESH' and context.edit_object is not None

    def execute(self, context):
        # Preserve the current component mode so Smart Edge can distinguish
        # vertex, diagonal-edge, and closed-loop selections.
        result = bpy.ops.mesh.uvmm_smart_edge('INVOKE_DEFAULT')
        return {'FINISHED'} if 'RUNNING_MODAL' in result else result


class MESH_OT_uvmm_toggle_sharp(Operator):
    bl_idname = "mesh.uvmm_toggle_sharp"
    bl_label = "切换标记锐边"
    bl_description = "所选边中有普通边时全部标为锐边；全为锐边时全部取消"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return context.mode == 'EDIT_MESH' and context.edit_object is not None

    def execute(self, context):
        mesh_edges = []
        for obj in context.objects_in_mode_unique_data:
            if obj.type != 'MESH':
                continue
            bm = bmesh.from_edit_mesh(obj.data)
            bm.edges.ensure_lookup_table()
            selected = [edge for edge in bm.edges if edge.select and not edge.hide]
            if selected:
                mesh_edges.append((obj.data, bm, selected))

        if not mesh_edges:
            self.report({'INFO'}, "请先选择要切换锐边的边")
            return {'CANCELLED'}

        mark_sharp = any(edge.smooth for _, _, edges in mesh_edges for edge in edges)
        for mesh, bm, edges in mesh_edges:
            for edge in edges:
                edge.smooth = not mark_sharp
            bm.normal_update()
            bmesh.update_edit_mesh(mesh, loop_triangles=False, destructive=False)
        self.report({'INFO'}, "已标记锐边" if mark_sharp else "已取消锐边标记")
        return {'FINISHED'}


class MESH_OT_uvmm_toggle_sharp_shortcut(Operator):
    bl_idname = "mesh.uvmm_toggle_sharp_shortcut"
    bl_label = "切换标记锐边快捷键分发"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return MESH_OT_uvmm_toggle_sharp.poll(context)

    def execute(self, context):
        return bpy.ops.mesh.uvmm_toggle_sharp('INVOKE_DEFAULT')


class VIEW3D_MT_uvmm_smart_edge_actions(Menu):
    bl_idname = "VIEW3D_MT_uvmm_smart_edge_actions"
    bl_label = "智能边功能"

    def draw(self, context):
        self.layout.operator(MESH_OT_uvmm_toggle_sharp.bl_idname,
                             text="切换标记锐边", icon='MOD_BEVEL')


CLASSES = (
    UM_PG_SmartEdgeSelection,
    MESH_OT_uvmm_smart_edge,
    MESH_OT_uvmm_smart_edge_shortcut,
    MESH_OT_uvmm_toggle_sharp,
    MESH_OT_uvmm_toggle_sharp_shortcut,
    VIEW3D_MT_uvmm_smart_edge_actions,
)


def register():
    for cls in CLASSES:
        try:
            bpy.utils.register_class(cls)
        except ValueError:
            bpy.utils.unregister_class(cls)
            bpy.utils.register_class(cls)
    bpy.types.Scene.um_smart_edge_selection = PointerProperty(type=UM_PG_SmartEdgeSelection)
    keyconfig = bpy.context.window_manager.keyconfigs.addon
    if keyconfig is not None:
        keymap = keyconfig.keymaps.new(name='Mesh', space_type='EMPTY')
        keymap.keymap_items.new(
            MESH_OT_uvmm_toggle_sharp.bl_idname,
            type='TWO', value='PRESS', shift=True, head=True,
        )


def unregister():
    keyconfig = bpy.context.window_manager.keyconfigs.addon
    if keyconfig is not None:
        keymap = keyconfig.keymaps.get('Mesh')
        if keymap is not None:
            for item in list(keymap.keymap_items):
                if item.idname == MESH_OT_uvmm_toggle_sharp.bl_idname:
                    keymap.keymap_items.remove(item)
    if hasattr(bpy.types.Scene, "um_smart_edge_selection"):
        del bpy.types.Scene.um_smart_edge_selection
    for cls in reversed(CLASSES):
        try:
            bpy.utils.unregister_class(cls)
        except RuntimeError:
            pass
