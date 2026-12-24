#!/usr/bin/env bash
# Stop the build when topgrade can't read RedFox's settings for it. A new version can drop a
# setting, and topgrade then ignores the whole file: Update Now would run topgrade's own
# default steps instead of RedFox's. Its exit status doesn't show that, so this looks for
# RedFox's own command in a dry run, which changes nothing.
set -euo pipefail

settings="${1:-/usr/share/ublue-os/topgrade.toml}"
# topgrade ignores --config too when the account has no settings folder
config_home="$(mktemp -d)"
output="$(LC_ALL=C.UTF-8 XDG_CONFIG_HOME="$config_home" TOPGRADE_SKIP_BRKC_NOTIFY=true topgrade --dry-run \
    --allow-root --config "$settings" --only custom_commands </dev/null 2>&1)" || true
rm -r -- "$config_home"

if ! grep -q "Dry running: .*update-redfox-apps" <<<"$output"; then
    echo "$output"
    echo "topgrade ($(topgrade --version)) doesn't accept $settings" >&2
    exit 1
fi
echo "topgrade accepts $settings"
