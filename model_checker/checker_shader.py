"""Native checker shading with original shader links retained in the graph.

The Original input is a recovery record, even after file load or module reload.
No material slots, original shader values, or original nodes are replaced.
"""

import bpy

from . import native_preview

NODE_TAG = 'uvmm_checker_shader'
GROUP_TAG = 'uvmm_checker_shader_group'
SCHEMA = 2


def has_preview(material, uv_name):
    if material is None or material.node_tree is None:
        return False
    return any(node.get(NODE_TAG) and node.node_tree is not None
               and node.node_tree.get(GROUP_TAG) == SCHEMA
               and node.node_tree.get('uv_name') == uv_name
               and node.outputs['Shader'].is_linked
               for node in material.node_tree.nodes)


def clear_material(material):
    tree = material.node_tree
    if tree is None or not material.is_editable:
        return
    for node in tuple(tree.nodes):
        if not node.get(NODE_TAG):
            continue
        original = node.inputs.get('Original')
        output = node.outputs.get('Shader')
        source = original.links[0].from_socket if original and original.is_linked else None
        destinations = [link.to_socket for link in output.links] if output else []
        for destination in destinations:
            if source is not None:
                tree.links.new(source, destination)
        tree.nodes.remove(node)


def clear():
    for material in bpy.data.materials:
        clear_material(material)


def _group(uv_name):
    group = next((group for group in bpy.data.node_groups
                  if group.get(GROUP_TAG) == SCHEMA and group.get('uv_name') == uv_name), None)
    if group is not None:
        return group
    group = bpy.data.node_groups.new('.UVMM Checker Shader', 'ShaderNodeTree')
    group[GROUP_TAG] = SCHEMA
    group['uv_name'] = uv_name
    group.interface.new_socket(name='Original', in_out='INPUT', socket_type='NodeSocketShader')
    group.interface.new_socket(name='Shader', in_out='OUTPUT', socket_type='NodeSocketShader')
    nodes, links = group.nodes, group.links

    def node(kind, name):
        result = nodes.new(kind)
        result.name = name
        return result

    uv = node('ShaderNodeUVMap', 'UV')
    uv.uv_map = uv_name
    checker = node('ShaderNodeTexChecker', 'Checker')
    links.new(uv.outputs['UV'], checker.inputs['Vector'])
    mapping = node('ShaderNodeVectorMath', 'Image scale')
    mapping.operation = 'SCALE'
    links.new(uv.outputs['UV'], mapping.inputs[0])
    image = node('ShaderNodeTexImage', 'Image')
    image.interpolation = 'Closest'
    links.new(mapping.outputs['Vector'], image.inputs['Vector'])
    pattern = node('ShaderNodeMixRGB', 'Pattern')
    links.new(checker.outputs['Color'], pattern.inputs[1])
    links.new(image.outputs['Color'], pattern.inputs[2])
    base = node('ShaderNodeMixRGB', 'Checker opacity')
    base.inputs[1].default_value = (.38, .38, .38, 1)
    links.new(pattern.outputs['Color'], base.inputs[2])
    stretch = node('ShaderNodeAttribute', 'Stretch')
    stretch.attribute_name = native_preview.STRETCH
    threshold = node('ShaderNodeMath', 'Threshold')
    threshold.operation = 'SUBTRACT'
    links.new(stretch.outputs['Fac'], threshold.inputs[0])
    scale = node('ShaderNodeMath', 'Heat scale')
    scale.operation = 'DIVIDE'
    scale.use_clamp = True
    links.new(threshold.outputs[0], scale.inputs[0])
    power = node('ShaderNodeMath', 'Heat power')
    power.operation = 'POWER'
    links.new(scale.outputs[0], power.inputs[0])
    ramp = node('ShaderNodeValToRGB', 'Heat colors')
    for position, color in ((.25, (0, .82, 1, 1)), (.5, (.12, 1, .08, 1)), (.75, (1, .92, 0, 1))):
        ramp.color_ramp.elements.new(position).color = color
    links.new(power.outputs[0], ramp.inputs['Fac'])
    opacity = node('ShaderNodeMath', 'Heat opacity')
    opacity.operation = 'MULTIPLY_ADD'
    links.new(power.outputs[0], opacity.inputs[0])
    heat = node('ShaderNodeMixRGB', 'Heat')
    links.new(opacity.outputs[0], heat.inputs[0])
    links.new(base.outputs[0], heat.inputs[1])
    links.new(ramp.outputs[0], heat.inputs[2])
    flipped = node('ShaderNodeAttribute', 'Flipped')
    flipped.attribute_name = native_preview.FLIPPED
    back = node('ShaderNodeMath', 'Is back')
    back.operation = 'GREATER_THAN'
    back.inputs[1].default_value = .5
    links.new(flipped.outputs['Fac'], back.inputs[0])
    front = node('ShaderNodeMixRGB', 'Front')
    links.new(heat.outputs[0], front.inputs[1])
    back_opacity = node('ShaderNodeMath', 'Back opacity')
    back_opacity.operation = 'MULTIPLY'
    links.new(back.outputs[0], back_opacity.inputs[0])
    orientation = node('ShaderNodeMixRGB', 'Orientation')
    links.new(back_opacity.outputs[0], orientation.inputs[0])
    links.new(front.outputs[0], orientation.inputs[1])
    display = node('ShaderNodeBsdfDiffuse', 'Display')
    display.inputs['Roughness'].default_value = 1
    links.new(orientation.outputs[0], display.inputs['Color'])
    output = node('NodeGroupOutput', 'Output')
    links.new(display.outputs[0], output.inputs['Shader'])
    node('NodeGroupInput', 'Recovery')
    return group


def _configure(group, prefs, source_image):
    nodes = group.nodes

    def set_value(socket, value):
        current = socket.default_value
        if isinstance(value, tuple):
            if all(abs(a - b) < 1e-6 for a, b in zip(current, value)):
                return
        elif abs(current - value) < 1e-6:
            return
        socket.default_value = value

    set_value(nodes['Checker'].inputs['Color1'], (*prefs.uv_checker_color_a, 1))
    set_value(nodes['Checker'].inputs['Color2'], (*prefs.uv_checker_color_b, 1))
    set_value(nodes['Checker'].inputs['Scale'], prefs.uv_checker_density)
    set_value(nodes['Image scale'].inputs['Scale'], prefs.uv_checker_density / 8)
    if nodes['Image'].image != source_image:
        nodes['Image'].image = source_image
    set_value(nodes['Pattern'].inputs[0], float(source_image is not None))
    set_value(nodes['Checker opacity'].inputs[0], prefs.uv_checker_opacity)
    set_value(nodes['Threshold'].inputs[1], prefs.uv_stretch_threshold)
    set_value(nodes['Heat scale'].inputs[1], max(1e-6, 1 - prefs.uv_stretch_threshold))
    set_value(nodes['Heat power'].inputs[1], 1 / max(1e-6, prefs.uv_stretch_strength))
    ramp = nodes['Heat colors'].color_ramp.elements
    base_color = (*prefs.uv_material_base_color[:3], 1)
    max_color = (*prefs.uv_material_max_color[:3], 1)
    if any(abs(a - b) >= 1e-6 for a, b in zip(ramp[0].color, base_color)):
        ramp[0].color = base_color
    if any(abs(a - b) >= 1e-6 for a, b in zip(ramp[-1].color, max_color)):
        ramp[-1].color = max_color
    base_alpha = prefs.uv_material_base_color[3] if prefs.uv_show_stretch else 0
    max_alpha = prefs.uv_material_max_color[3] if prefs.uv_show_stretch else 0
    set_value(nodes['Heat opacity'].inputs[1], max_alpha - base_alpha)
    set_value(nodes['Heat opacity'].inputs[2], base_alpha)
    front_alpha = prefs.uv_material_front_color[3] if prefs.uv_show_orientation and not prefs.uv_show_stretch else 0
    set_value(nodes['Front'].inputs[0], front_alpha)
    set_value(nodes['Front'].inputs[2], (*prefs.uv_material_front_color[:3], 1))
    set_value(nodes['Back opacity'].inputs[1], prefs.uv_material_back_color[3] if prefs.uv_show_orientation else 0)
    set_value(nodes['Orientation'].inputs[2], (*prefs.uv_material_back_color[:3], 1))


def update_settings(prefs):
    from . import diagnostic
    source = diagnostic.checker_overlay_image(prefs)
    for group in bpy.data.node_groups:
        if group.get(GROUP_TAG) == SCHEMA:
            _configure(group, prefs, source)


def refresh(objects, prefs):
    if not prefs.uv_show_checker:
        clear()
        return
    from . import diagnostic
    source = diagnostic.checker_overlay_image(prefs)
    uses = {}
    for obj in objects:
        uv = obj.data.uv_layers.active
        if uv is not None:
            for slot in obj.material_slots:
                material = slot.material
                if material and material.is_editable and material.use_nodes and material.node_tree:
                    uses.setdefault(material, set()).add(uv.name)
    for material in bpy.data.materials:
        if material not in uses or len(uses[material]) != 1:
            clear_material(material)
    for material, names in uses.items():
        if len(names) != 1:
            continue
        uv_name = next(iter(names))
        if not has_preview(material, uv_name):
            clear_material(material)
        group = _group(uv_name)
        _configure(group, prefs, source)
        tree = material.node_tree
        for output in tuple(tree.nodes):
            if output.type != 'OUTPUT_MATERIAL' or not output.is_active_output:
                continue
            surface = output.inputs['Surface']
            if surface.is_linked and surface.links[0].from_node.get(NODE_TAG):
                continue
            previous = surface.links[0].from_socket if surface.is_linked else None
            active = tree.nodes.active
            node = tree.nodes.new('ShaderNodeGroup')
            node.name = '.UVMM Checker Display'
            node.node_tree = group
            node[NODE_TAG] = True
            node.hide = True
            node.select = False
            if previous is not None:
                tree.links.new(previous, node.inputs['Original'])
            tree.links.new(node.outputs['Shader'], surface)
            tree.nodes.active = active
