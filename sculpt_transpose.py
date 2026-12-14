"""Native Sculpt Mode transform gizmo helpers for Blender 5.3+."""

import uuid

import bpy
from bpy.props import BoolProperty, EnumProperty, PointerProperty, StringProperty
from bpy.types import Operator, PropertyGroup
from bpy_extras import view3d_utils
from mathutils import Matrix, Vector


_NORMAL_ORIENTATION_PREFIX = "UVMM Sculpt Normal "


class UVMM_SculptTransposeState(PropertyGroup):
    """Transient per-scene state for the Sculpt Transform tool session."""

    active: BoolProperty(default=False, options={'SKIP_SAVE'})
    axis_mode: EnumProperty(
        name="坐标方向",
        items=(
            ('VIEW', "视角", "按当前视角对齐坐标轴"),
            ('NORMAL', "表面法线", "按拾取表面的法线对齐坐标轴"),
        ),
        default='VIEW',
        options={'SKIP_SAVE'},
    )
    previous_orientation: StringProperty(default="", options={'SKIP_SAVE'})
    previous_tool: StringProperty(default="", options={'SKIP_SAVE'})
    normal_orientation_name: StringProperty(default="", options={'SKIP_SAVE'})


def _view3d_context(context):
    windows = tuple(getattr(context.window_manager, "windows", ()))
    current_window = context.window
    if current_window is not None and current_window not in windows:
        windows = (current_window, *windows)

    areas = []
    for window in windows:
        screen = window.screen
        for area in screen.areas:
            if area.type == 'VIEW_3D':
                areas.append((window, area))

    preferred_area = context.area
    if preferred_area is not None and preferred_area.type == 'VIEW_3D':
        preferred = next(
            ((window, area) for window, area in areas if area == preferred_area),
            None,
        )
        if preferred is not None:
            window, area = preferred
        else:
            window, area = context.window, preferred_area
    elif areas:
        window, area = max(areas, key=lambda item: item[1].width * item[1].height)
    else:
        return None

    region = next((item for item in area.regions if item.type == 'WINDOW'), None)
    if region is None:
        return None
    return window, area, region, area.spaces.active


def _set_sculpt_tool(context, tool_id):
    """Use Blender's own Sculpt Transform tool in the current 3D View."""
    view_context = _view3d_context(context)
    if view_context is None:
        return False
    window, area, region, space = view_context
    with context.temp_override(
        window=window,
        area=area,
        region=region,
        space_data=space,
    ):
        result = bpy.ops.wm.tool_set_by_id(name=tool_id, space_type='VIEW_3D')
    return 'FINISHED' in result


def _current_sculpt_tool(context):
    tool = context.workspace.tools.from_space_view3d_mode('SCULPT', create=False)
    return getattr(tool, "idname", "") if tool is not None else ""


def _activate_transform(context):
    state = context.scene.uvmm_sculpt_transpose
    slot = context.scene.transform_orientation_slots[0]
    state.previous_orientation = slot.type
    state.previous_tool = _current_sculpt_tool(context)
    if not _set_sculpt_tool(context, "builtin.transform"):
        state.previous_orientation = ""
        state.previous_tool = ""
        return False
    slot.type = 'VIEW'
    state.axis_mode = 'VIEW'
    state.active = True
    return True


def _delete_normal_orientation(context, orientation_name):
    if not orientation_name:
        return
    slot = context.scene.transform_orientation_slots[0]
    previous_type = slot.type
    if previous_type != orientation_name:
        try:
            slot.type = orientation_name
        except TypeError:
            return
    view_context = _view3d_context(context)
    if view_context is None:
        if previous_type != orientation_name:
            slot.type = previous_type
        return
    window, area, region, space = view_context
    with context.temp_override(
        window=window,
        area=area,
        region=region,
        space_data=space,
    ):
        try:
            result = bpy.ops.transform.delete_orientation()
        except RuntimeError:
            if previous_type != orientation_name:
                slot.type = previous_type
        else:
            if 'FINISHED' not in result and previous_type != orientation_name:
                slot.type = previous_type


def _deactivate_transform(context):
    state = context.scene.uvmm_sculpt_transpose
    slot = context.scene.transform_orientation_slots[0]
    normal_name = state.normal_orientation_name
    owned_orientation = slot.type == 'VIEW' or slot.type == normal_name
    previous_orientation = state.previous_orientation or 'GLOBAL'
    previous_tool = state.previous_tool

    if slot.type == normal_name and normal_name:
        _delete_normal_orientation(context, normal_name)
    if owned_orientation:
        slot.type = previous_orientation
    if context.mode == 'SCULPT' and previous_tool:
        _set_sculpt_tool(context, previous_tool)

    state.active = False
    state.axis_mode = 'VIEW'
    state.previous_orientation = ""
    state.previous_tool = ""
    state.normal_orientation_name = ""


def _surface_orientation(normal, region_3d):
    z_axis = Vector(normal)
    if z_axis.length < 1.0e-6:
        return None
    z_axis.normalize()
    view_right = region_3d.view_rotation @ Vector((1.0, 0.0, 0.0))
    x_axis = view_right - z_axis * view_right.dot(z_axis)
    if x_axis.length < 1.0e-6:
        view_up = region_3d.view_rotation @ Vector((0.0, 1.0, 0.0))
        x_axis = view_up - z_axis * view_up.dot(z_axis)
    if x_axis.length < 1.0e-6:
        return None
    x_axis.normalize()
    y_axis = z_axis.cross(x_axis)
    if y_axis.length < 1.0e-6:
        return None
    y_axis.normalize()
    matrix = Matrix.Identity(3)
    matrix.col[0] = x_axis
    matrix.col[1] = y_axis
    matrix.col[2] = z_axis
    return matrix


def _apply_surface_pivot(context, region, region_3d, coord, normal):
    state = context.scene.uvmm_sculpt_transpose
    orientation = _surface_orientation(normal, region_3d)
    if orientation is None:
        return False

    if not state.normal_orientation_name:
        state.normal_orientation_name = (
            _NORMAL_ORIENTATION_PREFIX + uuid.uuid4().hex[:8]
        )

    with context.temp_override(
        window=context.window,
        area=context.area,
        region=region,
        space_data=context.area.spaces.active,
    ):
        pivot_result = bpy.ops.sculpt.set_pivot_position(
            mode='SURFACE', mouse_x=coord[0], mouse_y=coord[1]
        )
        if 'FINISHED' not in pivot_result:
            return False
        orientation_result = bpy.ops.transform.create_orientation(
            name=state.normal_orientation_name,
            use_view=True,
            use=True,
            overwrite=True,
        )
        if 'FINISHED' not in orientation_result:
            return False

    slot = context.scene.transform_orientation_slots[0]
    custom_orientation = slot.custom_orientation
    if custom_orientation is None:
        return False
    custom_orientation.matrix = orientation
    # Reassigning the slot causes Blender's native transform gizmo to refresh its axes.
    slot.type = 'VIEW'
    slot.type = state.normal_orientation_name
    state.axis_mode = 'NORMAL'
    state.active = True
    return True


class VIEW3D_OT_uvmm_sculpt_transpose(Operator):
    """Toggle Blender's native Sculpt Transform gizmo and view-aligned axes."""

    bl_idname = "view3d.uvmm_sculpt_transpose"
    bl_label = "雕刻 Transpose"
    bl_description = (
        "启用 Blender 原生雕刻变换操纵器；直接拖动坐标轴完成移动、旋转和缩放；"
        "再点一次返回原工具"
    )
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return (
            context.mode == 'SCULPT'
            and context.active_object is not None
            and context.active_object.type == 'MESH'
            and context.area is not None
            and context.area.type == 'VIEW_3D'
        )

    def execute(self, context):
        state = context.scene.uvmm_sculpt_transpose
        if not state.active:
            if not _activate_transform(context):
                self.report({'ERROR'}, "无法启用 Blender 原生雕刻变换操纵器")
                return {'CANCELLED'}
            return {'FINISHED'}
        if state.axis_mode == 'NORMAL':
            context.scene.transform_orientation_slots[0].type = 'VIEW'
            state.axis_mode = 'VIEW'
            return {'FINISHED'}
        _deactivate_transform(context)
        return {'FINISHED'}


class VIEW3D_OT_uvmm_sculpt_surface_axis(Operator):
    """Pick a sculpt surface point and align the native gizmo Z axis to its normal."""

    bl_idname = "view3d.uvmm_sculpt_surface_axis"
    bl_label = "设置表面法线轴"
    bl_description = "点模型表面设置雕刻枢轴，并将变换坐标 Z 轴对齐到表面法线"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return (
            context.mode == 'SCULPT'
            and context.active_object is not None
            and context.active_object.type == 'MESH'
            and context.area is not None
            and context.area.type == 'VIEW_3D'
        )

    def invoke(self, context, event):
        if not context.scene.uvmm_sculpt_transpose.active and not _activate_transform(context):
            self.report({'ERROR'}, "无法启用 Blender 原生雕刻变换操纵器")
            return {'CANCELLED'}
        self._area = context.area
        view_context = _view3d_context(context)
        self._region = view_context[2] if view_context is not None else None
        self._region_3d = context.space_data.region_3d
        self._object = context.active_object
        if self._region is None or self._region_3d is None:
            self.report({'ERROR'}, "找不到 3D 视图窗口区域")
            return {'CANCELLED'}
        context.workspace.status_text_set("左键点模型表面设置法线轴；Esc / 右键取消")
        context.window_manager.modal_handler_add(self)
        self._area.tag_redraw()
        return {'RUNNING_MODAL'}

    def _finish(self, context):
        if context.workspace is not None:
            context.workspace.status_text_set(None)
        if self._area is not None:
            self._area.tag_redraw()

    def cancel(self, context):
        self._finish(context)

    def _raycast(self, context, coord):
        origin = view3d_utils.region_2d_to_origin_3d(self._region, self._region_3d, coord)
        direction = view3d_utils.region_2d_to_vector_3d(self._region, self._region_3d, coord)
        hit, location, normal, _face_index, hit_object, _matrix = context.scene.ray_cast(
            context.evaluated_depsgraph_get(), origin, direction
        )
        if not hit or hit_object != self._object:
            return None
        return location, normal

    def modal(self, context, event):
        if context.mode != 'SCULPT' or context.active_object != self._object:
            self._finish(context)
            return {'CANCELLED'}

        if event.type in {
            'MIDDLEMOUSE', 'WHEELUPMOUSE', 'WHEELDOWNMOUSE',
            'TRACKPADPAN', 'TRACKPADZOOM',
        }:
            return {'PASS_THROUGH'}
        if event.type in {'ESC', 'RIGHTMOUSE'} and event.value == 'PRESS':
            self._finish(context)
            return {'CANCELLED'}
        if event.type == 'LEFTMOUSE' and event.value == 'PRESS':
            coord = (event.mouse_region_x, event.mouse_region_y)
            hit = self._raycast(context, coord)
            if hit is None:
                self.report({'WARNING'}, "请点击当前雕刻模型表面")
                return {'RUNNING_MODAL'}
            if not _apply_surface_pivot(
                context, self._region, self._region_3d, coord, hit[1]
            ):
                self.report({'ERROR'}, "无法设置表面枢轴或法线坐标轴")
                self._finish(context)
                return {'CANCELLED'}
            self._finish(context)
            return {'FINISHED'}
        return {'RUNNING_MODAL'}


CLASSES = (
    UVMM_SculptTransposeState,
    VIEW3D_OT_uvmm_sculpt_transpose,
    VIEW3D_OT_uvmm_sculpt_surface_axis,
)


def register():
    for cls in CLASSES:
        bpy.utils.register_class(cls)
    bpy.types.Scene.uvmm_sculpt_transpose = PointerProperty(
        type=UVMM_SculptTransposeState
    )


def unregister():
    state = getattr(bpy.context.scene, "uvmm_sculpt_transpose", None)
    if state is not None and state.active and bpy.context.mode == 'SCULPT':
        _deactivate_transform(bpy.context)
    del bpy.types.Scene.uvmm_sculpt_transpose
    for cls in reversed(CLASSES):
        bpy.utils.unregister_class(cls)
