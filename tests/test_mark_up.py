"""The Mark Up button on GNOME's "Screenshot Captured" notification (the layout extension):
which file the shell saved the screenshot to (screenshots.js, run with gjs), and how the
extension hooks the shell and lets go of it.

    python3 -m unittest tests.test_mark_up
"""

import json
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EXT = ROOT / "files/system/usr/share/gnome-shell/extensions/redfox-layouts@redfoxlabs.tech"

# Runs screenshots.js's functions on the cases from argv[1] (JSON) against a set of files that
# "exist", and prints the answers as JSON.
RUNNER = """
import {newestScreenshot, screenshotName} from 'file://%s';
import System from 'system';
const cases = JSON.parse(ARGV[0]);
const out = {};
out.names = cases.names.map(([template, stamp]) => screenshotName(template, stamp));
out.newest = cases.newest.map(([dir, name, files]) => newestScreenshot(dir, name, p => files.includes(p)));
print(JSON.stringify(out));
System.exit(0);
"""

DIR = "/home/someone/Pictures/Screenshots"
NAME = "Screenshot From 2026-11-28 18-59-41"


@unittest.skipUnless(shutil.which("gjs"), "gjs isn't here")
class SavedScreenshot(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cases = {
            "names": [
                ["Screenshot From %s", "2026-11-28 18-59-41"],
                ["Bildschirmfoto vom %s", "2026-11-28 18-59-41"],
                ["Captura de pantalla %1$s", "2026-11-28 18-59-41"],
                ["Screenshot", "2026-11-28 18-59-41"],
                [None, "2026-11-28 18-59-41"],
            ],
            "newest": [
                # The first screenshot in a second, then a second and third one.
                [DIR, NAME, [f"{DIR}/{NAME}.png"]],
                [DIR, NAME, [f"{DIR}/{NAME}.png", f"{DIR}/{NAME}-1.png"]],
                [DIR, NAME, [f"{DIR}/{NAME}.png", f"{DIR}/{NAME}-1.png", f"{DIR}/{NAME}-2.png"]],
                # Not saved (saving to disk turned off, or the shell names files differently now).
                [DIR, NAME, []],
                [DIR, NAME, [f"{DIR}/Other name.png"]],
                [DIR, None, [f"{DIR}/{NAME}.png"]],
            ],
        }
        tmp = Path(tempfile.mkdtemp())
        try:
            runner = tmp / "run.js"
            runner.write_text(RUNNER % (EXT / "screenshots.js"))
            res = subprocess.run(["gjs", "-m", str(runner), json.dumps(cases)],
                                 capture_output=True, text=True, timeout=60)
        finally:
            shutil.rmtree(tmp)
        if res.returncode != 0:
            raise AssertionError(res.stderr)
        cls.out = json.loads(res.stdout.strip().splitlines()[-1])

    def test_names_the_way_the_shell_does(self):
        self.assertEqual(self.out["names"], [
            NAME,
            "Bildschirmfoto vom 2026-11-28 18-59-41",
            "Captura de pantalla 2026-11-28 18-59-41",
            None,
            None,
        ])

    def test_the_newest_file_of_that_name(self):
        self.assertEqual(self.out["newest"], [
            f"{DIR}/{NAME}.png",
            f"{DIR}/{NAME}-1.png",
            f"{DIR}/{NAME}-2.png",
            None,
            None,
            None,
        ])


class Hooks(unittest.TestCase):
    def setUp(self):
        self.text = (EXT / "extension.js").read_text()
        self.disable = re.search(r"\n    disable\(\) \{\n(.*?)\n    \}\n", self.text, re.S).group(1)

    def test_only_when_maniculos_is_installed(self):
        self.assertIn("'tech.redfoxlabs.Maniculos.desktop'", self.text)
        self.assertIn("GioUnix.DesktopAppInfo.new(MANICULOS)", self.text)
        # Through the app's own launch, so a Flatpak gets the file through the document portal.
        self.assertIn("app.launch([file], global.create_app_launch_context(0, -1))", self.text)

    def test_the_button(self):
        self.assertIn("notification.addAction('Mark Up',", self.text)

    def test_disable_lets_go(self):
        self.assertIn("Main.messageTray.connectObject('source-added'", self.text)
        self.assertIn("Main.messageTray.disconnectObject(this)", self.disable)
        self.assertIn("source.disconnectObject(this)", self.disable)
        self.assertIn("notification.removeAction(action)", self.disable)

    def test_shell_versions(self):
        meta = json.loads((EXT / "metadata.json").read_text())
        self.assertIn("51", meta["shell-version"])


if __name__ == "__main__":
    unittest.main()
