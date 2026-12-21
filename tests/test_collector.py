"""Collector freshness, panel and optional-inventory regression tests."""
import os
import threading
import time
import unittest
from dataclasses import replace
from unittest.mock import patch

from galaxy.collect import Monitor, valid_cookie_token
from galaxy.common import Entity, Service
from galaxy.config import Config, Endpoint, load_config
from galaxy.dashboard import Dashboard
from galaxy.screen import Frame

CFG = Config("Lab", "cache", "", "", "", "", (), False, "galaxy")


def render(d, data, size=(100, 30)):
    f = d.draw(*size, data, 0)
    return "\n".join("".join(c for c, style in row) for row in f.rows)


class CollectorTests(unittest.TestCase):
    def test_probe_cookie_validation(self):
        for value in ("abc", "A-Z_0.9~+/=", "a" * 512):
            self.assertTrue(valid_cookie_token(value))
        for value in ("", "a;b", "a b", "x\r\ny", "é", "a" * 513):
            self.assertFalse(valid_cookie_token(value))

    def test_panel_errors_survive_health_success_and_cookie_denial(self):
        endpoints = (Endpoint("probe", "http://127.0.0.1/health", None, False),)
        cfg = replace(CFG, endpoints=endpoints, panel=True, allow_panel_inventory=True)
        monitor = Monitor(cfg)
        calls = []

        class FakeClient:
            def fetch(self, url, headers=None, timeout=1.5, kind="json", limit=2_000_000):
                calls.append((url, headers, kind))
                if url.endswith("/healthz"):
                    return 200, {"ok": True, "sessions": 3}, None
                if url.endswith("/VERSION"):
                    return 200, "1.2.3", None
                if url.endswith("/api/v1/health"):
                    return 200, {}, None
                if url.endswith("/api/v1/tasks"):
                    return 502, None, None
                if url.endswith("/api/v1/routines"):
                    return 200, None, "invalid json"
                if url.endswith("/api/v1/skills"):
                    return 404, None, None
                if url.endswith("/api/v1/consensus"):
                    return 0, None, "transport"
                if url.endswith("/api/v1/lab-data"):
                    return 403, None, None
                return 200, {"model_rows": [], "levels": []}, None

        fake = FakeClient()
        with patch.dict(os.environ, {"GALAXY_PANEL_SESSION": "abc123"}, clear=False), \
                patch("galaxy.collect.Client", return_value=fake):
            worker = threading.Thread(target=monitor.panel_loop, daemon=True)
            worker.start()
            deadline = time.monotonic() + 2
            while time.monotonic() < deadline:
                data = monitor.snapshot()
                if data.get("panel", {}).get("errors"):
                    break
                time.sleep(0.03)
            monitor.close()
            worker.join(timeout=2)
        data = monitor.snapshot()
        self.assertIsNotNone(data.get("panel_since"))
        self.assertIn("tasks HTTP 502", data["panel"]["errors"])
        self.assertIn("schedule malformed JSON", data["panel"]["errors"])
        self.assertIn("skills HTTP 404", data["panel"]["errors"])
        self.assertIn("consensus transport error", data["panel"]["errors"])
        self.assertIn("lab-data HTTP 403", data["panel"]["errors"])
        self.assertGreaterEqual(data["panel"]["server_errors"], 1)
        self.assertGreaterEqual(data["panel"]["json_errors"], 1)
        auth_calls = [headers for url, headers, _ in calls if url.endswith("/api/v1/health")]
        self.assertTrue(auth_calls and auth_calls[0].get("Cookie") == "session=abc123")

    def test_panel_invalidation_omits_bad_cookie(self):
        cfg = replace(CFG, panel=True)
        monitor = Monitor(cfg)
        headers_seen = []

        class FakeClient:
            def fetch(self, url, headers=None, timeout=1.5, kind="json", limit=2_000_000):
                if url.endswith("/api/v1/health"):
                    headers_seen.append(headers or {})
                    monitor.close()
                    return 401, None, None
                if url.endswith("/healthz"):
                    return 200, {"ok": True}, None
                if "VERSION" in url:
                    return 200, "1.0", None
                return 200, {"tasks": []}, None

        with patch.dict(os.environ, {"GALAXY_PANEL_SESSION": "bad;cookie"}, clear=False), \
                patch("galaxy.collect.Client", return_value=FakeClient()):
            monitor.panel_loop()
        self.assertTrue(headers_seen)
        self.assertNotIn("Cookie", headers_seen[0])

    def test_panel_inventory_requires_opt_in_and_keeps_base_error(self):
        now = time.time()
        guests = (Entity("lxc:102", "db", "CT", 102, "running"),)
        base = Monitor(CFG)
        base.publish(pve_status="read error", pve_time=None, pve_since=now - 5)
        base.publish(lab_inventory=(now, guests))
        self.assertEqual(base.snapshot()["inventory_source"], "cache")
        self.assertEqual(base.snapshot()["resources"], ())
        opted = Monitor(replace(CFG, allow_panel_inventory=True))
        opted.publish(pve_status="read error", pve_time=None, pve_since=now - 5)
        opted.publish(lab_inventory=(now, guests))
        state = opted.snapshot()
        self.assertEqual(state["inventory_source"], "panel")
        self.assertEqual(state["resources"], guests)
        self.assertEqual(state["inventory_base"]["status"], "read error")
        d = Dashboard(opted.cfg)
        d.problems = True
        text = render(d, state)
        self.assertIn("PVE base", text)
        self.assertIn("Inventory read error", text)

    def test_empty_panel_inventory_does_not_replace_cache_or_mask_errors(self):
        now = time.time()
        monitor = Monitor(replace(CFG, allow_panel_inventory=True))
        monitor.publish(pve_status="OK", pve_time=now - 5, resources=(Entity("lxc:102", "db", "CT", 102, "running"),))
        monitor.publish(lab_inventory=(now, ()))
        state = monitor.snapshot()
        self.assertEqual(state["inventory_source"], "cache")
        self.assertEqual(len(state["resources"]), 1)
        broken = Monitor(replace(CFG, allow_panel_inventory=True))
        broken.publish(pve_status="read error", pve_time=None, pve_since=now - 5)
        broken.publish(lab_inventory=(now, ()))
        state = broken.snapshot()
        self.assertEqual(state["inventory_source"], "cache")
        self.assertEqual(state["pve_status"], "read error")
        self.assertEqual(state["resources"], ())
        text = render(Dashboard(broken.cfg), state)
        self.assertNotIn("PVE 0/0", text)

    def test_probe_timeout_keeps_one_worker_and_recovers(self):
        endpoints = (Endpoint("good", "http://127.0.0.1/good", None, False),
                     Endpoint("bad", "http://127.0.0.1/bad", None, False))
        cfg = replace(CFG, endpoints=endpoints)
        monitor = Monitor(cfg)
        lock = threading.Lock()
        calls = {"bad": 0}
        active = {"good": 0, "bad": 0}
        peak = {"good": 0, "bad": 0}
        def fake_observe(client, ep):
            with lock:
                active[ep.name] += 1
                peak[ep.name] = max(peak[ep.name], active[ep.name])
            try:
                if ep.name == "bad":
                    with lock:
                        calls["bad"] += 1
                        number = calls["bad"]
                    if number == 1:
                        time.sleep(0.45)
                    return Service(ep.name, ep.vmid, "online", rtt=2.0, at=time.monotonic())
                time.sleep(0.02)
                return Service(ep.name, ep.vmid, "online", rtt=2.0, at=time.monotonic())
            finally:
                with lock:
                    active[ep.name] -= 1
        with patch("galaxy.collect.observe", fake_observe), \
                patch("galaxy.collect.PROBE_TIMEOUT", 0.12), \
                patch("galaxy.collect.probe_backoff", lambda misses: 0.05):
            worker = threading.Thread(target=monitor.services_loop, daemon=True)
            worker.start()
            deadline = time.monotonic() + 2
            saw_timeout = recovered = False
            while time.monotonic() < deadline:
                services = monitor.snapshot()["services"]
                if services["bad"].status == "timeout":
                    saw_timeout = True
                if saw_timeout and services["bad"].status == "online":
                    recovered = True
                    break
                time.sleep(0.01)
            monitor.close()
            worker.join(timeout=2)
            for thread in threading.enumerate():
                if thread.name == "probe":
                    thread.join(timeout=1)
        self.assertTrue(saw_timeout)
        self.assertTrue(recovered)
        self.assertEqual(peak, {"good": 1, "bad": 1})

    def test_stale_probe_success_expires_and_recovers(self):
        cfg = replace(CFG, mode="off", endpoints=(Endpoint("health", "http://127.0.0.1/health", None, False),))
        data = Monitor(cfg).snapshot()
        d = Dashboard(cfg)
        stale = replace(Service("health", None, "online", rtt=2.0, at=5.0), last_success=100.0)
        with patch("galaxy.dashboard.time.monotonic", return_value=20.0):
            text = render(d, dict(data, services={"health": stale}))
            self.assertIn("Probes 0/1", text.splitlines()[0])
            d.problems = True
            problem_text = render(d, dict(data, services={"health": stale}))
            self.assertIn("stale sample", problem_text)
            d.problems = False
        fresh = replace(stale, at=19.0)
        with patch("galaxy.dashboard.time.monotonic", return_value=20.0):
            text = render(d, dict(data, services={"health": fresh}))
            self.assertIn("Probes 1/1", text.splitlines()[0])
            self.assertIn("health", text)

    def test_collector_thread_death_is_reported(self):
        monitor = Monitor(replace(CFG, mode="off"))
        dead = threading.Thread(target=lambda: None, name="local_loop", daemon=True)
        dead.start()
        dead.join()
        monitor.threads.append(dead)
        monitor.started = time.monotonic()
        state = monitor.snapshot()
        self.assertEqual(state["loops"]["local"]["alive"], False)
        d = Dashboard(monitor.cfg)
        d.problems = True
        self.assertIn("Linux collector", render(d, state))
        self.assertIn("Collector stopped", render(d, state))

    def test_frame_filter_covers_c1_del_and_bidi(self):
        frame = Frame(30, 1)
        frame.put(0, 0, "a\x7fb\x80c\u200fd\u2066e\x1b]0;title\x07f", "card")
        text = "".join(c for c, _ in frame.rows[0]).rstrip()
        self.assertEqual(text, "abcdef")

    def test_minimum_terminal_message_still_contains_quit(self):
        cfg = replace(CFG, mode="off")
        text = render(Dashboard(cfg), Monitor(cfg).snapshot(), (20, 5))
        self.assertIn("Minimum 38×19", text)


if __name__ == "__main__":
    unittest.main()
