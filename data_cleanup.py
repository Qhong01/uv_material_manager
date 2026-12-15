# Nikita Akimov
# interplanety@interplanety.org
#
# GitHub
#   https://github.com/Korchy/blender_material_cleaner

from collections import Counter
from math import isclose
import re
import bpy
from bpy.props import (
    BoolProperty,
    CollectionProperty,
    EnumProperty,
    IntProperty,
    PointerProperty,
    StringProperty,
)
from mathutils import Vector, Color, Euler
from bpy.types import Operator, PropertyGroup, UIList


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
        raw_cond = re.compile(r'.*\.\d{3}$') # xxx.001, xxx.002, ...
        # for objects material slots
        for obj in objects:
            material_slots = [slot for slot in obj.material_slots if slot.material is not None and not slot.is_property_readonly('material')]
            for material_slot in material_slots:
                material = material_slot.material
                material_name_truncated = re.escape(material.name[:-4] if re.match(raw_cond, material.name) else material.name)
                material_cond = re.compile(r'^' + material_name_truncated + r'$|^' + material_name_truncated + r'\.\d{3}$')    # material_name.001, material_name.002, ...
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


_OBJECT_TYPE_ICONS = {
    'MESH': 'OUTLINER_OB_MESH',
    'CURVE': 'OUTLINER_OB_CURVE',
    'SURFACE': 'OUTLINER_OB_SURFACE',
    'META': 'OUTLINER_OB_META',
    'FONT': 'OUTLINER_OB_FONT',
    'ARMATURE': 'OUTLINER_OB_ARMATURE',
    'LATTICE': 'OUTLINER_OB_LATTICE',
    'EMPTY': 'OUTLINER_OB_EMPTY',
    'LIGHT': 'OUTLINER_OB_LIGHT',
    'CAMERA': 'OUTLINER_OB_CAMERA',
    'SPEAKER': 'OUTLINER_OB_SPEAKER',
    'FORCE': 'OUTLINER_OB_FORCE_FIELD',
    'LIGHT_PROBE': 'OUTLINER_OB_LIGHTPROBE',
    'VOLUME': 'OUTLINER_OB_VOLUME',
    'GREASEPENCIL': 'OUTLINER_OB_GREASEPENCIL',
    'GPENCIL': 'OUTLINER_OB_GREASEPENCIL',
    'CURVES': 'OUTLINER_OB_CURVES',
    'POINTCLOUD': 'OUTLINER_OB_POINTCLOUD',
}

_RENAME_SCOPE_ITEMS = (
    ('SELECTED', '仅选中', '仅处理当前选中的物体'),
    ('VISIBLE', '当前可见', '处理当前场景中所有可见物体'),
    ('ALL', '全部场景', '处理当前场景中的所有物体（含隐藏物体）'),
)

_REMOVE_MODE_ITEMS = (
    ('PATTERN', '按样式', '按输入的文本样式移除（支持自动识别数字）'),
    ('COUNT', '按字符数', '直接移除开头或末尾指定数量的字符'),
)


def _is_id_editable(id_block):
    return bool(getattr(id_block, 'is_editable', id_block.library is None))


def _data_collection_for_object(obj):
    attr_name = _OBJECT_DATA_COLLECTIONS.get(obj.type)
    if not attr_name:
        return None
    return getattr(bpy.data, attr_name, None)


def _build_pattern_unit(pattern, match_digits=True):
    if not pattern:
        return ''
    if match_digits:
        parts = re.split(r'(\d+)', pattern)
        return ''.join('[0-9]+' if part.isdigit() else re.escape(part) for part in parts if part)
    return re.escape(pattern)


def compile_prefix_regex(pattern, match_digits=True):
    """Build a start-of-string regex from a user prefix pattern."""
    unit = _build_pattern_unit(pattern, match_digits=match_digits)
    if not unit:
        return None
    return re.compile(f'^{unit}')


def compile_suffix_regex(pattern, match_digits=True):
    """Build an end-of-string regex from a user suffix pattern.

    When match_digits is True, digit runs in the pattern match any digits
    (e.g. '.001' matches '.001', '.002', '.12', '.1234', and chained '.001.002').
    """
    unit = _build_pattern_unit(pattern, match_digits=match_digits)
    if not unit:
        return None
    return re.compile(f'(?:{unit})+$')


def strip_suffix_by_pattern(name, regex):
    if not name or regex is None:
        return name
    match = regex.search(name)
    if match is None:
        return name
    stripped = name[:match.start()]
    return stripped if stripped else name


def _collect_scope_objects(context, scope):
    view_layer = getattr(context, 'view_layer', None)
    scene = getattr(context, 'scene', None)
    if scope == 'SELECTED':
        source = getattr(context, 'selected_objects', None)
        if not source and view_layer is not None:
            source = [obj for obj in view_layer.objects if obj.select_get(view_layer=view_layer)]
        elif source is None:
            source = ()
    elif scope == 'VISIBLE':
        source = getattr(context, 'visible_objects', None)
        if source is None:
            if view_layer is not None:
                source = [obj for obj in view_layer.objects if obj.visible_get(view_layer=view_layer)]
            else:
                source = [obj for obj in (scene.objects if scene else ()) if obj.visible_get()]
    else:
        source = scene.objects if scene else ()
    return sorted(list(source), key=lambda item: item.name)


def build_batch_rename_rules(state):
    """Compile active rename pipeline rules from state for fast repeated evaluation."""
    prefix_regex = None
    prefix_count = 0
    if state.enable_remove_prefix:
        if state.prefix_mode == 'PATTERN':
            prefix_regex = compile_prefix_regex(state.prefix_pattern, match_digits=state.prefix_match_digits)
        else:
            prefix_count = max(0, int(state.prefix_count))

    suffix_regex = None
    suffix_count = 0
    if state.enable_remove_suffix:
        if state.suffix_mode == 'PATTERN':
            suffix_regex = compile_suffix_regex(state.suffix_pattern, match_digits=state.suffix_match_digits)
        else:
            suffix_count = max(0, int(state.suffix_count))

    return {
        'enable_remove_prefix': state.enable_remove_prefix,
        'prefix_mode': state.prefix_mode,
        'prefix_regex': prefix_regex,
        'prefix_count': prefix_count,
        'enable_remove_suffix': state.enable_remove_suffix,
        'suffix_mode': state.suffix_mode,
        'suffix_regex': suffix_regex,
        'suffix_count': suffix_count,
    }


def apply_batch_rename_rules(name, rules):
    """Apply active rename pipeline rules and return (new_name, is_invalid)."""
    result = name
    if rules['enable_remove_prefix']:
        if rules['prefix_mode'] == 'PATTERN':
            regex = rules['prefix_regex']
            if regex is not None:
                match = regex.search(result)
                if match is not None:
                    result = result[match.end():]
        else:
            count = rules['prefix_count']
            if count > 0:
                result = result[count:] if count < len(result) else ''

    if result and rules['enable_remove_suffix']:
        if rules['suffix_mode'] == 'PATTERN':
            regex = rules['suffix_regex']
            if regex is not None:
                match = regex.search(result)
                if match is not None:
                    result = result[:match.start()]
        else:
            count = rules['suffix_count']
            if count > 0:
                result = result[:-count] if count < len(result) else ''

    is_invalid = (result == '' and result != name)
    return result, is_invalid


def refresh_batch_rename_preview(state, context=None):
    """Rebuild the dual-column preview collection in WindowManager."""
    if state is None:
        return
    ctx = context or bpy.context
    objects = _collect_scope_objects(ctx, state.scope)
    rules = build_batch_rename_rules(state)

    state.preview_items.clear()
    total_count = 0
    changed_count = 0
    invalid_count = 0

    for obj in objects:
        if not _is_id_editable(obj):
            continue
        total_count += 1
        old_name = obj.name
        new_name, is_invalid = apply_batch_rename_rules(old_name, rules)
        will_change = (not is_invalid) and (new_name != old_name)
        if will_change:
            changed_count += 1
        elif is_invalid:
            invalid_count += 1

        if state.only_show_changed and not will_change and not is_invalid:
            continue

        item = state.preview_items.add()
        item.old_name = old_name
        item.new_name = new_name if not is_invalid else ''
        item.icon_name = _OBJECT_TYPE_ICONS.get(obj.type, 'OBJECT_DATA')
        item.will_change = will_change
        item.is_invalid = is_invalid

    state.preview_total_count = total_count
    state.preview_changed_count = changed_count
    state.preview_invalid_count = invalid_count
    if state.preview_index >= len(state.preview_items):
        state.preview_index = max(0, len(state.preview_items) - 1)


def _on_renamer_state_update(self, context):
    refresh_batch_rename_preview(self, context)


def _remove_zero_user_orphan(id_collection, target_id, name):
    blocker = id_collection.get((name, None))
    if (
        blocker is None
        or blocker == target_id
        or blocker.library is not None
        or not _is_id_editable(blocker)
        or blocker.users != 0
        or blocker.use_fake_user
    ):
        return False
    refs = bpy.data.user_map(subset={blocker}).get(blocker, set())
    if any(ref is not blocker for ref in refs):
        return False
    id_collection.remove(blocker)
    return True


def _rename_id_block(id_block, id_collection, new_name, force_swap=True):
    """Rename an ID block. When force_swap=True, match Blender's manual UI rename
    by pushing any external blocker aside so this block receives exact new_name."""
    if not force_swap:
        id_block.name = new_name
        return

    if id_collection is not None:
        _remove_zero_user_orphan(id_collection, id_block, new_name)

    if hasattr(id_block, 'rename'):
        try:
            id_block.rename(new_name, mode='ALWAYS')
            if id_block.name == new_name:
                return
        except Exception:
            pass

    if id_collection is not None:
        blocker = id_collection.get((new_name, None))
        if (
            blocker is not None
            and blocker != id_block
            and blocker.library is None
            and _is_id_editable(blocker)
        ):
            blocker.name = f'{new_name}__uvmm_swap__'
            id_block.name = new_name
            blocker.name = new_name
            return

    id_block.name = new_name


def execute_batch_rename(context, state):
    """Apply the configured batch rename pipeline to target objects (and optionally datablocks)."""
    targets = _collect_scope_objects(context, state.scope)
    rules = build_batch_rename_rules(state)

    matched_objects = 0
    renamed_objects = 0
    renamed_data = 0
    skipped_invalid = 0

    planned_objects = []
    claimed_object_names = set()
    for obj in targets:
        if not _is_id_editable(obj):
            continue
        old_name = obj.name
        new_name, is_invalid = apply_batch_rename_rules(old_name, rules)
        if is_invalid:
            skipped_invalid += 1
            claimed_object_names.add(old_name)
            continue
        if new_name == old_name:
            claimed_object_names.add(old_name)
            continue
        planned_objects.append((obj, old_name, new_name))

    for obj, old_name, new_name in planned_objects:
        matched_objects += 1
        force_swap = new_name not in claimed_object_names
        _rename_id_block(obj, bpy.data.objects, new_name, force_swap=force_swap)
        claimed_object_names.add(obj.name)
        if obj.name != old_name:
            renamed_objects += 1

    if state.clean_data_names:
        processed_data = set()
        planned_data = []
        claimed_data_names = {}
        for obj in targets:
            data = obj.data
            if data is None or data.library is not None or not _is_id_editable(data):
                continue
            pointer = data.as_pointer()
            if pointer in processed_data:
                continue
            processed_data.add(pointer)

            data_collection = _data_collection_for_object(obj)
            col_key = obj.type
            claimed_set = claimed_data_names.setdefault(col_key, set())
            old_data_name = data.name
            new_data_name, is_invalid = apply_batch_rename_rules(old_data_name, rules)
            if is_invalid or new_data_name == old_data_name:
                claimed_set.add(old_data_name)
                continue
            planned_data.append((data, data_collection, col_key, old_data_name, new_data_name))

        for data, data_collection, col_key, old_data_name, new_data_name in planned_data:
            claimed_set = claimed_data_names[col_key]
            force_swap = new_data_name not in claimed_set
            _rename_id_block(data, data_collection, new_data_name, force_swap=force_swap)
            claimed_set.add(data.name)
            if data.name != old_data_name:
                renamed_data += 1

    return {
        'matched_objects': matched_objects,
        'renamed_objects': renamed_objects,
        'renamed_data': renamed_data,
        'skipped_invalid': skipped_invalid,
    }


class UVMMBatchRenamePreviewItem(PropertyGroup):
    old_name: StringProperty(name='当前名称', default='')
    new_name: StringProperty(name='修改后名称', default='')
    icon_name: StringProperty(name='图标', default='OBJECT_DATA')
    will_change: BoolProperty(default=False)
    is_invalid: BoolProperty(default=False)


class UVMMBatchRenamerState(PropertyGroup):
    scope: EnumProperty(
        name='范围',
        items=_RENAME_SCOPE_ITEMS,
        default='VISIBLE',
        update=_on_renamer_state_update,
    )
    clean_data_names: BoolProperty(
        name='同步修改数据块名',
        description='同时按相同规则修改物体底层网格等数据块名称',
        default=True,
    )
    only_show_changed: BoolProperty(
        name='仅显示有变化',
        description='开启时预览列表仅显示将被修改的物体；关闭时显示范围内全部物体',
        default=True,
        update=_on_renamer_state_update,
    )

    # 模块 1：移除前缀
    enable_remove_prefix: BoolProperty(
        name='移除前缀',
        description='启用移除名称开头的前缀',
        default=False,
        update=_on_renamer_state_update,
    )
    prefix_mode: EnumProperty(
        name='前缀方式',
        items=_REMOVE_MODE_ITEMS,
        default='PATTERN',
        update=_on_renamer_state_update,
    )
    prefix_pattern: StringProperty(
        name='前缀样式',
        description='要移除的开头前缀样式，例如 SM_、SK_、01_',
        default='SM_',
        update=_on_renamer_state_update,
    )
    prefix_match_digits: BoolProperty(
        name='识别数字',
        description='自动将前缀样式中的数字识别为任意数字（例如 01_ 会同时匹配 02_、15_ 等）',
        default=True,
        update=_on_renamer_state_update,
    )
    prefix_count: IntProperty(
        name='开头字符数',
        description='直接移除名称开头的指定字符数量',
        default=3,
        min=0,
        max=64,
        update=_on_renamer_state_update,
    )

    # 模块 2：移除后缀
    enable_remove_suffix: BoolProperty(
        name='移除后缀',
        description='启用移除名称末尾的后缀',
        default=True,
        update=_on_renamer_state_update,
    )
    suffix_mode: EnumProperty(
        name='后缀方式',
        items=_REMOVE_MODE_ITEMS,
        default='PATTERN',
        update=_on_renamer_state_update,
    )
    suffix_pattern: StringProperty(
        name='后缀样式',
        description='要移除的末尾后缀样式，例如 .001、_001、(1)、_copy',
        default='.001',
        update=_on_renamer_state_update,
    )
    suffix_match_digits: BoolProperty(
        name='识别数字',
        description='自动将后缀样式中的数字识别为任意数字（例如 .001 会同时匹配 .002、.003、.12 等）',
        default=True,
        update=_on_renamer_state_update,
    )
    suffix_count: IntProperty(
        name='末尾字符数',
        description='直接移除名称末尾的指定字符数量',
        default=4,
        min=0,
        max=64,
        update=_on_renamer_state_update,
    )

    preview_items: CollectionProperty(type=UVMMBatchRenamePreviewItem)
    preview_index: IntProperty(default=0)
    preview_total_count: IntProperty(default=0)
    preview_changed_count: IntProperty(default=0)
    preview_invalid_count: IntProperty(default=0)


_RENAMER_WINDOW_PTR = 0
_SAVED_ACTIVE_SECTION = None
_GUARDED_PREF_POLLS = {}


def _find_renamer_window(wm=None):
    if not _RENAMER_WINDOW_PTR:
        return None
    manager = wm or getattr(bpy.context, 'window_manager', None)
    if manager is None:
        return None
    for win in manager.windows:
        if win.as_pointer() == _RENAMER_WINDOW_PTR:
            return win
    return None


def _is_renamer_window(context):
    if not _RENAMER_WINDOW_PTR or context is None:
        return False
    win = getattr(context, 'window', None)
    return win is not None and win.as_pointer() == _RENAMER_WINDOW_PTR


def _install_pref_panel_guards():
    for name in ('USERPREF_PT_developer_tools', 'USERPREF_PT_save_preferences'):
        cls = getattr(bpy.types, name, None)
        if cls is None or cls in _GUARDED_PREF_POLLS:
            continue
        orig_poll = cls.__dict__.get('poll')
        if orig_poll is None:
            continue
        orig_func = orig_poll.__func__ if isinstance(orig_poll, classmethod) else orig_poll

        @classmethod
        def _guarded_poll(panel_cls, context, _orig=orig_func):
            if _is_renamer_window(context):
                return False
            return _orig(panel_cls, context)

        _GUARDED_PREF_POLLS[cls] = orig_poll
        cls.poll = _guarded_poll


def _remove_pref_panel_guards():
    for cls, orig_poll in list(_GUARDED_PREF_POLLS.items()):
        try:
            cls.poll = orig_poll
        except (ReferenceError, AttributeError, TypeError):
            pass
    _GUARDED_PREF_POLLS.clear()


def _cleanup_renamer_window_state():
    global _RENAMER_WINDOW_PTR, _SAVED_ACTIVE_SECTION
    _RENAMER_WINDOW_PTR = 0
    if _SAVED_ACTIVE_SECTION is not None:
        prefs = getattr(bpy.context, 'preferences', None)
        if prefs is not None:
            try:
                prefs.active_section = _SAVED_ACTIVE_SECTION
            except (TypeError, ValueError, AttributeError):
                pass
        _SAVED_ACTIVE_SECTION = None
    _remove_pref_panel_guards()
    if bpy.app.timers.is_registered(_watch_renamer_window):
        bpy.app.timers.unregister(_watch_renamer_window)


def _watch_renamer_window():
    if not _RENAMER_WINDOW_PTR:
        return None
    if _find_renamer_window() is None:
        _cleanup_renamer_window_state()
        return None
    return 0.4


def _tag_all_windows_redraw(wm=None):
    manager = wm or getattr(bpy.context, 'window_manager', None)
    if manager is None:
        return
    for win in manager.windows:
        screen = getattr(win, 'screen', None)
        if screen is None:
            continue
        for area in screen.areas:
            area.tag_redraw()


def _close_renamer_window_deferred():
    win = _find_renamer_window()
    _cleanup_renamer_window_state()
    if win is not None:
        try:
            with bpy.context.temp_override(window=win):
                bpy.ops.wm.window_close()
        except (RuntimeError, ReferenceError, AttributeError):
            pass
    _tag_all_windows_redraw()
    return None


def _schedule_close_renamer_window():
    global _RENAMER_WINDOW_PTR
    # 立即解除窗口指针标记，避免关闭过渡期间重绘面板
    win = _find_renamer_window()
    if win is None:
        _cleanup_renamer_window_state()
        return
    if not bpy.app.timers.is_registered(_close_renamer_window_deferred):
        bpy.app.timers.register(_close_renamer_window_deferred, first_interval=0.0)


def _open_renamer_floating_window(context):
    global _RENAMER_WINDOW_PTR, _SAVED_ACTIVE_SECTION
    if bpy.app.background:
        return None
    wm = getattr(context, 'window_manager', None)
    if wm is None:
        return None

    existing_win = _find_renamer_window(wm)
    if existing_win is not None and existing_win.screen is not None:
        for area in existing_win.screen.areas:
            area.tag_redraw()
        return existing_win

    before_ptrs = {w.as_pointer() for w in wm.windows}
    has_open_pref = any(
        area.type == 'PREFERENCES'
        for win in wm.windows
        if win.screen is not None
        for area in win.screen.areas
    )

    prefs = getattr(context, 'preferences', None)
    prev_section = prefs.active_section if prefs is not None else None
    _install_pref_panel_guards()

    opened = False
    try:
        if not has_open_pref:
            if prefs is not None:
                prefs.active_section = 'DEVELOPER_TOOLS'
            res = bpy.ops.screen.userpref_show('INVOKE_DEFAULT')
            opened = ('FINISHED' in res)
        if not opened:
            target_area = getattr(context, 'area', None)
            if target_area is None and getattr(context, 'screen', None) is not None and context.screen.areas:
                target_area = context.screen.areas[0]
            if target_area is not None:
                with context.temp_override(window=context.window, area=target_area):
                    res = bpy.ops.screen.area_dupli('INVOKE_DEFAULT')
                    opened = ('FINISHED' in res)
    except (RuntimeError, AttributeError, TypeError):
        opened = False

    new_win = next((w for w in wm.windows if w.as_pointer() not in before_ptrs), None)
    if not opened or new_win is None or new_win.screen is None or not new_win.screen.areas:
        if prefs is not None and prev_section is not None:
            try:
                prefs.active_section = prev_section
            except (TypeError, ValueError, AttributeError):
                pass
        _remove_pref_panel_guards()
        return None

    _RENAMER_WINDOW_PTR = new_win.as_pointer()
    _SAVED_ACTIVE_SECTION = prev_section
    if prefs is not None:
        prefs.active_section = 'DEVELOPER_TOOLS'

    area = new_win.screen.areas[0]
    if area.type != 'PREFERENCES':
        area.type = 'PREFERENCES'
    space = getattr(getattr(area, 'spaces', None), 'active', None)
    if space is not None:
        space.show_region_header = False
        space.show_region_ui = False
        if hasattr(space, 'filter_text'):
            space.filter_text = ''

    if not bpy.app.timers.is_registered(_watch_renamer_window):
        bpy.app.timers.register(_watch_renamer_window, first_interval=0.4)
    area.tag_redraw()
    return new_win


def _draw_batch_rename_body(layout, state, *, show_refresh=True):
    # 1. 作用范围栏
    top_row = layout.row(align=True)
    scope_row = top_row.row(align=True)
    scope_row.prop(state, 'scope', expand=True)
    top_row.separator(factor=1.2)
    top_row.prop(state, 'clean_data_names')
    if show_refresh:
        top_row.separator(factor=0.6)
        top_row.operator('uvmm.batch_rename_refresh_preview', text='', icon='FILE_REFRESH')

    # 2. 规则卡片：移除前缀
    prefix_box = layout.box()
    p_head = prefix_box.row(align=True)
    p_head.prop(state, 'enable_remove_prefix', text='移除前缀')
    if state.enable_remove_prefix:
        p_mode = p_head.row(align=True)
        p_mode.prop(state, 'prefix_mode', expand=True)
        p_row = prefix_box.row(align=True)
        if state.prefix_mode == 'PATTERN':
            p_row.prop(state, 'prefix_pattern', text='样式')
            p_row.separator(factor=0.8)
            p_row.prop(state, 'prefix_match_digits', text='识别数字')
        else:
            p_row.prop(state, 'prefix_count', text='移除开头字符数')

    # 3. 规则卡片：移除后缀
    suffix_box = layout.box()
    s_head = suffix_box.row(align=True)
    s_head.prop(state, 'enable_remove_suffix', text='移除后缀')
    if state.enable_remove_suffix:
        s_mode = s_head.row(align=True)
        s_mode.prop(state, 'suffix_mode', expand=True)
        s_row = suffix_box.row(align=True)
        if state.suffix_mode == 'PATTERN':
            s_row.prop(state, 'suffix_pattern', text='样式')
            s_row.separator(factor=0.8)
            s_row.prop(state, 'suffix_match_digits', text='识别数字')
        else:
            s_row.prop(state, 'suffix_count', text='移除末尾字符数')

    # 4. 实时双栏预览区（左：当前名称 → 右：修改后名称）
    preview_box = layout.box()
    summary_row = preview_box.row(align=True)
    summary_text = f'共 {state.preview_total_count} 个物体，将修改 {state.preview_changed_count} 个'
    if state.preview_invalid_count:
        summary_text += f'（{state.preview_invalid_count} 个结果为空将跳过）'
    summary_row.label(text=summary_text, icon='OUTLINER')
    summary_row.prop(state, 'only_show_changed')

    header_split = preview_box.row(align=True).split(factor=0.46, align=True)
    header_split.label(text='当前名称')
    header_rest = header_split.split(factor=0.09, align=True)
    header_mid = header_rest.row(align=True)
    header_mid.alignment = 'CENTER'
    header_mid.label(text='→')
    header_rest.label(text='修改后名称')

    preview_box.template_list(
        'UVMM_UL_BatchRenamePreview',
        '',
        state,
        'preview_items',
        state,
        'preview_index',
        rows=10,
        maxrows=40,
    )


class UVMM_OT_BatchRenamePreviewRow(Operator):
    bl_idname = 'uvmm.batch_rename_preview_row'
    bl_label = '完整名称'
    bl_description = '显示完整名称并选中该行'
    bl_options = {'INTERNAL'}

    index: IntProperty(default=0, options={'HIDDEN'})
    full_name: StringProperty(default='', options={'HIDDEN'})
    column_kind: StringProperty(default='OLD', options={'HIDDEN'})

    @classmethod
    def description(cls, context, properties):
        if not properties.full_name:
            return cls.bl_description
        if properties.column_kind == 'NEW':
            return f'修改后名称：{properties.full_name}'
        if properties.column_kind == 'OLD':
            return f'当前名称：{properties.full_name}'
        return properties.full_name

    def execute(self, context):
        state = getattr(context.window_manager, 'uvmm_batch_renamer', None)
        if state is not None and 0 <= self.index < len(state.preview_items):
            state.preview_index = self.index
        return {'FINISHED'}


class UVMM_OT_BatchRenameRefreshPreview(Operator):
    bl_idname = 'uvmm.batch_rename_refresh_preview'
    bl_label = '刷新预览列表'
    bl_description = '重新读取场景选中或可见物体并更新预览列表'
    bl_options = {'INTERNAL'}

    def execute(self, context):
        state = getattr(context.window_manager, 'uvmm_batch_renamer', None)
        if state is not None:
            refresh_batch_rename_preview(state, context)
        return {'FINISHED'}


class UVMM_OT_BatchRenameConfirm(Operator):
    bl_idname = 'uvmm.batch_rename_confirm'
    bl_label = '确定'
    bl_description = '执行批量重命名并关闭窗口'
    bl_options = {'UNDO'}

    def execute(self, context):
        state = context.window_manager.uvmm_batch_renamer
        if not state.enable_remove_prefix and not state.enable_remove_suffix:
            self.report({'WARNING'}, '请至少启用一项重命名规则（移除前缀或移除后缀）')
            return {'CANCELLED'}

        result = execute_batch_rename(context, state)
        refresh_batch_rename_preview(state, context)
        msg = (
            f"批量重命名完成：匹配 {result['matched_objects']} 个，"
            f"已修改物体名 {result['renamed_objects']} 个、数据块名 {result['renamed_data']} 个"
        )
        if result['skipped_invalid']:
            msg += f"，跳过空名结果 {result['skipped_invalid']} 个"
        self.report({'INFO'}, msg)
        _schedule_close_renamer_window()
        return {'FINISHED'}


class UVMM_OT_BatchRenameCancel(Operator):
    bl_idname = 'uvmm.batch_rename_cancel'
    bl_label = '取消'
    bl_description = '关闭批量重命名窗口（不修改任何名称）'
    bl_options = {'INTERNAL'}

    def execute(self, context):
        _schedule_close_renamer_window()
        return {'FINISHED'}


class USERPREF_PT_UVMMBatchRenamerMain(bpy.types.Panel):
    bl_label = '批量重命名'
    bl_space_type = 'PREFERENCES'
    bl_region_type = 'WINDOW'
    bl_context = 'developer_tools'
    bl_options = {'HIDE_HEADER'}

    @classmethod
    def poll(cls, context):
        return _is_renamer_window(context)

    def draw(self, context):
        layout = self.layout
        state = context.window_manager.uvmm_batch_renamer
        header = layout.row(align=True)
        header.label(text='批量重命名（可拖拽窗口边缘调整大小）', icon='FONT_DATA')
        _draw_batch_rename_body(layout, state, show_refresh=True)


class USERPREF_PT_UVMMBatchRenamerFooter(bpy.types.Panel):
    bl_label = '批量重命名确认栏'
    bl_space_type = 'PREFERENCES'
    bl_region_type = 'EXECUTE'
    bl_options = {'HIDE_HEADER'}

    @classmethod
    def poll(cls, context):
        return _is_renamer_window(context)

    def draw(self, context):
        layout = self.layout
        row = layout.row()
        row.alignment = 'RIGHT'
        sub = row.row(align=False)
        sub.ui_units_x = 14
        sub.operator('uvmm.batch_rename_confirm', text='确定', icon='CHECKMARK')
        sub.operator('uvmm.batch_rename_cancel', text='取消', icon='X')


class UVMM_UL_BatchRenamePreview(UIList):
    bl_idname = 'UVMM_UL_BatchRenamePreview'

    def draw_item(self, context, layout, data, item, icon, active_data, active_propname, index):
        row = layout.row(align=True)
        if not item.will_change and not item.is_invalid:
            row.active = False

        split = row.split(factor=0.46, align=True)
        left = split.row(align=True)
        left.alignment = 'LEFT'
        left_op = left.operator(
            'uvmm.batch_rename_preview_row',
            text=item.old_name,
            emboss=False,
        )
        left_op.index = index
        left_op.full_name = item.old_name
        left_op.column_kind = 'OLD'

        rest = split.split(factor=0.09, align=True)
        mid = rest.row(align=True)
        mid.alignment = 'CENTER'
        if item.is_invalid:
            mid.label(text='', icon='ERROR')
        else:
            mid.label(text='→')

        right = rest.row(align=True)
        right.alignment = 'LEFT'
        if item.is_invalid:
            right.alert = True
            right_op = right.operator(
                'uvmm.batch_rename_preview_row',
                text='（删后为空，跳过）',
                emboss=False,
            )
            right_op.index = index
            right_op.full_name = f'{item.old_name}（按当前规则移除后名称为空，将跳过）'
            right_op.column_kind = 'INFO'
        else:
            right_op = right.operator(
                'uvmm.batch_rename_preview_row',
                text=item.new_name,
                emboss=False,
            )
            right_op.index = index
            right_op.full_name = item.new_name
            right_op.column_kind = 'NEW'


class UVMM_OT_CleanObjectSuffixes(Operator):
    bl_idname = 'uvmm.clean_object_suffixes'
    bl_label = '批量重命名'
    bl_description = '类 UE5 批量重命名器：支持叠加移除前缀、移除后缀，并实时左右对比修改前后名称'
    bl_options = {'UNDO'}

    def invoke(self, context, event):
        state = context.window_manager.uvmm_batch_renamer
        # 默认规则：有选中物体时默认仅选中，否则默认当前场景全部可见
        state.scope = 'SELECTED' if context.selected_objects else 'VISIBLE'
        refresh_batch_rename_preview(state, context)

        if _open_renamer_floating_window(context) is not None:
            return {'FINISHED'}

        # 无头/异常环境下退回内嵌弹窗
        win = context.window
        if win is not None and win.width > 0 and win.height > 0:
            try:
                center_x = int(win.width // 2)
                center_y = int(min(win.height - 60, win.height // 2 + 190))
                win.cursor_warp(center_x, center_y)
            except Exception:
                pass

        return context.window_manager.invoke_props_dialog(self, width=680)

    def draw(self, context):
        state = context.window_manager.uvmm_batch_renamer
        _draw_batch_rename_body(self.layout, state, show_refresh=False)

    def execute(self, context):
        state = context.window_manager.uvmm_batch_renamer
        if not state.enable_remove_prefix and not state.enable_remove_suffix:
            self.report({'WARNING'}, '请至少启用一项重命名规则（移除前缀或移除后缀）')
            return {'CANCELLED'}

        result = execute_batch_rename(context, state)
        refresh_batch_rename_preview(state, context)
        msg = (
            f"批量重命名完成：匹配 {result['matched_objects']} 个，"
            f"已修改物体名 {result['renamed_objects']} 个、数据块名 {result['renamed_data']} 个"
        )
        if result['skipped_invalid']:
            msg += f"，跳过空名结果 {result['skipped_invalid']} 个"
        self.report({'INFO'}, msg)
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
    UVMMBatchRenamePreviewItem,
    UVMMBatchRenamerState,
    UVMM_OT_BatchRenamePreviewRow,
    UVMM_OT_BatchRenameRefreshPreview,
    UVMM_OT_BatchRenameConfirm,
    UVMM_OT_BatchRenameCancel,
    USERPREF_PT_UVMMBatchRenamerMain,
    USERPREF_PT_UVMMBatchRenamerFooter,
    UVMM_UL_BatchRenamePreview,
    UVMM_OT_CleanObjectSuffixes,
    UVMM_OT_CleanDuplicateMaterials,
    UVMM_OT_MergeMaterialsByName,
    UVMM_OT_CleanDuplicateImages,
)


def register():
    for cls in _OPERATOR_CLASSES:
        bpy.utils.register_class(cls)
    bpy.types.WindowManager.uvmm_batch_renamer = PointerProperty(type=UVMMBatchRenamerState)


def unregister():
    if bpy.app.timers.is_registered(_close_renamer_window_deferred):
        bpy.app.timers.unregister(_close_renamer_window_deferred)
    _cleanup_renamer_window_state()
    if hasattr(bpy.types.WindowManager, 'uvmm_batch_renamer'):
        del bpy.types.WindowManager.uvmm_batch_renamer
    for cls in reversed(_OPERATOR_CLASSES):
        bpy.utils.unregister_class(cls)

