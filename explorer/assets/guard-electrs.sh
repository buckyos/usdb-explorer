#!/bin/sh
# PID 1 in the optional index container. No Docker socket, host paths or other services.
set -eu
reserve=$1
shift
child=
stopping=0

trap 'stopping=1' INT TERM

disk_check() {
    stats=$(timeout -k 1 3 stat -f -c '%a %S' /data) || return 76
    read -r blocks size extra <<EOF
$stats
EOF
    case "$blocks:$size" in
        *[!0-9:]*|*:*:*|:*|*:) return 76 ;;
    esac
    [ -z "$extra" ] && [ "$size" -gt 0 ] || return 76
    [ "$((blocks * size))" -gt "$reserve" ] || return 75
}

result=0
while [ "$stopping" -eq 0 ]; do
    disk_check || result=$?
    if [ "$result" -ne 0 ]; then
        echo "Stopping electrs: disk reserve reached (75) or capacity unavailable (76), code=$result" >&2
        break
    fi
    [ "$stopping" -eq 0 ] || break
    if [ -z "$child" ]; then
        "$@" &
        child=$!
    fi
    sleep 5 || { result=76; break; }
    if ! kill -0 "$child" 2>/dev/null; then
        # Keep guard alarms distinct from an electrs exit with a reserved code.
        wait "$child" || result=$?
        case "$result" in
            75|76) echo "electrs exited with reserved code $result" >&2; exit 1 ;;
        esac
        exit "$result"
    fi
done

if [ -n "$child" ]; then
    kill -TERM "$child" 2>/dev/null || :
    # Leave room inside Compose's two-minute stop grace period.
    seconds=0
    while kill -0 "$child" 2>/dev/null && [ "$seconds" -lt 90 ]; do
        sleep 1
        seconds=$((seconds + 1))
    done
    if [ "$seconds" -ge 90 ]; then
        kill -KILL "$child" 2>/dev/null || :
    fi
    wait "$child" || :
fi
exit "$result"
