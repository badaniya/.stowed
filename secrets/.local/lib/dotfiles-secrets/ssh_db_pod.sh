#!/bin/bash
# Public source executed with bash -c; never installed in a pod.
set +x
set -eu
umask 077
unset PGPASSWORD PGHOST PGPORT PGUSER PGDATABASE PGOPTIONS PGSERVICE PGSERVICEFILE PGPASSFILE BASH_ENV ENV
fail() { printf '%s\n' 'Pod credential transport failed; details suppressed.' >&2; exit 1; }
[[ $(stat -f -c %T /dev/shm) == tmpfs ]] || fail
command -v psql >/dev/null || fail
read_field() {
    IFS= read -r -t 15 -n 8193 "$1" || fail
    value=${!1}
    [[ $value != *$'\r'* && ${#value} -le 8192 ]] || fail
    unset value
}
mode=${1:-}
if [[ $mode == receive ]]; then
    command -v mkfifo >/dev/null || fail
    directory=$(mktemp -d /dev/shm/work-db-XXXXXXXX)
    fifo=$directory/credential.fifo
    writer=''
    cleanup() {
        trap - EXIT TERM INT HUP
        if [[ -n $writer ]]; then kill "$writer" 2>/dev/null || true; wait "$writer" 2>/dev/null || true; fi
        rm -f -- "$fifo"
        rmdir -- "$directory" 2>/dev/null || true
    }
    trap cleanup EXIT
    trap 'exit 130' TERM INT HUP
    # Kubernetes fsGroup tmpfs can inherit setgid; explicitly clear special bits.
    chmod 00700 -- "$directory"
    [[ $(stat -c '%u:%a' "$directory") == "$UID:700" ]] || fail
    mkfifo -m 600 -- "$fifo"
    printf '{"socket":"%s","uid":%s}\n' "$fifo" "$UID"
    for field in password user database host port; do read_field "$field"; done
    [[ -n $password && -n $user && -n $database && -z $host && -z $port ]] || fail
    ( printf '%s\n' "$password" "$user" "$database" "$host" "$port" > "$fifo" ) &
    writer=$!
    unset password user database host port
    printf '{"loaded":true}\n'
    deadline=$((SECONDS+60))
    while kill -0 "$writer" 2>/dev/null; do
        [[ $SECONDS -lt $deadline ]] || fail
        if IFS= read -r -t 1 unused; then fail; else status=$?; fi
        [[ $status -gt 128 ]] || fail
    done
    wait "$writer"
    writer=''
elif [[ $mode == consume ]]; then
    fifo=${2:-}
    [[ $fifo =~ ^/dev/shm/work-db-[A-Za-z0-9]{8}/credential\.fifo$ ]] || fail
    directory=${fifo%/*}
    [[ ! -L $directory && ! -L $fifo && -d $directory && -p $fifo ]] || fail
    [[ $(stat -c '%u:%a' "$directory") == "$UID:700" ]] || fail
    [[ $(stat -c '%u:%a' "$fifo") == "$UID:600" ]] || fail
    # RDWR avoids a blocking open; read_field bounds the wait for a writer.
    exec 3<> "$fifo"
    for field in password user database host port; do read_field "$field" <&3; done
    exec 3>&-
    [[ -n $password && -n $user && -n $database && -z $host && -z $port ]] || fail
    export PGPASSWORD="$password" PGUSER="$user" PGDATABASE="$database"
    unset password user database host port
    if [[ ${3:-} == --smoke ]]; then
        export PGOPTIONS='-c default_transaction_read_only=on -c statement_timeout=5000'
        exec psql -X -w -v ON_ERROR_STOP=1 -c 'BEGIN READ ONLY; SELECT 1; ROLLBACK;'
    fi
    unset PGOPTIONS PGSERVICE PGSERVICEFILE PGPASSFILE
    exec psql -X -w
else
    fail
fi
