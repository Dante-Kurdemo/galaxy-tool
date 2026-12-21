import os
import stat
from dataclasses import replace
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from galaxy.app import dispatch
from galaxy.collect import Monitor, probe_sample
from galaxy.common import Entity, Service
from galaxy.config import Config
from galaxy.dashboard import Dashboard
from galaxy.proxmox import Inventory, make_packet
import json
from install import install

CFG = Config("Lab", "cache", "", "", "", "", (), False, "galaxy")
GUEST = Entity("lxc:102", "db", "CT", 102, "running")
VM = Entity("qemu:500", "worker", "VM", 500, "running")
HTTP = Service("health", 102, "online", at=time.monotonic())
FAIL = Service("work", None, "HTTP 503", at=1)


def snapshot(**overrides):
    data = Monitor(CFG).snapshot()
    return dict(data, **overrides)


def render(d, data, size=(120,40)):
    f = d.draw(*size, data, 0)
    return "\n".join("".join(c for c, style in row) for row in f.rows)


class DashboardTests(unittest.TestCase):
    def test_guest_without_probe_clears_detail_and_keeps_list(self):
        d = Dashboard(replace(CFG, endpoints=(True,)))
        data = snapshot(resources=(GUEST, VM), pve_time=time.time(), pve_status="OK", services={"health":HTTP})
        for size in ((60,40),(120,40)):
            d.prepare(data)
            d.focus=3
            d.entity_select(VM.key)
            text = render(d,data,size)
            self.assertIn("VM500 · no probe linked",text)
            self.assertIn("CT102 health",text)
            self.assertIsNone(d.service)
            d.move(1,4)
            self.assertEqual((d.entity,d.service),(GUEST.key, HTTP.name))
            self.assertIn("health  model",render(d,data,size))

    def test_linux_pid_and_vmid_are_independent(self):
        d = Dashboard(replace(CFG, mode="off", endpoints=(True,)))
        proc = replace(GUEST,kind="PID")
        data = snapshot(procs=(proc,), services={"work":FAIL, "health":HTTP})
        d.prepare(data)
        d.service_select(FAIL.name)
        d.entity_select(proc.key)
        self.assertEqual(d.service, FAIL.name)

    def test_empty_stale_and_errors(self):
        d = Dashboard(CFG)
        now = time.time()
        for state,stamp,expected in (("OK",now,"Inventory current · 0 guests"),
                                    ("read error",None,"Inventory read error"),
                                    ("HTTP 403",None,"Inventory access denied"),
                                    ("waiting",None,"Waiting for first inventory"),
                                    ("OK",now-60,"Inventory stale")):
            with self.subTest(state=state, stamp=stamp):
                self.assertIn(expected, render(d,snapshot(pve_status=state,pve_time=stamp)))
        d.filter="zzz"
        self.assertIn("No matching resources",render(d,snapshot(pve_status="OK",pve_time=now,resources=(GUEST,))))

    def test_header_and_counts_auth(self):
        d=Dashboard(replace(CFG,endpoints=(True,),panel=True))
        for size in ((60,40),(120,40),(38,19)):
            text=render(d,snapshot(services={"health":HTTP},panel={"api":401},
                                   pve_status="OK",pve_time=time.time()-61),size)
            self.assertIn("Probes 1/1",text.splitlines()[0])
            self.assertIn("Inventory stale 1m",text.splitlines()[0])
            if size[1]>=40:self.assertIn("Session required",text)

    def test_problem_mode_and_recovery(self):
        d = Dashboard(replace(CFG,endpoints=(True,)))
        now = time.time()
        row = probe_sample(HTTP, HTTP, now-120)
        row = probe_sample(row, replace(HTTP,status="down"), now-70)
        repeated = probe_sample(row, replace(HTTP,status="HTTP 503"), now-10)
        self.assertEqual((repeated.failed_since,repeated.last_success),(now-70,now-120))
        data = snapshot(pve_status="OK",pve_time=now-109,services={"health":repeated})
        d.filter = "abc"
        dispatch(d,("key","p"),None)
        text=render(d,data,(60,40))
        for token in ("Problems only · 2","Inventory stale","HTTP 503","last success","For 1m10"):
            self.assertIn(token,text)
        new = probe_sample(repeated, HTTP, now)
        self.assertIsNone(new.failed_since)
        self.assertIn("Problems only · 0",render(d,dict(data,services={"health":new},pve_time=now)))
        dispatch(d,("esc",),None)
        self.assertFalse(d.problems)
        self.assertEqual(d.filter,"abc")

    def test_linux_outage_visibility(self):
        m=Monitor(replace(CFG,mode="off"))
        with patch("galaxy.collect.time.time",return_value=100):
            m.publish_source("local",True)
        with patch("galaxy.collect.time.time",return_value=110):
            m.publish_source("local",False,local={})
        m.publish_source("local",False,local={})
        d=Dashboard(m.cfg)
        d.problems=True
        state=m.snapshot()
        self.assertEqual((state["local_since"],state["local_success"]),(110,100))
        self.assertIn("Linux · Measurement read error",render(d,state))
        m.publish_source("local",True)
        self.assertIn("Problems only · 0",render(d,m.snapshot()))

    def test_cache_error_keeps_successful_packet(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache=Path(tmp)/"inventory"
            inv=Inventory(replace(CFG,cache=str(cache)))
            cache.write_text(json.dumps(make_packet([dict(type="lxc",vmid=102,name="db")])))
            inv.poll()
            old=inv.guests,inv.stamp
            cache.write_text("invalid json")
            inv.poll()
            self.assertEqual(inv.status,"read error")
            self.assertEqual((inv.guests,inv.stamp),old)

    def test_problem_view_scrolls(self):
        d=Dashboard(CFG)
        d.problems=True
        many={str(n):replace(FAIL,name=f"probe-{n}",failed_since=5) for n in range(48)}
        data=snapshot(services=many)
        for _ in range(60):dispatch(d,("down",),None)
        self.assertIn("probe-47",render(d,data,(38,19)))
        self.assertLess(d.problem_offset,48)


class InstallTests(unittest.TestCase):
    def test_switch_and_restore(self):
        import shutil
        import subprocess
        with tempfile.TemporaryDirectory() as tmp:
            source=Path(tmp)/"source"
            shutil.copytree(Path(__file__).resolve().parent.parent, source,
                            ignore=shutil.ignore_patterns("__pycache__","*.pyc",".git"))
            prefix=Path(tmp)/"tool"
            binaries=Path(tmp)/"bin"
            install(prefix,binaries,source=source)
            first=Path(os.readlink(prefix/"current")).name
            entry=binaries/"galaxy-tool"
            self.assertEqual(os.path.normpath(os.readlink(entry)),str(prefix/"current"/"galaxy-tool"))
            self.assertEqual(subprocess.check_output([str(entry),"--version"],text=True).strip(),"3.1.1")
            self.assertEqual(stat.S_IMODE((prefix/"releases"/first/"galaxy-tool").stat().st_mode),0o755)
            self.assertEqual(stat.S_IMODE((prefix/"releases"/first/"galaxy/app.py").stat().st_mode),0o644)
            app=source/"galaxy/app.py"
            app.write_text(app.read_text(encoding="utf-8").replace('VERSION="3.1.1"','VERSION="3.1.9"'),encoding="utf-8")
            install(prefix,binaries,source=source)
            second=Path(os.readlink(prefix/"current")).name
            self.assertNotEqual(second,first)
            self.assertEqual(subprocess.check_output([str(entry),"--version"],text=True).strip(),"3.1.9")
            install(prefix,binaries,activate=first,source=source)
            self.assertEqual(Path(os.readlink(prefix/"current")).name,first)
            self.assertEqual(subprocess.check_output([str(entry),"--version"],text=True).strip(),"3.1.1")
            legacy=prefix/"releases"/"prior"
            legacy.mkdir()
            (legacy/"galaxy-tool").write_text("#!/bin/sh\n",encoding="utf-8")
            (legacy/"galaxy-tool").chmod(0o755)
            with self.assertRaises(ValueError):
                install(prefix,binaries,activate="prior",source=source)
            self.assertEqual(Path(os.readlink(prefix/"current")).name,first)
            with self.assertRaises(ValueError):
                install(prefix,binaries,activate="missing",source=source)
            entry.unlink()
            entry.symlink_to(prefix/"releases"/second/"galaxy-tool")
            with self.assertRaises(ValueError):
                install(prefix,binaries,source=source)
            incomplete=Path(tmp)/"incomplete"
            shutil.copytree(source,incomplete,ignore=shutil.ignore_patterns("__pycache__","*.pyc",".git"))
            (incomplete/"galaxy/app.py").unlink()
            with self.assertRaises(ValueError):
                install(Path(tmp)/"other",Path(tmp)/"otherbin",source=incomplete)
