#!/bin/bash
# QNX Doctor one-command demo: build, then for each demo run the buggy program and its fixed
# version on the QNX target with a kernel trace, and open the report.
#
# Needs: the QNX target booted (scripts/boot-qnx.sh in another terminal) and ssh key login to it
# (see docs/TUTORIAL.md step 2). Works from a fresh terminal: it sources the SDP environment itself.
#
# Usage: scripts/demo.sh [--no-open]
#   QNX_SDP=~/qnx800 (default)  TARGET_HOST=localhost  TARGET_PORT=2222  TARGET_USER=qnxuser
#   (not QNX_HOST: qnxsdp-env.sh uses that name for the SDP host-tools folder)

QNX_SDP=${QNX_SDP:-$HOME/qnx800}
TARGET_HOST=${TARGET_HOST:-localhost}
TARGET_PORT=${TARGET_PORT:-2222}
TARGET_USER=${TARGET_USER:-qnxuser}
OPEN=1
case "${1:-}" in
    "") ;;
    --no-open) OPEN=0 ;;
    -h|--help) sed -n '2,10p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "usage: $0 [--no-open]   (--help for details)" >&2; exit 2 ;;
esac

cd "$(dirname "$0")/.." || exit 1

if [ ! -f "$QNX_SDP/qnxsdp-env.sh" ]; then
    echo "error: $QNX_SDP/qnxsdp-env.sh not found (set QNX_SDP to your SDP 8.0 folder)" >&2
    exit 1
fi
# shellcheck disable=SC1091
source "$QNX_SDP/qnxsdp-env.sh" > /dev/null
set -euo pipefail

step() { printf '\n=== %s\n' "$*"; }

step "Checking the QNX target at $TARGET_USER@$TARGET_HOST:$TARGET_PORT"
if ! ssh -p "$TARGET_PORT" -o BatchMode=yes -o ConnectTimeout=5 -o StrictHostKeyChecking=accept-new \
        "$TARGET_USER@$TARGET_HOST" uname -a; then
    echo "error: cannot reach the target without a password." >&2
    echo "  Boot it with scripts/boot-qnx.sh (in another terminal) and set up ssh keys (docs/TUTORIAL.md step 2)." >&2
    exit 1
fi

DOCTOR=(python3 host/qnx_doctor.py --host "$TARGET_HOST" --port "$TARGET_PORT" --user "$TARGET_USER")

step "Building scanner and samples (qcc -Vgcc_ntox86_64)"
"${DOCTOR[@]}" build

for demo in "deadlock_demo" "inversion_demo 1500"; do
    for variant in buggy fixed; do
        set -- $demo
        app=$1; shift
        [ "$variant" = fixed ] && app=${app}_fixed
        step "Running $app${*:+ $*} ($variant) with a kernel trace"
        # exit status 2 means QNX Doctor found the bug (expected for the buggy versions); 1 is a real error
        "${DOCTOR[@]}" run --trace "$app" "$@" || [ $? -eq 2 ]
    done
done

REPORT=report/index.html
step "Done. Report: $PWD/$REPORT"
echo "The page opens on the buggy deadlock_demo run (press Play in the replay); the Run menu has the others,"
echo "and 'Before and after the fix' compares each demo with its fixed version."
if [ "$OPEN" = 1 ]; then
    if command -v explorer.exe > /dev/null; then
        explorer.exe "$(wslpath -w "$REPORT")" || true     # explorer.exe returns 1 even on success
    elif command -v xdg-open > /dev/null; then
        xdg-open "$REPORT" > /dev/null 2>&1 || true
    else
        echo "Open $PWD/$REPORT in a browser."
    fi
fi
