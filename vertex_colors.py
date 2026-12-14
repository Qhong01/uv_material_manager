"""Mode-independent color attribute fill and surface sampling."""

import bpy
import bmesh
import gpu
import json
from bpy.props import BoolProperty, EnumProperty, FloatVectorProperty, PointerProperty, StringProperty
from bpy_extras import view3d_utils
from gpu_extras.batch import batch_for_shader
from mathutils import Vector
from mathutils.bvhtree import BVHTree


class UVMMVertexColorState(bpy.types.PropertyGroup):
    color: FloatVectorProperty(name="填充颜色", subtype='COLOR', size=4,
                               default=(1.0, 1.0, 1.0, 1.0), min=0.0, max=1.0)
    preview_color: FloatVectorProperty(name="拾色预览", subtype='COLOR', size=4,
                                       default=(0.0, 0.0, 0.0, 1.0),
                                       min=0.0, max=1.0, options={'SKIP_SAVE'})
    preview_active: BoolProperty(default=False, options={'SKIP_SAVE'})
    preview_valid: BoolProperty(default=False, options={'SKIP_SAVE'})


def _srgb(value):
    return 12.92 * value if value <= 0.0031308 else 1.055 * value ** (1.0 / 2.4) - 0.055


def _editable_objects(context):
    objects = (context.objects_in_mode_unique_data if context.mode == 'EDIT_MESH'
               else context.selected_editable_objects)
    seen = set()
    for obj in objects:
        if obj.type == 'MESH' and obj.data.is_editable and obj.data.as_pointer() not in seen:
            seen.add(obj.data.as_pointer())
            yield obj


def _selected(bm, mode):
    bm.verts.ensure_lookup_table()
    bm.edges.ensure_lookup_table()
    bm.faces.ensure_lookup_table()
    verts, loops = set(), set()
    if mode[0]:
        verts.update(v for v in bm.verts if v.select and not v.hide)
        loops.update(loop for v in verts for loop in v.link_loops)
    if mode[1]:
        for edge in bm.edges:
            if edge.select and not edge.hide:
                verts.update(edge.verts)
                for loop in edge.link_loops:
                    loops.update((loop, loop.link_loop_next))
    if mode[2]:
        for face in bm.faces:
            if face.select and not face.hide:
                verts.update(face.verts)
                loops.update(face.loops)
    return verts, loops


def fill(context, color):
    objects = list(_editable_objects(context))
    snapshots = []
    if context.mode == 'EDIT_MESH':
        for obj in objects:
            bm = bmesh.from_edit_mesh(obj.data)
            snapshots.append((obj, bm, *_selected(bm, context.tool_settings.mesh_select_mode)))
    has_selection = any(verts or loops for _, _, verts, loops in snapshots)
    count = 0
    if snapshots:
        for obj, bm, verts, loops in snapshots:
            if has_selection and not (verts or loops):
                continue
            attr = obj.data.color_attributes.active_color
            name = attr.name if attr else 'Color'
            domain = attr.domain if attr else 'CORNER'
            byte = attr is not None and attr.data_type == 'BYTE_COLOR'
            elements = bm.verts if domain == 'POINT' else bm.loops
            layers = elements.layers.color if byte else elements.layers.float_color
            layer = layers.get(name) or layers.new(name)
            # Adding CustomData layers can invalidate existing BMLoop wrappers.
            verts, loops = _selected(bm, context.tool_settings.mesh_select_mode)
            targets = (verts if domain == 'POINT' else loops) if has_selection else (
                list(bm.verts) if domain == 'POINT' else [loop for face in bm.faces for loop in face.loops])
            value = tuple(_srgb(v) for v in color[:3]) + (color[3],) if byte else color
            for element in targets:
                element[layer] = value
                count += 1
            bm.normal_update()
            bmesh.update_edit_mesh(obj.data, loop_triangles=False, destructive=False)
            # Newly created BMesh layers become RNA attributes after synchronization.
            obj.update_from_editmode()
            obj.data.color_attributes.active_color = obj.data.color_attributes.get(name)
    else:
        for obj in objects:
            mesh = obj.data
            attr = mesh.color_attributes.active_color
            if attr is None:
                attr = mesh.color_attributes.new(name='Color', type='FLOAT_COLOR', domain='CORNER')
                mesh.color_attributes.active_color = attr
            attr.data.foreach_set('color', tuple(color) * len(attr.data))
            count += len(attr.data)
            mesh.update()
    return count


def _weights(point, a, b, c):
    ab, ac, ap = b - a, c - a, point - a
    aa, bb, cc = ab.dot(ab), ab.dot(ac), ac.dot(ac)
    denom = aa * cc - bb * bb
    if abs(denom) < 1e-20:
        return (1.0, 0.0, 0.0)
    u = (cc * ap.dot(ab) - bb * ap.dot(ac)) / denom
    v = (aa * ap.dot(ac) - bb * ap.dot(ab)) / denom
    return (1.0 - u - v, u, v)


def sample_mesh(mesh, matrix, origin, direction):
    """Return nearest world distance and linear RGBA (None for uncolored surface)."""
    if abs(matrix.determinant()) < 1e-12:
        return None
    mesh.calc_loop_triangles()
    triangles = list(mesh.loop_triangles)
    if not triangles:
        return None
    coords = [v.co.copy() for v in mesh.vertices]
    tree = BVHTree.FromPolygons(coords, [t.vertices[:] for t in triangles], all_triangles=True)
    inverse = matrix.inverted()
    local_dir = (inverse.to_3x3() @ direction).normalized()
    location, _, index, _ = tree.ray_cast(inverse @ origin, local_dir)
    if location is None:
        return None
    distance = (matrix @ location - origin).length
    attr = mesh.color_attributes.active_color
    if attr is None:
        return distance, None
    tri = triangles[index]
    weights = _weights(location, *(coords[i] for i in tri.vertices))
    indices = tri.vertices if attr.domain == 'POINT' else tri.loops
    colors = [attr.data[i].color[:] for i in indices]
    return distance, tuple(sum(w * col[channel] for w, col in zip(weights, colors))
                           for channel in range(4))


def _build_sample_cache(context, space=None):
    """Build one short-lived ray/color snapshot for a modal picking session."""
    depsgraph = context.evaluated_depsgraph_get()
    cache = []
    for obj in context.visible_objects:
        if obj.type != 'MESH' or (space and not obj.visible_in_viewport_get(space)):
            continue
        if obj.mode == 'EDIT':
            obj.update_from_editmode()
        evaluated = obj.evaluated_get(depsgraph)
        mesh = evaluated.to_mesh(preserve_all_data_layers=True, depsgraph=depsgraph)
        try:
            mesh.calc_loop_triangles()
            triangles = [(tuple(tri.vertices), tuple(tri.loops)) for tri in mesh.loop_triangles]
            if not triangles:
                continue
            coords = [vert.co.copy() for vert in mesh.vertices]
            tree = BVHTree.FromPolygons(
                coords, [triangle[0] for triangle in triangles], all_triangles=True)
            matrix = evaluated.matrix_world.copy()
            if tree is None or abs(matrix.determinant()) < 1e-12:
                continue
            attr = mesh.color_attributes.active_color
            colors = ([tuple(item.color) for item in attr.data] if attr else None)
            cache.append({
                'tree': tree,
                'matrix': matrix,
                'inverse': matrix.inverted(),
                'coords': coords,
                'triangles': triangles,
                'domain': attr.domain if attr else None,
                'colors': colors,
            })
        finally:
            evaluated.to_mesh_clear()
    return cache


def _sample_cache(cache, origin, direction):
    """Return the frontmost cached color, including None for an uncolored hit."""
    nearest = None
    for entry in cache:
        local_direction = entry['inverse'].to_3x3() @ direction
        if local_direction.length < 1e-12:
            continue
        location, _, index, _ = entry['tree'].ray_cast(
            entry['inverse'] @ origin, local_direction.normalized())
        if location is None:
            continue
        distance = (entry['matrix'] @ location - origin).length
        if nearest is not None and distance >= nearest[0]:
            continue
        color = None
        if entry['colors'] is not None:
            vertices, loops = entry['triangles'][index]
            indices = vertices if entry['domain'] == 'POINT' else loops
            weights = _weights(location, *(entry['coords'][i] for i in vertices))
            color = tuple(sum(weight * entry['colors'][data_index][channel]
                              for weight, data_index in zip(weights, indices))
                          for channel in range(4))
        nearest = distance, color
    return nearest[1] if nearest else None


def sample_scene(context, origin, direction, space=None):
    """Sample the frontmost visible mesh; never pick through uncolored geometry."""
    return _sample_cache(_build_sample_cache(context, space), origin, direction)


def _draw_quad(shader, x, y, width, height):
    vertices = ((x, y), (x + width, y), (x + width, y + height), (x, y + height))
    batch_for_shader(shader, 'TRI_FAN', {'pos': vertices}).draw(shader)


COMMON_TOOL_ACTIONS = {
    'CLEAR_NORMALS': ('custom.clear_normals', '清理法线'),
    'PICK_MATERIAL': ('material.pick_material_for_selected_faces', '吸材质'),
    'FILL_VERTEX_COLOR': ('view3d.uvmm_fill_vertex_color', '填充顶点色'),
    'PICK_VERTEX_COLOR': ('view3d.uvmm_pick_vertex_color', '吸取顶点色'),
    'CLEAN_DUPLICATE_IMAGES': ('uvmm.clean_duplicate_images', '清理重复贴图'),
    'RELOAD_ALL_TEXTURES': ('material.reload_all_textures', '刷新全部贴图'),
    'CLEAN_DUPLICATE_MATERIALS': ('uvmm.clean_duplicate_materials', '清理重复材质'),
    'CLEAN_OBJECT_SUFFIXES': ('uvmm.clean_object_suffixes', '清理模型后缀'),
    'MERGE_MATERIALS_BY_NAME': ('uvmm.merge_materials_by_name', '按名称合并材质'),
    'GENERATE_ALPHA': ('uvmm.generate_alpha', '生成 Alpha'),
    'TOGGLE_AUTO_LINK_TEXTURES': ('uvmm.toggle_auto_link_textures', '贴图自动连接'),
}
_COMMON_TOOL_ACTION_ITEMS = tuple(
    (key, label, f'执行常用工具：{label}')
    for key, (_, label) in COMMON_TOOL_ACTIONS.items()
)


def common_tool_operator(layout, action, **button_options):
    """Draw a shortcut-assignable action in Blender's global Window keymap."""
    if action not in COMMON_TOOL_ACTIONS:
        raise ValueError(f'未知常用工具动作：{action}')
    button = layout.operator('wm.uvmm_common_tool_action', **button_options)
    button.action = action
    return button


def _dispatch_common_tool(operator, context):
    operator_id, label = COMMON_TOOL_ACTIONS[operator.action]
    namespace, operator_name = operator_id.split('.', 1)
    try:
        arguments = json.loads(operator.arguments_json or '{}')
        if not isinstance(arguments, dict):
            raise ValueError('动作参数格式无效')
        target_operator = getattr(getattr(bpy.ops, namespace), operator_name)
        return target_operator('INVOKE_DEFAULT', True, **arguments)
    except (AttributeError, json.JSONDecodeError, RuntimeError, TypeError, ValueError) as exc:
        operator.report({'ERROR'}, f'{label}失败：{exc}')
        return {'CANCELLED'}


class UVMM_OT_CommonToolAction(bpy.types.Operator):
    """Route sidebar actions through the globally shortcut-assignable Window map."""
    bl_idname = 'wm.uvmm_common_tool_action'
    bl_label = 'UV 工具'
    bl_description = '执行常用工具；可通过 Blender 原生右键菜单设置快捷键'
    bl_options = {'INTERNAL'}

    action: EnumProperty(items=_COMMON_TOOL_ACTION_ITEMS, options={'HIDDEN'})
    arguments_json: StringProperty(default='{}', options={'HIDDEN'})

    @classmethod
    def poll(cls, context):
        return context.area is not None and context.area.type == 'VIEW_3D'

    def invoke(self, context, event):
        return _dispatch_common_tool(self, context)

    def execute(self, context):
        return _dispatch_common_tool(self, context)


class UVMM_OT_LegacyCommonToolAction(bpy.types.Operator):
    """Keep shortcut bindings created before the Window-map proxy was added."""
    bl_idname = 'view3d.uvmm_common_tool_action'
    bl_label = 'UV 工具（旧快捷键兼容）'
    bl_options = {'INTERNAL'}

    action: EnumProperty(items=_COMMON_TOOL_ACTION_ITEMS, options={'HIDDEN'})
    arguments_json: StringProperty(default='{}', options={'HIDDEN'})

    @classmethod
    def poll(cls, context):
        return context.area is not None and context.area.type == 'VIEW_3D'

    def invoke(self, context, event):
        return _dispatch_common_tool(self, context)

    def execute(self, context):
        return _dispatch_common_tool(self, context)


class UVMM_OT_FillVertexColor(bpy.types.Operator):
    bl_idname = 'view3d.uvmm_fill_vertex_color'
    bl_label = '填充颜色'
    bl_description = '用吸取的顶点色填充所选元素；未选元素时填充全部，可在操作面板调整颜色'
    bl_options = {'REGISTER', 'UNDO'}

    color: FloatVectorProperty(name='填充颜色', subtype='COLOR', size=4,
                               default=(1, 1, 1, 1), min=0, max=1)

    @classmethod
    def poll(cls, context):
        return context.mode in {'OBJECT', 'EDIT_MESH'} and any(_editable_objects(context))

    def execute(self, context):
        if not self.properties.is_property_set('color'):
            self.color = context.scene.uvmm_vertex_color.color
        context.scene.uvmm_vertex_color.color = self.color
        count = fill(context, self.color[:])
        self.report({'INFO'}, f'已填充 {count} 个颜色元素')
        return {'FINISHED'}


class UVMM_OT_PickVertexColor(bpy.types.Operator):
    bl_idname = 'view3d.uvmm_pick_vertex_color'
    bl_label = '吸取颜色'
    bl_description = '点击模型吸取真实顶点色，按表面位置插值，不受灯光、材质或显示变换影响'
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return (context.mode in {'OBJECT', 'EDIT_MESH'} and context.area is not None
                and context.area.type == 'VIEW_3D')

    def invoke(self, context, event):
        try:
            self._sample_cache = _build_sample_cache(context, context.space_data)
        except (RuntimeError, ValueError, ReferenceError) as exc:
            self.report({'ERROR'}, f'无法准备拾色预览：{exc}')
            return {'CANCELLED'}
        self._area_pointer = context.area.as_pointer()
        self._mouse_x = 0
        self._mouse_y = 0
        state = context.scene.uvmm_vertex_color
        state.preview_active = False
        state.preview_valid = False
        self._draw_handler = bpy.types.SpaceView3D.draw_handler_add(
            self._draw_preview, (), 'WINDOW', 'POST_PIXEL')
        self._window = context.window
        try:
            self._window.cursor_modal_set('EYEDROPPER')
        except (AttributeError, RuntimeError, TypeError) as exc:
            self._remove_draw_handler()
            state.preview_active = False
            state.preview_valid = False
            self.report({'ERROR'}, f'无法显示吸管光标：{exc}')
            return {'CANCELLED'}
        context.workspace.status_text_set('移动鼠标预览顶点色，左键吸取；Esc / 右键取消')
        context.window_manager.modal_handler_add(self)
        return {'RUNNING_MODAL'}

    def _draw_preview(self):
        context = bpy.context
        area = context.area
        region = context.region
        if (area is None or area.type != 'VIEW_3D' or region is None
                or region.type != 'WINDOW' or area.as_pointer() != self._area_pointer):
            return
        state = context.scene.uvmm_vertex_color
        if not state.preview_active:
            return
        width, height = 52, 32
        x = self._mouse_x + 16
        y = self._mouse_y - height - 16
        if x + width > region.width:
            x = max(2, self._mouse_x - width - 16)
        if y < 2:
            y = min(region.height - height - 2, self._mouse_y + 16)

        shader = gpu.shader.from_builtin('UNIFORM_COLOR')
        previous_blend = gpu.state.blend_get()
        previous_depth_test = gpu.state.depth_test_get()
        gpu.state.blend_set('ALPHA')
        gpu.state.depth_test_set('NONE')
        try:
            shader.bind()
            shader.uniform_float('color', (0.025, 0.025, 0.025, 0.96))
            _draw_quad(shader, x, y, width, height)
            shader.uniform_float('color', (0.82, 0.82, 0.82, 1.0))
            _draw_quad(shader, x + 2, y + 2, width - 4, height - 4)
            if state.preview_valid:
                color = tuple(state.preview_color)
                shader.uniform_float('color', color)
                _draw_quad(shader, x + 4, y + 4, width - 8, height - 8)
            else:
                shader.uniform_float('color', (0.75, 0.08, 0.08, 1.0))
                line_batch = batch_for_shader(
                    shader, 'LINES', {'pos': ((x + 7, y + 7), (x + width - 7, y + height - 7),
                                               (x + 7, y + height - 7), (x + width - 7, y + 7))})
                gpu.state.line_width_set(2.0)
                line_batch.draw(shader)
                gpu.state.line_width_set(1.0)
        finally:
            gpu.state.depth_test_set(previous_depth_test)
            gpu.state.blend_set(previous_blend)

    def _remove_draw_handler(self):
        handle = getattr(self, '_draw_handler', None)
        if handle is not None:
            bpy.types.SpaceView3D.draw_handler_remove(handle, 'WINDOW')
            self._draw_handler = None

    def _finish(self, context):
        self._remove_draw_handler()
        if context.scene and hasattr(context.scene, 'uvmm_vertex_color'):
            context.scene.uvmm_vertex_color.preview_active = False
            context.scene.uvmm_vertex_color.preview_valid = False
        window = getattr(self, '_window', None)
        if window is not None:
            try:
                window.cursor_modal_restore()
            except (ReferenceError, RuntimeError):
                pass
        context.workspace.status_text_set(None)
        if context.area and context.area.type == 'VIEW_3D':
            context.area.tag_redraw()

    def cancel(self, context):
        self._finish(context)

    def modal(self, context, event):
        if event.type in {'ESC', 'RIGHTMOUSE'}:
            self._finish(context)
            return {'CANCELLED'}
        if event.type in {'MOUSEMOVE', 'LEFTMOUSE'}:
            area = context.area
            if area is None or area.type != 'VIEW_3D':
                context.scene.uvmm_vertex_color.preview_active = False
                context.scene.uvmm_vertex_color.preview_valid = False
                return {'RUNNING_MODAL'}
            region = next((r for r in area.regions if r.type == 'WINDOW'
                           and r.x <= event.mouse_x < r.x + r.width
                           and r.y <= event.mouse_y < r.y + r.height), None)
            if region is None:
                context.scene.uvmm_vertex_color.preview_active = False
                context.scene.uvmm_vertex_color.preview_valid = False
                area.tag_redraw()
                return {'RUNNING_MODAL'}
            coord = (event.mouse_x - region.x, event.mouse_y - region.y)
            self._mouse_x, self._mouse_y = coord
            rv3d = area.spaces.active.region_3d
            try:
                origin = view3d_utils.region_2d_to_origin_3d(region, rv3d, coord)
                direction = view3d_utils.region_2d_to_vector_3d(region, rv3d, coord)
                color = _sample_cache(self._sample_cache, origin, direction)
            except (RuntimeError, ValueError, ReferenceError) as exc:
                self._finish(context)
                self.report({'ERROR'}, str(exc))
                return {'CANCELLED'}
            state = context.scene.uvmm_vertex_color
            state.preview_active = True
            state.preview_valid = color is not None
            if color is not None:
                state.preview_color = color
            area.tag_redraw()
            if event.type == 'MOUSEMOVE' or event.value != 'PRESS':
                return {'RUNNING_MODAL'}
            if color is None:
                self.report({'WARNING'}, '点击处没有顶点色，请选择已有颜色属性的模型表面')
                return {'RUNNING_MODAL'}
            state.color = color
            self._finish(context)
            self.report({'INFO'}, '已吸取顶点色，可直接填充')
            return {'FINISHED'}
        return {'RUNNING_MODAL'}


class UVMM_MT_VertexColors(bpy.types.Menu):
    bl_label = '顶点色'
    bl_idname = 'UVMM_MT_vertex_colors'

    def draw(self, context):
        # Expose each real operator directly so Blender's native button context
        # menu can assign a shortcut to the specific fill/pick action.
        self.layout.operator_context = 'INVOKE_REGION_WIN'
        self.layout.operator(UVMM_OT_FillVertexColor.bl_idname,
                             text='填充颜色', icon='BRUSH_DATA')
        self.layout.operator(UVMM_OT_PickVertexColor.bl_idname,
                             text='吸取颜色', icon='EYEDROPPER')


class UVMM_OT_ToggleAutoLink(bpy.types.Operator):
    bl_idname = 'uvmm.toggle_auto_link_textures'
    bl_label = '贴图自动连接'
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        prefs = context.preferences.addons[__package__].preferences
        prefs.auto_link_textures = not prefs.auto_link_textures
        return {'FINISHED'}


CLASSES = (UVMMVertexColorState, UVMM_OT_CommonToolAction,
           UVMM_OT_LegacyCommonToolAction,
           UVMM_OT_FillVertexColor, UVMM_OT_PickVertexColor,
           UVMM_MT_VertexColors, UVMM_OT_ToggleAutoLink)


def register():
    for cls in CLASSES:
        bpy.utils.register_class(cls)
    bpy.types.Scene.uvmm_vertex_color = PointerProperty(type=UVMMVertexColorState)


def unregister():
    del bpy.types.Scene.uvmm_vertex_color
    for cls in reversed(CLASSES):
        bpy.utils.unregister_class(cls)
