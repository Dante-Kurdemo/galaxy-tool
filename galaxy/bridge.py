"""Optional management-laptop bridge. No credentials are copied to the display host."""
import argparse
import grp
import json
import os
import re
import shlex
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

from .common import safe_env, valid_id
from .config import peer_name
from .proxmox import MAX_BYTES, MAX_ROWS, SSH, packet_bytes, read_native, unpack

GROUP_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_-]{0,31}")
RUNTIME_DIR = Path("/run/galaxy-tool")


def _write_all(fd, data):
    view = memoryview(data)
    while view:
        written = os.write(fd, view)
        view = view[written:]


def receive(directory=RUNTIME_DIR, group=None, stream=None):
    source = stream if stream is not None else sys.stdin.buffer
    data = source.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError("sample too large")
    stamp, rows = unpack(json.loads(data))
    if abs(time.time() - stamp) > 60:
        raise ValueError("stale sample")
    if len(rows) > MAX_ROWS:
        raise ValueError("too many resources")
    payload = packet_bytes(rows, stamp)
    if len(payload) > MAX_BYTES:
        raise ValueError("packet too large")
    gid = None
    if group is not None:
        try:
            gid = grp.getgrnam(group).gr_gid
        except KeyError as exc:
            raise ValueError("unknown group") from exc
    directory = Path(directory)
    try:
        info = os.lstat(directory)
    except FileNotFoundError:
        try:
            os.mkdir(directory, 0o700)
        except FileExistsError:
            pass
        info = os.lstat(directory)
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
        raise ValueError("runtime directory must be a real directory")
    if info.st_uid != os.geteuid():
        raise ValueError("runtime directory has a different owner")
    if gid is not None:
        os.chown(directory, -1, gid)
    os.chmod(directory, 0o750 if gid is not None else 0o700)
    dir_fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0))
    temp_name = None
    try:
        opened = os.fstat(dir_fd)
        if opened.st_uid != os.geteuid() or not stat.S_ISDIR(opened.st_mode):
            raise ValueError("runtime directory changed owner or type")
        fd, temp_name = tempfile.mkstemp(prefix=".cluster-", dir=directory)
        try:
            if gid is not None:
                os.fchown(fd, -1, gid)
            os.fchmod(fd, 0o640 if gid is not None else 0o600)
            _write_all(fd, payload)
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(os.path.basename(temp_name), "cluster.json", src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
        temp_name = None
        try:
            os.fsync(dir_fd)
        except OSError:
            pass
    finally:
        if temp_name is not None:
            try:
                os.unlink(os.path.basename(temp_name), dir_fd=dir_fd)
            except OSError:
                pass
        os.close(dir_fd)


def _send_packet(command, payload, timeout=9):
    proc = subprocess.Popen(
        command, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        env=safe_env(), start_new_session=True,
    )
    try:
        proc.communicate(payload, timeout=timeout)
        return proc.returncode == 0
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            try:
                proc.kill()
            except OSError:
                pass
        try:
            proc.communicate(timeout=1)
        except (subprocess.TimeoutExpired, OSError, ValueError):
            pass
        return False
    finally:
        if proc.stdin is not None:
            try:
                proc.stdin.close()
            except OSError:
                pass


def main():
    parser = argparse.ArgumentParser(description="Publish a minimal read-only Proxmox inventory to the Galaxy display.")
    parser.add_argument("--source", type=peer_name, help="trusted SSH host that runs pvesh (default: local)")
    sinks = parser.add_mutually_exclusive_group()
    sinks.add_argument("--sink-ct", type=int, metavar="VMID", help="local PVE display container, using pct exec")
    sinks.add_argument("--sink", type=peer_name, help="trusted SSH host with /opt/galaxy-tool/current")
    parser.add_argument("--group", metavar="GROUP", help="explicit display group for a different receiver account")
    parser.add_argument("--receive", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--attach", action="store_true", help="open the display over SSH; refresh only while this client is attached")
    args = parser.parse_args()
    if args.receive:
        if args.source or args.sink or args.sink_ct is not None or args.once or args.attach:
            parser.error("--receive cannot be combined with source, sink, --once or --attach")
        if args.group is not None and not GROUP_NAME.fullmatch(args.group):
            parser.error("invalid group name")
        try:
            receive(RUNTIME_DIR, args.group)
        except (OSError, ValueError, RecursionError):
            return 1
        return 0
    if args.group is not None and not GROUP_NAME.fullmatch(args.group):
        parser.error("invalid group name")
    if not args.sink and args.sink_ct is None:
        parser.error("--sink or --sink-ct required")
    if args.once and args.attach:
        parser.error("--once and --attach are mutually exclusive")
    if args.sink_ct is not None and (valid_id(args.sink_ct) is None or args.attach):
        parser.error("--sink-ct requires a positive VMID and does not support --attach")
    if args.attach:
        if args.sink is None:
            parser.error("--attach requires --sink")
        if not sys.stdin.isatty() or not sys.stdout.isatty():
            parser.error("--attach requires a terminal")
    receive_args = []
    if args.group is not None:
        receive_args = ["--group", args.group]
    # Only the receiving tool's own volatile cache is written.
    if args.sink_ct is not None:
        command = ("pct", "exec", str(args.sink_ct), "--", "env", "PYTHONPATH=/opt/galaxy-tool/current",
                   "python3", "-B", "-P", "-m", "galaxy.bridge", "--receive", *receive_args)
    else:
        remote = "cd /opt/galaxy-tool/current && exec python3 -B -P -m galaxy.bridge --receive"
        if receive_args:
            remote += " " + " ".join(shlex.quote(part) for part in receive_args)
        command = (*SSH, args.sink, remote)

    def publish():
        try:
            payload = packet_bytes(read_native(args.source))
            return _send_packet(command, payload)
        except (ValueError, OSError, subprocess.SubprocessError, RecursionError):
            return False

    last_report = [0.0]
    def report_failure():
        now = time.monotonic()
        if now - last_report[0] >= 60:
            last_report[0] = now
            try:
                print("Galaxy: inventory publish failed; retrying.", file=sys.stderr)
            except OSError:
                pass

    first = publish()
    if args.once:
        if not first:
            report_failure()
        return 0 if first else 1
    if args.attach and not first:
        report_failure()
        return 1
    if not first:
        report_failure()
    stop = threading.Event()
    def refresh():
        due = time.monotonic() + 15
        while not stop.wait(max(.1, due - time.monotonic())):
            due = time.monotonic() + 15
            if not publish():
                report_failure()
    if args.attach:
        worker = threading.Thread(target=refresh, daemon=True)
        worker.start()
        try:
            return subprocess.call(["ssh", "-tt", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes",
                                    args.sink, "exec galaxy-tool --tmux"], env=safe_env())
        finally:
            stop.set()
            worker.join(timeout=20)
    try:
        refresh()
    except KeyboardInterrupt:
        stop.set()
    return 0


if __name__ == "__main__":
    sys.exit(main())
