"""The hour automatic updates run: /usr/libexec/redfox-updates-auto writes and deletes the
uupd.timer drop-in, and redfox-updates validates the hour and reports it."""

import contextlib
import importlib.machinery
import json
import importlib.util
import io
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
import unittest.mock
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HELPER = ROOT / "files/system/usr/libexec/redfox-updates-auto"
CLI = ROOT / "files/system/usr/bin/redfox-updates"
SETTINGS = ROOT / "files/system/usr/share/ublue-os/topgrade.toml"


def load_cli(dropin_dir):
    with unittest.mock.patch.dict(os.environ, {"REDFOX_UUPD_DROPIN_DIR": str(dropin_dir)}):
        loader = importlib.machinery.SourceFileLoader("redfox_updates", str(CLI))
        spec = importlib.util.spec_from_loader("redfox_updates", loader)
        module = importlib.util.module_from_spec(spec)
        loader.exec_module(module)
    return module


class Helper(unittest.TestCase):
    """The root helper, with a stand-in systemctl that records its arguments."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.dropin_dir = self.tmp / "uupd.timer.d"
        self.calls = self.tmp / "calls"
        self.systemctl = self.tmp / "systemctl"
        self.systemctl.write_text(f'#!/usr/bin/bash\necho "$*" >> "{self.calls}"\n')
        self.systemctl.chmod(0o755)

    def tearDown(self):
        subprocess.run(["rm", "-rf", "--", str(self.tmp)], check=True)

    def run_helper(self, *args):
        env = dict(os.environ, REDFOX_UUPD_DROPIN_DIR=str(self.dropin_dir),
                   REDFOX_SYSTEMCTL=str(self.systemctl))
        res = subprocess.run(["bash", str(HELPER), *args], env=env, capture_output=True, text=True)
        calls = self.calls.read_text().splitlines() if self.calls.exists() else []
        return res.returncode, calls

    def dropin(self):
        return self.dropin_dir / "50-redfox-time.conf"

    def test_an_hour_writes_the_dropin_and_recomputes_the_timer(self):
        code, calls = self.run_helper("at", "21:00")
        self.assertEqual(code, 0)
        lines = self.dropin().read_text().splitlines()
        self.assertIn("[Timer]", lines)
        # The empty OnCalendar= clears the base image's 04:00 before setting the new hour
        self.assertEqual(lines[lines.index("OnCalendar="):], ["OnCalendar=", "OnCalendar=*-*-* 21:00:00"])
        self.assertEqual(calls, ["daemon-reload", "try-restart uupd.timer"])
        self.assertEqual([p.name for p in self.dropin_dir.iterdir()], ["50-redfox-time.conf"])

    def test_default_deletes_it_round_trip(self):
        self.run_helper("at", "21:00")
        self.run_helper("at", "07:00")
        self.assertIn("OnCalendar=*-*-* 07:00:00", self.dropin().read_text())
        code, calls = self.run_helper("at", "default")
        self.assertEqual(code, 0)
        self.assertFalse(self.dropin().exists())
        self.assertFalse(self.dropin_dir.exists())
        self.assertEqual(calls[-2:], ["daemon-reload", "try-restart uupd.timer"])

    def test_default_with_nothing_set_is_fine(self):
        code, _ = self.run_helper("at", "default")
        self.assertEqual(code, 0)
        self.assertFalse(self.dropin().exists())

    def test_only_whole_hours(self):
        for bad in ("21:30", "24:00", "9:00", "21", "", "21:00:00", "../x", "21:00\nOnCalendar=*"):
            with self.subTest(bad=bad):
                code, calls = self.run_helper("at", bad)
                self.assertEqual(code, 2)
                self.assertFalse(self.dropin().exists())
                self.assertEqual(calls, [])

    def test_on_and_off_are_unchanged(self):
        self.assertEqual(self.run_helper("on"), (0, ["enable --now uupd.timer"]))
        self.assertEqual(self.run_helper("off")[1][-1], "disable --now uupd.timer")


class Cli(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.ru = load_cli(self.tmp)

    def tearDown(self):
        subprocess.run(["rm", "-rf", "--", str(self.tmp)], check=True)

    def main(self, *argv):
        with unittest.mock.patch("sys.argv", ["redfox-updates", *argv]), \
                unittest.mock.patch.object(self.ru.os, "geteuid", return_value=1000), \
                unittest.mock.patch.object(self.ru.subprocess, "call", return_value=0) as call:
            code = self.ru.main()
        return code, [c.args[0] for c in call.call_args_list]

    def test_at_goes_through_pkexec(self):
        self.assertEqual(self.main("auto", "at", "21:00"),
                         (0, [["pkexec", "/usr/libexec/redfox-updates-auto", "at", "21:00"]]))
        self.assertEqual(self.main("auto", "at", "default")[1][0][-1], "default")

    def test_a_bad_hour_asks_for_no_password(self):
        for bad in ("21:30", "9:00", "noon"):
            with self.subTest(bad=bad):
                self.assertEqual(self.main("auto", "at", bad), (2, []))
        self.assertEqual(self.main("auto", "at"), (2, []))

    def test_on_and_off_take_no_hour(self):
        self.assertEqual(self.main("auto", "on"),
                         (0, [["pkexec", "/usr/libexec/redfox-updates-auto", "on"]]))
        with self.assertRaises(SystemExit):
            self.main("auto", "on", "21:00")

    def test_calendar_time(self):
        ct = self.ru.calendar_time
        self.assertEqual(ct("{ OnCalendar=*-*-* 21:00:00 ; next_elapse=Fri 2026-11-13 21:00:00 EST }"), "21:00")
        self.assertEqual(ct("{ OnCalendar=*-*-* 04:00:00 ; next_elapse=Sat 2026-11-14 04:00:00 EST }"), "04:00")
        self.assertIsNone(ct(""))

    def status_with(self, calendar):
        def props(unit, *names):
            if unit == "uupd.timer":
                return {"UnitFileState": "enabled", "TimersCalendar": calendar}
            return {}
        with unittest.mock.patch.object(self.ru, "unit_props", side_effect=props), \
                unittest.mock.patch.object(self.ru, "sh", return_value=(1, "")):
            return self.ru.status()["auto"]

    def test_status_reports_the_hour_and_whether_it_was_chosen(self):
        auto = self.status_with("{ OnCalendar=*-*-* 04:00:00 ; next_elapse=n/a }")
        self.assertEqual((auto["at"], auto["at_default"]), ("04:00", True))
        (self.tmp / "50-redfox-time.conf").write_text("[Timer]\nOnCalendar=\nOnCalendar=*-*-* 21:00:00\n")
        auto = self.status_with("{ OnCalendar=*-*-* 21:00:00 ; next_elapse=n/a }")
        self.assertEqual((auto["at"], auto["at_default"]), ("21:00", False))


def job(ts, msg_id, job_type, result=None):
    """One journal record for uupd.service's start or stop job, as journalctl -o json prints it."""
    record = {"__REALTIME_TIMESTAMP": str(ts * 1_000_000), "MESSAGE_ID": msg_id, "JOB_TYPE": job_type}
    if result:
        record["JOB_RESULT"] = result
    return json.dumps(record)


STARTING = "7d4958e842da4a758f6c1cdc7b36dcc5"
FINISHED = "39f53479d3a045ac8e11786248231fbf"
STOPPED = "9d1aaa27d60140bd96365438aad20286"


class LastRun(unittest.TestCase):
    """"Last Automatic Update" survives the timer being turned off and restarts."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        with unittest.mock.patch.dict(os.environ, {"REDFOX_UUPD_STAMP": str(self.tmp / "stamp")}):
            self.ru = load_cli(self.tmp)

    def tearDown(self):
        subprocess.run(["rm", "-rf", "--", str(self.tmp)], check=True)

    def test_journal_runs(self):
        runs = self.ru.journal_runs
        ok = [job(100, STARTING, "start"), job(160, FINISHED, "start", "done")]
        self.assertEqual(runs("\n".join(ok)), (160, "success"))
        # Cut off by a shutdown: the stop job comes before any Finished
        cut = ok + [job(500, STARTING, "start"), job(540, STOPPED, "stop", "done")]
        self.assertEqual(runs("\n".join(cut)), (540, "failed"))
        # Failed to start, then a run still going: the last finished one counts
        failed = ok + [job(600, STARTING, "start"), job(610, "other", "start", "failed"),
                       job(700, STARTING, "start")]
        self.assertEqual(runs("\n".join(failed)), (610, "failed"))
        # Other unit messages (no JOB_TYPE) and junk are ignored; nothing at all is None
        noise = [json.dumps({"__REALTIME_TIMESTAMP": "1", "MESSAGE": "x"}), "not json"] + ok
        self.assertEqual(runs("\n".join(noise)), (160, "success"))
        self.assertIsNone(runs(""))
        self.assertIsNone(runs(job(700, STARTING, "start")))

    def last(self, service, timer, journal=""):
        with unittest.mock.patch.object(self.ru, "sh", return_value=(0, journal)):
            return self.ru.last_auto_run(service, timer)

    def test_this_boot_first_then_the_journal_then_the_stamp(self):
        journal = "\n".join([job(100, STARTING, "start"), job(160, FINISHED, "start", "done")])
        self.assertEqual(self.last({"ExecMainExitTimestamp": "@900", "Result": "success"}, {}, journal),
                         (900, "success"))
        # Timer off and a restart since: no exit time, no LastTrigger, but the journal has it
        self.assertEqual(self.last({"Result": "success"}, {"LastTriggerUSec": ""}, journal), (160, "success"))
        # Journal unreadable (not an admin): when the timer last fired, from its stamp file
        (self.tmp / "stamp").touch()
        os.utime(self.tmp / "stamp", (1_700_000_000, 1_700_000_000))
        self.assertEqual(self.last({}, {}), (1_700_000_000, None))
        self.assertEqual(self.last({}, {"LastTriggerUSec": "@1800000000"}), (1_800_000_000, None))
        # Truly never: no run, no journal, no stamp
        (self.tmp / "stamp").unlink()
        self.assertEqual(self.last({}, {}), (None, None))

    def test_the_journal_query_asks_only_for_job_records(self):
        # So a run that logs thousands of lines can't push its "Starting" record out of reach
        with unittest.mock.patch.object(self.ru, "sh", return_value=(0, "")) as sh:
            self.ru.last_auto_run({}, {})
        argv = sh.call_args.args
        self.assertEqual(argv[0], "journalctl")
        self.assertIn("UNIT=uupd.service", argv)
        self.assertIn("JOB_TYPE=start", argv)
        self.assertIn("JOB_TYPE=stop", argv)
        self.assertNotIn("-u", argv)


class UpdateNow(unittest.TestCase):
    """What `redfox-updates now` says at the end, with a stand-in topgrade."""

    def run_now(self, rc, restart_for):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        cli = load_cli(tmp.name)
        cli.STATE_DIR = Path(tmp.name)
        cli.LAST_MANUAL = cli.STATE_DIR / "last-update-now.json"
        cli.status = lambda: {"restart_pending": bool(restart_for), "restart_for": restart_for}
        out = io.StringIO()
        with unittest.mock.patch.object(cli.subprocess, "call", return_value=rc) as call, \
                contextlib.redirect_stdout(out):
            self.assertEqual(cli.update_now(), rc)
        self.assertEqual(json.loads(cli.LAST_MANUAL.read_text())["ok"], rc == 0)
        self.assertEqual(call.call_args.kwargs["env"]["TOPGRADE_SKIP_BRKC_NOTIFY"], "true")
        return out.getvalue()

    def test_a_failure_is_said_even_when_an_earlier_update_waits(self):
        out = self.run_now(1, "update")
        self.assertIn("finished with problems (topgrade exit status 1)", out)
        self.assertIn("A new system is ready: restart to start it.", out)
        self.assertNotIn("Update finished.", out)

    def test_a_failure_with_nothing_waiting(self):
        for waiting in (None, "rollback"):
            with self.subTest(waiting=waiting):
                out = self.run_now(1, waiting)
                self.assertIn("finished with problems", out)
                self.assertNotIn("new system", out)

    def test_one_that_is_cut_off_counts_as_not_finished(self):
        # A stand-in topgrade that never ends, stopped the way a shutdown or Ctrl+C does it
        # (the whole group), or without any warning.
        for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGKILL):
            with self.subTest(sig=sig), tempfile.TemporaryDirectory() as tmp:
                tmp = Path(tmp)
                (tmp / "topgrade").write_text("#!/usr/bin/bash\nexec sleep 60\n")
                (tmp / "topgrade").chmod(0o755)
                record = tmp / "redfox/last-update-now.json"
                record.parent.mkdir()
                record.write_text('{"started": 1, "finished": 2, "ok": true}')
                run = subprocess.Popen(
                    [sys.executable, "-c",
                     "import sys\ncli = {'__name__': 'cli'}\nexec(open(sys.argv[1]).read(), cli)\n"
                     "cli['RECORD_EVERY'] = 0.2\ncli['update_now']()", str(CLI)],
                    env=dict(os.environ, PATH=f"{tmp}:{os.environ['PATH']}", XDG_STATE_HOME=str(tmp)),
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
                until = time.monotonic() + 20
                while time.monotonic() < until:
                    now = json.loads(record.read_text())
                    if now["started"] > 1 and now["finished"] > now["started"]:
                        break
                    time.sleep(0.1)
                os.killpg(run.pid, sig)
                self.assertNotEqual(run.wait(timeout=10), 0)
                left = json.loads(record.read_text())
                self.assertFalse(left["ok"])
                # The time moved along while it ran
                self.assertGreater(left["finished"], left["started"])

    def test_success(self):
        self.assertIn("Update finished. Restart to start the new system.", self.run_now(0, "update"))
        self.assertIn("Everything is up to date.", self.run_now(0, None))


@unittest.skipIf(shutil.which("topgrade") is None, "topgrade isn't here")
class TopgradeSettings(unittest.TestCase):
    """The image build's check of topgrade.toml, with the real topgrade (a dry run)."""

    def check(self, text):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "topgrade.toml"
            path.write_text(text)
            return subprocess.run(["bash", str(ROOT / "files/scripts/check-topgrade-settings.sh"), str(path)],
                                  capture_output=True, text=True)

    def test_the_settings_are_accepted(self):
        res = self.check(SETTINGS.read_text())
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)

    def test_an_unknown_setting_fails(self):
        res = self.check(SETTINGS.read_text().replace("[misc]\n", "[misc]\nno_such_setting = true\n"))
        self.assertEqual(res.returncode, 1)
        self.assertIn("no_such_setting", res.stdout)


class HourLabels(unittest.TestCase):
    """The "Update At" labels in RedFox Hub."""

    @classmethod
    def setUpClass(cls):
        try:
            import gi
            gi.require_version("Gtk", "4.0")
            gi.require_version("Adw", "1")
            import sys
            sys.path.insert(0, str(ROOT / "files/hub/src"))
            from redfox_hub import updates
        except (ImportError, ValueError) as error:
            raise unittest.SkipTest(f"RedFox Hub's libraries aren't here: {error}")
        cls.updates = updates

    def test_24_hour(self):
        self.assertEqual(self.updates.hour_label("default", False), "4:00 (Default)")
        self.assertEqual(self.updates.hour_label("21:00", False), "21:00")

    def test_12_hour_without_am_pm_words_in_the_language(self):
        real = self.updates.time.strftime

        def no_am_pm(fmt, t):
            return "" if fmt == "%p" else real(fmt, t)

        with unittest.mock.patch.object(self.updates.time, "strftime", side_effect=no_am_pm):
            self.assertEqual(self.updates.hour_label("04:00", True), "4:00 AM")
            self.assertEqual(self.updates.hour_label("16:00", True), "4:00 PM")
            self.assertEqual(self.updates.hour_label("default", True), "4:00 AM (Default)")
        labels = self.updates.hour_labels()
        self.assertEqual(len(labels), 24)
        self.assertEqual(len(set(labels)), 24)


if __name__ == "__main__":
    unittest.main()
