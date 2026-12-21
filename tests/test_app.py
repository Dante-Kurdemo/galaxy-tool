"""CLI, tmux credential hygiene and terminal dispatch tests."""
import contextlib
import io
import os
import subprocess
import sys
import tempfile
import unittest
from types import SimpleNamespace
from pathlib import Path
from unittest.mock import patch

from galaxy import app
from galaxy.config import Config

ROOT = Path(__file__).resolve().parent.parent


class AppTests(unittest.TestCase):
    def test_cli_errors_do_not_echo_secret_values(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp) / "config.toml"
            config.write_text('proxmox = "SUPER_SECRET_VALUE"\n', encoding="utf-8")
            proc = subprocess.run(
                [sys.executable, "-B", str(ROOT / "galaxy-tool"), "--config", str(config), "--linux"],
                cwd=ROOT, capture_output=True, text=True, timeout=10,
            )
            self.assertEqual(proc.returncode, 2)
            self.assertIn("invalid or unavailable configuration", proc.stderr)
            self.assertNotIn("SUPER_SECRET_VALUE", proc.stderr)
        for extra in (["--pve-ssh", ""], ["--tmux", "--direct"], ["--session", "bad/name", "--linux", "--direct"]):
            proc = subprocess.run(
                [sys.executable, "-B", str(ROOT / "galaxy-tool"), *extra],
                cwd=ROOT, capture_output=True, text=True, timeout=10,
            )
            self.assertEqual(proc.returncode, 2)
        version = subprocess.run(
            [sys.executable, "-B", str(ROOT / "galaxy-tool"), "--version"],
            cwd=ROOT, capture_output=True, text=True, timeout=10,
        )
        self.assertEqual(version.stdout.strip(), "3.1.1")

    def test_linux_flag_disables_network_sources_and_session_override(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp) / "config.toml"
            config.write_text('''
[proxmox]
mode = "api"
url = "https://pve.example:8006"
[[service]]
name = "probe"
url = "http://127.0.0.1/health"
[panel]
enabled = true
''', encoding="utf-8")
            seen = []
            with patch.object(sys, "argv", ["galaxy-tool", "--config", str(config), "--linux", "--direct", "--session", "other"]), \
                    patch.object(app, "run", side_effect=lambda cfg: seen.append(cfg) or 0):
                self.assertEqual(app.main(), 0)
            cfg = seen[0]
            self.assertEqual((cfg.mode, cfg.endpoints, cfg.panel, cfg.session), ("off", (), False, "other"))

    def test_tmux_refused_when_credentials_present(self):
        with tempfile.TemporaryDirectory() as tmp:
            api_config = Path(tmp) / "api.toml"
            api_config.write_text('[proxmox]\nmode = "api"\nurl = "https://pve.example:8006"\n', encoding="utf-8")
            panel_config = Path(tmp) / "panel.toml"
            panel_config.write_text('[panel]\nenabled = true\n', encoding="utf-8")
            stderr = io.StringIO()
            with patch.object(sys, "argv", ["galaxy-tool", "--config", str(api_config), "--tmux"]), \
                    patch.dict(os.environ, {"GALAXY_PVE_TOKEN": "token-value"}, clear=False), \
                    patch.object(app.shutil, "which", return_value="/usr/bin/tmux"), \
                    patch.object(app, "launch_tmux") as launch, \
                    contextlib.redirect_stderr(stderr):
                self.assertEqual(app.main(), 2)
            launch.assert_not_called()
            self.assertIn("--direct", stderr.getvalue())
            self.assertNotIn("token-value", stderr.getvalue())
            calls = []
            with patch.object(sys, "argv", ["galaxy-tool", "--config", str(panel_config)]), \
                    patch.dict(os.environ, {"GALAXY_PANEL_SESSION": "session-value"}, clear=False), \
                    patch.object(app.shutil, "which", return_value="/usr/bin/tmux"), \
                    patch.object(app, "launch_tmux") as launch, \
                    patch.object(app, "run", side_effect=lambda cfg: calls.append(cfg) or 0):
                self.assertEqual(app.main(), 0)
            launch.assert_not_called()
            self.assertEqual(len(calls), 1)

    def test_launch_tmux_passes_allowlisted_environment_and_clean_arguments(self):
        cfg = Config("Lab", "api", "https://pve.example:8006", "", "", "", (), True, "galaxy",
                     token_env="GALAXY_CUSTOM_TOKEN")
        args = SimpleNamespace(linux=False, config=None, pve_ssh=None, session=None)
        captured = {}
        def fake_exec(file, argv, env):
            captured["args"] = argv
            captured["env"] = env
        with patch.object(sys, "argv", [str(ROOT / "galaxy-tool")]), \
                patch.dict(os.environ, {"GALAXY_CUSTOM_TOKEN": "secret-one", "GALAXY_PANEL_SESSION": "secret-two",
                                        "MY_OTHER_SECRET": "unrelated-secret"}, clear=False), \
                patch.object(app.os, "execvpe", side_effect=fake_exec):
            app.launch_tmux(cfg, args)
        self.assertNotIn("GALAXY_CUSTOM_TOKEN", captured["env"])
        self.assertNotIn("GALAXY_PANEL_SESSION", captured["env"])
        self.assertNotIn("MY_OTHER_SECRET", captured["env"])
        self.assertIn("--direct", captured["args"])
        self.assertNotIn("secret-one", repr(captured))
        self.assertNotIn("unrelated-secret", repr(captured))

    def test_tmux_child_arguments_are_valid_and_preserve_profile_options(self):
        captured = {}
        def fake_exec(file, argv, env):
            captured["args"] = argv
            captured["env"] = env
        with patch.object(sys, "argv", [str(ROOT / "galaxy-tool"), "--linux", "--tmux"]), \
                patch.dict(os.environ, {}, clear=True), \
                patch.object(app.shutil, "which", return_value="/usr/bin/tmux"), \
                patch.object(app.os, "execvpe", side_effect=fake_exec):
            app.main()
        argv = captured["args"]
        launcher_at = next(i for i, value in enumerate(argv) if str(value).endswith("galaxy-tool"))
        child_args = list(argv[launcher_at:])
        self.assertEqual(child_args.count("--direct"), 1)
        self.assertNotIn("--tmux", child_args)
        self.assertIn("--linux", child_args)
        calls = []
        with patch.object(sys, "argv", child_args), \
                patch.object(app, "run", side_effect=lambda cfg: calls.append(cfg) or 0):
            self.assertEqual(app.main(), 0)
        self.assertEqual((calls[0].mode, calls[0].session), ("off", "galaxy"))
        parsed = SimpleNamespace(linux=False, config="relative.toml", pve_ssh="lab", session="custom")
        command = app.direct_command(parsed)
        self.assertIn("--direct", command)
        self.assertIn("--config=" + str(Path("relative.toml").absolute()), command)
        self.assertIn("--pve-ssh=lab", command)
        self.assertIn("--session=custom", command)
        self.assertNotIn("--tmux", command)

    def test_search_accepts_only_ascii_query_characters(self):
        from galaxy.app import dispatch
        class Dummy:
            problems = False
            search = True
            query = ""
            filter = ""
        d = Dummy()
        dispatch(d, ("key", "é"), None)
        dispatch(d, ("key", "a"), None)
        self.assertEqual(d.query, "a")


if __name__ == "__main__":
    unittest.main()
