"""Stock thickness limits that stand in for a per-tool length of cut (LOC)."""
import io
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import ezdxf
from frc_cam_gui_app import app
from frc_cam_postprocessor import FRCPostProcessor, check_length_of_cut


def _square_dxf_bytes(size=4.0, layers=None):
    """A closed square; `layers` repeats it on each named depth layer (2.5D)."""
    doc = ezdxf.new('R2010')
    msp = doc.modelspace()
    for layer in layers or ['0']:
        if layer != '0':
            doc.layers.add(layer)
        msp.add_lwpolyline([(0, 0), (size, 0), (size, size), (0, size)], close=True,
                           dxfattribs={'layer': layer})
    with tempfile.TemporaryDirectory() as td:
        path = os.path.join(td, 'part.dxf')
        doc.saveas(path)
        with open(path, 'rb') as fh:
            return fh.read()


class TestLimits(unittest.TestCase):
    def _classify(self, depth):
        error, warning = check_length_of_cut(depth)
        self.assertFalse(error and warning)
        return 'reject' if error else 'warn' if warning else 'ok'

    def test_boundaries_and_cad_float_noise(self):
        for depth, expected in [
            (0.25, 'ok'), (0.375, 'ok'), (0.3750003051, 'ok'),
            (0.38, 'warn'), (0.5, 'warn'), (0.5000003051, 'warn'),
            (0.505, 'reject'), (0.5650003051, 'reject'), (1.0, 'reject'),
        ]:
            with self.subTest(depth=depth):
                self.assertEqual(self._classify(depth), expected)

    def test_mm_units_are_converted(self):
        pp = FRCPostProcessor(material_thickness=6.0, tool_diameter=4.0, units='mm')
        pp._check_length_of_cut()
        self.assertEqual((pp.errors, pp.warnings), ([], []))


class TestRoutes(unittest.TestCase):
    def setUp(self):
        app.config['TESTING'] = True
        self.client = app.test_client()
        with self.client.session_transaction() as sess:
            sess['app_verified'] = True

    def _job(self, thickness):
        parts = [{'file_index': i, 'name': n, 'place_x': 6 * i, 'place_y': 0, 'rotation': 0}
                 for i, n in enumerate('AB')]
        job = {'material': 'plywood', 'tool_diameter': 0.236, 'thickness': thickness,
               'name': 'job', 'parts': parts}
        return self.client.post('/process-job', content_type='multipart/form-data', data={
            'job': json.dumps(job),
            'file_0': (io.BytesIO(_square_dxf_bytes()), 'a.dxf'),
            'file_1': (io.BytesIO(_square_dxf_bytes()), 'b.dxf')})

    def _process(self, dxf=None, **fields):
        data = {'material': 'plywood', 'tool_diameter': '0.236',
                'file': (io.BytesIO(dxf or _square_dxf_bytes()), 'part.dxf')}
        data.update({k: str(v) for k, v in fields.items()})
        return self.client.post('/process', data=data, content_type='multipart/form-data')

    def _tube(self, **fields):
        return self._process(material='aluminum_tube', thickness=0.125, **fields)

    def assertRejected(self, resp):
        self.assertEqual(resp.status_code, 400, resp.get_data(as_text=True))
        self.assertIn('0.5" limit', resp.get_json()['error'])
        self.assertNotIn('gcode', resp.get_json())

    def assertWarnedOnce(self, resp):
        self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True))
        body = resp.get_json()
        self.assertEqual(sum('LOC' in w for w in body['warnings']), 1, body['warnings'])
        # The operator must see it before the program starts, not after M30.
        lines = body['gcode'].split('\n')
        warning = next(i for i, l in enumerate(lines) if 'WARNING' in l and 'LOC' in l)
        first_motion = next(i for i, l in enumerate(lines) if l.startswith(('G0', 'G1', 'M3')))
        self.assertLess(warning, first_motion)

    def assertSilent(self, resp):
        self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True))
        self.assertFalse([w for w in resp.get_json()['warnings'] if 'LOC' in w])
        self.assertNotIn('LOC', resp.get_json()['gcode'])

    def test_multi_part_job(self):
        self.assertSilent(self._job(0.375))
        self.assertWarnedOnce(self._job(0.5))
        self.assertRejected(self._job(0.5650003051))

    def test_single_part(self):
        self.assertSilent(self._process(thickness=0.375))
        self.assertWarnedOnce(self._process(thickness=0.5))
        self.assertRejected(self._process(thickness=0.565))

    def test_25d_uses_thickness_from_cad_not_the_form(self):
        def layered(name):
            return _square_dxf_bytes(layers=['Z_0p0000', name])
        self.assertWarnedOnce(self._process(layered('Z_0p5000'), thickness=0.25))
        self.assertRejected(self._process(layered('Z_0p7500'), thickness=0.25))

    def test_tube(self):
        # The face pattern only cuts the wall, however tall the tube is.
        self.assertSilent(self._tube(tube_height=2.0))
        # End cuts go down half the tube height from each side.
        self.assertWarnedOnce(self._tube(tube_height=1.0, square_end=1))
        self.assertRejected(self._tube(tube_height=2.0, square_end=1))
        self.assertRejected(self._tube(tube_height=2.0, cut_to_length=1))

    def test_tube_facing(self):
        for size, ok in (('1x1', True), ('2x1-standing', False)):
            pp = FRCPostProcessor(material_thickness=0.125, tool_diameter=0.236)
            pp.apply_material_preset('aluminum')
            self.assertEqual(pp.generate_tube_facing_gcode(tube_size=size).success, ok, size)


if __name__ == '__main__':
    unittest.main()
