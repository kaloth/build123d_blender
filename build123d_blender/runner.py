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
the background processes that worker.py starts. So it must not import bpy.
"""

import ast
import io
import linecache
import math
import os
import pickle
import queue
import re
import struct
import sys
import threading
import tokenize
import traceback
from collections import Counter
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


@dataclass
class Parameter:
    """A value near the top level of a script that can be adjusted without editing the script."""
    name: str  # e.g. "length", or "offset[0]" for one of the numbers in a tuple
    kind: str  # "NUMBER", "COUNT" (a whole number), "SWITCH" or "TEXT"
    default: str  # the value in the script, as Python code
    section: str  # the heading comment that it comes under, e.g. "# ---- Lid ----"
    comment: str  # the comment on the same line


def literal_value(node):
    """Return the value of a number, bool or string that is written out in a script, or None."""
    try:
        value = ast.literal_eval(node)
    except (ValueError, TypeError, MemoryError, RecursionError):
        return None  # e.g. it is calculated from other values
    if type(value) not in (bool, int, float, str) or (type(value) is float and not math.isfinite(value)):
        return None
    return value


def module_level_nodes(node):
    """Yield the nodes that can set a script's global variables."""
    for child in ast.iter_child_nodes(node):
        if not isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda,
                                  ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
            yield child
            yield from module_level_nodes(child)


def find_literals(tree):
    """Yield (name, node, statement) for each adjustable value in a script.

    Variables that are set more than once are left out, as are those starting with an underscore.
    """
    times_set = Counter(node.id for node in module_level_nodes(tree)
                        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store))
    for statement in tree.body:
        if isinstance(statement, ast.Assign) and len(statement.targets) == 1:
            target = statement.targets[0]
        elif isinstance(statement, ast.AnnAssign) and statement.value:
            target = statement.target
        else:
            continue
        value = statement.value
        values = value.elts if isinstance(value, (ast.Tuple, ast.List)) else None
        found = []
        if isinstance(target, ast.Name):
            if values is None:
                found = [(target.id, target.id, value)]
            else:  # offset = (1, 2)
                found = [(target.id, f"{target.id}[{i}]", node) for i, node in enumerate(values)]
        elif isinstance(target, (ast.Tuple, ast.List)) and values and len(values) == len(target.elts):
            # width, height = 1, 2
            found = [(name.id, name.id, node) for name, node in zip(target.elts, values)
                     if isinstance(name, ast.Name)]
        for variable, name, node in found:
            if times_set[variable] == 1 and not variable.startswith("_") and literal_value(node) is not None:
                yield name, node, statement


def find_comments(source):
    """Return the comments in a script: {line number: text}, and a list of (line number, heading)."""
    comments = {}
    headings = []
    for token in tokenize.tokenize(io.BytesIO(source).readline):
        if token.type == tokenize.COMMENT:
            line = token.start[0]
            comments[line] = token.string.lstrip("#").strip()
            heading = re.fullmatch(r"#+\s*[-=*#~]{2,}\s*(\w.*?)[\s\-=*#~]*", token.string)
            if heading and token.line.lstrip().startswith("#"):
                headings.append((line, heading[1]))
    return comments, headings


def find_parameters(source):
    """Find the adjustable values in a script, without running it.

    Raises SyntaxError or ValueError if the script has a mistake in it.
    """
    tree = ast.parse(source)
    comments, headings = find_comments(source)
    # Whole numbers are often sizes, as in "length = 60", so they can be adjusted to 60.5
    # unless something says that they are used for counting.
    counters = {node.id for call in ast.walk(tree)
                if isinstance(call, ast.Call) and isinstance(call.func, ast.Name) and call.func.id == "range"
                for node in ast.walk(call) if isinstance(node, ast.Name)}
    counting_words = {"count", "num", "number", "copies", "teeth", "sides", "rows", "columns"}
    parameters = []
    for name, node, statement in find_literals(tree):
        value = literal_value(node)
        annotation = getattr(statement, "annotation", None)
        annotation = annotation.id if isinstance(annotation, ast.Name) else None
        if isinstance(value, bool):
            kind = "SWITCH"
        elif isinstance(value, str):
            kind = "TEXT"
        elif isinstance(value, int) and annotation != "float" and (
                annotation == "int" or name in counters or counting_words & set(name.lower().split("_"))):
            kind = "COUNT"
        else:
            kind = "NUMBER"
        if kind != "TEXT" and abs(value) > 1e9:
            continue  # (too big for Blender's controls)
        section = next((text for line, text in reversed(headings) if line < node.lineno), "")
        parameters.append(Parameter(name, kind, repr(value), section, comments.get(node.end_lineno, "")))
    return parameters


class ReplaceNodes(ast.NodeTransformer):
    def __init__(self, replacements):
        self.replacements = replacements  # id of a node -> its new value

    def visit(self, node):
        if id(node) in self.replacements:
            return ast.copy_location(ast.Constant(self.replacements[id(node)]), node)
        return self.generic_visit(node)


def adjust_values(tree, values):
    """Change the values in a parsed script. See execute_script()."""
    replacements = {}
    for name, node, _ in find_literals(tree):
        if name in values:
            default, value = values[name]
            if repr(literal_value(node)) == default:  # (otherwise the script has just been edited)
                replacements[id(node)] = ast.literal_eval(value)
    ReplaceNodes(replacements).visit(tree)


def write_values(source, values):
    """Return a script's source with some of its values changed, leaving everything else as it was.

    source is the contents of the file. values has the same form as in execute_script().
    Raises SyntaxError or ValueError if this can't be done.
    """
    encoding, _ = tokenize.detect_encoding(io.BytesIO(source).readline)
    text = source.decode(encoding)
    lines = text.encode("utf8").splitlines(keepends=True)  # (ast counts columns in UTF-8 bytes)
    changes = []
    for name, node, _ in find_literals(ast.parse(text)):
        if name in values and repr(literal_value(node)) == values[name][0]:
            changes.append((node, values[name][1]))
    if len(changes) != len(values):
        raise ValueError("The script has changed")
    for node, value in sorted(changes, key=lambda change: (change[0].lineno, change[0].col_offset), reverse=True):
        first, last = node.lineno - 1, node.end_lineno - 1
        before, after = lines[first][:node.col_offset], lines[last][node.end_col_offset:]
        old_length = node.end_col_offset - node.col_offset
        if value.startswith("'") and '"' not in value and "\\" not in value:
            value = f'"{value[1:-1]}"'  # (more usual than the single quotes that repr() gives)
        value = value.encode("utf8")
        if first == last and (gap := re.match(rb" {2,}(?=#)", after)):  # keep comments lined up
            after = b" " * max(2, len(gap[0]) + old_length - len(value)) + after[gap.end():]
        lines[first:last + 1] = [before + value + after]
    text = b"".join(lines).decode("utf8")
    new_values = {name: repr(literal_value(node)) for name, node, _ in find_literals(ast.parse(text))}
    if any(new_values.get(name) != value for name, (_, value) in values.items()):
        raise ValueError("The values could not be written")
    return text.encode(encoding)


def execute_script(path, local_stamps, values={}):
    """Run a script and return its global variables.

    The stamps of any modules it imports from its own folder are added to local_stamps.

    values has the parameters to adjust: {name: (value in the script, value to use)}, as Python code.
    The script's file isn't changed.
    """
    folder = os.path.dirname(path)
    linecache.checkcache()
    with open(path, "rb") as f:
        tree = ast.parse(f.read(), path)
    adjust_values(tree, values)
    code = compile(tree, path, "exec")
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


# ---- The rest is only used in the background processes. ----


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


def run_job(path, values):
    """Run a script, returning a dictionary that describes what happened."""
    local_stamps = {}
    try:
        parts = [mesh_from_part(part) for part in find_parts(execute_script(path, local_stamps, values))]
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
        write_message(to_blender, ("result", run_job(*jobs.get())))
        sys.stderr.flush()


if __name__ == "__main__":
    main()
