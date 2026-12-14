# Nikita Akimov
# interplanety@interplanety.org
#
# GitHub
#   https://github.com/Korchy/blender_material_cleaner

from collections import Counter
from math import isclose
import re
import bpy
from bpy.props import BoolProperty
from mathutils import Vector, Color, Euler
from bpy.types import Operator


def _cleanup_preferences():
    try:
        return bpy.context.preferences.addons[__package__].preferences
    except (AttributeError, KeyError, ReferenceError):
        return None


def _comparison_threshold():
    preferences = _cleanup_preferences()
    return preferences.threshold if preferences else 0.01


class M_Cleaner:

    @staticmethod
    def clear_duplicate_material_slots(objects, context):
        """Remove repeated slots that reference the exact same material datablock."""
        removed = 0
        processed_meshes = set()
        for obj in objects:
            if obj.type != 'MESH' or obj.library or obj.data is None:
                continue
            mesh = obj.data
            object_link_duplicates = []
            data_link_duplicates = []
            seen = {}
            for index, slot in enumerate(obj.material_slots):
                material = slot.material
                if material is None:
                    continue
                key = (slot.link, material.as_pointer())
                if key in seen:
                    (object_link_duplicates if slot.link == 'OBJECT' else data_link_duplicates).append(index)
                else:
                    seen[key] = index

            # Mesh material slots are shared by every object using this mesh.
            # Remove them once and let Blender remap polygon material indices.
            mesh_key = mesh.as_pointer()
            if mesh_key not in processed_meshes and data_link_duplicates:
                for index in reversed(data_link_duplicates):
                    mesh.materials.pop(index=index)
                    for polygon in mesh.polygons:
                        if polygon.material_index >= index:
                            polygon.material_index = max(0, polygon.material_index - 1)
                    removed += 1
                processed_meshes.add(mesh_key)

            # Object-linked slots are per-object and must be removed through Blender's
            # slot operator so its polygon material indices are updated correctly.
            for index in reversed(object_link_duplicates):
                override = {
                    'active_object': obj,
                    'object': obj,
                    'selected_objects': [obj],
                    'selected_editable_objects': [obj],
                }
                if context.window:
                    override['window'] = context.window
                    override['screen'] = context.window.screen
                if context.area:
                    override['area'] = context.area
                with context.temp_override(**override):
                    obj.active_material_index = index
                    result = bpy.ops.object.material_slot_remove()
                if 'FINISHED' in result:
                    removed += 1
        return removed

    @staticmethod
    def clear_numbered_duplicate_materials(materials):
        """Merge numbered copies, restoring the base name when it is free."""
        duplicate_pattern = re.compile(r'^(?P<base>.+)\.(?P<suffix>\d{3,})$')
        removed_count = 0
        restored_names = 0
        for duplicate in sorted(list(materials), key=lambda mat: mat.name):
            if duplicate.library:
                continue
            match = duplicate_pattern.match(duplicate.name)
            if not match:
                continue
            base = materials.get(match.group('base'))
            if base is None:
                duplicate.name = match.group('base')
                restored_names += 1
                continue
            if base is duplicate:
                continue
            if duplicate.use_fake_user:
                base.use_fake_user = True
            duplicate.user_remap(base)
            materials.remove(duplicate)
            removed_count += 1
        return removed_count, restored_names

    @staticmethod
    def merge_by_name(objects, materials):
        # merge materials with the same name
        materials_by_name = sorted([material for material in materials], key=lambda material: material.name)
        raw_cond = re.compile('.*\.\d{3}$') # xxx.001, xxx.002, ...
        # for objects material slots
        for obj in objects:
            material_slots = [slot for slot in obj.material_slots if slot.material is not None and not slot.is_property_readonly('material')]
            for material_slot in material_slots:
                material = material_slot.material
                material_name_truncated = re.escape(material.name[:-4] if re.match(raw_cond, material.name) else material.name)
                material_cond = re.compile('^' + material_name_truncated + '$|^' + material_name_truncated + '\.\d{3}$')    # material_name.001, material_name.002, ...
                material_to_change = next(iter([material for material in materials_by_name if re.match(material_cond, material.name)]), None)
                if material_to_change and material != material_to_change:
                    material_slot.material = material_to_change

    @staticmethod
    def remove_unused_materials(materials):
        # remove materials with 0 users from data
        for mat in list(materials):
            if mat.users == 0:
                materials.remove(mat)

    @staticmethod
    def clear_duplicate_images():
        """按名称清除重复图像并修复命名"""
        unique_images = {}
        removed_count = 0
        renamed_count = 0
        sorted_images = sorted(list(bpy.data.images), key=lambda img: img.name)
        for img in sorted_images:
            if img.library:
                continue
            base_name = re.sub(r'\.\d{3,}$', '', img.name)
            if base_name not in unique_images:
                unique_images[base_name] = img
            else:
                orig_img = unique_images[base_name]
                if img == orig_img:
                    continue
                if img.use_fake_user:
                    orig_img.use_fake_user = True
                img.user_remap(orig_img)
                bpy.data.images.remove(img)
                removed_count += 1
        for img in unique_images.values():
            clean_name = re.sub(r'\.\d{3,}$', '', img.name)
            if img.name != clean_name:
                img.name = clean_name
                renamed_count += 1
        return removed_count, renamed_count


# wrappers for material/node structures
class MaterialWrapper:

    def __init__(self, material):
        self.material = material
        self.node_tree_wrapper = NodeTreeWrapper(node_tree=material.node_tree) if material.node_tree else None

    def __repr__(self):
        return '{}'.format(self.material)

    def __hash__(self):
        return hash(
            (
                self.material.bl_rna.name,
                self.node_tree_wrapper.__hash__(),
            )
        )

    def __eq__(self, other):
        return \
            bool(self.node_tree_wrapper) == bool(other.node_tree_wrapper) \
            and self.node_tree_wrapper == other.node_tree_wrapper


class NodeTreeWrapper:

    def __init__(self, node_tree):
        self.node_tree = node_tree
        self.nodes = [NodeWrapper(node=node) for node in node_tree.nodes]
        self.links = [LinkWrapper(link=link) for link in node_tree.links]

    def __repr__(self):
        return '{}'.format(self.node_tree)

    def __hash__(self):
        return hash(
            (
                self.node_tree.type,
                tuple(node.__hash__() for node in self.nodes),
                tuple(link.__hash__() for link in self.links)
            )
        )

    def __eq__(self, other):
        return \
            self.node_tree.type == other.node_tree.type \
            and Counter(self.nodes) == Counter(other.nodes) \
            and Counter(self.links) == Counter(other.links)


class NodeWrapper:

    excluded_attributes = (
        'bl_idname',
        'color',
        'dimensions',
        'height',
        'hide',
        'inputs',
        'interface',
        'internal_links',
        'is_active_output',
        'label',
        'location',
        'name',
        'outputs',
        'panel_states',
        'parent',
        'rna_type',
        'select',
        'shading_compatibility',
        'show_options',
        'show_preview',
        'show_texture',
        'use_custom_color',
        'width',
        'width_hidden'
    )

    def __init__(self, node):
        self.node = node
        if self.node.bl_idname == 'ShaderNodeGroup':
            preferences = _cleanup_preferences()
            if preferences and preferences.node_groups_as_nodes:
                # node group as node
                self.attributes = [NodeAttributeWrapper(attribute, getattr(node, attribute)) for attribute in dir(node) if
                                   not attribute.startswith('__')
                                   and not attribute.startswith('bl_')
                                   and attribute not in self.excluded_attributes
                                   and attribute != 'node_tree'
                                   and hasattr(node, attribute)
                                   and not callable(getattr(node, attribute))
                                   ]
                self.attributes.append(NodeAttributeWrapper('node_tree_name', (node.node_tree.name if node.node_tree else None)))
            else:
                # node tree
                self.node_tree = NodeTreeWrapper(node_tree=node.node_tree) if node.node_tree else None
        else:
            self.attributes = [NodeAttributeWrapper(attribute, getattr(node, attribute)) for attribute in dir(node) if
                               not attribute.startswith('__')
                               and not attribute.startswith('bl_')
                               and attribute not in self.excluded_attributes
                               and hasattr(node, attribute)
                               and not callable(getattr(node, attribute))
                               ]
        self.node_inputs = [NodeInputOutputWrapper(node_io=node_input) for node_input in node.inputs if hasattr(node_input, 'default_value')]
        self.node_outputs = [NodeInputOutputWrapper(node_io=node_output) for node_output in node.outputs if hasattr(node_output, 'default_value')]

    def __repr__(self):
        return '{},{}'.format(self.node, self.node.bl_idname)

    def __hash__(self):
        node_wrapper_hash_data = (self.node.bl_idname,)
        if self.node.bl_idname == 'ShaderNodeGroup' \
                and not (_cleanup_preferences() and _cleanup_preferences().node_groups_as_nodes):
            node_wrapper_hash_data += (self.node_tree.__hash__(),)
        else:
            node_wrapper_hash_data += tuple(wrapped_attribute.__hash__() for wrapped_attribute in self.attributes)
        node_wrapper_hash_data += tuple(wrapped_input.__hash__() for wrapped_input in self.node_inputs)
        node_wrapper_hash_data += tuple(wrapped_output.__hash__() for wrapped_output in self.node_outputs)
        return hash(node_wrapper_hash_data)

    def __eq__(self, other):
        # level 1: type
        rez = self.node.bl_idname == other.node.bl_idname
        if rez:
            # level 2: for node group - node trees, for nodes - attributes
            if self.node.bl_idname == 'ShaderNodeGroup' \
                    and not (_cleanup_preferences() and _cleanup_preferences().node_groups_as_nodes):
                rez = \
                    bool(self.node_tree) == bool(other.node_tree) \
                    and self.node_tree == other.node_tree
            else:
                rez = Counter(self.attributes) == Counter(other.attributes)  # same count of the same attributes
            # level 3: inputs
            if rez:
                rez = self.node_inputs == other.node_inputs
            # level 4: outputs
            if rez:
                rez = self.node_outputs == other.node_outputs
        return rez


class NodeAttributeWrapper:

    def __init__(self, node_attribute_name, node_attribute_value):
        self.node_attribute_name = node_attribute_name
        self.node_attribute_value = node_attribute_value
        if type(node_attribute_value) in [Vector, Color]:
            self.node_attribute = TupleLikeAttributeWrapper(attribute=node_attribute_value)
        elif type(self.node_attribute_value) is bpy.types.ColorMapping:
            self.node_attribute = ColorMappingWrapper(color_mapping=node_attribute_value)
        elif type(self.node_attribute_value) is bpy.types.ColorRamp:
            self.node_attribute = ColorRampWrapper(color_ramp=node_attribute_value)
        elif type(self.node_attribute_value) is bpy.types.TexMapping:
            self.node_attribute = TextureMappingWrapper(texture_mapping=node_attribute_value)
        elif type(self.node_attribute_value) is bpy.types.ImageUser:
            self.node_attribute = ImageUserWrapper(image_user=node_attribute_value)
        elif type(self.node_attribute_value) is bpy.types.CurveMapping:
            self.node_attribute = CurveMappingWrapper(curve_mapping=node_attribute_value)
        else:
            self.node_attribute = node_attribute_value

    def __repr__(self):
        return '{}: {}'.format(self.node_attribute_name, self.node_attribute_value)

    def __hash__(self):
        if type(self.node_attribute_value) in (Vector, Color, bpy.types.ColorMapping, bpy.types.ColorRamp, bpy.types.TexMapping, bpy.types.ImageUser, bpy.types.CurveMapping):
            return hash((self.node_attribute_name, self.node_attribute.__hash__()))
        else:
            return hash((self.node_attribute_name, self.node_attribute))

    def __eq__(self, other):
        rez = self.node_attribute_name == other.node_attribute_name
        if rez:
            rez = self.node_attribute == other.node_attribute
        return rez


class ColorMappingWrapper:

    def __init__(self, color_mapping):
        self.color_mapping = color_mapping
        self.blend_color = TupleLikeAttributeWrapper(attribute=color_mapping.blend_color)
        self.blend_factor = color_mapping.blend_factor
        self.blend_type = color_mapping.blend_type
        self.brightness = color_mapping.brightness
        self.color_ramp = ColorRampWrapper(color_ramp=color_mapping.color_ramp)
        self.contrast = color_mapping.contrast
        self.saturation = color_mapping.saturation
        self.use_color_ramp = color_mapping.use_color_ramp

    def __repr__(self):
        return '{}'.format(self.color_mapping)

    def __hash__(self):
        return hash(
            (
                self.blend_color.__hash__(),
                self.blend_factor,
                self.blend_type,
                self.brightness,
                self.color_ramp.__hash__(),
                self.contrast,
                self.saturation,
                self.use_color_ramp
            )
        )

    def __eq__(self, other):
        return \
            self.blend_color == other.blend_color \
            and isclose(self.blend_factor, other.blend_factor, abs_tol=_comparison_threshold()) \
            and self.blend_type == other.blend_type \
            and isclose(self.brightness, other.brightness, abs_tol=_comparison_threshold()) \
            and self.color_ramp == other.color_ramp \
            and isclose(self.contrast, other.contrast, abs_tol=_comparison_threshold()) \
            and isclose(self.saturation, other.saturation, abs_tol=_comparison_threshold()) \
            and self.use_color_ramp == other.use_color_ramp


class ColorRampWrapper:

    def __init__(self, color_ramp):
        self.color_ramp = color_ramp
        self.elements = [ColorRampElementWrapper(element) for element in color_ramp.elements]

    def __repr__(self):
        return '{}'.format(self.color_ramp)

    def __hash__(self):
        return hash(
            (
                self.color_ramp.color_mode,
                tuple(element.__hash__() for element in self.elements),
                self.color_ramp.hue_interpolation,
                self.color_ramp.interpolation
             )
        )

    def __eq__(self, other):
        return \
            self.color_ramp.color_mode == other.color_ramp.color_mode \
            and Counter(self.elements) == Counter(other.elements) \
            and self.color_ramp.hue_interpolation == other.color_ramp.hue_interpolation \
            and self.color_ramp.interpolation == other.color_ramp.interpolation


class ColorRampElementWrapper:

    def __init__(self, color_ramp_element):
        self.color_ramp_element = color_ramp_element
        self.alpha = color_ramp_element.alpha
        self.color = TupleLikeAttributeWrapper(color_ramp_element.color)
        self.position = color_ramp_element.position

    def __repr__(self):
        return '{}'.format(self.color_ramp_element)

    def __hash__(self):
        return hash(
            (
                self.alpha,
                self.color.__hash__(),
                self.position
             )
        )

    def __eq__(self, other):
        return \
            isclose(self.alpha, other.alpha, abs_tol=_comparison_threshold()) \
            and self.color == other.color \
            and isclose(self.position, other.position, abs_tol=_comparison_threshold())


class CurveMappingWrapper:

    def __init__(self, curve_mapping):
        self.curve_mapping = curve_mapping
        self.black_level = TupleLikeAttributeWrapper(attribute=curve_mapping.black_level)
        self.clip_max_x = curve_mapping.clip_max_x
        self.clip_max_y = curve_mapping.clip_max_y
        self.clip_min_x = curve_mapping.clip_min_x
        self.clip_min_y = curve_mapping.clip_min_y
        self.curves = [CurveMapWrapper(curve) for curve in curve_mapping.curves]
        self.tone = curve_mapping.tone
        self.use_clip = curve_mapping.use_clip
        self.white_level = TupleLikeAttributeWrapper(attribute=curve_mapping.white_level)

    def __repr__(self):
        return '{}'.format(self.curve_mapping)

    def __hash__(self):
        return hash(
            (
                self.black_level.__hash__(),
                self.clip_max_x,
                self.clip_max_y,
                self.clip_min_x,
                self.clip_min_y,
                tuple(curve.__hash__() for curve in self.curves),
                self.tone,
                self.use_clip,
                self.white_level.__hash__()
             )
        )

    def __eq__(self, other):
        return \
            self.black_level == other.black_level \
            and isclose(self.clip_max_x, other.clip_max_x, abs_tol=_comparison_threshold()) \
            and isclose(self.clip_max_y, other.clip_max_y, abs_tol=_comparison_threshold()) \
            and isclose(self.clip_min_x, other.clip_min_x, abs_tol=_comparison_threshold()) \
            and isclose(self.clip_min_y, other.clip_min_y, abs_tol=_comparison_threshold()) \
            and Counter(self.curves) == Counter(other.curves) \
            and self.tone == other.tone \
            and self.use_clip == other.use_clip \
            and self.white_level == other.white_level


class CurveMapWrapper:

    def __init__(self, curve):
        self.curve = curve
        self.points = [CurveMapPointWrapper(point) for point in curve.points]

    def __repr__(self):
        return '{}'.format(self.curve)

    def __hash__(self):
        return hash(
            (
                self.curve.extend if hasattr(self.curve, 'extend') else '',
                tuple(point.__hash__() for point in self.points)
            )
        )

    def __eq__(self, other):
        return \
            (self.curve.extend if hasattr(self.curve, 'extend') else '') == (other.curve.extend if hasattr(other.curve, 'extend') else '') \
            and Counter(self.points) == Counter(other.points)


class CurveMapPointWrapper:

    def __init__(self, curve_map_point):
        self.curve_map_point = curve_map_point
        self.handle_type = curve_map_point.handle_type
        self.location = TupleLikeAttributeWrapper(attribute=curve_map_point.location)

    def __repr__(self):
        return '{}'.format(self.curve_map_point)

    def __hash__(self):
        return hash(
            (
                self.handle_type,
                self.location.__hash__()
            )
        )

    def __eq__(self, other):
        return \
            self.handle_type == other.handle_type \
            and self.location == other.location


class TextureMappingWrapper:

    def __init__(self, texture_mapping):
        self.texture_mapping = texture_mapping
        self.mapping = texture_mapping.mapping
        self.mapping_x = texture_mapping.mapping_x
        self.mapping_y = texture_mapping.mapping_y
        self.mapping_z = texture_mapping.mapping_z
        self.max = TupleLikeAttributeWrapper(texture_mapping.max)
        self.min = TupleLikeAttributeWrapper(texture_mapping.min)
        self.rotation = EulerWrapper(euler=texture_mapping.rotation)
        self.scale = TupleLikeAttributeWrapper(texture_mapping.scale)
        self.translation = TupleLikeAttributeWrapper(texture_mapping.translation)
        self.use_max = texture_mapping.use_max
        self.use_min = texture_mapping.use_min
        self.vector_type = texture_mapping.vector_type

    def __repr__(self):
        return '{}'.format(self.texture_mapping)

    def __hash__(self):
        return hash(
            (
                self.mapping,
                self.mapping_x,
                self.mapping_y,
                self.mapping_z,
                self.max.__hash__(),
                self.min.__hash__(),
                self.rotation.__hash__(),
                self.scale.__hash__(),
                self.translation.__hash__(),
                self.use_max,
                self.use_min,
                self.vector_type
             )
        )

    def __eq__(self, other):
        return \
            self.mapping == other.mapping \
            and self.mapping_x == other.mapping_x \
            and self.mapping_y == other.mapping_y \
            and self.mapping_z == other.mapping_z \
            and self.max == other.max \
            and self.min == other.min \
            and self.rotation == other.rotation \
            and self.scale == other.scale \
            and self.translation == other.translation \
            and self.use_max == other.use_max \
            and self.use_min == other.use_min \
            and self.vector_type == other.vector_type


class ImageUserWrapper:

    def __init__(self, image_user):
        self.image_user = image_user

    def __repr__(self):
        return '{}'.format(self.image_user)

    def __hash__(self):
        return hash((self.image_user.frame_current,
                     self.image_user.frame_duration,
                     self.image_user.frame_offset,
                     self.image_user.frame_start,
                     self.image_user.multilayer_layer,
                     self.image_user.multilayer_pass,
                     self.image_user.multilayer_view,
                     self.image_user.use_auto_refresh,
                     self.image_user.use_cyclic
                     ))

    def __eq__(self, other):
        return self.image_user.frame_current == other.image_user.frame_current \
               and self.image_user.frame_duration == other.image_user.frame_duration \
               and self.image_user.frame_offset == other.image_user.frame_offset \
               and self.image_user.frame_start == other.image_user.frame_start \
               and self.image_user.multilayer_layer == other.image_user.multilayer_layer \
               and self.image_user.multilayer_pass == other.image_user.multilayer_pass \
               and self.image_user.multilayer_view == other.image_user.multilayer_view \
               and self.image_user.use_auto_refresh == other.image_user.use_auto_refresh \
               and self.image_user.use_cyclic == other.image_user.use_cyclic


class EulerWrapper:

    def __init__(self, euler):
        self.euler = euler

    def __repr__(self):
        return '{}'.format(self.euler)

    def __hash__(self):
        return hash(tuple(self.euler) + (self.euler.order,))

    def __eq__(self, other):
        return \
            self.euler.order == other.euler.order \
            and False not in (map(lambda t1, t2: isclose(t1, t2, abs_tol=_comparison_threshold()), tuple(self.euler), tuple(other.euler)))


class TupleLikeAttributeWrapper:

    def __init__(self, attribute):
        self.attribute = attribute

    def __repr__(self):
        return '{}'.format(self.attribute)

    def __hash__(self):
        threshold_digits = len(str(int(0.1 / _comparison_threshold())))
        return hash(
            tuple(map(lambda x: round(x, threshold_digits), tuple(self.attribute)))
        )

    def __eq__(self, other):
        return False not in (map(lambda t1, t2: isclose(t1, t2, abs_tol=_comparison_threshold()), tuple(self.attribute), tuple(other.attribute)))


class NodeInputOutputWrapper:

    def __init__(self, node_io):
        self.node_io = node_io
        if type(node_io.default_value) in [Vector, Color, bpy.types.bpy_prop_array]:
            self.default_value = TupleLikeAttributeWrapper(attribute=node_io.default_value)
        elif type(node_io.default_value) is Euler:
            self.default_value = EulerWrapper(euler=node_io.default_value)
        elif type(node_io.default_value) is float:
            threshold_digits = len(str(int(0.1 / _comparison_threshold())))
            self.default_value = round(node_io.default_value, threshold_digits)
        else:
            self.default_value = node_io.default_value

    def __repr__(self):
        return '{}: {}'.format(self.node_io, self.node_io.default_value)

    def __hash__(self):
        if type(self.node_io.default_value) in [Vector, Color, bpy.types.bpy_prop_array]:
            return hash(
                (
                    type(self.node_io.default_value),
                    self.default_value.__hash__()
                )
            )
        elif type(self.node_io.default_value) is Euler:
            return self.default_value.__hash__()
        else:
            return hash(self.default_value)

    def __eq__(self, other):
        return self.default_value == other.default_value


class LinkWrapper:

    def __init__(self, link):
        self.link = link
        self.from_node = NodeWrapper(link.from_node)
        self.to_node = NodeWrapper(link.to_node)

    def __repr__(self):
        return '{}'.format(self.link)

    def __hash__(self):
        return hash(
            (
                self.from_node.__hash__(),
                self.to_node.__hash__(),
                self.link.from_node.outputs.values().index(self.link.from_socket),
                self.link.to_node.inputs.values().index(self.link.to_socket)
            )
        )

    def __eq__(self, other):
        return \
            self.from_node == other.from_node \
            and self.to_node == other.to_node \
            and self.link.from_node.outputs.values().index(self.link.from_socket) == other.link.from_node.outputs.values().index(other.link.from_socket) \
            and self.link.to_node.inputs.values().index(self.link.to_socket) == other.link.to_node.inputs.values().index(other.link.to_socket)


_OBJECT_DATA_COLLECTIONS = {
    'MESH': 'meshes',
    'CURVE': 'curves',
    'SURFACE': 'curves',
    'FONT': 'curves',
    'META': 'metaballs',
    'ARMATURE': 'armatures',
    'LATTICE': 'lattices',
    'LIGHT': 'lights',
    'CAMERA': 'cameras',
    'SPEAKER': 'speakers',
    'LIGHT_PROBE': 'lightprobes',
    'VOLUME': 'volumes',
    'GREASEPENCIL': 'grease_pencils',
    'GPENCIL': 'grease_pencils',
    'CURVES': 'hair_curves',
    'POINTCLOUD': 'pointclouds',
}

_NUMBERED_SUFFIX_RE = re.compile(r'(?:\.[0-9]{3,})+\s*$')


def _is_id_editable(id_block):
    return bool(getattr(id_block, 'is_editable', id_block.library is None))


def _live_scene_collections():
    live = set()
    for scene in bpy.data.scenes:
        root = scene.collection
        if root is not None:
            live.add(root)
            live.update(root.children_recursive)
    return live


def _collect_dead_collections(live_collections):
    """Return collections unreachable from any scene, instance, or live datablock."""
    candidates = {
        col for col in bpy.data.collections
        if col not in live_collections and col.library is None and not col.use_fake_user
    }
    if not candidates:
        return set()
    col_refs = bpy.data.user_map(subset=candidates)
    changed = True
    while changed:
        changed = False
        for col in list(candidates):
            refs = col_refs.get(col, set())
            if any(ref is not col and ref not in candidates for ref in refs):
                candidates.remove(col)
                changed = True
    return candidates


def _collect_dead_objects(live_scene_objects, dead_collections):
    """Return unreferenced objects not in any scene (including dead hierarchies/collections)."""
    candidates = {
        obj for obj in bpy.data.objects
        if (
            obj not in live_scene_objects
            and obj.library is None
            and _is_id_editable(obj)
            and not obj.use_fake_user
        )
    }
    if not candidates:
        return set()
    obj_refs = bpy.data.user_map(subset=candidates)
    changed = True
    while changed:
        changed = False
        for obj in list(candidates):
            refs = obj_refs.get(obj, set())
            if any(
                ref is not obj and ref not in candidates and ref not in dead_collections
                for ref in refs
            ):
                candidates.remove(obj)
                changed = True
    return candidates


def _data_collection_for_object(obj):
    attr_name = _OBJECT_DATA_COLLECTIONS.get(obj.type)
    if not attr_name:
        return None
    return getattr(bpy.data, attr_name, None)


def _remove_dead_data_blocker(data_collection, target_data, base_name):
    blocker = data_collection.get((base_name, None))
    if (
        blocker is None
        or blocker == target_data
        or blocker.library is not None
        or not _is_id_editable(blocker)
        or blocker.users != 0
        or blocker.use_fake_user
    ):
        return False
    refs = bpy.data.user_map(subset={blocker}).get(blocker, set())
    if any(ref is not blocker for ref in refs):
        return False
    data_collection.remove(blocker)
    return True


def _purge_unused_orphan_meshes():
    candidates = {
        mesh for mesh in bpy.data.meshes
        if mesh.library is None and _is_id_editable(mesh) and mesh.users == 0 and not mesh.use_fake_user
    }
    if not candidates:
        return 0
    mesh_refs = bpy.data.user_map(subset=candidates)
    removed = 0
    for mesh in list(candidates):
        refs = mesh_refs.get(mesh, set())
        if any(ref is not mesh for ref in refs):
            continue
        bpy.data.meshes.remove(mesh)
        removed += 1
    return removed


def _describe_blocker(blocker, current_scene_objects):
    if blocker in current_scene_objects:
        hidden_tag = ''
        try:
            if blocker.hide_viewport or blocker.hide_get():
                hidden_tag = '、已隐藏'
        except RuntimeError:
            hidden_tag = '、未在当前视图层'
        return f'当前场景({blocker.type}{hidden_tag})'
    if blocker.library is not None:
        return '外部链接库'
    if blocker.use_fake_user:
        return f'伪用户保护({blocker.type})'
    return f'其他场景或数据引用({blocker.type})'


def clean_object_name_suffixes(
    context,
    *,
    selected_only=False,
    only_mesh=False,
    clean_data_names=True,
    purge_orphans=True,
):
    """Strip .001-style suffixes from object names (and their datablocks) when unobstructed."""
    live_scene_objects = {
        obj for scene in bpy.data.scenes for obj in scene.objects
    }
    live_collections = _live_scene_collections()
    dead_collections = _collect_dead_collections(live_collections)
    dead_objects = _collect_dead_objects(live_scene_objects, dead_collections)

    source_objects = context.selected_objects if selected_only else context.scene.objects
    current_scene_objects = set(context.scene.objects)
    targets = sorted(
        (obj for obj in source_objects if not only_mesh or obj.type == 'MESH'),
        key=lambda item: item.name,
    )

    renamed_objects = 0
    renamed_data = 0
    skipped_objects = 0
    removed_object_blockers = 0
    removed_data_blockers = 0
    name_conflicts = []

    for obj in targets:
        match = _NUMBERED_SUFFIX_RE.search(obj.name)
        if match is None:
            continue
        original_name = obj.name
        base_name = original_name[:match.start()]
        if not base_name:
            continue
        if not _is_id_editable(obj):
            skipped_objects += 1
            if len(name_conflicts) < 3:
                name_conflicts.append(f'{original_name}（物体只读）')
            continue

        obj.name = base_name
        if obj.name == base_name:
            renamed_objects += 1
            continue
        obj.name = original_name

        blocker = bpy.data.objects.get((base_name, None))
        if blocker is not None and blocker in dead_objects:
            bpy.data.objects.remove(blocker, do_unlink=True)
            dead_objects.discard(blocker)
            removed_object_blockers += 1
            blocker = None

        if blocker is not None:
            skipped_objects += 1
            if len(name_conflicts) < 3:
                where = _describe_blocker(blocker, current_scene_objects)
                name_conflicts.append(f'{original_name}（原名 {base_name} 已被{where}占用）')
            continue

        obj.name = base_name
        if obj.name == base_name:
            renamed_objects += 1
        else:
            obj.name = original_name
            skipped_objects += 1

    if purge_orphans and dead_objects:
        for dead_obj in list(dead_objects):
            try:
                bpy.data.objects.remove(dead_obj, do_unlink=True)
                removed_object_blockers += 1
            except ReferenceError:
                pass
        dead_objects.clear()

    if clean_data_names:
        processed_data = set()
        for obj in targets:
            data = obj.data
            if data is None or data.library is not None or not _is_id_editable(data):
                continue
            pointer = data.as_pointer()
            if pointer in processed_data:
                continue
            processed_data.add(pointer)

            match = _NUMBERED_SUFFIX_RE.search(data.name)
            if match is None:
                continue
            original_data_name = data.name
            base_data_name = original_data_name[:match.start()]
            if not base_data_name:
                continue

            data.name = base_data_name
            if data.name == base_data_name:
                renamed_data += 1
                continue
            data.name = original_data_name

            data_collection = _data_collection_for_object(obj)
            if data_collection is not None and _remove_dead_data_blocker(
                data_collection, data, base_data_name
            ):
                removed_data_blockers += 1
                data.name = base_data_name
                if data.name == base_data_name:
                    renamed_data += 1
                else:
                    data.name = original_data_name

    if purge_orphans:
        removed_data_blockers += _purge_unused_orphan_meshes()

    return {
        'checked_objects': len(targets),
        'renamed_objects': renamed_objects,
        'renamed_data': renamed_data,
        'skipped_objects': skipped_objects,
        'removed_object_blockers': removed_object_blockers,
        'removed_data_blockers': removed_data_blockers,
        'name_conflicts': name_conflicts,
    }


class UVMM_OT_CleanObjectSuffixes(Operator):
    bl_idname = 'uvmm.clean_object_suffixes'
    bl_label = '清理模型后缀'
    bl_description = '清理物体及网格数据块末尾的 .001 等数字后缀，并自动释放残留的孤立/幽灵占用数据；真实重名物体会保留后缀'
    bl_options = {'REGISTER', 'UNDO'}

    selected_only: BoolProperty(
        name='仅处理选中物体',
        description='开启时仅清理当前选中的物体；关闭时清理当前场景全部物体',
        default=False,
    )

    only_mesh: BoolProperty(
        name='仅处理网格物体',
        description='开启时仅处理网格物体；关闭时同时处理空物体、曲线、骨骼等其他物体',
        default=False,
    )

    clean_data_names: BoolProperty(
        name='同步清理网格数据块后缀',
        description='同步去掉物体底层网格等数据块名称末尾的 .001 后缀，防止导出或大纲展开时仍显示后缀',
        default=True,
    )

    purge_orphans: BoolProperty(
        name='清理残留孤立数据',
        description='清理未在任何场景使用的孤立物体与网格数据块，避免删除后重新导入再次产生 .001 后缀',
        default=True,
    )

    def draw(self, context):
        layout = self.layout
        layout.prop(self, 'selected_only')
        layout.prop(self, 'only_mesh')
        layout.prop(self, 'clean_data_names')
        layout.prop(self, 'purge_orphans')

    def execute(self, context):
        result = clean_object_name_suffixes(
            context,
            selected_only=self.selected_only,
            only_mesh=self.only_mesh,
            clean_data_names=self.clean_data_names,
            purge_orphans=self.purge_orphans,
        )
        if (
            result['renamed_objects'] == 0
            and result['renamed_data'] == 0
            and result['removed_object_blockers'] == 0
            and result['removed_data_blockers'] == 0
            and result['skipped_objects'] == 0
        ):
            scope = '所选物体' if self.selected_only else '当前场景'
            self.report(
                {'INFO'},
                f"清理模型后缀：{scope}未发现可清理的 .001 等数字后缀（共检查 {result['checked_objects']} 个物体）",
            )
            return {'FINISHED'}

        summary = (
            f"清理模型后缀完成：修正物体名 {result['renamed_objects']} 个、"
            f"数据块名 {result['renamed_data']} 个，"
            f"释放残留孤立物体 {result['removed_object_blockers']} 个、"
            f"孤立网格 {result['removed_data_blockers']} 个"
        )
        if result['skipped_objects']:
            summary += f"，跳过冲突或只读物体 {result['skipped_objects']} 个"
        if result['name_conflicts']:
            summary += '：' + '；'.join(result['name_conflicts'])
        report_level = {'WARNING'} if result['renamed_objects'] == 0 and result['skipped_objects'] > 0 else {'INFO'}
        self.report(report_level, summary)
        return {'FINISHED'}


class UVMM_OT_CleanDuplicateMaterials(Operator):
    bl_idname = 'uvmm.clean_duplicate_materials'
    bl_label = '清理材质'
    bl_description = '合并同名数字后缀材质；原名称空缺时去掉 .001 等后缀，恢复原名'
    bl_options = {'REGISTER', 'UNDO'}

    remove_unused: BoolProperty(
        name='清理未使用材质',
        description='合并重复材质后，再删除所有没有用户引用的材质数据块',
        default=False,
    )

    def draw(self, context):
        self.layout.prop(self, 'remove_unused', text='清理未使用材质')

    def execute(self, context):
        materials = bpy.data.materials
        removed_slots = M_Cleaner.clear_duplicate_material_slots(
            objects=bpy.data.objects,
            context=context,
        )
        removed_duplicates, restored_names = M_Cleaner.clear_numbered_duplicate_materials(materials=materials)
        removed_unused = 0
        if self.remove_unused:
            before = len(materials)
            M_Cleaner.remove_unused_materials(materials=materials)
            removed_unused = before - len(materials)
        self.report(
            {'INFO'},
            f'清理材质完成：移除 {removed_slots} 个重复槽、{removed_duplicates} 个重复副本，'
            f'去掉数字后缀 {restored_names} 个，'
            f'清理未使用材质 {removed_unused} 个',
        )
        return {'FINISHED'}


class UVMM_OT_MergeMaterialsByName(Operator):
    bl_idname = 'uvmm.merge_materials_by_name'
    bl_label = '按名称合并材质'
    bl_description = '按 M-Cleaner 原有名称及 Blender 数字后缀规则合并材质'
    bl_options = {'REGISTER', 'UNDO'}

    remove_unused: BoolProperty(
        name='清理未使用材质',
        description='按名称合并后，再删除所有没有用户引用的材质数据块',
        default=False,
    )

    def draw(self, context):
        self.layout.prop(self, 'remove_unused', text='清理未使用材质')

    def execute(self, context):
        materials = bpy.data.materials
        M_Cleaner.merge_by_name(objects=bpy.data.objects, materials=materials)
        if self.remove_unused:
            M_Cleaner.remove_unused_materials(materials=materials)
        return {'FINISHED'}


class UVMM_OT_CleanDuplicateImages(Operator):
    bl_idname = 'uvmm.clean_duplicate_images'
    bl_label = '清理重复贴图'
    bl_description = '按 M-Cleaner 原有图片名称后缀规则合并重复图片并修复命名'
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        removed, renamed = M_Cleaner.clear_duplicate_images()
        self.report({'INFO'}, f'重复贴图清理完成：移除 {removed} 个副本，修正 {renamed} 个名称')
        return {'FINISHED'}


_OPERATOR_CLASSES = (
    UVMM_OT_CleanObjectSuffixes,
    UVMM_OT_CleanDuplicateMaterials,
    UVMM_OT_MergeMaterialsByName,
    UVMM_OT_CleanDuplicateImages,
)


def register():
    for cls in _OPERATOR_CLASSES:
        bpy.utils.register_class(cls)


def unregister():
    for cls in reversed(_OPERATOR_CLASSES):
        bpy.utils.unregister_class(cls)

