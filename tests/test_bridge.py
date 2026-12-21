"""Bridge receiver, cache file and packet bounds tests."""
import grp
import io
import json
import os
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from galaxy import bridge
from galaxy.proxmox import MAX_BYTES, make_packet, packet_bytes, safe_read_cache, sanitize

ROOT = Path(__file__).resolve().parent.parent


def valid_payload(name="db"):
    rows = sanitize([{"type": "lxc", "vmid": 102, "node": "pve1", "name": name, "status": "running"}])
    return json.dumps(make_packet(rows), separators=(",", ":")).encode()


class BridgeTests(unittest.TestCase):
    def test_receive_writes_private_atomic_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp) / "run"
            bridge.receive(directory, stream=io.BytesIO(valid_payload("db")))
            target = directory / "cluster.json"
            self.assertEqual(stat.S_IMODE(directory.stat().st_mode), 0o700)
            self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o600)
            self.assertEqual(target.stat().st_uid, os.geteuid())
            first = json.loads(target.read_text(encoding="utf-8"))
            self.assertEqual(first["resources"][0]["name"], "db")
            bridge.receive(directory, stream=io.BytesIO(valid_payload("web")))
            self.assertEqual(json.loads(target.read_text(encoding="utf-8"))["resources"][0]["name"], "web")
            with patch("galaxy.bridge._write_all", side_effect=OSError("disk full")):
                with self.assertRaises(OSError):
                    bridge.receive(directory, stream=io.BytesIO(valid_payload("lost")))
            self.assertEqual(json.loads(target.read_text(encoding="utf-8"))["resources"][0]["name"], "web")
            self.assertEqual(sorted(p.name for p in directory.iterdir()), ["cluster.json"])

    def test_receive_explicit_group_uses_shared_group_modes(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp) / "run"
            group_name = grp.getgrgid(os.getgid()).gr_name
            bridge.receive(directory, group=group_name, stream=io.BytesIO(valid_payload()))
            target = directory / "cluster.json"
            self.assertEqual(stat.S_IMODE(directory.stat().st_mode), 0o750)
            self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o640)
            self.assertEqual(directory.stat().st_gid, os.getgid())
            self.assertEqual(target.stat().st_gid, os.getgid())

    def test_receive_rejects_bad_directory_owner_and_inputs(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp) / "run"
            bridge.receive(directory, stream=io.BytesIO(valid_payload()))
            link = Path(tmp) / "link"
            link.symlink_to(directory)
            with self.assertRaises(ValueError):
                bridge.receive(link, stream=io.BytesIO(valid_payload()))
            with patch("galaxy.bridge.os.geteuid", return_value=os.geteuid() + 1):
                with self.assertRaises(ValueError):
                    bridge.receive(directory, stream=io.BytesIO(valid_payload()))
            with patch("galaxy.bridge.MAX_BYTES", 100):
                with self.assertRaises(ValueError):
                    bridge.receive(directory, stream=io.BytesIO(b"x" * 101))
            stale = json.dumps({"schema": 1, "at": time.time() - 120, "resources": []}).encode()
            with self.assertRaises(ValueError):
                bridge.receive(directory, stream=io.BytesIO(stale))
            with self.assertRaises((RecursionError, ValueError)):
                bridge.receive(directory, stream=io.BytesIO(b"[" * 3000))
            self.assertEqual(stat.S_IMODE((directory / "cluster.json").stat().st_mode), 0o600)

    def test_packet_size_limit_and_sanitize_rules(self):
        rows = sanitize([{"type": "lxc", "vmid": 102, "node": "n", "name": "db"}])
        with patch("galaxy.proxmox.MAX_BYTES", 50):
            with self.assertRaises(ValueError):
                packet_bytes(rows)
        self.assertEqual(sanitize([]), [])
        self.assertEqual(sanitize([{"type": "storage", "vmid": "not-checked"}]), [])
        with self.assertRaises(ValueError):
            sanitize([{"type": "lxc", "vmid": "bad", "node": "n"}])
        duplicate = [{"type": "lxc", "vmid": 102, "node": "n"}, {"type": "lxc", "vmid": 102, "node": "n"}]
        with self.assertRaises(ValueError):
            sanitize(duplicate)
        self.assertGreater(MAX_BYTES, 1000)

    def test_safe_cache_rejects_symlink_fifo_and_oversize(self):
        with tempfile.TemporaryDirectory() as tmp:
            regular = Path(tmp) / "regular"
            regular.write_bytes(b"0123456789")
            self.assertEqual(safe_read_cache(regular), b"0123456789")
            link = Path(tmp) / "link"
            link.symlink_to(regular)
            with self.assertRaises(OSError):
                safe_read_cache(link)
            fifo = Path(tmp) / "fifo"
            os.mkfifo(fifo)
            with self.assertRaises(ValueError):
                safe_read_cache(fifo)
            with self.assertRaises(ValueError):
                safe_read_cache(regular, limit=5)

    def test_cli_combination_validation(self):
        cases = [
            (["--receive", "--once"], "--receive cannot be combined"),
            (["--sink", "display", "--once", "--attach"], "--once and --attach"),
            (["--sink", "display", "--attach"], "--attach requires a terminal"),
            (["--sink-ct", "0"], "--sink-ct requires a positive VMID"),
            (["--sink", "display", "--group", "bad;group"], "invalid group name"),
        ]
        for args, expected in cases:
            proc = subprocess.run(
                [sys.executable, "-B", "-m", "galaxy.bridge", *args],
                cwd=ROOT, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=10,
            )
            self.assertEqual(proc.returncode, 2, (args, proc.stderr))
            self.assertIn(expected, proc.stderr)


if __name__ == "__main__":
    unittest.main()
