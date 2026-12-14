"""Checker image and material-preview support for UV diagnostics."""

import bpy
import numpy as np

from . import diagnostic


_NODE_TAG = 'uvmm_workbench_checker'
_IMAGE_TAG = 'uvmm_workbench_checker_image'
_GROUP_TAG = 'uvmm_workbench_checker_group'


def _checker_pixels(prefs):
    source = diagnostic.checker_overlay_image(prefs)
    density = max(1, int(prefs.uv_checker_density))
    if source is None or not all(source.size):
        size = max(1024, min(2048, 8 * density))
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


def clear_workbench_preview(objects=None):
    """Remove legacy checker nodes that could leak into Solid Texture shading."""
    materials = (tuple(bpy.data.materials) if objects is None else {
        slot.material for obj in objects for slot in obj.material_slots if slot.material is not None
    })
    for material in materials:
        tree = material.node_tree
        if tree is None or not material.is_editable:
            continue
        for node in tuple(tree.nodes):
            if node.get(_NODE_TAG):
                _remove(tree.nodes, node)
    for group in tuple(bpy.data.node_groups):
        if group.get(_GROUP_TAG) and group.users == 0:
            bpy.data.node_groups.remove(group)


def clear():
    from . import checker_shader
    checker_shader.clear()
    clear_workbench_preview()


def needs_preview(obj):
    if obj.data.uv_layers.active is None:
        return False
    from . import checker_shader
    uv_name = obj.data.uv_layers.active.name
    for slot in obj.material_slots:
        material = slot.material
        tree = material.node_tree if material and material.use_nodes and material.is_editable else None
        if tree is not None and not checker_shader.has_preview(material, uv_name):
            return True
    return False


def surface_slots(obj, all_faces=False, native=False):
    """Material slots that still need GPU checker coverage in Material Preview."""
    if not obj.material_slots:
        return (0,)
    if all_faces:
        from . import checker_shader
        return tuple(index for index, slot in enumerate(obj.material_slots)
                     if not native or not checker_shader.has_preview(slot.material, obj.data.uv_layers.active.name))
    return tuple(index for index, slot in enumerate(obj.material_slots)
                 if slot.material is None or not slot.material.use_nodes
                 or slot.material.node_tree is None or not slot.material.is_editable)


def _ensure_default_materials(objects):
    """Keep a normal editable material on unassigned meshes after preview ends."""
    for obj in objects:
        if (obj.type != 'MESH' or obj.data.uv_layers.active is None
                or not obj.is_editable or not obj.data.is_editable):
            continue
        missing = [slot for slot in obj.material_slots if slot.material is None]
        if obj.material_slots and not missing:
            continue
        material = bpy.data.materials.new('材质')
        material.use_nodes = True
        if not obj.material_slots:
            obj.data.materials.append(material)
        else:
            for slot in missing:
                slot.material = material


def refresh(objects, prefs):
    from . import checker_shader
    objects = tuple(objects)
    if prefs.uv_show_checker:
        _ensure_default_materials(objects)
    _image(prefs)
    clear_workbench_preview(objects)
    checker_shader.refresh(objects, prefs)
