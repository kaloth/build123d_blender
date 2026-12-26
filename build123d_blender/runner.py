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

"""Runs build123d scripts and turns their parts into meshes.

This is used in two ways: as a module inside Blender, and as the main program of
the background process that worker.py starts. So it must not import bpy.
"""

import io
import linecache
import os
import pickle
import queue
import struct
import sys
import threading
import traceback
from dataclasses import dataclass


# Importing any of these means that a script has to run inside Blender.
blender_modules = {"bpy", "bl_ext", "bmesh", "mathutils", "bpy_extras", "bl_math", "gpu", "gpu_extras",
                   "blf", "aud", "imbuf", "idprop", "addon_utils", "freestyle"}


class NeedsBlender(BaseException):
    """Raised in the background process when a script imports a Blender module.

    (Not an Exception, so that 'except ImportError' or similar in a script can't catch it.)
    """


@dataclass
class PartMesh:
    """The parts of a build123d part that Blender needs."""
    label: str
    color: tuple | None
    position: tuple
    verts: list  # relative to position
    triangles: list


def fix_typing_extensions():
    """Let build123d work with the typing_extensions in Blender 5.2.

    Blender's own copy is used in preference to our wheel, and it predates the
    renaming of Sentinel to sentinel.
    """
    try:
        import typing_extensions
    except ImportError:
        return
    if not hasattr(typing_extensions, "sentinel") and hasattr(typing_extensions, "Sentinel"):
        typing_extensions.sentinel = typing_extensions.Sentinel


def mesh_from_part(part, tolerance=0.1, angular_tolerance=0.1):
    """Convert a build123d part to a PartMesh."""
    if isinstance(part, PartMesh):
        return part
    raw_verts, triangles = part.tessellate(tolerance=tolerance, angular_tolerance=angular_tolerance)
    x, y, z = part.location.position
    return PartMesh(
        label=part.label,
        color=tuple(part.color) if part.color else None,
        position=(x, y, z),
        verts=[(v.X - x, v.Y - y, v.Z - z) for v in raw_verts],  # (verts have part.location baked-in)
        triangles=[tuple(triangle) for triangle in triangles])


def get_stamp(filename):
    """Get something that changes when a file is saved."""
    try:
        stat = os.stat(filename)
        return stat.st_mtime_ns, stat.st_size
    except OSError:
        return None  # (some editors briefly remove the file while saving)


def is_inside(filename, folder):
    folder = os.path.realpath(folder)
    try:
        return os.path.commonpath([os.path.realpath(filename), folder]) == folder
    except ValueError:  # e.g. different drives on Windows
        return False


def execute_script(path, local_stamps):
    """Run a script and return its global variables.

    The stamps of any modules it imports from its own folder are added to local_stamps.
    """
    folder = os.path.dirname(path)
    linecache.checkcache()
    with open(path, "rb") as f:
        code = compile(f.read(), path, "exec")
    namespace = {"__name__": "__main__", "__file__": path}
    modules_before = set(sys.modules)
    sys.path.insert(0, folder)
    try:
        exec(code, namespace)
    finally:
        if folder in sys.path:
            sys.path.remove(folder)
        # forget modules that live beside the script, so that edits to them are picked up next time
        for name in set(sys.modules) - modules_before:
            filename = getattr(sys.modules[name], "__file__", None)
            if filename and is_inside(filename, folder):
                local_stamps[filename] = get_stamp(filename)
                del sys.modules[name]
    return namespace


def find_parts(namespace):
    """Find the parts to show in a script's global variables.

    If any have a label then only those are shown. Otherwise all are shown,
    named after their variables, except those starting with an underscore.
    """
    import build123d
    parts = []
    seen = set()
    for name, value in namespace.items():
        if name.startswith("_"):
            continue
        if isinstance(value, build123d.BuildPart):
            value = value.part
        if not isinstance(value, build123d.Shape) or id(value) in seen or not value.faces():
            continue
        seen.add(id(value))
        parts.append((name, value))
    if any(part.label for _, part in parts):
        parts = [(name, part) for name, part in parts if part.label]
    for name, part in parts:
        part.label = part.label or name
    labels = [part.label for _, part in parts]
    for label in labels:
        assert labels.count(label) == 1, f"More than one part is labelled '{label}'."
    return [part for _, part in parts]


def describe_error(path):
    """Describe the current exception, with the line of the script that caused it."""
    error_type, error, tb = sys.exc_info()
    line = None
    if isinstance(error, SyntaxError) and error.filename == path:
        line = error.lineno
    for frame in traceback.extract_tb(tb):
        if frame.filename == path:
            line = frame.lineno
    where = f"Line {line}: " if line else ""
    return f"{where}{error_type.__name__}: {getattr(error, 'msg', None) or error}"


# ---- The rest is only used in the background process. ----


def write_message(stream, message):
    data = pickle.dumps(message, protocol=pickle.HIGHEST_PROTOCOL)
    stream.write(struct.pack("<Q", len(data)) + data)
    stream.flush()


def read_message(stream):
    """Read one message. Returns None at the end of the stream."""
    header = stream.read(8)
    if len(header) < 8:
        return None
    size = struct.unpack("<Q", header)[0]
    data = stream.read(size)
    return pickle.loads(data) if len(data) == size else None


class BlockBlenderModules:
    """An import hook that notices when a script needs to run inside Blender."""

    @staticmethod
    def find_spec(name, path=None, target=None):
        if name.partition(".")[0] in blender_modules:
            raise NeedsBlender(name)
        return None


def run_job(path):
    """Run a script, returning a dictionary that describes what happened."""
    local_stamps = {}
    try:
        parts = [mesh_from_part(part) for part in find_parts(execute_script(path, local_stamps))]
        # (sent as plain tuples because this file has a different module name in Blender)
        return {"parts": [(p.label, p.color, p.position, p.verts, p.triangles) for p in parts],
                "stamps": local_stamps}
    except NeedsBlender:
        return {"needs_blender": True}
    except BaseException:
        traceback.print_exc()
        return {"error": describe_error(path), "stamps": local_stamps}


def main():
    # Keep the pipes to Blender for ourselves. Scripts get an empty stdin, and
    # anything they print goes to stderr, which Blender shows in its console.
    from_blender = os.fdopen(os.dup(0), "rb")
    to_blender = os.fdopen(os.dup(1), "wb")
    devnull = os.open(os.devnull, os.O_RDONLY)
    os.dup2(devnull, 0)
    os.dup2(2, 1)
    sys.stdin = io.StringIO()
    sys.stdout = sys.stderr

    sys.path[:] = read_message(from_blender)
    sys.meta_path.insert(0, BlockBlenderModules)
    jobs = queue.Queue()

    def read_jobs():
        while (message := read_message(from_blender)) is not None:
            jobs.put(message)
        os._exit(0)  # Blender has gone, so stop even if a script is still running

    threading.Thread(target=read_jobs, daemon=True).start()
    fix_typing_extensions()
    import build123d  # (slow, so do it once now)
    write_message(to_blender, ("ready", None))
    while True:
        write_message(to_blender, ("result", run_job(jobs.get())))
        sys.stderr.flush()


if __name__ == "__main__":
    main()
