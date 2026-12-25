"""Storage's Backups group: the backups set up in Pika Backup, when each last ran
and its schedule. Each opens Pika Backup, which is where they're changed.

Hub only reads Pika Backup's own files, backup.json and history.json, and never
writes them. Their format is Pika Backup's to change, so anything Hub doesn't
recognise is a message that sends the person to Pika Backup."""

import datetime
import json
from pathlib import Path

from gi.repository import Adw, Gio, GLib, Gtk

from . import host, updates

APP = "org.gnome.World.PikaBackup"
FOLDER = Path.home() / ".var/app" / APP / "config/pika-backup"
FORMAT = 2   # the newest config_version this can read
# Pika Backup's own D-Bus service (it starts Pika Backup when it isn't running).
API_NAME, API_PATH, API = f"{APP}.Api", "/" + APP.replace(".", "/"), f"{APP}1"
WHAT = ("Copies your files to another drive or a server. Useful if something ever happens to "
        "the disk itself.")
CANT_READ = "Hub couldn't read your backups. Open Pika Backup to see them."
DAYS = {"Mon": "Monday", "Tue": "Tuesday", "Wed": "Wednesday", "Thu": "Thursday",
        "Fri": "Friday", "Sat": "Saturday", "Sun": "Sunday"}


class Unknown(Exception):
    """The files aren't there to be read, or not in a format Hub knows."""


def read(path, kind):
    """The file's JSON, empty if there's no file."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return kind()
    except (OSError, ValueError, RecursionError) as error:
        raise Unknown(str(error)) from error
    if not isinstance(data, kind):
        raise Unknown(f"{path.name} isn't a {kind.__name__}")
    return data


def check_format(entry):
    version = entry.get("config_version", FORMAT)
    if not isinstance(version, int) or version > FORMAT:
        raise Unknown(f"format {version}")


def name(backup):
    """What Pika Backup calls it: its title, or the drive's name."""
    title = (backup.get("title") or "").strip()
    if title:
        return title
    repo = backup["repo"]
    if repo["type"] == "Remote":
        return "Remote Location"
    return repo.get("mount_name") or repo.get("drive_name") or "Backup"


def schedule(backup):
    """Its schedule in words."""
    plan = backup.get("schedule") or {}
    if not plan.get("enabled"):
        return "No schedule"
    often = plan["frequency"]
    if often == "Hourly":
        return "Every hour"
    (kind, detail), = often.items()
    if kind == "Daily":
        at = datetime.time.fromisoformat(detail["preferred_time"])
        return f"Every day at {at.strftime(updates.clock())}"
    if kind == "Weekly":
        return f"Every {DAYS[detail['preferred_weekday']]}"
    if kind == "Monthly":
        return f"Every month, on day {int(detail['preferred_day'])}"
    raise Unknown(f"frequency {kind}")


def moment(run):
    return datetime.datetime.fromisoformat(run["end"]).timestamp()


def last_ran(history):
    """When it last finished, and whether the last try didn't."""
    check_format(history)
    done, tries = history.get("last_completed"), history.get("run") or []
    text = (f"Last backup: {updates.when(moment(done), capital=False)}" if done
            else "No backup yet")
    if tries and "Completed" not in tries[0]["outcome"]:
        text += f". The last try, {updates.when(moment(tries[0]), capital=False)}, didn't finish."
    return text


# What reading a file with other contents than expected can raise.
ODD = (Unknown, AttributeError, KeyError, TypeError, ValueError, OverflowError, OSError)


def backups(folder=None):
    """The backups set up in Pika Backup: [{"id", "name", "last", "schedule"}]. Raises Unknown
    when the list can't be read. A history that can't be is only said so."""
    folder = folder or FOLDER
    found = []
    try:
        for backup in read(folder / "backup.json", list):
            check_format(backup)
            if not isinstance(backup["id"], str):
                raise Unknown("id")
            title = str(name(backup))
            (backup["id"] + title).encode()   # broken characters can't be shown
            found.append({"id": backup["id"], "name": title,
                          "schedule": schedule(backup)})
    except ODD as error:
        raise Unknown(str(error)) from error
    try:
        histories = read(folder / "history.json", dict)
    except Unknown:
        histories = None
    for backup in found:
        try:
            if histories is None:
                raise Unknown("history")
            backup["last"] = last_ran(histories.get(backup["id"]) or {})
        except ODD:
            backup["last"] = "Hub couldn't read when it last ran"
    return found


class PikaGroup(Adw.PreferencesGroup):
    def __init__(self, window):
        super().__init__(title="Backups", visible=False)
        self.window = window
        self.rows = []
        self.installed = False
        self.showing = None
        self.app_row = Adw.ActionRow(title="Pika Backup", activatable=True)
        self.app_icon = Gtk.Image()
        self.app_row.add_suffix(self.app_icon)
        self.app_row.connect("activated", self._on_app)
        self.add(self.app_row)
        window.connect("notify::is-active", self._on_window_active)

    def load(self):
        host.run(["flatpak", "info", APP], on_done=lambda code, _out: self._show(code == 0))

    def _on_window_active(self, window, _param):
        if window.is_active() and self.get_mapped():
            self.load()

    def _show(self, installed):
        self.installed = installed
        found, text = [], f"{WHAT} Get it in Software."
        if installed:
            try:
                found = backups()
                text = "Add a backup, or get files back" if found else f"{WHAT} None set up."
            except Unknown:
                text = CANT_READ
        # Hub coming back to the front reads this again. New rows then would take the place
        # of one that's just being clicked, so they're only made when something changed.
        if self.showing == (installed, found, text):
            return
        self.showing = (installed, found, text)
        for row in self.rows:
            self.remove(row)
        self.rows = []
        self.app_row.set_subtitle(text)
        self.app_icon.set_from_icon_name("adw-external-link-symbolic" if installed
                                         else "go-next-symbolic")
        # The app's own row stays last.
        self.remove(self.app_row)
        for backup in found:
            row = Adw.ActionRow(title=backup["name"], use_markup=False, activatable=True,
                                subtitle=f"{backup['last']}\n{backup['schedule']}")
            row.add_suffix(Gtk.Image(icon_name="adw-external-link-symbolic"))
            row.connect("activated", self._on_backup, backup["id"])
            self.add(row)
            self.rows.append(row)
        self.add(self.app_row)
        self.set_visible(True)

    def _on_app(self, _row):
        if self.installed:
            host.open_app(["flatpak", "run", APP],
                          on_failed=lambda: self.window.toast("Pika Backup didn't open"))
        else:
            self.window.open_page("apps")

    def _on_backup(self, _row, backup_id):
        """Pika Backup at this backup's schedule."""

        def done(bus, result):
            try:
                bus.call_finish(result)
            except GLib.Error:
                self._on_app(None)   # Pika Backup by itself, then

        try:
            bus = Gio.bus_get_sync(Gio.BusType.SESSION)
        except GLib.Error:
            self._on_app(None)
            return
        bus.call(API_NAME, API_PATH, API, "ShowSchedule", GLib.Variant("(s)", (backup_id,)),
                 None, Gio.DBusCallFlags.NONE, -1, None, done)
