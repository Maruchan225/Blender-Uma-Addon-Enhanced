"""UmaViewer rest landmarks in armature space. Never edit the skinned skeleton."""
from collections import defaultdict
from math import radians, tan
from mathutils import Vector

SIDES = ('L', 'R')
TORSO = {'Hip': 'spine', 'Waist': 'spine.001', 'Spine': 'spine.002',
         'Chest': 'spine.003', 'Neck': 'spine.004', 'Head': 'spine.006'}
LIMBS = {'Shoulder': 'shoulder', 'Arm': 'upper_arm', 'Elbow': 'forearm',
         'Wrist': 'hand', 'Thigh': 'thigh', 'Knee': 'shin', 'Ankle': 'foot', 'Toe': 'toe'}
DIGITS = {'Thumb': 'thumb', 'Index': 'f_index', 'Middle': 'f_middle',
          'Ring': 'f_ring', 'Pinky': 'f_pinky'}
TWISTS = {'ArmRoll': 'forearm', 'ShoulderRoll': 'upper_arm'}
REQUIRED = {'Hip', 'Chest', 'Neck', 'Head'} | {
    f'{name}_{s}' for s in SIDES for name in ('Arm', 'Elbow', 'Wrist', 'Thigh', 'Knee', 'Ankle')
}
UP = Vector((0, 0, 1))
BACK = Vector((0, 1, 0))
RIGHT = Vector((1, 0, 0))


def weighted_points(context, arm):
    """Use skin landmarks for the skull and soles, even with split meshes."""
    names = {'Head'} | {f'{n}_{s}' for s in SIDES
                        for n in ('Ankle', 'Ankle_offset', 'Toe', 'Toe_offset')}
    points = defaultdict(list)
    inverse = arm.matrix_world.inverted()
    for mesh in context.scene.objects:
        if mesh.type != 'MESH' or not any(m.type == 'ARMATURE' and m.object == arm for m in mesh.modifiers):
            continue
        indices = {g.index: g.name for g in mesh.vertex_groups if g.name in names}
        matrix = inverse @ mesh.matrix_world
        for vertex in mesh.data.vertices:
            for g in vertex.groups:
                if g.group in indices and g.weight >= 0.5:
                    points[indices[g.group]].append(matrix @ vertex.co)
    return points


class Skeleton:
    def __init__(self, context, arm):
        self.bones = arm.data.bones
        self.joints = {b.name: b.head_local.copy() for b in self.bones}
        missing = REQUIRED.difference(self.joints)
        if missing:
            raise ValueError('UmaViewer: missing required bones: ' + ', '.join(sorted(missing)) +
                             '. Import with Rename Bones - L / R Suffix disabled.')
        self.trunk = self.distance('Hip', 'Head')
        if self.trunk < 1e-5:
            raise ValueError('Hip and Head coincide. Check the rest skeleton and import scale.')
        self.epsilon = self.trunk * 1e-4
        self.torso = [n for n in TORSO if n in self.joints]
        chains = [self.torso]
        for s in SIDES:
            chains.extend([[n + '_' + s for n in part] for part in
                           [('Arm', 'Elbow', 'Wrist'), ('Thigh', 'Knee', 'Ankle')]])
        for chain in chains:
            for a, b in zip(chain, chain[1:]):
                if self.distance(a, b) < self.epsilon:
                    raise ValueError(f'Invalid rest skeleton: {a} and {b} coincide.')
        self.leg = sum(self.distance('Thigh_' + s, 'Knee_' + s) +
                       self.distance('Knee_' + s, 'Ankle_' + s) for s in SIDES) / 2
        reduced = ('Spine' not in self.joints or
                   all('Index_02_' + s not in self.joints for s in SIDES) or
                   'M_Eye' in self.joints)
        self.kind = 'Chibi' if reduced and self.leg / self.trunk < 1.15 else 'Normal'
        self.mapping = {n: TORSO[n] for n in self.torso}
        self.twist = {}
        self.fingers = {}
        self.eyes = all('Eye_' + s in self.joints for s in SIDES)
        for s in SIDES:
            for name, target in LIMBS.items():
                if name + '_' + s in self.joints:
                    self.mapping[name + '_' + s] = target + '.' + s
            if self.eyes:
                self.mapping['Eye_' + s] = 'eye.' + s
            for name, target in TWISTS.items():
                if name + '_' + s in self.joints:
                    self.twist[name + '_' + s] = f'DEF-{target}.{s}.001'
            for digit, meta in DIGITS.items():
                chain = {}
                for i in (1, 2, 3):
                    name = f'{digit}_0{i}_{s}'
                    if name in self.joints:
                        chain[name] = f'{meta}.0{i}.{s}'
                self.fingers[meta, s] = chain
                self.mapping.update(chain)
        self.points = weighted_points(context, arm)

    def distance(self, a, b):
        return (self.joints[a] - self.joints[b]).length

    def skull(self):
        head = self.joints['Head']
        if self.kind == 'Normal' and self.bones['Head'].tail_local.z > head.z + self.epsilon:
            return self.bones['Head'].tail_local.copy()
        height = max((p.z - head.z for p in self.points['Head']), default=self.trunk)
        return head + UP * max(height * 0.65, self.trunk * 0.25)

    def sole(self, side):
        """Rigify leg requires four segments and a lateral heel, even on a rigid shoe."""
        ankle = self.joints['Ankle_' + side]
        points = [p for name in ('Ankle', 'Ankle_offset', 'Toe', 'Toe_offset')
                  for p in self.points[name + '_' + side]]
        front = min((p.y for p in points), default=ankle.y - 0.35 * self.leg)
        back = max((p.y for p in points), default=ankle.y + 0.1 * self.leg)
        floor = min((p.z for p in points), default=ankle.z - self.leg * 0.15)
        width = max((abs(p.x - ankle.x) for p in points), default=self.leg * 0.1)
        span = max(ankle.y - front, self.leg * 0.15)
        pivot = self.joints.get('Toe_' + side)
        if pivot is None:
            pivot = Vector((ankle.x, ankle.y - span * 0.68, floor + (ankle.z - floor) * 0.15))
        tip = pivot - BACK * max(pivot.y - front, span * 0.2)
        heel = Vector((ankle.x, back, floor))
        lateral = RIGHT * max(width, self.leg * 0.04) * (1 if side == 'L' else -1)
        return pivot, tip, heel - lateral, heel + lateral

    def bend(self, a, b, c, arm, settings):
        # Rigify derives the pole from the rejection of the joint onto the limb.
        # Keep measured bends. Give a straight limb a deterministic bend plane.
        start, mid, end = (self.joints[n] for n in (a, b, c))
        axis = end - start
        if axis.length < self.epsilon:
            raise ValueError(f'Cannot solve IK: {a} and {c} coincide.')
        projection = start + (mid - start).project(axis)
        offset = mid - projection
        explicit = settings.Bend_the_bones if arm else settings.Bend_the_leg_bones
        if not explicit and offset.length > axis.length * 0.001:
            return mid
        direction = BACK if arm else -BACK
        direction = direction - direction.project(axis)
        if direction.length < 1e-4:
            direction = UP - UP.project(axis)
        angle = settings.Bend_angle_arm if arm else settings.Bend_angle_leg
        depth = 0.5 * tan(radians(min(abs(angle), 30))) if explicit else 0
        if offset.length > axis.length * 0.001:
            direction = offset
        return projection + direction.normalized() * max(offset.length, axis.length * max(depth, 0.005))
