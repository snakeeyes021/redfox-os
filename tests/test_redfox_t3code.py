import base64
import hashlib
import importlib.machinery
import importlib.util
import io
import json
import os
import tempfile
import unittest
import unittest.mock
from contextlib import redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "files" / "system" / "usr" / "libexec" / "redfox-t3code"

loader = importlib.machinery.SourceFileLoader("redfox_t3code", str(SCRIPT))
spec = importlib.util.spec_from_loader("redfox_t3code", loader)
t3 = importlib.util.module_from_spec(spec)
loader.exec_module(t3)

PAYLOAD = b"not really an AppImage"
DL = "https://github.com/pingdotgg/t3code/releases/download"


def release(tag, prerelease, published, files=None, digest=None, name=None):
    version = tag[1:]
    name = name or f"T3-Code-{version}-x86_64.AppImage"
    feed = "nightly-linux.yml" if "nightly" in tag else "latest-linux.yml"
    names = files if files is not None else [name, feed]
    return {
        "tag_name": tag, "prerelease": prerelease, "draft": False, "published_at": published,
        "assets": [{
            "name": n, "browser_download_url": f"{DL}/{tag}/{n}", "size": len(PAYLOAD),
            "digest": digest if n == name and digest is not None
            else "sha256:" + hashlib.sha256(PAYLOAD).hexdigest(),
        } for n in names],
    }


RELEASES = [
    release("v0.1.10-preview.20261111.4539", True, "2026-11-11T20:12:29Z",
            files=["T3-Code-0.1.10-preview.20261111.4539-x86_64.AppImage"]),
    release("v0.1.10-nightly.20261111.4529", True, "2026-11-11T15:48:32Z"),
    release("v0.1.9", False, "2026-11-11T11:33:49Z"),
    release("v0.1.9-nightly.20261111.4515", True, "2026-11-11T09:24:33Z"),
]


def feed_for(name, sha512=None):
    sha512 = sha512 or base64.b64encode(hashlib.sha512(PAYLOAD).digest()).decode()
    return f"version: x\nfiles:\n  - url: {name}\n    sha512: {sha512}\n".encode()


class TestRelease(unittest.TestCase):
    def test_nightly_skips_previews_and_stable(self):
        with unittest.mock.patch.object(t3, "fetch", return_value=json.dumps(RELEASES).encode()):
            rel, version = t3.newest_release("nightly")
        self.assertEqual(rel["tag_name"], "v0.1.10-nightly.20261111.4529")
        self.assertEqual(version, "0.1.10-nightly.20261111.4529")

    def test_stable_is_the_latest_release(self):
        with unittest.mock.patch.object(t3, "fetch", return_value=json.dumps(RELEASES[2]).encode()):
            rel, version = t3.newest_release("stable")
        self.assertEqual((rel["tag_name"], version), ("v0.1.9", "0.1.9"))

    def test_stable_refuses_a_prerelease(self):
        with unittest.mock.patch.object(t3, "fetch", return_value=json.dumps(RELEASES[1]).encode()), \
                self.assertRaises(SystemExit):
            t3.newest_release("stable")

    def test_asset_must_come_from_the_release(self):
        rel = release("v0.1.9", False, "x")
        rel["assets"][0]["browser_download_url"] = "https://example.com/T3-Code-0.1.9-x86_64.AppImage"
        with self.assertRaises(SystemExit):
            t3.asset(rel, "T3-Code-0.1.9-x86_64.AppImage")


class TestInstall(unittest.TestCase):
    def run_install(self, rel, feed, channel="stable", fail=None):
        """Install with GitHub, the download and Gear Lever faked; returns
        Gear Lever's calls and the exit (None if it finished). With fail, that
        Gear Lever command fails."""
        calls = []

        def fake_fetch(url, accept=None):
            if url.endswith("/releases/latest") or "/releases?" in url:
                return json.dumps(rel if url.endswith("latest") else [rel]).encode()
            return feed

        def fake_urlopen(req, timeout=None):
            return io.BytesIO(PAYLOAD)

        def fake_gearlever(*args, check=True):
            calls.append(args)
            if args[0] == fail and check:
                raise SystemExit(f"redfox-t3code: Gear Lever failed: {fail}")
            res = unittest.mock.Mock(returncode=0)
            listed = [{"name": "T3 Code (Beta) (0.1.10-nightly.20261111.4529)", "path": "/home/u/AppImages/t3_code.appimage", "desktop_id": "t3_code.desktop"}]
            integrated = any(c[0] == "--integrate" for c in calls)
            res.stdout = json.dumps({"schema_version": 1, "installed": listed if integrated else []})
            return res

        with tempfile.TemporaryDirectory() as d, \
                unittest.mock.patch.dict(os.environ, {"XDG_STATE_HOME": d, "XDG_CACHE_HOME": d}), \
                unittest.mock.patch.object(t3, "fetch", fake_fetch), \
                unittest.mock.patch.object(t3.urllib.request, "urlopen", fake_urlopen), \
                unittest.mock.patch.object(t3, "gearlever", fake_gearlever), \
                unittest.mock.patch.object(t3, "ensure_gearlever"), \
                unittest.mock.patch.object(t3.os.path, "isfile", return_value=True), \
                redirect_stdout(io.StringIO()):
            try:
                t3.install(channel)
                code = None
            except SystemExit as e:
                code = e.code
            state = None
            if os.path.exists(os.path.join(d, "redfox", "t3code.json")):
                with open(os.path.join(d, "redfox", "t3code.json")) as f:
                    state = json.load(f)
            leftovers = [n for n in os.listdir(d) if n.startswith("redfox-t3code-")]
        return calls, code, state, leftovers

    def test_installs_and_follows_the_channel(self):
        rel = release("v0.1.10-nightly.20261111.4529", True, "x")
        calls, code, state, leftovers = self.run_install(
            rel, feed_for("T3-Code-0.1.10-nightly.20261111.4529-x86_64.AppImage"), "nightly")
        self.assertIsNone(code)
        self.assertEqual(leftovers, [])
        self.assertEqual(calls[1][0], "--integrate")
        self.assertEqual(calls[-1], (
            "--set-update-source", "/home/u/AppImages/t3_code.appimage", "--manager",
            "GithubUpdater", "repo=pingdotgg/t3code",
            "repo_filename=T3-Code-*[Nn]ightly*-x86_64.AppImage", "allow_prereleases=true"))
        self.assertEqual(state["channel"], "nightly")

    def test_installs_appimages_named_without_the_version(self):
        # From 0.1.10 the AppImage names leave the version out; the feed names the file.
        for tag, pre, name, channel in (
                ("v0.1.11", False, "T3-Code-x86_64.AppImage", "stable"),
                ("v0.1.12-nightly.20261123.5138", True, "T3-Code-Nightly-x86_64.AppImage", "nightly")):
            with self.subTest(name=name):
                rel = release(tag, pre, "x", name=name)
                calls, code, state, leftovers = self.run_install(rel, feed_for(name), channel)
                self.assertIsNone(code)
                self.assertEqual(leftovers, [])
                self.assertEqual(state["channel"], channel)
                self.assertTrue(any(c[0] == "--integrate" and c[1].endswith("/" + name) for c in calls))

    def test_a_feed_without_this_computers_appimage_runs_nothing(self):
        rel = release("v0.1.11", False, "x", name="T3-Code-arm64.AppImage")
        calls, code, _state, _left = self.run_install(rel, feed_for("T3-Code-arm64.AppImage"))
        self.assertIn("has no x86_64 AppImage", str(code))
        self.assertFalse(any(c[0] == "--integrate" for c in calls))

    def test_wrong_feed_checksum_runs_nothing(self):
        rel = release("v0.1.9", False, "x")
        calls, code, state, leftovers = self.run_install(
            rel, feed_for("T3-Code-0.1.9-x86_64.AppImage", sha512="AAAA"))
        self.assertIn("checksums", str(code))
        self.assertFalse(any(c[0] == "--integrate" for c in calls))
        self.assertIsNone(state)
        self.assertEqual(leftovers, [])

    def test_wrong_github_digest_runs_nothing(self):
        rel = release("v0.1.9", False, "x", digest="sha256:" + "0" * 64)
        calls, code, _state, _left = self.run_install(rel, feed_for("T3-Code-0.1.9-x86_64.AppImage"))
        self.assertIn("checksums", str(code))
        self.assertFalse(any(c[0] == "--integrate" for c in calls))

    def test_missing_checksum_runs_nothing(self):
        rel = release("v0.1.9", False, "x")
        calls, code, _state, _left = self.run_install(
            rel, b"version: x\nfiles:\n  - url: T3-Code-0.1.9-x86_64.AppImage\n")
        self.assertIn("no checksum", str(code))
        self.assertFalse(any(c[0] == "--integrate" for c in calls))

    def test_a_feed_that_isnt_one_runs_nothing(self):
        rel = release("v0.1.9", False, "x")
        for feed in (b"", b"just text\n", b"files: nope\n", b"- a\n- b\n"):
            with self.subTest(feed=feed):
                calls, code, _state, _left = self.run_install(rel, feed)
                self.assertIn("isn't an update feed", str(code))
                self.assertFalse(any(c[0] == "--integrate" for c in calls))

    def test_a_download_bigger_than_the_release_says_stops(self):
        rel = release("v0.1.9", False, "x")
        rel["assets"][0]["size"] = len(PAYLOAD) - 5
        calls, code, state, leftovers = self.run_install(rel, feed_for("T3-Code-0.1.9-x86_64.AppImage"))
        self.assertIn("bigger than the release says", str(code))
        self.assertFalse(any(c[0] == "--integrate" for c in calls))
        self.assertIsNone(state)
        self.assertEqual(leftovers, [])

    def test_a_failed_update_source_takes_the_new_copy_out_again(self):
        rel = release("v0.1.9", False, "x")
        calls, code, state, _left = self.run_install(
            rel, feed_for("T3-Code-0.1.9-x86_64.AppImage"), fail="--set-update-source")
        self.assertIn("--set-update-source", str(code))
        self.assertEqual(calls[-1], ("--remove", "/home/u/AppImages/t3_code.appimage", "--yes"))
        self.assertIsNone(state)

    def test_network_and_answer_errors_are_one_line(self):
        cases = [(t3.urllib.error.URLError("no route"), "couldn't reach GitHub"),
                 (TimeoutError("timed out"), "couldn't reach GitHub"),
                 (ValueError("bad json"), "wasn't what was expected")]
        for error, text in cases:
            with self.subTest(error=error), \
                    unittest.mock.patch.object(t3, "install", side_effect=error), \
                    self.assertRaises(SystemExit) as raised:
                t3.main(["install"])
            self.assertIn(text, str(raised.exception.code))


class TestUpdatePatterns(unittest.TestCase):
    """What Gear Lever looks for, with T3 Code's AppImage names old and new (fnmatch, as Gear Lever)."""

    def test_patterns_match_old_and_new_names(self):
        import fnmatch
        stable, nightly = t3.update_pattern("stable", "x86_64"), t3.update_pattern("nightly", "x86_64")
        for name in ("T3-Code-x86_64.AppImage", "T3-Code-0.1.9-x86_64.AppImage"):
            self.assertTrue(fnmatch.fnmatchcase(name, stable), name)
        for name in ("T3-Code-Nightly-x86_64.AppImage",
                     "T3-Code-0.1.10-nightly.20261111.4529-x86_64.AppImage"):
            self.assertTrue(fnmatch.fnmatchcase(name, nightly), name)
        for name in ("T3-Code-x86_64.AppImage", "T3-Code-arm64.AppImage",
                     "T3-Code-0.1.10-preview.20261111.4539-x86_64.AppImage",
                     "T3-Code-Nightly-arm64.AppImage"):
            self.assertFalse(fnmatch.fnmatchcase(name, nightly), name)
        self.assertFalse(fnmatch.fnmatchcase("T3-Code-arm64.AppImage", stable))
        # The old patterns are the ones that stopped matching their channel's new name.
        new_names = {"stable": "T3-Code-x86_64.AppImage", "nightly": "T3-Code-Nightly-x86_64.AppImage"}
        for old, channel in t3.old_update_patterns("x86_64").items():
            self.assertFalse(fnmatch.fnmatchcase(new_names[channel], old), old)


class TestRepair(unittest.TestCase):
    """`repair` fixes only the update settings `install` set with the old names."""

    def run_repair(self, sections):
        with tempfile.TemporaryDirectory() as d:
            appimage = Path(d) / "t3_code_beta.appimage"
            appimage.write_bytes(PAYLOAD)
            conf = Path(d) / "gearlever.conf"
            text = "[DEFAULT]\nfetch-updates-in-background = no\n\n"
            for i, (repo, pattern) in enumerate(sections):
                text += (f"[app.{i}]\nfile_path = {appimage}\n\n[app.{i}.update_manager]\n"
                         f"allow_prereleases = False\nrepo = {repo}\nrepo_filename = {pattern}\n"
                         "manager = GithubUpdater\n\n")
            conf.write_text(text)
            calls = []
            with unittest.mock.patch.object(t3, "gearlever_config", return_value=str(conf)), \
                    unittest.mock.patch.object(t3.platform, "machine", return_value="x86_64"), \
                    unittest.mock.patch.object(t3, "gearlever", lambda *a, check=True: calls.append(a)), \
                    redirect_stdout(io.StringIO()):
                self.assertEqual(t3.main(["repair"]), 0)
            return [next(a for a in c if a.startswith("repo_filename=")) for c in calls]

    def test_old_patterns_are_moved_to_the_new_ones(self):
        got = self.run_repair([("pingdotgg/t3code", "T3-Code-*-x86_64.AppImage")])
        self.assertEqual(got, ["repo_filename=T3-Code-*x86_64.AppImage"])
        got = self.run_repair([("pingdotgg/t3code", "T3-Code-*-nightly.*-x86_64.AppImage")])
        self.assertEqual(got, ["repo_filename=T3-Code-*[Nn]ightly*-x86_64.AppImage"])

    def test_settings_made_by_hand_and_other_apps_are_left_alone(self):
        self.assertEqual(self.run_repair([
            ("pingdotgg/t3code", "T3-Code-x86_64.AppImage"),
            ("someone/else", "T3-Code-*-x86_64.AppImage"),
        ]), [])

    def test_no_gear_lever_settings_is_fine(self):
        with unittest.mock.patch.object(t3, "gearlever_config", return_value="/nonexistent/gearlever.conf"), \
                unittest.mock.patch.object(t3, "gearlever") as gl:
            self.assertEqual(t3.main(["repair"]), 0)
        gl.assert_not_called()


class TestRemove(unittest.TestCase):
    def test_url_handler_goes_only_with_its_appimage(self):
        with tempfile.TemporaryDirectory() as d, \
                unittest.mock.patch.dict(os.environ, {"XDG_DATA_HOME": d}), \
                unittest.mock.patch.object(t3.shutil, "which", return_value=None):
            apps = Path(d) / "applications"
            apps.mkdir()
            entry = apps / t3.T3_DESKTOP_ENTRY
            entry.write_text("[Desktop Entry]\nExec=/home/u/AppImages/t3_code_beta.appimage %U\n")
            t3.remove_url_handler(["/home/u/AppImages/t3_code_nightly.appimage"])
            self.assertTrue(entry.exists())
            t3.remove_url_handler(["/home/u/AppImages/t3_code_beta.appimage"])
            self.assertFalse(entry.exists())


class TestInstalledByHand(unittest.TestCase):
    """T3 Code added through Gear Lever by hand (no RedFox state) still counts as installed."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp))
        self.apps = self.tmp / "data" / "applications"
        self.apps.mkdir(parents=True)
        self.appimage = self.tmp / "AppImages" / "t3_code_beta.appimage"
        self.appimage.parent.mkdir()
        self.appimage.write_bytes(b"not really an AppImage")
        env = {"XDG_DATA_HOME": str(self.tmp / "data"), "XDG_STATE_HOME": str(self.tmp / "state")}
        patch = unittest.mock.patch.dict(os.environ, env)
        patch.start()
        self.addCleanup(patch.stop)

    def entry(self, name, appimage_name, version="0.1.2", path=None):
        path = path or self.appimage
        (self.apps / name).write_text(
            "[Desktop Entry]\nType=Application\nName=T3 Code (Beta)\n"
            f"TryExec={path}\nExec={path} %U\n"
            + (f"X-AppImage-Version={version}\nX-AppImage-Name={appimage_name}\n" if appimage_name else ""))

    def run_main(self, command):
        out = io.StringIO()
        with redirect_stdout(out):
            code = t3.main([command])
        return code, out.getvalue().strip()

    def test_a_gear_lever_install_is_installed(self):
        self.entry("t3_code_beta.desktop", "T3 Code (Beta)")
        self.assertEqual(t3.gearlever_installs(), [{"path": str(self.appimage), "version": "0.1.2"}])
        self.assertEqual(self.run_main("check"), (0, ""))
        self.assertEqual(self.run_main("channel"), (0, "stable"))

    def test_a_nightly_one_is_on_the_nightly_channel(self):
        self.entry("t3.desktop", "T3 Code (Nightly)", version="0.1.3-nightly.20261113.4")
        self.assertEqual(self.run_main("channel"), (0, "nightly"))

    def test_not_installed_without_a_gear_lever_entry(self):
        # T3 Code's own hidden URL-handler entry has no X-AppImage-Name.
        self.entry("com.t3tools.T3Code.desktop", None)
        self.assertEqual(self.run_main("check"), (1, ""))

    def test_an_entry_whose_appimage_is_gone_does_not_count(self):
        self.entry("t3_code_beta.desktop", "T3 Code (Beta)", path=self.tmp / "AppImages" / "gone.appimage")
        self.assertEqual(self.run_main("check"), (1, ""))

    def test_other_apps_do_not_count(self):
        self.entry("other.desktop", "Another App")
        self.assertEqual(self.run_main("check"), (1, ""))


if __name__ == "__main__":
    unittest.main()
