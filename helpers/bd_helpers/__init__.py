"""Small helpers for build123d scripts. Sizes are in mm and angles in degrees.

    from build123d import *
    from bd_helpers import finish, soften, turned

They work in any Python that has build123d, so this package must never import bpy.
They are for algebra mode: call them outside any "with BuildPart()" block.
"""
# SPDX-License-Identifier: MIT

from copy import copy
from importlib import import_module
from math import cos, radians, sin

from build123d import (Align, Axis, Color, Cylinder, Face, GeomType, Location, Plane, Polyline, Pos, Rot, Shell,
                       Solid, Vector, extrude, fillet, make_face, revolve)

__all__ = ["cut", "diamonds", "finish", "join", "missing_area", "rod", "side_profile", "soften", "turned",
           "turned_with_pattern"]
__version__ = "0.2.0"


# ---- Building ---------------------------------------------------------------
def turned(points, angle=360.0):
    """Solid made by turning an outline of (radius, z) points round the z axis, evenly about the x axis."""
    points = [p for i, p in enumerate(points) if p != points[i - 1]]  # (a size of 0 repeats a point)
    outline = Polyline(*[(r, 0, z) for r, z in points], close=True)
    return Rot(0, 0, -angle / 2) * revolve(make_face(outline), Axis.Z, angle)


def turned_with_pattern(outline, pieces, count):
    """Like turned(outline), with raised pieces repeated count times round it (at least 3).

    pieces are the solids for one repeat, near the x axis. They must sink into the turned shape a
    little, and must not reach further than one repeat to either side.

    Only a slice one repeat wide is modelled, then copies of it are joined to go all the way round.
    That is faster than adding every piece to the whole shape, and meshes more reliably.
    """
    if count < 3:
        raise ValueError("turned_with_pattern() needs a count of at least 3.")
    step = 360 / count
    around = [Rot(0, 0, step * i) * piece for piece in pieces for i in range(-1, 2)]
    # (the slice is cut a little off centre, away from the pieces' corners)
    edges = [Vector(1, 0, 0).rotate(Axis.Z, step * (side + 0.17)) for side in (-0.5, 0.5)]
    far = 3 * max(r for r, z in outline)
    low, high = min(z for r, z in outline) - 5, max(z for r, z in outline) + 5
    wedge = extrude(make_face(Polyline((0, 0), *[tuple(edge * far)[:2] for edge in edges], close=True)), high - low)
    slice_ = turned(outline, 2.5 * step).fuse(*around) & (Pos(0, 0, low) * wedge)
    cuts = [edge.cross(Vector(0, 0, 1)) for edge in edges]
    faces = [face for face in slice_.faces()
             if face.geom_type != GeomType.PLANE
             or all(abs(face.center().dot(cut)) > 0.001 for cut in cuts)]
    copies = [Rot(0, 0, step * i) * face for i in range(count) for face in faces]
    return Solid(Shell(Face.sew_faces(copies)[0]))


def diamonds(root, outside, start, end, around, rows, groove_width, groove_flat=0.4):
    """Raised diamonds for turned_with_pattern(), with V-shaped grooves between them.

    root and outside are the radii at the bottom and top of the grooves, and the pattern runs from
    start to end along z. around and rows are how many diamonds there are each way: give the same
    around to turned_with_pattern() as its count. groove_width is measured across the top of a
    groove and groove_flat across the bottom. The part they stand on should have the radius root there.
    """
    step, depth = 360 / around, outside - root
    height = (end - start) / rows
    space = turned([(root - 0.3, start), (root, start), (outside, start + depth),
                    (outside, end - depth), (root, end), (root - 0.3, end)], 4 * step)
    whole = _diamond(root, outside, height, around, groove_width, groove_flat)
    return [Rot(0, 0, step * (row % 2) / 2)     # (every second row sits half a diamond further round)
            * ((Pos(0, 0, start + height * row / 2) * whole) & space).solid() for row in range(2 * rows + 1)]


def _diamond(root, outside, height, around, groove_width, groove_flat):
    """One diamond, pointing along x, with sloping sides and flat ends; it still needs trimming to the
    curve. The sides are flat, which is very close to a true spiral over such a short length."""
    half = radians(180 / around)
    lean = (groove_width - groove_flat) / 2 / (outside - root)
    # The side towards +y and +z runs from the corner at (half, 0) to the one at (0, height / 2).
    # Points on it are where normal * point = reach.
    out = Vector(cos(half / 2), sin(half / 2), 0)
    along = Vector(root * (1 - cos(half)), -root * sin(half), height / 2).normalized()
    across = out.cross(along).normalized()
    across = across if across.Y > 0 else -across
    normal = across + out * lean
    reach = normal.dot(out * root + Vector(0, 0, height / 4)) - groove_flat / 2

    def corners(x):
        room = reach - normal.X * x
        y, z = room / normal.Y, room / normal.Z
        return [(x, y, 0), (x, 0, z), (x, -y, 0), (x, 0, -z)]

    a, b = corners(root * cos(half) - 0.6), corners(outside + 1)
    faces = [a, b] + [[a[i], a[i - 1], b[i - 1], b[i]] for i in range(4)]
    return Solid(Shell([make_face(Polyline(*f, close=True)).face() for f in faces]))


def side_profile(points, y0, y1):
    """Straight-sided block, drawn as (x, z) points and run from y0 to y1."""
    low, high = sorted((y0, y1))
    face = make_face(Polyline(*points, close=True).edges())
    return Pos(0, high, 0) * extrude(Plane.XZ * face, high - low)


def rod(start, end, diameter):
    """Cylinder from one (x, y, z) point to another, such as a screw hole to cut()."""
    start, end = Vector(start), Vector(end)
    if (end - start).length < 1e-6:
        raise ValueError("rod() needs two different points.")
    return Plane(start, z_dir=end - start) * Cylinder(
        diameter / 2, (end - start).length, align=(Align.CENTER, Align.CENTER, Align.MIN))


# ---- Joining and cutting ----------------------------------------------------
def join(part, *others, name="a piece"):
    """Add other solids to a part, like part + other, but check that the result is right.

    Joining sometimes gives a wrong shape without an error, such as when faces almost line up. If so
    this tries again with the other solid moved by up to 0.04 mm, and says so.

    name is what to call the other solids in messages. Raises ValueError if they can't be joined, or if
    they don't end up as one solid because they don't touch.
    """
    for other in others:
        part = _checked(part, other, _add, name)
    return part


def cut(part, *others, name="a piece"):
    """Cut other solids from a part, like part - other, with the same checks as join().

    Prints a message if one of them misses the part. Raises ValueError if it can't be cut, or if
    nothing would be left.
    """
    for other in others:
        part = _checked(part, other, _subtract, name)
    return part


def _add(part, other):
    return part + other


def _subtract(part, other):
    return part - other


def _solids(shape):
    """Solids in the result of a boolean operation, which can be None or a list."""
    return [] if shape is None else list(shape.solids())


def _volume(shape):
    return sum(solid.volume for solid in _solids(shape))


def _adaptive_volume(shape):
    """Volume from the CAD kernel's other method, which keeps going until it thinks it is close enough."""
    total = 0.0
    for solid in _solids(shape):
        kernel = type(solid.wrapped).__module__.partition(".")[0]  # (its name depends on build123d's version)
        properties = import_module(f"{kernel}.GProp").GProp_GProps()
        import_module(f"{kernel}.BRepGProp").BRepGProp.VolumeProperties_s(solid.wrapped, properties, 1e-5)
        total += properties.Mass()
    return total


def _mesh_volume(shape):
    """Volume of a fine mesh of the shape. This is the slowest."""
    total = 0.0
    for solid in _solids(shape):
        points, triangles = solid.tessellate(0.01, 0.1)
        total += sum(points[a].dot(points[b].cross(points[c])) for a, b, c in triangles) / 6
    return total


def _adds_up(part, other, overlap, result, adding):
    """Whether the volume of part + other, or part - other, is what it should be.

    Each way of measuring a volume is noticeably wrong for some curved shapes, but not for the same
    ones. So the result is good if it adds up with any of them. Volumes are never exact, so a change
    of less than about 0.002% of the part can't be checked.
    """
    for measure in (_volume, _adaptive_volume, _mesh_volume):
        before, common = measure(part), measure(overlap)
        change = measure(other) - common if adding else -common
        if abs(measure(result) - before - change) <= 0.05 * abs(change) + 2e-5 * before:
            return True
    return False


def _checked(part, other, operation, name):
    adding = operation is _add
    if _volume(part) <= 0 or _volume(other) <= 0:
        raise ValueError(f"Could not {'join' if adding else 'cut'} {name}: both shapes have to be solid.")
    error, apart, nothing_left = None, False, False
    for nudge in (0, 0.004, -0.006, 0.01, -0.015, 0.025):
        moved = Pos(nudge, nudge * 0.7, -nudge * 0.9) * other if nudge else other
        try:
            # The overlap is worked out separately, so a mistake in either doesn't add up.
            overlap, result = part & moved, operation(part, moved)
            if not adding and not _solids(result):
                nothing_left = True
                continue
            if not result.is_valid or not _adds_up(part, moved, overlap, result, adding):
                continue
            if not adding and not _solids(overlap):
                print(f"{name}: nothing to cut, it misses the part")
                return part
            if adding and len(_solids(result)) != 1:
                apart = True
                continue
        except Exception as problem:
            error = problem
            continue
        if nudge:
            print(f"{name}: moved by {Vector(nudge, nudge * 0.7, nudge * 0.9).length:.3f} mm to "
                  f"{'join' if adding else 'cut'} cleanly")
        return result
    if apart:
        raise ValueError(f"Could not join {name}: the result isn't one solid piece. Does it touch the part?")
    if nothing_left:
        raise ValueError(f"Could not cut {name}: there would be nothing left.")
    raise ValueError(f"Could not {'join' if adding else 'cut'} {name}. Try nudging the last size you changed "
                     "by 0.1, or change it back.") from error


# ---- Finishing --------------------------------------------------------------
def soften(edges, radius, name="edges"):
    """Round edges, or the corners of a flat shape. If the radius won't fit, use a smaller one and say so.

    name is what to call them in that message. Raises ValueError if even a fifth of the radius won't fit.
    """
    edges = list(edges)
    if not edges:
        raise ValueError(f"Could not round {name}: nothing was selected.")
    error = None
    for scale in (1, 0.98, 0.95, 0.9, 0.85, 0.8, 0.7, 0.6, 0.5, 0.35, 0.2):
        try:
            result = fillet(edges, radius * scale)
        except Exception as problem:
            error = problem
            continue
        if result.is_valid:
            if scale < 1:
                print(f"{name}: {radius:g} mm rounding won't fit, used {radius * scale:.3g} mm")
            return result
    raise ValueError(f"Could not round {name}. Try nudging the last size you changed by 0.1, "
                     "or change it back.") from error


def finish(shape, label, color=None, position=None):
    """Check that a part is one good solid, then return it with its name, colour and position set.

    color is a build123d Color, a colour name, or numbers from 0 to 1: (red, green, blue).
    position moves the part, by (x, y, z) or a build123d Location. Use it when a part is modelled round
    a convenient origin but belongs somewhere else. Leave it out to keep the part where it is.

    Raises ValueError if the part isn't one valid solid, and prints a warning if its mesh has a hole.
    """
    solids = shape.solids()
    if len(solids) != 1 or not solids[0].is_valid:
        raise ValueError(f"{label} didn't come out as one solid piece. Try nudging the last size you "
                         "changed by 0.1, or change it back.")
    part = copy(solids[0])  # (so that the shape we were given keeps its own label and colour)
    if missing_area(part) > 0.1:
        print(f"Warning: the 3D view of {label} has a hole in it. Try nudging the last size you changed by 0.1.")
    if position is not None:
        part = (position if isinstance(position, Location) else Pos(*position)) * part
    part.label = label
    if color is not None:
        part.color = color if isinstance(color, Color) else Color(color) if isinstance(color, str) else Color(*color)
    return part


def missing_area(shape, tolerance=0.1, angular_tolerance=0.1):
    """Size of any hole in a solid's mesh, in square mm. It should be very close to 0.

    The tolerances are for the mesh. The defaults are the ones that the Blender add-on uses.
    Each triangle counts as an arrow, as long as its area; on a closed surface they cancel out.
    (So do two equal holes that face opposite ways: this is a quick check, not proof.)
    """
    points, triangles = shape.tessellate(tolerance, angular_tolerance)
    total = Vector(0, 0, 0)
    for a, b, c in triangles:
        total += (points[b] - points[a]).cross(points[c] - points[a]) / 2
    return total.length
