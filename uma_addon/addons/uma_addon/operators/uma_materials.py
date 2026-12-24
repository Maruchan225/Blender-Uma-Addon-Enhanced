"""Per-material adapters for the original Uma shader library (Blender 5.3)."""
from pathlib import Path

import bpy

from .uma_textures import FACIAL, upstream

LIBRARY = Path(__file__).with_name('Umashaders.blend')
COLLECTION = 'Icosphere of Materials Collection'
TAG = 'uma_shading_role'


def uma_group(material):
    return next((n for n in material.node_tree.nodes if n.type == 'GROUP' and
                 'Diffuse Texture' in n.inputs and ' Ctrl Texture' in n.inputs), None)


def library(context, linked):
    # Use the collection's actual data blocks. An unrelated material called
    # "Uma Shader" elsewhere in the scene must never become our template.
    coll = bpy.data.collections.get(COLLECTION)
    if not coll:
        with bpy.data.libraries.load(str(LIBRARY), link=False) as (source, dest):
            if COLLECTION not in source.collections:
                raise ValueError(f'Missing {COLLECTION} in {LIBRARY.name}')
            dest.collections = [COLLECTION]
        coll = dest.collections[0]
        # The material sample sphere is otherwise visible behind a side view.
        for sample in coll.all_objects:
            if sample.type == 'MESH':
                sample.hide_render = True
    if coll.name not in context.scene.collection.children and coll not in context.scene.collection.children_recursive:
        context.scene.collection.children.link(coll)
        linked.append(coll)
    templates = {}
    outlines = None
    for obj in coll.all_objects:
        if obj.type != 'MESH':
            continue
        for mat in obj.data.materials:
            if mat and mat.node_tree:
                if uma_group(mat):
                    templates['body'] = mat
                elif mat.name.startswith('Uma Eyes'):
                    templates['eyes'] = mat
        for mod in obj.modifiers:
            if mod.type == 'NODES' and mod.node_group and mod.node_group.name.startswith('Uma Outlines'):
                outlines = mod.node_group
    if not outlines:
        outlines = bpy.data.node_groups.get('Uma Outlines')
    if not outlines:
        with bpy.data.libraries.load(str(LIBRARY), link=False) as (source, dest):
            dest.node_groups = ['Uma Outlines']
        outlines = dest.node_groups[0]
    if not outlines or not {'body','eyes'}.issubset(templates):
        raise ValueError('Incomplete Uma shader library. Check the original Icosphere collection.')
    return templates, outlines


def make_node(tree, kind, label, x, y):
    node = tree.nodes.new(kind)
    node.label = label
    node.location = (x, y)
    return node


def set_input(tree, socket, value):
    for link in list(socket.links):
        tree.links.remove(link)
    if isinstance(value, bpy.types.NodeSocket):
        tree.links.new(value, socket)
    else:
        socket.default_value = value


def configure_group(tree, group, maps, part, diffuse):
    """Bind maps and the two automatic switches. Keep the library's artistic controls."""
    inputs = group.inputs
    skin = part == 'face' or part in FACIAL
    if skin:
        inputs['Toggle If Face [0=Off,1=On]'].default_value = 1
    if 'emi' in maps:
        inputs['Emmission Toggle'].default_value = 1
    x, y = group.location
    if 'base' not in maps:
        # Red allows the light test, green controls highlight/face mask,
        # blue is opacity raised to the fifth power.
        set_input(tree, inputs['Base Texture'], (1, 0.5 if skin else 0, 1, 1))
    if 'ctrl' not in maps:
        # Only B is a rim mask. A solid white mask clips the dark areas of
        # mixed hair/ear atlases. Keep metallic G and facial overlays clear.
        if skin:
            set_input(tree, inputs[' Ctrl Texture'], (0, 0, 0, 1))
        else:
            luma = make_node(tree, 'ShaderNodeRGBToBW', 'Atlas luminance', x-680, y-630)
            ctrl = make_node(tree, 'ShaderNodeCombineColor', 'Fallback Ctrl · B', x-465, y-630)
            ctrl.inputs[0].default_value = ctrl.inputs[1].default_value = 0
            tree.links.new(diffuse, luma.inputs[0])
            tree.links.new(luma.outputs[0], ctrl.inputs[2])
            set_input(tree, inputs[' Ctrl Texture'], ctrl.outputs[0])
    if 'shad_c' not in maps:
        # Supply an untinted shadow map without changing Shaded Color or
        # Shaded Intensity. Facial atlas cells must match their skin border.
        shadow = diffuse
        if not skin:
            shade = make_node(tree, 'ShaderNodeVectorMath', 'Fallback Shaded Texture', x-465, y-310)
            shade.operation = 'SCALE'
            shade.inputs['Scale'].default_value = 0.6
            tree.links.new(diffuse, shade.inputs[0])
            shadow = shade.outputs[0]
        set_input(tree, inputs['Shaded Texture'], shadow)
    if 'emi' not in maps:
        set_input(tree, inputs['Emmission Texture'], (0, 0, 0, 1))


def atlas_material(old, source, maps, template, part):
    """Keep the source UV chain, Fix Mini blush multiply/ramp and expression drivers."""
    mat = old.copy()
    tree = mat.node_tree
    node = tree.nodes[source.name]
    node.image = maps['diff']
    surface = next(n for n in tree.nodes if n.type == 'OUTPUT_MATERIAL' and n.is_active_output)
    shader = next((n for n in upstream(surface.inputs['Surface']) if n.type=='GROUP'
                   and 'Base Tex' in n.inputs and 'Base Alpha' in n.inputs), None)
    color = node.outputs['Color']
    alpha = node.outputs['Alpha'] if part in {'eyebrow','eyelash','eye_highlight'} else None
    if shader:
        for name in ('Base Tex','Base Alpha'):
            socket = shader.inputs[name]
            if socket.is_linked and node in set(upstream(socket)):
                original = socket.links[0].from_socket
                if name == 'Base Tex':
                    color = original
                elif original.node != node or part == 'cheek':
                    alpha = original
    # Fix Mini creates both nodes in the same place. Separate them only
    # on the new material so the artist can adjust the blush and opacity.
    if part == 'cheek' and alpha is not None and color.node != alpha.node:
        if color.node.location == alpha.node.location:
            color.node.location = (-360, 300)
            alpha.node.location = (-360, -180)
    # Keep real transparency on any additional cut-out accessory.
    if alpha is None and node.image.channels == 4 and node.image.alpha_mode != 'NONE':
        alpha = node.outputs['Alpha']
    group = make_node(tree, 'ShaderNodeGroup', 'Uma Shader · ' + part, 450, 300)
    base = uma_group(template)
    group.node_tree = base.node_tree
    group.width = base.width
    for src, dest in zip(base.inputs, group.inputs):
        if not src.is_linked and hasattr(src, 'default_value'):
            dest.default_value = src.default_value
    ambient = make_node(tree, 'ShaderNodeMixRGB', 'Ambient lighting', 180, 300)
    ambient.blend_type = 'MULTIPLY'
    ambient.inputs[0].default_value = 1
    ambient.inputs[2].default_value = (1, 1, 1, 1)
    tree.links.new(color, ambient.inputs[1])
    albedo = ambient.outputs[0]
    tree.links.new(albedo, group.inputs['Diffuse Texture'])
    for i,(key, socket) in enumerate((('ctrl',' Ctrl Texture'), ('base','Base Texture'),
                                      ('shad_c','Shaded Texture'), ('emi','Emmission Texture'))):
        if key in maps:
            tex = make_node(tree, 'ShaderNodeTexImage', key, 100, -80-i*340)
            tex.image = maps[key]
            if node.inputs['Vector'].is_linked:
                tree.links.new(node.inputs['Vector'].links[0].from_socket, tex.inputs['Vector'])
            tree.links.new(tex.outputs[0], group.inputs[socket])
    configure_group(tree, group, maps, part, albedo)
    output = group.outputs[0]
    if alpha is not None:
        trans = make_node(tree, 'ShaderNodeBsdfTransparent', 'Transparent', 760, 480)
        mix = make_node(tree, 'ShaderNodeMixShader', 'Preserve alpha', 1000, 300)
        tree.links.new(alpha, mix.inputs[0])
        tree.links.new(trans.outputs[0], mix.inputs[1])
        tree.links.new(output, mix.inputs[2])
        output = mix.outputs[0]
        if part in ('cheek','eyebrow','eyelash','eye_highlight'):
            mat.surface_render_method = 'BLENDED'
            mat.use_transparency_overlap = False
    surface.location = (1250, 300)
    tree.links.new(output, surface.inputs['Surface'])
    if shader and not any(s.is_linked for s in shader.outputs) and not tree.animation_data:
        tree.nodes.remove(shader)
    for n in tree.nodes:
        n.select = (n == group)
    tree.nodes.active = group
    return mat


def regular_material(template, maps, part):
    mat = template.copy()
    tree = mat.node_tree
    eye = part == 'eye'
    keys = ('diff', 'eyehi00', 'eyehi01', 'eyehi02') if eye else ('diff', 'ctrl', 'shad_c', 'base', 'emi')
    # These are known slots in the bundled templates, independent of the
    # source node names, language and object names.
    for i,key in enumerate(keys):
        node = tree.nodes['Image Texture' + (f'.{i:03}' if i else '')]
        node.image = maps.get(key)
        if key not in maps and eye:
            for link in list(node.outputs[0].links):
                socket = link.to_socket
                set_input(tree, socket, 0.0)
    if not eye:
        group = uma_group(mat)
        configure_group(tree, group, maps, part, tree.nodes['Image Texture'].outputs[0])
    return mat


def convert(old, part, node, image, mini, templates, textures):
    # Mini eye atlases include lashes, highlights *and opaque skin*. Match the
    # face lighting across their UV border. Uma Eyes expects a separate iris.
    eye = part == 'eye' and not mini
    maps = textures.maps(old, image, part, eye)
    if mini:
        mat = atlas_material(old, node, maps, templates['body'], part)
    else:
        mat = regular_material(templates['eyes' if eye else 'body'], maps, part)
    mat.name = old.name[:48] + ' · UMA'
    mat[TAG] = part
    mat['uma_source'] = old
    if not any(n.type=='OUTPUT_MATERIAL' and n.is_active_output and n.inputs['Surface'].is_linked
               for n in mat.node_tree.nodes):
        raise ValueError(f'Invalid shader output for {old.name}')
    return mat
