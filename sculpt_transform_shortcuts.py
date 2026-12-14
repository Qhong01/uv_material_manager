"""Context-scoped sculpt transform shortcuts and temporary Alt pivot mode."""

import bpy
from bpy.app.handlers import persistent
from bpy.props import BoolProperty, PointerProperty, StringProperty


_KEYMAP_NAME = "3D View Tool: Transform"
_GIZMO_KEYMAP_NAME = "Generic Gizmo Maybe Drag"
_TRANSFORM_SHORTCUTS = (
    ("transform.translate", "G"),
    ("transform.rotate", "R"),
    ("transform.resize", "S"),
)
_ORIENTATION_SLOT_INDICES = (1, 2, 3)
_ORIENTATION_TIMER_INTERVAL = 0.1
_PIVOT_STATE_PROPERTY = "uvmm_sculpt_transform_pivot_state"
_PIVOT_STATE_CLASS_NAME = "UVMM_PG_SculptTransformPivotState"
_ALT_DRAG_OPERATOR_ID = "uvmm.sculpt_alt_pivot_drag"


class UVMM_PG_SculptTransformPivotState(bpy.types.PropertyGroup):
    active: BoolProperty(default=False, options={'SKIP_SAVE'})
    previous_pivot_only: BoolProperty(default=False, options={'SKIP_SAVE'})
    window_id: StringProperty(options={'SKIP_SAVE'})


def _state_for(scene):
    return getattr(scene, _PIVOT_STATE_PROPERTY, None)


def _restore_pivot_state(scene, *, clear=True):
    state = _state_for(scene)
    if state is None or not state.active:
        return
    if hasattr(scene.tool_settings, "use_transform_data_pivot"):
        scene.tool_settings.use_transform_data_pivot = state.previous_pivot_only
    if clear:
        state.active = False
        state.window_id = ""


def _restore_all_pivot_states(*, clear=True):
    for scene in getattr(bpy.data, "scenes", ()):
        _restore_pivot_state(scene, clear=clear)


def _translation_running(state):
    for window in bpy.context.window_manager.windows:
        if str(window.as_pointer()) == state.window_id:
            return any(op.bl_idname == 'TRANSFORM_OT_translate' for op in window.modal_operators)
    return False


def _restore_finished_drags():
    # Blender owns the mouse release and Esc events. Keep pivot-only enabled
    # until the native transform has actually exited, even if Alt goes up first.
    pending = False
    for scene in bpy.data.scenes:
        state = _state_for(scene)
        if state is None or not state.active:
            continue
        if _translation_running(state):
            pending = True
        else:
            _restore_pivot_state(scene)
    return 0.01 if pending else None


def _center_handle_highlighted(context):
    group = getattr(context, "gizmo_group", None)
    if getattr(group, "bl_idname", None) != 'VIEW3D_GGT_xform_gizmo':
        return False
    return any(
        gizmo.is_highlight and gizmo.bl_idname == 'GIZMO_GT_primitive_3d'
        and getattr(gizmo, "draw_style", None) == 'CIRCLE'
        for gizmo in group.gizmos
    )


class UVMM_OT_sculpt_alt_pivot_drag(bpy.types.Operator):
    """按住 Alt 用左键拖动中心小圆，在视图平面内移动雕刻枢轴"""

    bl_idname = _ALT_DRAG_OPERATOR_ID
    bl_label = "移动雕刻枢轴"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return (
            _is_sculpt_transform_context(context)
            and _addon_shortcuts_enabled(context)
            and getattr(context.region, "type", None) == 'WINDOW'
            and getattr(context.sculpt_object, "type", None) == 'MESH'
            and hasattr(context.window, "modal_operators")
            and hasattr(context.scene.tool_settings, "use_transform_data_pivot")
        )

    def invoke(self, context, event):
        if not event.alt or not _center_handle_highlighted(context):
            return {'PASS_THROUGH'}
        scene = context.scene
        state = _state_for(scene)
        if state is None or not bpy.ops.transform.translate.poll():
            return {'PASS_THROUGH'}
        if state.active:
            if _translation_running(state):
                return {'CANCELLED'}
            _restore_pivot_state(scene)

        settings = scene.tool_settings
        state.previous_pivot_only = settings.use_transform_data_pivot
        state.window_id = str(context.window.as_pointer())
        state.active = True
        try:
            settings.use_transform_data_pivot = True
            result = bpy.ops.transform.translate(
                'INVOKE_DEFAULT', orient_type='VIEW', release_confirm=True,
            )
        except (RuntimeError, TypeError, AttributeError) as exc:
            _restore_pivot_state(scene)
            self.report({'WARNING'}, str(exc))
            return {'CANCELLED'}
        if 'RUNNING_MODAL' not in result:
            _restore_pivot_state(scene)
            return {'CANCELLED'}
        if not bpy.app.timers.is_registered(_restore_finished_drags):
            bpy.app.timers.register(_restore_finished_drags, first_interval=0.01)
        # Only the delegated native transform should create an undo step.
        return {'CANCELLED'}


def _is_sculpt_transform_context(context):
    if context is None or getattr(context, "mode", None) != 'SCULPT':
        return False
    area = getattr(context, "area", None)
    if area is None or area.type != 'VIEW_3D':
        return False

    workspace = getattr(context, "workspace", None)
    tools = getattr(workspace, "tools", None) if workspace else None
    if tools is None:
        return False

    try:
        tool = tools.from_space_view3d_mode('SCULPT', create=False)
    except (AttributeError, RuntimeError, TypeError):
        return False
    return getattr(tool, "idname", None) == "builtin.transform"


def _addon_shortcuts_enabled(context=None):
    preferences = getattr(context, "preferences", None) if context else None
    preferences = preferences or getattr(bpy.context, "preferences", None)
    addons = getattr(preferences, "addons", None) if preferences else None
    addon = addons.get(__package__) if addons else None
    return addon is None or getattr(addon.preferences, "sculpt_transform_shortcuts_enabled", True)


def _pivot_state_classes():
    return tuple(
        cls
        for cls in bpy.types.PropertyGroup.__subclasses__()
        if cls.__name__ == _PIVOT_STATE_CLASS_NAME and cls.__module__ == __name__
    )


def _unregister_pivot_state_classes():
    for cls in _pivot_state_classes():
        try:
            bpy.utils.unregister_class(cls)
        except (RuntimeError, ValueError):
            # Imported but not registered classes are also listed as subclasses.
            continue


def _register_pivot_state():
    pointer_property = bpy.types.Scene.bl_rna.properties.get(_PIVOT_STATE_PROPERTY)
    if (
        pointer_property is not None
        and pointer_property.fixed_type == UVMM_PG_SculptTransformPivotState.bl_rna
    ):
        return

    pointer_exists = hasattr(bpy.types.Scene, _PIVOT_STATE_PROPERTY)
    if pointer_exists:
        _restore_all_pivot_states()
        delattr(bpy.types.Scene, _PIVOT_STATE_PROPERTY)
    _unregister_pivot_state_classes()

    bpy.utils.register_class(UVMM_PG_SculptTransformPivotState)
    setattr(
        bpy.types.Scene,
        _PIVOT_STATE_PROPERTY,
        PointerProperty(type=UVMM_PG_SculptTransformPivotState, options={'SKIP_SAVE'}),
    )


def _unregister_pivot_state():
    _restore_all_pivot_states()
    if hasattr(bpy.types.Scene, _PIVOT_STATE_PROPERTY):
        delattr(bpy.types.Scene, _PIVOT_STATE_PROPERTY)
    _unregister_pivot_state_classes()


def _addon_keyconfig():
    window_manager = bpy.context.window_manager
    keyconfigs = getattr(window_manager, "keyconfigs", None) if window_manager else None
    return getattr(keyconfigs, "addon", None) if keyconfigs else None


def _remove_keymaps():
    keyconfig = _addon_keyconfig()
    if keyconfig is None:
        return

    for keymap_name in (_KEYMAP_NAME, _GIZMO_KEYMAP_NAME):
        keymap = keyconfig.keymaps.get(keymap_name)
        if keymap is None:
            continue
        for item in tuple(keymap.keymap_items):
            if (
                keymap_name == _KEYMAP_NAME
                and (item.idname, item.type) in _TRANSFORM_SHORTCUTS
            ) or item.idname == _ALT_DRAG_OPERATOR_ID:
                keymap.keymap_items.remove(item)
        if not keymap.keymap_items:
            keyconfig.keymaps.remove(keymap)


def _register_keymaps():
    keyconfig = _addon_keyconfig()
    if keyconfig is None:
        return

    _remove_keymaps()
    keymap = keyconfig.keymaps.get(_KEYMAP_NAME)
    if keymap is None:
        keymap = keyconfig.keymaps.new(
            name=_KEYMAP_NAME,
            space_type='VIEW_3D',
            region_type='WINDOW',
        )

    for operator_id, key in _TRANSFORM_SHORTCUTS:
        keymap.keymap_items.new(operator_id, key, 'PRESS', head=True)

    # Let native hit testing run until the click. A modal handler on Alt
    # press would block hover updates when moving onto the center handle.
    gizmo_keymap = keyconfig.keymaps.get(_GIZMO_KEYMAP_NAME)
    if gizmo_keymap is None:
        gizmo_keymap = keyconfig.keymaps.new(
            name=_GIZMO_KEYMAP_NAME, space_type='EMPTY', region_type='WINDOW',
        )
    gizmo_keymap.keymap_items.new(
        _ALT_DRAG_OPERATOR_ID, 'LEFTMOUSE', 'PRESS', alt=True, head=True,
    )


def _set_default_view_orientation():
    try:
        scenes = bpy.data.scenes
    except AttributeError:
        # addon_utils may call register() while Blender exposes restricted data.
        return False

    for scene in scenes:
        slots = getattr(scene, "transform_orientation_slots", None)
        if slots is None:
            continue

        for index in _ORIENTATION_SLOT_INDICES:
            if index < len(slots) and slots[index].type == 'DEFAULT':
                slots[index].type = 'VIEW'
    return True


def _set_default_view_orientation_deferred():
    if _set_default_view_orientation():
        return None
    return _ORIENTATION_TIMER_INTERVAL


def _schedule_default_view_orientation():
    timers = bpy.app.timers
    if not timers.is_registered(_set_default_view_orientation_deferred):
        timers.register(
            _set_default_view_orientation_deferred,
            first_interval=_ORIENTATION_TIMER_INTERVAL,
            persistent=True,
        )


@persistent
def _on_load_post(_dummy):
    _restore_all_pivot_states()
    if not _set_default_view_orientation():
        _schedule_default_view_orientation()


@persistent
def _on_save_pre(_dummy):
    _restore_all_pivot_states(clear=False)


@persistent
def _on_save_post(_dummy):
    for scene in bpy.data.scenes:
        state = _state_for(scene)
        if state is not None and state.active:
            if _translation_running(state):
                scene.tool_settings.use_transform_data_pivot = True
            else:
                _restore_pivot_state(scene)


@persistent
def _on_history_change(_dummy):
    _restore_all_pivot_states()


def _pivot_handlers():
    handlers = bpy.app.handlers
    return (
        (handlers.load_post, _on_load_post),
        (handlers.undo_post, _on_history_change),
        (handlers.redo_post, _on_history_change),
        (handlers.save_pre, _on_save_pre),
        (handlers.save_post, _on_save_post),
        (handlers.save_post_fail, _on_save_post),
    )


def update_shortcuts(self, _context):
    if self.sculpt_transform_shortcuts_enabled:
        _register_keymaps()
    else:
        _remove_keymaps()


def register():
    _register_pivot_state()
    if not UVMM_OT_sculpt_alt_pivot_drag.is_registered:
        bpy.utils.register_class(UVMM_OT_sculpt_alt_pivot_drag)
    if not _set_default_view_orientation():
        _schedule_default_view_orientation()
    for handlers, handler in _pivot_handlers():
        if handler not in handlers:
            handlers.append(handler)
    if _addon_shortcuts_enabled():
        _register_keymaps()
    else:
        _remove_keymaps()


def unregister():
    _remove_keymaps()
    for handlers, handler in _pivot_handlers():
        if handler in handlers:
            handlers.remove(handler)
    for timer in (_set_default_view_orientation_deferred, _restore_finished_drags):
        if bpy.app.timers.is_registered(timer):
            bpy.app.timers.unregister(timer)
    if UVMM_OT_sculpt_alt_pivot_drag.is_registered:
        bpy.utils.unregister_class(UVMM_OT_sculpt_alt_pivot_drag)
    _unregister_pivot_state()
