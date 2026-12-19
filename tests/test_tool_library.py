"""Tool library: per-machine `tools:` list -> T<n> M6 + G43 H<n> at program start.

Opt-in like park/coolant: a config without a tool list must produce exactly the old
output (no T, M6 or G43), because GRBL and Carbide Motion reject M6."""

import os
import re
import tempfile
import unittest

import ezdxf

from config_validation import validate_and_sanitize_config
from frc_cam_gui_app import resolve_tool
from frc_cam_postprocessor import FRCPostProcessor
from team_config import TeamConfig


def _cfg(tools=None, default_tool=None, **machine):
    entry = {'name': 'M', 'machine': machine}
    if tools is not None:
        entry['tools'] = tools
    if default_tool is not None:
        entry['default_tool'] = default_tool
    return TeamConfig({'version': 2, 'default_machine': 'm', 'machines': {'m': entry}})


LIBRARY = [
    {'number': 1, 'name': '1/4 upcut', 'diameter': '1/4'},
    {'number': 3, 'name': '4mm single flute', 'diameter': '4mm'},
]


def _square_dxf(with_hole=True):
    doc = ezdxf.new()
    msp = doc.modelspace()
    msp.add_lwpolyline([(0, 0), (4, 0), (4, 4), (0, 4)], close=True)
    if with_hole:
        msp.add_circle((2, 2), 0.5)
    path = tempfile.mktemp(suffix='.dxf')
    doc.saveas(path)
    return path


def _flat_gcode(cfg, tool_diameter, tool_number):
    path = _square_dxf()
    try:
        pp = FRCPostProcessor(0.25, tool_diameter, config=cfg)
        pp.apply_material_preset('plywood')
        pp.tool_number = tool_number
        pp.load_dxf(path)
        pp.transform_coordinates('bottom-left', 0)
        pp.identify_perimeter_and_pockets()
        pp.classify_holes()
        result = pp.generate_gcode(suggested_filename='p', timestamp='2026-12-19 12:00')
        assert result.success, result.errors
        return result.gcode
    finally:
        os.remove(path)


def _code_lines(gcode):
    """Lines with comments stripped, empty lines dropped."""
    out = []
    for line in gcode.splitlines():
        line = re.sub(r'\(.*?\)', '', line.split(';', 1)[0]).strip()
        if line:
            out.append(line)
    return out


class TestToolLibraryConfig(unittest.TestCase):

    def test_no_library_means_no_tools(self):
        cfg = _cfg()
        self.assertEqual(cfg.get_tools(), [])
        self.assertIsNone(cfg.default_tool_number)
        self.assertIsNone(cfg.to_dict()['default_tool_number'])

    def test_library_parsed_to_inches(self):
        tools = _cfg(LIBRARY).get_tools()
        self.assertEqual([t['number'] for t in tools], [1, 3])
        self.assertAlmostEqual(tools[0]['diameter'], 0.25)
        self.assertAlmostEqual(tools[1]['diameter'], 4 / 25.4)
        self.assertEqual(tools[1]['diameter_text'], '4mm')
        self.assertEqual(tools[0]['name'], '1/4 upcut')

    def test_bad_entries_skipped(self):
        tools = _cfg([
            {'number': 0, 'diameter': '1/4'},       # number out of range
            {'number': 2.5, 'diameter': '1/4'},     # not a whole number
            {'number': 4, 'diameter': 'wide'},      # unparseable diameter
            {'number': 5, 'diameter': -0.1},        # non-positive diameter
            {'number': 6, 'diameter': '1/8'},       # ok
            {'number': 6, 'diameter': '1/4'},       # duplicate number
            'not a mapping',
        ]).get_tools()
        self.assertEqual([t['number'] for t in tools], [6])
        self.assertAlmostEqual(tools[0]['diameter'], 0.125)
        self.assertEqual(tools[0]['name'], 'T6')

    def test_default_tool_is_first_or_named(self):
        self.assertEqual(_cfg(LIBRARY).default_tool_number, 1)
        named = _cfg(LIBRARY, default_tool={'tool_number': 3, 'diameter': '1/2'})
        self.assertEqual(named.default_tool_number, 3)
        # The library tool's diameter wins over a bare default_tool.diameter.
        self.assertAlmostEqual(named.default_tool_diameter, 4 / 25.4)
        self.assertEqual(named.default_tool_diameter_text, '4mm')
        self.assertEqual(named.to_dict()['default_tool_diameter_text'], '4mm')
        # A tool_number that isn't in the library falls back to the first tool.
        self.assertEqual(_cfg(LIBRARY, default_tool={'tool_number': 9}).default_tool_number, 1)

    def test_v1_library_under_machining(self):
        cfg = TeamConfig({'machining': {'tools': LIBRARY}})
        self.assertEqual([t['number'] for t in cfg.get_tools()], [1, 3])

    def test_yaml_round_trip(self):
        data, warnings = validate_and_sanitize_config(
            'version: 2\n'
            'default_machine: tormach\n'
            'machines:\n'
            '  tormach:\n'
            '    name: "Tormach 24R"\n'
            '    default_tool:\n'
            '      tool_number: 2\n'
            '    tools:\n'
            '      - number: 1\n'
            '        name: "1/4 upcut"\n'
            '        diameter: "1/4"\n'
            '      - number: 2\n'
            '        name: "1/8 (ball) end"\n'
            '        diameter: "1/8"\n')
        cfg = TeamConfig(data)
        self.assertEqual(cfg.default_tool_number, 2)
        tools = cfg.get_tools()
        self.assertEqual(len(tools), 2)
        self.assertNotIn('(', tools[1]['name'])   # names are made comment-safe


class TestToolChangeOutput(unittest.TestCase):

    def test_no_tool_number_is_unchanged_portable_output(self):
        g = _flat_gcode(_cfg(), 0.157, None)
        self.assertNotIn('M6', g)
        self.assertNotIn('G43', g)
        self.assertIsNone(re.search(r'^T\d', g, re.M))

    def test_tool_change_before_spindle_and_first_z(self):
        lines = _code_lines(_flat_gcode(_cfg(LIBRARY), 0.25, 1))
        self.assertIn('T1 M6', lines)
        self.assertIn('G43 H1', lines)
        tc, comp = lines.index('T1 M6'), lines.index('G43 H1')
        g49 = lines.index('G49')
        spindle = next(i for i, l in enumerate(lines) if l.endswith('M3'))
        first_z = next(i for i, l in enumerate(lines) if re.search(r'\bZ-?\d', l))
        self.assertLess(g49, tc)          # length comp isn't cancelled after we set it
        self.assertLess(tc, comp)
        self.assertLess(comp, spindle)
        self.assertLess(comp, first_z)
        self.assertEqual(sum(1 for l in lines if 'M6' in l), 1)
        self.assertEqual(sum(1 for l in lines if l.startswith('G49')), 1)

    def test_tube_facing_gets_tool_change(self):
        pp = FRCPostProcessor(0.125, 0.25, config=_cfg(LIBRARY))
        pp.apply_material_preset('aluminum')
        pp.tool_number = 3
        result = pp.generate_tube_facing_gcode(tube_size='1x1')
        self.assertTrue(result.success, result.errors)
        lines = _code_lines(result.gcode)
        self.assertLess(lines.index('G43 H3'),
                        next(i for i, l in enumerate(lines) if l.endswith('M3')))


class TestResolveTool(unittest.TestCase):

    def test_no_library_uses_typed_diameter(self):
        self.assertEqual(resolve_tool(_cfg(), None, None, 0.157), (0.157, None))
        self.assertEqual(resolve_tool(_cfg(), None, '', 0.157), (0.157, None))

    def test_library_tool_diameter_wins(self):
        dia, num = resolve_tool(_cfg(LIBRARY), None, '3', 0.5)
        self.assertEqual(num, 3)
        self.assertAlmostEqual(dia, 4 / 25.4)

    def test_library_requires_a_known_tool(self):
        with self.assertRaises(ValueError):
            resolve_tool(_cfg(LIBRARY), None, None, 0.25)
        with self.assertRaises(ValueError):
            resolve_tool(_cfg(LIBRARY), None, 7, 0.25)


if __name__ == '__main__':
    unittest.main()
