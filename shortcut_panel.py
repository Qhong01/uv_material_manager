"""Grouped editor for the add-on's actual Blender keymap items.

Rows mirror Blender's own keymap editor (``rna_keymap_ui.draw_kmi``) so the
page shows the same columns as *Preferences > Keymap*: an expansion arrow, an
enable checkbox, the shortcut name, the keymap-type dropdown ("键盘"), the key
binding and a remove button.
"""

import bpy
import json
from bpy.props import BoolProperty, StringProperty
from bpy.types import Operator

from . import workspace
from .vertex_colors import COMMON_TOOL_ACTIONS


# (label, keymap, operator, key, modifiers, operator properties)
GROUPS = {
    'VIEW': (
        ('大纲视图', '3D View', 'view3d.toggle_outliner', 'Z', {'alt': True}, {}),
        ('着色', '3D View', 'wm.call_panel', 'Q',
         {'ctrl': True, 'shift': True, 'alt': True},
         {'name': 'VIEW3D_PT_QuickShadingPopover'}),
    ),
    'MODEL': (
        ('智能环选', 'Mesh', 'mesh.smart_loop_select', 'LEFTMOUSE', {'alt': True}, {}),
        ('90°旋转', '3D View', 'view3d.open_rotate_90_menu', 'A',
         {'ctrl': True, 'alt': True}, {}),
        ('圈内选面', 'Mesh', 'mesh.select_face_ring_region', 'THREE', {}, {}),
        ('吸材质（编辑）', 'Mesh', 'material.pick_material_for_selected_faces', 'RIGHTMOUSE',
         {'ctrl': True, 'shift': True, 'alt': True}, {}),
        ('吸材质（物体）', 'Object Mode', 'material.pick_material_for_selected_faces', 'RIGHTMOUSE',
         {'ctrl': True, 'shift': True, 'alt': True}, {}),
        ('滑动旋转', 'Mesh', 'mesh.edge_rail_rotate', 'R', {'alt': True}, {}),
        ('快速镜像', '3D View', 'object.quick_mirror_gesture', 'X',
         {'alt': True, 'shift': True}, {}),
        ('智能顶点', 'Mesh', 'mesh.uvmm_smart_vertex', 'ONE', {}, {}),
        ('智能边', 'Mesh', 'mesh.uvmm_smart_edge', 'TWO', {}, {}),
        ('切换标记锐边', 'Mesh', 'mesh.uvmm_toggle_sharp', 'TWO',
         {'shift': True}, {}),
    ),
    'FOCUS': (
        ('聚焦', 'Object Mode', 'view3d.uvmm_focus_selected', 'F', {}, {}),
        ('隐藏未选（物体）', 'Object Mode', 'view3d.uvmm_hide_unselected', 'F',
         {'ctrl': True}, {}),
        ('隐藏所选／回退（物体）', 'Object Mode', 'view3d.uvmm_restore_hidden_level',
         'F', {'ctrl': True, 'alt': True}, {}),
        ('隐藏未选（编辑）', 'Mesh', 'view3d.uvmm_hide_unselected', 'F',
         {'ctrl': True}, {}),
        ('隐藏所选／回退（编辑）', 'Mesh', 'view3d.uvmm_restore_hidden_level',
         'F', {'ctrl': True, 'alt': True}, {}),
    ),
    'OTHER': (
        ('拍平面', 'Mesh', 'mesh.flatten_face_by_three_vertices', 'NONE', {}, {}),
        ('合并材质', 'Object Mode', 'object.ultra_material_combine', 'NONE', {}, {}),
        ('填充孔洞', 'Mesh', 'mesh.zhineng_fill_holes', 'NONE', {}, {}),
        ('清理法线（物体模式）', 'Object Mode', 'custom.clear_normals',
         'NONE', {}, {}),
        ('聚焦菜单', 'Window', 'wm.call_menu', 'NONE', {},
         {'name': 'VIEW3D_MT_uvmm_focus_actions'}),
        ('智能边操作菜单', 'Window', 'wm.call_menu', 'NONE', {},
         {'name': 'VIEW3D_MT_uvmm_smart_edge_actions'}),
        ('顶点色菜单', 'Window', 'wm.call_menu', 'NONE', {},
         {'name': 'UVMM_MT_vertex_colors'}),
        ('生成 Alpha 设置', 'Window', 'wm.call_panel', 'NONE', {},
         {'name': 'VIEW3D_PT_UVMMAlphaSettings'}),
        ('贴图自动连接设置', 'Window', 'wm.call_panel', 'NONE', {},
         {'name': 'VIEW3D_PT_UVMMTextureAutoLinkSettings'}),
        ('添加分屏菜单', 'Window', 'wm.call_menu', 'NONE', {},
         {'name': 'WORKSPACE_MT_add_custom_layout_menu'}),
        ('展开分屏配置', 'Window', 'wm.context_toggle', 'NONE', {},
         {'data_path': 'scene.um_show_layout_settings'}),
        ('清理法线（视口）', 'Window', 'wm.uvmm_common_tool_action',
         'NONE', {}, {'action': 'CLEAR_NORMALS'}),
        ('吸材质（3D 视图）', 'Window', 'wm.uvmm_common_tool_action',
         'NONE', {}, {'action': 'PICK_MATERIAL'}),
        ('填充顶点色', '3D View', 'view3d.uvmm_fill_vertex_color',
         'NONE', {}, {}),
        ('吸取顶点色', '3D View', 'view3d.uvmm_pick_vertex_color',
         'NONE', {}, {}),
        ('清理重复贴图', 'Window', 'wm.uvmm_common_tool_action',
         'NONE', {}, {'action': 'CLEAN_DUPLICATE_IMAGES'}),
        ('刷新全部贴图', 'Window', 'wm.uvmm_common_tool_action',
         'NONE', {}, {'action': 'RELOAD_ALL_TEXTURES'}),
        ('清理重复材质', 'Window', 'wm.uvmm_common_tool_action',
         'NONE', {}, {'action': 'CLEAN_DUPLICATE_MATERIALS'}),
        ('清理模型后缀', 'Window', 'wm.uvmm_common_tool_action',
         'NONE', {}, {'action': 'CLEAN_OBJECT_SUFFIXES'}),
        ('按名称合并材质', 'Window', 'wm.uvmm_common_tool_action',
         'NONE', {}, {'action': 'MERGE_MATERIALS_BY_NAME'}),
        ('生成 Alpha', 'Window', 'wm.uvmm_common_tool_action',
         'NONE', {}, {'action': 'GENERATE_ALPHA'}),
        ('贴图自动连接', 'Window', 'wm.uvmm_common_tool_action',
         'NONE', {}, {'action': 'TOGGLE_AUTO_LINK_TEXTURES'}),
        ('自动平滑 30°', '3D View', 'object.auto_smooth_pro', 'NONE', {}, {'angle': 30}),
        ('自动平滑 60°', '3D View', 'object.auto_smooth_pro', 'NONE', {}, {'angle': 60}),
        ('自动平滑 90°', '3D View', 'object.auto_smooth_pro', 'NONE', {}, {'angle': 90}),
        ('自动平滑 180°', '3D View', 'object.auto_smooth_pro', 'NONE', {}, {'angle': 180}),
    ),
}

SPLIT_DEFAULTS = {
    'UV': ('T', {'shift': True}),
    'SHADER': ('Y', {'shift': True}),
    'ASSETS': ('SPACE', {'ctrl': True, 'shift': True}),
}

EXISTING_IDS = {
    'mesh.select_face_ring_region',
    'material.pick_material_for_selected_faces',
    'mesh.uvmm_toggle_sharp',
    'view3d.uvmm_focus_selected',
    'view3d.uvmm_hide_unselected',
    'view3d.uvmm_restore_hidden_level',
}

# Indentation in pixels, matching the native keymap editor's 16 px steps.
_INDENT_PX = 18.0


def _indented(layout, context, level):
    """Return a column indented by ``level`` steps, like the native editor."""
    region = getattr(context, 'region', None)
    width = float(getattr(region, 'width', 0) or 0.0)
    factor = (_INDENT_PX * level / width) if width > 1.0 else 0.0
    if factor <= 0.0:
        return layout.column()
    split = layout.split(factor=min(factor, 0.4))
    split.column()
    return split.column()


def _keymap(config, name):
    return config.keymaps.get(name) if config else None


def _matching_item(config, name, operator_id, properties):
    km = _keymap(config, name)
    if km is None:
        return None, None
    for kmi in km.keymap_items:
        if (kmi.idname == operator_id
                and all(getattr(kmi.properties, key, None) == value
                        for key, value in properties.items())):
            return km, kmi
    if operator_id in {'view3d.uvmm_common_tool_action', 'wm.uvmm_common_tool_action'}:
        action = properties.get('action')
        legacy_id = COMMON_TOOL_ACTIONS.get(action, (None,))[0]
        legacy_properties = {
            key: value for key, value in properties.items()
            if key not in {'action', 'arguments_json'}
        }
        legacy_ids = ('view3d.uvmm_common_tool_action', legacy_id)
        search_keymaps = [km]
        if operator_id == 'wm.uvmm_common_tool_action':
            other_name = '3D View' if name == 'Window' else 'Window'
            other_km = _keymap(config, other_name)
            if other_km is not None:
                search_keymaps.append(other_km)
        for search_km in search_keymaps:
            for kmi in search_km.keymap_items:
                if (kmi.idname in legacy_ids
                        and all(getattr(kmi.properties, key, None) == value
                                for key, value in legacy_properties.items())):
                    return search_km, kmi
    direct_actions = {
        'view3d.uvmm_fill_vertex_color': 'FILL_VERTEX_COLOR',
        'view3d.uvmm_pick_vertex_color': 'PICK_VERTEX_COLOR',
    }
    legacy_action = direct_actions.get(operator_id)
    if legacy_action:
        for kmi in km.keymap_items:
            if (kmi.idname in {'view3d.uvmm_common_tool_action',
                               'wm.uvmm_common_tool_action'}
                    and getattr(kmi.properties, 'action', None) == legacy_action):
                return km, kmi
    return km, None


def _preferences(context=None):
    preferences = getattr(context, 'preferences', None) if context else None
    if preferences is None:
        preferences = getattr(bpy.context, 'preferences', None)
    addon = preferences.addons.get(__package__) if preferences else None
    return addon.preferences if addon else None


def _spec_key(spec):
    _, name, operator_id, _, _, properties = spec
    key = '|'.join((name, operator_id,
                     properties.get('item_id', ''),
                     properties.get('name', '')))
    extra = {k: v for k, v in properties.items() if k not in {'item_id', 'name'}}
    return key + ('|' + json.dumps(extra, sort_keys=True) if extra else '')


def _removed_keys(context=None):
    preferences = _preferences(context)
    raw = getattr(preferences, 'removed_shortcuts', '') if preferences else ''
    return {line for line in raw.split('\n') if line}


def _write_removed_keys(context, keys):
    preferences = _preferences(context)
    if preferences is None:
        return
    preferences.removed_shortcuts = '\n'.join(sorted(keys))


def _set_removed(context, spec, removed):
    keys = _removed_keys(context)
    key = _spec_key(spec)
    if removed == (key in keys):
        return
    if removed:
        keys.add(key)
    else:
        keys.discard(key)
    _write_removed_keys(context, keys)


def _ensure_item(window_manager, spec, allow_unassigned=False,
                 use_user_keymap=False, context=None):
    _, name, operator_id, key, modifiers, properties = spec
    if not key or key == 'NONE':
        if not allow_unassigned:
            return
        key = 'NONE'
    if not _is_layout_spec(spec) and _spec_key(spec) in _removed_keys(context):
        return
    user = window_manager.keyconfigs.user
    addon = window_manager.keyconfigs.addon
    config = user if use_user_keymap else addon
    if config is None:
        return
    if _matching_item(config, name, operator_id, properties)[1] is not None:
        return
    if not use_user_keymap and user is not None:
        if _matching_item(user, name, operator_id, properties)[1] is not None:
            return
    space_type = 'VIEW_3D' if name == '3D View' else 'EMPTY'
    km = config.keymaps.get(name)
    if km is None:
        km = config.keymaps.new(name=name, space_type=space_type, region_type='WINDOW')
        # Never leave a freshly created user keymap empty: it would shadow the
        # base keyconfig and silently drop every default shortcut in it
        # (Ctrl+Z, Ctrl+Space, ...).
        if config is user:
            source = (window_manager.keyconfigs.active
                      or window_manager.keyconfigs.default).keymaps.get(name)
            if source is not None:
                for source_item in source.keymap_items:
                    try:
                        km.keymap_items.new_from_item(source_item)
                    except (AttributeError, RuntimeError, TypeError):
                        break
    kmi = km.keymap_items.new(operator_id, key, 'PRESS', head=True, **modifiers)
    for prop, value in properties.items():
        setattr(kmi.properties, prop, value)


def _layout_field(item, name):
    return item.get(name, '') if isinstance(item, dict) else getattr(item, name)


def _layout_spec(item, index, key='NONE', modifiers=None):
    if index < 10:
        operator_id = f'screen.toggle_custom_layout_{index + 1}'
        properties = {}
    else:
        operator_id = 'screen.toggle_custom_layout'
        properties = {'item_id': _layout_field(item, 'id')}
    return (_layout_field(item, 'name'), 'Screen', operator_id,
            key, modifiers or {}, properties)


def _ensure_layout_items(wm, items, use_user_keymap=False):
    seen_types = set()
    for index, item in enumerate(items):
        editor_type = _layout_field(item, 'editor_type')
        key, modifiers = SPLIT_DEFAULTS.get(editor_type, ('NONE', {}))
        if editor_type in seen_types:
            key, modifiers = 'NONE', {}
        seen_types.add(editor_type)
        _ensure_item(wm, _layout_spec(item, index, key, modifiers),
                     use_user_keymap=use_user_keymap)


def ensure_layout_shortcuts(scene):
    """Add missing layout bindings without changing any existing user bindings."""
    wm = bpy.context.window_manager
    if wm is None:
        return
    _ensure_layout_items(wm, scene.um_custom_layouts, use_user_keymap=True)
    wm.keyconfigs.update()


def ensure_layout_item_shortcut(scene, item_id):
    """Give a freshly added layout a row whose key can be assigned right away."""
    wm = bpy.context.window_manager
    if wm is None:
        return
    for index, item in enumerate(scene.um_custom_layouts):
        if item.id != item_id:
            continue
        spec = _layout_spec(item, index)
        if _matching_item(wm.keyconfigs.user, 'Screen', spec[2], spec[5])[1] is None:
            _ensure_item(wm, spec, allow_unassigned=True, use_user_keymap=True)
        wm.keyconfigs.update()
        return


_LAYOUT_OP_PREFIX = 'screen.toggle_custom_layout'


def _is_layout_spec(spec):
    return spec[1] == 'Screen' and spec[2].startswith(_LAYOUT_OP_PREFIX)


def _binding_of(kmi):
    modifiers = {name: True for name in ('ctrl', 'shift', 'alt', 'oskey')
                 if getattr(kmi, name)}
    return kmi.type, modifiers, kmi.active


def capture_layout_bindings(scene):
    """Snapshot each layout's shortcut by item id before the list is edited."""
    wm = bpy.context.window_manager
    user = wm.keyconfigs.user if wm else None
    if user is None or scene is None:
        return {}
    bindings = {}
    for index, item in enumerate(scene.um_custom_layouts):
        spec = _layout_spec(item, index)
        _, kmi = _matching_item(user, 'Screen', spec[2], spec[5])
        if kmi is not None:
            bindings[item.id] = _binding_of(kmi)
    return bindings


def rebuild_layout_shortcuts(scene, bindings):
    """Recreate slot bindings so every shortcut follows its layout item."""
    wm = bpy.context.window_manager
    user = wm.keyconfigs.user if wm else None
    if user is None or scene is None:
        return
    km = user.keymaps.get('Screen')
    if km is None:
        return
    for kmi in list(km.keymap_items):
        if kmi.idname.startswith(_LAYOUT_OP_PREFIX):
            km.keymap_items.remove(kmi)
    for index, item in enumerate(scene.um_custom_layouts):
        binding = bindings.get(item.id)
        if binding is None:
            continue
        key, modifiers, active = binding
        spec = _layout_spec(item, index, key, modifiers)
        _ensure_item(wm, spec, allow_unassigned=True, use_user_keymap=True)
        _, kmi = _matching_item(user, 'Screen', spec[2], spec[5])
        if kmi is not None:
            kmi.active = active
    wm.keyconfigs.update()


def _draw_layout_meta(row, item, index):
    """Name / direction / ratio / delete, drawn inside the shortcut row."""
    row.prop(item, 'name', text='')
    row.prop(item, 'direction', text='')
    row.prop(item, 'ratio', text='', slider=True)
    remove = row.operator('workspace.remove_custom_layout', text='', icon='TRASH')
    remove.index = index


def _draw_layout_add_row(layout, context, count):
    split = _indented(layout, context, 1.0).split(factor=0.17)
    split.menu('WORKSPACE_MT_add_custom_layout_menu', text='添加新项', icon='ADD')
    tail = split.row()
    tail.alignment = 'RIGHT'
    tail.label(text=f'共 {count} 项')


def _draw_shortcut(layout, context, spec, level=2.0, layout_item=None,
                   layout_index=0):
    label, name, operator_id, key, modifiers, properties = spec
    removed = (not _is_layout_spec(spec)
               and _spec_key(spec) in _removed_keys(context))
    km, kmi = None, None
    if not removed:
        configs = context.window_manager.keyconfigs
        km, kmi = _matching_item(configs.user, name, operator_id, properties)
        if kmi is None:
            km, kmi = _matching_item(configs.addon, name, operator_id, properties)

    col = _indented(layout, context, level)

    if kmi is None:
        if layout_item is not None:
            split = col.split()
            left = split.row(align=True)
            left.label(text='', icon='BLANK1')
            left.label(text='', icon='BLANK1')
            _draw_layout_meta(left, layout_item, layout_index)
            right = split.row()
            right.alignment = 'RIGHT'
            add = right.operator('uvmm.add_shortcut', text='添加快捷键', icon='ADD')
            add.keymap_name = name
            add.operator_id = operator_id
            add.item_id = properties.get('item_id', '')
            add.panel_name = properties.get('name', '')
            add.properties_json = json.dumps(properties)
            add.key = key
            add.ctrl = bool(modifiers.get('ctrl'))
            add.shift = bool(modifiers.get('shift'))
            add.alt = bool(modifiers.get('alt'))
            add.oskey = bool(modifiers.get('oskey'))
            return
        row = col.row(align=True)
        row.separator(factor=2.2)
        row.label(text=label)
        head = row.row()
        head.alignment = 'RIGHT'
        op = head.operator('uvmm.add_shortcut', text='添加快捷键', icon='ADD')
        op.keymap_name = name
        op.operator_id = operator_id
        op.item_id = properties.get('item_id', '')
        op.panel_name = properties.get('name', '')
        op.properties_json = json.dumps(properties)
        op.key = key
        op.ctrl = bool(modifiers.get('ctrl'))
        op.shift = bool(modifiers.get('shift'))
        op.alt = bool(modifiers.get('alt'))
        op.oskey = bool(modifiers.get('oskey'))
        return

    if kmi.show_expanded:
        split = col.box().split()
    else:
        split = col.split()

    # Left half: expansion arrow, enable checkbox, then either the shortcut
    # label or the inline split-view fields.
    head = split.row(align=True)
    head.prop(kmi, 'show_expanded', text='', emboss=False)
    head.prop(kmi, 'active', text='', emboss=False)
    if layout_item is not None:
        _draw_layout_meta(head, layout_item, layout_index)
    else:
        head.label(text=label)

    # Right half: keymap type ("键盘"), key binding, remove button.
    right = split.row()
    right.prop(kmi, 'map_type', text='')
    map_type = kmi.map_type
    if map_type in {'KEYBOARD', 'MOUSE', 'NDOF'}:
        right.prop(kmi, 'type', text='', full_event=True)
    elif map_type == 'TWEAK':
        right.prop(kmi, 'type', text='')
        right.prop(kmi, 'value', text='')
    elif map_type == 'TIMER':
        right.prop(kmi, 'type', text='')
    else:
        right.label()
    remove = right.operator('uvmm.remove_shortcut', text='', icon='X')
    remove.keymap_name = name
    remove.operator_id = operator_id
    remove.item_id = properties.get('item_id', '')
    remove.panel_name = properties.get('name', '')
    remove.properties_json = json.dumps(properties)
    right.separator(factor=0.4)

    if not kmi.show_expanded:
        return

    # Expanded event settings, laid out like the native keymap item box.
    detail = col.box()
    split = detail.split(factor=0.42)
    info = split.row()
    info.label(text=kmi.idname)
    body = split.column()
    row = body.row(align=True)
    row.prop(kmi, 'type', text='', event=True)
    row.prop(kmi, 'value', text='')
    repeat = row.row(align=True)
    repeat.active = kmi.value in {'ANY', 'PRESS'}
    repeat.prop(kmi, 'repeat', text='重复')
    row = body.row(align=True)
    row.scale_x = 0.75
    row.prop(kmi, 'any', toggle=True)
    row.prop(kmi, 'shift_ui', toggle=True)
    row.prop(kmi, 'ctrl_ui', toggle=True)
    row.prop(kmi, 'alt_ui', toggle=True)
    row.prop(kmi, 'oskey_ui', text='Win', toggle=True)
    row.prop(kmi, 'key_modifier', text='', event=True)
    detail.template_keymap_item_properties(kmi)


def _keymap_buckets(specs):
    """Group specs by keymap context while preserving their original order."""
    buckets = []
    lookup = {}
    for spec in specs:
        name = spec[1]
        index = lookup.get(name)
        if index is None:
            lookup[name] = len(buckets)
            buckets.append((name, [spec]))
        else:
            buckets[index][1].append(spec)
    return buckets


def _draw_group(layout, context, specs):
    # Keep the keymap grouping only as an ordering hint; the panels themselves
    # are the hierarchy. All rows share one indent level so the "键盘", key and
    # close columns line up across every group.
    for _name, group_specs in _keymap_buckets(specs):
        for spec in group_specs:
            _draw_shortcut(layout, context, spec, 1.0)


class UVMM_OT_AddShortcut(Operator):
    bl_idname = 'uvmm.add_shortcut'
    bl_label = '添加快捷键'
    bl_options = {'REGISTER', 'UNDO'}

    keymap_name: StringProperty()
    operator_id: StringProperty()
    item_id: StringProperty()
    panel_name: StringProperty()
    properties_json: StringProperty(default='{}')
    key: StringProperty(default='NONE')
    ctrl: BoolProperty()
    shift: BoolProperty()
    alt: BoolProperty()
    oskey: BoolProperty()

    def execute(self, context):
        properties = json.loads(self.properties_json)
        if self.item_id:
            properties['item_id'] = self.item_id
        if self.panel_name:
            properties['name'] = self.panel_name
        modifiers = {name: True for name in ('ctrl', 'shift', 'alt', 'oskey')
                     if getattr(self, name)}
        spec = ('', self.keymap_name, self.operator_id,
                self.key or 'NONE', modifiers, properties)
        _set_removed(context, spec, False)
        _ensure_item(context.window_manager, spec, allow_unassigned=True,
                     use_user_keymap=True, context=context)
        context.window_manager.keyconfigs.update()
        return {'FINISHED'}


class UVMM_OT_RemoveShortcut(Operator):
    bl_idname = 'uvmm.remove_shortcut'
    bl_label = '移除快捷键'
    bl_options = {'REGISTER', 'UNDO'}

    keymap_name: StringProperty()
    operator_id: StringProperty()
    item_id: StringProperty()
    panel_name: StringProperty()
    properties_json: StringProperty(default='{}')

    def execute(self, context):
        properties = json.loads(self.properties_json)
        if self.item_id:
            properties['item_id'] = self.item_id
        if self.panel_name:
            properties['name'] = self.panel_name
        # Only touch the user keyconfig: modifying the add-on keyconfig at
        # runtime makes Blender drop the whole merged keymap on the next sync.
        km, kmi = _matching_item(context.window_manager.keyconfigs.user,
                                 self.keymap_name, self.operator_id, properties)
        if kmi is None:
            return {'CANCELLED'}
        km.keymap_items.remove(kmi)
        if not _is_layout_spec(('', self.keymap_name, self.operator_id,
                                'NONE', {}, properties)):
            _set_removed(context, ('', self.keymap_name, self.operator_id,
                                   'NONE', {}, properties), True)
        preferences = getattr(context, 'preferences', None)
        if preferences is not None:
            preferences.is_dirty = True
        return {'FINISHED'}


def draw_shortcut_preferences(layout, context):
    layout.label(text='快捷键配置')
    layout.label(text='不要删除热键，而是用勾选禁用它们（删除后可用「添加快捷键」恢复）。',
                 icon='INFO')

    groups = (
        ('uvmm_shortcuts_view', '视图与着色', GROUPS['VIEW']),
        ('uvmm_shortcuts_model', '建模与选择', GROUPS['MODEL']),
        ('uvmm_shortcuts_focus', '聚焦与隐藏', GROUPS['FOCUS']),
        ('uvmm_shortcuts_split', '分屏', None),
        ('uvmm_shortcuts_other', '常用工具与设置', GROUPS['OTHER']),
    )
    for panel_id, title, specs in groups:
        header, body = layout.panel(panel_id, default_closed=True)
        header.label(text=title)
        if body is None:
            continue
        if specs is not None:
            _draw_group(body, context, specs)
            continue
        scene = context.scene
        has_layouts = scene is not None and hasattr(scene, 'um_custom_layouts')
        if has_layouts:
            items = scene.um_custom_layouts
            _draw_layout_add_row(body, context, len(items))
            if not items:
                body.label(text='尚未添加分屏项目，点击「添加新项」开始配置', icon='INFO')
                continue
            for index, item in enumerate(items):
                _draw_shortcut(body, context, _layout_spec(item, index), 1.0,
                               layout_item=item, layout_index=index)
            continue
        items = workspace.load_json_config()
        if not items:
            body.label(text='尚未添加分屏项目', icon='INFO')
            continue
        _draw_group(body, context,
                    [_layout_spec(item, index)
                     for index, item in enumerate(items)])


CLASSES = (
    UVMM_OT_AddShortcut,
    UVMM_OT_RemoveShortcut,
)


def _initialize_shortcuts():
    wm = getattr(bpy.context, 'window_manager', None)
    if wm is None or wm.keyconfigs.addon is None or wm.keyconfigs.user is None:
        return 0.1
    default = wm.keyconfigs.default
    screen = default.keymaps.get('Screen') if default else None
    if screen is None or not screen.keymap_items:
        return 0.1
    # Settle the addon/user merge first: otherwise keys left over from a
    # previous load make _ensure_item skip defaults that are about to be
    # dropped by the update below.
    wm.keyconfigs.update()
    _remove_unassigned_addon_items(wm)
    for group in GROUPS.values():
        for spec in group:
            if spec[2] not in EXISTING_IDS:
                _ensure_item(wm, spec)
    _ensure_layout_items(wm, workspace.load_json_config(), use_user_keymap=True)
    wm.keyconfigs.update()
    return None


def _remove_unassigned_addon_items(wm):
    """Remove add-on-owned NONE placeholders so native RMB can offer Assign."""
    config = wm.keyconfigs.addon
    if config is None:
        return
    for group in GROUPS.values():
        for spec in group:
            if spec[3] != 'NONE':
                continue
            name, operator_id, properties = spec[1], spec[2], spec[5]
            km = config.keymaps.get(name)
            if km is None:
                continue
            for kmi in list(km.keymap_items):
                if (kmi.idname == operator_id and kmi.type == 'NONE'
                        and all(getattr(kmi.properties, key, None) == value
                                for key, value in properties.items())):
                    km.keymap_items.remove(kmi)
    legacy_km = config.keymaps.get('3D View')
    if legacy_km is not None:
        for kmi in list(legacy_km.keymap_items):
            if (kmi.idname == 'view3d.uvmm_common_tool_action'
                    and kmi.type == 'NONE'):
                legacy_km.keymap_items.remove(kmi)


def register():
    for cls in CLASSES:
        try:
            bpy.utils.register_class(cls)
        except ValueError:
            bpy.utils.unregister_class(cls)
            bpy.utils.register_class(cls)
    # Startup loads the user's keyconfig after add-on registration. User
    # bindings created inside register() are overwritten by that load.
    if not bpy.app.timers.is_registered(_initialize_shortcuts):
        bpy.app.timers.register(_initialize_shortcuts, first_interval=0.1,
                                persistent=True)


def unregister():
    if bpy.app.timers.is_registered(_initialize_shortcuts):
        bpy.app.timers.unregister(_initialize_shortcuts)
    wm = bpy.context.window_manager
    addon = wm.keyconfigs.addon if wm else None
    if addon is not None:
        owned = {(spec[1], spec[2]) for group in GROUPS.values()
                 for spec in group if spec[2] not in EXISTING_IDS}
        owned.update(('Screen', f'screen.toggle_custom_layout_{index + 1}')
                     for index in range(10))
        owned.add(('Screen', 'screen.toggle_custom_layout'))
        for name, operator_id in owned:
            km = addon.keymaps.get(name)
            if km is not None:
                for kmi in list(km.keymap_items):
                    if kmi.idname == operator_id:
                        km.keymap_items.remove(kmi)
    for cls in reversed(CLASSES):
        try:
            bpy.utils.unregister_class(cls)
        except RuntimeError:
            pass
