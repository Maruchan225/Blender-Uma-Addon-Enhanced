"""Fit the appended MMR_Rig_relative in a single edit of the template."""
import bpy

from .uma_skeleton import BACK, DIGITS, SIDES, TORSO, UP


def fit_metarig(meta, model, settings):
    j = model.joints
    bpy.ops.object.mode_set(mode='EDIT')
    bones = meta.data.edit_bones

    def put(name, head, tail, roll_axis, parent=None, connect=False):
        if (tail - head).length <= model.epsilon:
            raise ValueError(f'MMR: zero length for {name}. Check the corresponding UmaViewer joints.')
        bone = bones[name]
        bone.use_connect = False
        if parent:
            bone.parent = bones[parent]
        bone.head, bone.tail = head, tail
        bone.align_roll(roll_axis)
        bone.use_connect = connect

    # Remove surplus *template* links before moving joints. The spine component
    # needs at least three bones. If both intermediates are absent, split Hip.
    chain = {TORSO[k]: j[k] for k in model.torso}
    if len(chain) == 4:
        chain['spine.001'] = j['Hip'].lerp(j['Chest'], 0.5)
    for name in ('spine.001', 'spine.002'):
        if name not in chain:
            bones.remove(bones[name])
    names = [n for n in TORSO.values() if n in chain]
    for i, name in enumerate(names):
        tail = chain[names[i+1]] if i+1 < len(names) else model.skull()
        # super_head owns a separate chain whose base must touch the torso.
        put(name, chain[name], tail, -BACK, names[i-1] if i else None,
            i > 0 and name != 'spine.004')

    face = ['face'] + [b.name for b in bones['face'].children_recursive]
    if model.eyes:
        origin = bones['face'].head.copy()
        width = (bones['eye.L'].head - bones['eye.R'].head).length
        scale = model.distance('Eye_L', 'Eye_R') / width
        if scale <= 0:
            raise ValueError('Eye_L and Eye_R coincide.')
        geometry = {n: (bones[n].head.copy(), bones[n].tail.copy()) for n in face}
        for name, (a, b) in geometry.items():
            bones[name].head = j['Head'] + (a - origin) * scale
            bones[name].tail = j['Head'] + (b - origin) * scale
        for side in SIDES:
            eye = bones['eye.' + side]
            eye.translate(j['Eye_' + side] - eye.head)
    else:
        for name in reversed(face):
            bones.remove(bones[name])

    for side in SIDES:
        def joint(name):
            return name + '_' + side

        def link(name):
            return name + '.' + side

        arm, elbow, wrist = map(joint, ('Arm', 'Elbow', 'Wrist'))
        shoulder = joint('Shoulder')
        if shoulder in j:
            put(link('shoulder'), j[shoulder], j[arm], UP)
        else:
            bones.remove(bones[link('shoulder')])
        joint_pos = model.bend(arm, elbow, wrist, True, settings)
        put(link('upper_arm'), j[arm], joint_pos, -BACK,
            link('shoulder') if shoulder in j else 'spine.003', shoulder in j)
        put(link('forearm'), joint_pos, j[wrist], -BACK, link('upper_arm'), True)
        hand = model.bones[wrist]
        hand_tip = hand.tail_local if settings.Disable_hand_fix else (
            j[wrist] + (j[wrist] - joint_pos).normalized() * hand.length)
        put(link('hand'), j[wrist], hand_tip, -BACK, link('forearm'), True)

        thigh, knee, ankle = map(joint, ('Thigh', 'Knee', 'Ankle'))
        joint_pos = model.bend(thigh, knee, ankle, False, settings)
        put(link('thigh'), j[thigh], joint_pos, BACK)
        put(link('shin'), joint_pos, j[ankle], BACK, link('thigh'), True)
        ball, tip, inside, outside = model.sole(side)
        put(link('foot'), j[ankle], ball, -UP, link('shin'), True)
        put(link('toe'), ball, tip, UP, link('foot'), True)
        put(link('heel.02'), inside, outside, UP, link('foot'))

        # A palm fan needs siblings. On reduced hands parent digits to the hand
        # directly. Rigify accepts two-link fingers with the original .01/.03 names.
        full = all(len(model.fingers[d, side]) == 3 for d in DIGITS.values())
        for index, digit in enumerate(DIGITS.values()):
            mapped = model.fingers[digit, side]
            for k in (3, 2, 1):
                name = link(f'{digit}.0{k}')
                if name not in mapped.values():
                    bones.remove(bones[name])
            parent = link('hand')
            if index and full:
                parent = link(f'palm.0{index}')
                base = j[next(iter(mapped))]
                put(parent, j[wrist].lerp(base, 0.35), base, UP, link('hand'))
            axis = -BACK if not index and not settings.Thumb_twist_aligns_with_the_world_Z_axis else UP
            sources = list(mapped)
            for i, (source, name) in enumerate(mapped.items()):
                start = j[source]
                if i+1 < len(sources):
                    end = j[sources[i+1]]
                elif not settings.f_pin or (model.bones[source].tail_local - start).xy.length > model.epsilon:
                    end = model.bones[source].tail_local
                else:
                    prev = j[sources[i-1]] if i else j[wrist]
                    end = start + (start - prev) * (0.75 if i else 0.45)
                put(name, start, end, axis, parent, i > 0)
                parent = name
        if not full:
            for index in range(1, 5):
                bones.remove(bones[link(f'palm.0{index}')])

    bpy.ops.object.mode_set(mode='OBJECT')
    for chain in model.fingers.values():
        if chain:
            base = meta.pose.bones[next(iter(chain.values()))]
            if len(chain) == 1:
                base.rigify_type = 'basic.super_copy'
                base.rigify_parameters.make_control = True
                base.rigify_parameters.make_deform = True
            else:
                base.rigify_type = 'limbs.super_finger'
                base.rigify_parameters.make_extra_ik_control = settings.Enable_finger_IK
    for s in SIDES:
        if settings.Disable_toe_position_constraint:
            meta.pose.bones['toe.' + s].mmr_bone.Set_constraints[1] = False
    for name in model.mapping.values():
        if name not in meta.pose.bones:
            raise ValueError(f'MMR template is missing {name}.')
    return {name: tuple(meta.pose.bones[name].mmr_bone.Set_constraints)
            for name in model.mapping.values()}
