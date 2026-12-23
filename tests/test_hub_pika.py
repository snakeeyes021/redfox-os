"""Hub › Storage: the backups set up in Pika Backup, read from files like its own. Hub never
writes them, and says so plainly when it can't read them.

    python3 -m unittest tests.test_hub_pika
"""

import datetime
import json
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
try:
    import gi
    gi.require_version("Gtk", "4.0")
    gi.require_version("Adw", "1")
    sys.path.insert(0, str(ROOT / "files/hub/src"))
    from redfox_hub import pika
except (ImportError, ValueError):  # no GTK 4 / libadwaita here
    pika = None


def backup(**changes):
    return {"config_version": 2, "id": "a1", "archive_prefix": "73e3f2-", "repo_id": "00",
            "repo": {"type": "Local", "path": "backup", "mount_name": "Blue Drive",
                     "drive_name": "ACME 1000", "removable": True},
            "encrypted": False, "include": [""], "exclude": ["Caches"],
            "schedule": {"enabled": True, "settings": {"run_on_battery": False},
                         "frequency": {"Daily": {"preferred_time": "17:00:00"}}},
            "title": "", **changes}


def ran(end, outcome=None):
    return {"end": end, "outcome": outcome or {"Completed": {"stats": {}}}, "messages": [],
            "include": [], "exclude": []}


DONE = "2025-03-04T05:06:07.123456789-05:00"


@unittest.skipIf(pika is None, "RedFox Hub's libraries aren't here")
class TestPika(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="redfox-pika-test-")
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        patch = unittest.mock.patch.object(pika.updates, "twelve_hour", lambda: False)
        patch.start()
        self.addCleanup(patch.stop)

    def write(self, name, data):
        text = data if isinstance(data, (str, bytes)) else json.dumps(data)
        (self.folder / name).write_bytes(text.encode() if isinstance(text, str) else text)

    def read(self, configs, histories=None):
        self.write("backup.json", configs)
        if histories is not None:
            self.write("history.json", histories)
        return pika.backups(self.folder)

    def test_never_used(self):
        self.assertEqual(pika.backups(self.folder), [])
        self.assertEqual(pika.backups(self.folder / "not-there"), [])

    def test_a_backup(self):
        found = self.read([backup()], {"a1": {"config_version": 2, "run": [ran(DONE)],
                                              "running": None, "last_completed": ran(DONE)}})
        self.assertEqual(found, [{"id": "a1", "name": "Blue Drive",
                                  "last": "Last backup: 4 March 2025",
                                  "schedule": "Every day at 17:00"}])

    def test_names(self):
        remote = {"type": "Remote", "uri": "ssh://example.org/./repo"}
        for changes, name in (({"title": "Music & more"}, "Music & more"),
                              ({"repo": remote}, "Remote Location"),
                              ({"repo": {"type": "Local", "mount_name": None,
                                         "drive_name": "ACME"}}, "ACME"),
                              ({"repo": {"type": "Local"}}, "Backup")):
            self.assertEqual(self.read([backup(**changes)])[0]["name"], name)

    def test_schedules(self):
        for often, words in (("Hourly", "Every hour"),
                             ({"Weekly": {"preferred_weekday": "Wed"}}, "Every Wednesday"),
                             ({"Monthly": {"preferred_day": 3}}, "Every month, on day 3")):
            plan = {"enabled": True, "frequency": often}
            self.assertEqual(self.read([backup(schedule=plan)])[0]["schedule"], words)
            plan["enabled"] = False
            self.assertEqual(self.read([backup(schedule=plan)])[0]["schedule"], "No schedule")

    def test_never_ran_and_a_try_that_failed(self):
        self.assertEqual(self.read([backup()])[0]["last"], "No backup yet")
        now = datetime.datetime.now().astimezone()
        failed = ran(now.isoformat(), {"Failed": "ConnectionClosed"})
        last = self.read([backup()], {"a1": {"run": [failed, ran(DONE)],
                                             "last_completed": ran(DONE)}})[0]["last"]
        self.assertEqual(last, "Last backup: 4 March 2025. The last try, "
                               f"today at {now:%H:%M}, didn't finish.")

    def test_what_it_doesnt_know_is_never_a_crash(self):
        for bad in ("", "{", "null", "{}", '"text"', b"\xff\xfe", "[1]", "[null]", "[" * 100000,
                    [{}], [backup(config_version=3)], [backup(config_version="x")],
                    '[{"id": "a", "title": "x\\ud800", "repo": {"type": "Remote"}}]',
                    [backup(id=5)], [backup(repo=None)], [backup(title=5)],
                    [backup(schedule="x")], [backup(schedule={"enabled": True})],
                    [backup(schedule={"enabled": True, "frequency": "Yearly"})],
                    [backup(schedule={"enabled": True, "frequency": {"Yearly": {}}})],
                    [backup(schedule={"enabled": True,
                                      "frequency": {"Daily": {"preferred_time": "late"}}})],
                    [backup(), backup(config_version=3)]):
            with self.assertRaises(pika.Unknown, msg=str(bad)[:60]):
                self.read(bad)

    def test_a_file_it_may_not_open(self):
        self.write("backup.json", [backup()])
        with unittest.mock.patch.object(Path, "read_text", side_effect=PermissionError):
            with self.assertRaises(pika.Unknown):
                pika.backups(self.folder)

    def test_a_history_it_doesnt_know_keeps_the_list(self):
        for bad in ("{", "[]", {"a1": 5}, {"a1": {"config_version": 3}}, {"a1": {"run": 5}},
                    {"a1": {"run": [{}]}}, {"a1": {"last_completed": {"end": "soon"}}},
                    {"a1": {"last_completed": {"end": 5}}}):
            found = self.read([backup()], bad)
            self.assertEqual([(b["name"], b["last"]) for b in found],
                             [("Blue Drive", "Hub couldn't read when it last ran")], bad)

    def test_the_files_stay_as_they_are(self):
        self.read([backup()], {"a1": {"run": [], "last_completed": ran(DONE)}})
        for name in ("backup.json", "history.json"):
            (self.folder / name).chmod(0o400)
        before = {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in self.folder.iterdir()}
        pika.backups(self.folder)
        self.assertEqual(before, {p.name: (p.read_bytes(), p.stat().st_mtime_ns)
                                  for p in self.folder.iterdir()})


if __name__ == "__main__":
    unittest.main()
