"""Full PTY smoke test: launch, resize and graceful quit."""
import fcntl
import os
import pty
import select
import signal
import struct
import subprocess
import sys
import tempfile
import termios
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class TuiTests(unittest.TestCase):
    def test_pty_resize_and_quit_restores_terminal(self):
        master, slave = pty.openpty()
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 40, 120, 0, 0))
        with tempfile.TemporaryDirectory() as home:
            env = os.environ.copy()
            for key in ("TMUX", "TMUX_PANE"):
                env.pop(key, None)
            env.update({
                "TERM": "xterm-256color", "COLORTERM": "truecolor",
                "PYTHONIOENCODING": "utf-8", "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8",
                "HOME": home, "XDG_CONFIG_HOME": str(Path(home) / ".config"),
            })
            proc = subprocess.Popen(
                [sys.executable, "-B", str(ROOT / "galaxy-tool"), "--linux", "--direct"],
                stdin=slave, stdout=slave, stderr=slave, cwd=ROOT, env=env, close_fds=True,
            )
        os.close(slave)
        os.set_blocking(master, False)
        data = bytearray()

        def pump(wait, marker=None):
            deadline = time.monotonic() + wait
            while time.monotonic() < deadline:
                ready, _, _ = select.select([master], [], [], 0.05)
                if ready:
                    try:
                        chunk = os.read(master, 65536)
                    except OSError:
                        break
                    if not chunk:
                        break
                    data.extend(chunk)
                    if marker and marker in data:
                        return True
                elif marker is None and time.monotonic() >= deadline:
                    break
            return bool(marker and marker in data)

        try:
            self.assertTrue(pump(6, b"GALAXY"), bytes(data[:500]))
            fcntl.ioctl(master, termios.TIOCSWINSZ, struct.pack("HHHH", 30, 60, 0, 0))
            os.kill(proc.pid, signal.SIGWINCH)
            pump(0.4)
            os.write(master, b"q")
            rc = proc.wait(timeout=6)
            pump(0.3)
            self.assertEqual(rc, 0)
            self.assertIn(b"\x1b[?1049l", data)
            self.assertNotIn(b"Traceback", data)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=2)
            try:
                os.close(master)
            except OSError:
                pass


if __name__ == "__main__":
    unittest.main()
