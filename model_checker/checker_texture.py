"""Workbench checker preview using an unconnected texture on existing materials."""

import bpy
import numpy as np

from . import diagnostic


_NODE_TAG = 'uvmm_workbench_checker'
_IMAGE_TAG = 'uvmm_workbench_checker_image'
_GROUP_TAG = 'uvmm_workbench_checker_group'
_TEXTURE_NAME = 'Viewport Checker Image'


def _checker_pixels(prefs):
    source = diagnostic.checker_overlay_image(prefs)
    density = max(1, int(prefs.uv_checker_density))
    if source is None or not all(source.size):
        size = min(1024, max(64, 4 * density))
        steps = np.arange(size) * density // size
        squares = (steps[:, None] + steps[None, :]) % 2
        palette = np.asarray((prefs.uv_checker_color_a, prefs.uv_checker_color_b), dtype=np.float32)
        rgb = palette[squares]
    else:
        size = 1024
        width, height = source.size
        pixels = np.empty(width * height * 4, dtype=np.float32)
        source.pixels.foreach_get(pixels)
        positions = (np.arange(size) + .5) * density / (8 * size)
        columns = np.floor(positions * width).astype(np.intp) % width
        rows = np.floor(positions * height).astype(np.intp) % height
        rgb = pixels.reshape(height, width, 4)[rows[:, None], columns[None, :], :3]
    output = np.ones((size, size, 4), dtype=np.float32)
    opacity = float(prefs.uv_checker_opacity)
    output[:, :, :3] = .38 + (rgb - .38) * opacity
    return size, output


def _image(prefs):
    signature = repr((prefs.uv_checker_pattern, prefs.uv_checker_custom_image,
                      prefs.uv_checker_density, prefs.uv_checker_opacity,
                      tuple(prefs.uv_checker_color_a), tuple(prefs.uv_checker_color_b)))
    image = next((image for image in bpy.data.images if image.get(_IMAGE_TAG)), None)
    if image is not None and image.get('uvmm_checker_style') == signature:
        return image
    size, pixels = _checker_pixels(prefs)
    if image is None:
        image = bpy.data.images.new('.UVMM Viewport Checker', size, size, alpha=False)
        image[_IMAGE_TAG] = True
    elif tuple(image.size) != (size, size):
        image.scale(size, size)
    image.pixels.foreach_set(pixels.ravel())
    image.update()
    image['uvmm_checker_style'] = signature
    return image


def _remove(nodes, node):
    if nodes.active == node:
        previous = nodes.get(node.get('uvmm_checker_previous_node', ''))
        nodes.active = previous
    nodes.remove(node)


def clear():
    if not any(group.users and group.get(_GROUP_TAG) for group in bpy.data.node_groups):
        return
    for material in bpy.data.materials:
        tree = material.node_tree
        if tree is None or not material.is_editable:
            continue
        for node in tuple(tree.nodes):
            if node.get(_NODE_TAG):
                _remove(tree.nodes, node)


def needs_preview(obj):
    if obj.data.uv_layers.active is None:
        return False
    for slot in obj.material_slots:
        material = slot.material
        tree = material.node_tree if material and material.use_nodes and material.is_editable else None
        if tree is not None and not any(node.get(_NODE_TAG) for node in tree.nodes):
            return True
    return False


def refresh(objects, prefs):
    materials = {slot.material for obj in objects if obj.data.uv_layers.active is not None
                 for slot in obj.material_slots if slot.material is not None}
    if not materials:
        return
    image = _image(prefs)
    group = next((group for group in bpy.data.node_groups if group.get(_GROUP_TAG)), None)
    if group is None:
        group = bpy.data.node_groups.new('.UVMM Workbench Checker', 'ShaderNodeTree')
        group[_GROUP_TAG] = True
    texture = group.nodes.get(_TEXTURE_NAME)
    if texture is None or texture.type != 'TEX_IMAGE':
        texture = group.nodes.new('ShaderNodeTexImage')
        texture.name = _TEXTURE_NAME
    if group.nodes.active != texture:
        group.nodes.active = texture
    if texture.image != image:
        texture.image = image
    for material in materials:
        tree = material.node_tree if material.use_nodes and material.is_editable else None
        if tree is None:
            continue
        nodes = tree.nodes
        node = next((node for node in nodes if node.get(_NODE_TAG)), None)
        if node is None:
            previous = nodes.active
            # Workbench follows the active group into its texture node. Using
            # a group preserves the source tree's separate active-texture flag.
            node = nodes.new('ShaderNodeGroup')
            node.node_tree = group
            node.name = '.UVMM Viewport Checker'
            node.label = 'UV 棋盘格预览'
            node.hide = True
            node.select = False
            node[_NODE_TAG] = True
            node['uvmm_checker_previous_node'] = previous.name if previous is not None else ''
        if nodes.active != node:
            nodes.active = node
