#!/bin/bash
# jetbackup-ssh-gate.sh - SSH command filter for jetbackup-remote
#
# Install in /usr/local/bin/jetbackup-ssh-gate.sh on each JetBackup server.
# Use with command= restriction in authorized_keys:
#
#   command="/usr/local/bin/jetbackup-ssh-gate.sh",no-port-forwarding,no-X11-forwarding,no-agent-forwarding,no-pty ssh-ed25519 AAAA... root@raspberrypinas
#
# Only two command shapes are accepted, both matched against the COMPLETE
# command string (anchored at both ends, never by prefix or substring):
#
#   echo "jetbackup-remote-ok"
#   jetbackup5api -F <allowed function> [-D "<k=v&k2=v2>"] [-O json]
#
# The validated pieces are re-assembled into an argv array and exec'd
# directly: the command string is never handed to a shell for re-parsing, so
# `;`, `|`, `&&`, `$( )`, backticks and newlines cannot execute. Everything
# else is denied and logged.
#
# Copyright (C) 2026 Abdelkarim Mateos
# SPDX-License-Identifier: AGPL-3.0-or-later

set -euo pipefail

LOG_TAG="jetbackup-ssh-gate"
CMD="${SSH_ORIGINAL_COMMAND:-}"
SRC_IP="${SSH_CLIENT:-unknown}"
SRC_IP="${SRC_IP%% *}"

# Authorized API functions: the whitelist retained from 3d6270a. Call sites
# live in src/jetbackup_remote/jetbackup_api.py.
ALLOWED_FUNCTIONS=(
    # Backup job functions
    getBackupJob
    runBackupJobManually
    manageBackupJob
    listBackupJobs
    # Destination functions
    manageDestinationState
    getDestination
    listDestinations
    # Queue functions
    listQueueGroups
    getQueueGroup
    listQueueItems
    stopQueueGroup
    clearQueue
    # Log functions
    listLogs
    getLog
    listLogItems
    getLogItem
)

log() {
    # A failure to log must never change the gate's decision: without this,
    # `set -e` would abort the denial before its message on a host without
    # `logger` on PATH.
    logger -t "$LOG_TAG" "$1" || true
}

deny() {
    # %q escapes control characters so the untrusted command cannot forge log lines.
    log "DENIED: $(printf '%q' "$CMD") from $SRC_IP"
    echo "ERROR: Command not allowed: $CMD" >&2
    exit 1
}

if [ -z "$CMD" ]; then
    log "DENIED: empty command from $SRC_IP"
    echo "ERROR: No command provided" >&2
    exit 1
fi

# Connectivity probe: the exact string sent by test_connection(). `printf` is a
# shell builtin, so the answer does not depend on an `echo` on PATH (`exec echo`
# would search for a binary instead of using the builtin).
if [ "$CMD" = 'echo "jetbackup-remote-ok"' ]; then
    log "ALLOWED: $CMD from $SRC_IP"
    printf '%s\n' 'jetbackup-remote-ok'
    exit 0
fi

# API call. The charset of the -D value is the narrow one, and the structure is
# checked separately by `valid_params` because a POSIX ERE has no
# non-capturing groups: folding the `key=value` repetition into this regex
# would add a capture group and shift the index of the `-O json` one.
API_RE='^jetbackup5api -F ([A-Za-z][A-Za-z0-9]*)( -D "([A-Za-z0-9_=&.-]+)")?( -O json)?$'

# A -D value is one or more `key=value` pairs joined by `&`: an empty key, a
# dangling or doubled separator (`a=b&`, `a&&b`) or an extra `=` in the value is
# rejected, so a bare dash-prefixed token can never reach the API binary as an
# option. Matched whole, so the trailing `&` cannot be lost to word splitting.
valid_params() {
    [[ "$1" =~ ^[A-Za-z0-9_.-]+=[A-Za-z0-9_.-]*(&[A-Za-z0-9_.-]+=[A-Za-z0-9_.-]*)*$ ]]
}

if [[ "$CMD" =~ $API_RE ]]; then
    # BASH_REMATCH is global: copy it before any other `=~` runs, or a helper
    # called below (valid_params) would overwrite these groups.
    api_function="${BASH_REMATCH[1]}"
    api_params="${BASH_REMATCH[3]:-}"
    api_json="${BASH_REMATCH[4]:-}"
    function_allowed=false
    for candidate in "${ALLOWED_FUNCTIONS[@]}"; do
        if [ "$api_function" = "$candidate" ]; then
            function_allowed=true
            break
        fi
    done
    if [ "$function_allowed" = true ]; then
        argv=(jetbackup5api -F "$api_function")
        if [ -n "$api_params" ]; then
            if ! valid_params "$api_params"; then
                deny
            fi
            argv+=(-D "$api_params")
        fi
        if [ -n "$api_json" ]; then
            argv+=(-O json)
        fi
        log "ALLOWED: $CMD from $SRC_IP"
        exec "${argv[@]}"
    fi
fi

deny
