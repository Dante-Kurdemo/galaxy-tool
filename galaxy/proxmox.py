"""Discover pools, tags and guests from one Proxmox API read per sample."""
from __future__ import annotations

import json
import os
import selectors
import signal
import stat
import subprocess
import time
from pathlib import Path

from .api import Client
from .common import Entity, label, number, valid_id, rate, safe_env
from .config import peer_name

GET = ("pvesh", "get", "/cluster/resources", "--output-format", "json")
SSH = ("ssh", "-T", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes", "-o", "ConnectTimeout=4")
METRICS = ("cpu", "mem", "maxmem", "disk", "maxdisk", "uptime", "netin", "netout", "diskread", "diskwrite")
STATES = {"running", "stopped", "paused", "suspended", "prelaunch", "online", "offline", "unknown", "template"}
MAX_BYTES = 4_000_000
MAX_ROWS = 10_000


def project_tags(tags):
    values = tags.split(";") if isinstance(tags, str) else tags if isinstance(tags, list) else ()
    return [t for v in values[:64] if (t := label(v))]


def sanitize(rows):
    if not isinstance(rows, list):
        raise ValueError("missing resource list")
    if len(rows) > MAX_ROWS:
        raise ValueError("too many resources")
    result = []
    seen = set()
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("invalid resource row")
        kind = row.get("type")
        if kind not in ("qemu", "lxc", "node"):
            continue
        vmid = valid_id(row.get("vmid"))
        node = label(row.get("node"))
        if kind == "node" and not node or kind != "node" and vmid is None:
            raise ValueError("invalid resource row")
        identity = ("node", node) if kind == "node" else (kind, vmid)
        if identity in seen:
            raise ValueError("duplicate resource row")
        seen.add(identity)
        status = row.get("status")
        values = {key: number(row.get(key)) for key in METRICS}
        # PVE reports 0 for used guest filesystem bytes when QEMU cannot observe them.
        if (kind == "qemu" or status == "stopped") and values["disk"] == 0:
            values["disk"] = None
        result.append(dict(
            type=kind, vmid=vmid, node=node,
            name=label(row.get("name"), node if kind == "node" else f"{kind}-{vmid}"),
            status=status if isinstance(status, str) and status in STATES else "unknown",
            pool=label(row.get("pool")), tags=project_tags(row.get("tags")),
            template=row.get("template") in (1, True), **values,
        ))
    return result


def packet_bytes(rows, stamp=None):
    packet = make_packet(rows, stamp)
    body = json.dumps(packet, separators=(",", ":")).encode("utf-8")
    if len(body) > MAX_BYTES:
        raise ValueError("packet too large")
    return body


def _run_limited(command, timeout=9, limit=MAX_BYTES, env=None):
    proc = subprocess.Popen(
        command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL, bufsize=0, env=env if env is not None else safe_env(),
        start_new_session=True,
    )
    selector = selectors.DefaultSelector()
    try:
        selector.register(proc.stdout, selectors.EVENT_READ)
        chunks = []
        total = 0
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise subprocess.TimeoutExpired(command, timeout)
            if not selector.select(remaining):
                raise subprocess.TimeoutExpired(command, timeout)
            data = os.read(proc.stdout.fileno(), 65536)
            if not data:
                break
            total += len(data)
            if total > limit:
                raise ValueError("response too large")
            chunks.append(data)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise subprocess.TimeoutExpired(command, timeout)
        proc.wait(timeout=remaining)
        if proc.returncode:
            raise subprocess.CalledProcessError(proc.returncode, command)
        return b"".join(chunks)
    finally:
        try:
            selector.close()
        except Exception:
            pass
        if proc.poll() is None:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except OSError:
                try:
                    proc.kill()
                except OSError:
                    pass
            try:
                proc.wait(timeout=1)
            except subprocess.TimeoutExpired:
                pass
        try:
            proc.stdout.close()
        except OSError:
            pass


def read_native(peer=None):
    command = (*SSH, peer_name(peer), *GET) if peer else GET
    payload = _run_limited(command)
    return sanitize(json.loads(payload))


def make_packet(rows, stamp=None):
    return {"schema": 1, "at": time.time() if stamp is None else stamp, "resources": rows}


def unpack(packet):
    if not isinstance(packet, dict) or packet.get("schema") != 1:
        raise ValueError("unknown format")
    stamp = number(packet.get("at"))
    if not stamp or stamp > time.time() + 15:
        raise ValueError("invalid timestamp")
    return stamp, sanitize(packet.get("resources"))


def safe_read_cache(path, limit=MAX_BYTES):
    """Open a regular cache file without following symlinks or blocking on FIFOs."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    fd = os.open(path, flags)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("cache must be a regular file")
        if info.st_size > limit:
            raise ValueError("file too large")
        chunks = []
        total = 0
        while True:
            chunk = os.read(fd, min(65536, limit + 1 - total))
            if not chunk:
                break
            total += len(chunk)
            if total > limit:
                raise ValueError("file too large")
            chunks.append(chunk)
        return b"".join(chunks)
    finally:
        os.close(fd)


class Inventory:
    def __init__(self, cfg):
        self.cfg = cfg
        self.client = Client(cfg.ca) if cfg.mode == "api" else None
        self.guests = ()
        self.stamp = None
        self.previous = {}
        self.status = "waiting"

    def _read_cache(self):
        body = safe_read_cache(self.cfg.cache, MAX_BYTES)
        return unpack(json.loads(body))

    def poll(self):
        try:
            if self.cfg.mode == "cache":
                stamp, rows = self._read_cache()
            elif self.cfg.mode == "api":
                headers = {}
                token = os.getenv(self.cfg.token_env, "")
                if token and (not token.isascii() or any(ord(c) < 32 or ord(c) == 127 for c in token)):
                    token = ""
                if token:
                    headers["Authorization"] = "PVEAPIToken=" + token
                code, data = self.client.get(
                    self.cfg.pve_url + "/api2/json/cluster/resources", headers,
                    timeout=4, limit=MAX_BYTES,
                )
                if not isinstance(data, dict):
                    if code and not 200 <= code < 300:
                        self.status = f"HTTP {code}"
                    else:
                        self.status = "no connection" if not code else "read error"
                    return
                rows = sanitize(data.get("data"))
                stamp = time.time()
            else:
                rows = read_native(self.cfg.peer if self.cfg.mode == "ssh" else None)
                stamp = time.time()
            if self.stamp is not None and stamp < self.stamp:
                self.status = "stale sample"
                return
            if stamp != self.stamp:
                dt = stamp - self.stamp if self.stamp is not None else 0
                self.guests = entities(rows, self.previous, dt if 0 < dt < 90 else 0)
                self.previous = {(r["type"], r["node"], r["vmid"]): r for r in rows}
            self.stamp = stamp
            self.status = "OK"
        except (OSError, ValueError, subprocess.SubprocessError, RecursionError):
            self.status = "read error"


def entities(rows, previous=None, dt=0):
    result = []
    for row in rows:
        kind = row["type"]
        name = row["name"]
        state = "template" if row["template"] else row["status"]
        cpu = number(row.get("cpu"), 1)
        key = (kind, row["node"], row["vmid"])
        before = (previous or {}).get(key, {})
        if row["uptime"] is not None and row["uptime"] < (before.get("uptime") or 0):
            before = {}
        throughput = [rate(row.get(k), before.get(k), dt) for k in ("netin", "netout", "diskread", "diskwrite")]
        result.append(Entity(
            f'{kind}:{row["node"] if kind == "node" else row["vmid"]}', name,
            {"qemu": "VM", "lxc": "CT", "node": "PVE"}[kind], row["vmid"] or 0, state,
            row["node"], row["pool"], tuple(row["tags"]), None if cpu is None else 100 * cpu,
            row["mem"], row["maxmem"], row["disk"], row["maxdisk"], row["uptime"], *throughput[:2],
            rd=throughput[2], wr=throughput[3],
        ))
    return tuple(sorted(result, key=lambda r: (r.kind == "PVE", r.ident, r.name)))
