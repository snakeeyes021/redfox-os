#!/usr/bin/env bash
# Build and install Maniculos, RedFox's screenshot markup app, into /usr.
#
# Maniculos has its own repository and publishes Flatpak releases, but RedFox
# puts it on every system, so it's built here from source (a meson project,
# the same steps as RedFox Hub). Each image build takes Maniculos's latest
# GitHub release, and fails if it can't tell which release that is. meson,
# ninja, glib2-devel (for glib-compile-resources) and gettext are only needed
# for this step, so they're removed again afterwards if this script installed
# them.
set -oue pipefail

REPO=snakeeyes021/maniculos
REPO_URL="https://github.com/$REPO.git"
SRC=/tmp/maniculos
BUILD=/tmp/maniculos-build

# The latest release's tag: from the GitHub API, or, if that's unavailable
# (it's rate-limited), from where the releases page's "latest" link leads.
TAG=$(curl -fsSL "https://api.github.com/repos/$REPO/releases/latest" |
    python3 -c 'import json, sys; print(json.load(sys.stdin)["tag_name"])' 2>/dev/null || true)
if [ -z "$TAG" ]; then
    url=$(curl -fsSL -o /dev/null -w '%{url_effective}' "https://github.com/$REPO/releases/latest" || true)
    case "$url" in
        */releases/tag/*) TAG=${url##*/releases/tag/} ;;
    esac
fi
if ! [[ "$TAG" =~ ^[A-Za-z0-9._-]+$ ]]; then
    echo "Maniculos: couldn't find its latest release (got '$TAG')" >&2
    exit 1
fi

# The commit the tag names (for an annotated tag, the commit it points to).
want=$(git ls-remote "$REPO_URL" "refs/tags/$TAG^{}" | cut -f1)
[ -n "$want" ] || want=$(git ls-remote "$REPO_URL" "refs/tags/$TAG" | cut -f1)
git init -q "$SRC"
git -C "$SRC" fetch -q --depth 1 "$REPO_URL" "refs/tags/$TAG"
git -C "$SRC" checkout -q --detach FETCH_HEAD
got=$(git -C "$SRC" rev-parse HEAD)
if [ -z "$want" ] || [ "$got" != "$want" ]; then
    echo "Maniculos: release $TAG fetched as $got, but the tag names '$want'" >&2
    exit 1
fi
echo "Maniculos: building release $TAG ($got)"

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
