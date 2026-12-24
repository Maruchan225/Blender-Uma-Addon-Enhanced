"""Build an independent MMR/Rigify controller and bind it only after generation."""
from contextlib import contextmanager
from importlib import import_module

import bpy
from mathutils import Vector

from .uma_skeleton import Skeleton, SIDES
from .uma_metarig import fit_metarig

MMR_CONSTRAINTS = (('MMR_复制旋转', 'COPY_ROTATION'), ('MMR_复制位置', 'COPY_LOCATION'),
                   ('MMR_复制缩放', 'COPY_SCALE'))


def activate(context, obj):
    if context.object and context.object.mode != 'OBJECT':
        bpy.ops.object.mode_set(mode='OBJECT')
    bpy.ops.object.select_all(action='DESELECT')
    obj.select_set(True)
    context.view_layer.objects.active = obj


@contextmanager
def generation(context, arm):
    """Track just this operation's new IDs and constraints, even if Rigify cancels."""
    data = bpy.data
    groups = (data.objects, data.collections, data.armatures, data.meshes, data.texts,
              data.curves, data.actions)
    original = {block.session_uid for group in groups for block in group}
    selected = tuple(context.selected_objects)
    mode = arm.mode
    created = []
    muted = []
    complete = False
    try:
        activate(context, arm)
        yield created, muted
        complete = True
    finally:
        if not complete:
            if context.object and context.object.mode != 'OBJECT':
                bpy.ops.object.mode_set(mode='OBJECT')
            for bone, constraint in reversed(created):
                bone.constraints.remove(constraint)
            for constraint, influence in muted:
                constraint.influence = influence
            activate(context, arm)
            fresh = [block for group in groups for block in group if block.session_uid not in original]
            if fresh:
                data.batch_remove(ids=fresh)
            arm.hide_set(False)
            for obj in selected:
                obj.select_set(True)
            if mode != 'OBJECT':
                bpy.ops.object.mode_set(mode=mode)
            context.view_layer.update()


def place(rig, arm):
    rig.parent = arm.parent
    rig.matrix_parent_inverse = arm.matrix_parent_inverse
    rig.matrix_world = arm.matrix_world
    rig.show_in_front = True


def configure(context, rig, model, settings):
    activate(context, rig)
    bpy.ops.object.mode_set(mode='EDIT')
    bones = rig.data.edit_bones
    torso = bones['torso']
    root = bones['root']
    if model.kind == 'Chibi':
        # Mini exports use a pelvis origin. Put the ground control at the soles.
        floor = min(bones['ORG-heel.02.' + s].head.z for s in SIDES)
        root.translate(Vector((0, 0, floor - root.head.z)))
        root.length = model.distance('Wrist_L', 'Wrist_R') * 0.62
    redirect = bones.new('torso_root')
    redirect.head = torso.head
    redirect.head.z = sum(bones['thigh_ik.' + s].tail.z for s in SIDES) / 2
    redirect.tail = redirect.head + torso.vector
    redirect.parent = root
    redirect.use_deform = False
    torso.parent = redirect
    for s in SIDES:
        bones['hand_ik.' + s].parent = redirect
    bpy.ops.object.mode_set(mode='OBJECT')
    pose = rig.pose.bones
    controls = rig.data.collections_all
    controls['Torso (Redirect)'].assign(rig.data.bones['torso_root'])
    for items in (rig.data.bones, pose):
        src, dest = items['torso'].color, items['torso_root'].color
        dest.palette = src.palette
        if src.palette == 'CUSTOM':
            for key in ('active', 'normal', 'select'):
                setattr(dest.custom, key, getattr(src.custom, key))
    pose['torso_root'].custom_shape = pose['root'].custom_shape
    for key in ('neck_follow', 'head_follow'):
        pose['torso'][key] = float(not settings.Upper_body_linkage)
    for s in SIDES:
        for limb in ('upper_arm', 'thigh'):
            parent = pose[limb + '_parent.' + s]
            parent['IK_Stretch'] = 0.0
            parent['pole_vector'] = bool(settings.Polar_target)
            # Rigify drives LIMIT_DISTANCE, but the IK solver itself can still
            # compress short segments. Respect the same switch on both IK paths.
            end = 'forearm' if limb == 'upper_arm' else 'shin'
            for con in pose[f'MCH-{end}_ik.{s}'].constraints:
                if con.type == 'IK':
                    con.use_stretch = False
                    drv = con.driver_add('use_stretch').driver
                    drv.type = 'AVERAGE'
                    var = drv.variables.new()
                    var.type = 'SINGLE_PROP'
                    var.targets[0].id = rig
                    var.targets[0].data_path = parent.path_from_id() + '["IK_Stretch"]'
        if 'Toe_' + s not in model.mapping:
            pose['toe.' + s].hide = True
        for name in ('hand_ik.', 'foot_ik.', 'upper_arm_ik_target.', 'thigh_ik_target.'):
            ctrl = pose[name + s]
            if not ctrl.custom_shape or ctrl.length < model.epsilon:
                raise ValueError(f'Rigify produced an invalid IK control: {ctrl.name}')
    if model.kind == 'Chibi':
        # Widgets use the fitted bone lengths. Fit the head ring to the actual skull.
        radius = max((abs(p.x - model.joints['Head'].x) for p in model.points['Head']), default=0)
        if radius:
            scale = radius * 2.15 / pose['head'].length
            pose['head'].custom_shape_scale_xyz = (scale, 1, scale)
    for name in ('Face (Primary)', 'Face (Secondary)', 'Torso (Tweak)', 'Fingers (Detail)',
                 'Fingers (IK)', 'Arm.L (FK)', 'Arm.R (FK)', 'Arm.L (Tweak)', 'Arm.R (Tweak)',
                 'Leg.L (FK)', 'Leg.R (FK)', 'Leg.L (Tweak)', 'Leg.R (Tweak)'):
        if name in controls:
            controls[name].is_visible = False
    for name in ('ear.L', 'ear.R', 'jaw_master', 'teeth.B', 'tongue_master', 'teeth.T', 'nose_master'):
        if name in pose:
            pose[name].hide = True
    if settings.Use_ITASC_solver:
        rig.pose.ik_solver = 'ITASC'
    rig.update_tag()
    context.view_layer.update()


def make_helpers(context, rig, model, settings):
    # Preserve UmaViewer's rest rolls, including inverted Head and vertical
    # Ankle end markers. Compensate the evaluated IK bind, not just the edit roll.
    targets = {}
    for source, name in model.mapping.items():
        prefix = 'ORG-' if settings.ORG_mode or name.startswith('eye.') else 'DEF-'
        targets[source] = ('ORG-' + name + '_parent', prefix + name)
    for source, target in model.twist.items():
        targets[source] = ('ORG-' + source + '_parent', target)
    matrices = {}
    for source, (name, target) in targets.items():
        parent = rig.pose.bones.get(target)
        if parent is None:
            raise ValueError(f'MMR: missing generated bone {target} for {source}.')
        matrices[name] = (parent.bone.matrix_local @ parent.matrix.inverted()
                          @ model.bones[source].matrix_local)
    bpy.ops.object.mode_set(mode='EDIT')
    bones = rig.data.edit_bones
    for source, (name, target) in targets.items():
        helper = bones.new(name)
        helper.length = model.bones[source].length
        helper.matrix = matrices[name]
        helper.use_deform = False
        helper.parent = bones[target]
        rig.data.collections_all['ORG'].assign(helper)
    bpy.ops.object.mode_set(mode='OBJECT')
    context.view_layer.update()
    return {k: v[0] for k, v in targets.items()}


def bind(context, arm, rig, model, flags, targets, created, muted):
    for name, target in targets.items():
        bone = arm.pose.bones[name]
        # Only disable IK that competes with an actual mapped limb.
        for con in bone.constraints:
            if con.type == 'IK' and con.influence:
                muted.append((con, con.influence))
                con.influence = 0.0
        mask = (True, False, False) if name in model.twist else flags[model.mapping[name]]
        for enabled, (label, kind) in zip(mask, MMR_CONSTRAINTS, strict=True):
            if enabled:
                con = bone.constraints.new(kind)
                created.append((bone, con))
                con.name = label
                con.target, con.subtarget = rig, target
    context.view_layer.update()
    for bone, constraint in created:
        if not constraint.is_valid or constraint.subtarget not in rig.pose.bones:
            raise ValueError(f'Invalid MMR constraint: {bone.name} -> {constraint.subtarget}')


def generate_controller(context):
    module = next((n for n in context.preferences.addons.keys()
                   if n.rsplit('.', 1)[-1].lower() == 'mikumikurig'), None)
    if not module:
        raise ValueError('Install and enable the Blender 5.3 build of MikuMikuRig.')
    template = import_module(module + '.addons.MikuMikuRig.rig_template')
    template.ensure_rigify()
    arm = context.active_object
    settings = arm.mmr
    with generation(context, arm) as (created, muted):
        model = Skeleton(context, arm)
        for name in (*model.mapping, *model.twist):
            for label, _ in MMR_CONSTRAINTS:
                if label in arm.pose.bones[name].constraints:
                    raise ValueError(f'{arm.name} already has MMR constraints on {name}. Use the existing rig.')
        meta = template.append_metarig(context)
        meta.name = 'MMR-' + arm.name
        activate(context, meta)
        flags = fit_metarig(meta, model, settings)
        if settings.Only_meta_bones_are_generated:
            for key in ('presets', 'Import_presets', 'json_filepath', 'Enable_finger_IK'):
                setattr(meta.mmr, key, getattr(settings, key))
            meta.mmr.Generate_controllers = True
            meta.mmr.mmd_Armature = arm
            meta.mmr.MMR_Arm = True
            place(meta, arm)
            settings.Only_meta_bones_are_generated = False
            return meta, model
        result = bpy.ops.pose.rigify_generate()
        rig = meta.data.rigify_target_rig
        if 'FINISHED' not in result or not rig:
            raise RuntimeError('Rigify could not generate a controller from MMR_Rig_relative.')
        rig.name = 'RIG-' + arm.name
        rig['uma_skeleton'] = model.kind
        place(rig, arm)
        configure(context, rig, model, settings)
        targets = make_helpers(context, rig, model, settings)
        bind(context, arm, rig, model, flags, targets, created, muted)
        meta_data = meta.data
        bpy.data.objects.remove(meta, do_unlink=True)
        if not meta_data.users:
            bpy.data.armatures.remove(meta_data)
        if not settings.Hide_mmd_skeleton:
            arm.hide_set(True)
        activate(context, rig)
        context.view_layer.update()
        return rig, model
