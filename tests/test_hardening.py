"""Regression tests for transport, collector and terminal hardening."""
import http.client
import tempfile
import threading
import time
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from galaxy.api import Client
from galaxy.collect import Monitor
from galaxy.common import Service
from galaxy.config import Config, Endpoint, load_config
from galaxy.proxmox import _run_limited
from galaxy.screen import Frame

CFG = Config("Lab", "cache", "", "", "", "", (), False, "galaxy")


class HardeningTests(unittest.TestCase):
    def test_client_handles_incomplete_read(self):
        client=Client()
        class Broken:
            def open(self,*args,**kwargs):
                raise http.client.IncompleteRead(b"partial")
        client.opener=Broken()
        self.assertEqual(client.get("http://127.0.0.1.invalid/"),(0,None))

    def test_one_probe_failure_does_not_stop_others(self):
        endpoints=(Endpoint("good","http://127.0.0.1/good",None,False),Endpoint("bad","http://127.0.0.1/bad",None,False))
        cfg=replace(CFG,endpoints=endpoints)
        monitor=Monitor(cfg)
        def fake_observe(client,ep):
            if ep.name=="bad":
                raise http.client.IncompleteRead(b"partial")
            return Service(ep.name,ep.vmid,"online",rtt=2.0,at=time.monotonic())
        with patch("galaxy.collect.observe",fake_observe):
            worker=threading.Thread(target=monitor.services_loop,daemon=True)
            worker.start()
            deadline=time.monotonic()+2
            while time.monotonic()<deadline:
                services=monitor.snapshot()["services"]
                if services["good"].status=="online" and services["bad"].status=="down":
                    break
                time.sleep(0.03)
            monitor.close()
            worker.join(timeout=2)
        services=monitor.snapshot()["services"]
        self.assertEqual(services["good"].status,"online")
        self.assertEqual(services["bad"].status,"down")

    def test_config_type_validation_and_vmid(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"config.toml"
            for text in ('proxmox = "bad"','service = { name = "x", url = "http://127.0.0.1" }',
                         '[[service]]\nname="x"\nurl="http://127.0.0.1"\nvmid="not-a-number"'):
                path.write_text(text,encoding="utf-8")
                with self.assertRaises(ValueError):
                    load_config(path,mode="off")

    def test_bounded_command_output_and_timeout(self):
        self.assertEqual(_run_limited(["sh","-c","printf hello"],timeout=2,limit=10),b"hello")
        with self.assertRaises(ValueError):
            _run_limited(["sh","-c","printf 12345678901"],timeout=2,limit=10)

    def test_frame_strips_control_and_bidi(self):
        frame=Frame(20,2)
        frame.put(0,0,"a\x1b[31mb\u202ec\x07","card")
        text="".join(c for c,_ in frame.rows[0]).rstrip()
        self.assertEqual(text,"abc")


if __name__=="__main__":
    unittest.main()
