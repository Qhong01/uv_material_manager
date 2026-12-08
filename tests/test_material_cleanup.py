"""Regression tests for duplicate and unused material cleanup."""

import uuid

import bpy


def test_clean_model_suffix_is_optional_and_preserves_conflicts(ctx):
    ctx.reset_scene()
    prefix = f'UVMM_Names_{uuid.uuid4().hex[:8]}'
    original = ctx.add_cube(name=prefix + '_LOD1.001')
    occupied = ctx.add_cube(name=prefix + '_Wheel_LOD2')
    conflict = ctx.add_cube(name=prefix + '_Wheel_LOD2.002')
    first = ctx.add_cube(name=prefix + '_Door.001')
    second = ctx.add_cube(name=prefix + '_Door.004')
    short = ctx.add_cube(name=prefix + '_Custom.12')
    other_scene = bpy.data.scenes.new(prefix + '_OtherScene')
    outside = bpy.data.objects.new(prefix + '_Outside.001', bpy.data.meshes.new(prefix + '_Mesh'))
    other_scene.collection.objects.link(outside)
    names = {obj: obj.name for obj in (original, occupied, conflict, first, second, short, outside)}
    try:
        prop = bpy.ops.uvmm.clean_duplicate_materials.get_rna_type().properties['clean_object_suffixes']
        assert prop.default is False
        assert bpy.ops.uvmm.clean_duplicate_materials() == {'FINISHED'}
        assert all(obj.name == name for obj, name in names.items())
        assert bpy.ops.uvmm.clean_duplicate_materials(clean_object_suffixes=True) == {'FINISHED'}
        assert original.name == prefix + '_LOD1'
        assert first.name == prefix + '_Door'
        assert second.name == names[second]
        assert conflict.name == names[conflict]
        assert short.name == names[short]
        assert outside.name == names[outside]
        assert bpy.ops.uvmm.clean_duplicate_materials(clean_object_suffixes=True) == {'FINISHED'}
        assert original.name == prefix + '_LOD1'
    finally:
        bpy.data.objects.remove(outside, do_unlink=True)
        bpy.data.scenes.remove(other_scene)


def test_clean_duplicate_materials_uses_suffix_and_optional_unused_cleanup(ctx):
    clean_operator = bpy.ops.uvmm.clean_duplicate_materials.get_rna_type()
    assert clean_operator.properties.get('remove_unused') is not None
    assert clean_operator.properties['remove_unused'].default is False

    prefix = f"UVMM_CleanupTest_{uuid.uuid4().hex[:8]}"
    base = bpy.data.materials.new(prefix)
    base.use_nodes = True
    orphan_copy = base.copy()
    orphan_copy.name = f"{prefix}.001"
    orphan_copy.node_tree.nodes.new('ShaderNodeTexImage')
    used_copy = base.copy()
    used_copy.name = f"{prefix}.002"
    used_copy.node_tree.nodes.new('ShaderNodeTexImage')
    fake_user_copy = base.copy()
    fake_user_copy.name = f"{prefix}.004"
    fake_user_copy.use_fake_user = True

    changed_copy = base.copy()
    changed_copy.name = f"{prefix}.003"
    principled = next(node for node in changed_copy.node_tree.nodes if node.type == 'BSDF_PRINCIPLED')
    principled.inputs['Base Color'].default_value = (0.9, 0.1, 0.2, 1.0)

    unmatched_copy = bpy.data.materials.new(f"{prefix}_NoBase.001")
    unmatched_copy.use_nodes = True
    restored_name = f"{prefix}_NoBase"
    unused_plain = bpy.data.materials.new(f"{prefix}_Stored")

    mesh = bpy.data.meshes.new(f"{prefix}_Mesh")
    obj = bpy.data.objects.new(f"{prefix}_Object", mesh)
    ctx.scene.collection.objects.link(obj)
    mesh.materials.append(used_copy)

    names = (
        base.name,
        orphan_copy.name,
        used_copy.name,
        fake_user_copy.name,
        changed_copy.name,
        unmatched_copy.name,
        unused_plain.name,
    )
    try:
        result = bpy.ops.uvmm.clean_duplicate_materials()

        assert result == {'FINISHED'}
        assert bpy.data.materials.get(names[1]) is None
        assert bpy.data.materials.get(names[2]) is None
        assert bpy.data.materials.get(names[3]) is None
        assert bpy.data.materials.get(names[4]) is None
        assert obj.material_slots[0].material is base
        assert base.use_fake_user
        assert bpy.data.materials.get(names[5]) is None
        assert bpy.data.materials.get(restored_name) == unmatched_copy
        assert bpy.data.materials.get(names[6]) is unused_plain

        result = bpy.ops.uvmm.clean_duplicate_materials(remove_unused=True)

        assert result == {'FINISHED'}
        assert bpy.data.materials.get(restored_name) is None
        assert bpy.data.materials.get(names[6]) is None
        assert obj.material_slots[0].material is base
    finally:
        bpy.data.objects.remove(obj, do_unlink=True)
        bpy.data.meshes.remove(mesh)
        for material_name in (*names, restored_name):
            material = bpy.data.materials.get(material_name)
            if material is not None:
                bpy.data.materials.remove(material)


def test_merge_by_name_keeps_optional_unused_cleanup(ctx):
    merge_operator = bpy.ops.uvmm.merge_materials_by_name.get_rna_type()
    assert merge_operator.properties.get('remove_unused') is not None
    assert merge_operator.properties['remove_unused'].default is False

    prefix = f"UVMM_MergeCleanupTest_{uuid.uuid4().hex[:8]}"
    base = bpy.data.materials.new(prefix)
    duplicate = base.copy()
    duplicate.name = f"{prefix}.001"
    duplicate_name = duplicate.name
    unused = bpy.data.materials.new(f"{prefix}_Unused")
    unused_name = unused.name
    material_names = (base.name, duplicate_name, unused_name)

    mesh = bpy.data.meshes.new(f"{prefix}_Mesh")
    obj = bpy.data.objects.new(f"{prefix}_Object", mesh)
    ctx.scene.collection.objects.link(obj)
    mesh.materials.append(duplicate)

    try:
        result = bpy.ops.uvmm.merge_materials_by_name()

        assert result == {'FINISHED'}
        assert obj.material_slots[0].material is base
        assert bpy.data.materials.get(duplicate_name) is duplicate
        assert bpy.data.materials.get(unused_name) is unused

        result = bpy.ops.uvmm.merge_materials_by_name(remove_unused=True)

        assert result == {'FINISHED'}
        assert bpy.data.materials.get(duplicate_name) is None
        assert bpy.data.materials.get(unused_name) is None
        assert obj.material_slots[0].material is base
    finally:
        bpy.data.objects.remove(obj, do_unlink=True)
        bpy.data.meshes.remove(mesh)
        for material_name in material_names:
            material = bpy.data.materials.get(material_name)
            if material is not None:
                bpy.data.materials.remove(material)
