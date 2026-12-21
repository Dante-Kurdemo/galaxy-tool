"""Independent polling loops. Data publication is atomic, drawing never waits for I/O."""
from __future__ import annotations

import os
import queue
import re
import threading
import time
from dataclasses import replace
from urllib.parse import quote

from .api import Client
from .common import Service, model_label, number
from .linux import Local
from .proxmox import Inventory, entities, sanitize

COOKIE_VALUE = re.compile(r"[A-Za-z0-9._~+/=-]{1,512}")
LOOP_LIMITS = {"local": 5.0, "pve": 30.0, "services": 10.0, "panel": 25.0}
PROBE_TIMEOUT = 5.0


def probe_backoff(misses):
    return min(30.0, 2.0 ** (1 + misses))


def valid_cookie_token(value):
    return isinstance(value, str) and bool(COOKIE_VALUE.fullmatch(value))


def observe(client, ep):
    begin = time.monotonic()
    code, body = client.get(ep.url, timeout=1.35, kind="status" if ep.http_only else "json", limit=256_000)
    completed = time.monotonic()
    rtt = (completed - begin) * 1000 if code else None
    status = "down"
    if not code:
        status = "down"
    elif not 200 <= code < 300:
        status = f"HTTP {code}"
    elif ep.http_only:
        status = "online"
    elif isinstance(body, dict):
        ok, state = body.get("ok"), body.get("status")
        if ok is False or state in ("degraded", "error", "down", "failed"):
            status = "alarm"
        elif ok is True or state in ("online", "ok", "up", "healthy", "ready", "running"):
            status = "online"
    if not isinstance(body, dict) or not 200 <= code < 300:
        body = {}
    model = model_label(body.get("engine") or body.get("model"))
    origin = "configuration" if model else ""
    calls = body.get("recent_model_calls")
    calls = [c for c in calls if isinstance(c, dict) and c.get(ep.subject_field, ep.name) == ep.name] if isinstance(calls, list) else None
    recent = max(calls or [], key=lambda c: str(c.get("ts", "")), default={})
    if not model:
        model = model_label(recent.get("route"))
        if model:
            origin = "last call"
    return Service(
        ep.name, ep.vmid, status, rtt, number(body.get("uptime_s")), model, origin,
        number(recent.get("ms")), None if calls is None else len(calls),
        len(body["modules"]) if isinstance(body.get("modules"), list) else None, at=completed,
    )


def probe_sample(previous, current, now):
    healthy = current.status == "online"
    history = (*previous.hist, current.rtt if healthy else None)[-60:]
    return replace(
        current, hist=history,
        failed_since=None if healthy else previous.failed_since or now,
        last_success=now if healthy else previous.last_success,
    )


def count_list(data, key):
    if isinstance(data, dict):
        if data.get("error") or data.get("available") is False:
            return None
        data = data.get(key)
    return len(data) if isinstance(data, list) else None


class Monitor:
    def __init__(self, cfg):
        self.cfg = cfg
        self.stop = threading.Event()
        self.lock = threading.Lock()
        self.threads = []
        self.started = 0.0
        self.heartbeats = {}
        self.data = {
            "local": {}, "procs": (), "resources": (), "pve_time": None, "pve_status": "waiting",
            "services": {e.name: Service(e.name, e.vmid, "waiting") for e in cfg.endpoints}, "panel": {},
        }
        self.selected = cfg.endpoints[0].name if cfg.endpoints else ""

    def publish(self, **values):
        with self.lock:
            self.data.update(values)

    def heartbeat(self, name, now=None):
        with self.lock:
            self.heartbeats[name] = time.monotonic() if now is None else now

    def publish_source(self, name, healthy, **values):
        # Record the observed outage and the last successful read in the same snapshot.
        now = time.time()
        with self.lock:
            since = self.data.get(name + "_since")
            values[name + "_since"] = None if healthy else since or now
            if healthy:
                values[name + "_success"] = now
            self.data.update(values)

    def _loops(self):
        now = time.monotonic()
        result = {}
        with self.lock:
            beats = self.heartbeats.copy()
        for thread in self.threads:
            name = thread.name[:-5] if thread.name.endswith("_loop") else thread.name
            beat = beats.get(name)
            limit = LOOP_LIMITS.get(name, 15.0)
            age = None if beat is None else max(0.0, now - beat)
            stalled = (not thread.is_alive()) or (
                age is None and now - self.started > limit
            ) or (age is not None and age > limit)
            result[name] = {"alive": thread.is_alive(), "stalled": stalled,
                            "started": bool(self.started), "age": age,
                            "limit": limit}
        return result

    def snapshot(self):
        with self.lock:
            data = self.data.copy()
        loops = self._loops()
        if loops:
            data["loops"] = loops
        # Optional authorized panel inventory is an explicit cache substitution.
        alternative = data.get("lab_inventory")
        source = self.cfg.mode
        if self.cfg.allow_panel_inventory and self.cfg.mode == "cache" and alternative:
            stamp, resources = alternative
            if (stamp > (data["pve_time"] or 0) and time.time() - stamp <= 45
                    and resources):
                data["inventory_base"] = {
                    "status": data.get("pve_status"), "time": data.get("pve_time"),
                    "since": data.get("pve_since"),
                }
                data.update(resources=resources, pve_time=stamp, pve_status="OK")
                source = "panel"
        data["inventory_source"] = source
        return data

    def select_service(self, name):
        with self.lock:
            self.selected = name

    def start(self):
        loops = [self.local_loop]
        if self.cfg.mode != "off":
            loops.append(self.pve_loop)
        if self.cfg.endpoints:
            loops.append(self.services_loop)
        if self.cfg.panel:
            loops.append(self.panel_loop)
        self.started = time.monotonic()
        for target in loops:
            t = threading.Thread(target=target, name=target.__name__, daemon=True)
            t.start()
            self.threads.append(t)

    def close(self):
        self.stop.set()
        deadline = time.monotonic() + 1.5
        for thread in self.threads:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            thread.join(timeout=min(remaining, 0.4))

    def local_loop(self):
        local = Local()
        while not self.stop.is_set():
            start = time.monotonic()
            try:
                sample, procs = local.sample()
                self.publish_source("local", True, local=sample, procs=procs)
            except Exception:
                self.publish_source("local", False, local={}, procs=())
            self.heartbeat("local")
            self.stop.wait(max(.1, 1 - (time.monotonic() - start)))

    def pve_loop(self):
        try:
            inv = Inventory(self.cfg)
        except (ValueError, OSError):
            self.publish_source("pve", False, pve_status="check CA")
            self.heartbeat("pve")
            return
        while not self.stop.is_set():
            try:
                inv.poll()
            except Exception:
                inv.status = "read error"
            self.publish_source("pve", inv.status == "OK", resources=inv.guests, pve_time=inv.stamp, pve_status=inv.status)
            self.heartbeat("pve")
            self.stop.wait(2 if self.cfg.mode == "cache" else 10)

    def services_loop(self):
        client = Client()
        endpoints = self.cfg.endpoints
        due = {e: 0.0 for e in endpoints}
        misses = {e: 0 for e in endpoints}
        entries = self.data["services"].copy()
        workers = {}
        results = queue.Queue()
        generation = 0

        def worker(ep, token):
            try:
                row = observe(client, ep)
                results.put((token, ep, row))
            except Exception:
                results.put((token, ep, None))

        def record(ep, row):
            if row is None:
                row = Service(ep.name, ep.vmid, "down", at=time.monotonic())
            row = replace(row, at=time.monotonic())
            good = row.status == "online"
            entries[ep.name] = probe_sample(entries[ep.name], row, time.time())
            misses[ep] = 0 if good else min(misses[ep] + 1, 4)
            # Back off a dead service independently of the rest.
            due[ep] = time.monotonic() + probe_backoff(misses[ep])

        while not self.stop.is_set():
            now = time.monotonic()
            for ep in endpoints:
                if ep not in workers and due[ep] <= now:
                    generation += 1
                    workers[ep] = {"token": generation, "started": now, "timed_out": False}
                    threading.Thread(target=worker, args=(ep, generation), name="probe", daemon=True).start()
            changed = False
            while True:
                try:
                    token, ep, row = results.get_nowait()
                except queue.Empty:
                    break
                info = workers.get(ep)
                if info is None or info["token"] != token:
                    continue
                workers.pop(ep, None)
                if info["timed_out"]:
                    # Reject a late result; the slot stays occupied until the worker actually ends.
                    continue
                record(ep, row)
                changed = True
            current_time = time.monotonic()
            for ep, info in workers.items():
                if not info["timed_out"] and current_time - info["started"] > PROBE_TIMEOUT:
                    info["timed_out"] = True
                    record(ep, Service(ep.name, ep.vmid, "timeout", at=time.monotonic()))
                    changed = True
            if changed:
                self.publish(services=entries.copy())
            self.heartbeat("services")
            # At most one live worker per service; a slow socket cannot accumulate threads.
            self.stop.wait(0.05)

    def panel_loop(self):
        client = Client()
        base = self.cfg.panel_base
        token = os.getenv(self.cfg.session_env, "")
        if not valid_cookie_token(token):
            token = ""
        headers = {"Cookie": self.cfg.cookie_name + "=" + token} if token else {}
        next_auth = next_release = 0.0
        auth_errors = []
        release_errors = []
        data = {}
        while not self.stop.is_set():
            try:
                now = time.monotonic()
                errors = []
                public_code, public, public_err = client.fetch(base + self.cfg.public_health_path, limit=8192)
                if public_code != 200:
                    errors.append(f"health HTTP {public_code}" if public_code else "health transport error")
                elif public_err == "invalid json":
                    errors.append("health malformed JSON")
                elif public_err:
                    errors.append("health read error")
                data["adapter"] = public_code == 200 and isinstance(public, dict) and public.get("ok") is True
                data["sessions"] = number(public.get("sessions")) if isinstance(public, dict) else None
                if now >= next_release:
                    release_errors = []
                    code, ver, err = client.fetch("http://127.0.0.1:8080/VERSION", kind="text", limit=96)
                    release = ver.strip() if isinstance(ver, str) else ""
                    valid_release = bool(re.fullmatch(r"v?\d{1,3}(?:\.\d{1,3}){1,4}", release))
                    if code != 200:
                        release_errors.append(f"release HTTP {code}" if code else "release transport error")
                    elif err:
                        release_errors.append("release malformed text" if err in ("invalid json", "invalid text") else "release read error")
                    elif not valid_release:
                        release_errors.append("release malformed response")
                    data["release"] = release if valid_release else None
                    next_release = now + 60
                errors.extend(release_errors)
                if now >= next_auth:
                    auth_errors = []
                    code, health, health_err = client.fetch(base + "/api/v1/health", headers)
                    if code != 200:
                        if code not in (401, 403):
                            auth_errors.append(f"api HTTP {code}" if code else "api transport error")
                    elif health_err:
                        auth_errors.append("api malformed JSON" if health_err == "invalid json" else "api read error")
                    elif not isinstance(health, dict):
                        auth_errors.append("api unexpected JSON")
                    data["api"] = code
                    denied = set()
                    routes = (("tasks", "tasks", "tasks"), ("schedule", "routines", "routines"),
                              ("skills", "skills", "skills"), ("consensus", "consensus", "levels"),
                              ("models", self.cfg.models_route, "model_rows"))
                    for name, route, field in routes:
                        result = None
                        if code == 200 and isinstance(health, dict):
                            route_code, result, route_err = client.fetch(base + "/api/v1/" + route, headers)
                            if route_code in (401, 403):
                                denied.add(route_code)
                            elif route_code != 200:
                                auth_errors.append(f"{name} HTTP {route_code}" if route_code else f"{name} transport error")
                            elif route_err:
                                auth_errors.append(f"{name} malformed JSON" if route_err == "invalid json" else f"{name} read error")
                            elif not isinstance(result, (dict, list)):
                                auth_errors.append(f"{name} unexpected JSON")
                        data[name] = count_list(result, field)
                    with self.lock:
                        selected = self.selected
                    topics = None
                    if code == 200 and selected:
                        topics_code, topics, topics_err = client.fetch(
                            base + "/api/v1/chat/threads?mode=tech&" + self.cfg.subject_param + "=" + quote(selected, safe=""),
                            headers,
                        )
                        if topics_code in (401, 403):
                            denied.add(topics_code)
                        elif topics_code != 200:
                            auth_errors.append(f"threads HTTP {topics_code}" if topics_code else "threads transport error")
                        elif topics_err:
                            auth_errors.append("threads malformed JSON" if topics_err == "invalid json" else "threads read error")
                        elif not isinstance(topics, (dict, list)):
                            auth_errors.append("threads unexpected JSON")
                    data["counts_auth"] = code if code in (401, 403) else min(denied, default=None)
                    data.update(topics=count_list(topics, "threads"), topics_for=selected)
                    inventory = None
                    if code == 200 and self.cfg.mode == "cache" and self.cfg.allow_panel_inventory:
                        lab_code, lab, lab_err = client.fetch(base + "/api/v1/lab-data", headers)
                        if lab_code != 200:
                            auth_errors.append(f"lab-data HTTP {lab_code}" if lab_code else "lab-data transport error")
                        elif lab_err:
                            auth_errors.append("lab-data malformed JSON" if lab_err == "invalid json" else "lab-data read error")
                        elif not isinstance(lab, dict) or not isinstance(lab.get("guests"), list):
                            auth_errors.append("lab-data malformed JSON")
                        else:
                            stamp = number(lab.get("ts"))
                            if stamp and -10 <= time.time() - stamp <= 45:
                                try:
                                    inventory = (stamp, entities(sanitize(lab["guests"])))
                                except (ValueError, TypeError):
                                    auth_errors.append("lab-data malformed inventory")
                    self.publish(lab_inventory=inventory)
                    next_auth = now + (12 if code == 200 else 60)
                errors.extend(auth_errors)
                unique_errors = list(dict.fromkeys(errors))[:8]
                data["errors"] = unique_errors
                data["server_errors"] = sum(1 for e in unique_errors if "HTTP 5" in e)
                data["json_errors"] = sum(1 for e in unique_errors if "malformed JSON" in e)
                healthy = (data.get("api") == 200 and not data.get("counts_auth") and data.get("adapter")
                           and not unique_errors)
                self.publish_source("panel", healthy, panel=data.copy())
            except Exception:
                self.publish_source("panel", False, panel=data.copy())
            self.heartbeat("panel")
            self.stop.wait(5)
