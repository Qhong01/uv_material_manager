"""Connect PBR texture files dropped into an editable material shader."""

from pathlib import Path
import re

import bpy
from bpy.props import CollectionProperty, StringProperty


_ALIASES = (
    ('base', "基础色", "D, C, BC, BaseColor, Base_Color, BaseColour, Albedo, Diffuse, Diff, Color, Colour, ColorMap, COL"),
    ('rough', "粗糙度", "R, Rough, Roughness, RoughnessMap, RoughnessTexture"),
    ('metal', "金属度", "M, MET, Metal, Metallic, Metalness, MetallicMap, MetalnessMap"),
    ('ao', "环境遮蔽", "AO, Occlusion, AmbientOcclusion, Ambient_Occlusion, OcclusionMap, AOMap"),
    ('normal', "法线 / OpenGL", "N, NOR, NRM, Normal, Normals, NormalMap, NormalGL, Normal_GL, NormalOpenGL, N_OpenGL, N_GL, OpenGL, GL"),
    ('normal_dx', "DirectX 法线", "NormalDX, Normal_DX, NormalDirectX, Normal_DirectX, N_DX, N_DirectX, DirectX, DX"),
    ('gloss', "光泽度", "G, Gloss, Glossy, Glossiness, Smoothness, GlossMap, SmoothnessMap"),
    ('alpha', "透明度", "Alpha, Opacity, Transparency, OpacityMap, AlphaMap"),
    ('emission', "自发光", "E, Emission, Emissive, Emit, EmissionMap, EmissiveMap"),
)
_PACKED_ROLES = dict(R='rough', O='ao', A='ao', M='metal')
_UDIM = re.compile(r"(?i)([._ -])(<UDIM>|1\d{3})$")
_VERSION_TAG = re.compile(r"(?i)(?:[._ -](?:\d+k|\d+px|v\d+|\d+bit))+$")
_TAG_SPLIT = re.compile(r"[^a-z0-9\u0080-\uffff]+")
_AO_ROLE = "uvmm_auto_ao_mix"
_BASE_ROLE = "uvmm_auto_base_target"


def _save_preferences(_prefs, _context):
    from .model_checker import _schedule_preferences_save
    _schedule_preferences_save()


def preference_properties():
    properties = {
        "texture_alias_" + key: StringProperty(
            name=label, default=default,
            description="用逗号分隔同一类贴图的文件名后缀",
            update=_save_preferences)
        for key, label, default in _ALIASES
    }
    properties["texture_alias_packed"] = StringProperty(
        name="合图后缀与通道",
        default=("ROM=ROM, ORM=ORM, RMA=RMA, MRA=MRA, MOR=MOR, RMO=RMO, "
                 "OMR=OMR, MRO=MRO, ARM=ORM, OcclusionRoughnessMetallic=ORM"),
        description="逗号分隔，如 ROM=ROM、OcclusionRoughnessMetallic=ORM。等号右侧按 RGB 顺序填写，R 粗糙度，O/A 环境遮蔽，M 金属度",
        update=_save_preferences)
    return properties


def _preferences(context):
    addon = context.preferences.addons.get(__package__)
    return addon.preferences if addon else None


def _material_tree(context):
    space = context.space_data
    if (space is None or space.type != 'NODE_EDITOR'
            or space.tree_type != 'ShaderNodeTree' or space.shader_type != 'OBJECT'):
        return None
    tree = space.edit_tree
    return tree if tree is not None and tree.is_editable else None


def _handles_drop(context):
    prefs = _preferences(context)
    return bool(prefs and prefs.auto_link_textures and context.region
                and context.region.type == 'WINDOW' and _material_tree(context) is not None)


def _name_parts(value):
    return tuple(part for part in _TAG_SPLIT.split(value.casefold()) if part)


def _rules(prefs):
    rules = {}
    for key, _label, _default in _ALIASES:
        for tag in re.split(r"[,;，；\n]+", getattr(prefs, "texture_alias_" + key)):
            parts = _name_parts(tag)
            if parts:
                rules[parts] = key
    for entry in re.split(r"[,;，；\n]+", prefs.texture_alias_packed):
        tag, separator, channels = entry.partition('=')
        parts = _name_parts(tag)
        channels = channels.strip().upper()
        if parts and separator and len(channels) == 3 and all(c in _PACKED_ROLES for c in channels):
            roles = tuple(_PACKED_ROLES[c] for c in channels)
            if len(set(roles)) == 3:
                rules[parts] = roles
    return rules


def _classify(path, rules):
    stem = _VERSION_TAG.sub("", path.stem)
    stem = _VERSION_TAG.sub("", _UDIM.sub("", stem))
    parts = _name_parts(stem)
    for index in range(len(parts)):
        result = rules.get(parts[index:])
        if result is not None:
            return result
    return None


def _udim_files(path):
    match = _UDIM.search(path.stem)
    if match is None:
        return path, ()
    prefix = path.stem[:match.start(2)]
    pattern = re.compile(rf"{re.escape(prefix)}(1\d{{3}}){re.escape(path.suffix)}$", re.IGNORECASE)
    files = []
    for sibling in path.parent.iterdir():
        tile = pattern.fullmatch(sibling.name)
        if tile and int(tile[1]) >= 1001 and sibling.is_file():
            files.append((int(tile[1]), sibling))
    if len(files) < 2 and match[2].upper() != '<UDIM>':
        return path, ()
    return path.with_name(prefix + '<UDIM>' + path.suffix), tuple(sorted(files))


def _load_image(path, tiles, color_space):
    numbers = {number for number, _file in tiles}
    for image in bpy.data.images:
        if (image.filepath and Path(bpy.path.abspath(image.filepath, library=image.library)) == path
                and (not color_space or image.colorspace_settings.name == color_space)
                and (not tiles or (image.source == 'TILED'
                                   and numbers <= {tile.number for tile in image.tiles}))):
            return image
    image = bpy.data.images.load(str(tiles[0][1] if tiles else path), check_existing=False)
    if tiles:
        image.source = 'TILED'
        image.filepath = str(path)
        for number in sorted(numbers - {tile.number for tile in image.tiles}):
            image.tiles.new(number)
        for tile in list(image.tiles):
            if tile.number not in numbers:
                image.tiles.remove(tile)
    if color_space:
        image.colorspace_settings.name = color_space
    return image


def _target_shader(tree):
    active = tree.nodes.active
    if active is not None and active.type == 'BSDF_PRINCIPLED':
        return active
    for node in tree.nodes:
        if node.type != 'OUTPUT_MATERIAL' or not node.is_active_output:
            continue
        surface = node.inputs['Surface']
        if surface.is_linked and surface.links[0].from_node.type == 'BSDF_PRINCIPLED':
            return surface.links[0].from_node
    shaders = [node for node in tree.nodes if node.type == 'BSDF_PRINCIPLED']
    return shaders[0] if len(shaders) == 1 else None


def _link(tree, output, target):
    if target is None or target.is_linked:
        return False
    tree.links.new(output, target)
    return True


def _base_or_ao(tree, shader, source, role):
    target = shader.inputs['Base Color']
    linked = target.links[0].from_node if target.is_linked else None
    mix = linked if linked and linked.type == 'MIX_RGB' and linked.get(_AO_ROLE) else None
    if role == 'base':
        if _link(tree, source, mix.inputs[1] if mix else target):
            source.node[_BASE_ROLE] = shader.name
            return True
        return False
    if mix is None:
        if linked is not None and linked.get(_BASE_ROLE) != shader.name:
            return False
        base_output = target.links[0].from_socket if target.is_linked else None
        mix = tree.nodes.new('ShaderNodeMixRGB')
        mix[_AO_ROLE] = True
        mix.label = "基础色 × AO"
        mix.blend_type = 'MULTIPLY'
        mix.inputs[0].default_value = 1.0
        mix.inputs[1].default_value = target.default_value
        mix.location = (shader.location.x - 210, shader.location.y)
        if base_output is not None:
            tree.links.new(base_output, mix.inputs[1])
        tree.links.new(mix.outputs[0], target)
    return _link(tree, source, mix.inputs[2])


def _connect_role(tree, shader, image_node, output, role):
    if role in {'base', 'ao'}:
        return _base_or_ao(tree, shader, output, role)
    if role in {'normal', 'normal_dx'}:
        target = shader.inputs['Normal']
        if target.is_linked:
            return False
        curve = tree.nodes.new('ShaderNodeRGBCurve')
        curve.location = (image_node.location.x + 250, image_node.location.y)
        if role == 'normal_dx':
            green = curve.mapping.curves[1]
            green.points[0].location = (0, 1)
            green.points[1].location = (1, 0)
            curve.mapping.update()
            curve.label = "DirectX → OpenGL"
        normal = tree.nodes.new('ShaderNodeNormalMap')
        normal.location = (image_node.location.x + 510, image_node.location.y)
        tree.links.new(output, curve.inputs['Color'])
        tree.links.new(curve.outputs['Color'], normal.inputs['Color'])
        return _link(tree, normal.outputs['Normal'], target)
    sockets = {
        'rough': 'Roughness', 'metal': 'Metallic', 'alpha': 'Alpha',
        'emission': 'Emission Color', 'gloss': 'Roughness',
    }
    target = shader.inputs.get(sockets[role])
    if target is None or target.is_linked:
        return False
    if role == 'gloss':
        invert = tree.nodes.new('ShaderNodeMath')
        invert.operation = 'SUBTRACT'
        invert.inputs[0].default_value = 1.0
        invert.location = (image_node.location.x + 250, image_node.location.y)
        tree.links.new(output, invert.inputs[1])
        output = invert.outputs[0]
    if role == 'emission':
        strength = shader.inputs.get('Emission Strength')
        if strength is not None and not strength.is_linked and abs(strength.default_value) < 1e-6:
            strength.default_value = 1.0
    return _link(tree, output, target)


def _connect_image(tree, shader, image_node, role):
    if not isinstance(role, tuple):
        return int(_connect_role(tree, shader, image_node, image_node.outputs['Color'], role))
    channel = tree.nodes.new('ShaderNodeSeparateColor')
    channel.location = (image_node.location.x + 250, image_node.location.y)
    tree.links.new(image_node.outputs['Color'], channel.inputs['Color'])
    count = sum(_connect_role(tree, shader, image_node, output, use)
                for output, use in zip(channel.outputs, role))
    if not count:
        tree.nodes.remove(channel)
    return count


class UVMM_OT_DropPbrTextures(bpy.types.Operator):
    """按文件名连接拖入的材质贴图"""

    bl_idname = "uvmm.drop_pbr_textures"
    bl_label = "贴图自动连接"
    bl_options = {'REGISTER', 'UNDO'}

    filepath: StringProperty(subtype='FILE_PATH', options={'SKIP_SAVE', 'HIDDEN'})
    directory: StringProperty(subtype='DIR_PATH', options={'SKIP_SAVE', 'HIDDEN'})
    files: CollectionProperty(type=bpy.types.OperatorFileListElement, options={'SKIP_SAVE', 'HIDDEN'})

    @classmethod
    def poll(cls, context):
        return _handles_drop(context)

    def invoke(self, context, event):
        location = context.region.view2d.region_to_view(event.mouse_region_x, event.mouse_region_y)
        scale = context.preferences.system.ui_scale
        return self._import(context, (location[0] / scale, location[1] / scale))

    def execute(self, context):
        return self._import(context, tuple(context.space_data.cursor_location))

    def _import(self, context, location):
        tree = _material_tree(context)
        shader = _target_shader(tree)
        rules = _rules(_preferences(context))
        paths = [Path(bpy.path.abspath(self.directory)) / file.name for file in self.files]
        if not paths and self.filepath:
            paths = [Path(bpy.path.abspath(self.filepath))]
        added, connected = 0, 0
        seen = set()
        for file in paths:
            try:
                path, tiles = _udim_files(file)
                if path in seen:
                    continue
                role = _classify(path, rules)
                space = 'sRGB' if role in {'base', 'emission'} else 'Non-Color' if role else None
                image = _load_image(path, tiles, space)
            except (OSError, RuntimeError, ValueError) as exc:
                self.report({'WARNING'}, f"{file.name}: {exc}")
                continue
            seen.add(path)
            node = tree.nodes.new('ShaderNodeTexImage')
            node.image = image
            node.location = (location[0], location[1] - 300 * added)
            if shader is not None and role is not None:
                connected += _connect_image(tree, shader, node, role)
            added += 1
        if not added:
            return {'CANCELLED'}
        self.report({'INFO'}, f"已添加 {added} 张贴图，自动连接 {connected} 项")
        return {'FINISHED'}


class UVMM_FH_pbr_textures(bpy.types.FileHandler):
    bl_idname = "UVMM_FH_pbr_textures"
    bl_label = "贴图自动连接"
    bl_import_operator = UVMM_OT_DropPbrTextures.bl_idname
    bl_file_extensions = ";".join(sorted(bpy.path.extensions_image | bpy.path.extensions_movie))

    @classmethod
    def poll_drop(cls, context):
        return _handles_drop(context)


class VIEW3D_PT_UVMMTextureAutoLinkSettings(bpy.types.Panel):
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'HEADER'
    bl_label = "贴图后缀"
    bl_ui_units_x = 26

    def draw(self, context):
        prefs = _preferences(context)
        col = self.layout.column(align=True)
        for key, _label, _default in _ALIASES:
            col.prop(prefs, "texture_alias_" + key)
        col.prop(prefs, "texture_alias_packed")
        col.label(text="后缀以逗号分隔。合图示例：ROM=ROM")


_CLASSES = (UVMM_OT_DropPbrTextures, UVMM_FH_pbr_textures, VIEW3D_PT_UVMMTextureAutoLinkSettings)


def _native_handler():
    return bpy.types.FileHandler.bl_rna_get_subclass_py('NODE_FH_image_node')


def register():
    for cls in _CLASSES:
        bpy.utils.register_class(cls)
    native = _native_handler()
    original = native.__dict__.get('poll_drop') if native is not None else None
    if isinstance(original, classmethod):

        # Blender shows a chooser when both handlers accept the same files.
        # Let the add-on own just eligible material drops while enabled.
        def poll_native(cls, context):
            return not _handles_drop(context) and original.__get__(None, cls)(context)

        poll_native.uvmm_original = original
        native.poll_drop = classmethod(poll_native)


def unregister():
    native = _native_handler()
    if native is not None:
        callback = getattr(native.__dict__.get('poll_drop'), '__func__', None)
        original = getattr(callback, 'uvmm_original', None)
        if original is not None:
            native.poll_drop = original
    for cls in reversed(_CLASSES):
        bpy.utils.unregister_class(cls)
