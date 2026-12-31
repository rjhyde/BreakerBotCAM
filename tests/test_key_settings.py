"""The "check before cutting" summary: it must describe the program, not the YAML."""
import copy
import io
import json
import re
import unittest

from frc_cam_gui_app import app, limiter
from frc_cam_postprocessor import lowest_programmed_z
from tests.test_length_of_cut import _square_dxf_bytes

# Same shape as a real Tormach 24R config: tabs on, but cut off at the end.
CONFIG = {
    'version': 2,
    'default_machine': 'router',
    'team': {'number': 5104, 'name': 'BreakerBots'},
    'machines': {'router': {
        'name': 'Tormach 24R',
        'machine': {'coolant': 'Air', 'dimensions': {'x_max': 24.75, 'y_max': 55.75, 'z_max': 6.7}},
        'machining': {
            'z_reference': {'sacrifice_board_depth': 0.01, 'clearance_height': 0.5},
            'tabs': {'enabled': True, 'width': 0.25, 'height': 0.1, 'remove_tabs': True},
            'fixturing': {'pause_before_perimeter': True},
        },
    }},
}


class TestLowestZ(unittest.TestCase):
    def test_ignores_comments_and_machine_coordinates(self):
        self.assertEqual(lowest_programmed_z([
            '(Z-9)', 'G1 X1 Z-0.01 F5  ; was Z-8', 'G53 G0 Z-7', 'G0 Z1.0\nG1 Z-.02']), -0.02)
        self.assertIsNone(lowest_programmed_z(['G0 X1', '(Z-1)']))


class TestKeySettings(unittest.TestCase):
    def setUp(self):
        app.config['TESTING'] = True
        # /process allows 10 calls a minute, shared with every other test in the run.
        self.addCleanup(setattr, limiter, 'enabled', limiter.enabled)
        limiter.enabled = False
        self.client = app.test_client()

    def _config(self, **changes):
        """CONFIG with changes such as tabs={'enabled': False}, merged into each block."""
        config = copy.deepcopy(CONFIG)
        router = config['machines']['router']
        for block, values in changes.items():
            parent = router if block == 'machine' else router['machining']
            parent.setdefault(block, {}).update(values)
        return config

    def _session(self, config):
        with self.client.session_transaction() as sess:
            sess.clear()
            sess['app_verified'] = True
            if config:
                sess['team_config_data'] = config

    def _result(self, resp):
        self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True))
        body = resp.get_json()
        settings = {s['label']: s for s in body['settings']}
        # The app and the file must say the same thing, before anything moves.
        lines = body['gcode'].split('\n')
        first_code = next(i for i, l in enumerate(lines) if re.match(r'[GMST]\d', l))
        header = lines[:first_code]
        start = header.index('(===== CHECK BEFORE CUTTING =====)')
        self.assertLess(start, 10)
        self.assertEqual(header[start + 1:start + 1 + len(settings)],
                         [f"({s['label'].upper()}: {s['value']})" for s in body['settings']])
        self.assertEqual([s['label'] for s in body['settings'][:2]], ['Max depth', 'Z0 is'])
        return settings

    def _process(self, config, size=4.0, layers=None, **fields):
        self._session(config)
        data = {'material': 'plywood', 'tool_diameter': '0.236', 'thickness': '0.25',
                'file': (io.BytesIO(_square_dxf_bytes(size, layers)), 'part.dxf'), **fields}
        return self._result(self.client.post('/process', data=data,
                                             content_type='multipart/form-data'))

    def _job(self, config, sizes):
        self._session(config)
        job = {'material': 'plywood', 'tool_diameter': 0.236, 'thickness': 0.25, 'name': 'job',
               'parts': [{'file_index': i, 'name': str(i), 'place_x': 6 * i, 'place_y': 0,
                          'rotation': 0} for i in range(len(sizes))]}
        data = {f'file_{i}': (io.BytesIO(_square_dxf_bytes(s)), f'{i}.dxf')
                for i, s in enumerate(sizes)}
        data['job'] = json.dumps(job)
        return self._result(self.client.post('/process-job', data=data,
                                             content_type='multipart/form-data'))

    def test_plate(self):
        for layers in (None, ['Z_0p0000', 'Z_0p2500']):
            with self.subTest(layers=layers):
                s = self._process(CONFIG, layers=layers)
                self.assertEqual(s['Max depth']['value'],
                                 'Z-0.0100", 0.2600" below the top of the stock, '
                                 '0.0100" into the spoilboard')
                self.assertIn('TOP OF THE SPOILBOARD', s['Z0 is']['value'])
                # 0.150 is the material preset's height, which wins over tabs.height.
                self.assertIn('ON, 0.250" wide x 0.150" tall, then CUT OFF', s['Tabs']['value'])
                self.assertTrue(s['Tabs']['alert'])
                self.assertIn('ON, stops 1 time', s['Screw pause']['value'])
                self.assertFalse(s['Screw pause']['alert'])
                self.assertTrue(s['Parking']['value'].startswith('OFF'))
                self.assertEqual(s['Coolant']['value'], 'Air, ON')
                self.assertEqual(s['Settings from']['value'],
                                 'BreakerBots config, Team 5104, Tormach 24R')

    def test_other_settings(self):
        s = self._process(self._config(tabs={'remove_tabs': False},
                                       fixturing={'pause_before_perimeter': False},
                                       machine={'coolant': 'None',
                                                'park_position': {'x': 1.5, 'y': 52.5, 'z': 0}}))
        self.assertIn('left in place', s['Tabs']['value'])
        self.assertFalse(s['Tabs']['alert'])
        self.assertTrue(s['Screw pause']['value'].startswith('OFF'))
        self.assertFalse(s['Screw pause']['alert'])  # the tabs hold the part
        self.assertIn('ON, moves to machine X1.5 Y52.5', s['Parking']['value'])
        self.assertEqual(s['Coolant']['value'], 'OFF')

        s = self._process(self._config(tabs={'enabled': False},
                                       fixturing={'pause_before_perimeter': False}))
        self.assertTrue(s['Tabs']['value'].startswith('OFF'))
        self.assertTrue(s['Tabs']['alert'] and s['Screw pause']['alert'])

    def test_reports_tabs_as_cut_not_as_configured(self):
        s = self._process(CONFIG, thickness='0.125')  # clamped to 2/3 of the stock
        self.assertIn('x 0.083" tall', s['Tabs']['value'])
        s = self._process(self._config(tabs={'remove_tabs': False}), size=0.15)
        self.assertTrue(s['Tabs']['value'].startswith('NONE'), s['Tabs'])
        self.assertTrue(s['Tabs']['alert'])

    def test_job_covers_every_part(self):
        self.assertIn('ON, 0.250" wide x 0.150" tall, then CUT OFF',
                      self._job(CONFIG, [4.0, 4.0])['Tabs']['value'])
        s = self._job(self._config(tabs={'remove_tabs': False}), [4.0, 0.15])
        self.assertIn('1 of 2 parts too small for tabs', s['Tabs']['value'])
        self.assertTrue(s['Tabs']['alert'])

    def test_defaults_are_called_out(self):
        s = self._process(None)
        self.assertIn('DEFAULTS', s['Settings from']['value'])
        self.assertTrue(s['Settings from']['alert'])

    def test_tube(self):
        s = self._process(CONFIG, material='aluminum_tube', thickness='0.125',
                          tube_height='1.0', square_end='1')
        self.assertIn('below the top of the tube', s['Max depth']['value'])
        self.assertIn('JIG SURFACE', s['Z0 is']['value'])
        self.assertIn('stops 1 time for you to flip', s['Pause']['value'])
        self.assertNotIn('Tabs', s)


if __name__ == '__main__':
    unittest.main()
