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

"""A sidebar panel that runs build123d scripts and runs them again whenever they are saved.

A scene has a list of scripts. Each has its own parts and its own parameters (see
parameters.py). Adjusting a parameter runs its script again with the new value.

Scripts normally run in background processes, several at once, so that Blender can still be
used. Scripts that import Blender modules have to run inside Blender instead, one at a time.

Blender's data is only ever used from its main thread (by on_timer() and the operators), as
bpy isn't thread-safe. So however many scripts are running, their parts are added in turn.
"""

import contextlib
import json
import os
import time
import traceback
import uuid

import bpy

from . import functions, parameters
from .runner import PartMesh, describe_error, execute_script, find_parts, get_stamp, write_values
from .worker import Worker

IDLE_SECONDS = 0.5  # how often to check for changed files
BUSY_SECONDS = 0.1  # how often to check for results (and animate the progress ring)
ADJUST_SECONDS = 0.2  # how often to check for adjusted parameters
SETTLE_SECONDS = 0.4  # how long to wait after the last adjustment, as a value may still be being dragged
SPARE_SECONDS = 120  # how long to keep more than one background process when they have nothing to do

# How many scripts to run at once, unless the user chooses. (Each process needs its own copy of
# build123d in memory, and build123d can use several processors for one script.)
DEFAULT_AT_ONCE = max(1, min(4, (os.cpu_count() or 1) // 2))


class ScriptState:
    """What we know about one of the scripts. Not saved in the .blend file.

    A script is only watched once the user has run it, so opening somebody
    else's .blend file can never run a script by itself.
    """

    def __init__(self):
        self.path = None  # the file that was last run
        self.stamps = {}  # file -> stamp, for the script and the local modules it imports
        self.pending = None  # changed stamps seen in the last poll (the file might still be being written)
        self.message = ""
        self.error = ""
        self.needs_blender = False  # does it have to run inside Blender?
        self.values = {}  # the adjusted parameters that were last run
        self.new_values = None  # adjusted parameters that haven't been run yet
        self.new_values_time = 0  # when new_values last changed
        self.listed = None  # the script, and its stamp, that the list of parameters was made from
        self.seen = None  # the same, as of the last poll (the file might still be being written)
        self.notice = ""  # about the parameters


class Run:
    """One run of a script, from when it leaves the queue until its parts are shown."""

    def __init__(self):
        self.started = time.perf_counter()
        self.worker = None  # the background process that is running it
        self.result = None  # its finished result, waiting to be shown

    @property
    def is_building(self):
        return self.result is None

    @property
    def needs_blender(self):
        """Is it waiting for its turn to run inside Blender?"""
        return self.result is not None and bool(self.result.get("needs_blender"))


class State:
    """What is going on. Not saved in the .blend file."""

    scripts = {}  # uid of a script -> ScriptState
    queue = []  # uids of the scripts that are waiting to run
    runs = {}  # uid of a script that is running -> Run, in the order that they started
    last_file_check = 0
    selected = "unknown"  # session_uid of the object that was last seen selected, or None
    last_click = None  # identifies the last time that an object was clicked on
    workers = []  # the background processes
    worker_limit = None  # the most that could be started here, if some failed to
    workers_broken = False  # background processes don't work here, so don't use them


def get_state(script):
    return State.scripts.setdefault(script.uid, ScriptState())


def reset_state():
    State.queue = []
    for run in State.runs.values():
        if run.worker:
            stop_worker(run.worker)
    State.runs = {}
    State.scripts = {}
    State.selected = "unknown"


def stop_worker(worker):
    worker.kill()
    State.workers.remove(worker)


def start_worker():
    try:
        State.workers.append(Worker())
    except OSError as error:
        traceback.print_exc()
        worker_failed(error)


def worker_failed(reason):
    """Manage without a background process that couldn't be started."""
    if State.workers:  # e.g. there isn't enough memory for another one
        State.worker_limit = len(State.workers)
        print(f"build123d_blender: a background process failed to start ({reason}). "
              f"Only {State.worker_limit} will be used.")
        return
    print(f"build123d_blender: background process failed to start ({reason}). "
          "Scripts will run inside Blender instead.")
    State.workers_broken = True
    for run in State.runs.values():
        if run.is_building:
            run.result = {"needs_blender": True}


def runs_in_blender(state):
    return State.workers_broken or state.needs_blender


def get_at_once():
    """Return how many scripts can run at once."""
    addon = bpy.context.preferences.addons.get(__package__)
    at_once = addon.preferences.at_once if addon and addon.preferences else DEFAULT_AT_ONCE
    return min(at_once, State.worker_limit or at_once)


def request_run(script):
    """Run a script as soon as possible. If it is running already then start it again."""
    if script.uid in State.runs:
        cancel_run(script.uid)
        State.queue.insert(0, script.uid)
    elif script.uid not in State.queue:
        State.queue.append(script.uid)


def run_next():
    """Start as many of the scripts in the queue as we can."""
    while State.queue and sum(run.is_building for run in State.runs.values()) < get_at_once():
        script = functions.get_script(State.queue.pop(0))
        if script:  # (it may have been removed)
            start_run(script)


def start_run(script):
    state = get_state(script)
    path = script.path
    if path != state.path:
        state.stamps = {}
    state.path = path
    # (keep watching modules we already knew about, as a mistake may be in one of them)
    state.stamps = {filename: get_stamp(filename) for filename in {path, *state.stamps}}
    state.pending = None
    if state.listed != parameters_source(script):
        list_parameters(script)
    state.values = parameters.get_adjusted(script)
    state.new_values = None
    state.message = ""
    state.error = ""
    run = State.runs[script.uid] = Run()
    if runs_in_blender(state):
        run.result = {"needs_blender": True}  # (show_results() will run it)


def cancel_run(uid):
    run = State.runs.pop(uid)
    if run.worker:  # the only way to interrupt a script is to stop its process
        stop_worker(run.worker)
        if not State.workers:
            start_worker()  # (get the next one ready)


def finish_run(uid, message="", error=""):
    state = State.scripts[uid]
    state.message = message
    state.error = error
    del State.runs[uid]


def remember_stamps(state, local_stamps):
    """Watch the local modules that a script imported."""
    for filename, stamp in local_stamps.items():
        # (prefer the stamp from when the run started, in case it was saved during the run)
        state.stamps.setdefault(filename, stamp)


def describe_build(state, values):
    """Get something that is the same if running the script again would make the same parts."""
    return json.dumps([state.path, sorted(state.stamps.items()), sorted(values.items())])


def show_parts(script, parts):
    """Show the parts made by a script, and delete those it no longer makes."""
    for part in parts:
        functions.add_part_to_scene(part)
    # (the script may have deleted some of them again)
    current = [obj for obj in bpy.context.scene.objects if obj in functions.objects_added]
    for obj in functions.get_objects(script):
        if obj not in current:
            bpy.data.objects.remove(obj, do_unlink=True)
    state = get_state(script)
    script.built = describe_build(state, state.values)
    count = len(current)
    seconds = time.perf_counter() - State.runs[script.uid].started
    finish_run(script.uid, f"{count} part{'' if count == 1 else 's'} in {seconds:.1f} s"
               if count else "No parts found in the script")


def run_in_blender(script):
    """Run a script inside Blender, which can't be used until it has finished."""
    state = get_state(script)
    uid = script.uid
    run = State.runs[uid]
    run.started = time.perf_counter()
    local_stamps = {}
    windows = bpy.context.window_manager.windows
    for window in windows:
        window.cursor_modal_set("WAIT")
    try:
        with functions.adding_parts_from(uid):
            namespace = execute_script(state.path, local_stamps, state.values)
            # (find it again, as the script could have done anything to Blender's data)
            script = functions.get_script(uid)
            if not script:
                raise RuntimeError("The script has gone from the list")
            # (if the script called add_part_to_scene() itself then only show those parts)
            show_parts(script, [] if functions.objects_added else find_parts(namespace))
    except (Exception, SystemExit):
        traceback.print_exc()
        if State.runs.get(uid) is run:  # (not if the script opened another file)
            finish_run(uid, error=describe_error(state.path))
    finally:
        for window in windows:
            window.cursor_modal_restore()
    remember_stamps(state, local_stamps)
    push_undo()


def push_undo():
    try:
        bpy.ops.ed.undo_push(message="build123d")
    except RuntimeError:  # there is no undo in background mode
        pass


def in_edit_mode():
    return any(obj.mode == "EDIT" for obj in bpy.context.scene.objects)


def show_results():
    """Show the results of the runs that have finished, if now is a good time."""
    for uid, run in list(State.runs.items()):
        if run.is_building:
            continue
        script = functions.get_script(uid)
        if not script:  # it has been removed from the list
            del State.runs[uid]
            continue
        state = get_state(script)
        if "error" in run.result:
            remember_stamps(state, run.result["stamps"])
            finish_run(uid, error=run.result["error"])
        elif in_edit_mode():
            state.message = "Finished: leave Edit Mode to update"
        elif run.needs_blender:
            state.needs_blender = True
            # It may use the parts made by the scripts above it, so let those that started earlier finish.
            if next(iter(State.runs)) == uid:
                run_in_blender(script)
                return  # (that may have taken a while, or changed anything, so look at the others next time)
        else:
            remember_stamps(state, run.result["stamps"])
            try:
                with functions.adding_parts_from(uid):
                    show_parts(script, [PartMesh(*part) for part in run.result["parts"]])
            except Exception as error:
                traceback.print_exc()
                finish_run(uid, error=str(error))
            push_undo()


def find_run(worker):
    """Return the uid of the script that a background process is running, and its Run."""
    return next(((uid, run) for uid, run in State.runs.items() if run.worker is worker), (None, None))


def check_workers():
    """Deal with messages from the background processes."""
    for worker in list(State.workers):
        for kind, value in worker.poll():
            uid, run = find_run(worker)
            if kind == "output":
                print(value, end="")
            elif kind == "ready":
                worker.ready = True
                worker.last_used = time.perf_counter()
            elif kind == "result":
                worker.last_used = time.perf_counter()
                if run:
                    run.worker = None  # (so cancelling the run needn't stop the process)
                    run.result = value
            elif kind == "exit":
                State.workers.remove(worker)
                if not worker.ready:
                    worker_failed(f"code {value}")
                elif run:
                    finish_run(uid, error=f"The script crashed build123d (code {value})")


def send_to_workers():
    """Give the runs that haven't been sent yet to background processes, starting more if needed."""
    unsent = [(uid, run) for uid, run in State.runs.items() if run.is_building and not run.worker]
    busy = [run.worker for run in State.runs.values() if run.worker]
    idle = [worker for worker in State.workers if worker.ready and worker not in busy]
    # (runs aren't tied to a process that is still loading, as another may become free first)
    for (uid, run), worker in zip(unsent, idle):
        state = State.scripts[uid]
        run.worker = worker
        run.started = time.perf_counter()
        worker.send((state.path, state.values))
    loading = sum(not worker.ready for worker in State.workers)
    for _ in range(len(unsent) - len(idle) - loading):
        if len(State.workers) < get_at_once() and not State.workers_broken:
            start_worker()
    # Spare processes use a lot of memory, so only keep one of them.
    for worker in idle[len(unsent):]:
        if len(State.workers) > 1 and time.perf_counter() - worker.last_used > SPARE_SECONDS:
            stop_worker(worker)


def check_for_changes(script):
    """Run a script again if it, or a local module it uses, has been saved."""
    state = get_state(script)
    if not bpy.context.scene.build123d_blender.reload_on_save or script.path != state.path:
        return
    stamps = {filename: get_stamp(filename) for filename in state.stamps}
    if stamps == state.stamps or stamps[state.path] is None:
        state.pending = None
        return
    if stamps != state.pending:  # wait for one more poll, in case the file is still being written
        state.pending = stamps
        return
    if in_edit_mode() and runs_in_blender(state):
        state.message = "Script changed: leave Edit Mode to update"
        return
    request_run(script)


def parameters_source(script):
    return bpy.context.scene.name_full, script.script, get_stamp(script.path)


def list_parameters(script):
    """Make the list of parameters match the script."""
    state = get_state(script)
    state.listed = parameters_source(script)
    dropped = parameters.update_list(script)
    state.notice = ""
    if dropped:
        state.notice = f"Changed in the script: {', '.join(dropped)}"
        # (this isn't an adjustment, so leave it to check_for_changes() to run the script)
        state.values = parameters.get_adjusted(script)


def save_adjustments(script):
    """Write the adjusted parameters into the script's file. Returns how many there were.

    Raises OSError, SyntaxError or ValueError if this can't be done.
    """
    state = get_state(script)
    path = script.path
    if state.listed != parameters_source(script):
        list_parameters(script)
    values = parameters.get_adjusted(script)
    if not values:
        return 0
    old_stamp = get_stamp(path)
    with open(path, "rb") as f:
        source = write_values(f.read(), values)
    with open(path, "wb") as f:
        f.write(source)
    if path == state.path and values == state.values and old_stamp == state.stamps.get(path):
        # The script would make the same parts as before, so there is no need to run it again.
        shown = script.built == describe_build(state, values)
        state.stamps[path] = get_stamp(path)
        state.values = {}
        if shown:
            script.built = describe_build(state, {})
    list_parameters(script)
    return len(values)


def check_parameters_source(script):
    """List the parameters again if the script has been saved, or a different file chosen."""
    state = get_state(script)
    source = parameters_source(script)
    if source != state.listed and source == state.seen and source[2]:
        list_parameters(script)
        redraw()
    state.seen = source


def check_for_adjustments(script):
    """Run a script again if its parameters have been adjusted (or an adjustment was undone)."""
    state = get_state(script)
    if not state.path or script.path != state.path or script.listed_script != script.script:
        return
    values = parameters.get_adjusted(script)
    if values == state.values:
        state.new_values = None
        return
    now = time.perf_counter()
    if values != state.new_values:
        state.new_values = values
        state.new_values_time = now
        state.notice = ""
    if now - state.new_values_time < SETTLE_SECONDS:
        return
    if script.built == describe_build(state, values):
        # The parts already match, e.g. after an undo or a failed run. (Running the script now would lose the redo.)
        if script.uid in State.runs:
            cancel_run(script.uid)
        state.values = values
        state.message = ""
        state.error = ""
        redraw()
        return
    if in_edit_mode() and runs_in_blender(state):
        state.message = "Parameters changed: leave Edit Mode to update"
        return
    request_run(script)


def follow_selection(settings):
    """When an object is selected, pick the script that made it."""
    operators = bpy.context.window_manager.operators
    last = operators[-1] if operators else None
    click = last.as_pointer() if last and last.bl_idname in ("VIEW3D_OT_select", "OUTLINER_OT_item_activate") else None
    # (the object that is clicked on may be selected already)
    clicked = click is not None and click != State.last_click
    State.last_click = click
    objects = bpy.context.view_layer.objects
    obj = objects.active
    if not obj or not obj.select_get():
        obj = next(iter(objects.selected), None)  # e.g. after a box select
    selected = obj.session_uid if obj else None
    if selected == State.selected and not clicked:
        return  # (so that a script can still be picked in the list)
    first_time = State.selected == "unknown"
    State.selected = selected
    if first_time or not obj or not functions.is_generated(obj):
        return
    for i, script in enumerate(settings.scripts):
        if script.uid == obj.data.get(functions.script_string) and i != settings.active:
            settings.active = i
            redraw()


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


def describe_progress():
    runs = [(uid, run.worker, run.is_building) for uid, run in State.runs.items()]
    return runs, list(State.queue), [(state.message, state.error) for state in State.scripts.values()]


def update():
    """Do everything that needs doing regularly."""
    before = describe_progress()
    settings = bpy.context.scene.build123d_blender
    if settings.script:
        convert_old_settings(settings)
    follow_selection(settings)
    now = time.perf_counter()
    check_files = now - State.last_file_check >= IDLE_SECONDS * 0.9
    if check_files:
        State.last_file_check = now
    for script in settings.scripts:
        if check_files:
            check_parameters_source(script)
        if script.uid not in State.queue:  # (a queued script will use the latest version of everything)
            if check_files:
                check_for_changes(script)
            check_for_adjustments(script)
    check_workers()
    show_results()
    run_next()
    send_to_workers()
    if State.runs or before != describe_progress():
        redraw()


def on_timer():
    try:
        with window_context():
            update()
    except Exception:  # (an uncaught exception would stop the timer)
        traceback.print_exc()
    return BUSY_SECONDS if State.runs or State.queue else ADJUST_SECONDS


@bpy.app.handlers.persistent
def on_load(_):
    reset_state()


@bpy.app.handlers.persistent
def on_undo(_):
    for state in State.scripts.values():
        state.listed = None  # (the list of parameters may have gone back to an older version of the script)


def add_script(settings, filepath):
    """Add a script to the list. The same file can be added more than once, to use different parameters."""
    script = settings.scripts.add()
    script.uid = uuid.uuid4().hex
    script.script = filepath
    settings.active = len(settings.scripts) - 1
    return script


def convert_old_settings(settings):
    """Convert a scene from when there could only be one script."""
    script = add_script(settings, settings.script)
    script.listed_script = settings.listed_script
    for old in settings.parameters:
        item = script.parameters.add()
        for field in parameters.saved_fields:
            setattr(item, field, getattr(old, field))
    for obj in bpy.context.scene.objects:
        if functions.is_generated(obj) and obj.data.get(functions.script_string) == script.path:
            obj.data[functions.script_string] = script.uid
    settings.script = ""
    settings.parameters.clear()


def on_file_chosen(self, context):
    """Name a script after its file."""
    name = os.path.splitext(bpy.path.basename(self.script))[0]
    others = {script.name for script in self.id_data.build123d_blender.scripts if script.uid != self.uid}
    names = [name] + [f"{name} {i}" for i in range(2, len(others) + 2)]
    self.name = next(name for name in names if name not in others)


# Without this, newer versions of Blender show paths that start with // in red.
path_options = ({"PATH_SUPPORTS_BLEND_RELATIVE"}
                if "is_path_supports_blend_relative" in bpy.types.Property.bl_rna.properties else set())


class Build123dScript(bpy.types.PropertyGroup):
    # (name is already a property of every PropertyGroup)
    script: bpy.props.StringProperty(
        name="File", description="The build123d script to run", subtype="FILE_PATH",
        options={"ANIMATABLE"} | path_options, update=on_file_chosen)
    uid: bpy.props.StringProperty(description="Identifies this script's parts, even if its file is moved")
    parameters: bpy.props.CollectionProperty(type=parameters.Build123dParameter)
    listed_script: bpy.props.StringProperty(description="The file that the parameters are from")
    built: bpy.props.StringProperty(description="What the script's parts were made from")

    @property
    def path(self):
        return os.path.normpath(bpy.path.abspath(self.script)) if self.script else ""


class Build123dSettings(bpy.types.PropertyGroup):
    scripts: bpy.props.CollectionProperty(type=Build123dScript)
    active: bpy.props.IntProperty(name="Script", description="Select a script to show its parameters")
    reload_on_save: bpy.props.BoolProperty(
        name="Reload on save", description="Once a script has been run, run it again whenever it is saved",
        default=True)

    # From when there could only be one script. See convert_old_settings().
    script: bpy.props.StringProperty()
    parameters: bpy.props.CollectionProperty(type=parameters.Build123dParameter)
    listed_script: bpy.props.StringProperty()

    @property
    def active_script(self):
        return self.scripts[self.active] if 0 <= self.active < len(self.scripts) else None


class Build123dPreferences(bpy.types.AddonPreferences):
    bl_idname = __package__

    at_once: bpy.props.IntProperty(
        name="Parallel script limit", min=1, soft_max=8, max=32, default=DEFAULT_AT_ONCE,
        description="How many scripts can run at once. More can be faster, but each one needs "
                    "its own copy of build123d in memory. "
                    "Use 1 to run the scripts in order, e.g. if one uses a file that another makes")

    def draw(self, context):
        self.layout.prop(self, "at_once")


class BUILD123D_OT_add_script(bpy.types.Operator):
    """Choose one or more build123d scripts to add to this scene, and run them"""
    bl_idname = "build123d.add_script"
    bl_label = "Add Script"
    bl_options = {"UNDO"}

    filepath: bpy.props.StringProperty(subtype="FILE_PATH")
    directory: bpy.props.StringProperty(subtype="DIR_PATH")
    files: bpy.props.CollectionProperty(type=bpy.types.OperatorFileListElement)
    filter_glob: bpy.props.StringProperty(default="*.py", options={"HIDDEN"})

    @classmethod
    def poll(cls, context):
        return context.mode == "OBJECT"

    def invoke(self, context, event):
        context.window_manager.fileselect_add(self)
        return {"RUNNING_MODAL"}

    def execute(self, context):
        paths = [os.path.join(self.directory, file.name) for file in self.files if file.name] or [self.filepath]
        paths = [path for path in paths if os.path.isfile(path)]
        if not paths:
            self.report({"ERROR"}, "No script was chosen")
            return {"CANCELLED"}
        for path in paths:
            if context.preferences.filepaths.use_relative_paths and bpy.data.filepath:
                with contextlib.suppress(ValueError):  # e.g. different drives on Windows
                    path = bpy.path.relpath(path)
            request_run(add_script(context.scene.build123d_blender, path))
        redraw()
        return {"FINISHED"}


class BUILD123D_OT_remove_script(bpy.types.Operator):
    """Remove the selected script from the list and delete its parts. The script's file isn't deleted"""
    bl_idname = "build123d.remove_script"
    bl_label = "Remove Script"
    bl_options = {"UNDO"}

    @classmethod
    def poll(cls, context):
        return context.mode == "OBJECT" and context.scene.build123d_blender.active_script is not None

    def execute(self, context):
        settings = context.scene.build123d_blender
        script = settings.active_script
        if script.uid in State.runs:
            cancel_run(script.uid)
        for obj in functions.get_objects(script):
            bpy.data.objects.remove(obj, do_unlink=True)
        settings.scripts.remove(settings.active)
        settings.active = max(0, min(settings.active, len(settings.scripts) - 1))
        redraw()
        return {"FINISHED"}


class BUILD123D_OT_select_parts(bpy.types.Operator):
    """Select all of the selected script's parts in the 3D viewport, and nothing else"""
    bl_idname = "build123d.select_parts"
    bl_label = "Select Parts"
    bl_options = {"UNDO"}

    @classmethod
    def poll(cls, context):
        return context.mode == "OBJECT" and context.scene.build123d_blender.active_script is not None

    def execute(self, context):
        script = context.scene.build123d_blender.active_script
        parts = [obj for obj in functions.get_objects(script) if obj.visible_get() and not obj.hide_select]
        if not parts:
            self.report({"WARNING"}, f"{script.name} has no parts that can be selected. "
                                     "They may be hidden, or the script may not have been run")
            return {"CANCELLED"}
        for obj in list(context.view_layer.objects.selected):
            obj.select_set(False)
        for obj in parts:
            obj.select_set(True)
        if context.view_layer.objects.active not in parts:
            context.view_layer.objects.active = parts[0]
        return {"FINISHED"}


class BUILD123D_OT_run(bpy.types.Operator):
    bl_idname = "build123d.run"
    bl_label = "Run"

    all: bpy.props.BoolProperty(options={"SKIP_SAVE"})

    @classmethod
    def description(cls, context, properties):
        return "Run every script in the list" if properties.all else "Run the selected script and show its parts"

    @classmethod
    def poll(cls, context):
        return context.mode == "OBJECT" and context.scene.build123d_blender.active_script is not None

    def execute(self, context):
        settings = context.scene.build123d_blender
        missing = []
        for script in settings.scripts if self.all else [settings.active_script]:
            if os.path.isfile(script.path):
                get_state(script).needs_blender = False  # (it may have been edited since)
                request_run(script)
            else:
                missing.append(script.path or script.name)
        if missing:
            self.report({"ERROR"}, f"Script not found: {', '.join(missing)}")
        redraw()
        return {"CANCELLED"} if missing and not State.queue else {"FINISHED"}


class BUILD123D_OT_cancel(bpy.types.Operator):
    """Stop the selected script"""
    bl_idname = "build123d.cancel"
    bl_label = "Cancel"

    def execute(self, context):
        script = context.scene.build123d_blender.active_script
        if not script:
            return {"CANCELLED"}
        if script.uid in State.runs:
            cancel_run(script.uid)
        elif script.uid in State.queue:
            State.queue.remove(script.uid)
        get_state(script).message = "Cancelled"
        redraw()
        return {"FINISHED"}


class BUILD123D_OT_save_parameters(bpy.types.Operator):
    """Write the adjusted values into the script's file, replacing the values there.
Undo doesn't change the file back"""
    bl_idname = "build123d.save_parameters"
    bl_label = "Save to Script"
    bl_options = {"INTERNAL", "UNDO"}

    def execute(self, context):
        script = context.scene.build123d_blender.active_script
        if not script:
            return {"CANCELLED"}
        name = os.path.basename(script.path)
        try:
            count = save_adjustments(script)
        except (OSError, SyntaxError, ValueError) as error:
            self.report({"ERROR"}, f"Could not save to {name}: {error}")
            return {"CANCELLED"}
        self.report({"INFO"}, f"Saved {count} value{'' if count == 1 else 's'} to {name}")
        redraw()
        return {"FINISHED"}


class BUILD123D_UL_scripts(bpy.types.UIList):
    def draw_item(self, context, layout, data, item, icon, active_data, active_property, index=0, flt_flag=0):
        state = State.scripts.get(item.uid) or ScriptState()  # (Blender's data can't be changed while drawing)
        row = layout.row(align=True)
        run = State.runs.get(item.uid)
        if run and not run.needs_blender:
            row.label(text="", icon="PLAY")
        elif run or item.uid in State.queue:
            row.label(text="", icon="TIME")
        else:
            row.label(text="", icon="ERROR" if state.error else "CHECKMARK" if state.message else "FILE_SCRIPT")
        row.prop(item, "name", text="", emboss=False)
        if any(parameter.is_adjusted for parameter in item.parameters):
            row.label(text="", icon="GREASEPENCIL")


class BUILD123D_PT_panel(bpy.types.Panel):
    bl_label = "build123d"
    bl_idname = "BUILD123D_PT_panel"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "build123d"

    def draw(self, context):
        settings = context.scene.build123d_blender
        layout = self.layout
        script = settings.active_script
        if not script:
            layout.operator("build123d.add_script", icon="ADD")
            return
        row = layout.row()
        row.template_list("BUILD123D_UL_scripts", "", settings, "scripts", settings, "active", rows=3)
        column = row.column(align=True)
        column.operator("build123d.add_script", text="", icon="ADD")
        column.operator("build123d.remove_script", text="", icon="REMOVE")
        column.separator()
        column.operator("build123d.select_parts", text="", icon="RESTRICT_SELECT_OFF")
        layout.prop(script, "script", text="")
        row = layout.row()
        run = State.runs.get(script.uid)
        if run and not run.needs_blender:
            loading = run.is_building and not run.worker
            seconds = time.perf_counter() - run.started
            row.progress(text=f"{'Loading build123d' if loading else 'Building'}... {seconds:.0f} s",
                         factor=(seconds * 0.7) % 1, type="RING")
            row.operator("build123d.cancel", text="", icon="X")
        elif run or script.uid in State.queue:
            row.label(text="Waiting...", icon="TIME")
            row.operator("build123d.cancel", text="", icon="X")
        else:
            row.operator("build123d.run", icon="PLAY")
            if len(settings.scripts) > 1:
                row.operator("build123d.run", text="Run All").all = True
        layout.prop(settings, "reload_on_save")
        state = State.scripts.get(script.uid) or ScriptState()
        current = state.path and state.path == script.path
        if current and state.error:
            box = layout.box()
            box.alert = True
            width = max(20, int(context.region.width / (context.preferences.system.ui_scale or 1) / 7))
            text = state.error.replace("\n", " ")
            lines = [text[i:i + width] for i in range(0, min(len(text), width * 8), width)]
            for i, line in enumerate(lines):
                box.label(text=line, icon="ERROR" if i == 0 else "BLANK1")
        elif current and state.message:
            layout.label(text=state.message, icon="INFO")
        parameters.draw(layout, script, state.notice)


classes = (*parameters.classes, Build123dScript, Build123dSettings, Build123dPreferences,
           BUILD123D_OT_add_script, BUILD123D_OT_remove_script, BUILD123D_OT_select_parts, BUILD123D_OT_run, BUILD123D_OT_cancel,
           BUILD123D_OT_save_parameters, BUILD123D_UL_scripts, BUILD123D_PT_panel)


def register():
    State.workers_broken = False
    State.worker_limit = None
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
    for worker in list(State.workers):
        stop_worker(worker)
