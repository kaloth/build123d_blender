"""Run with: python -m unittest discover helpers/tests"""
import io
import subprocess
import sys
import unittest
from contextlib import redirect_stdout
from math import cos, pi, sin
from unittest import mock

import build123d
from build123d import Axis, Box, Color, Location, Pos, Rectangle

import bd_helpers
from bd_helpers import (cut, diamonds, finish, join, missing_area, rod, side_profile, soften, turned,
                        turned_with_pattern)


class Shapes(unittest.TestCase):
    def test_turned(self):
        tube = turned([(8, 0), (10, 0), (10, 5), (10, 5), (8, 5)])
        self.assertAlmostEqual(tube.volume, pi * 36 * 5, places=3)
        part = turned([(8, 0), (10, 0), (10, 5), (8, 5)], 90)
        self.assertAlmostEqual(part.volume, pi * 9 * 5, places=3)
        box = part.bounding_box()
        self.assertAlmostEqual(box.min.Y, -box.max.Y, places=3)

    def test_pattern(self):
        outline = [(8, 0), (12, 0), (12, 5), (11, 6), (11, 34), (12, 35), (12, 40), (8, 40)]
        for count in (3, 7, 16):
            plain = turned(outline)
            pieces = [Pos(11.2, 0, 20) * Box(2, 3, 4)]
            bumpy = turned_with_pattern(outline, pieces, count)
            self.assertTrue(bumpy.is_valid)
            self.assertGreater(bumpy.volume, plain.volume)
            whole = plain.fuse(*[build123d.Rot(0, 0, 360 / count * i) * pieces[0] for i in range(count)])
            self.assertAlmostEqual(bumpy.volume, whole.volume, places=1)
            self.assertLess(missing_area(bumpy), 0.1)
        with self.assertRaises(ValueError):
            turned_with_pattern(outline, pieces, 2)

    def test_diamonds(self):
        outline = [(8, 0), (12, 0), (12, 5), (11, 6), (11, 34), (12, 35), (12, 40), (8, 40)]
        grip = finish(turned_with_pattern(outline, diamonds(11, 12, 6.4, 33.6, 12, 4, 2), 12), "grip")
        self.assertGreater(grip.volume, turned(outline).volume)
        self.assertLess(missing_area(grip), 0.1)

    def test_side_profile(self):
        for ends in ((-2, 7), (7, -2)):
            box = side_profile([(0, 0), (4, 0), (4, 3), (0, 3)], *ends).bounding_box()
            for found, expected in zip((*box.min, *box.max), (0, -2, 0, 4, 7, 3)):
                self.assertAlmostEqual(found, expected, places=4)


class Joining(unittest.TestCase):
    def setUp(self):
        self.box = Box(10, 10, 10)
        self.output = io.StringIO()
        redirect = redirect_stdout(self.output)
        redirect.__enter__()
        self.addCleanup(redirect.__exit__, None, None, None)

    def test_rod(self):
        part = rod((1, 2, 3), (4, 6, 3), 2)
        self.assertAlmostEqual(part.volume, pi * 5, places=4)
        for found, expected in zip(part.center(), (2.5, 4, 3)):
            self.assertAlmostEqual(found, expected, places=4)
        self.assertAlmostEqual(rod((0, 0, 5), (0, 0, 1), 2).bounding_box().min.Z, 1, places=4)
        with self.assertRaises(ValueError):
            rod((1, 2, 3), (1, 2, 3), 2)

    def test_join(self):
        part = join(self.box, Pos(8, 0, 0) * Box(10, 4, 4), Pos(0, 0, 7.5) * Box(4, 4, 5))  # (the last just touches)
        self.assertAlmostEqual(part.volume, 1000 + 8 * 16 + 80, places=3)
        self.assertAlmostEqual(join(self.box, Box(1, 1, 1)).volume, 1000, places=3)
        self.assertEqual(self.output.getvalue(), "")
        with self.assertRaisesRegex(ValueError, "join handle: .*touch"):
            join(self.box, Pos(20, 0, 0) * Box(1, 1, 1), name="handle")

    def test_cut(self):
        part = cut(self.box, rod((0, 0, -9), (0, 0, 9), 2), rod((3, -9, 0), (3, 9, 0), 2))
        self.assertAlmostEqual(part.volume, 1000 - 20 * pi, places=3)
        self.assertEqual(len(cut(self.box, Box(1, 20, 20)).solids()), 2)
        self.assertEqual(self.output.getvalue(), "")
        self.assertAlmostEqual(cut(self.box, Pos(20, 0, 0) * Box(1, 1, 1), name="slot").volume, 1000, places=3)
        self.assertIn("slot: nothing to cut", self.output.getvalue())
        with self.assertRaisesRegex(ValueError, "nothing left"):
            cut(self.box, Box(20, 20, 20))

    def test_curved(self):
        def disc(radius, height):  # (one of the ways of measuring volume is 10% out on these)
            turns = [2 * pi * i / 24 for i in range(24)]
            points = [(radius * (1 + 0.1 * cos(3 * a)) * cos(a), radius * (1 + 0.1 * cos(3 * a)) * sin(a)) for a in turns]
            return build123d.extrude(build123d.make_face(build123d.Spline(*points, periodic=True)), height)

        big, small = disc(20, 5), Pos(22, 0, 2) * disc(10, 5)
        joined, rest = join(big, small), cut(big, small)
        self.assertAlmostEqual(joined.volume - small.volume, rest.volume, delta=1)
        self.assertEqual(self.output.getvalue(), "")

    def test_wrong_results(self):
        other = Pos(5, 0, 0) * Box(4, 4, 4)
        for function, name, size in ((join, "_add", 1032), (cut, "_subtract", 968)):
            real, wrong = getattr(bd_helpers, name), []

            def sometimes_wrong(part, piece):
                wrong.append(piece)
                return part if len(wrong) < 3 else real(part, piece)  # (the first two silently do nothing)

            with mock.patch.object(bd_helpers, name, sometimes_wrong):
                self.assertAlmostEqual(function(self.box, other, name="tab").volume, size, delta=0.5)
            self.assertIn("tab: moved by 0.0", self.output.getvalue())
            with mock.patch.object(bd_helpers, name, lambda part, piece: part):
                with self.assertRaisesRegex(ValueError, "Could not .* tab. Try"):
                    function(self.box, other, name="tab")


class Finishing(unittest.TestCase):
    def test_soften(self):
        output = io.StringIO()
        with redirect_stdout(output):
            fits = soften(Box(10, 10, 10).edges().filter_by(Axis.Z), 2)
        self.assertEqual(output.getvalue(), "")
        self.assertAlmostEqual(fits.volume, 1000 - (16 - 4 * pi) * 10, places=3)
        with redirect_stdout(output):
            smaller = soften(Box(10, 10, 10).edges().filter_by(Axis.Z), 6, "box corners")
        self.assertTrue(smaller.is_valid)
        self.assertIn("box corners: 6 mm rounding won't fit, used ", output.getvalue())
        self.assertLess(soften(Rectangle(10, 10).vertices(), 2).area, 100)

    def test_soften_errors(self):
        with self.assertRaisesRegex(ValueError, "nothing was selected"):
            soften([], 1)
        with self.assertRaisesRegex(ValueError, "Could not round"):
            soften(Box(1, 1, 1).edges(), 100)

    def test_finish(self):
        box = Box(2, 2, 2).solid()
        box.label = "mine"
        part = finish(box, "lid", (1, 0.5, 0), (10, 20, 30))
        self.assertEqual((part.label, box.label), ("lid", "mine"))
        self.assertEqual(tuple(part.center()), (10, 20, 30))
        self.assertAlmostEqual(tuple(part.color)[1], 0.5, places=5)
        self.assertEqual(tuple(box.center()), (0, 0, 0))
        for color in ("red", Color("red"), (1, 0, 0)):
            self.assertEqual(tuple(finish(box, "lid", color).color), tuple(Color("red")))
        plain = finish(box, "lid", position=Location((1, 0, 0), (0, 0, 90)))
        self.assertIsNone(plain.color)
        self.assertAlmostEqual(plain.center().X, 1)
        with self.assertRaisesRegex(ValueError, "one solid"):
            finish(Box(1, 1, 1) + Pos(5, 0, 0) * Box(1, 1, 1), "two boxes")

    def test_missing_area(self):
        self.assertLess(missing_area(Box(2, 3, 4)), 1e-6)
        open_box = build123d.Shell(Box(2, 3, 4).faces().sort_by(Axis.Z)[:-1])
        self.assertAlmostEqual(missing_area(open_box), 6, places=4)


class Package(unittest.TestCase):
    def test_no_name_clashes(self):
        self.assertFalse(set(bd_helpers.__all__) & set(build123d.__all__))

    def test_does_not_need_blender(self):
        code = "import sys, bd_helpers; sys.exit('bpy' in sys.modules)"
        subprocess.run([sys.executable, "-c", code], check=True)


if __name__ == "__main__":
    unittest.main()
