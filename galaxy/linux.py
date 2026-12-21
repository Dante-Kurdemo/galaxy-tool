"""Linux counters. Rates are deltas of monotonic counters; first samples stay unknown."""
from __future__ import annotations

import os
import time
from collections import defaultdict, deque
from pathlib import Path

from .common import Entity, label, percent, rate

CG = Path("/sys/fs/cgroup")


def read(path):
    try:
        return Path(path).read_text(errors="replace").strip()
    except OSError:
        return ""


def integer(text):
    try:
        return int(text)
    except (ValueError, TypeError):
        return None


def fields(text):
    result = {}
    for line in text.splitlines():
        bits = line.split()
        if len(bits) >= 2:
            result[bits[0].rstrip(":")] = integer(bits[1])
    return result


def delta_cpu(counters, previous):
    if not previous or len(counters) != len(previous):
        return None
    delta = [a-b for a,b in zip(counters, previous)]
    if not delta or sum(delta) <= 0 or min(delta) < 0:
        return None
    return percent(sum(delta) - sum(delta[3:5]), sum(delta))


def parse_default_routes(v4, v6):
    candidates = []
    for line in v4.splitlines()[1:]:
        cols = line.split()
        if len(cols) > 7 and cols[1] == "00000000" and cols[7] == "00000000" and cols[0] != "lo":
            try:
                flags = int(cols[3], 16)
                metric = int(cols[6]) if cols[6].isdecimal() else 0
            except ValueError:
                continue
            if flags & 0x1:
                candidates.append((metric, 0, cols[0]))
    for line in v6.splitlines():
        cols = line.split()
        if len(cols) > 9 and cols[0] == "0" * 32 and cols[1] == "00" and cols[9] != "lo":
            try:
                metric = int(cols[5], 16)
                flags = int(cols[8], 16)
            except ValueError:
                continue
            if flags & 0x1:
                candidates.append((metric, 1, cols[9]))
    return min(candidates)[2] if candidates else ""


def net_device():
    return parse_default_routes(read("/proc/net/route"), read("/proc/net/ipv6_route"))


def net_counters(device):
    for line in read("/proc/net/dev").splitlines():
        name, sep, values = line.partition(":")
        if sep and name.strip() == device:
            v = values.split()
            try:
                if len(v) >= 16:
                    return int(v[0]), int(v[8])
            except ValueError:
                return None, None
    return None, None


def parse_cgroup_mount(mountinfo):
    for line in mountinfo.splitlines():
        before, sep, after = line.partition(" - ")
        if not sep:
            continue
        left, right = before.split(), after.split()
        if len(left) >= 5 and len(right) >= 2 and right[0] == "cgroup2":
            return Path(left[4]), left[3]
    return None, None


def parse_cgroup_path(text):
    for line in text.splitlines():
        parts = line.split(":", 2)
        if len(parts) == 3 and parts[0] == "0" and parts[1] == "":
            return parts[2].strip() or "/"
    return "/"


def cgroup_parts(value):
    parts = [p for p in str(value or "/").split("/") if p not in ("", ".")]
    if any(p == ".." for p in parts):
        return None
    return parts


def cgroup_relative(root, path):
    root_parts = cgroup_parts(root)
    path_parts = cgroup_parts(path)
    if root_parts is None or path_parts is None:
        return None
    if path_parts[:len(root_parts)] != root_parts:
        return None
    return "/".join(path_parts[len(root_parts):])


def cgroup_dirs(mount, relative):
    if mount is None or relative is None:
        return []
    parts = cgroup_parts(relative)
    if parts is None:
        return []
    result = [Path(mount)]
    current = Path(mount)
    for part in parts:
        current = current / part
        result.append(current)
    return result


def effective_limit(mount, relative, filename, parser):
    best = None
    for directory in cgroup_dirs(mount, relative):
        value = parser(read(directory / filename))
        if value is not None:
            best = value if best is None else min(best, value)
    return best


def cpu_quota(text):
    bits = text.split()
    if len(bits) == 2 and bits[0] != "max":
        quota, period = integer(bits[0]), integer(bits[1])
        if quota and period and quota > 0 and period > 0:
            return quota / period
    return None


def parse_memory_limit(text):
    if not text or text == "max":
        return None
    value = integer(text)
    return value if value is not None and value > 0 else None


def parse_swap_limit(text):
    if not text or text == "max":
        return None
    value = integer(text)
    return value if value is not None and value >= 0 else None


def disk_counters(cgroup=None):
    fsdev = os.stat("/").st_dev
    root = f"{os.major(fsdev)}:{os.minor(fsdev)}"
    path = Path(cgroup) if cgroup is not None else CG
    for line in read(path/"io.stat").splitlines():
        device, *rest = line.split()
        if device == root:
            values = dict(kv.split("=", 1) for kv in rest if "=" in kv)
            rd, wr = integer(values.get("rbytes")), integer(values.get("wbytes"))
            if rd is not None or wr is not None:
                return rd, wr
    for line in read("/proc/diskstats").splitlines():
        cols = line.split()
        if len(cols) > 9 and ":".join(cols[:2]) == root:
            try:
                return int(cols[5])*512, int(cols[9])*512
            except ValueError:
                break
    return None, None


def pressure(resource, container, cgroup_dir=None):
    base = Path(cgroup_dir) if cgroup_dir is not None else CG
    paths = (base/f"{resource}.pressure",) if container else (Path("/proc/pressure")/resource,)
    for path in paths:
        for line in read(path).splitlines():
            if line.startswith("some "):
                for part in line.split():
                    if part.startswith("avg10="):
                        try:
                            return float(part[6:])
                        except ValueError:
                            return None
    return None


class Local:
    def __init__(self):
        self.prev = {}
        self.proc_prev = {}
        self.history = defaultdict(lambda: deque(maxlen=120))
        self.time = None
        self.process_time = None
        self.processes = ()
        self.tick_hz = os.sysconf("SC_CLK_TCK")
        self.page = os.sysconf("SC_PAGE_SIZE")
        mountinfo = read("/proc/self/mountinfo")
        self.lxcfs = "lxcfs" in mountinfo
        self.mount, self.cgroup_root = parse_cgroup_mount(mountinfo)
        raw_cgroup = parse_cgroup_path(read("/proc/self/cgroup")) if self.mount else None
        self.cgroup_rel = cgroup_relative(self.cgroup_root, raw_cgroup) if raw_cgroup is not None else None
        markers = Path("/.dockerenv").exists() or Path("/run/systemd/container").exists() or self.lxcfs
        namespace_root = bool(self.mount and self.cgroup_root not in ("", "/"))
        self.container = markers or namespace_root
        self.scope = "container" if self.container else "host"
        self.clock = time.monotonic
        self.device = net_device()
        self.host = label(os.uname().nodename, "linux")
        self._route_age = 0.0

    def _cgroup_dir(self):
        directories = cgroup_dirs(self.mount, self.cgroup_rel)
        return directories[-1] if directories else None

    def _cgroup_read(self, name):
        directory = self._cgroup_dir()
        return read(directory / name) if directory is not None else ""

    def processes_sample(self, now, mem_total):
        before = self.proc_prev
        new, rows = {}, []
        dt = now - self.process_time if self.process_time is not None else 0
        try:
            proc_paths = list(Path("/proc").iterdir())
        except OSError:
            proc_paths = []
        for path in proc_paths:
            if not path.name.isdecimal():
                continue
            stat = read(path/"stat")
            name_end = stat.rfind(")")
            if name_end < 0:
                continue
            data = stat[name_end+2:].split()
            if len(data) < 22:
                continue
            try:
                name = label(stat[stat.find("(")+1:name_end], "process")
                pid, start = int(path.name), int(data[19])
                ticks = int(data[11])+int(data[12])
                rss = max(0,int(data[21]))*self.page
                threads = int(data[17])
            except ValueError:
                continue
            key = (pid, start)
            new[key] = ticks
            cpu = rate(ticks, before.get(key), dt)
            state = {"R":"run","S":"sleep","D":"wait","T":"stop","Z":"zombie","I":"idle"}.get(data[0],"?")
            rows.append(Entity(f"pid:{pid}:{start}",name,"PID",pid,state,
                               cpu=None if cpu is None else 100*cpu/self.tick_hz,
                               used=rss,limit=mem_total,threads=threads))
        self.proc_prev, self.process_time = new, now
        self.processes = tuple(sorted(rows,key=lambda x:(-(x.cpu or 0),-(x.used or 0),x.ident)))

    def sample(self):
        now = self.clock()
        dt = now-self.time if self.time is not None else 0
        self.time = now
        stats = read("/proc/stat")
        cpus = {}
        for line in stats.splitlines():
            if line.startswith("cpu"):
                name,*rest = line.split()
                try:
                    cpus[name] = tuple(int(v) for v in rest[:8])
                except ValueError:
                    continue
        host_total = cpus.get("cpu",())
        try:
            available_cpus = len(os.sched_getaffinity(0))
        except OSError:
            available_cpus = len(cpus) - 1 if len(cpus) > 1 else 0

        # Network route is rechecked periodically and counters restart on a source change.
        if now - self._route_age > 15:
            self.device = net_device()
            self._route_age = now
        rx, tx = net_counters(self.device)
        rd, wr = disk_counters(self._cgroup_dir() if self.container else None)

        container_cpu_available = False
        cpu_scope = "unavailable"
        cpu = None
        cores = []
        core_count = 0
        if self.container and self.mount:
            usage_usec = integer((fields(self._cgroup_read("cpu.stat")) or {}).get("usage_usec"))
            quota = effective_limit(self.mount, self.cgroup_rel, "cpu.max", cpu_quota)
            capacity = float(available_cpus) if available_cpus else None
            if quota is not None:
                capacity = min(capacity, quota) if capacity is not None else quota
            if usage_usec is not None and capacity and capacity > 0:
                previous = self.prev.get("cg_usec")
                self.prev["cg_usec"] = usage_usec
                delta = rate(usage_usec, previous, dt)
                cpu = min(100, delta/(10000*capacity)) if delta is not None else None
                core_count = capacity
                cpu_scope = "cgroup"
                container_cpu_available = True
        if not container_cpu_available:
            if (not self.container or self.lxcfs) and host_total:
                cpu = delta_cpu(host_total, self.prev.get("cpu"))
                cores = [delta_cpu(v, self.prev.get(k)) for k, v in cpus.items() if k != "cpu"]
                core_count = len(cores)
                cpu_scope = "lxcfs" if self.container else "host"
            elif self.container and not self.lxcfs:
                core_count = 0
        if not self.container or self.lxcfs:
            self.prev.update(cpus)

        mem = fields(read("/proc/meminfo"))
        host_total_mem = mem.get("MemTotal")
        host_total_mem = host_total_mem*1024 if host_total_mem is not None else None
        host_available = mem.get("MemAvailable")
        host_available = host_available*1024 if host_available is not None else None
        mem_scope = "unavailable"
        used = total_mem = None
        swap_total = swap_free = None
        if self.container:
            if self.mount:
                current = integer(self._cgroup_read("memory.current"))
                limit = effective_limit(self.mount, self.cgroup_rel, "memory.max", parse_memory_limit)
                if current is not None and limit is not None:
                    used, total_mem, mem_scope = current, limit, "cgroup"
                swap_limit = effective_limit(self.mount, self.cgroup_rel, "memory.swap.max", parse_swap_limit)
                swap_now = integer(self._cgroup_read("memory.swap.current"))
                if swap_limit is not None and swap_now is not None:
                    swap_total = swap_limit // 1024
                    swap_free = max(0, (swap_limit - swap_now) // 1024)
            if mem_scope == "unavailable" and self.lxcfs and host_total_mem and host_available is not None:
                used, total_mem, mem_scope = host_total_mem-host_available, host_total_mem, "lxcfs"
            if self.lxcfs:
                st, sf = mem.get("SwapTotal"), mem.get("SwapFree")
                if swap_total is None and st is not None and sf is not None:
                    swap_total, swap_free = st, sf
        else:
            if host_total_mem and host_available is not None:
                used, total_mem, mem_scope = host_total_mem-host_available, host_total_mem, "host"
            st, sf = mem.get("SwapTotal"), mem.get("SwapFree")
            if st is not None and sf is not None:
                swap_total, swap_free = st, sf
        if cpu_scope == "unavailable" and mem_scope == "unavailable":
            raise RuntimeError("Linux counters unavailable")
        if swap_total is None or swap_free is None:
            swap_now = swap_max = None
        else:
            swap_now, swap_max = (swap_total-swap_free)*1024, swap_total*1024

        raw = fields(stats)
        counters = {"rx":rx,"tx":tx,"rd":rd,"wr":wr,"ctx":raw.get("ctxt"),"fork":raw.get("processes"),"irq":raw.get("intr")}
        if getattr(self, "_last_device", self.device) != self.device:
            self.prev["rx"] = self.prev["tx"] = None
        self._last_device = self.device
        rates = {k:rate(v,self.prev.get(k),dt) for k,v in counters.items()}
        self.prev.update(counters)
        try:
            fs = os.statvfs("/")
            fs_total,fs_used = fs.f_blocks*fs.f_frsize,(fs.f_blocks-fs.f_bfree)*fs.f_frsize
        except OSError:
            fs_total = fs_used = None
        load = read("/proc/loadavg").split()
        tasks = load[3].split("/") if len(load)>3 else []
        uptime = read("/proc/uptime").split()
        try:
            load_values = tuple(float(i) for i in load[:3])
        except ValueError:
            load_values = ()
        try:
            up = float(uptime[0]) if uptime else None
        except ValueError:
            up = None
        if self.process_time is None or now-self.process_time >= 1.9:
            self.processes_sample(now,total_mem)
        sample = dict(cpu=cpu,cores=cores,core_count=core_count,mem=used,mem_max=total_mem,
                      ram=percent(used,total_mem),fs=fs_used,fs_max=fs_total,
                      disk=percent(fs_used,fs_total),swap=swap_now,swap_max=swap_max,
                      load=load_values,up=up,
                      runnable=raw.get("procs_running"),blocked=raw.get("procs_blocked"),
                      tasks=integer(tasks[1]) if len(tasks)>1 else None,
                      psi_cpu=pressure("cpu",self.container,self._cgroup_dir()),
                      psi_mem=pressure("memory",self.container,self._cgroup_dir()),
                      psi_io=pressure("io",self.container,self._cgroup_dir()),
                      hostname=self.host,iface=label(self.device or "") or "",container=self.container,
                      scope=self.scope,cpu_scope=cpu_scope,mem_scope=mem_scope,
                      disk_scope="device" if rd is not None or wr is not None else "unavailable",
                      at=now,**rates)
        for k in ("cpu","ram","rx","tx","rd","wr","ctx","fork","irq","psi_cpu","psi_mem","psi_io"):
            self.history[k].append(sample[k])
        sample["hist"] = {k:tuple(v) for k,v in self.history.items()}
        return sample,self.processes
