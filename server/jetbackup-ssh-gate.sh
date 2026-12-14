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

# Functions the orchestrator calls (src/jetbackup_remote/jetbackup_api.py).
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
    logger -t "$LOG_TAG" "$1"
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

# Connectivity probe: the exact string sent by test_connection().
if [ "$CMD" = 'echo "jetbackup-remote-ok"' ]; then
    log "ALLOWED: $CMD from $SRC_IP"
    exec echo "jetbackup-remote-ok"
fi

# API call. The -D value charset is restricted on purpose: letters, digits,
# underscore, equals, ampersand, dot and dash. The structural `-D "..."` and
# `-O json` parts are validated literally, so `&` is only ever reached inside
# the quotes that the regex demands.
API_RE='^jetbackup5api -F ([A-Za-z][A-Za-z0-9]*)( -D "([A-Za-z0-9_=&.-]+)")?( -O json)?$'

if [[ "$CMD" =~ $API_RE ]]; then
    api_function="${BASH_REMATCH[1]}"
    function_allowed=false
    for candidate in "${ALLOWED_FUNCTIONS[@]}"; do
        if [ "$api_function" = "$candidate" ]; then
            function_allowed=true
            break
        fi
    done
    if [ "$function_allowed" = true ]; then
        argv=(jetbackup5api -F "$api_function")
        if [ -n "${BASH_REMATCH[3]:-}" ]; then
            argv+=(-D "${BASH_REMATCH[3]}")
        fi
        if [ -n "${BASH_REMATCH[4]:-}" ]; then
            argv+=(-O json)
        fi
        log "ALLOWED: $CMD from $SRC_IP"
        exec "${argv[@]}"
    fi
fi

deny
