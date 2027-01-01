"""What the cutter actually removes: no cuts outside a feature, nothing left inside it, and no
straight plunges into stock. Each test sweeps the tool along the generated moves."""
import contextlib
import io
import math
import re
import unittest

from shapely.geometry import LineString, Point, Polygon, box
from shapely.ops import unary_union

from frc_cam_postprocessor import FRCPostProcessor
from team_config import TeamConfig

TOOL = 6 / 25.4
STOCK = 0.25


def _pp(material='plywood', controller=None):
    data = {'machine': {'controller': controller}} if controller else {}
    pp = FRCPostProcessor(material_thickness=STOCK, tool_diameter=TOOL, config=TeamConfig.from_dict(data))
    with contextlib.redirect_stdout(io.StringIO()):
        pp.apply_material_preset(material)
    return pp


def _moves(gcode):
    x, y, z = 0.0, 0.0, 9.0
    for line in gcode:
        code = re.sub(r'[;(].*', '', line)
        motion = re.match(r'G([0123])\b', code)
        if not motion:
            continue
        w = {k: float(v) for k, v in re.findall(r'([XYZIJ])(-?[\d.]+)', code)}
        end = (w.get('X', x), w.get('Y', y), w.get('Z', z))
        if motion.group(1) in '23':     # the generator only emits full circles
            path = Point(x + w['I'], y + w['J']).buffer(math.hypot(w['I'], w['J']), 64).exterior
        elif end[:2] != (x, y):
            path = LineString([(x, y), end[:2]])
        else:
            path = Point(x, y)
        yield path, (x, y, z), end
        x, y, z = end


def _swept(gcode):
    """(area cut at any depth, area cut all the way through)"""
    any_depth, through = [], []
    for path, start, end in _moves(gcode):
        if min(start[2], end[2]) < STOCK:
            any_depth.append(path.buffer(TOOL / 2, 32))
            if max(start[2], end[2]) <= 0:
                through.append(any_depth[-1])
    return unary_union(any_depth), unary_union(through)


def _slot(width, length=2.0):
    return LineString([(0, 0), (length - width, 0)]).buffer(width / 2, 16)


class TestToolpathCoverage(unittest.TestCase):
    def _check(self, gcode, shape):
        any_depth, through = _swept(gcode)
        self.assertTrue(any_depth.difference(shape.buffer(0.001)).is_empty, 'cuts outside the feature')
        reachable = shape.buffer(-TOOL / 2).buffer(TOOL / 2 - 0.001, 32)
        self.assertLess(reachable.difference(through).area, 2e-4, 'leaves material in the feature')

    def test_pockets_are_cleared_without_cutting_the_walls(self):
        shapes = {f'slot {w}': _slot(w) for w in (0.25, 0.3, 0.4, 0.5, 0.54, 0.84, 1.14)}
        shapes['square 0.3'] = box(0, 0, 0.3, 0.3)
        for leg in (0.3, 0.52):
            shapes[f'L {leg}'] = Polygon([(0, 0), (2, 0), (2, leg), (leg, leg), (leg, 2), (0, 2)])
        for material in ('plywood', 'aluminum'):
            for name, shape in shapes.items():
                with self.subTest(material=material, shape=name):
                    points = list(shape.exterior.coords)[:-1]
                    self._check(_pp(material)._generate_pocket_gcode(points), shape)
                    self._check(_pp(material)._generate_pocket_gcode_from_polygon(shape), shape)

    def test_pockets_around_islands(self):
        outer = box(0, 0, 4, 4)
        islands = {
            'round': Point(2, 2).buffer(1),
            'off center': box(0.5, 0.5, 2, 2),
            'narrow groove': box(0.25, 0.25, 3.75, 3.75),
        }
        for material in ('plywood', 'aluminum'):
            for name, island in islands.items():
                with self.subTest(material=material, island=name):
                    shape = Polygon(outer.exterior.coords, [island.exterior.coords])
                    self._check(_pp(material)._generate_pocket_gcode_from_polygon(shape), shape)

    def test_holes_leave_no_post_in_the_middle(self):
        for diameter in (0.3, 0.54, 0.75, 1.125):
            with self.subTest(diameter=diameter):
                self._check(_pp()._generate_hole_gcode(0, 0, diameter),
                            Point(0, 0).buffer(diameter / 2, 128))

    def test_outside_cut_never_plunges_or_touches_the_part(self):
        for material in ('plywood', 'aluminum'):
            for size in (0.25, 0.4, 1, 3):      # the small ones are shorter than one ramp
                with self.subTest(material=material, size=size):
                    part = box(0, 0, size, size)
                    with contextlib.redirect_stdout(io.StringIO()):
                        gcode = _pp(material)._generate_perimeter_gcode(
                            list(part.exterior.coords)[:-1], defer_tab_removal=True)
                    any_depth, _ = _swept(gcode)
                    self.assertTrue(any_depth.intersection(part.buffer(-0.001)).is_empty,
                                    'cuts into the part')
                    floor = STOCK               # a pass may descend in the kerf to its ramp start
                    for path, start, end in _moves(gcode):
                        if path.geom_type == 'Point' and end[2] < start[2]:
                            self.assertGreater(end[2], floor, 'straight plunge into stock')
                        elif path.geom_type != 'Point':
                            floor = min(floor, start[2], end[2])


class TestPathBlending(unittest.TestCase):
    def _header(self, controller):
        return _pp(controller=controller)._generate_gcode_header(is_job=True, job_part_count=1)

    def test_pathpilot_gets_a_tolerance_after_inches(self):
        codes = [line.split(';')[0].strip() for line in self._header('PathPilot')]
        self.assertEqual(codes[codes.index('G20') + 1], 'G64 P0.005')

    def test_other_controllers_do_not(self):
        for controller in ('Mach4', 'GRBL'):
            self.assertFalse([line for line in self._header(controller) if line.startswith('G64')])


if __name__ == '__main__':
    unittest.main()
