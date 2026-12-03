"""Console-side pod IPC orchestration. Public Bash source is injected in memory."""

import argparse
import json
import os
import re
import select
import signal
import subprocess
import sys
import time


def arguments(pod, mode, path=None, smoke=False):
    if set(pod) != {"namespace", "pod", "container"} or any(
        not isinstance(v, str) or not re.fullmatch(r"[a-z0-9][a-z0-9.-]{0,252}", v)
        for v in pod.values()
    ):
        raise ValueError("Invalid pod identity")
    # BASH_SOURCE is supplied by the local launcher, never by profile metadata.
    source = globals().get("BASH_SOURCE")
    if not isinstance(source, str):
        raise ValueError("Pod helper unavailable")
    args = [
        "kubectl",
        "-n",
        pod["namespace"],
        "exec",
        "-it" if mode == "consume" and not smoke else "-i",
        pod["pod"],
        "-c",
        pod["container"],
        "--",
        "bash",
        "--noprofile",
        "--norc",
        "-c",
        source,
        "work-db",
        mode,
    ]
    if path is not None:
        args.append(path)
    if smoke:
        args.append("--smoke")
    return args


def message(process, timeout=20):
    assert process.stdout is not None
    data = bytearray()
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not select.select(
            [process.stdout], [], [], max(0, deadline - time.monotonic())
        )[0]:
            break
        part = os.read(process.stdout.fileno(), 1)
        if not part:
            break
        data += part
        if len(data) > 65536:
            break
        if part == b"\n":
            try:
                value = json.loads(data)
            except (ValueError, UnicodeError) as error:
                raise RuntimeError("Malformed pod handshake") from error
            if isinstance(value, dict):
                return value
            break
    raise RuntimeError("Pod preflight/delivery failed")


def close(process):
    if process.stdin is not None and not process.stdin.closed:
        process.stdin.close()
    try:
        process.wait(timeout=3)
    except subprocess.TimeoutExpired:
        os.killpg(process.pid, signal.SIGTERM)
        try:
            process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
            process.wait()
    for stream in (process.stdout, process.stderr):
        if stream is not None:
            stream.close()


def receive(pod):
    p = subprocess.Popen(
        arguments(pod, "receive"),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    try:
        ready = message(p)
        path = ready.get("socket")
        uid = ready.get("uid")
        if (
            not isinstance(path, str)
            or not re.fullmatch(
                r"/dev/shm/work-db-[A-Za-z0-9]{8}/credential\.fifo", path  # noqa: S108 - allowlist, not temporary file creation
            )
            or type(uid) is not int
            or uid < 0
        ):
            raise ValueError("Invalid pod broker identity")
        print(
            json.dumps({"socket": path, "uid": os.getuid(), "pod_uid": uid}), flush=True
        )
        if not select.select([sys.stdin], [], [], 20)[0]:
            raise RuntimeError("Input timeout")
        data = sys.stdin.buffer.readline(65537)
        env = json.loads(data)
        if (
            len(data) > 65536
            or not isinstance(env, dict)
            or set(env) != {"PGPASSWORD", "PGUSER", "PGDATABASE"}
        ):
            raise ValueError("Invalid pod credentials")
        if any(
            not isinstance(v, str)
            or not v
            or len(v.encode()) > 8192
            or any(c in v for c in "\0\r\n")
            for v in env.values()
        ):
            raise ValueError("Invalid credential field")
        assert p.stdin is not None
        p.stdin.write(
            (
                "\n".join(env[k] for k in ("PGPASSWORD", "PGUSER", "PGDATABASE"))
                + "\n\n\n"
            ).encode()
        )
        p.stdin.flush()
        env.clear()
        del data
        if message(p) != {"loaded": True}:
            raise RuntimeError("Pod delivery failed")
        print('{"loaded":true}', flush=True)
        deadline = time.monotonic() + 65
        while p.poll() is None:
            if time.monotonic() >= deadline:
                raise RuntimeError("Consumer timeout")
            if select.select([sys.stdin], [], [], 0.2)[0]:
                break  # closure or unexpected further input cancels the pod receiver
        if p.poll() not in (None, 0):
            raise RuntimeError("Pod receiver failed")
    finally:
        close(p)


def cancel(_sig, _frame):
    raise SystemExit(130)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=("receive", "consume"))
    parser.add_argument("--pod", required=True)
    parser.add_argument("--socket")
    parser.add_argument("--smoke", action="store_true")
    args = parser.parse_args()
    try:
        pod = json.loads(args.pod)
        if args.mode == "receive":
            receive(pod)
            return 0
        if not args.socket or not re.fullmatch(
            r"/dev/shm/work-db-[A-Za-z0-9]{8}/credential\.fifo", args.socket  # noqa: S108 - consumer checks owner, modes and FIFO type
        ):
            raise ValueError("Invalid pod broker path")
        command = arguments(pod, "consume", args.socket, args.smoke)
        # Fixed kubectl command with validated, separate argv; deliberately no shell.
        os.execvp(command[0], command)  # noqa: S606
        return 1
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
        print(
            "Pod database transport failed; private details suppressed.",
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    for sig in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
        signal.signal(sig, cancel)
    sys.exit(main())
