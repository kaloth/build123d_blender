# Open this with the build123d panel in the 3D viewport's sidebar (press N), then edit and save it.
from build123d import *

length = 90
width = 40
thickness = 5
hole_radius = 2.2
inset = 6

wall = 2            # thickness of the walls
wall_height = 15    # height of the walls above the plate
cable = 7           # diameter of the cable slot
board_x, board_y = 50, 18  # spacing of the circuit board's mounting holes

plate = Box(length, width, thickness)
plate = fillet(plate.edges().filter_by(Axis.Z), 5)
plate -= GridLocations(length - 2 * inset, width - 2 * inset, 2, 2) * Cylinder(hole_radius, thickness)

_top = Plane.XY.offset(thickness / 2)

# walls around the edge
_outline = RectangleRounded(length, width, 5) - RectangleRounded(length - 2 * wall, width - 2 * wall, 5 - wall)
tray = plate + extrude(_top * _outline, wall_height)

# posts for a circuit board, with pilot holes for M3 screws
_post = Circle(3) - Circle(1.25)
tray += _top * GridLocations(board_x, board_y, 2, 2) * extrude(_post, 5)

# a round-bottomed slot for a cable, open at the top
_slot_z = thickness / 2 + 6
_slot = Pos(length / 2, 0, _slot_z) * Rot(0, 90, 0) * Cylinder(cable / 2, 10)
_slot += Pos(length / 2, 0, _slot_z + wall_height / 2) * Box(10, cable, wall_height)
tray -= _slot

tray.label = "plate"
tray.color = (0.1, 0.5, 1)
