import bpy
import time
import json
import math
import bmesh
from bpy.types import PropertyGroup, Operator
from bpy.props import (
    StringProperty, IntProperty, FloatProperty,
    PointerProperty, CollectionProperty, BoolProperty, EnumProperty
)
from bpy.app.handlers import persistent

# 状态管理器
class StateManager:
    _instance = None
    
    def __init__(self):
        self.last_click = {"layer": 0, "mat": 0}
        self.last_target = {"layer": -1, "mat": ""}
        self.pending_click = None
    
    @classmethod
    def get(cls):
        if not cls._instance:
            cls._instance = cls()
        return cls._instance

# 工具函数
def select_material_objects_by_name(mat_name):
    """根据材质名称选择物体"""
    if bpy.context.mode != 'OBJECT':
        bpy.ops.object.mode_set(mode='OBJECT')
    
    targets = []
    for obj in bpy.data.objects:
        if obj.type == 'MESH' and obj.visible_get():
            for slot in obj.material_slots:
                if slot.material and slot.material.name == mat_name:
                    targets.append(obj)
                    break
    
    bpy.ops.object.select_all(action='DESELECT')
    for obj in targets:
        obj.select_set(True)
    
    if targets:
        bpy.context.view_layer.objects.active = targets[0]

# 材质列表项
class MaterialListItem(PropertyGroup):
    """存储材质列表项的属性组"""
    material: PointerProperty(type=bpy.types.Material)

# 插件属性组
class UMProperties(PropertyGroup):
    copied_uv_data: StringProperty(
        name="Copied UV Data",
        description="JSON格式的UV层数据",
        default="",
        update=lambda self, context: self._validate_uv_data(context)
    )
    
    def _validate_uv_data(self, context):
        if self.copied_uv_data:
            try:
                data = json.loads(self.copied_uv_data)
                if not all(k in data for k in ('uv','pin_uv')):
                    self.copied_uv_data = ""
            except:
                self.copied_uv_data = ""

    edit_mode_selection: BoolProperty(default=False)
    selected_material_name: StringProperty(
        name="Selected Material Name",
        default="",
        description="当前选中的材质名称"
    )
    selected_material_names: StringProperty(
        name="Selected Materials",
        default="",
        description="分号分隔的选中材质名称"
    )
    max_material_rows: IntProperty(default=3, min=1, max=20)
    material_list_index: IntProperty()
    material_collection: CollectionProperty(type=MaterialListItem)
    uv_layout_active: BoolProperty(default=False)
    uv_sync_selected_only: BoolProperty(
        name="仅影响选中模型",
        description="开启时切换当前/渲染 UV 层只影响选中模型；关闭时影响当前场景全部网格模型",
        default=True
    )
    global_sync_active: BoolProperty(
        name="全局同步状态",
        default=False,
        description="控制是否启用全局材质同步"
    )

_SELECTED_MAT_DEBOUNCE_SECONDS = 0.08
_selected_mat_due = 0.0
_last_material_list_state = None


def _tag_view3d_ui_redraw():
    wm = getattr(bpy.context, 'window_manager', None)
    if wm is None:
        return
    for window in wm.windows:
        screen = getattr(window, 'screen', None)
        if screen is None:
            continue
        for area in screen.areas:
            if area.type == 'VIEW_3D':
                for region in area.regions:
                    if region.type == 'UI':
                        region.tag_redraw()


def _compute_selected_material(context):
    um_props = getattr(getattr(context, 'scene', None), 'um_props', None)
    if um_props is None:
        return

    if context.mode != 'EDIT_MESH' or not context.selected_objects:
        if um_props.edit_mode_selection:
            um_props.edit_mode_selection = False
        if um_props.selected_material_names:
            um_props.selected_material_names = ""
        return

    if not um_props.edit_mode_selection:
        um_props.edit_mode_selection = True

    current_selected = set()
    for obj in context.selected_objects:
        if obj.type != 'MESH' or obj.data is None or not obj.material_slots:
            continue
        total_face_sel = getattr(obj.data, 'total_face_sel', -1)
        if total_face_sel == 0:
            continue
        slot_mats = [slot.material for slot in obj.material_slots]
        slot_count = len(slot_mats)
        if slot_count == 1:
            mat = slot_mats[0]
            if mat is not None and total_face_sel > 0:
                current_selected.add(mat.name)
                continue
        unique_slot_names = {m.name for m in slot_mats if m is not None}
        if not unique_slot_names or unique_slot_names.issubset(current_selected):
            continue
        try:
            bm = bmesh.from_edit_mesh(obj.data)
            for face in bm.faces:
                if not face.select:
                    continue
                mat_idx = face.material_index
                if 0 <= mat_idx < slot_count:
                    mat = slot_mats[mat_idx]
                    if mat is not None:
                        current_selected.add(mat.name)
                        if unique_slot_names.issubset(current_selected):
                            break
        except Exception:
            pass

    new_selected = ";".join(sorted(current_selected))
    if um_props.selected_material_names != new_selected:
        um_props.selected_material_names = new_selected
        _tag_view3d_ui_redraw()


def _deferred_selected_material_update():
    now = time.monotonic()
    remaining = _selected_mat_due - now
    if remaining > 0.005:
        return remaining
    context = bpy.context
    if context is not None and getattr(context, 'scene', None) is not None:
        _compute_selected_material(context)
    return None


def _cancel_selected_material_timer():
    if bpy.app.timers.is_registered(_deferred_selected_material_update):
        bpy.app.timers.unregister(_deferred_selected_material_update)


# 更新选中材质（编辑模式多面高亮）
@persistent
def update_selected_material(scene, depsgraph=None):
    global _selected_mat_due
    context = bpy.context
    if not hasattr(context, 'scene') or not context.scene:
        return
    if not hasattr(context.scene, 'um_props'):
        return

    if context.mode != 'EDIT_MESH' or not context.selected_objects:
        _cancel_selected_material_timer()
        _compute_selected_material(context)
        return

    if depsgraph is None or bpy.app.background:
        _compute_selected_material(context)
        return

    needs_bmesh_scan = False
    for obj in context.selected_objects:
        if obj.type != 'MESH' or obj.data is None or not obj.material_slots:
            continue
        total_face_sel = getattr(obj.data, 'total_face_sel', -1)
        if total_face_sel == 0:
            continue
        if len(obj.material_slots) > 1 or total_face_sel < 0:
            needs_bmesh_scan = True
            break

    if not needs_bmesh_scan:
        _cancel_selected_material_timer()
        _compute_selected_material(context)
        return

    _selected_mat_due = time.monotonic() + _SELECTED_MAT_DEBOUNCE_SECONDS
    if not bpy.app.timers.is_registered(_deferred_selected_material_update):
        bpy.app.timers.register(
            _deferred_selected_material_update,
            first_interval=_SELECTED_MAT_DEBOUNCE_SECONDS,
        )

# 重置并刷新材质信息函数 (文件打开事件)
@persistent
def reset_material_info(filepath=None, scene=None):
    global _last_material_list_state
    _last_material_list_state = None
    _cancel_selected_material_timer()
    context = bpy.context
    if not hasattr(context, 'scene') or not context.scene:
        return
    if hasattr(context.scene, 'um_props'):
        props = context.scene.um_props
        props.material_collection.clear()
        props.selected_material_names = ""
        props.material_list_index = 0

    update_material_list_handler(context.scene)

def _is_uv_preview_material(material):
    # The reserved name also covers previews recovered from pre-tag versions.
    return bool(material.get('uvmm_native_preview', False)) or material.name.startswith('.UVMM Material Preview')


def _has_temporary_checker_node(material):
    tree = getattr(material, 'node_tree', None)
    if tree is None:
        return False
    for node in tree.nodes:
        if node.get('uvmm_checker_shader') or node.get('uvmm_workbench_checker'):
            return True
    return False


def _model_checker_busy(scene):
    if scene is not None and hasattr(scene, 'model_checker_state'):
        mc_state = scene.model_checker_state
        if getattr(mc_state, 'refresh_in_progress', False):
            return True
    try:
        from .model_checker import overlay as mc_overlay
        if getattr(mc_overlay, '_SUSPENDED', False):
            return True
    except Exception:
        pass
    return False


# 更新材质列表及自动调度缩略图生成与刷新
@persistent
def update_material_list_handler(scene=None, depsgraph=None):
    global _last_material_list_state
    context = bpy.context
    if not hasattr(context, 'scene') or not context.scene:
        return
    if not hasattr(context.scene, 'um_props'):
        return
    props = context.scene.um_props
    mc_busy = _model_checker_busy(context.scene)
    has_mat_update = False

    # 若 depsgraph 存在更新，检查材质或着色器变动，主动触发缩略图后台重载
    # 注意：UV 综合检查刷新材质节点或撤销/保存期间严禁触发后台 preview.reload()，
    # 否则会与主线程节点改动/撤销内存释放竞态导致 Blender 闪退。
    if depsgraph and not mc_busy:
        managed_materials = None
        refreshed = set()
        for update in depsgraph.updates:
            if isinstance(update.id, bpy.types.Material):
                has_mat_update = True
                # Never start preview jobs on evaluated IDs or transient UV
                # diagnostic shaders that can disappear on operator redo.
                material = update.id.original or update.id
                if (_is_uv_preview_material(material)
                        or _has_temporary_checker_node(material)
                        or material in refreshed):
                    continue
                refreshed.add(material)
                try:
                    preview = material.preview
                    if preview is None:
                        if managed_materials is None:
                            managed_materials = {
                                item.material for item in props.material_collection
                                if item.material is not None
                            }
                        if material in managed_materials:
                            preview = material.preview_ensure()
                    if preview is not None:
                        preview.reload()
                except (AttributeError, ReferenceError, RuntimeError):
                    pass

    # 优先收集选中物体的材质，若无多选则读取活动物体材质
    scan_objs = [o for o in context.selected_objects if o.type == 'MESH']
    active_obj = context.active_object
    if not scan_objs and active_obj and active_obj.type == 'MESH':
        scan_objs = [active_obj]

    slot_ptrs = tuple(
        slot.material.as_pointer()
        for obj in scan_objs
        for slot in obj.material_slots
        if slot.material is not None
    )
    curr_len = len(props.material_collection)
    state_sig = (
        context.scene.as_pointer(),
        active_obj.as_pointer() if active_obj is not None else 0,
        tuple(obj.as_pointer() for obj in scan_objs),
        slot_ptrs,
        curr_len,
    )
    if depsgraph is not None and not has_mat_update and _last_material_list_state == state_sig:
        return

    managed_materials = {item.material for item in props.material_collection if item.material is not None}
    materials = set()
    for obj in scan_objs:
        for slot in obj.material_slots:
            if slot.material:
                if not _is_uv_preview_material(slot.material):
                    materials.add(slot.material)

    new_materials = sorted(materials, key=lambda x: x.name)

    need_update = (curr_len != len(new_materials))
    if not need_update:
        for i, mat in enumerate(new_materials):
            if props.material_collection[i].material != mat:
                need_update = True
                break

    if need_update:
        props.material_collection.clear()
        for mat in new_materials:
            item = props.material_collection.add()
            item.material = mat
            if (not mc_busy
                    and mat not in managed_materials
                    and mat.preview is None
                    and not _has_temporary_checker_node(mat)):
                try:
                    mat.preview_ensure()
                except (AttributeError, ReferenceError, RuntimeError):
                    pass

    _last_material_list_state = (
        state_sig[0],
        state_sig[1],
        state_sig[2],
        state_sig[3],
        len(props.material_collection),
    )

_material_enum_cache = []

def get_scene_materials_items(self, context):
    global _material_enum_cache
    items = []
    if context:
        for i, mat in enumerate(bpy.data.materials):
            if _is_uv_preview_material(mat):
                continue
            prev = mat.preview
            icon_id = prev.icon_id if prev else 0
            items.append((mat.name, mat.name, f"选择材质: {mat.name}", icon_id, i))
    if not items:
        items.append(("NONE", "无材质", "当前场景无材质", 0, 0))
    _material_enum_cache = items
    return _material_enum_cache

def _update_source_mat_from_enum(self, context):
    name = getattr(self, "um_source_mat_enum", "")
    if name and name != "NONE" and name in bpy.data.materials:
        if self.um_source_material != bpy.data.materials[name]:
            self.um_source_material = bpy.data.materials[name]
    else:
        if self.um_source_material is not None:
            self.um_source_material = None

def _update_source_mat_from_ptr(self, context):
    mat = self.um_source_material
    if mat and mat.name in bpy.data.materials:
        if getattr(self, "um_source_mat_enum", "") != mat.name:
            try:
                self.um_source_mat_enum = mat.name
            except Exception:
                pass

# 注册函数
def _registered_addon_class(cls):
    if getattr(cls, "is_registered", False):
        return cls
    for base in cls.__bases__:
        for registered in base.__subclasses__():
            if (registered.__name__ != cls.__name__
                    or not getattr(registered, "is_registered", False)):
                continue
            if getattr(registered, "__module__", None) != cls.__module__:
                raise RuntimeError(
                    f"Blender 中已存在同名类 {cls.__name__}，但它不属于当前插件"
                )
            return registered
    return None


def _register_class_once(cls):
    registered = _registered_addon_class(cls)
    if registered is not None:
        return registered
    bpy.utils.register_class(cls)
    return cls


def register():
    _register_class_once(MaterialListItem)
    properties_cls = _register_class_once(UMProperties)

    if not hasattr(bpy.types.Scene, 'um_props'):
        bpy.types.Scene.um_props = PointerProperty(type=properties_cls)
    if not hasattr(bpy.types.Scene, 'um_source_mat_enum'):
        bpy.types.Scene.um_source_mat_enum = EnumProperty(
            items=get_scene_materials_items,
            name="选择材质",
            description="选择材质",
            update=_update_source_mat_from_enum
        )
    if not hasattr(bpy.types.Scene, 'um_source_material'):
        bpy.types.Scene.um_source_material = PointerProperty(
            type=bpy.types.Material,
            name="选择材质",
            description="选择材质",
            update=_update_source_mat_from_ptr
        )
    if not hasattr(bpy.types.Scene, 'uv_layout_active'):
        bpy.types.Scene.uv_layout_active = BoolProperty(default=False)

    if update_selected_material not in bpy.app.handlers.depsgraph_update_post:
        bpy.app.handlers.depsgraph_update_post.append(update_selected_material)
    if update_material_list_handler not in bpy.app.handlers.depsgraph_update_post:
        bpy.app.handlers.depsgraph_update_post.append(update_material_list_handler)
    
    if reset_material_info not in bpy.app.handlers.load_post:
        bpy.app.handlers.load_post.append(reset_material_info)

# 注销函数
def unregister():
    global _last_material_list_state
    _last_material_list_state = None
    _cancel_selected_material_timer()
    if update_material_list_handler in bpy.app.handlers.depsgraph_update_post:
        bpy.app.handlers.depsgraph_update_post.remove(update_material_list_handler)
    if update_selected_material in bpy.app.handlers.depsgraph_update_post:
        bpy.app.handlers.depsgraph_update_post.remove(update_selected_material)
    
    if reset_material_info in bpy.app.handlers.load_post:
        bpy.app.handlers.load_post.remove(reset_material_info)

    if hasattr(bpy.types.Scene, 'uv_layout_active'):
        del bpy.types.Scene.uv_layout_active
    if hasattr(bpy.types.Scene, 'um_source_mat_enum'):
        del bpy.types.Scene.um_source_mat_enum
    if hasattr(bpy.types.Scene, 'um_source_material'):
        del bpy.types.Scene.um_source_material
    if hasattr(bpy.types.Scene, 'um_props'):
        del bpy.types.Scene.um_props

    properties_cls = _registered_addon_class(UMProperties)
    if properties_cls is not None:
        bpy.utils.unregister_class(properties_cls)
    material_item_cls = _registered_addon_class(MaterialListItem)
    if material_item_cls is not None:
        bpy.utils.unregister_class(material_item_cls)
