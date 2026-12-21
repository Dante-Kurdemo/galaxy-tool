"""Transport and configuration boundary regression tests."""
import http.server
import json
import os
import shutil
import ssl
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from galaxy.api import Client
from galaxy.config import load_config


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        self.server.paths.append(self.path)
        self.server.headers.append(dict(self.headers))
        if self.path == "/slow":
            time.sleep(0.5)
            try:
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"{}")
            except OSError:
                pass
            return
        if self.path == "/trickle":
            try:
                self.send_response(200)
                self.send_header("Content-Length", "80")
                self.end_headers()
                for _ in range(40):
                    self.wfile.write(b"x")
                    self.wfile.flush()
                    time.sleep(0.04)
            except OSError:
                pass
            return
        if self.path.startswith("/redirect-"):
            code = int(self.path.rsplit("-", 1)[1])
            self.send_response(code)
            self.send_header("Location", "/second")
            self.end_headers()
            return
        if self.path in ("/401", "/403", "/500", "/503"):
            self.send_response(int(self.path[1:]))
            self.end_headers()
            return
        if self.path == "/badjson":
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"{bad")
            return
        if self.path == "/big":
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"x" * 100)
            return
        if self.path == "/badtxt":
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"\xff\xfe")
            return
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(b'{"ok":true}')


class Server:
    def __init__(self, tls=False, cert=None, key=None):
        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.httpd.paths = []
        self.httpd.headers = []
        if tls:
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(cert, key)
            self.httpd.socket = context.wrap_socket(self.httpd.socket, server_side=True)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    @property
    def base(self):
        scheme = "https" if isinstance(self.httpd.socket, ssl.SSLSocket) else "http"
        return f"{scheme}://127.0.0.1:{self.httpd.server_port}"

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *args):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=2)


class TransportTests(unittest.TestCase):
    def test_redirects_are_not_followed(self):
        with Server() as server:
            for code in (301, 302, 303, 307, 308):
                server.httpd.paths.clear()
                status, body = Client().get(server.base + f"/redirect-{code}", timeout=1)
                self.assertEqual((status, body), (code, None))
                self.assertEqual(server.httpd.paths, [f"/redirect-{code}"])

    def test_credentials_reach_only_target_request(self):
        with Server() as first, Server() as second:
            status, body = Client().get(second.base + "/ok", headers={"Authorization": "Bearer test"}, timeout=1)
            self.assertEqual((status, body), (200, {"ok": True}))
            self.assertEqual(first.httpd.paths, [])
            self.assertEqual(second.httpd.headers[0].get("Authorization"), "Bearer test")
            self.assertEqual(first.httpd.paths, [])

    def test_timeout_errors_and_malformed_payloads(self):
        with Server() as server:
            client = Client()
            start = time.monotonic()
            self.assertEqual(client.get(server.base + "/slow", timeout=0.1), (0, None))
            self.assertLess(time.monotonic() - start, 1.0)
            start = time.monotonic()
            self.assertEqual(client.get(server.base + "/trickle", timeout=0.2), (0, None))
            self.assertLess(time.monotonic() - start, 0.8)
            for code in (401, 403, 500, 503):
                self.assertEqual(client.get(server.base + f"/{code}", timeout=1), (code, None))
            self.assertEqual(client.fetch(server.base + "/badjson", timeout=1), (200, None, "invalid json"))
            self.assertEqual(client.fetch(server.base + "/big", timeout=1, limit=10), (200, None, "too large"))
            self.assertEqual(client.fetch(server.base + "/badtxt", kind="text", timeout=1), (200, None, "invalid text"))
            self.assertEqual(client.fetch(server.base + "/badjson", kind="status", timeout=1), (200, None, None))

    def test_tls_ca_and_hostname_validation(self):
        if not shutil.which("openssl"):
            self.skipTest("openssl not available")
        with tempfile.TemporaryDirectory() as tmp:
            cert, key = Path(tmp) / "cert.pem", Path(tmp) / "key.pem"
            subprocess.run(
                ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", str(key),
                 "-out", str(cert), "-days", "1", "-subj", "/CN=127.0.0.1",
                 "-addext", "subjectAltName=IP:127.0.0.1"],
                check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20,
            )
            with Server(tls=True, cert=str(cert), key=str(key)) as server:
                self.assertEqual(Client().get(server.base + "/ok", timeout=1), (0, None))
                self.assertEqual(server.httpd.paths, [])
                self.assertEqual(Client(ca=str(cert)).get(server.base + "/ok", timeout=1), (200, {"ok": True}))
                port = server.httpd.server_port
                self.assertEqual(Client(ca=str(cert)).get(f"https://localhost:{port}/ok", timeout=1), (0, None))


class ConfigTests(unittest.TestCase):
    def write(self, directory, text, name="config.toml"):
        path = Path(directory) / name
        path.write_text(text, encoding="utf-8")
        return path

    def test_auto_env_override_conflict_and_api_isolation(self):
        with tempfile.TemporaryDirectory() as tmp:
            auto = self.write(tmp, '[proxmox]\nmode = "auto"\nurl = "https://pve.example:8006"\n', "auto.toml")
            api = self.write(tmp, '[proxmox]\nmode = "api"\nurl = "https://pve.example:8006"\n', "api.toml")
            with patch.dict(os.environ, {"GALAXY_PVE_URL": "https://other.example:8006"}, clear=True):
                with self.assertRaises(ValueError):
                    load_config(auto)
                with patch.dict(os.environ, {"GALAXY_PVE_URL": "https://pve.example:8006"}, clear=True):
                    self.assertEqual(load_config(auto).pve_url, "https://pve.example:8006")
                cfg = load_config(api)
                self.assertEqual(cfg.pve_url, "https://pve.example:8006")
                self.assertEqual(cfg.mode, "api")

    def test_url_and_type_validation(self):
        with tempfile.TemporaryDirectory() as tmp:
            cases = [
                'title = 3',
                '[proxmox]\nmode = "api"\nurl = "http://pve.example:8006"',
                '[proxmox]\nmode = "api"\nurl = "https://user:pass@pve.example:8006"',
                '[proxmox]\nmode = "api"\nurl = "https://pve.example:8006/?x=1"',
                '[proxmox]\nmode = "api"\nurl = "https://pve.example:8006/api2"',
                '[proxmox]\nmode = "api"\nurl = "https://pve.example:8006"\ntoken_env = "MY_TOKEN"',
                '[panel]\nenabled = "yes"',
                '[panel]\nsession_env = "LOCAL_SESSION"',
                '[panel]\nbase_url = "http://192.0.2.10:8090"',
                '[panel]\nallow_panel_inventory = "true"',
                '[[service]]\nname = 5\nurl = "http://127.0.0.1"',
                '[[service]]\nname = "x"\nurl = "http://127.0.0.1"\ncheck = "tcp"',
                '[[service]]\nname = "x"\nurl = "http://127.0.0.1"\nvmid = 1.5',
                '[[service]]\nname = "x"\nurl = "http://127.0.0.1"\nvmid = true',
            ]
            for text in cases:
                with self.subTest(text=text):
                    path = self.write(tmp, text)
                    with self.assertRaises(ValueError):
                        load_config(path)
            path = Path(tmp) / "bad.toml"
            path.write_bytes(b"\xff\xfe")
            with self.assertRaises(ValueError):
                load_config(path)
            path.write_bytes(b'[proxmox]\nmode = "off"\n' + b"#" * 1_000_001)
            with self.assertRaises(ValueError):
                load_config(path)

    def test_panel_options_and_secret_environment(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self.write(tmp, '''
[panel]
enabled = true
allow_panel_inventory = true
base_url = "http://localhost:8090"
session_env = "GALAXY_CUSTOM_SESSION"
[[service]]
name = "api"
url = "https://api.example/health"
check = "http"
vmid = 101
''')
            cfg = load_config(path, mode="off")
            self.assertTrue(cfg.panel)
            self.assertTrue(cfg.allow_panel_inventory)
            self.assertEqual(cfg.panel_base, "http://localhost:8090")
            self.assertEqual(cfg.session_env, "GALAXY_CUSTOM_SESSION")
            self.assertEqual(cfg.endpoints[0].vmid, 101)
            self.assertTrue(cfg.endpoints[0].http_only)
            self.assertEqual(cfg.token_env, "GALAXY_PVE_TOKEN")

    def test_probe_trailing_slash_is_preserved_and_base_urls_are_normalized(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self.write(tmp, '''
[panel]
base_url = "http://localhost:8090/"
[[service]]
name = "api"
url = "http://127.0.0.1:8000/health/"
''')
            cfg = load_config(path, mode="off")
            self.assertEqual(cfg.endpoints[0].url, "http://127.0.0.1:8000/health/")
            self.assertEqual(cfg.panel_base, "http://localhost:8090")
            api = self.write(tmp, '[proxmox]\nmode = "api"\nurl = "https://pve.example:8006/"\n', "api.toml")
            self.assertEqual(load_config(api).pve_url, "https://pve.example:8006")

    def test_config_size_boundary_fifo_and_env_name_conflict(self):
        with tempfile.TemporaryDirectory() as tmp:
            exact = Path(tmp) / "exact.toml"
            exact.write_bytes(b"#" * 1_000_000)
            self.assertEqual(load_config(exact, mode="off").mode, "off")
            too_big = Path(tmp) / "big.toml"
            too_big.write_bytes(b"#" * 1_000_001)
            with self.assertRaises(ValueError):
                load_config(too_big, mode="off")
            fifo = Path(tmp) / "fifo.toml"
            os.mkfifo(fifo)
            with self.assertRaises(ValueError):
                load_config(fifo, mode="off")
            conflict = self.write(tmp, '''
[proxmox]
token_env = "GALAXY_SAME_SECRET"
[panel]
session_env = "GALAXY_SAME_SECRET"
''', "conflict.toml")
            with self.assertRaises(ValueError):
                load_config(conflict, mode="off")


if __name__ == "__main__":
    unittest.main()
