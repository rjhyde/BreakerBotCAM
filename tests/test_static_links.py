"""Script and style links change when the file does, so browsers never run an old copy."""
import re
import tempfile
import unittest
from pathlib import Path

from flask import url_for

from frc_cam_gui_app import app


class TestStaticLinks(unittest.TestCase):
    def _link(self, filename):
        with app.test_request_context():
            return url_for('static', filename=filename)

    def test_every_script_and_style_on_the_page_has_a_version(self):
        client = app.test_client()
        html = client.get('/').get_data(as_text=True)
        links = re.findall(r'(?:src|href)="(/static/[^"]+\.(?:js|css)[^"]*)"', html)
        self.assertGreaterEqual(len(links), 3)
        for link in links:
            self.assertRegex(link, r'\?v=[0-9a-f]{12}$')
            with client.get(link) as resp:
                self.assertEqual(resp.status_code, 200)

    def test_link_changes_only_when_the_file_changes(self):
        self.addCleanup(setattr, app, 'static_folder', app.static_folder)
        with tempfile.TemporaryDirectory() as tmp:
            app.static_folder = tmp
            path = Path(tmp, 'a.js')
            path.write_text('one')
            first = self._link('a.js')
            self.assertEqual(self._link('a.js'), first)
            path.write_text('two')
            self.assertNotEqual(self._link('a.js'), first)

    def test_missing_file_still_gets_a_plain_link(self):
        self.assertEqual(self._link('nope.js'), '/static/nope.js')


if __name__ == '__main__':
    unittest.main()
