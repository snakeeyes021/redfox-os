"""Running RedFoxOS's command-line tools for the app.

Hub is a front end: everything it changes goes through a command on the
host that also works in a terminal (redfox-updates, redfox-layout,
redfox-software, redfox-rollback-helper, gsettings, ...). Hub is part of
the image, so it runs them directly. Commands run in a worker thread;
callbacks come back on the GTK main loop.
"""

import codecs
import json
import os
import subprocess
import threading
import time

from gi.repository import GLib


# An app that stops with an error this soon after starting didn't open, in seconds.
OPENING = 15


def _env(own_language=False):
    """The commands Hub reads answer in English; an app it opens uses the person's language."""
    env = dict(os.environ)
    if not own_language:
        env["LC_ALL"] = "C.UTF-8"
    env.pop("PYTHONPATH", None)
    return env


def run(argv, on_done=None, on_line=None, on_partial=None, input_text=None,
        own_language=False):
    """Run argv in a thread.

    on_line(line) is called for each finished line of output (stdout and
    stderr together), on_done(returncode, output) once at the end. Progress
    bars redraw one line with carriage returns; on_partial(text) gets that
    line as it's redrawn (at most a few times a second), and None once it's
    finished. All callbacks run on the main loop. Returns the thread.
    input_text, if given, is written to the command's stdin (for secrets,
    which must never be arguments). own_language leaves the command's
    language alone, for one that people see (see open_app).
    """

    def worker():
        lines = []
        try:
            proc = subprocess.Popen(
                argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL if input_text is None else subprocess.PIPE,
                bufsize=0, env=_env(own_language))
        except OSError as error:
            message = f"Couldn't run {argv[0]}: {error.strerror}"
            if on_done:
                GLib.idle_add(on_done, 127, message)
            return
        if input_text is not None:
            try:
                proc.stdin.write(input_text.encode("utf-8"))
            except OSError:
                pass
            finally:
                proc.stdin.close()
        decoder = codecs.getincrementaldecoder("utf-8")("replace")
        pending = ""
        partial_shown = False
        last_partial = 0.0
        try:
            while True:
                chunk = os.read(proc.stdout.fileno(), 4096)
                if not chunk:
                    break
                pending += decoder.decode(chunk)
                *finished, pending = pending.split("\n")
                for line in finished:
                    # What's left after the last redraw is what the line says.
                    line = line.rstrip("\r").rsplit("\r", 1)[-1]
                    lines.append(line)
                    if partial_shown and on_partial:
                        GLib.idle_add(on_partial, None)
                        partial_shown = False
                    if on_line:
                        GLib.idle_add(on_line, line)
                if on_partial and "\r" in pending and time.monotonic() - last_partial > 0.25:
                    current = pending.rstrip("\r").rsplit("\r", 1)[-1]
                    if current.strip():
                        GLib.idle_add(on_partial, current)
                        partial_shown = True
                        last_partial = time.monotonic()
        except Exception as error:
            # Its output can't be read any more: stop it, reap it, and say so, so the page
            # waiting for it doesn't wait forever.
            # A child pkexec has made root can't be signalled from here (PermissionError):
            # report back anyway.
            try:
                proc.terminate()
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                try:
                    proc.kill()
                    proc.wait(timeout=10)
                except (OSError, subprocess.TimeoutExpired):
                    pass
            except OSError:
                pass
            if on_done:
                GLib.idle_add(on_done, proc.returncode or 1,
                              "\n".join(lines + [f"Stopped {argv[0]}: {error}"]))
            return
        finally:
            proc.stdout.close()
        if pending.strip():
            line = pending.rstrip("\r").rsplit("\r", 1)[-1]
            lines.append(line)
            if on_line:
                GLib.idle_add(on_line, line)
        if partial_shown and on_partial:
            GLib.idle_add(on_partial, None)
        proc.wait()
        if on_done:
            GLib.idle_add(on_done, proc.returncode, "\n".join(lines))

    thread = threading.Thread(target=worker, daemon=True)
    thread.start()
    return thread


def open_app(argv, on_failed=None):
    """Open an app, in the person's own language. on_failed() is called if it stops with an
    error straight away; one that stops later had opened."""
    started = time.monotonic()

    def done(returncode, _output):
        if on_failed and returncode != 0 and time.monotonic() - started < OPENING:
            on_failed()

    return run(argv, on_done=done, own_language=True)


def run_json(argv, on_done):
    """Run argv, parse its stdout as JSON and call on_done(data, error)."""

    def worker():
        try:
            proc = subprocess.run(
                argv, capture_output=True, text=True, stdin=subprocess.DEVNULL,
                env=_env(), timeout=120)
        except (OSError, subprocess.TimeoutExpired) as error:
            GLib.idle_add(on_done, None, str(error))
            return
        if proc.returncode != 0:
            message = (proc.stderr or proc.stdout).strip().splitlines()
            GLib.idle_add(on_done, None, message[-1] if message else
                          f"{argv[0]} failed ({proc.returncode})")
            return
        try:
            data = json.loads(proc.stdout)
        except ValueError as error:
            GLib.idle_add(on_done, None, f"{argv[0]}: bad output ({error})")
            return
        GLib.idle_add(on_done, data, None)

    threading.Thread(target=worker, daemon=True).start()


def run_events(argv, on_event, on_done=None):
    """Run a command that prints one JSON object per line (--json mode).

    Lines that aren't JSON are passed on as {"event": "log", "line": ...}.
    """

    def line(text):
        try:
            event = json.loads(text)
        except ValueError:
            event = {"event": "log", "line": text}
        if isinstance(event, dict):
            on_event(event)

    return run(argv, on_done=on_done, on_line=line)
