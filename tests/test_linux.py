"""Linux routing, cgroup scope and sample tests."""
import tempfile
import unittest
from pathlib import Path

from galaxy import linux


class LinuxTests(unittest.TestCase):
    def test_default_route_parsing_checks_mask_flags_and_ipv6(self):
        v4 = (
            "Iface\tDestination\tGateway \tFlags\tRefCnt\tUse\tMetric\tMask\n"
            "bad0\t00000000\t0100000A\t0001\t0\t0\t10\t00FFFFFF\n"
            "down0\t00000000\t0100000A\t0000\t0\t0\t1\t00000000\n"
            "eth0\t00000000\t0100000A\t0003\t0\t0\t20\t00000000\n"
            "eth1\t00000000\t0100000A\t0003\t0\t0\t5\t00000000\n"
        )
        self.assertEqual(linux.parse_default_routes(v4, ""), "eth1")
        v6 = (
            "fe800000000000000000000000000000 40 00000000000000000000000000000000 00 "
            "00000000000000000000000000000000 00000100 00000001 00000000 00000001 eth0\n"
            "00000000000000000000000000000000 00 00000000000000000000000000000000 00 "
            "00000000000000000000000000000000 00000003 00000001 00000000 00000003 eth2\n"
        )
        self.assertEqual(linux.parse_default_routes("", v6), "eth2")
        self.assertEqual(linux.parse_default_routes(v4, v6), "eth2")

    def test_cgroup_mount_path_and_parent_effective_limits(self):
        mountinfo = (
            "20 10 0:20 / /sys rw - sysfs sysfs rw\n"
            "29 23 0:26 / /sys/fs/cgroup rw,nosuid - cgroup2 none rw\n"
        )
        mount, root = linux.parse_cgroup_mount(mountinfo)
        self.assertEqual((mount, root), (Path("/sys/fs/cgroup"), "/"))
        self.assertEqual(linux.parse_cgroup_path("0::/user.slice/app\n"), "/user.slice/app")
        self.assertEqual(linux.parse_cgroup_path("12:cpu:/legacy\n"), "/")
        self.assertEqual(linux.cgroup_dirs(Path("/sys/fs/cgroup"), "../escape"), [])
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "parent").mkdir()
            (root / "parent" / "child").mkdir()
            (root / "parent" / "memory.max").write_text("1000\n")
            (root / "parent" / "child" / "memory.max").write_text("5000\n")
            (root / "parent" / "cpu.max").write_text("50000 100000\n")
            (root / "parent" / "child" / "cpu.max").write_text("max 100000\n")
            self.assertEqual(linux.effective_limit(root, "parent/child", "memory.max", linux.parse_memory_limit), 1000)
            self.assertEqual(linux.effective_limit(root, "parent/child", "cpu.max", linux.cpu_quota), 0.5)
        self.assertEqual(linux.cpu_quota("max 100000"), None)
        self.assertEqual(linux.parse_memory_limit("max"), None)
        self.assertEqual(linux.parse_swap_limit("0"), 0)
        self.assertEqual(linux.parse_swap_limit("max"), None)
        self.assertEqual(linux.cgroup_relative("/subtree", "/subtree/app/child"), "app/child")
        self.assertEqual(linux.cgroup_relative("/subtree", "/other"), None)
        self.assertEqual(linux.cgroup_relative("/", "/user.slice/app"), "user.slice/app")

    def test_local_sample_reports_scope_and_fields(self):
        sample, processes = linux.Local().sample()
        self.assertIn(sample["scope"], ("host", "container"))
        for key in ("cpu_scope", "mem_scope", "disk_scope"):
            self.assertIn(sample[key], ("host", "container", "cgroup", "lxcfs", "device", "unavailable"))
        self.assertIn("hist", sample)
        self.assertIn("hostname", sample)
        self.assertIsInstance(processes, tuple)


if __name__ == "__main__":
    unittest.main()
