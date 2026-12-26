""" Copyright 2026 Tim Hutton

    This file is part of build123d_blender.

    build123d_blender is free software: you can redistribute it and/or modify
    it under the terms of the GNU General Public License as published by
    the Free Software Foundation, either version 3 of the License, or
    (at your option) any later version.

    build123d_blender is distributed in the hope that it will be useful,
    but WITHOUT ANY WARRANTY; without even the implied warranty of
    MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
    GNU General Public License for more details.

    You should have received a copy of the GNU General Public License
    along with build123d_blender. If not, see <http://www.gnu.org/licenses/>."""

"""A sidebar panel that runs a build123d script and runs it again whenever it is saved.

Scripts normally run in a background process, so that Blender can still be used.
Scripts that import Blender modules have to run inside Blender instead.

The panel also lists the script's parameters (see parameters.py). Adjusting one runs the
script again with the new value.
"""

import contextlib
import json
import os
import time
import traceback

import bpy

from . import functions, parameters
from .runner import PartMesh, describe_error, execute_script, find_parts, get_stamp, write_values
from .worker import Worker

IDLE_SECONDS = 0.5  # how often to check for changed files
BUSY_SECONDS = 0.1  # how often to check for results (and animate the progress ring)
ADJUST_SECONDS = 0.2  # how often to check for adjusted parameters
SETTLE_SECONDS = 0.4  # how long to wait after the last adjustment, as a value may still be being dragged
script_string = "build123d_script"  # custom property: the script that an object came from
built_string = "build123d_built"  # custom property of a scene: what its parts were made from


class State:
    """What we know about the script being watched. Not saved in the .blend file.

    Watching only starts once the user has pressed Run, so opening somebody
    else's .blend file can never run a script by itself.
    """

    path = None  # the script that was last run
    stamps = {}  # file -> stamp, for the script and the local modules it imports
    pending = None  # changed stamps seen in the last poll (the file might still be being written)
    message = ""
    error = ""
    started = None  # the time that the current run started, or None if nothing is running
    sent = False  # has the current run been sent to the worker?
    result = None  # a finished result, waiting to be shown
    values = {}  # the adjusted parameters that were last run
    new_values = None  # adjusted parameters that haven't been run yet
    new_values_time = 0  # when new_values last changed
    listed = None  # the script, and its stamp, that the list of parameters was made from
    seen = None  # the same, as of the last poll (the file might still be being written)
    notice = ""  # about the parameters
    last_file_check = 0
    worker = None
    worker_broken = False  # the background process doesn't work here, so don't use it
    blender_only = set()  # scripts that have to run inside Blender


def reset_state():
    if State.started is not None:
        cancel_run()
    State.path = None
    State.stamps = {}
    State.pending = None
    State.message = ""
    State.error = ""
    State.values = {}
    State.new_values = None
    State.listed = None
    State.seen = None
    State.notice = ""


def stop_worker():
    if State.worker:
        State.worker.kill()
        State.worker = None


def start_worker():
    try:
        State.worker = Worker()
    except OSError:
        traceback.print_exc()
        State.worker_broken = True


def start_run(path):
    """Start running a script, replacing any run that is in progress."""
    if State.started is not None:
        cancel_run()
    if path != State.path:
        State.stamps = {}
    State.path = path
    # (keep watching modules we already knew about, as a mistake may be in one of them)
    State.stamps = {filename: get_stamp(filename) for filename in {path, *State.stamps}}
    State.pending = None
    if State.listed != parameters_source():
        list_parameters()
    State.values = parameters.get_adjusted(bpy.context.scene.build123d_blender)
    State.new_values = None
    State.message = ""
    State.error = ""
    State.started = time.perf_counter()
    State.sent = False
    if not State.worker and not State.worker_broken and path not in State.blender_only:
        start_worker()
    if State.worker_broken or path in State.blender_only:
        run_in_blender(path)


def cancel_run():
    State.started = None
    State.result = None
    if State.sent:  # the only way to interrupt a script is to stop its process
        State.sent = False
        stop_worker()
        start_worker()  # (get the next one ready)


def finish_run(message="", error=""):
    State.started = None
    State.sent = False
    State.result = None
    State.message = message
    State.error = error


def remember_stamps(local_stamps):
    """Watch the local modules that a script imported."""
    for filename, stamp in local_stamps.items():
        # (prefer the stamp from when the run started, in case it was saved during the run)
        State.stamps.setdefault(filename, stamp)


def describe_build(values):
    """Get something that is the same if running the script again would make the same parts."""
    return json.dumps([State.path, sorted(State.stamps.items()), sorted(values.items())])


def show_parts(path, parts):
    """Show the parts made by a script, and delete those it no longer makes."""
    for part in parts:
        functions.add_part_to_scene(part)
    # (the script may have deleted some of them again)
    current = [obj for obj in bpy.context.scene.objects if obj in functions.objects_added]
    for obj in current:
        obj.data[script_string] = path
    for obj in list(bpy.context.scene.objects):
        if obj not in current and functions.is_generated(obj) and obj.data.get(script_string) == path:
            bpy.data.objects.remove(obj, do_unlink=True)
    bpy.context.scene[built_string] = describe_build(State.values)
    count = len(current)
    finish_run(f"{count} part{'' if count == 1 else 's'} in {time.perf_counter() - State.started:.1f} s"
               if count else "No parts found in the script")


def run_in_blender(path):
    """Run a script inside Blender, which can't be used until it has finished."""
    local_stamps = {}
    functions.objects_added.clear()
    windows = bpy.context.window_manager.windows
    for window in windows:
        window.cursor_modal_set("WAIT")
    try:
        namespace = execute_script(path, local_stamps, State.values)
        # (if the script called add_part_to_scene() itself then only show those parts)
        show_parts(path, [] if functions.objects_added else find_parts(namespace))
    except (Exception, SystemExit):
        traceback.print_exc()
        finish_run(error=describe_error(path))
    finally:
        functions.objects_added.clear()
        for window in windows:
            window.cursor_modal_restore()
    remember_stamps(local_stamps)
    push_undo()


def push_undo():
    try:
        bpy.ops.ed.undo_push(message="build123d")
    except RuntimeError:  # there is no undo in background mode
        pass


def in_edit_mode():
    return any(obj.mode == "EDIT" for obj in bpy.context.scene.objects)


def show_result():
    """Show the result of a background run, if there is one and now is a good time."""
    result = State.result
    path = State.path
    if result is None:
        return
    if "error" in result:
        remember_stamps(result["stamps"])
        finish_run(error=result["error"])
        return
    if in_edit_mode():
        State.message = "Finished: leave Edit Mode to update"
        return
    if result.get("needs_blender"):
        State.blender_only.add(path)
        run_in_blender(path)
        return
    remember_stamps(result["stamps"])
    functions.objects_added.clear()
    try:
        show_parts(path, [PartMesh(*part) for part in result["parts"]])
    except Exception as error:
        traceback.print_exc()
        finish_run(error=str(error))
    finally:
        functions.objects_added.clear()
    push_undo()


def check_worker():
    """Deal with messages from the background process."""
    worker = State.worker
    if not worker:
        return
    for kind, value in worker.poll():
        if kind == "output":
            print(value, end="")
        elif kind == "ready":
            worker.ready = True
        elif kind == "result":
            State.sent = False  # (it isn't running any more, so cancelling needn't stop it)
            State.result = value
        elif kind == "exit":
            State.worker = None
            if not worker.ready:
                print(f"build123d_blender: background process failed to start (code {value}). "
                      "Scripts will run inside Blender instead.")
                State.worker_broken = True
                if State.started is not None:
                    run_in_blender(State.path)
            elif State.sent:
                finish_run(error=f"The script crashed build123d (code {value})")
            return
    if worker.ready and State.started is not None and not State.sent and State.result is None:
        State.sent = True
        worker.send((State.path, State.values))


def check_for_changes():
    """Run the script again if it, or a local module it uses, has been saved."""
    settings = bpy.context.scene.build123d_blender
    if not State.path or not settings.reload_on_save or settings.path != State.path:
        return False
    stamps = {filename: get_stamp(filename) for filename in State.stamps}
    if stamps == State.stamps or stamps[State.path] is None:
        State.pending = None
        return False
    if stamps != State.pending:  # wait for one more poll, in case the file is still being written
        State.pending = stamps
        return False
    if in_edit_mode() and (State.worker_broken or State.path in State.blender_only):
        State.message = "Script changed: leave Edit Mode to update"
        return False
    start_run(State.path)
    return True


def parameters_source():
    settings = bpy.context.scene.build123d_blender
    return bpy.context.scene.name_full, settings.script, get_stamp(settings.path)


def list_parameters():
    """Make the list of parameters match the script."""
    State.listed = parameters_source()
    dropped = parameters.update_list(bpy.context.scene.build123d_blender)
    State.notice = ""
    if dropped:
        State.notice = f"Changed in the script: {', '.join(dropped)}"
        # (this isn't an adjustment, so leave it to check_for_changes() to run the script)
        State.values = parameters.get_adjusted(bpy.context.scene.build123d_blender)


def save_adjustments():
    """Write the adjusted parameters into the script's file. Returns how many there were.

    Raises OSError, SyntaxError or ValueError if this can't be done.
    """
    scene = bpy.context.scene
    settings = scene.build123d_blender
    path = settings.path
    if State.listed != parameters_source():
        list_parameters()
    values = parameters.get_adjusted(settings)
    if not values:
        return 0
    old_stamp = get_stamp(path)
    with open(path, "rb") as f:
        source = write_values(f.read(), values)
    with open(path, "wb") as f:
        f.write(source)
    if path == State.path and values == State.values and old_stamp == State.stamps.get(path):
        # The script would make the same parts as before, so there is no need to run it again.
        shown = scene.get(built_string) == describe_build(values)
        State.stamps[path] = get_stamp(path)
        State.values = {}
        if shown:
            scene[built_string] = describe_build({})
    list_parameters()
    return len(values)


def check_parameters_source():
    """List the parameters again if the script has been saved, or a different one chosen."""
    source = parameters_source()
    if source != State.listed and source == State.seen and source[2]:
        list_parameters()
        redraw()
    State.seen = source


def check_for_adjustments():
    """Run the script again if its parameters have been adjusted (or an adjustment was undone)."""
    settings = bpy.context.scene.build123d_blender
    if not State.path or settings.path != State.path or settings.listed_script != settings.script:
        return
    values = parameters.get_adjusted(settings)
    if values == State.values:
        State.new_values = None
        return
    now = time.perf_counter()
    if values != State.new_values:
        State.new_values = values
        State.new_values_time = now
        State.notice = ""
    if now - State.new_values_time < SETTLE_SECONDS:
        return
    if bpy.context.scene.get(built_string) == describe_build(values):
        # The parts already match, e.g. after an undo or a failed run. (Running the script now would lose the redo.)
        if State.started is not None:
            cancel_run()
        State.values = values
        State.message = ""
        State.error = ""
        redraw()
        return
    if in_edit_mode() and (State.worker_broken or State.path in State.blender_only):
        State.message = "Parameters changed: leave Edit Mode to update"
        return
    start_run(State.path)


def redraw():
    for window in bpy.context.window_manager.windows:
        for area in window.screen.areas:
            if area.type == "VIEW_3D":
                for region in area.regions:
                    if region.type == "UI":
                        region.tag_redraw()


def window_context():
    """Timers have no window, which some of Blender's functions need."""
    windows = bpy.context.window_manager.windows
    if bpy.context.window or not windows:
        return contextlib.nullcontext()
    return bpy.context.temp_override(window=windows[0])


def update():
    """Do everything that needs doing regularly."""
    before = (State.message, State.error, State.started)
    now = time.perf_counter()
    if now - State.last_file_check >= IDLE_SECONDS * 0.9:
        State.last_file_check = now
        check_parameters_source()
        check_for_changes()
    check_for_adjustments()
    check_worker()
    show_result()
    if State.started is not None or before != (State.message, State.error, State.started):
        redraw()


def on_timer():
    try:
        with window_context():
            update()
    except Exception:  # (an uncaught exception would stop the timer)
        traceback.print_exc()
    return ADJUST_SECONDS if State.started is None else BUSY_SECONDS


@bpy.app.handlers.persistent
def on_load(_):
    reset_state()


@bpy.app.handlers.persistent
def on_undo(_):
    State.listed = None  # (the list of parameters may have gone back to an older version of the script)


class Build123dSettings(bpy.types.PropertyGroup):
    script: bpy.props.StringProperty(
        name="Script", description="The build123d script to run", subtype="FILE_PATH")
    reload_on_save: bpy.props.BoolProperty(
        name="Reload on save", description="After pressing Run, run the script again whenever it is saved",
        default=True)
    parameters: bpy.props.CollectionProperty(type=parameters.Build123dParameter)
    listed_script: bpy.props.StringProperty(description="The script that the parameters are from")
    other_scripts: bpy.props.StringProperty(
        description="The adjusted parameters of other scripts that have been used in this scene, as JSON")

    @property
    def path(self):
        return os.path.normpath(bpy.path.abspath(self.script)) if self.script else ""


class BUILD123D_OT_run(bpy.types.Operator):
    """Run the script and show its parts"""
    bl_idname = "build123d.run"
    bl_label = "Run"

    @classmethod
    def poll(cls, context):
        return context.mode == "OBJECT" and bool(context.scene.build123d_blender.script)

    def execute(self, context):
        path = context.scene.build123d_blender.path
        if not os.path.isfile(path):
            self.report({"ERROR"}, f"Script not found: {path}")
            return {"CANCELLED"}
        State.blender_only.discard(path)  # (it may have been edited since)
        start_run(path)
        redraw()
        return {"FINISHED"}


class BUILD123D_OT_cancel(bpy.types.Operator):
    """Stop the script that is running"""
    bl_idname = "build123d.cancel"
    bl_label = "Cancel"

    def execute(self, context):
        cancel_run()
        State.message = "Cancelled"
        redraw()
        return {"FINISHED"}


class BUILD123D_OT_save_parameters(bpy.types.Operator):
    """Write the adjusted values into the script's file, replacing the values there.
Undo doesn't change the file back"""
    bl_idname = "build123d.save_parameters"
    bl_label = "Save to Script"
    bl_options = {"INTERNAL", "UNDO"}

    def execute(self, context):
        name = os.path.basename(context.scene.build123d_blender.path)
        try:
            count = save_adjustments()
        except (OSError, SyntaxError, ValueError) as error:
            self.report({"ERROR"}, f"Could not save to {name}: {error}")
            return {"CANCELLED"}
        self.report({"INFO"}, f"Saved {count} value{'' if count == 1 else 's'} to {name}")
        redraw()
        return {"FINISHED"}


class BUILD123D_PT_panel(bpy.types.Panel):
    bl_label = "build123d"
    bl_idname = "BUILD123D_PT_panel"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "build123d"

    def draw(self, context):
        settings = context.scene.build123d_blender
        layout = self.layout
        layout.prop(settings, "script", text="")
        if State.started is None:
            layout.operator("build123d.run", icon="PLAY")
        else:
            seconds = time.perf_counter() - State.started
            loading = State.worker and not State.worker.ready
            row = layout.row()
            row.progress(text=f"{'Loading build123d' if loading else 'Building'}... {seconds:.0f} s",
                         factor=(seconds * 0.7) % 1, type="RING")
            row.operator("build123d.cancel", text="", icon="X")
        layout.prop(settings, "reload_on_save")
        current = State.path and State.path == settings.path
        if current and State.error:
            box = layout.box()
            box.alert = True
            width = max(20, int(context.region.width / (context.preferences.system.ui_scale or 1) / 7))
            text = State.error.replace("\n", " ")
            lines = [text[i:i + width] for i in range(0, min(len(text), width * 8), width)]
            for i, line in enumerate(lines):
                box.label(text=line, icon="ERROR" if i == 0 else "BLANK1")
        elif current and State.message:
            layout.label(text=State.message, icon="INFO")
        parameters.draw(layout, settings, State.notice)


classes = (*parameters.classes, Build123dSettings, BUILD123D_OT_run, BUILD123D_OT_cancel, BUILD123D_OT_save_parameters,
           BUILD123D_PT_panel)


def register():
    State.worker_broken = False
    for cls in classes:
        bpy.utils.register_class(cls)
    bpy.types.Scene.build123d_blender = bpy.props.PointerProperty(type=Build123dSettings)
    bpy.app.handlers.load_post.append(on_load)
    bpy.app.handlers.undo_post.append(on_undo)
    bpy.app.handlers.redo_post.append(on_undo)
    bpy.app.timers.register(on_timer, first_interval=IDLE_SECONDS, persistent=True)


def unregister():
    if bpy.app.timers.is_registered(on_timer):
        bpy.app.timers.unregister(on_timer)
    bpy.app.handlers.load_post.remove(on_load)
    bpy.app.handlers.undo_post.remove(on_undo)
    bpy.app.handlers.redo_post.remove(on_undo)
    del bpy.types.Scene.build123d_blender
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
    reset_state()
    stop_worker()
