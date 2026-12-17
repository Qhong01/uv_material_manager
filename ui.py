import bpy
import bmesh
from bpy.types import Operator, Panel
from bpy.props import FloatProperty
from .modifier_manager import draw_status_tooltip
from .uv_manager import get_uv_layer_list_source
from .vertex_colors import common_tool_operator

# 清除法线功能
class CUSTOM_OT_ClearNormals(Operator):
    """清除选中物体的自定义法线数据"""
    bl_idname = "custom.clear_normals"
    bl_label = "清除法线"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return any(obj.type == 'MESH' for obj in context.selected_objects)

    def execute(self, context):
        processed = 0
        original_active = context.active_object  # 记录原始活动物体
        
        # 遍历所有选中物体
        for obj in context.selected_objects:
            if obj.type == 'MESH':
                try:
                    # 强制进入物体模式
                    if context.mode != 'OBJECT':
                        bpy.ops.object.mode_set(mode='OBJECT')
                    
                    # 设置当前物体为活动对象
                    context.view_layer.objects.active = obj
                    
                    # 使用临时上下文覆盖
                    with context.temp_override(
                        selected_editable_objects=[obj],
                        object=obj,
                        active_object=obj
                    ):
                        # 执行法线清除操作
                        bpy.ops.mesh.customdata_custom_splitnormals_clear()
                        processed += 1
                        
                except Exception as e:
                    self.report({'WARNING'}, f"{obj.name} 无法清除法线: {str(e)}")
        
        # 恢复原始活动物体
        context.view_layer.objects.active = original_active
        self.report({'INFO'}, f"已处理 {processed} 个网格物体")
        return {'FINISHED'}

# 自动平滑功能
class OBJECT_OT_AutoSmooth(Operator):
    """应用自动平滑（兼容 Blender 4.x / 5.x 及旧版本）"""
    bl_idname = "object.auto_smooth_pro"
    bl_label = "自动平滑"
    bl_options = {'REGISTER', 'UNDO'}
    
    angle: FloatProperty(
        name="平滑角度",
        default=30,
        min=0,
        max=180
    )

    def execute(self, context):
        import math
        radians_value = math.radians(self.angle)
        selected_objs = [obj for obj in context.selected_objects if obj.type == 'MESH']
        if not selected_objs and context.object and context.object.type == 'MESH':
            selected_objs = [context.object]

        if not selected_objs:
            self.report({'WARNING'}, "未选择网格物体")
            return {'CANCELLED'}

        original_active = context.view_layer.objects.active
        original_mode = context.mode
        if original_mode != 'OBJECT':
            bpy.ops.object.mode_set(mode='OBJECT')

        processed = 0
        for obj in selected_objs:
            try:
                with context.temp_override(
                    active_object=obj,
                    selected_editable_objects=[obj],
                    selected_objects=[obj]
                ):
                    if hasattr(bpy.ops.object, 'shade_auto_smooth'):
                        bpy.ops.object.shade_auto_smooth(angle=radians_value)
                    else:
                        bpy.ops.object.shade_smooth()
                        if hasattr(obj.data, 'use_auto_smooth'):
                            obj.data.use_auto_smooth = True
                            obj.data.auto_smooth_angle = radians_value
                processed += 1
            except Exception as e:
                self.report({'WARNING'}, f"{obj.name} 处理失败: {str(e)}")
                continue

        if original_mode != 'OBJECT':
            bpy.ops.object.mode_set(mode=original_mode)
        if original_active:
            context.view_layer.objects.active = original_active

        context.view_layer.update()
        self.report({'INFO'}, f"成功应用 {int(self.angle)}° 自动平滑到 {processed} 个物体")
        return {'FINISHED'}


class VIEW3D_MT_UVMMAutoSmoothPresets(bpy.types.Menu):
    bl_idname = "VIEW3D_MT_uvmm_auto_smooth_presets"
    bl_label = "自动平滑预设"

    def draw(self, context):
        layout = self.layout
        for angle in (30, 60, 90, 180):
            op = layout.operator(
                OBJECT_OT_AutoSmooth.bl_idname,
                text=f"自动平滑 {angle}°",
                icon='MOD_SMOOTH',
            )
            op.angle = angle

# 主面板
class VIEW3D_PT_UltimateManager(Panel):
    bl_label = "常用工具"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "UV Tools"
    bl_order = 5  # 位于材质管理和检查面板下方
    bl_options = {'DEFAULT_CLOSED'}

    def draw(self, context):
        # 分类内容由下方三个子面板绘制。
        pass


class VIEW3D_PT_UVMMModelingTools(Panel):
    bl_label = "建模操作"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "UV Tools"
    bl_parent_id = "VIEW3D_PT_UltimateManager"

    def draw(self, context):
        layout = self.layout
        layout.operator_context = 'INVOKE_REGION_WIN'

        row = layout.row(align=True)
        row.operator("mesh.flatten_face_by_three_vertices", text="拍平面", icon='SNAP_FACE')
        row.operator("mesh.zhineng_fill_holes", text="填充孔洞", icon='SELECT_DIFFERENCE')
        common_tool_operator(row, 'CLEAR_NORMALS', text="清理法线", icon='NORMALS_FACE')

        row = layout.row(align=True)
        row.operator("mesh.smart_loop_select", text="智能环选", icon='MOD_EDGESPLIT')
        row.operator("mesh.select_face_ring_region", text="圈内选面", icon='FACESEL')
        row.operator("mesh.uvmm_smart_vertex", text="智能顶点", icon='VERTEXSEL')
        row.operator("mesh.uvmm_smart_edge", text="智能边", icon='EDGESEL')
        smart_edge_menu = row.operator("wm.call_menu", text="", icon='DOWNARROW_HLT')
        smart_edge_menu.name = "VIEW3D_MT_uvmm_smart_edge_actions"

        row = layout.row(align=True)
        row.operator("mesh.edge_rail_rotate", text="滑动旋转", icon='DRIVER_ROTATIONAL_DIFFERENCE')
        row.operator("view3d.open_rotate_90_menu", text="90°旋转", icon='DRIVER_ROTATIONAL_DIFFERENCE')
        row.operator("object.quick_mirror_gesture", text="快速镜像", icon='MOD_MIRROR')
        smooth_menu = row.operator("wm.call_menu", text="自动平滑", icon='MOD_SMOOTH')
        smooth_menu.name = VIEW3D_MT_UVMMAutoSmoothPresets.bl_idname

        addon = context.preferences.addons.get(__package__)
        if addon is not None:
            layout.prop(
                addon.preferences,
                "sculpt_transform_shortcuts_enabled",
                text="雕刻变换快捷键",
                icon='ORIENTATION_VIEW',
                toggle=True,
            )


class VIEW3D_PT_UVMMMaterialTextureTools(Panel):
    bl_label = "材质与贴图"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "UV Tools"
    bl_parent_id = "VIEW3D_PT_UltimateManager"
    bl_options = {'DEFAULT_CLOSED'}

    def draw(self, context):
        layout = self.layout
        layout.operator_context = 'INVOKE_REGION_WIN'

        row = layout.row(align=True)
        row.operator("object.ultra_material_combine", text="合并材质", icon='NODETREE')
        common_tool_operator(row, 'PICK_MATERIAL', text="吸材质", icon='EYEDROPPER')
        common_tool_operator(row, 'CLEAN_DUPLICATE_MATERIALS', text="清理重复材质", icon='BRUSH_DATA')
        common_tool_operator(row, 'MERGE_MATERIALS_BY_NAME', text="按名称合并", icon='SORTALPHA')

        row = layout.row(align=True)
        common_tool_operator(row, 'CLEAN_DUPLICATE_IMAGES', text="清理重复贴图", icon='IMAGE_DATA')
        common_tool_operator(row, 'RELOAD_ALL_TEXTURES', text="刷新全部贴图", icon='FILE_REFRESH')
        row.operator("uvmm.clean_object_suffixes", text="批量重命名", icon='FONT_DATA')

        row = layout.row(align=True)
        common_tool_operator(row, 'GENERATE_ALPHA', text="生成 Alpha", icon='IMAGE_DATA')
        alpha_settings = row.operator("wm.call_panel", text="", icon='PREFERENCES')
        alpha_settings.name = "VIEW3D_PT_UVMMAlphaSettings"

        addon = context.preferences.addons.get(__package__)
        if addon is not None:
            common_tool_operator(
                row, 'TOGGLE_AUTO_LINK_TEXTURES', text="贴图自动连接",
                depress=addon.preferences.auto_link_textures)
            auto_link_settings = row.operator("wm.call_panel", text="", icon='PREFERENCES')
            auto_link_settings.name = "VIEW3D_PT_UVMMTextureAutoLinkSettings"

        vertex_color_menu = row.operator("wm.call_menu", text="顶点色", icon='VPAINT_HLT')
        vertex_color_menu.name = "UVMM_MT_vertex_colors"


class VIEW3D_PT_UVMMSceneViewTools(Panel):
    bl_label = "场景与视图"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "UV Tools"
    bl_parent_id = "VIEW3D_PT_UltimateManager"
    bl_options = {'DEFAULT_CLOSED'}

    def draw(self, context):
        layout = self.layout
        layout.operator_context = 'INVOKE_REGION_WIN'

        row = layout.row(align=True)
        focus_menu = row.operator("wm.call_menu", text="聚焦", icon='VIEWZOOM')
        focus_menu.name = "VIEW3D_MT_uvmm_focus_actions"

        outliner_state = getattr(context.scene, "outliner_state", None)
        if outliner_state and outliner_state.is_open:
            row.operator("view3d.toggle_outliner", text="关闭大纲", icon='X')
        else:
            row.operator("view3d.toggle_outliner", text="大纲视图", icon='OUTLINER')

        shading_op = row.operator("wm.call_panel", text="着色", icon='SHADING_SOLID')
        shading_op.name = "VIEW3D_PT_QuickShadingPopover"

        from .workspace import get_editor_icon

        top_row = layout.row(align=True)
        active_id = getattr(context.window_manager, "um_active_layout_id", "")
        custom_layouts = getattr(context.scene, "um_custom_layouts", [])

        if not custom_layouts:
            add_layout = top_row.operator("wm.call_menu", text="添加分屏视图", icon='ADD')
            add_layout.name = "WORKSPACE_MT_add_custom_layout_menu"
        else:
            for idx, item in enumerate(custom_layouts):
                is_active = active_id == item.id
                icon_name = get_editor_icon(item.editor_type)
                slot_num = idx + 1
                op_id = f"screen.toggle_custom_layout_{slot_num}" if slot_num <= 10 else "screen.toggle_custom_layout"
                btn = top_row.operator(op_id, text=item.name, icon=icon_name, depress=is_active)
                if op_id == "screen.toggle_custom_layout":
                    btn.item_id = item.id
                    btn.item_name = item.name
                    btn.editor_type = item.editor_type
                    btn.index = idx

        toggle_layout_settings = top_row.operator(
            "wm.context_toggle", text="",
            icon='PREFERENCES' if not context.scene.um_show_layout_settings else 'DOWNARROW_HLT',
            depress=context.scene.um_show_layout_settings)
        toggle_layout_settings.data_path = "scene.um_show_layout_settings"

        if getattr(context.scene, "um_show_layout_settings", False):
            cfg_box = layout.box()
            cfg_hdr = cfg_box.row(align=True)
            cfg_hdr.label(text="自定义分屏视图管理器", icon='PREFERENCES')
            add_layout = cfg_hdr.operator("wm.call_menu", text="添加新项", icon='ADD')
            add_layout.name = "WORKSPACE_MT_add_custom_layout_menu"

            if not custom_layouts:
                cfg_box.label(text="暂未添加任何分屏视图，点击右上角「添加新项」开始配置", icon='INFO')
            else:
                for idx, item in enumerate(custom_layouts):
                    row = cfg_box.row(align=True)
                    row.prop(item, "name", text="")
                    row.prop(item, "direction", text="")
                    row.prop(item, "ratio", text="", slider=True)
                    del_sub = row.row(align=True)
                    del_sub.scale_x = 0.7
                    del_op = del_sub.operator("workspace.remove_custom_layout", text="", icon='TRASH')
                    del_op.index = idx

    def draw_uv_section(self, layout, context, obj):
        if not obj or obj.type != 'MESH':
            layout.label(text="请选择网格物体", icon='ERROR')
            return

        grid = layout.grid_flow(columns=4, align=True)
        grid.operator("uv.add_layer_pro", text="新建", icon='ADD')
        grid.operator("uv.remove_layer_pro", text="删除", icon='REMOVE')
        grid.operator("uv.sync_layers_pro", text="同步", icon='UV_SYNC_SELECT')
        grid.operator("uv.select_max_layers_pro", text="最大层", icon='SELECT_EXTEND')

        list_source = get_uv_layer_list_source(context, obj)
        layout.template_list(
            "UV_UL_LayersListPro",
            "",
            list_source.data, "uv_layers",
            obj.data.uv_layers, "active_index",
            rows=3
        )

        self.draw_uv_stats(layout, context)

    def draw_uv_stats(self, layout, context):
        selected = [obj for obj in context.selected_objects if obj.type == 'MESH']
        
        stats_row = layout.row()
        box = stats_row.box()
        row = box.row(align=True)
        
        row.label(icon='UV')
        selected_max = max((len(obj.data.uv_layers) for obj in selected), default=0)
        selected_min = min((len(obj.data.uv_layers) for obj in selected), default=0) if selected else 0
        
        row.label(text=f"最大层: {selected_max}")
        row.separator()
        row.label(text=f"最小: {selected_min}")
        row.separator()
        row.label(text=f"选中: {len(selected)}")
        
        row.scale_x = 0.85
        row.alignment = 'CENTER'

    def draw_material_section(self, mat_box, context):
        props = context.scene.um_props
        
        # 获取同步状态
        from .material_manager import MATERIAL_OT_ToggleSyncRevert
        global_sync_state = getattr(MATERIAL_OT_ToggleSyncRevert, "global_sync_state", False)
        has_individual_synced = len(getattr(MATERIAL_OT_ToggleSyncRevert, "sync_states", {})) > 0
        
        # 1. 源材质与本地模板管理行
        src_row = mat_box.row(align=True)
        src_row.prop(context.scene, "um_source_mat_enum", text="")
        src_row.separator(factor=0.6)
        btn_sub = src_row.row(align=True)
        btn_sub.scale_x = 1.15
        btn_sub.menu("MATERIAL_MT_TemplateLibraryMenu", text="", icon='ASSET_MANAGER')
        btn_sub.operator("material.save_source_template", text="", icon='ADD')
        btn_sub.operator("material.delete_source_template", text="", icon='TRASH')

        # 2. 材质操作工具栏（应用源材质、新建材质、同步、恢复）
        tools_row = mat_box.row(align=True)
        tools_row.operator("material.apply_from_scene", text="应用", icon='FORWARD')
        tools_row.operator("material.create_new_pro", text="新建", icon='ADD')

        sync_op = tools_row.operator(
            "material.sync_shader_pro", 
            icon='FILE_REFRESH', 
            text="同步"
        )
        sync_op.target_material_name = ""
        sync_sub = tools_row.row(align=True)
        sync_sub.enabled = not (global_sync_state or has_individual_synced)
        
        tools_row.operator("material.revert_shader_pro", icon='LOOP_BACK', text="恢复")

        # 统计信息
        stats_row = mat_box.row(align=True)
        stats_row.label(text=f"场景材质总数: {len(bpy.data.materials)}", icon='WORLD_DATA')
        stats_row.separator()

        # 材质列表
        mat_box.template_list(
            "MATERIAL_UL_CustomListPro",
            "",
            props, "material_collection",
            props, "material_list_index",
            rows=props.max_material_rows
        )
    
    def get_selected_materials(self, context):
        """获取当前选中的材质名称集合"""
        selected_mats = set()
        if context.mode == 'EDIT_MESH':
            # 编辑模式：收集选中面的材质
            obj = context.active_object
            if obj and obj.type == 'MESH':
                bm = bmesh.from_edit_mesh(obj.data)
                selected_faces = [f for f in bm.faces if f.select]
                for face in selected_faces:
                    if face.material_index < len(obj.material_slots):
                        mat = obj.material_slots[face.material_index].material
                        if mat:
                            selected_mats.add(mat.name)
        else:
            # 对象模式：取活动物体的活动材质
            obj = context.active_object
            if obj and obj.type == 'MESH' and obj.active_material:
                selected_mats.add(obj.active_material.name)
        return selected_mats        


# UV层管理面板
class VIEW3D_PT_UVLayerManager(Panel):
    bl_label = "UV层管理"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "UV Tools"  # 与主面板保持同一分类
    bl_order = 1  # 显示在材质管理面板下方

    def draw(self, context):
        layout = self.layout
        obj = context.object

        tool_row = layout.row(align=True)
        tool_row.operator("uv.add_layer_pro", icon='ADD', text="新建")
        tool_row.operator("uv.remove_layer_pro", icon='REMOVE', text="删除")
        tool_row.operator("uv.sync_layers_pro", icon='UV_SYNC_SELECT', text="同步")
        tool_row.operator("uv.select_max_layers_pro", icon='SELECT_EXTEND', text="最大层")
        um_props = getattr(context.scene, "um_props", None)
        if um_props and hasattr(um_props, "uv_sync_selected_only"):
            tool_row.prop(
                um_props,
                "uv_sync_selected_only",
                text="",
                icon='RESTRICT_SELECT_OFF',
                toggle=True
            )

        if obj and obj.type == 'MESH':
            list_source = get_uv_layer_list_source(context, obj)
            layout.template_list(
                "UV_UL_LayersListPro",
                "",
                list_source.data, "uv_layers",
                obj.data.uv_layers, "active_index",
                rows=2
            )
            
            # 底部复制粘贴操作栏
            button_row = layout.row(align=True)
            button_row.scale_x = 1.2  # 横向扩展按钮宽度

            # 左侧复制按钮
            left_col = button_row.column(align=True)
            left_col.operator(
                "uv.copy_active_layer_pro",
                icon='COPY_ID', 
                text="复制当前UV层"
            )
            
            # 右侧粘贴按钮
            right_col = button_row.column(align=True)
            right_col.operator(
                "uv.paste_to_active_layer_pro",
                icon='PASTEDOWN',
                text="粘贴到当前层"
            )
            row = layout.row(align=True)
            row.operator("uv.uvmm_hard_surface_auto", icon='UV')
            row.prop(context.scene.um_uv_operation_status, "stack_mirrors")
        else:
            layout.label(text="请选择网格物体", icon='ERROR')

        row = layout.row(align=True)
        
        selected_objs = [o for o in context.selected_objects if o.type == 'MESH']
        selected_max = max((len(o.data.uv_layers) for o in selected_objs), default=0)
        selected_min = min((len(o.data.uv_layers) for o in selected_objs), default=0) if selected_objs else 0
        
        row.label(
            text=f"最大层: {selected_max}  选中: {len(selected_objs)}",
            icon='MOD_UVPROJECT'
        )
        status = getattr(context.scene, "um_uv_operation_status", None)
        if status and status.message:
            draw_status_tooltip(row, status.message)
        row.alignment = 'LEFT'


# UV层管理面板（UV 编辑器侧边栏）
class IMAGE_PT_UVManager(Panel):
    bl_label = "UV层管理"
    bl_space_type = 'IMAGE_EDITOR'
    bl_region_type = 'UI'
    bl_category = "UV Tools"
    bl_order = 1

    @classmethod
    def poll(cls, context):
        return bool(
            context.area
            and context.area.type == 'IMAGE_EDITOR'
            and context.space_data
            and context.space_data.mode == 'UV'
        )

    def draw(self, context):
        settings = getattr(context.scene, "um_object_mode_uv", None)
        has_selected_uv_mesh = any(
            obj.type == 'MESH' and obj.data.uv_layers.active
            for obj in context.selected_objects
        )
        if settings is not None and (settings.enabled or has_selected_uv_mesh):
            row = self.layout.row(align=True)
            row.prop(
                settings, "enabled", text="物体模式 UV 编辑",
                toggle=True, icon='UV',
            )
            if settings.enabled and has_selected_uv_mesh and context.mode == 'OBJECT':
                row = self.layout.row(align=True)
                row.prop(settings, "select_mode", expand=True)
        VIEW3D_PT_UVLayerManager.draw(self, context)


# UV检查面板（UV 编辑器侧边栏）
class IMAGE_PT_UVCheck(Panel):
    bl_label = "检查"
    bl_space_type = 'IMAGE_EDITOR'
    bl_region_type = 'UI'
    bl_category = "UV Tools"
    bl_order = 2

    def draw(self, context):
        from .uv_bounds_checker import draw_uv_bounds_check_panel
        draw_uv_bounds_check_panel(self, context)


# 材质管理面板
class VIEW3D_PT_MaterialManager(Panel):
    bl_label = "材质管理"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "UV Tools"  # 保持与主面板相同分类
    bl_order = 3  # 显示在主面板下方

    def draw(self, context):
        layout = self.layout
        props = context.scene.um_props

        # 主容器
        main_box = layout.box()
        
        # 1. 源材质与本地模板管理行
        src_row = main_box.row(align=True)
        src_row.prop(context.scene, "um_source_mat_enum", text="")
        src_row.separator(factor=0.6)
        btn_sub = src_row.row(align=True)
        btn_sub.scale_x = 1.15
        btn_sub.popover(panel="MATERIAL_PT_TemplateLibraryPopover", text="", icon='ASSET_MANAGER')
        btn_sub.operator("material.save_source_template", text="", icon='ADD')

        # 2. 材质操作工具栏（添加源材质、新建材质、全局同步/恢复）
        tools_row = main_box.row(align=True)
        tools_row.operator("material.apply_from_scene", text="添加", icon='IMPORT')
        tools_row.operator("material.create_new_pro", text="新建", icon='ADD')

        from .material_manager import MATERIAL_OT_ToggleSyncRevert
        global_sync_state = getattr(MATERIAL_OT_ToggleSyncRevert, "global_sync_state", False)
        sync_states = getattr(MATERIAL_OT_ToggleSyncRevert, "sync_states", {})
        has_individual_synced = any(state for state in sync_states.values())
        
        toggle_icon = 'LOOP_BACK' if global_sync_state else 'FILE_REFRESH'
        toggle_text = '恢复' if global_sync_state else '同步'
        
        toggle_subgroup = tools_row.row(align=True)
        toggle_subgroup.enabled = not has_individual_synced
        toggle_subgroup.operator(
            "material.global_toggle_sync_revert", 
            icon=toggle_icon, 
            text=toggle_text
        )

        # 3. 选中材质专属操作栏（4个按钮严格四等分 25%/25%/25%/25%：赋予、基础色、单材质同步/恢复、删除）
        selected_mat = None
        if props.material_collection and 0 <= props.material_list_index < len(props.material_collection):
            selected_mat = props.material_collection[props.material_list_index].material
        elif props.selected_material_name and props.selected_material_name in bpy.data.materials:
            selected_mat = bpy.data.materials[props.selected_material_name]
        elif context.active_object and context.active_object.type == 'MESH' and context.active_object.active_material:
            selected_mat = context.active_object.active_material

        action_row = main_box.row(align=True)
        action_row.enabled = bool(selected_mat)

        # 严格 4 等分分割 (25% / 25% / 25% / 25%)
        s1 = action_row.split(factor=0.25, align=True)
        col1 = s1.column(align=True)
        
        s2 = s1.split(factor=0.333333, align=True)
        col2 = s2.column(align=True)
        
        s3 = s2.split(factor=0.5, align=True)
        col3 = s3.column(align=True)
        col4 = s3.column(align=True)

        # 按钮 1 (25%): 赋予选中面/物体
        assign_btn = col1.operator("material.assign_to_selected_faces_pro", text="", icon='FORWARD')
        if selected_mat:
            assign_btn.mat_name = selected_mat.name

        # 按钮 2 (25%): 材质基础色选择器
        has_color = False
        if selected_mat and selected_mat.use_nodes and selected_mat.node_tree:
            principled = None
            output = next((n for n in selected_mat.node_tree.nodes if n.type == 'OUTPUT_MATERIAL' and n.is_active_output), None)
            if not output:
                output = next((n for n in selected_mat.node_tree.nodes if n.type == 'OUTPUT_MATERIAL'), None)
            
            if output and 'Surface' in output.inputs and output.inputs['Surface'].is_linked:
                linked_node = output.inputs['Surface'].links[0].from_node
                if linked_node.type == 'BSDF_PRINCIPLED':
                    principled = linked_node
                    
            if not principled:
                principled = next((n for n in selected_mat.node_tree.nodes if n.type == 'BSDF_PRINCIPLED'), None)
                
            if principled:
                color_input = principled.inputs.get('Base Color')
                if color_input:
                    col2.prop(color_input, "default_value", text="")
                    has_color = True
                    
        if not has_color:
            col2.label(text="", icon='BLANK1')

        # 按钮 3 (25%): 单个材质同步/恢复
        is_synced = False
        if selected_mat:
            is_synced = MATERIAL_OT_ToggleSyncRevert.sync_states.get(selected_mat.name, False) or ("um_sync_backup" in selected_mat) or (selected_mat.use_nodes and selected_mat.node_tree and any(n.name.startswith("SYNC_") for n in selected_mat.node_tree.nodes))
        single_toggle_icon = 'LOOP_BACK' if is_synced else 'FILE_REFRESH'
        
        col3.enabled = bool(selected_mat) and (not global_sync_state)
        single_toggle_btn = col3.operator("material.toggle_sync_revert_pro", text="", icon=single_toggle_icon)
        if selected_mat:
            single_toggle_btn.mat_name = selected_mat.name

        # 按钮 4 (25%): 删除材质
        delete_btn = col4.operator("material.delete_pro", text="", icon='TRASH')
        if selected_mat:
            delete_btn.mat_name = selected_mat.name

        # 4. 材质列表
        list_box = main_box.box()
        list_box.template_list(
            "MATERIAL_UL_CustomListPro",
            "",
            props, "material_collection",
            props, "material_list_index",
            rows=2
        )

        # 统计信息
        stats_row = main_box.row(align=True)
        stats_row.label(text=f"场景材质总数: {len(bpy.data.materials)}", icon='WORLD_DATA')
        stats_row.separator()
        stats_row.label(text=f"当前管理: {len(props.material_collection)}", icon='MATERIAL_DATA')

# 注册函数
def register():
    bpy.utils.register_class(CUSTOM_OT_ClearNormals)
    bpy.utils.register_class(OBJECT_OT_AutoSmooth)
    bpy.utils.register_class(VIEW3D_MT_UVMMAutoSmoothPresets)
    bpy.utils.register_class(VIEW3D_PT_UltimateManager)
    bpy.utils.register_class(VIEW3D_PT_UVMMModelingTools)
    bpy.utils.register_class(VIEW3D_PT_UVMMMaterialTextureTools)
    bpy.utils.register_class(VIEW3D_PT_UVMMSceneViewTools)
    bpy.utils.register_class(VIEW3D_PT_UVLayerManager)
    bpy.utils.register_class(IMAGE_PT_UVManager)
    bpy.utils.register_class(IMAGE_PT_UVCheck)
    bpy.utils.register_class(VIEW3D_PT_MaterialManager)

# 注销函数
def unregister():
    bpy.utils.unregister_class(VIEW3D_PT_MaterialManager)
    bpy.utils.unregister_class(IMAGE_PT_UVCheck)
    bpy.utils.unregister_class(IMAGE_PT_UVManager)
    bpy.utils.unregister_class(VIEW3D_PT_UVLayerManager)
    bpy.utils.unregister_class(VIEW3D_PT_UVMMSceneViewTools)
    bpy.utils.unregister_class(VIEW3D_PT_UVMMMaterialTextureTools)
    bpy.utils.unregister_class(VIEW3D_PT_UVMMModelingTools)
    bpy.utils.unregister_class(VIEW3D_PT_UltimateManager)
    bpy.utils.unregister_class(VIEW3D_MT_UVMMAutoSmoothPresets)
    bpy.utils.unregister_class(OBJECT_OT_AutoSmooth)
    bpy.utils.unregister_class(CUSTOM_OT_ClearNormals)
