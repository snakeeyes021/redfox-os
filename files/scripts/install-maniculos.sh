#!/usr/bin/env bash
# Build and install Maniculos, RedFox's screenshot markup app, into /usr.
#
# Maniculos has its own repository and publishes Flatpak releases, but RedFox
# puts it on every system, so it's built here from source at a pinned commit
# (a meson project, the same steps as RedFox Hub). The image only changes
# when COMMIT does. meson, ninja, glib2-devel (for glib-compile-resources) and
# gettext are only needed for this step, so they're removed again afterwards if
# this script installed them.
set -oue pipefail

REPO_URL="https://github.com/snakeeyes021/maniculos.git"
# The exact commit to build. Change it to take a new Maniculos release.
COMMIT="7f4955fb2c3c0c222beab1db3fa327474372fd89"
SRC=/tmp/maniculos
BUILD=/tmp/maniculos-build

git init -q "$SRC"
git -C "$SRC" fetch -q --depth 1 "$REPO_URL" "$COMMIT"
git -C "$SRC" checkout -q --detach FETCH_HEAD
got=$(git -C "$SRC" rev-parse HEAD)
if [ "$got" != "$COMMIT" ]; then
    echo "Maniculos: fetched $got, expected $COMMIT" >&2
    exit 1
fi

added=()
for pkg in meson ninja-build glib2-devel gettext; do
    rpm -q "$pkg" >/dev/null 2>&1 || added+=("$pkg")
done
if [ "${#added[@]}" -gt 0 ]; then
    dnf -y install "${added[@]}"
fi

meson setup "$BUILD" "$SRC" --prefix=/usr
meson install -C "$BUILD"
rm -rf "$BUILD" "$SRC"

if [ "${#added[@]}" -gt 0 ]; then
    dnf -y remove "${added[@]}"
fi

# Check that it installed where the launcher and the screenshot notification's
# Mark Up button look for it (no display needed).
desktop-file-validate /usr/share/applications/tech.redfoxlabs.Maniculos.desktop
test -x /usr/bin/maniculos
test -f /usr/share/maniculos/maniculos.gresource
python3 -c 'import sys; sys.path.insert(0, "/usr/share/maniculos"); import maniculos.geometry'
gtk-update-icon-cache -q -t -f /usr/share/icons/hicolor || true
echo "Maniculos installed."
