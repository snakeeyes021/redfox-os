"""Home folder snapshots: the helper that changes snapper's settings, the profiles that turn
them on, and Hub's Backups group. Every command is a stand-in: nothing here runs snapper;
only the drop-in writer tests write files, inside a temporary folder of their own.

    python3 -m unittest tests.test_redfox_snapshots
"""

import errno
import importlib.machinery
import importlib.util
import io
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SYSTEM = ROOT / "files/system/usr"
HELPER = SYSTEM / "libexec/redfox-snapshots"
STATUS_HELPER = SYSTEM / "libexec/redfox-snapshots-status"
POLICY = SYSTEM / "share/polkit-1/actions/tech.redfoxlabs.Hub.policy"
JUSTFILE = SYSTEM / "share/ublue-os/just/60-custom.just"

loader = importlib.machinery.SourceFileLoader("redfox_snapshots", str(HELPER))
spec = importlib.util.spec_from_loader("redfox_snapshots", loader)
rs = importlib.util.module_from_spec(spec)
loader.exec_module(rs)

try:
    import gi
    gi.require_version("Gtk", "4.0")
    gi.require_version("Adw", "1")
    sys.path.insert(0, str(ROOT / "files/hub/src"))
    from redfox_hub import backups
except (ImportError, ValueError):  # no GTK 4 / libadwaita here
    backups = None


class FakeComputer:
    """Answers snapper, systemctl and findmnt, and remembers what was asked."""

    def __init__(self, configs=None, config=None, fstype="btrfs", enabled=(),
                 calendar="*-*-* *:00:00", snapshots=(), fails=None, slow=False):
        self.configs = dict(configs or {})
        self.config = dict(config or {})
        self.fstype = fstype
        self.enabled = set(enabled)
        self.calendar = calendar
        self.snapshots = list(snapshots)
        self.fails = fails   # the first command with this word in it fails, once
        self.slow = slow     # ...by taking too long
        self.calls = []

    def __call__(self, argv, **_kwargs):
        argv = list(argv)
        self.calls.append(argv)
        if self.fails == argv[1] or \
                self.fails in argv and argv[1] not in ("is-enabled", "try-restart"):
            self.fails = None
            if self.slow:
                raise subprocess.TimeoutExpired(argv, 120)
            return subprocess.CompletedProcess(argv, 1, stdout="", stderr="It broke.\n")
        out, code = "", 0
        if argv[0] == "findmnt":
            out = self.fstype + "\n"
        elif argv[0] == "snapper":
            out = self.snapper([a for a in argv[1:] if a not in ("--jsonout", "--iso")])
        elif argv[:2] == ["systemctl", "is-enabled"]:
            code = 0 if argv[-1] in self.enabled else 1
        elif argv[:2] == ["systemctl", "enable"]:
            self.enabled |= set(argv[3:])
        elif argv[:2] == ["systemctl", "disable"]:
            self.enabled -= set(argv[3:])
        elif argv[:2] == ["systemctl", "show"]:
            out = f"{{ OnCalendar={self.calendar} ; next_elapse=Wed 2026-12-23 03:00:00 EST }}\n"
        return subprocess.CompletedProcess(argv, code, stdout=out, stderr="")

    def snapper(self, args):
        if args == ["list-configs"]:
            return json.dumps({"configs": [{"config": c, "subvolume": s}
                                           for c, s in self.configs.items()]})
        assert args[0] == "-c" and (args[1] == "root" or args[2] in ("get-config", "list")), args
        if args[2] == "create-config":
            self.enabled.add(rs.TIMELINE)   # it turns the timer on itself
            self.configs["root"] = args[3]
            # What snapper's own template sets.
            self.config = {"TIMELINE_CREATE": "yes", "TIMELINE_LIMIT_HOURLY": "10",
                           "TIMELINE_LIMIT_DAILY": "10", "TIMELINE_LIMIT_WEEKLY": "0",
                           "TIMELINE_LIMIT_MONTHLY": "10", "TIMELINE_LIMIT_YEARLY": "10"}
        elif args[2] == "set-config":
            self.config.update(a.split("=", 1) for a in args[3:])
        elif args[2] == "get-config":
            return json.dumps(self.config)
        elif args[2] == "list":
            return json.dumps({args[1]: self.snapshots})
        else:
            raise AssertionError(f"unexpected: {args}")
        return ""


READY = {"TIMELINE_CREATE": "yes", "TIMELINE_CLEANUP": "yes", "TIMELINE_LIMIT_HOURLY": "0",
         "TIMELINE_LIMIT_DAILY": "7", "TIMELINE_LIMIT_WEEKLY": "4", "TIMELINE_LIMIT_MONTHLY": "0"}


class HelperCase(unittest.TestCase):
    def setUp(self):
        self.dropins = []   # what the timer's drop-in was set to
        self.marked = False   # a first setup is under way
        self.leftover = False   # /var/home/.snapshots is there without a config

        def mark(value):
            self.marked = value

        for patch in (unittest.mock.patch.object(rs, "write_dropin", self.dropins.append),
                      unittest.mock.patch.object(rs, "mark_started", lambda: mark(True)),
                      unittest.mock.patch.object(rs, "mark_done", lambda: mark(False)),
                      unittest.mock.patch.object(rs, "UNFINISHED",
                                                 unittest.mock.Mock(exists=lambda: self.marked)),
                      unittest.mock.patch.object(rs.os.path, "lexists", lambda _p: self.leftover),
                      unittest.mock.patch.object(rs.os, "geteuid", lambda: 0),
                      unittest.mock.patch.object(rs.os, "umask", lambda _m: 0),
                      unittest.mock.patch.object(rs.os, "stat", self.fake_stat)):
            patch.start()
            self.addCleanup(patch.stop)
        self.inode = 256

    def fake_stat(self, path, *args, **kwargs):
        if path == rs.HOME:
            return unittest.mock.Mock(st_ino=self.inode)
        return os.lstat(path)

    def do(self, computer, *args):
        out, err = io.StringIO(), io.StringIO()
        with unittest.mock.patch.object(rs.subprocess, "run", computer), \
                redirect_stdout(out), redirect_stderr(err):
            code = rs.main(list(args))
        return code, out.getvalue(), err.getvalue()

    def changed(self, computer):
        """The calls that change something."""
        return [c for c in computer.calls
                if c[0] == "snapper" and {"create-config", "set-config"} & set(c)
                or c[0] == "systemctl" and c[1] not in ("is-enabled", "show")]


class TestOn(HelperCase):
    def test_first_time(self):
        pc = FakeComputer()
        self.assertEqual(self.do(pc, "on", "--if-new")[0], 0)
        self.assertEqual(pc.configs, {"root": "/var/home"})
        self.assertEqual(pc.config["TIMELINE_CREATE"], "yes")
        self.assertEqual(rs.limits(pc.config), {"hourly": 0, "daily": 7, "weekly": 4,
                                                "monthly": 0, "quarterly": 0, "yearly": 0})
        self.assertEqual(pc.enabled, {rs.TIMELINE, rs.CLEANUP})
        text = self.dropins[-1]
        self.assertIn("[Timer]\nOnCalendar=\nOnCalendar=*-*-* 03:00:00\nPersistent=true\n", text)
        self.assertIn(["systemctl", "daemon-reload"], pc.calls)

    def test_a_profile_leaves_an_existing_setup_alone(self):
        for configs in ({"root": "/var/home"}, {"root": "/"}, {"home": "/var/home"},
                        {"root": "/", "home": "/var/home"}, {"srv": "/srv"},
                        {"root": "/var/home", "srv": "/srv"}):
            pc = FakeComputer(configs, READY)
            code, out, _err = self.do(pc, "on", "--if-new")
            self.assertEqual((code, self.changed(pc), self.dropins), (0, [], []), configs)
            self.assertIn("already set up", out)

    def test_a_profile_skips_a_computer_that_cant(self):
        pc = FakeComputer(fstype="ext4")
        code, out, _err = self.do(pc, "on", "--if-new")
        self.assertEqual((code, self.changed(pc)), (0, []))
        self.assertIn("skipped", out)

    def test_hubs_switch_keeps_the_numbers_and_schedule_there_are(self):
        pc = FakeComputer({"root": "/var/home"}, {**READY, "TIMELINE_CREATE": "no",
                                                  "TIMELINE_CLEANUP": "no"})
        self.assertEqual(self.do(pc, "on")[0], 0)
        self.assertEqual(pc.config, {**READY, "TIMELINE_CLEANUP": "no"})
        self.assertEqual(pc.enabled, {rs.TIMELINE})   # no cleanup that wasn't there
        self.assertEqual(self.dropins, [])

    def test_an_interrupted_first_setup_is_finished(self):
        for step in ("set-config", rs.TIMELINE):
            for again in (["on", "--if-new"], ["on"]):
                pc = FakeComputer(fails=step)
                self.assertEqual(self.do(pc, "on", "--if-new")[0], 1, step)
                self.assertTrue(self.marked)
                self.assertEqual(json.loads(self.do(pc, "status")[1])["state"], "new")
                self.assertEqual(self.do(pc, *again)[0], 0, step)
                self.assertEqual(rs.limits(pc.config)["daily"], 7)
                self.assertEqual(rs.limits(pc.config)["monthly"], 0)
                self.assertEqual(pc.enabled, {rs.TIMELINE, rs.CLEANUP})
                self.assertFalse(self.marked)

    def test_stopping_after_the_config_leaves_nightly_ones_and_a_cleanup(self):
        pc = FakeComputer(fails="set-config")
        self.do(pc, "on")
        self.assertEqual(pc.enabled, {rs.TIMELINE, rs.CLEANUP})
        self.assertIn(rs.SCHEDULES["night"], self.dropins[-1])

    def test_a_setup_with_snapshots_isnt_taken_for_an_interrupted_one(self):
        self.marked = True
        pc = FakeComputer({"root": "/var/home"}, READY, snapshots=[
            {"number": 1, "date": "2026-12-22 03:00:01", "description": "timeline"}])
        self.assertEqual(self.do(pc, "on", "--if-new")[0], 0)
        self.assertEqual(self.changed(pc), [])
        self.assertEqual(json.loads(self.do(pc, "status")[1])["state"], "ready")

    def test_when_nothing_was_made_its_put_back(self):
        for step in ("daemon-reload", "try-restart", rs.CLEANUP, "create-config"):
            for before in (set(), {rs.CLEANUP}):
                pc = FakeComputer(fails=step, enabled=before)
                self.assertEqual(self.do(pc, "on")[0], 1, step)
                self.assertEqual((pc.configs, self.marked, pc.enabled), ({}, False, before), step)

    def test_a_config_that_may_still_be_made_can_be_finished(self):
        pc = FakeComputer(fails="create-config", slow=True)
        self.assertEqual(self.do(pc, "on")[0], 1)
        self.assertTrue(self.marked)
        self.assertIn(rs.CLEANUP, pc.enabled)
        pc(["snapper", "-c", "root", "create-config", rs.HOME])   # snapper's service got there
        self.assertEqual(self.do(pc, "on", "--if-new")[0], 0)
        self.assertEqual(rs.limits(pc.config)["monthly"], 0)
        self.assertFalse(self.marked)

    def test_an_answer_that_isnt_understood_isnt_none(self):
        self.marked = True
        for answer in ('{"other": []}', "[]", "null", "{}"):
            pc = FakeComputer({"root": "/var/home"}, READY)
            whole = pc.snapper
            pc.snapper = lambda args, a=answer, w=whole: a if "list" in args else w(args)
            for args in (["on", "--if-new"], ["on"], ["status"]):
                self.assertEqual(self.do(pc, *args)[0], 1, (answer, args))
            pc.snapper = lambda args, a=answer: a
            self.assertEqual(self.do(pc, "on")[0], 1, answer)
            self.assertEqual(self.changed(pc), [])

    def test_using_a_setup_clears_an_old_marker(self):
        one = [{"number": 1, "date": "2026-12-22 03:00:01", "description": "timeline"}]
        for args in (["on"], ["off"], ["set", "--daily", "9"]):
            self.marked = True
            self.do(FakeComputer({"root": "/var/home"}, READY, snapshots=one), *args)
            self.assertFalse(self.marked, args)

    def test_a_leftover_snapshots_folder(self):
        self.leftover = True
        pc = FakeComputer()
        code, _out, err = self.do(pc, "on")
        self.assertEqual((code, self.changed(pc), self.marked), (1, [], False))
        self.assertIn("/var/home/.snapshots is left over", err)

    def test_a_setup_that_keeps_none_gets_numbers(self):
        none = {k: "0" if "LIMIT" in k else v for k, v in READY.items()}
        pc = FakeComputer({"root": "/var/home"}, none)
        self.assertEqual(self.do(pc, "on")[0], 0)
        self.assertEqual(rs.limits(pc.config)["daily"], 7)
        self.assertEqual(len(self.dropins), 1)

    def test_not_a_subvolume(self):
        self.inode = 1234
        pc = FakeComputer()
        code, _out, err = self.do(pc, "on")
        self.assertEqual((code, self.changed(pc)), (1, []))
        self.assertIn("btrfs", err)

    def test_another_folders_config_isnt_changed(self):
        for configs in ({"root": "/"}, {"home": "/var/home"}, {"root": "/", "home": "/var/home"},
                        {"srv": "/srv"}, {"root": "/var/home", "srv": "/srv"}):
            for args in (["on"], ["off"], ["set", "--daily", "3"]):
                pc = FakeComputer(configs, READY)
                code, _out, err = self.do(pc, *args)
                self.assertEqual((code, self.changed(pc), self.dropins), (1, [], []),
                                 (configs, args))
                self.assertIn("Btrfs Assistant", err)


class TestOffAndSet(HelperCase):
    def test_off_only_stops_new_ones(self):
        pc = FakeComputer({"root": "/var/home"}, READY, enabled=[rs.TIMELINE, rs.CLEANUP])
        self.assertEqual(self.do(pc, "off")[0], 0)
        self.assertEqual(self.changed(pc),
                         [["snapper", "-c", "root", "set-config", "TIMELINE_CREATE=no"]])

    def test_off_stops_a_half_made_setup_too(self):
        self.marked = True
        pc = FakeComputer({"root": "/var/home"}, READY, enabled=[rs.TIMELINE])
        self.assertEqual(self.do(pc, "off")[0], 0)
        self.assertEqual(pc.config["TIMELINE_CREATE"], "no")
        self.assertFalse(self.marked)
        self.do(pc, "on", "--if-new")   # a profile, later
        self.assertEqual(pc.config["TIMELINE_CREATE"], "no")

    def test_off_when_never_set_up(self):
        pc = FakeComputer()
        self.assertEqual((self.do(pc, "off")[0], self.changed(pc)), (0, []))

    def test_set(self):
        pc = FakeComputer({"root": "/var/home"}, READY, enabled=[rs.TIMELINE])
        self.assertEqual(self.do(pc, "set", "--every", "week", "--weekly", "8")[0], 0)
        self.assertEqual(rs.limits(pc.config)["weekly"], 8)
        self.assertEqual(rs.limits(pc.config)["daily"], 7)
        self.assertIn("OnCalendar=Mon *-*-* 03:00:00", self.dropins[-1])
        self.assertIn(["systemctl", "try-restart", rs.TIMELINE], pc.calls)

    def test_hourly_keeps_hourly_ones(self):
        pc = FakeComputer({"root": "/var/home"}, READY)
        self.do(pc, "set", "--every", "hour")
        self.assertEqual(rs.limits(pc.config)["hourly"], 24)

    def test_keeping_none_is_refused(self):
        pc = FakeComputer({"root": "/var/home"}, READY)
        self.assertEqual(self.do(pc, "set", "--daily", "0", "--weekly", "0")[0], 1)
        self.assertEqual(self.changed(pc), [])

    def test_bad_values_are_refused(self):
        for args in (["set", "--daily", "-1"], ["set", "--daily", "1000"], ["set", "--daily", "7 A=b"],
                     ["set", "--every", "minute"], ["delete"], []):
            pc = FakeComputer({"root": "/var/home"}, READY)
            with self.assertRaises(SystemExit):
                self.do(pc, *args)
            self.assertEqual(pc.calls, [])

    def test_nothing_deletes(self):
        code = "\n".join(line for line in HELPER.read_text().split('"""', 2)[2].splitlines()
                         if not line.strip().startswith("#"))
        self.assertNotRegex(code, r"delete|cleanup\"|rmtree|\brm\b|os\.remove")
        # Only its own setup marker and a failed temp drop-in file may ever be unlinked.
        self.assertEqual(re.findall(r"\w+\.unlink\b.*", code),
                         ["UNFINISHED.unlink(missing_ok=True)", "os.unlink(tmp)"])


class TestWriteDropin(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="redfox-snapshots-test-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def test_writes_atomically_with_mode_644(self):
        dropin = self.root / "snapper-timeline.timer.d" / "zz-redfox.conf"
        with unittest.mock.patch.object(rs, "DROPIN", dropin):
            rs.write_dropin("[Timer]\nOnCalendar=hourly\n")
        self.assertFalse(dropin.is_symlink())
        self.assertEqual(dropin.read_text(), "[Timer]\nOnCalendar=hourly\n")
        self.assertEqual(stat.S_IMODE(dropin.stat().st_mode), 0o644)
        self.assertEqual(list(dropin.parent.iterdir()), [dropin])

    def test_replaces_symlink_without_touching_target(self):
        target = self.root / "target"
        target.write_text("keep")
        os.chmod(target, 0o666)
        folder = self.root / "snapper-timeline.timer.d"
        folder.mkdir()
        dropin = folder / "zz-redfox.conf"
        dropin.symlink_to(target)
        with unittest.mock.patch.object(rs, "DROPIN", dropin):
            rs.write_dropin("[Timer]\nOnCalendar=hourly\n")
        self.assertFalse(dropin.is_symlink())
        self.assertEqual(dropin.read_text(), "[Timer]\nOnCalendar=hourly\n")
        self.assertEqual(stat.S_IMODE(dropin.stat().st_mode), 0o644)
        self.assertEqual(target.read_text(), "keep")
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o666)
        self.assertEqual(list(folder.iterdir()), [dropin])

    def test_refuses_symlink_folder(self):
        real_dir = self.root / "real"
        real_dir.mkdir()
        for link_target in (real_dir, self.root / "nowhere"):
            link_dir = self.root / f"link-{link_target.name}"
            link_dir.symlink_to(link_target)
            dropin = link_dir / "zz-redfox.conf"
            with unittest.mock.patch.object(rs, "DROPIN", dropin):
                with self.assertRaises(rs.Problem):
                    rs.write_dropin("[Timer]\n")
            self.assertTrue(link_dir.is_symlink())
        self.assertEqual(list(real_dir.iterdir()), [])

    def test_failed_write_keeps_old_file_and_leaves_no_temp(self):
        folder = self.root / "snapper-timeline.timer.d"
        folder.mkdir()
        dropin = folder / "zz-redfox.conf"
        dropin.write_text("original\n")
        for attr in ("fsync", "replace"):
            with unittest.mock.patch.object(rs, "DROPIN", dropin), \
                    unittest.mock.patch.object(rs.os, attr,
                                               side_effect=OSError(errno.ENOSPC, "no space")):
                with self.assertRaises(OSError):
                    rs.write_dropin("partial\n")
            self.assertEqual(dropin.read_text(), "original\n", attr)
            self.assertEqual(list(folder.iterdir()), [dropin], attr)


class TestStatus(HelperCase):
    def status(self, pc):
        code, out, _err = self.do(pc, "status")
        self.assertEqual(code, 0)
        self.assertEqual(self.changed(pc), [])
        return json.loads(out)

    def test_ready(self):
        data = self.status(FakeComputer(
            {"root": "/var/home"}, {**READY, "TIMELINE_LIMIT_MONTHLY": "2-6"},
            enabled=[rs.TIMELINE], calendar="*-*-* 03:00:00",
            snapshots=[{"number": 0, "date": "", "description": "current"},
                       {"number": 4, "date": "2026-12-22 03:00:01", "description": "timeline"}]))
        self.assertEqual((data["state"], data["on"], data["every"]), ("ready", True, "night"))
        self.assertEqual(data["keep"]["monthly"], 6)
        self.assertEqual(data["snapshots"], [{"number": 4, "date": "2026-12-22 03:00:01",
                                              "description": "timeline"}])

    def test_off_when_either_half_is(self):
        self.assertFalse(self.status(FakeComputer({"root": "/var/home"}, READY))["on"])
        self.assertFalse(self.status(FakeComputer(
            {"root": "/var/home"}, {**READY, "TIMELINE_CREATE": "no"},
            enabled=[rs.TIMELINE]))["on"])

    def test_schedules(self):
        for calendar, every in (("*-*-* *:00:00", "hour"), ("hourly", "hour"),
                                ("*-*-* 01:30:00", "night"), ("Mon *-*-* 03:00:00", "week"),
                                ("*-*-01 00:00:00", "other")):
            pc = FakeComputer({"root": "/var/home"}, READY, calendar=calendar)
            self.assertEqual(self.status(pc)["every"], every, calendar)

    def test_set_up_another_way_still_says_whats_true(self):
        one = [{"number": 1, "date": "2026-12-22 03:00:01", "description": "timeline"}]
        for configs in ({"root": "/var/home", "srv": "/srv"}, {"home": "/var/home"}):
            data = self.status(FakeComputer(configs, READY, enabled=[rs.TIMELINE], snapshots=one))
            self.assertEqual((data["state"], data["on"], len(data["snapshots"])),
                             ("elsewhere", True, 1))
        data = self.status(FakeComputer({"srv": "/srv"}, READY, enabled=[rs.TIMELINE], snapshots=one))
        self.assertEqual((data["on"], data["snapshots"]), (False, []))

    def test_other_states(self):
        self.assertEqual(self.status(FakeComputer(fstype="xfs"))["state"], "unavailable")
        self.assertEqual(self.status(FakeComputer())["state"], "new")
        self.assertEqual(self.status(FakeComputer({"srv": "/srv"}))["state"], "elsewhere")
        self.assertEqual(self.status(FakeComputer({"root": "/var/home", "srv": "/srv"}))["state"],
                         "elsewhere")
        self.assertEqual(self.status(FakeComputer({"root": "/"}))["state"], "elsewhere")
        self.assertEqual(self.status(FakeComputer({"home": "/var/home"}))["state"], "elsewhere")
        self.assertEqual(self.status(FakeComputer({"root": "/", "home": "/var/home"}))["state"],
                         "elsewhere")


class TestPermissions(unittest.TestCase):
    def test_only_reading_needs_no_password(self):
        text = POLICY.read_text()
        free = [a for a in re.findall(r"<action .*?</action>", text, re.S)
                if "<allow_active>yes</allow_active>" in a]
        self.assertEqual(len(free), 1)
        self.assertIn(">/usr/libexec/redfox-snapshots-status</annotate>", free[0])
        self.assertIn(">/usr/libexec/redfox-snapshots</annotate>", text)

    def test_the_reader_takes_no_arguments(self):
        done = subprocess.run(["bash", "-p", str(STATUS_HELPER), "off"], capture_output=True, text=True)
        self.assertEqual(done.returncode, 2)
        self.assertTrue(STATUS_HELPER.read_text().rstrip().endswith(
            "exec /usr/libexec/redfox-snapshots status"))

    def test_both_can_run(self):
        for helper in (HELPER, STATUS_HELPER):
            self.assertTrue(os.access(helper, os.X_OK), helper)


class TestProfiles(unittest.TestCase):
    def test_matt_and_normie_only(self):
        text = JUSTFILE.read_text()
        for profile, wanted in (("matt", True), ("normie", True), ("dewy", False), ("fedora", False)):
            steps = re.search(rf"^configure-{profile}:(.*)$", text, re.M)[1].split()
            self.assertEqual("enable-snapshots" in steps, wanted, profile)
        self.assertIn("sudo /usr/libexec/redfox-snapshots on --if-new", text)


@unittest.skipIf(backups is None, "RedFox Hub's libraries aren't here")
class TestHub(unittest.TestCase):
    STATUS = {"every": "night", "snapshots": [{"number": 1}],
              "keep": {"hourly": 0, "daily": 7, "weekly": 4, "monthly": 0}}

    def test_only_what_changed_is_sent(self):
        keep = self.STATUS["keep"]
        self.assertEqual(backups.changes(self.STATUS, "night", keep), [])
        self.assertEqual(backups.changes(self.STATUS, "hour", {**keep, "hourly": 24}),
                         ["--every", "hour", "--hourly", "24"])
        self.assertEqual(backups.changes(self.STATUS, None, {**keep, "daily": 3}), ["--daily", "3"])

    def test_asks_before_keeping_fewer(self):
        keep = self.STATUS["keep"]
        self.assertTrue(backups.keeps_fewer(self.STATUS, {**keep, "daily": 3}))
        self.assertFalse(backups.keeps_fewer(self.STATUS, {**keep, "daily": 9}))
        self.assertFalse(backups.keeps_fewer({**self.STATUS, "snapshots": []}, {**keep, "daily": 3}))

    def test_dates(self):
        with unittest.mock.patch.object(backups.updates, "twelve_hour", lambda: False):
            self.assertEqual(backups.when("2026-12-22 03:00:01"), "Tuesday, 22 December 2026, 03:00")
        self.assertEqual(backups.when("whenever"), "whenever")

    def test_hubs_choices_are_the_helpers(self):
        self.assertEqual([e for e, _name in backups.EVERY], list(rs.SCHEDULES))
        self.assertEqual(tuple(k for k, _title in backups.KEEP), rs.SETTABLE)
        self.assertEqual(backups.MOST, rs.MOST)

    def test_elsewhere_text_fits_another_config_for_home(self):
        text = backups.CANT["elsewhere"]
        self.assertIn("Btrfs Assistant", text)
        self.assertNotIn("another folder", text.lower())


if __name__ == "__main__":
    unittest.main()
