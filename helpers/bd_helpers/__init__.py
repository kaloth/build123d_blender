"""Small helpers for build123d scripts. Sizes are in mm and angles in degrees.

    from build123d import *
    from bd_helpers import finish, soften, turned

They work in any Python that has build123d, so this package must never import bpy.
They are for algebra mode: call them outside any "with BuildPart()" block.
"""
# SPDX-License-Identifier: MIT

from copy import copy
from math import cos, radians, sin

from build123d import (Axis, Color, Face, GeomType, Location, Plane, Polyline, Pos, Rot, Shell, Solid,
                       Vector, extrude, fillet, make_face, revolve)

__all__ = ["diamonds", "finish", "missing_area", "side_profile", "soften", "turned", "turned_with_pattern"]
__version__ = "0.1.0"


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
