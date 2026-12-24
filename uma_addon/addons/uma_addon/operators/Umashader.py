"""UMA Shading for complete UmaViewer characters. Keep all edits undoable."""
from contextlib import contextmanager
from hashlib import blake2b
from array import array

import bpy

from .uma_materials import TAG, convert, library, uma_group
from .uma_textures import FACIAL, Textures, classify, diffuse_node, stem
from .uma_skeleton import REQUIRED, Skeleton


def owner(obj):
    modifiers = {m.object for m in obj.modifiers if m.type == 'ARMATURE' and m.object}
    if len(modifiers) == 1:
        return modifiers.pop()
    if not modifiers:
        parent = obj.parent
        while parent:
            if parent.type == 'ARMATURE':
                return parent
            parent = parent.parent
    return None


def character(context):
    active = context.active_object
    arm = active if active.type == 'ARMATURE' else owner(active)
    if arm and arm.data.get('rig_id'):
        sources = [o for o in context.scene.objects if o.type == 'ARMATURE' and 'Hip' in o.pose.bones
                   and any(getattr(c,'target',None) == arm and c.name.startswith('MMR_')
                           for c in o.pose.bones['Hip'].constraints)]
        if len(sources) != 1:
            raise ValueError('Select one of the character meshes to identify the source armature.')
        arm = sources[0]
    objects = [o for o in context.scene.objects if o.type == 'MESH' and owner(o) == arm] if arm else [active]
    if not objects:
        raise ValueError('Select a character mesh or its original deforming armature.')
    if arm and REQUIRED.issubset(arm.data.bones.keys()):
        mini = Skeleton(context, arm).kind == 'Chibi'
    else:
        names = [stem(s.material.name) for o in objects for s in o.material_slots if s.material]
        names.extend(stem(n.image.filepath or n.image.name) for o in objects for s in o.material_slots
                     if s.material and (n := diffuse_node(s.material)))
        mini = bool(arm and 'M_Eye' in arm.data.bones) or any(
            any(k in n for k in ('_mchr', '_mbdy', '_mtail')) for n in names)
    return arm, objects, mini


def needs_fix(obj, index):
    # The raw export has extra islands spanning the mouth atlas. Fix Mini
    # picks one cell, cleans the face and mouth topology and repairs the UVs.
    uv = obj.data.uv_layers.active
    if not uv:
        return True
    points = [uv.data[i].uv for p in obj.data.polygons if p.material_index == index for i in p.loop_indices]
    return bool(points and any(max(p[d] for p in points)-min(p[d] for p in points) > 0.5 for d in (0,1)))


@contextmanager
def transaction():
    data = bpy.data
    groups = (data.materials, data.images, data.node_groups, data.objects, data.collections,
              data.meshes, data.actions, data.texts)
    before = {x.session_uid for group in groups for x in group}
    slots, modifiers, linked = [], [], []
    done = False
    try:
        yield slots, modifiers, linked
        done = True
    finally:
        if not done:
            for obj, modifier, previous in reversed(modifiers):
                if previous is None:
                    obj.modifiers.remove(modifier)
                else:
                    modifier.node_group = previous
            for obj, index, mode, mat in reversed(slots):
                slot = obj.material_slots[index]
                if slot.link != mode:
                    slot.material = None
                    slot.link = mode
                else:
                    slot.material = mat
            for coll in linked:
                bpy.context.scene.collection.children.unlink(coll)
            new = [x for group in groups for x in group if x.session_uid not in before]
            if new:
                data.batch_remove(ids=new)


def signature(obj):
    # UmaViewer can emit two identical body surfaces as different slots, even
    # after separation. A single outline suffices for identical geometry.
    d = obj.data
    digest = blake2b(digest_size=16)
    for data, field, kind, length in ((d.vertices,'co','f',3),(d.loops,'vertex_index','i',1)):
        values = array(kind, [0]) * (len(data)*length)
        data.foreach_get(field, values)
        digest.update(values)
    return (digest.digest(), tuple(v for row in obj.matrix_world for v in row))


def limited_outlines(group, excluded):
    # Only filter the inverted hull branch. The base geometry bypasses Delete
    # Geometry in the shipped graph. Reuse the variant for equal slot layouts.
    key = ','.join(map(str, sorted(excluded)))
    found = next((g for g in bpy.data.node_groups if g.get('uma_exclude_slots') == key), None)
    if found:
        return found
    tree = group.copy()
    tree.name = 'Uma Outlines · slots ' + key
    tree['uma_exclude_slots'] = key
    target = tree.nodes['Delete Geometry']
    index = tree.nodes.new('GeometryNodeInputMaterialIndex')
    index.location = (target.location.x-650, target.location.y-350)
    result = None
    for i,slot in enumerate(sorted(excluded)):
        match = tree.nodes.new('FunctionNodeCompare')
        match.data_type = 'INT'
        match.operation = 'EQUAL'
        match.location = (index.location.x+180,index.location.y-i*200)
        tree.links.new(index.outputs[0], match.inputs['A'])
        match.inputs['B'].default_value = slot
        if result:
            union = tree.nodes.new('FunctionNodeBooleanMath')
            union.operation = 'OR'
            union.location = (match.location.x+180,match.location.y)
            tree.links.new(result, union.inputs[0])
            tree.links.new(match.outputs[0], union.inputs[1])
            result = union.outputs[0]
        else:
            result = match.outputs[0]
    target.domain = 'FACE'
    tree.links.new(result, target.inputs['Selection'])
    return tree


def outline_modifier(obj):
    return next((m for m in obj.modifiers if m.type == 'NODES' and m.node_group and
                 (m.node_group.name.startswith('Uma Outlines') or 'uma_exclude_slots' in m.node_group)), None)


def needs_face_outline(obj, parts):
    # Older mini scenes either have no modifier on the face or a filtered
    # hull that omits the skin slot on a joined mesh.
    if 'face' not in parts.values():
        return False
    modifier = outline_modifier(obj)
    if not modifier:
        return True
    excluded = modifier.node_group.get('uma_exclude_slots', '').split(',')
    return any(role == 'face' and str(index) in excluded for index, role in parts.items())


def add_outlines(context, arm, objects, roles, mini, group, changes):
    seen = set()
    if mini:
        if arm and {'Head','Hip'}.issubset(arm.data.bones.keys()):
            a, b = (arm.matrix_world @ arm.data.bones[n].head_local for n in ('Head','Hip'))
            scale = (a-b).length
        else:
            scale = max(o.dimensions.z for o in objects) * 0.25
    for obj in objects:
        if obj not in roles:
            continue
        covered = set(roles[obj])
        excluded = set(range(len(obj.material_slots))) - covered
        if mini:
            # The skin carries the silhouette. Only the facial overlays are excluded.
            excluded.update(i for i,part in roles[obj].items() if part in FACIAL)
            if excluded.issuperset(covered):
                continue
            sig = signature(obj)
            if sig in seen:
                continue
            seen.add(sig)
        modifier = outline_modifier(obj)
        if modifier:
            if mini and needs_face_outline(obj, roles[obj]):
                changes.append((obj, modifier, modifier.node_group))
                modifier.node_group = limited_outlines(group, excluded) if excluded else group
            continue
        modifier = obj.modifiers.new('Uma Outlines', 'NODES')
        changes.append((obj,modifier,None))
        modifier.node_group = limited_outlines(group, excluded) if excluded else group
        inputs = modifier.properties.inputs
        inputs.Input_15.value = 0.1
        if mini:
            # The library applies thickness in object space.
            unit = scale / max(abs(obj.matrix_world.to_scale().z), 1e-8)
            inputs.Input_11.value = unit * 1.12
            inputs.Input_15.value = unit * 0.15
        if context.scene.camera:
            inputs.Input_13.value = context.scene.camera


def apply(context):
    arm, objects, mini = character(context)
    kind = 'Chibi' if mini else 'Normal'
    textures = Textures()
    roles, planned, preserved, missing = {}, {}, set(), set()
    for obj in objects:
        for index,slot in enumerate(obj.material_slots):
            old = slot.material
            if not old:
                continue
            if TAG in old:
                roles.setdefault(obj,{})[index] = old[TAG]
                preserved.add(old.name)
                continue
            node = diffuse_node(old)
            part = classify(old, node.image if node else None)
            if not part:
                preserved.add(old.name)
                continue
            if mini and part == 'mouth' and needs_fix(obj, index):
                return ({'CANCELLED'}, 'ERROR',
                        'Chibi: raw mouth atlas detected. Run Fix Mini on the original joined mesh before Shading.')
            if not mini and part in {'mouth','cheek','eyelash','eye_highlight'}:
                preserved.add(old.name)
                continue
            if not mini and old.node_tree and (uma_group(old) or any(
                    n.type == 'TEX_IMAGE' and n.image and 'eyehi' in stem(n.image.filepath)
                    for n in old.node_tree.nodes)):
                roles.setdefault(obj,{})[index] = part
                preserved.add(old.name)
                continue
            if not node or not obj.data.uv_layers.active:
                missing.add(old.name)
                continue
            planned.setdefault(old, (part, node, []))[2].append((obj,index))
    print(f'[UMA] {kind}, {len(objects)} meshes. Preserved: {sorted(preserved)}')
    if not planned:
        if missing:
            print('[UMA] Check base images or UV maps:', sorted(missing))
        # Upgrade only the selected character's missing face outline. Leave
        # existing materials and unrelated modifiers exactly as the artist set them.
        pending = {o:parts for o,parts in roles.items() if mini and needs_face_outline(o, parts)}
        if pending:
            with transaction() as (_, changes, linked):
                _, group = library(context, linked)
                add_outlines(context, arm, objects, pending, mini, group, changes)
                context.view_layer.update()
            return ({'FINISHED'}, 'WARNING' if missing else 'INFO',
                    f'Chibi: updated face outlines on {len(changes)} meshes. Kept existing materials. '
                    f'{len(missing)} unresolved.')
        if roles and not missing:
            return {'FINISHED'}, 'INFO', f'{kind}: {len(roles)} meshes already shaded. Kept {len(preserved)} materials.'
        return {'CANCELLED'}, 'WARNING', f'{kind}: no eligible materials. Check image links and UV maps. {len(missing)} unresolved.'
    with transaction() as (slots, modifiers, linked):
        ready = {}
        for old,(part,node,uses) in planned.items():
            image = textures.source(node.image)
            if image is None or not all(image.size):
                missing.add(old.name)
                continue
            ready[old] = (part,node,image,uses)
        if not ready:
            print('[UMA] Unresolved:', sorted(missing))
            return {'CANCELLED'}, 'WARNING', f'{kind}: no usable textures. Check {len(missing)} materials in the console.'
        templates, group = library(context, linked)
        replacements = {}
        bodies = {}
        for old,(part,node,image,uses) in ready.items():
            # The PMX sometimes has opaque and transparent copies of the
            # exact same body. Make color edits affect both coincident layers.
            key = None
            if (mini and part == 'body' and len(uses) == 1 and
                    len(uses[0][0].material_slots) == 1 and not old.node_tree.animation_data):
                key = (signature(uses[0][0]), image)
            if key in bodies:
                replacements[old] = bodies[key]
                bodies[key]['uma_source_' + str(len(replacements))] = old
            else:
                replacements[old] = convert(old, part, node, image, mini, templates, textures)
                if key:
                    bodies[key] = replacements[old]
            for obj,index in uses:
                roles.setdefault(obj,{})[index] = part
            print(f'[UMA] {old.name} -> {part}, {image.name}, {len(uses)} slot(s)')
        for old,mat in replacements.items():
            for obj,index in ready[old][-1]:
                slot = obj.material_slots[index]
                slots.append((obj,index,slot.link,old))
                if obj.data.users > 1:
                    slot.link = 'OBJECT'
                slot.material = mat
        add_outlines(context, arm, objects, roles, mini, group, modifiers)
        context.view_layer.update()
    for entry in textures.assigned:
        print('[UMA] Map:', *entry)
    print('[UMA] Optional maps absent:', textures.missing)
    print('[UMA] Unresolved materials:', sorted(missing))
    special = sum(part in FACIAL for part, *_ in ready.values())
    images = {name for _, _, name in textures.assigned}
    absent = ', '.join(sorted({key for _, key in textures.missing})) or 'none'
    return ({'FINISHED'}, 'WARNING' if missing else 'INFO',
            f'{kind}: {len(roles)} meshes, {len(set(replacements.values()))} new materials, {len(images)} images. '
            f'Optional maps missing: {absent}. {special} facial, '
            f'{len(preserved)} preserved, {len(missing)} unresolved.')


class ApplyShader(bpy.types.Operator):
    """Apply Uma Shader to the selected character, keeping its facial atlas and rig"""
    bl_idname = "uma.apply_shader"
    bl_label = "Shading"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return obj and obj.type in {'MESH','ARMATURE'} and obj.mode == 'OBJECT'

    def execute(self, context):
        try:
            result, level, message = apply(context)
        except (OSError, RuntimeError, ValueError, LookupError, TypeError, AttributeError) as exc:
            import traceback
            traceback.print_exc()
            self.report({'ERROR'}, f'Shading cancelled: {exc}')
            return {'CANCELLED'}
        self.report({level}, message)
        return result
