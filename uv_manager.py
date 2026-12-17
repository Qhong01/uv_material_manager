import bpy
import json
import bmesh
from .uv_bake.operator import UV_OT_HardSurfaceAuto
from mathutils import Vector
from bpy.types import Operator, UIList, PropertyGroup
from bpy.props import IntProperty, PointerProperty, StringProperty
from bpy.app.handlers import persistent


class UVOperationStatus(PropertyGroup):
    message: StringProperty()
    stack_mirrors: bpy.props.BoolProperty(
        name="镜像叠放", default=True,
        description="匹配局部 X=0 两侧的对称岛，叠放时额外生成不重叠的 Bake 层")


def set_uv_status(context, message):
    status = getattr(context.scene, "um_uv_operation_status", None) if context.scene else None
    if status:
        status.message = message


def _refresh_uv_diagnostics_for_layer(scene):
    """Refresh enabled UV checks after the active UV map changes."""
    if scene is None or not hasattr(scene, 'model_checker_state'):
        return
    addon = bpy.context.preferences.addons.get(__package__.split('.')[0])
    if addon is None or not any((
            addon.preferences.uv_show_stretch,
            addon.preferences.uv_show_checker,
            addon.preferences.uv_show_orientation,
    )):
        return

    from .model_checker import diagnostic
    state = scene.model_checker_state
    state.overlay_cache_dirty = True
    diagnostic.mark_full_refresh(state)
    diagnostic.start_refresh_timer()

# =========================================================================
# UV层独立专属缝合边管理器 (Per-UV-Layer Seams Manager)
# =========================================================================

class UVSeamsManager:
    """每个 UV 层独立专属缝合边的存储与切换引擎"""

    @staticmethod
    def get_current_seams(obj):
        """获取当前网格当前的缝合边索引列表"""
        if not obj or obj.type != 'MESH':
            return []
        me = obj.data
        if obj.mode == 'EDIT':
            bm = bmesh.from_edit_mesh(me)
            return [e.index for e in bm.edges if e.seam]
        else:
            return [e.index for e in me.edges if e.use_seam]

    @staticmethod
    def set_current_seams(obj, seam_indices):
        """将指定的缝合边索引应用到网格并即时刷新视口"""
        if not obj or obj.type != 'MESH':
            return
        me = obj.data
        seam_set = set(seam_indices)
        if obj.mode == 'EDIT':
            bm = bmesh.from_edit_mesh(me)
            for e in bm.edges:
                e.seam = (e.index in seam_set)
            bmesh.update_edit_mesh(me)
        else:
            for e in me.edges:
                e.use_seam = (e.index in seam_set)
            me.update()

    @classmethod
    def save_seams_for_uv(cls, obj, uv_name=None):
        """保存指定（或当前活动）UV 层的缝合边"""
        if not obj or obj.type != 'MESH' or not obj.data.uv_layers:
            return
        if uv_name is None:
            active_uv = obj.data.uv_layers.active
            if not active_uv:
                return
            uv_name = active_uv.name

        me = obj.data
        current_seams = cls.get_current_seams(obj)
        try:
            seams_dict = json.loads(me.get("_uv_seams_dict", "{}"))
        except Exception:
            seams_dict = {}

        seams_dict[uv_name] = current_seams
        me["_uv_seams_dict"] = json.dumps(seams_dict)

    @classmethod
    def load_seams_for_uv(cls, obj, uv_name=None):
        """载入指定（或当前活动）UV 层的专属缝合边"""
        if not obj or obj.type != 'MESH' or not obj.data.uv_layers:
            return
        if uv_name is None:
            active_uv = obj.data.uv_layers.active
            if not active_uv:
                return
            uv_name = active_uv.name

        me = obj.data
        try:
            seams_dict = json.loads(me.get("_uv_seams_dict", "{}"))
        except Exception:
            seams_dict = {}

        if uv_name in seams_dict:
            cls.set_current_seams(obj, seams_dict[uv_name])
        else:
            # 该层尚未记录过缝合边，将当前缝合边自动存为该层的初始数据
            current_seams = cls.get_current_seams(obj)
            seams_dict[uv_name] = current_seams
            me["_uv_seams_dict"] = json.dumps(seams_dict)

    @classmethod
    def switch_layer_with_seams(cls, obj, target_index):
        """切换 UV 层并自动换存专属缝合边"""
        if not obj or obj.type != 'MESH' or not obj.data.uv_layers:
            return
        layers = obj.data.uv_layers
        if not (0 <= target_index < len(layers)):
            return

        old_uv_name = layers.active.name if layers.active else None
        if old_uv_name and layers.active_index != target_index:
            cls.save_seams_for_uv(obj, old_uv_name)

        UVAutoSync.record_active_index(obj.name, target_index)
        layers.active_index = target_index

        new_uv_name = layers.active.name if layers.active else None
        if new_uv_name:
            cls.load_seams_for_uv(obj, new_uv_name)

    @classmethod
    def generate_seams_from_uv(cls, obj):
        """从当前活动 UV 层的岛边界自动生成专属缝合边"""
        if not obj or obj.type != 'MESH' or not obj.data.uv_layers:
            return 0
        me = obj.data
        is_edit = (obj.mode == 'EDIT')
        if is_edit:
            bm = bmesh.from_edit_mesh(me)
        else:
            bm = bmesh.new()
            bm.from_mesh(me)

        uv_lay = bm.loops.layers.uv.active
        if not uv_lay:
            if not is_edit:
                bm.free()
            return 0

        seam_count = 0
        for edge in bm.edges:
            if len(edge.link_faces) == 1:
                edge.seam = True
                seam_count += 1
            elif len(edge.link_faces) == 2:
                f1, f2 = edge.link_faces
                l1 = next((l for l in f1.loops if l.edge == edge), None)
                l2 = next((l for l in f2.loops if l.edge == edge), None)
                if not l1 or not l2:
                    continue
                v0, v1 = edge.verts
                uv1_v0 = l1[uv_lay].uv if l1.vert == v0 else l1.link_loop_next[uv_lay].uv
                uv1_v1 = l1[uv_lay].uv if l1.vert == v1 else l1.link_loop_next[uv_lay].uv
                uv2_v0 = l2[uv_lay].uv if l2.vert == v0 else l2.link_loop_next[uv_lay].uv
                uv2_v1 = l2[uv_lay].uv if l2.vert == v1 else l2.link_loop_next[uv_lay].uv

                if (uv1_v0 - uv2_v0).length > 1e-4 or (uv1_v1 - uv2_v1).length > 1e-4:
                    edge.seam = True
                    seam_count += 1
                else:
                    edge.seam = False
            else:
                edge.seam = True
                seam_count += 1

        if is_edit:
            bmesh.update_edit_mesh(me)
        else:
            bm.to_mesh(me)
            bm.free()
            me.update()

        cls.save_seams_for_uv(obj)
        return seam_count


# =========================================================================
# UV层自动同步引擎 (活动层变化时按面板范围同步活动/渲染层及专属缝合边)
# =========================================================================

class UVAutoSync:
    _last_active_index = {}
    _last_render_index = {}
    _is_syncing = False

    @classmethod
    def record_active_index(cls, obj_name, idx):
        cls._last_active_index[obj_name] = idx

    @classmethod
    def record_render_index(cls, obj_name, idx):
        cls._last_render_index[obj_name] = idx

    @classmethod
    def get_sync_targets(cls, context, active_obj=None, scene=None):
        scene = scene or context.scene
        props = getattr(scene, "um_props", None)
        selected_only = getattr(props, "uv_sync_selected_only", True)
        if selected_only:
            objects = context.selected_objects
        else:
            objects = scene.objects
        return [
            obj for obj in objects
            if obj.type == 'MESH' and obj != active_obj
        ]

    @classmethod
    def switch_layer_for_scope(cls, context, target_index):
        active_obj = context.active_object if context.active_object and context.active_object.type == 'MESH' else None
        targets = [active_obj] if active_obj else []
        targets.extend(cls.get_sync_targets(context, active_obj))

        count = 0
        cls._is_syncing = True
        try:
            for obj in targets:
                uv_layers = obj.data.uv_layers
                if 0 <= target_index < len(uv_layers):
                    UVSeamsManager.switch_layer_with_seams(obj, target_index)
                    cls.record_active_index(obj.name, uv_layers.active_index)
                    count += 1
        finally:
            cls._is_syncing = False
        if count:
            _refresh_uv_diagnostics_for_layer(context.scene)
        return count

    @classmethod
    def update_handler(cls, scene, depsgraph):
        if cls._is_syncing:
            return

        context = bpy.context
        active_obj = context.view_layer.objects.active
        if not active_obj or active_obj.type != 'MESH':
            return

        uv_layers = active_obj.data.uv_layers if active_obj.data else None
        if not uv_layers:
            return

        curr_active_idx = uv_layers.active_index
        prev_active_idx = cls._last_active_index.get(active_obj.name)

        # 检查当前渲染UV层
        curr_render_idx = None
        for i, l in enumerate(uv_layers):
            if l.active_render:
                curr_render_idx = i
                break
        prev_render_idx = cls._last_render_index.get(active_obj.name)

        cls._last_active_index[active_obj.name] = curr_active_idx
        cls._last_render_index[active_obj.name] = curr_render_idx

        # 检查是否发生索引变动
        has_active_change = (prev_active_idx is not None and prev_active_idx != curr_active_idx)
        has_render_change = (curr_render_idx is not None and prev_render_idx is not None and prev_render_idx != curr_render_idx)

        if not has_active_change and not has_render_change:
            return

        sync_targets = cls.get_sync_targets(context, active_obj, scene)

        cls._is_syncing = True
        try:
            # 1. 如果活动层在原生面板被切换，处理专属缝合边换存与多物体同步
            if has_active_change:
                old_layer_name = uv_layers[prev_active_idx].name if 0 <= prev_active_idx < len(uv_layers) else None
                if old_layer_name:
                    UVSeamsManager.save_seams_for_uv(active_obj, old_layer_name)
                new_layer_name = uv_layers[curr_active_idx].name if 0 <= curr_active_idx < len(uv_layers) else None
                if new_layer_name:
                    UVSeamsManager.load_seams_for_uv(active_obj, new_layer_name)

                for target_obj in sync_targets:
                    t_layers = target_obj.data.uv_layers
                    if t_layers and 0 <= curr_active_idx < len(t_layers):
                        UVSeamsManager.switch_layer_with_seams(target_obj, curr_active_idx)

            # 2. 同步渲染UV层
            if has_render_change:
                for target_obj in sync_targets:
                    t_layers = target_obj.data.uv_layers
                    if t_layers and 0 <= curr_render_idx < len(t_layers):
                        t_layers[curr_render_idx].active_render = True
        finally:
            cls._is_syncing = False

        if has_active_change:
            _refresh_uv_diagnostics_for_layer(scene)


@persistent
def uv_depsgraph_update_handler(scene, depsgraph):
    UVAutoSync.update_handler(scene, depsgraph)


# =========================================================================
# UV管理功能与操作符
# =========================================================================

class UV_OT_AddLayer(Operator):
    bl_idname = "uv.add_layer_pro"
    bl_label = "添加UV层"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        obj = context.object
        if obj and obj.type == 'MESH':
            UVSeamsManager.save_seams_for_uv(obj)
            layers = obj.data.uv_layers
            new_layer = layers.new(name=f"UVMap.{len(layers)+1}")
            layers.active_index = len(layers)-1
            UVSeamsManager.load_seams_for_uv(obj)
            sync_uv_layers(obj)
            UVAutoSync.record_active_index(obj.name, layers.active_index)
            _refresh_uv_diagnostics_for_layer(context.scene)
            set_uv_status(context, f"已新建 UV 层：{new_layer.name}")
        return {'FINISHED'}


class UV_OT_RemoveLayer(Operator):
    bl_idname = "uv.remove_layer_pro"
    bl_label = "删除UV层"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return context.object and context.object.type == 'MESH' and len(context.object.data.uv_layers) > 1

    def execute(self, context):
        obj = context.object
        layers = obj.data.uv_layers
        old_active_name = layers.active.name if layers.active else None
        layers.remove(layers.active)
        layers.active_index = min(layers.active_index, len(layers)-1)
        if old_active_name:
            try:
                d = json.loads(obj.data.get("_uv_seams_dict", "{}"))
                d.pop(old_active_name, None)
                obj.data["_uv_seams_dict"] = json.dumps(d)
            except Exception:
                pass
        UVSeamsManager.load_seams_for_uv(obj)
        sync_uv_layers(obj)
        UVAutoSync.record_active_index(obj.name, layers.active_index)
        _refresh_uv_diagnostics_for_layer(context.scene)
        set_uv_status(context, f"已删除 UV 层：{old_active_name or '当前层'}")
        return {'FINISHED'}


class UV_OT_SetActiveLayerDirect(Operator):
    bl_idname = "uv.set_active_layer_direct"
    bl_label = "切换当前UV层"
    bl_description = "按UV层管理面板设置的影响范围切换当前UV层并恢复专属缝合边"
    bl_options = {'REGISTER', 'UNDO'}

    layer_index: IntProperty()

    def execute(self, context):
        count = UVAutoSync.switch_layer_for_scope(context, self.layer_index)
        set_uv_status(context, f"已切换当前 UV 层：第 {self.layer_index + 1} 层（{count} 个物体）")
        if context.screen:
            for area in context.screen.areas:
                if area.type in {'IMAGE_EDITOR', 'VIEW_3D'}:
                    area.tag_redraw()
        return {'FINISHED'}


class UV_OT_SetRenderLayerDirect(Operator):
    bl_idname = "uv.set_render_layer_direct"
    bl_label = "切换渲染UV层"
    bl_description = "按UV层管理面板设置的影响范围切换渲染UV层"
    bl_options = {'REGISTER', 'UNDO'}

    layer_index: IntProperty()

    def execute(self, context):
        active_obj = context.active_object if context.active_object and context.active_object.type == 'MESH' else None
        targets = [active_obj] if active_obj else []
        targets.extend(UVAutoSync.get_sync_targets(context, active_obj))

        count = 0
        for obj in targets:
            uv_layers = obj.data.uv_layers
            if 0 <= self.layer_index < len(uv_layers):
                for index, layer in enumerate(uv_layers):
                    layer.active_render = (index == self.layer_index)
                UVAutoSync.record_render_index(obj.name, self.layer_index)
                count += 1

        if context.screen:
            for area in context.screen.areas:
                if area.type in {'IMAGE_EDITOR', 'VIEW_3D'}:
                    area.tag_redraw()
        set_uv_status(context, f"已切换渲染 UV 层：第 {self.layer_index + 1} 层（{count} 个物体）")
        return {'FINISHED'}


class UV_OT_SyncLayerSelection(Operator):
    bl_idname = "uv.sync_layer_selection_pro"
    bl_label = "同步选择UV层"
    bl_description = "将所有选中物体的当前UV层切换到此层并恢复专属缝合边"
    bl_options = {'REGISTER', 'UNDO'}

    layer_index: IntProperty()

    def execute(self, context):
        target_index = self.layer_index
        selected_objs = [obj for obj in context.selected_objects if obj.type == 'MESH']
        if not selected_objs and context.object and context.object.type == 'MESH':
            selected_objs = [context.object]

        for obj in selected_objs:
            uv_layers = obj.data.uv_layers
            if 0 <= target_index < len(uv_layers):
                UVSeamsManager.switch_layer_with_seams(obj, target_index)

        for area in context.screen.areas:
            if area.type in {'IMAGE_EDITOR', 'VIEW_3D'}:
                area.tag_redraw()

        set_uv_status(context, f"已将 {len(selected_objs)} 个物体切换到第 {target_index + 1} 层")
        return {'FINISHED'}


class UV_OT_SaveCurrentSeams(Operator):
    """手动将当前视图网格中的缝合边保存并绑定到当前活动 UV 层"""
    bl_idname = "uv.save_current_seams_pro"
    bl_label = "保存当前UV缝合边"
    bl_description = "将当前模型标记的缝合边显式保存到当前活动UV层"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        selected_objs = [obj for obj in context.selected_objects if obj.type == 'MESH']
        if not selected_objs and context.object and context.object.type == 'MESH':
            selected_objs = [context.object]

        for obj in selected_objs:
            UVSeamsManager.save_seams_for_uv(obj)

        self.report({'INFO'}, f"已保存 {len(selected_objs)} 个物体的当前UV专属缝合边")
        set_uv_status(context, f"已保存 {len(selected_objs)} 个物体当前 UV 层的缝合边")
        return {'FINISHED'}


class UV_OT_SeamsFromIslands(Operator):
    """将当前活动 UV 层的 UV 岛边界自动转化为缝合边并保存"""
    bl_idname = "uv.seams_from_islands_pro"
    bl_label = "当前UV转缝合边"
    bl_description = "根据当前活动UV层的UV岛边界自动标记缝合边并绑定到当前层"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        selected_objs = [obj for obj in context.selected_objects if obj.type == 'MESH']
        if not selected_objs and context.object and context.object.type == 'MESH':
            selected_objs = [context.object]

        total_seams = 0
        for obj in selected_objs:
            total_seams += UVSeamsManager.generate_seams_from_uv(obj)

        for area in context.screen.areas:
            if area.type in {'IMAGE_EDITOR', 'VIEW_3D'}:
                area.tag_redraw()

        self.report({'INFO'}, f"成功根据当前UV生成并保存了 {total_seams} 条缝合边")
        set_uv_status(context, f"已生成并保存 {total_seams} 条 UV 缝合边")
        return {'FINISHED'}


class UV_OT_ClearCurrentSeams(Operator):
    """清除当前活动 UV 层绑定的缝合边标记"""
    bl_idname = "uv.clear_current_seams_pro"
    bl_label = "清除当前缝合边"
    bl_description = "清除当前活动UV层绑定的全部缝合边"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        selected_objs = [obj for obj in context.selected_objects if obj.type == 'MESH']
        if not selected_objs and context.object and context.object.type == 'MESH':
            selected_objs = [context.object]

        for obj in selected_objs:
            UVSeamsManager.set_current_seams(obj, [])
            UVSeamsManager.save_seams_for_uv(obj)

        for area in context.screen.areas:
            if area.type in {'IMAGE_EDITOR', 'VIEW_3D'}:
                area.tag_redraw()

        self.report({'INFO'}, f"已清除 {len(selected_objs)} 个物体当前层的缝合边")
        set_uv_status(context, f"已清除 {len(selected_objs)} 个物体当前层的缝合边")
        return {'FINISHED'}


class UV_OT_SyncLayers(Operator):
    bl_idname = "uv.sync_layers_pro"
    bl_label = "同步UV层"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        sync_uv_layers(context.object)
        self.report({'INFO'}, f"已同步 {len(context.selected_objects)} 个物体")
        set_uv_status(context, f"已同步 {len(context.selected_objects)} 个物体的 UV 层")
        return {'FINISHED'}


class UV_OT_SelectMaxLayers(Operator):
    bl_idname = "uv.select_max_layers_pro"
    bl_label = "选择最大层物体"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        mesh_objs = [obj for obj in bpy.data.objects if obj.type == 'MESH']
        if not mesh_objs:
            self.report({'WARNING'}, "场景中没有网格物体")
            return {'CANCELLED'}

        max_layers = max(len(obj.data.uv_layers) for obj in mesh_objs)
        targets = [obj for obj in mesh_objs if len(obj.data.uv_layers) == max_layers]

        bpy.ops.object.select_all(action='DESELECT')
        for obj in targets:
            obj.select_set(True)

        if targets:
            context.view_layer.objects.active = targets[0]
            self.report({'INFO'}, f"选中 {len(targets)} 个{max_layers}层物体")
            set_uv_status(context, f"已选择 {len(targets)} 个具有 {max_layers} 层 UV 的物体")
        return {'FINISHED'}


def sync_uv_layers(src_obj):
    if not src_obj or src_obj.type != 'MESH':
        return

    src_data = src_obj.data
    src_layers = src_data.uv_layers
    target_count = len(src_layers)
    src_active_idx = src_layers.active_index

    for obj in bpy.context.selected_objects:
        if obj == src_obj or obj.type != 'MESH':
            continue

        with bpy.context.temp_override(active_object=obj):
            dst_layers = obj.data.uv_layers

            while len(dst_layers) < target_count:
                dst_layers.new(name=src_layers[len(dst_layers)].name)

            while len(dst_layers) > target_count and len(dst_layers) > 1:
                dst_layers.remove(dst_layers[-1])

            for idx, dst_layer in enumerate(dst_layers):
                if idx < len(src_layers):
                    dst_layer.name = src_layers[idx].name

            if dst_layers:
                dst_layers.active_index = min(src_active_idx, len(dst_layers)-1)


def get_uv_layer_mismatches(context):
    """Return UV layer indices whose presence or names differ across selected meshes."""
    selected_objects = [
        obj for obj in context.selected_objects
        if obj.type == 'MESH'
    ]
    if len(selected_objects) < 2:
        return {}

    max_layer_count = max(len(obj.data.uv_layers) for obj in selected_objects)
    mismatches = {}

    for index in range(max_layer_count):
        names = [
            obj.data.uv_layers[index].name
            for obj in selected_objects
            if index < len(obj.data.uv_layers)
        ]
        has_missing_layer = len(names) != len(selected_objects)
        has_different_names = len(set(names)) > 1

        if has_missing_layer and has_different_names:
            mismatches[index] = "部分物体缺失且名称不同"
        elif has_missing_layer:
            mismatches[index] = "部分物体缺失"
        elif has_different_names:
            mismatches[index] = "名称不同"

    return mismatches


def get_uv_layer_list_source(context, active_obj):
    """Use a selected mesh with the most UV layers to expose missing rows in the UI list."""
    selected_objects = [
        obj for obj in context.selected_objects
        if obj.type == 'MESH'
    ]
    if not selected_objects:
        return active_obj

    max_layer_count = max(len(obj.data.uv_layers) for obj in selected_objects)
    if active_obj in selected_objects and len(active_obj.data.uv_layers) == max_layer_count:
        return active_obj

    return next(
        obj for obj in selected_objects
        if len(obj.data.uv_layers) == max_layer_count
    )


class UV_UL_LayersList(UIList):
    bl_idname = "UV_UL_LayersListPro"

    def draw_item(self, context, layout, data, item, icon, active_data, active_propname, index):
        row = layout.row(align=True)
        mismatch_reason = get_uv_layer_mismatches(context).get(index)

        active_obj = context.object
        active_layers = active_obj.data.uv_layers if active_obj and active_obj.type == 'MESH' else None
        active_item = active_layers[index] if active_layers and index < len(active_layers) else None
        is_active = active_item is not None and index == active_data.active_index

        if active_item is None:
            split = row.split(factor=0.58, align=True)
            op = split.operator(
                "uv.set_active_layer_direct",
                text=f"第 {index + 1} 层",
                icon='RADIOBUT_OFF',
                emboss=False
            )
            op.layer_index = index

            status_row = split.row(align=True)
            status_row.alert = True
            status_row.label(text="部分缺失")
            row.label(text="", icon='BLANK1')
            return

        selector = row.operator(
            "uv.set_active_layer_direct",
            text="",
            icon='RADIOBUT_ON' if is_active else 'RADIOBUT_OFF',
            depress=is_active,
            emboss=False
        )
        selector.layer_index = index

        if mismatch_reason:
            split = row.split(factor=0.58, align=True)
            name_layout = split
            short_reason = {
                "部分物体缺失": "部分缺失",
                "部分物体缺失且名称不同": "缺失且异名",
            }.get(mismatch_reason, mismatch_reason)
        else:
            name_layout = row
            short_reason = None

        name_layout.prop(active_item, "name", text="", emboss=False)

        if short_reason:
            status_row = split.row(align=True)
            status_row.alert = True
            status_row.label(text=short_reason)

        # 渲染层相机图标
        render_icon = 'RESTRICT_RENDER_OFF' if active_item.active_render else 'RESTRICT_RENDER_ON'
        render_op = row.operator(
            "uv.set_render_layer_direct",
            text="",
            icon=render_icon,
            depress=active_item.active_render,
            emboss=False
        )
        render_op.layer_index = index


# =========================================================================
# UV复制粘贴功能
# =========================================================================

def _is_uv_loop_selected(loop, uv_layer):
    """Read UV selection from BMLoop, with legacy BMLoopUV fallbacks."""
    if any(getattr(loop, attribute, False)
           for attribute in ('uv_select_vert', 'uv_select_edge')):
        return True
    loop_uv = loop[uv_layer]
    return any(
        getattr(loop_uv, attribute, False)
        for attribute in ('select', 'select_edge')
    )


def _active_bmesh_uv_layer(obj, bm):
    """Get the BMesh UV layer corresponding to the object's active UV map."""
    active_uv = obj.data.uv_layers.active
    if active_uv is None:
        return None
    return bm.loops.layers.uv.get(active_uv.name)


def _uv_faces_share_island(face_a, face_b, edge, uv_layer):
    loop_a = next((loop for loop in face_a.loops if loop.edge == edge), None)
    loop_b = next((loop for loop in face_b.loops if loop.edge == edge), None)
    if loop_a is None or loop_b is None:
        return False

    uv_a = {
        loop_a.vert: loop_a[uv_layer].uv,
        loop_a.link_loop_next.vert: loop_a.link_loop_next[uv_layer].uv,
    }
    uv_b = {
        loop_b.vert: loop_b[uv_layer].uv,
        loop_b.link_loop_next.vert: loop_b.link_loop_next[uv_layer].uv,
    }
    return all((uv_a[vert] - uv_b[vert]).length < 1e-6 for vert in edge.verts)


def _selected_uv_islands(bm, uv_layer, use_uv_select_sync, mesh_select_mode):
    visible_faces = [face for face in bm.faces if not face.hide]
    seed_faces = set()
    for face in visible_faces:
        if use_uv_select_sync and mesh_select_mode[2]:
            face_selected = face.select
        elif use_uv_select_sync and mesh_select_mode[1]:
            face_selected = all(loop.edge.select for loop in face.loops)
        elif use_uv_select_sync and mesh_select_mode[0]:
            face_selected = all(loop.vert.select for loop in face.loops)
        else:
            face_selected = any(
                _is_uv_loop_selected(loop, uv_layer) for loop in face.loops
            )
        if face_selected:
            seed_faces.add(face)

    if not seed_faces:
        return []

    adjacent = {face: set() for face in visible_faces}
    for edge in bm.edges:
        linked_faces = [face for face in edge.link_faces if not face.hide]
        for index, face_a in enumerate(linked_faces):
            for face_b in linked_faces[index + 1:]:
                if _uv_faces_share_island(face_a, face_b, edge, uv_layer):
                    adjacent[face_a].add(face_b)
                    adjacent[face_b].add(face_a)

    islands = []
    unvisited_seeds = set(seed_faces)
    while unvisited_seeds:
        seed = unvisited_seeds.pop()
        island_faces = {seed}
        stack = [seed]
        while stack:
            face = stack.pop()
            for neighbor in adjacent[face] - island_faces:
                island_faces.add(neighbor)
                stack.append(neighbor)
        unvisited_seeds.difference_update(island_faces)
        islands.append(sorted(island_faces, key=lambda face: face.index))
    return islands


class UV_OT_CopyActiveLayer(Operator):
    bl_idname = "uv.copy_active_layer_pro"
    bl_label = "复制UV层"
    bl_description = "编辑模式下有选中的UV岛时只复制这些岛；未选中UV岛时复制完整UV层"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        if not hasattr(context.scene, 'um_props'):
            self.report({'ERROR'}, "场景缺少um_props属性")
            return {'CANCELLED'}

        original_mode = context.mode

        # 获取所有选中的网格物体
        selected_objs = [obj for obj in context.selected_objects if obj.type == 'MESH']
        if not selected_objs and context.object and context.object.type == 'MESH':
            selected_objs = [context.object]

        if not selected_objs:
            self.report({'ERROR'}, "请先选择至少一个网格物体")
            return {'CANCELLED'}

        copied_by_name = {}
        primary_data = None
        active_obj = context.view_layer.objects.active

        total_copied_faces = 0
        total_copied_islands = 0
        total_copied_objs = 0
        any_selected_islands = False

        for obj in selected_objs:
            uv_layer = obj.data.uv_layers.active
            if not uv_layer:
                continue

            mesh = obj.data
            is_in_edit = (obj.mode == 'EDIT')
            
            if is_in_edit:
                bm = bmesh.from_edit_mesh(mesh)
            else:
                bm = bmesh.new()
                bm.from_mesh(mesh)

            bm.faces.ensure_lookup_table()
            bm.faces.index_update()
            bm.verts.index_update()
            uv_layer_bm = _active_bmesh_uv_layer(obj, bm)
            if not uv_layer_bm:
                if not is_in_edit:
                    bm.free()
                continue

            selected_islands = []
            if is_in_edit:
                selected_islands = _selected_uv_islands(
                    bm,
                    uv_layer_bm,
                    getattr(context.tool_settings, 'use_uv_select_sync', False),
                    tuple(context.tool_settings.mesh_select_mode),
                )

            is_partial = bool(selected_islands)
            if is_partial:
                any_selected_islands = True
                faces_to_record = sorted(
                    {face for island in selected_islands for face in island},
                    key=lambda face: face.index,
                )
                total_copied_islands += len(selected_islands)
            else:
                faces_to_record = list(bm.faces)

            face_data = {}
            if is_partial:
                for f in faces_to_record:
                    face_data[f.index] = {
                        'uv': [tuple(l[uv_layer_bm].uv) for l in f.loops],
                        'pin_uv': [l[uv_layer_bm].pin_uv for l in f.loops],
                        'verts': [l.vert.index for l in f.loops],
                    }
                uv_data = []
                pin_uv = []
            else:
                all_loops = [loop for face in bm.faces for loop in face.loops]
                uv_data = [tuple(loop[uv_layer_bm].uv) for loop in all_loops]
                pin_uv = [loop[uv_layer_bm].pin_uv for loop in all_loops]

            if not is_in_edit:
                bm.free()

            obj_data_dict = {
                'obj_name': obj.name,
                'mesh_name': obj.data.name,
                'vertex_count': len(obj.data.vertices),
                'loop_count': len(obj.data.loops),
                'face_count': len(faces_to_record),
                'is_partial': is_partial,
                'island_count': len(selected_islands) if is_partial else 0,
                'face_data': face_data,
                'uv': uv_data,
                'pin_uv': pin_uv
            }

            copied_by_name[obj.name] = obj_data_dict
            total_copied_objs += 1
            total_copied_faces += len(face_data)

            if obj == active_obj or primary_data is None:
                primary_data = obj_data_dict

        if total_copied_objs == 0:
            self.report({'WARNING'}, "选中的物体均无激活UV层")
            return {'CANCELLED'}

        payload = {
            'by_name': copied_by_name,
            'primary': primary_data,
            'is_partial': any_selected_islands,
            'mesh_name': primary_data['mesh_name'],
            'vertex_count': primary_data['vertex_count'],
            'loop_count': primary_data['loop_count'],
            'uv': primary_data['uv'],
            'pin_uv': primary_data['pin_uv']
        }

        context.scene.um_props.copied_uv_data = json.dumps(payload)

        if any_selected_islands:
            self.report(
                {'INFO'},
                f"已复制 {total_copied_islands} 个选中 UV 岛（共 {total_copied_faces} 个面）",
            )
            set_uv_status(context, f"已复制 {total_copied_islands} 个选中 UV 岛")
        else:
            self.report({'INFO'}, f"已完整复制 {total_copied_objs} 个物体的当前UV层数据")
            set_uv_status(context, f"已复制 {total_copied_objs} 个物体的当前 UV 层")
        return {'FINISHED'}


class UV_OT_PasteToActiveLayer(Operator):
    bl_idname = "uv.paste_to_active_layer_pro"
    bl_label = "粘贴UV层"
    bl_description = "按复制时记录的范围粘贴UV；局部复制只粘贴对应UV岛，整层复制则粘贴整层"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return hasattr(context.scene, 'um_props') and hasattr(context.scene.um_props, 'copied_uv_data') and bool(context.scene.um_props.copied_uv_data)

    def execute(self, context):
        original_mode = context.mode

        try:
            copied_json = context.scene.um_props.copied_uv_data
            if not copied_json:
                self.report({'ERROR'}, "无复制的UV数据")
                return {'CANCELLED'}

            payload = json.loads(copied_json)
            by_name = payload.get('by_name', {})
            primary = payload.get('primary') or payload

            selected_objs = [obj for obj in context.selected_objects if obj.type == 'MESH']
            if not selected_objs and context.object and context.object.type == 'MESH':
                selected_objs = [context.object]

            if not selected_objs:
                self.report({'WARNING'}, "未选择网格物体")
                return {'CANCELLED'}

            active_obj = context.view_layer.objects.active
            processed = 0
            partial_pasted = False
            pasted_island_count = 0

            for obj in selected_objs:
                mesh = obj.data
                loop_cnt = len(mesh.loops)
                vert_cnt = len(mesh.vertices)

                # 1. 优先按物体名字匹配专属复制的 UV 数据
                data_to_use = by_name.get(obj.name)

                # 2. 若名字未匹配，尝试按 primary 匹配拓扑
                if not data_to_use and primary:
                    if primary.get('loop_count') == loop_cnt and primary.get('vertex_count') == vert_cnt:
                        data_to_use = primary

                # 3. 若仍未匹配，在 by_name 中寻找拓扑匹配的任意数据
                if not data_to_use and by_name:
                    for name, d in by_name.items():
                        if d.get('loop_count') == loop_cnt and d.get('vertex_count') == vert_cnt:
                            data_to_use = d
                            break

                if not data_to_use:
                    self.report({'WARNING'}, f"拓扑不匹配或未找到对应数据：{obj.name}")
                    continue

                if (data_to_use.get('vertex_count') != vert_cnt
                        or data_to_use.get('loop_count') != loop_cnt):
                    self.report({'WARNING'}, f"拓扑不匹配，已跳过：{obj.name}")
                    continue

                is_in_edit = (obj.mode == 'EDIT')
                if is_in_edit:
                    bm = bmesh.from_edit_mesh(mesh)
                else:
                    bm = bmesh.new()
                    bm.from_mesh(mesh)

                bm.faces.ensure_lookup_table()
                bm.faces.index_update()
                bm.verts.index_update()
                is_partial = bool(data_to_use.get('is_partial')
                                  and 'face_data' in data_to_use)
                partial_faces = []
                if is_partial:
                    face_data = data_to_use['face_data']
                    for f_idx_str, f_info in face_data.items():
                        try:
                            f_idx = int(f_idx_str)
                        except (TypeError, ValueError):
                            partial_faces = []
                            break
                        if not (0 <= f_idx < len(bm.faces)):
                            partial_faces = []
                            break
                        face = bm.faces[f_idx]
                        uv_list = f_info.get('uv', [])
                        pin_list = f_info.get('pin_uv', [])
                        vert_indices = f_info.get('verts')
                        if (len(face.loops) != len(uv_list)
                                or (pin_list and len(pin_list) != len(uv_list))
                                or (vert_indices is not None
                                    and [loop.vert.index for loop in face.loops]
                                    != vert_indices)):
                            partial_faces = []
                            break
                        partial_faces.append((face, uv_list, pin_list))
                    if not partial_faces:
                        if not is_in_edit:
                            bm.free()
                        self.report({'WARNING'}, f"复制的 UV 岛无法对应到目标拓扑，已跳过：{obj.name}")
                        continue
                else:
                    if (len(data_to_use.get('uv', [])) != loop_cnt
                            or len(data_to_use.get('pin_uv', [])) != loop_cnt):
                        if not is_in_edit:
                            bm.free()
                        self.report({'WARNING'}, f"复制的 UV 数据与目标拓扑不匹配，已跳过：{obj.name}")
                        continue

                active_uv = obj.data.uv_layers.active
                uv_layer = _active_bmesh_uv_layer(obj, bm)
                if not uv_layer:
                    if active_uv is not None:
                        if not is_in_edit:
                            bm.free()
                        self.report({'WARNING'}, f"找不到当前活动 UV 层：{obj.name}")
                        continue
                    uv_layer = bm.loops.layers.uv.new("UVMap")

                # 局部复制时只应用剪贴板记录的 UV 岛，不检查粘贴时的当前选择。
                if is_partial:
                    partial_pasted = True
                    pasted_island_count += int(data_to_use.get('island_count', 0))
                    for face, uv_list, pin_list in partial_faces:
                        for loop_i, (loop, uv_val) in enumerate(zip(face.loops, uv_list)):
                            loop[uv_layer].uv = Vector(uv_val)
                            if loop_i < len(pin_list):
                                loop[uv_layer].pin_uv = pin_list[loop_i]
                else:
                    # 全层复制粘贴
                    loops = [loop for face in bm.faces for loop in face.loops]
                    if len(loops) == len(data_to_use['uv']):
                        for loop, uv_val, pin_val in zip(loops, data_to_use['uv'], data_to_use['pin_uv']):
                            loop[uv_layer].uv = Vector(uv_val)
                            loop[uv_layer].pin_uv = pin_val

                if is_in_edit:
                    bmesh.update_edit_mesh(mesh)
                else:
                    bm.to_mesh(mesh)
                    bm.free()
                    mesh.update()

                processed += 1

            for area in context.screen.areas:
                if area.type in {'IMAGE_EDITOR', 'VIEW_3D'}:
                    area.tag_redraw()

            if partial_pasted:
                message = (
                    f"已按复制时记录的 {pasted_island_count} 个 UV 岛粘贴到 {processed} 个物体"
                    if pasted_island_count else
                    f"已按复制时记录的局部 UV 数据粘贴到 {processed} 个物体"
                )
                self.report({'INFO'}, message)
                set_uv_status(context, message)
            else:
                self.report({'INFO'}, f"成功粘贴到 {processed} 个物体的当前UV层")
                set_uv_status(context, f"已粘贴 UV 到 {processed} 个物体")
            return {'FINISHED'}

        except Exception as e:
            self.report({'ERROR'}, f"粘贴失败: {str(e)}")
            import traceback
            traceback.print_exc()
            return {'CANCELLED'}


# =========================================================================
# 注册与注销
# =========================================================================

classes = (
    UVOperationStatus,
    UV_OT_HardSurfaceAuto,
    UV_OT_AddLayer,
    UV_OT_RemoveLayer,
    UV_OT_SyncLayers,
    UV_OT_SelectMaxLayers,
    UV_OT_SetActiveLayerDirect,
    UV_OT_SetRenderLayerDirect,
    UV_OT_SyncLayerSelection,
    UV_UL_LayersList,
    UV_OT_CopyActiveLayer,
    UV_OT_PasteToActiveLayer,
    UV_OT_SaveCurrentSeams,
    UV_OT_SeamsFromIslands,
    UV_OT_ClearCurrentSeams,
)


def _registered_classes_named(cls):
    """Return registered versions of a class, including older reload copies."""
    registered_classes = []
    if getattr(cls, "is_registered", False):
        registered_classes.append(cls)
    for base in cls.__bases__:
        for candidate in base.__subclasses__():
            if (candidate.__name__ == cls.__name__
                    and candidate.__module__ == cls.__module__
                    and getattr(candidate, "is_registered", False)
                    and candidate not in registered_classes):
                registered_classes.append(candidate)
    return registered_classes


def _remove_registered_classes():
    """Remove UV manager RNA classes left behind by a partial add-on reload."""
    if hasattr(bpy.types.Scene, "um_uv_operation_status"):
        del bpy.types.Scene.um_uv_operation_status
    for cls in reversed(classes):
        for registered in _registered_classes_named(cls):
            bpy.utils.unregister_class(registered)


def register():
    for cls in classes:
        registered_classes = _registered_classes_named(cls)
        if (not getattr(cls, "is_registered", False)
                and registered_classes):
            _remove_registered_classes()
            break
    for cls in classes:
        if not getattr(cls, "is_registered", False):
            bpy.utils.register_class(cls)
    if not hasattr(bpy.types.Scene, "um_uv_operation_status"):
        bpy.types.Scene.um_uv_operation_status = PointerProperty(
            type=UVOperationStatus,
            options={'SKIP_SAVE'}
        )

    if uv_depsgraph_update_handler not in bpy.app.handlers.depsgraph_update_post:
        bpy.app.handlers.depsgraph_update_post.append(uv_depsgraph_update_handler)
    UVAutoSync._last_active_index.clear()
    UVAutoSync._last_render_index.clear()


def unregister():
    if uv_depsgraph_update_handler in bpy.app.handlers.depsgraph_update_post:
        bpy.app.handlers.depsgraph_update_post.remove(uv_depsgraph_update_handler)
    _remove_registered_classes()
