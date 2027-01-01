"""After a tool change or a pause: Z fully up, then XY, then Z down over the cut.

The spindle can be over the tool setter, the tool rack or the park spot at those points, so
lowering Z before XY has moved can crash into them, and moving XY before Z is up can drag
the tool through a clamp. This walks whole programs rather than checking for one line, so a
new program type or pause that gets the order wrong fails here."""

import io
import os
import re
import tempfile
import unittest
from unittest import mock

from frc_cam_postprocessor import FRCPostProcessor, assemble_job_gcode
from team_config import TeamConfig
from tests.test_length_of_cut import _square_dxf_bytes
from tests.test_tool_library import LIBRARY, _code_lines

PARK = {'x': 1.5, 'y': 20.0, 'z': -0.25}

SWITCHES = {}  # job switches for every program below; patched by tests


def _cfg(park=None):
    config = TeamConfig({'version': 2, 'default_machine': 'm', 'machines': {'m': {
        'name': 'M', 'tools': LIBRARY,
        'machine': {'park_position': park} if park else {},
        'machining': {'fixturing': {'pause_before_perimeter': True},
                      # Low enough that the big hole is contoured, which adds its own pause.
                      'pockets': {'contour_threshold': 20}},
    }}})
    return config.with_job_switches(SWITCHES)


def _pp(park=None, tool=1, layers=None, thickness=0.25, material='plywood', holes=((2, 2, 1.2),)):
    pp = FRCPostProcessor(thickness, 0.25, config=_cfg(park))
    pp.apply_material_preset(material)
    pp.tool_number = tool
    if layers:
        data = _square_dxf_bytes(4.0, layers)
    else:
        import ezdxf
        doc = ezdxf.new()
        doc.modelspace().add_lwpolyline([(0, 0), (4, 0), (4, 4), (0, 4)], close=True)
        for x, y, d in holes:
            doc.modelspace().add_circle((x, y), d / 2)
        text = io.StringIO()
        doc.write(text)
        data = text.getvalue().encode()
    with tempfile.NamedTemporaryFile(suffix='.dxf', delete=False) as f:
        f.write(data)
    try:
        pp.load_dxf(f.name)
    finally:
        os.remove(f.name)
    pp.transform_coordinates('bottom-left', 0)
    if not layers:
        pp.identify_perimeter_and_pockets()
        pp.classify_holes()
    return pp


def _job(park):
    pp = _pp(park)
    parts = [dict(name=n, **pp.generate_part_phases()) for n in 'ab']
    return assemble_job_gcode(parts, pp, '2026-12-31 12:00', 'job')


def _tube(park, two_face=False, **kw):
    options = dict(square_end=False, cut_to_length=False, tube_width=4.0, tube_length=5.0)
    options.update(kw)
    make = lambda: _pp(park, thickness=0.125, material='aluminum')
    return make().generate_tube_pattern_gcode(
        1.0, second_face_pp=make() if two_face else None, **options)


# name -> (generator taking a park position, pauses expected)
PROGRAMS = {
    'plate': (lambda park: _pp(park).generate_gcode('p', '2026-12-31 12:00'), 2),
    '2.5D': (lambda park: _pp(park, layers=['Z_0p000', 'Z_-0p125'])
             .generate_gcode('p', '2026-12-31 12:00'), 1),
    'multi-part job': (_job, 1),
    'tube facing': (lambda park: _pp(park, thickness=0.125, material='aluminum')
                    .generate_tube_facing_gcode('1x1'), 1),
    'tube pattern': (_tube, 1),
    'tube pattern, two faces': (lambda park: _tube(park, two_face=True), 1),
    'tube pattern, squared and cut': (
        lambda park: _tube(park, square_end=True, cut_to_length=True), 1),
}


def _starts(lines):
    """Index just after the tool change and after each pause."""
    return [i + 1 for i, l in enumerate(lines) if l == 'M0' or l.endswith(' M6')]


class TestZBeforeXY(unittest.TestCase):

    def _check(self, gcode, raise_line, pauses):
        lines = _code_lines(gcode)
        starts = _starts(lines)
        self.assertEqual(len(starts), 1 + pauses)
        for start in starts:
            moves = [l for l in lines[start:] if any(a in l for a in 'XYZ')]
            spindle = next(i for i, l in enumerate(lines) if i >= start and l.endswith('M3'))
            self.assertIn(raise_line, lines[start:spindle])  # clear before it spins up
            self.assertEqual(moves[0], raise_line)
            before_z = []
            for move in moves[1:]:
                if 'Z' in move:
                    break
                before_z.append(move)
            self.assertTrue(before_z, f'Z moves before XY: {moves[:3]}')
            self.assertIn('X', before_z[-1])
            self.assertIn('Y', before_z[-1])
            self.assertRegex(move, r'^G0 Z')  # rapid down, not a slow feed from full height

    def test_every_program_with_a_tool_library(self):
        for name, (generate, pauses) in PROGRAMS.items():
            with self.subTest(name):
                result = generate(None)
                self.assertTrue(result.success, result.errors)
                self._check(result.gcode, 'G53 G0 Z0.0000', pauses)

    def test_every_program_with_parking_on(self):
        """Leaving the park spot must not lower Z there. The park Z is the safe one to use."""
        for name, (generate, pauses) in PROGRAMS.items():
            with self.subTest(name):
                result = generate(PARK)
                self.assertTrue(result.success, result.errors)
                self._check(result.gcode, 'G53 G0 Z-0.2500', pauses)

    def _check_leaves_park_before_lowering(self, gcode):
        """Follow every move, starting parked as the last program left it. Returns the
        number of times the program parks."""
        parked, parks = True, 0
        for line in _code_lines(gcode):
            axes = set(re.findall(r'([XYZ])-?[\d.]', line))
            if not axes:
                continue
            if 'G53' in line:
                self.assertIn(axes, ({'Z'}, {'X', 'Y'}), line)
                if 'Z' in axes:
                    self.assertEqual(line, 'G53 G0 Z-0.2500')  # only ever fully up
                else:
                    parked, parks = True, parks + 1
            elif parked:
                self.assertEqual(axes, {'X', 'Y'}, f'over the park spot: {line}')
                parked = False
        self.assertTrue(parked == (parks > 0))
        return parks

    def test_never_lowers_z_over_the_park_spot(self):
        """It can be right over the tool setter. Parking off must be just as safe, because
        the program before this one may have parked."""
        for tool in (1, None):
            for parking in (True, False):
                for name, (generate, pauses) in PROGRAMS.items():
                    with self.subTest(name, tool=tool, parking=parking), \
                            mock.patch.dict(SWITCHES, parking=parking), \
                            mock.patch.object(_pp, '__defaults__', (None, tool) + _pp.__defaults__[2:]):
                        result = generate(PARK)
                        self.assertTrue(result.success, result.errors)
                        self.assertEqual(' M6' in result.gcode, tool is not None)
                        parks = self._check_leaves_park_before_lowering(result.gcode)
                        self.assertEqual(parks, pauses + 1 if parking else 0)

    def test_no_tool_and_no_park_stays_portable(self):
        result = _pp(tool=None).generate_gcode('p', '2026-12-31 12:00')
        self.assertNotIn('G53', result.gcode)
        moves = [l for l in _code_lines(result.gcode) if any(a in l for a in 'XYZ')]
        self.assertEqual(moves[:2], ['G0 Z0.7500', 'G0 X0 Y0'])


if __name__ == '__main__':
    unittest.main()
