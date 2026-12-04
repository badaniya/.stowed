#!/usr/bin/env python3
"""Cancel one verified Linux bootstrap session; never bypass the teardown lock."""
import argparse
import os
import signal
import sys
import time
from pathlib import Path


def process(pid):
    root = Path('/proc') / str(pid)
    try:
        fields = (root / 'stat').read_text().rsplit(') ', 1)[1].split()
        # /proc ownership follows effective credentials/dumpability. Setuid sg
        # children can be root-owned there while still launched by this user.
        # Linux signal permission uses the target's real (or saved) UID.
        uid = next(line.split()[1] for line in (root / 'status').read_text().splitlines()
                   if line.startswith('Uid:'))
        return {'pid': int(pid), 'uid': int(uid), 'state': fields[0],
                'pgid': int(fields[2]), 'sid': int(fields[3]), 'start': fields[19]}
    except (OSError, ValueError, IndexError, StopIteration):
        return None


def processes():
    return [info for path in Path('/proc').iterdir()
            if path.name.isdigit() and (info := process(path.name)) and info['state'] != 'Z']


def matches_launch(info, script, ticket):
    if info['uid'] != os.getuid():
        return False
    try:
        args = (Path('/proc') / str(info['pid']) / 'cmdline').read_bytes().rstrip(b'\0').decode(errors='surrogateescape').split('\0')
        return (len(args) >= 3 and Path(args[0]).name == 'bash'
                and Path(args[1]).resolve() == script.resolve() and args[2] == ticket)
    except (OSError, ValueError):
        return False


def verified_worker(info, script, ticket, lock, require_lock=True):
    pid = info['pid']
    if not matches_launch(info, script, ticket) or info['sid'] != pid or info['pgid'] != pid or pid == os.getsid(0):
        return False
    try:
        root = Path('/proc') / str(pid)
        return (b'SANDBOX_BOOTSTRAP_WORKER=true' in (root / 'environ').read_bytes().split(b'\0')
                and (not require_lock or os.path.samestat((root / 'fd/9').stat(), lock.stat())))
    except (OSError, ValueError):
        return False


def send(info, sig):
    """Use a pidfd and recheck start time so PID reuse cannot redirect a signal."""
    try:
        fd = os.pidfd_open(info['pid'])
    except ProcessLookupError:
        return
    try:
        current = process(info['pid'])
        if current and current['start'] == info['start'] and current['sid'] == info['sid']:
            signal.pidfd_send_signal(fd, sig)
    except ProcessLookupError:
        pass
    finally:
        os.close(fd)


def cancel(script, ticket, lock, if_running=False, allow_log_proof=False):
    if not hasattr(os, 'pidfd_open') or not hasattr(signal, 'pidfd_send_signal'):
        raise RuntimeError('safe process signalling requires Linux pidfd support')
    workers = [info for info in processes() if verified_worker(info, script, ticket, lock, require_lock=False)]
    if not workers and if_running:
        if any(matches_launch(info, script, ticket) for info in processes()):
            raise RuntimeError('launcher is still preparing outside a verified worker session; retry after it detaches')
        return
    if len(workers) != 1:
        raise RuntimeError('cannot identify exactly one owned bootstrap worker; nothing was stopped')
    worker = workers[0]
    if not verified_worker(worker, script, ticket, lock):
        # Pre-locking ordinary workers can be identified by their exact state
        # log, but only when the caller explicitly permits this upgrade path.
        log = lock.with_suffix('.log')
        root = Path('/proc') / str(worker['pid'])
        if (not allow_log_proof or log.is_symlink()
                or not all(os.path.samestat((root / f'fd/{fd}').stat(), log.stat()) for fd in (1, 2))):
            raise RuntimeError('worker has neither a verified lock nor an allowed state-log identity')
    known_members = set()
    print(f'Warn: Cancelling the active bootstrap for {ticket} before deletion.', flush=True)
    for sig, duration in ((signal.SIGTERM, 3), (signal.SIGKILL, 2)):
        deadline = time.monotonic() + duration
        while True:
            members = [info for info in processes() if info['sid'] == worker['sid']]
            if not members:
                return
            # Admit new descendants only while the original leader still exists.
            # Once it exits, never mistake a reused session ID for our session.
            leader = process(worker['pid'])
            if leader and leader['start'] != worker['start']:
                raise RuntimeError('bootstrap PID was reused; refusing further signals')
            identities = {(info['pid'], info['start']) for info in members}
            if leader and leader['state'] != 'Z':
                known_members.update(identities)
            elif not identities.issubset(known_members):
                raise RuntimeError('unverified descendants remain after bootstrap exited; refusing further signals')
            if any(info['uid'] != os.getuid() for info in members):
                raise RuntimeError('bootstrap session contains a process not owned by this user')
            for info in members:
                send(info, sig)
            if time.monotonic() >= deadline:
                break
            time.sleep(0.05)
    raise RuntimeError('bootstrap session did not stop; no deletion attempted')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--worker-script', required=True, type=Path)
    parser.add_argument('--ticket', required=True)
    parser.add_argument('--lock', required=True, type=Path)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument('--check-idle', action='store_true')
    modes.add_argument('--if-running', action='store_true')
    parser.add_argument('--allow-log-proof', action='store_true')
    args = parser.parse_args()
    try:
        if args.check_idle:
            if any(matches_launch(info, args.worker_script, args.ticket) for info in processes()):
                raise RuntimeError('bootstrap is still active; use --force to cancel the verified session')
        else:
            cancel(args.worker_script, args.ticket, args.lock, args.if_running, args.allow_log_proof)
    except (OSError, RuntimeError) as error:
        print(f'Error: {error}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
