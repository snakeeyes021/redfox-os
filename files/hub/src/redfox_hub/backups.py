"""Storage's Backups group: scheduled snapshots of the home folders.

The settings are snapper's own, so Btrfs Assistant shows and changes the same
ones. /usr/libexec/redfox-snapshots-status reads them (as root, but without
asking for a password) and /usr/libexec/redfox-snapshots changes them (asking
for one). The group reads them again whenever Hub's window is back in front,
so a change made in Btrfs Assistant shows up."""

import time

from gi.repository import Adw, Gtk

from . import host, updates

STATUS = ["pkexec", "/usr/libexec/redfox-snapshots-status"]
CHANGE = ["pkexec", "/usr/libexec/redfox-snapshots"]
SWITCH_SUBTITLE = ("Earlier versions of everyone's files, for getting back ones that were changed "
                   "or deleted. They're on the same drive and take up more space over time.")
# Why the switch can't be used, by the status's state.
CANT = {
    "unavailable": "Not possible on this computer: the home folders need their own btrfs subvolume",
    "elsewhere": "Already set up another way. Btrfs Assistant can change it.",
}
EVERY = [("hour", "Every Hour"), ("night", "Every Night"), ("week", "Every Week")]
OTHER = "Other"   # a schedule set outside Hub that isn't one of these
KEEP = [("hourly", "Hourly Ones to Keep"), ("daily", "Daily Ones to Keep"),
        ("weekly", "Weekly Ones to Keep"), ("monthly", "Monthly Ones to Keep")]
MOST = 999


def changes(status, every, keep):
    """The arguments that turn what's set into what's chosen; [] when nothing changed."""
    args = []
    if every and every != status["every"]:
        args += ["--every", every]
    for kind, _title in KEEP:
        if keep[kind] != status["keep"][kind]:
            args += [f"--{kind}", str(keep[kind])]
    return args


def keeps_fewer(status, keep):
    """Whether this can delete snapshots there are now."""
    return bool(status["snapshots"]) and any(
        keep[kind] < status["keep"][kind] for kind, _title in KEEP)


def when(date):
    """A snapshot's date as Hub writes dates; as snapper wrote it if it can't be read."""
    try:
        moment = time.mktime(time.strptime(date, "%Y-%m-%d %H:%M:%S"))
    except ValueError:
        return date
    return time.strftime(f"%A, %-d %B %Y, {updates.clock()}", time.localtime(moment))


def count_text(snapshots):
    if not snapshots:
        return "None so far"
    newest = max(snapshots, key=lambda s: s["number"])
    return f"{len(snapshots)}, the newest from {when(newest['date'])}"


class BackupsGroup(Adw.PreferencesGroup):
    def __init__(self, window):
        super().__init__(title="Backups", visible=False)
        self.window = window
        self.status = None
        self.busy = False
        self.reads = 0   # only the latest read counts
        self._filling = False

        self.switch = Adw.SwitchRow(title="Home Folder Snapshots", subtitle=SWITCH_SUBTITLE,
                                    use_markup=False)
        self.switch.connect("notify::active", self._on_switched)
        self.add(self.switch)

        self.every_row = Adw.ComboRow(title="Take a Snapshot")
        self.every_row.connect("notify::selected", self._on_edited)
        self.add(self.every_row)
        self.keep_rows = {}
        for kind, title in KEEP:
            row = Adw.SpinRow.new_with_range(0, MOST, 1)
            row.set_title(title)
            row.connect("notify::value", self._on_edited)
            self.add(row)
            self.keep_rows[kind] = row
        # One button for all of them, so the password is asked for once.
        self.apply_row = Adw.ButtonRow(title="Apply Changes", visible=False)
        self.apply_row.add_css_class("suggested-action")
        self.apply_row.connect("activated", self._on_apply)
        self.add(self.apply_row)

        self.list_row = Adw.ExpanderRow(title="Snapshots You Have")
        self.add(self.list_row)
        self.date_rows = []

        self.assistant = Adw.ActionRow(
            title="Btrfs Assistant", activatable=True,
            subtitle="Look inside a snapshot and get files back")
        self.assistant.add_suffix(Gtk.Image(icon_name="adw-external-link-symbolic"))
        self.assistant.connect("activated",
                               lambda *_: host.open_app(["btrfs-assistant-launcher"]))
        self.add(self.assistant)

        window.connect("notify::is-active", self._on_window_active)

    def load(self):
        if self.busy:
            return
        self.reads += 1
        read = self.reads
        host.run_json(STATUS, lambda status, error: self._on_status(read, status, error))

    def _on_window_active(self, window, _param):
        # Not while there are choices waiting for Apply: reading would undo them.
        if window.is_active() and self.get_mapped() and not self.apply_row.get_visible():
            self.load()

    def _on_status(self, read, status, error):
        # Out of date if a change, or another read, started meanwhile. Choices made
        # meanwhile stay, to be applied.
        if self.busy or read != self.reads or self.apply_row.get_visible():
            return
        self._filling = True
        try:
            self._fill(status, error)
        finally:
            self._filling = False
        self.set_visible(True)

    def _fill(self, status, error):
        self.status = status
        state = status["state"] if status else None
        on = bool(status and status["on"])
        self.switch.set_active(on)
        self.switch.set_sensitive(state in ("new", "ready"))
        self.switch.set_subtitle(f"Couldn't read the snapshot settings: {error}" if error
                                 else CANT.get(state, SWITCH_SUBTITLE))
        self.every_row.set_visible(on and state == "ready")
        self.list_row.set_visible(state == "ready" or
                                  state == "elsewhere" and bool(status["snapshots"]))
        self.assistant.set_visible(state in ("ready", "elsewhere"))
        for row in self.date_rows:
            self.list_row.remove(row)
        self.date_rows = []
        for row in self.keep_rows.values():
            row.set_visible(False)
        if state in ("ready", "elsewhere"):
            self._fill_list(status["snapshots"])
        if state != "ready":
            return

        ids = [every for every, _name in EVERY]
        names = [name for _every, name in EVERY]
        known = status["every"] in ids
        self.every_row.set_model(Gtk.StringList.new(names if known else names + [OTHER]))
        self.every_row.set_selected(ids.index(status["every"]) if known else len(names))
        for kind, row in self.keep_rows.items():
            row.set_range(0, max(MOST, status["keep"][kind]))
            row.set_value(status["keep"][kind])
            row.set_visible(on)
        self._show_hourly()

    def _fill_list(self, snapshots):
        self.list_row.set_subtitle(count_text(snapshots))
        some = bool(snapshots)
        if some != self.list_row.get_enable_expansion():
            self.list_row.set_enable_expansion(some)
            self.list_row.set_expanded(False)   # allowing it also opens it
        for snapshot in sorted(snapshots, key=lambda s: s["number"], reverse=True):
            row = Adw.ActionRow(title=when(snapshot["date"]), use_markup=False)
            # Snapper calls every scheduled one "timeline".
            if snapshot["description"] not in ("", "timeline"):
                row.set_subtitle(snapshot["description"])
            self.list_row.add_row(row)
            self.date_rows.append(row)

    def _chosen(self):
        index = self.every_row.get_selected()
        every = EVERY[index][0] if index < len(EVERY) else None
        return every, {kind: int(row.get_value()) for kind, row in self.keep_rows.items()}

    def _show_hourly(self):
        """Hourly ones only matter when they're taken hourly, or some are kept."""
        every, keep = self._chosen()
        self.keep_rows["hourly"].set_visible(self.every_row.get_visible() and
                                             (every == "hour" or keep["hourly"] > 0
                                              or self.status["keep"]["hourly"] > 0))

    def _on_edited(self, *_args):
        if self._filling or not self.status or self.status["state"] != "ready":
            return
        every, keep = self._chosen()
        # Taken hourly, keeping no hourly ones would leave only one a day.
        if every == "hour" and self.status["every"] != "hour" and not keep["hourly"]:
            self._filling = True
            self.keep_rows["hourly"].set_value(24)
            self._filling = False
            every, keep = self._chosen()
        self._show_hourly()
        self.apply_row.set_visible(bool(changes(self.status, every, keep)))

    def _on_apply(self, _row):
        every, keep = self._chosen()
        args = changes(self.status, every, keep)
        if not args:
            return
        if not keeps_fewer(self.status, keep):
            self._change(["set", *args])
            return
        dialog = Adw.AlertDialog(
            heading="Keep Fewer Snapshots?",
            body="The oldest ones over the new numbers are deleted within the hour. "
                 "They can't be brought back.")
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("go", "Keep Fewer")
        dialog.set_response_appearance("go", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_close_response("cancel")
        dialog.connect("response", lambda _d, r: r == "go" and self._change(["set", *args]))
        dialog.present(self.window)

    def _on_switched(self, row, _param):
        if not self._filling:
            self._change(["on" if row.get_active() else "off"])

    def _change(self, args):
        if self.busy:
            return
        self.busy = True
        self.apply_row.set_visible(False)
        self.set_sensitive(False)

        def done(returncode, output):
            self.busy = False
            self.set_sensitive(True)
            lines = output.strip().splitlines()
            if returncode == 0 or not updates.cancelled(output):
                self.window.toast(lines[-1] if lines else
                                  ("Done" if returncode == 0 else "That didn't change"))
            self.load()

        host.run(CHANGE + args, on_done=done)
