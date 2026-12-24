import bpy
import os
from bpy_extras.anim_utils import action_get_channelbag_for_slot
from ..config import __addon_name__
from ..operators.Properties import get_action

class UmaActionMode(bpy.types.Operator):
    bl_idname = "uma.uma_action_mode"
    bl_label = "UMA Action"
    def execute(self, context):
        context.scene.uma_scene.is_uma_acton = False
        return {'FINISHED'}

class AnyActionMode(bpy.types.Operator):
    bl_idname = "uma.any_action_mode"
    bl_label = "Action"
    def execute(self, context):
        context.scene.uma_scene.is_uma_acton = True
        return {'FINISHED'}

class ToggleFavorite(bpy.types.Operator):
    bl_idname = "uma.toggle_favorite"
    bl_label = ""
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        scene_props = context.scene.uma_scene
        idx = scene_props.action_index
  
        if 0 <= idx < len(scene_props.filtered_actions):
            item = scene_props.filtered_actions[idx]
            item.is_favorite = not item.is_favorite
            bpy.ops.wm.save_userpref()
            
            if scene_props.action_category == "fav":
                get_action(scene_props, context)
        return {'FINISHED'}

def copy_library_action(context, datablock):
    scene_props = context.scene.uma_scene
    index = scene_props.action_index
    if not 0 <= index < len(scene_props.filtered_actions):
        raise ValueError("No action selected")
    action_name = scene_props.filtered_actions[index].name
    if not action_name or action_name == "NONE":
        raise ValueError("No action selected")

    library = os.path.join(os.path.dirname(__file__), "Umashaders.blend")
    with bpy.data.libraries.load(library, link=False) as (source, target):
        if action_name not in source.actions:
            raise ValueError(f"{action_name} not found in library")
        target.actions = [action_name]

    source_action = target.actions[0]
    if source_action is None:
        raise ValueError(f"Blender could not load {action_name}")

    try:
        offset = context.scene.frame_current
        animation_data = datablock.animation_data_create()
        target_action = animation_data.action
        copied_paths = set()
        for slot in source_action.slots:
            if slot.target_id_type not in {datablock.id_type, 'UNSPECIFIED'}:
                continue
            bag = action_get_channelbag_for_slot(source_action, slot)
            if bag is None:
                continue
            for source_curve in bag.fcurves:
                path = source_curve.data_path
                if isinstance(datablock, bpy.types.Object) and not path.startswith('pose.bones['):
                    continue
                channel = (path, source_curve.array_index)
                if channel in copied_paths or not source_curve.keyframe_points:
                    continue
                try:
                    datablock.path_resolve(path)
                except ValueError:
                    continue
                if target_action is None:
                    target_action = bpy.data.actions.new(f"{datablock.name}Action")
                    animation_data.action = target_action
                target_curve = target_action.fcurve_ensure_for_datablock(
                    datablock, path, index=source_curve.array_index,
                    group_name=source_curve.group.name if source_curve.group else "",
                )
                for source_key in source_curve.keyframe_points:
                    key = target_curve.keyframe_points.insert(
                        source_key.co.x + offset, source_key.co.y, options={'FAST'},
                    )
                    key.interpolation = source_key.interpolation
                    key.easing = source_key.easing
                    key.type = source_key.type
                    key.amplitude = source_key.amplitude
                    key.back = source_key.back
                    key.period = source_key.period
                    key.handle_left_type = source_key.handle_left_type
                    key.handle_right_type = source_key.handle_right_type
                    key.handle_left = (source_key.handle_left.x + offset, source_key.handle_left.y)
                    key.handle_right = (source_key.handle_right.x + offset, source_key.handle_right.y)
                target_curve.update()
                copied_paths.add(channel)
        if not copied_paths:
            raise ValueError(f"{action_name} has no channels for {datablock.name}")
    finally:
        bpy.data.actions.remove(source_action)


class ApplyAction(bpy.types.Operator):
    bl_idname = "uma.apply_action"
    bl_label = "Apply Action"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return context.active_object and context.active_object.type == 'ARMATURE'

    def execute(self, context):
        try:
            copy_library_action(context, context.active_object)
        except (OSError, RuntimeError, ValueError) as error:
            self.report({'ERROR'}, str(error))
            return {'CANCELLED'}
        return {'FINISHED'}


class ApplyKeyAction(bpy.types.Operator):
    bl_idname = "uma.apply_key_action"
    bl_label = "Apply Action"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return context.active_object and context.active_object.type == 'MESH' and context.active_object.data.shape_keys

    def execute(self, context):
        try:
            copy_library_action(context, context.active_object.data.shape_keys)
        except (OSError, RuntimeError, ValueError) as error:
            self.report({'ERROR'}, str(error))
            return {'CANCELLED'}
        return {'FINISHED'}
