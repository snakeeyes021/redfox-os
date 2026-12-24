# vim: set ft=make :

alias upgrade := update

# Run complete system, Flatpak, Brew, and application updates via Topgrade
[group("system")]
update:
    #!/usr/bin/bash
    set -uo pipefail

    TOPGRADE_STATUS=0
    # Don't stop to ask about topgrade's own release notes after a new major version
    TOPGRADE_SKIP_BRKC_NOTIFY=true /usr/bin/topgrade --config /usr/share/ublue-os/topgrade.toml || TOPGRADE_STATUS=$?

    # Check if we have an interactive terminal (controlling tty or terminal stdout)
    INTERACTIVE=false
    TTY_IN="/dev/stdin"
    if { : </dev/tty; } 2>/dev/null; then
        INTERACTIVE=true
        TTY_IN="/dev/tty"
    elif [[ -t 0 || -t 1 ]]; then
        INTERACTIVE=true
    fi

    if [ "$INTERACTIVE" = true ]; then
        echo ""
        echo "=================================================="

        if [ "$TOPGRADE_STATUS" -ne 0 ]; then
            echo " ⚠️  Topgrade completed with warning/status code $TOPGRADE_STATUS."
            echo "=================================================="
        fi

        # Check if a new OS deployment was staged/pending reboot
        HAS_STAGED=false
        if command -v jq >/dev/null 2>&1; then
            if rpm-ostree status --json 2>/dev/null | jq -e 'any(.deployments[]; .staged == true)' >/dev/null 2>&1; then
                HAS_STAGED=true
            fi
        else
            FIRST_DEPLOYMENT=$(rpm-ostree status 2>/dev/null | sed -n '/^Deployments:/{n;p}')
            if [ -n "$FIRST_DEPLOYMENT" ] && ! echo "$FIRST_DEPLOYMENT" | grep -q '^[●*]'; then
                HAS_STAGED=true
            fi
        fi

        if [ "$HAS_STAGED" = true ]; then
            if [ "$TOPGRADE_STATUS" -eq 0 ]; then
                echo " 🎉 System update complete! A new OS deployment is staged."
            else
                echo " A new OS deployment is staged, from this update or an earlier one."
            fi
            echo "    Updates will take full effect after a reboot."
            echo "=================================================="
            echo ""
            # Offer RedFoxOS's release notes only when there are some.
            CHOICES="[r]eboot, [d]iff, [q]uit"
            if /usr/bin/redfox-changelog --check; then
                CHOICES="[r]eboot, [d]iff, [c]hangelog, [q]uit"
            fi
            while true; do
                read -r -p "Choose an action: ${CHOICES} (default: q): " CHOICE < "$TTY_IN" || CHOICE="q"
                case "${CHOICE,,}" in
                    r|reboot)
                        echo "Rebooting..."
                        systemctl reboot
                        break
                        ;;
                    d|diff)
                        echo ""
                        rpm-ostree db diff || true
                        echo ""
                        ;;
                    c|changelog|changelogs)
                        echo ""
                        /usr/bin/redfox-changelog || true
                        echo ""
                        ;;
                    q|quit|"")
                        echo "Exiting. Remember to reboot when convenient."
                        break
                        ;;
                    *)
                        echo "Invalid choice. Choose one of: ${CHOICES}."
                        ;;
                esac
            done
        else
            if [ "$TOPGRADE_STATUS" -eq 0 ]; then
                echo " 🎉 System & application updates complete!"
                echo "=================================================="
            fi
            echo ""
            read -r -p "Press [Enter] to close this window..." _ < "$TTY_IN" || true
        fi
    else
        exit "$TOPGRADE_STATUS"
    fi

alias changelog := changelogs

# Show RedFoxOS's release notes
[group("system")]
changelogs:
    /usr/bin/redfox-changelog || true

# Show RedFoxOS's latest pre-release notes, if there are any
[group("system")]
changelogs-testing:
    /usr/bin/redfox-changelog --unstable || true
