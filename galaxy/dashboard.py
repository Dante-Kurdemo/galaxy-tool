"""One responsive dashboard. Hiding a tile redistributes its cells to the others."""
from __future__ import annotations

import math
import time
from dataclasses import replace
from itertools import chain

from .atlas import atlas
from .common import MISSING, duration, pct, qty, spark
from .screen import Frame,area_plot,card,meter,shorten,tone

TITLES=("Atlas","Linux","Fleet","Signals")
ACCENTS=("lilac","mint","cyan","gold")
PROBE_STALE_AFTER=8.0


def divide(total,weights,minimum=2):
    sizes=[minimum]*len(weights)
    free=max(0,total-sum(sizes))
    unit=sum(weights)
    acc=0
    for i,weight in enumerate(weights):
        sizes[i]+=free*(acc+weight)//unit-free*acc//unit
        acc+=weight
    return sizes


def layout(w,h,visible,help_open=False):
    height=h-3-(2 if help_open else 0)
    if not visible:return {}
    if w>=96 and height>=16:
        bands=[ids for ids in ([i for i in (1,2) if i in visible],[i for i in (3,4) if i in visible]) if ids]
        heights=divide(height,[7 if 1 in b or 2 in b else 9 for b in bands],4)
        rects={}
        y=2
        for ids,rows in zip(bands,heights):
            x=0
            for i,width in zip(ids,divide(w,[53 if j in (1,3) else 47 for j in ids])):
                rects[i]=x,y,width,rows
                x+=width
            y+=rows
        return rects
    ids=sorted(visible)
    # At 60x40: 8/8/10/11 rows including borders. Even a small pane keeps its title.
    weights={1:5,2:5,3:7,4:8}
    heights=divide(height,[weights[j] for j in ids],3)
    y=2
    rects={}
    for i,rows in zip(ids,heights):
        rects[i]=0,y,w,rows
        y+=rows
    return rects


def scaled(n,suffix=""):
    return MISSING if n is None else qty(n)+suffix


def num(n,fmt=".0f"):
    return MISSING if n is None else format(n,fmt)


def state_style(status):
    if status in ("online","running","run","ready","idle","sleep"):return "mint"
    if status in ("alarm","degraded","zombie","wait") or status.startswith("HTTP "):return "rose"
    if status in ("stopped","stop","template","offline","suspended","paused"):return "gold"
    return "dim"


def health_dot(status):
    if status in ("online","running","run","sleep","idle","ready"):return "●"
    if status in ("stopped","template","stop","offline"):return "○"
    return "!" if state_style(status)=="rose" else "·"


def linux_panel(b,host):
    if not host:
        b.put(0,0,"Waiting for Linux sample…","dim");return
    width=b.w//2
    hist=host["hist"]
    def pair(y,side,name,value,k=None,color="white",unit=None):
        x=side*width
        last=b.w-x if side else width-1
        b.put(x,y,name,"dim",last)
        off=max(5,len(name)+1)
        b.put(x+off,y,value,color,max(0,last-off))
        spare=last-off-len(value)-2
        if k and spare>=3:
            b.put(x+off+len(value)+1,y,spark(hist.get(k,()),spare,unit),color,spare)
    cpu=host["cpu"]
    mem=host["ram"]
    pair(0,0,"CPU",pct(cpu),"cpu",tone(cpu),100)
    pair(0,1,"RAM",pct(mem),"ram",tone(mem,"lilac"),100)
    pair(1,0,"NET↓",scaled(host["rx"],"/s"),"rx","cyan")
    pair(1,1,"NET↑",scaled(host["tx"],"/s"),"tx","lilac")
    pair(2,0,"I/O R",scaled(host["rd"],"/s"),"rd","mint")
    pair(2,1,"I/O W",scaled(host["wr"],"/s"),"wr","gold")
    pair(3,0,"Disk",pct(host["disk"])+" "+qty(host["fs"])+"/"+qty(host["fs_max"]),"",tone(host["disk"]))
    pair(3,1,"RAM",qty(host["mem"])+"/"+qty(host["mem_max"]),"","lilac")
    loads=" ".join(f"{n:.2f}" for n in host["load"])
    pair(4,0,"Load",loads or MISSING)
    pair(4,1,"Swap",qty(host["swap"])+"/"+qty(host["swap_max"]))
    if b.h==6:
        b.put(0,5,f'Uptime {duration(host["up"])}   run {num(host["runnable"])}   I/O wait {num(host["blocked"])}',"dim")
    if b.h>6:
        pair(5,0,"Run",num(host["runnable"])+" / "+num(host["tasks"])+" threads")
        pair(5,1,"Up",duration(host["up"]))
        cores=host["cores"]
        if host.get("core_count"):
            blocks="".join("·" if v is None else "▁▂▃▄▅▆▇█"[int(min(100,v)*.07)] for v in cores[:max(1,b.w-15)])
            name=f"CPU ×{host['core_count']:g}  "
            b.put(0,6,name,"dim")
            b.put(len(name),6,blocks or "cgroup","mint")
    if b.h>=10:
        b.put(0,8,"CPU over time","dim")
        b.put(14,8,spark(hist["cpu"],max(1,b.w-14),100),"mint")
        b.put(0,9,"RAM over time","dim")
        b.put(14,9,spark(hist["ram"],max(1,b.w-14),100),"lilac")
    if b.h>=12:
        pair(10,0,"PSI CPU",pct(host["psi_cpu"]))
        pair(10,1,"PSI I/O",pct(host["psi_io"]))
        pair(11,0,"CTX/s",num(host["ctx"]))
        pair(11,1,"IRQ/s",num(host["irq"]))
    if b.h>=14:
        b.put(0,13,"Network  "+(host["iface"] or MISSING)+"     /  "+qty(host["fs"])+" of "+qty(host["fs_max"]),"dim")
        meter(b,0,14,b.w,host["disk"],tone(host["disk"]))


class Dashboard:
    def __init__(self,cfg):
        self.cfg=cfg
        self.visible={1,2,3,4}
        self.group="*"
        self.groups=["*"]
        self.filter=""
        self.search=False
        self.query=""
        self.help=False
        self.problems=False
        self.problem_offset=0
        self.focus=3
        self.entity=None
        self.service=None
        self.entities=[]
        self.nodes=[]
        self.services=[]
        self.stale=False
        self.age=None
        self.now=time.time()
        self.use_pve=(cfg.mode!="off")
        self.regions={}
        self.hz=4

    def effective_service(self,service):
        if service.status=="online" and service.at and self.service_now-service.at>PROBE_STALE_AFTER:
            return replace(service,status="stale")
        return service

    def prepare(self,data):
        self.now=time.time()
        self.service_now=time.monotonic()
        all_rows=data["resources"] if self.use_pve else data["procs"]
        rows=[e for e in all_rows if e.kind!="PVE"]
        self.nodes=[e for e in all_rows if e.kind=="PVE"]
        self.groups=["*"]+sorted(set(chain.from_iterable(e.groups for e in rows)))
        self.all_services=[self.effective_service(s) for s in data["services"].values()]
        services=list(self.all_services)
        # Service names remain stable independently of container moves and display selection.
        by_project={s.vmid for s in services if s.vmid}
        site="site:"+self.cfg.title if self.cfg.title else "project"
        if by_project and self.use_pve:self.groups.insert(1,site)
        if self.group not in self.groups:self.group="*"
        if self.group==site and self.use_pve:rows=[e for e in rows if e.ident in by_project]
        elif self.group!="*":rows=[e for e in rows if self.group in e.groups]
        if self.group!="*":
            ids={e.ident for e in rows}
            services=[s for s in services if s.vmid in ids]
        q=self.query if self.search else self.filter
        if q:
            q=q.casefold()
            matches=[s for s in services if q in s.name.casefold() or (self.use_pve and q in str(s.vmid or ""))]
            ids={s.vmid for s in matches if self.use_pve}
            rows=[r for r in rows if (self.use_pve and r.ident in ids) or q in " ".join((r.name,r.kind,str(r.ident),*r.groups)).casefold()]
            ids={r.ident for r in rows}
            services=[s for s in services if s in matches or (self.use_pve and s.vmid in ids)]
        self.entities=rows
        self.services=services
        if self.entity not in {e.key for e in rows}:
            first=next((e for e in rows if self.use_pve and services and e.ident==services[0].vmid),None)
            self.entity=first.key if first else rows[0].key if rows else None
        row = next((e for e in rows if e.key == self.entity), None)
        candidates = services
        if self.use_pve and self.focus == 3 and row:
            candidates = [s for s in services if s.vmid == row.ident]
        if self.service not in {s.name for s in candidates}:
            self.service = candidates[0].name if candidates else None
        self.inventory_status = data["pve_status"]
        stamp=data["pve_time"]
        self.age=max(0,self.now-stamp) if stamp is not None else None
        self.stale=self.use_pve and (self.age is None or self.age>45 or data["pve_status"]!="OK")

    def entity_select(self,key):
        row=next((e for e in self.entities if e.key==key),None)
        if not row:return
        self.entity=key
        if not self.use_pve:return
        matching=next((s for s in self.services if s.vmid==row.ident),None)
        self.service=matching.name if matching else None

    def service_select(self,name):
        s=next((s for s in self.services if s.name==name),None)
        if not s:return
        self.service=s.name
        if not self.use_pve:return
        row=next((e for e in self.entities if e.ident==s.vmid),None)
        if row:self.entity=row.key

    def move(self,delta,focus=None):
        focus=focus or self.focus
        if focus==4 and self.services:
            names=[s.name for s in self.services]
            self.focus=4
            i=names.index(self.service) if self.service in names else (-1 if delta>0 else 0)
            self.service_select(names[(i+delta)%len(names)])
        elif self.entities:
            keys=[e.key for e in self.entities]
            i=keys.index(self.entity) if self.entity in keys else 0
            self.entity_select(keys[(i+delta)%len(keys)])

    def action(self,action):
        if not action:return
        cmd,value=action
        if cmd=="problems":
            self.problems=True
            self.problem_offset=0
        elif cmd=="toggle":
            self.visible.symmetric_difference_update({value})
        elif cmd=="service":
            self.focus=4;self.service_select(value)
        elif cmd=="entity":
            self.focus=3;self.entity_select(value)
        elif cmd=="group" and self.groups:
            self.group=self.groups[(self.groups.index(self.group)+value)%len(self.groups)]
        elif cmd=="find":
            self.query=self.filter;self.search=True

    @staticmethod
    def _inventory_error(status):
        if status == "waiting":
            return "Waiting for first inventory"
        if status == "stale sample":
            return "Inventory sample went backwards"
        if status in ("HTTP 401", "HTTP 403"):
            return "Inventory access denied · " + str(status)
        return "Inventory read error · " + str(status)

    def inventory_message(self):
        return "Inventory stale" if self.inventory_status == "OK" else self._inventory_error(self.inventory_status)

    def draw_problems(self, frame, data):
        issues = []
        def add(source, message, since, success):
            age = duration(self.now - since) if since is not None else MISSING
            last = time.strftime("%H:%M:%S", time.localtime(success)) if success is not None else MISSING
            issues.append((source + " · " + message, "For " + age + " · last success " + last))

        if self.use_pve and self.stale and self.inventory_status != "waiting":
            stamp = data["pve_time"]
            since = stamp + 45 if self.inventory_status == "OK" and stamp else data.get("pve_since")
            add("PVE", self.inventory_message(), since, stamp)
        base = data.get("inventory_base")
        if self.use_pve and base and data.get("inventory_source") == "panel":
            bstatus, btime = base.get("status"), base.get("time")
            if bstatus != "OK" or btime is None or self.now - btime > 45:
                reason = "Inventory stale" if bstatus == "OK" else self._inventory_error(bstatus)
                since = (btime + 45) if bstatus == "OK" and btime else base.get("since") or btime
                add("PVE base", reason, since, btime)
        if data.get("local_since") is not None:
            add("Linux", "Measurement read error", data["local_since"], data.get("local_success"))
        panel = data["panel"]
        if self.cfg.panel and data.get("panel_since") is not None:
            code = panel.get("counts_auth") or panel.get("api")
            reason = {401:"Session required", 403:"Access denied"}.get(code, "Panel read error")
            if reason == "Panel read error" and panel.get("errors"):
                reason = panel["errors"][0]
            add("Panel", reason + (f" · HTTP {code}" if code and code not in (200, 401, 403) else ""),
                data["panel_since"], data.get("panel_success"))
        for name, info in (data.get("loops") or {}).items():
            if not info.get("started"):
                continue
            if info.get("alive") is False or info.get("stalled"):
                title = {"local":"Linux", "pve":"PVE", "services":"Probes", "panel":"Panel"}.get(name, name)
                message = "Collector stopped" if info.get("alive") is False else "Refresh stalled"
                age = info.get("age")
                since = self.now - age if age is not None else None
                add(title + " collector", message, since, None)
        for service in data["services"].values():
            service = self.effective_service(service)
            if service.status == "stale":
                age = max(0.0, self.service_now - service.at)
                title = service.name + (f" · VMID {service.vmid}" if service.vmid else "")
                add(title, "stale sample", self.now - age, service.last_success)
            elif service.failed_since is not None:
                title = service.name + (f" · VMID {service.vmid}" if service.vmid else "")
                add(title, service.status, service.failed_since, service.last_success)
        capacity = max(1, (frame.h - 5) // 2)
        self.problem_offset = min(max(0, self.problem_offset), max(0, len(issues) - capacity))
        frame.put(1,2,f"Problems only · {len(issues)}","brand")
        if not issues:
            waiting = not data["local"] or any(s.at == 0 for s in data["services"].values())
            waiting |= self.use_pve and self.inventory_status == "waiting"
            waiting |= self.cfg.panel and not panel
            frame.put(1,4,"Waiting for measurements" if waiting else "No problems detected","dim")
        for idx,(title, timing) in enumerate(issues[self.problem_offset:self.problem_offset + capacity]):
            frame.put(1,4+2*idx,shorten(title,frame.w-2),"gold")
            frame.put(2,5+2*idx,shorten(timing,frame.w-3),"dim")
        frame.put(1,frame.h-1,"p / Esc back   ↑↓ scroll   q quit","chrome")
        frame.hit(0,frame.h-1,14,1,("problems",0))

    def fleet(self,b):
        rows=self.entities
        if not rows:
            if self.use_pve and self.stale:
                text = self.inventory_message()
            elif self.filter or self.search or self.group != "*":
                text = "No matching resources"
            else:
                text = "Inventory current · 0 guests" if self.use_pve else "Waiting for processes"
            b.put(0,0,text,"dim");return
        idx=next((i for i,e in enumerate(rows) if e.key==self.entity),0)
        sel=rows[idx]
        compact=b.h<=9
        node=next((n for n in self.nodes if n.node==sel.node),None)
        node_line=int(node is not None and b.h>=6)
        io_line=int(self.use_pve and not self.stale and b.h>=7)
        if compact:
            cols=max(1,min(3,b.w//18))
            each=b.w//cols
            n=max(1,b.h-1-node_line-io_line)*cols
            start=idx//n*n
            for i,e in enumerate(rows[start:start+n]):
                x,y=(i%cols)*each,i//cols
                ident=str(e.ident)+" " if self.use_pve else ""
                b.put(x,y,("›" if e.key==sel.key else " ")+("·" if self.stale else health_dot(e.status))+ident+e.name,
                      "sel" if e.key==sel.key else "dim" if self.stale else state_style(e.status),each-1)
                b.hit(x,y,each-1,1,("entity",e.key))
        else:
            namew=max(8,b.w-38)
            title=f'  {"CT/VM" if self.use_pve else "PID":<8} {"NAME":<{namew}} {"CPU":>5} {"RAM":>6} {"DISK" if self.use_pve else "THREADS":>6}'
            b.put(0,0,title,"dim")
            capacity=max(1,b.h-2-node_line-io_line)
            start=idx//capacity*capacity
            for i,e in enumerate(rows[start:start+capacity],1):
                group=(e.kind+str(e.ident)) if self.use_pve else str(e.ident)
                last=pct(percent_disk(e)) if self.use_pve else num(e.threads)
                cpu,ram=pct(e.cpu),pct(e.memory_pct) if self.use_pve else qty(e.used)
                if self.stale:cpu=ram=last=MISSING
                row=f'{"›" if e.key==sel.key else " "}{"·" if self.stale else health_dot(e.status)}{group:<8} {shorten(e.name,namew):<{namew}} {cpu:>5} {ram:>6} {last:>6}'
                b.put(0,i,row,"sel" if e.key==sel.key else "dim" if self.stale or e.status in ("stopped","template") else "card")
                b.hit(0,i,b.w,1,("entity",e.key))
        if b.h>=2:
            summary=f"{sel.kind}{sel.ident} {sel.name}  ·  "
            if self.stale:summary+="last inventory · no current measurements"
            else:summary+=f"CPU {pct(sel.cpu)}   RAM {qty(sel.used)}/{qty(sel.limit)}"
            b.put(0,b.h-1,summary,"cyan")
        if node_line:
            summary="PVE "+node.node+"  ·  "
            summary+="no current measurements" if self.stale else f"CPU {pct(node.cpu)}   RAM {qty(node.used)}/{qty(node.limit)}"
            b.put(0,b.h-2-io_line,summary,"lilac")
        if io_line:
            b.put(0,b.h-2,"NET ↓"+scaled(sel.rx,"/s")+" ↑"+scaled(sel.tx,"/s")+"   I/O R "+scaled(sel.rd,"/s")+" W "+scaled(sel.wr,"/s"),"dim")

    def signals(self,b,data):
        services=self.services
        guest = next((e for e in self.entities if self.use_pve and e.key == self.entity), None)
        unlinked = f"{guest.kind}{guest.ident} · no probe linked" if guest else "No probe selected"
        if self.cfg.endpoints and guest and self.service is None and b.h < 4:
            b.put(0,0,unlinked,"dim");return
        if self.cfg.endpoints and not services:
            b.put(0,0,unlinked if guest and not any(s.vmid == guest.ident for s in data["services"].values()) else "No probes for the current filter","dim");return
        if not services:
            if self.cfg.panel and not self.cfg.endpoints:
                self.panel_only_signals(b,data)
            else:
                self.kernel_signals(b,data)
            return
        selected=next((s for s in services if s.name==self.service),None)
        panel=data["panel"]
        # Reserve three compact lines for project counters, plus the active service.
        panel_rows=3 if self.cfg.panel and b.h>=6 else 0
        detail=int(b.h>=4)
        heading=int(b.h>=12)
        slots=max(1,b.h-panel_rows-detail-heading)
        idx=services.index(selected) if selected else 0
        start=idx//slots*slots
        shown=services[start:start+slots]
        rtt_x=min(32,max(15,b.w//2))
        graph_x=rtt_x+10
        if heading:
            b.put(0,0,"PROBE","dim");b.put(rtt_x,0,"RTT","dim");b.put(graph_x,0,"HISTORY / LAST SAMPLE","dim")
        for i,s in enumerate(shown,heading):
            selected_row=s.name==self.service
            owner = next((e.kind for e in self.entities if self.use_pve and e.ident == s.vmid), "VMID ")
            target = f"{owner}{s.vmid} " if s.vmid is not None else ""

            b.put(0,i,("›" if selected_row else " ")+health_dot(s.status)+" "+target+s.name,"sel" if selected_row else state_style(s.status),rtt_x-1)
            rtt=(num(s.rtt)+" ms") if s.status=="online" else s.status
            b.put(rtt_x,i,rtt,state_style(s.status),9)
            span=min(18,max(4,b.w-graph_x))
            # Fixed log scale keeps 1 ms and 200 ms distinguishable across rows.
            hist=[None if v is None else math.log2(1+v) for v in s.hist]
            b.put(graph_x,i,spark(hist,span,9),"lilac",span)
            if b.w-graph_x-span>6:
                b.put(graph_x+span+1,i,duration(s.uptime),"dim")
            b.hit(0,i,b.w,1,("service",s.name))
        y=len(shown)+heading
        if detail and y<b.h-panel_rows:
            text=selected.name+"  "+(selected.model or "model "+MISSING) if selected else unlinked
            if selected and selected.call_ms is not None:text+="   infer. "+num(selected.call_ms)+" ms"
            b.put(0,y,text,"white");y+=1
        if selected and y+1<b.h-panel_rows:
            b.put(0,y,"Modules "+num(selected.modules)+"   call sample "+num(selected.call_count)+"   up "+duration(selected.uptime),"dim");y+=1
        if selected and y+1<b.h-panel_rows:
            b.put(0,y,"Model: "+(selected.model_source or MISSING)+"   CT "+str(selected.vmid or MISSING),"dim")
        if panel_rows:
            def val(key):
                v=panel.get(key)
                return str(v) if v is not None else MISSING
            threads=val("topics") if selected and panel.get("topics_for")==selected.name else MISSING
            y=b.h-panel_rows
            b.put(0,y,"Tasks "+val("tasks")+"   Thr "+threads+"   Plan "+val("schedule")+"   Skills "+val("skills"),"card")
            b.put(0,y+1,"UI "+val("release")+"   Cons "+val("consensus")+"   Models "+val("models"),"card")
            auth = panel.get("counts_auth") or panel.get("api")
            if auth in (401, 403) and panel.get("api") != 200:
                b.put(0,y+1,("Session required" if auth == 401 else "Access denied") + f" · HTTP {auth} · UI " + val("release"),"gold")

            code=panel.get("api")
            api=("HTTP "+str(code)) if code else MISSING
            public="OK" if panel.get("adapter") else MISSING
            info = f"Panel {public}   sessions {val('sessions')}   API {api}"
            if auth in (401,403) and panel.get("api") == 200:
                info = ("Session required" if auth == 401 else "Access denied") + f" · HTTP {auth} · " + info
            b.put(0,y+2,info,"dim")

    def panel_only_signals(self,b,data):
        panel=data["panel"]
        if not panel:
            b.put(0,0,"Waiting for panel measurements","dim");return
        def val(key):
            v=panel.get(key)
            return str(v) if v is not None else MISSING
        auth=panel.get("counts_auth") or panel.get("api")
        code=panel.get("api")
        public="OK" if panel.get("adapter") else MISSING
        info=f"Panel {public}   sessions {val('sessions')}   API " + (("HTTP "+str(code)) if code else MISSING)
        b.put(0,0,info,"card")
        if auth in (401,403) and panel.get("api") != 200:
            b.put(0,1,("Session required" if auth==401 else "Access denied")+f" · HTTP {auth} · UI "+val("release"),"gold")
        else:
            b.put(0,1,"UI "+val("release")+"   Tasks "+val("tasks")+"   Plan "+val("schedule")+"   Skills "+val("skills"),"card")
        if b.h>2:
            b.put(0,2,"Threads "+val("topics")+"   Consensus "+val("consensus")+"   Models "+val("models"),"card")
        if b.h>3 and panel.get("errors"):
            b.put(0,3,shorten("Errors: "+" · ".join(panel["errors"]),b.w),"rose")

    def kernel_signals(self,b,data):
        h=data["local"]
        if not h:return
        hist=h.get("hist",{})
        metrics=[("Context/s","ctx","cyan"),("IRQ/s","irq","lilac"),("Fork/s","fork","gold"),
                 ("PSI CPU %","psi_cpu","mint"),("PSI RAM %","psi_mem","lilac"),("PSI I/O %","psi_io","gold")]
        for y,(title,key,color) in enumerate(metrics):
            b.put(0,y,title,"dim");b.put(13,y,num(h.get(key),".1f"),color)
            if b.w>25:b.put(23,y,spark(hist.get(key,()),b.w-23,100 if key.startswith("psi") else None),color)
        if b.h>6:
            b.put(0,6,"Processes "+str(len(data["procs"]))+"   threads "+num(h.get("tasks"))+"   I/O wait "+num(h.get("blocked")),"dim")
        nodes=[e for e in data["resources"] if e.kind=="PVE"]
        if b.h>=13:
            split=b.w//2
            b.put(0,8,"RX  "+scaled(h["rx"],"/s"),"cyan")
            b.put(split,8,"TX  "+scaled(h["tx"],"/s"),"lilac")
            height=min(6,b.h-11)
            area_plot(b,0,9,split-1,height,hist["rx"],"cyan")
            area_plot(b,split,9,b.w-split,height,hist["tx"],"lilac")
        start=min(16,b.h-1) if b.h>=13 else 8
        for y,n in enumerate(nodes[:max(0,b.h-start)],start):
            b.put(0,y,n.name+"   "+(MISSING if self.stale else "CPU "+pct(n.cpu)+"   RAM "+pct(n.memory_pct)),"cyan")

    def draw(self,w,h,data,phase):
        self.prepare(data)
        f=Frame(w,h)
        brand = "◈ GALAXY TOOL v3" if w >= 80 else "GALAXY v3"
        services = list(self.all_services)
        summary = []
        if services:
            good = sum(s.status == "online" for s in services)
            summary.append(f"Probes {good}/{len(services)}")
        if self.use_pve:
            age = duration(self.age)
            if self.inventory_status == "waiting":
                summary.append("PVE waiting")
            elif self.inventory_status != "OK":
                summary.append("PVE error" + (" · " + age if self.age is not None else ""))
            elif self.stale:
                summary.append("Inventory stale " + age)
            else:
                guests = [r for r in data["resources"] if r.kind != "PVE"]
                running = sum(r.status == "running" for r in guests)
                summary.append(f"PVE {running}/{len(guests)} · {age}")
        status = " · ".join(summary)
        clock = w >= 56
        right = w - (11 if clock else 1)
        if status:
            if right - len(status) < len(brand) + 2:
                brand = "v3"
            start = max(len(brand) + 2, right - len(status))
            f.put(start,0,shorten(status,right-start),"gold" if self.stale else "brand2")
        else:
            start = right
        f.put(1,0,brand,"brand")
        title_width = start - len(brand) - 4
        if self.cfg.title and title_width >= 4:
            f.put(len(brand)+2,0,shorten("/ " + self.cfg.title, title_width),"brand2")
        if clock:f.put(w-9,0,time.strftime("%H:%M:%S"),"chrome")
        if w<38 or h<19:
            f.put(0,min(h-1,2),shorten("Minimum 38×19 · q quit",w),"chrome")
            return f
        if self.problems:
            self.draw_problems(f, data)
            return f
        x=1
        for i,name in enumerate(TITLES,1):
            txt=f"{i} {name} "
            f.put(x,1,txt,"tab" if i in self.visible else "muted")
            f.hit(x,1,len(txt),1,("toggle",i))
            x+=len(txt)+1
        if w>=x+10:
            group=self.group if self.group!="*" else "all"
            txt="‹ "+shorten(group,w-x-6)+" ›"
            f.put(x,1,txt,"brand2");f.hit(x,1,2,1,("group",-1));f.hit(x+2,1,len(txt)-2,1,("group",1))
        self.regions=layout(w,h,self.visible,self.help)
        for i,rect in self.regions.items():
            hdr=("SPACE / CITY","HOST","PVE RESOURCES" if self.use_pve else "PROCESSES","PROBES" if self.cfg.endpoints else "KERNEL")[i-1]
            if i==1:extra=self.group if self.group!="*" else "ATLAS"
            elif i==2:extra=(data["local"].get("hostname") or "Linux")+" · 1s"
            elif i==3:
                size=len(self.entities)
                extra=str(size)
                if self.use_pve:
                    age=duration(self.age)
                    source=data.get("inventory_source") or ("cache" if self.cfg.mode=="cache" else "GET")
                    extra+=f" · {source} {age}" if self.age is not None else " · "+data["pve_status"]
                else:extra+=" · CPU"
            elif i==4 and self.cfg.panel and not self.cfg.endpoints:extra="panel"
            elif i==4 and self.cfg.endpoints:extra=f"{sum(s.status=='online' for s in self.services)}/{len(self.services)} · 2s"
            else:extra="PSI · 10s"
            b=card(f,rect,i,hdr,ACCENTS[i-1],extra,self.focus==i)
            if i==1:atlas(b,self.entities,self.services,data["local"],phase,self.entity,self.stale)
            elif i==2:linux_panel(b,data["local"])
            elif i==3:self.fleet(b)
            else:self.signals(b,data)
        if not self.regions:f.put(2,h//2,"1–4 open panel · 0 restore all","chrome")
        if self.help:
            f.put(1,h-3,shorten("1–4 collapse/open · 0 all · Tab focus · ↑↓ select",w-2),"chrome")
            f.put(1,h-2,shorten("[ ] project · / filter · Esc clear filter · p problems · +/- frames · q quit",w-2),"chrome")
        if self.search:footer="Search › "+self.query+"▏   Enter / Esc"
        elif self.filter:footer="/ "+self.filter+"   Esc clear · ↑↓ select"
        else:footer="/ search   [ ] project   ↑↓ select   ?   q"
        legend="p problems" if w < 80 else "p problems   — no data"
        f.put(1,h-1,shorten(footer,w-len(legend)-4),"brand" if self.search else "chrome")
        f.put(w-len(legend)-1,h-1,legend,"muted")
        f.hit(w-len(legend)-1,h-1,10,1,("problems",0))
        f.hit(0,h-1,max(2,min(w-16,9)),1,("find",0))
        return f


def percent_disk(entity):
    if entity.capacity and entity.disk is not None and 0<=entity.disk<=entity.capacity:
        return 100*entity.disk/entity.capacity
