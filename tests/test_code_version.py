"""The running version, in the wizard and in every G-code file."""
import io
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import code_version
from code_version import CODE_VERSION, read_version
from frc_cam_gui_app import app, limiter
from frc_cam_postprocessor import FRCPostProcessor
from tests.test_length_of_cut import _square_dxf_bytes


class TestReadVersion(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def _git(self, *args):
        return subprocess.run(
            ['git', '-c', 'user.name=t', '-c', 'user.email=t@example.com', '-c', 'commit.gpgsign=false', *args],
            cwd=self.root, check=True, capture_output=True, text=True).stdout.strip()

    def _commit(self):
        self._git('init', '-q')
        (self.root / 'a.py').write_text('1\n')
        self._git('add', 'a.py')
        self._git('commit', '-q', '-m', 'x', '--date', '2026-12-31T12:00:00')
        return self._git('rev-parse', 'HEAD')[:7]

    def test_date_and_commit(self):
        commit = self._commit()
        self.assertRegex(read_version(self.root), rf'^\d{{4}}-\d\d-\d\d {commit}$')

    def test_local_edits_are_marked_but_new_files_are_not(self):
        self._commit()
        (self.root / 'server.log').write_text('x')
        self.assertNotIn('edits', read_version(self.root))
        (self.root / 'a.py').write_text('2\n')
        self.assertTrue(read_version(self.root).endswith(' plus local edits'))

    def test_without_git_installed(self):
        commit = self._commit()
        with mock.patch.object(code_version, '_git', side_effect=FileNotFoundError):
            self.assertEqual(read_version(self.root), commit)
            self._git('pack-refs', '--all')
            self.assertEqual(read_version(self.root), commit)
            self._git('checkout', '-q', '--detach')
            self.assertEqual(read_version(self.root), commit)

    def test_unknown_outside_a_clone(self):
        self.assertEqual(read_version(self.root), 'unknown')
        (self.root / '.git').mkdir()
        self.assertEqual(read_version(self.root), 'unknown')


class TestVersionIsShown(unittest.TestCase):
    def setUp(self):
        app.config['TESTING'] = True
        self.addCleanup(setattr, limiter, 'enabled', limiter.enabled)
        limiter.enabled = False
        self.client = app.test_client()
        with self.client.session_transaction() as sess:
            sess['app_verified'] = True

    def test_in_the_page_and_the_onshape_panel(self):
        for url in ('/', '/onshape-panel'):
            self.assertIn(f'Version {CODE_VERSION}<', self.client.get(url).get_data(as_text=True))

    def test_in_plate_and_job_programs(self):
        plate = self.client.post('/process', data={
            'file': (io.BytesIO(_square_dxf_bytes()), 'a.dxf'), 'material': 'plywood',
            'thickness': '0.25', 'tool_diameter': '0.157'})
        job = self.client.post('/process-job', data={
            'file_0': (io.BytesIO(_square_dxf_bytes()), 'a.dxf'),
            'job': json.dumps({
                'material': 'plywood', 'thickness': 0.25, 'tool_diameter': 0.157,
                'stock': {'width': 20, 'height': 20}, 'name': 'job',
                'parts': [{'file_index': 0, 'name': 'a', 'place_x': 1, 'place_y': 1, 'rotation': 0}]})})
        for resp in (plate, job):
            self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True))
            gcode = resp.get_json()['gcode']
            self.assertIn(f'(PenguinCAM version: {CODE_VERSION})', gcode.split('\n\n')[0])

    def test_in_tube_programs(self):
        facing = FRCPostProcessor(0.125, 0.157)
        facing.apply_material_preset('aluminum_tube')
        pattern = self.client.post('/process', data={
            'file': (io.BytesIO(_square_dxf_bytes()), 'a.dxf'), 'material': 'aluminum_tube',
            'thickness': '0.125', 'tool_diameter': '0.157', 'tube_height': '1.0'})
        self.assertEqual(pattern.status_code, 200, pattern.get_data(as_text=True))
        for gcode in (facing.generate_tube_facing_gcode().gcode, pattern.get_json()['gcode']):
            self.assertIn(f'( PenguinCAM version: {CODE_VERSION} )', gcode)
