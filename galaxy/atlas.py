"""Braille planet, projected orbits and a skyline driven by measured utilization."""
import math
from functools import lru_cache


BITS=((1,8),(2,16),(4,32),(64,128))


def ellipse(cx,cy,rx,ry,angle):
    a,b=math.cos(angle),math.sin(angle)
    return cx+rx*a,cy+ry*b-rx*.095*a


@lru_cache(maxsize=24)
def stars_and_rings(w,h):
    cells={}
    def point(x,y,style,rank=0):
        px,py=round(x*2),round(y*4)
        if not (0<=px<w*2 and 0<=py<h*4):return
        pos=px//2,py//4
        mask,old,priority=cells.get(pos,(0,style,-1))
        cells[pos]=(mask|BITS[py%4][px%2],style if rank>=priority else old,max(rank,priority))
    cx,cy=w*.49,(h-1)*.52
    for i in range(max(4,w*h//10)):
        point(((i*97+11)%max(1,w*7))/7,((i*53+7)%max(1,h*9))/9,"edge2")
    for ring,style in ((.97,"indigo"),(.75,"sea"),(.49,"edge2")):
        steps=max(45,w*5)
        for i in range(steps):
            if ring==.97 and i%9 in (0,1):continue
            x,y=ellipse(cx,cy,w*.46*ring,max(.55,h*.33)*ring,i*math.tau/steps)
            point(x,y,style,1)
    # Planet shading is decorative. Only orbital markers carry status.
    rx,ry=max(1,w*.078),max(.48,min(h*.19,w*.037))
    for ix in range(round((cx-rx)*2),round((cx+rx)*2)+1):
        for iy in range(round((cy-ry)*4),round((cy+ry)*4)+1):
            u,v=(ix/2-cx)/rx,(iy/4-cy)/ry
            if u*u+v*v<=1:
                style="mint" if u+v*.45<-.38 else "cyan" if u+v*.45<.18 else "sea"
                point(ix/2,iy/4,style,4)
    for i in range(70):
        a=i*math.tau/70
        x,y=ellipse(cx,cy,rx*1.72,ry*.4,a)
        if math.sin(a)>0 or abs(x-cx)>rx:point(x,y,"hot" if math.sin(a)>.45 else "ochre",6)
    return [(x,y,chr(0x2800+mask),style) for (x,y),(mask,style,_) in cells.items()]


def atlas(box,entities,services,local,phase,selected_key,stale=False):
    if box.h<2 or box.w<16:return
    live_city=bool(services and (stale or not entities))
    known=[s for s in services if s.at]
    ok=sum(s.status=="online" for s in known)
    left=max(10,int(box.w*.49))
    right=box.w-left-1
    legend=box.h>=5
    header=1 if legend else 0
    plot_h=box.h-header-(1 if box.h>=8 else 0)
    if legend:
        box.put(0,0,"ORBIT  "+(f"{ok}/{len(services)} GET" if services else "LINUX" if not entities else "RESOURCES"),"lilac",left)
        box.put(left+1,0,"CITY  "+("RTT rel." if live_city else "RAM rel." if entities else "CPU / core"),"gold",right)
    for x,y,ch,style in stars_and_rings(left,plot_h):
        box.put(x,header+y,ch,style)
    orbit=services or entities[:8]
    for i,item in enumerate(orbit[:12]):
        r=(.97,.75,.49)[i%3]
        a=phase*(.18+i%3*.033)+i*2.39996
        x,y=ellipse(left*.49,(plot_h-1)*.52,left*.46*r,max(.55,plot_h*.33)*r,a)
        x,y=max(0,min(left-1,round(x))),max(0,min(plot_h-1,round(y)))
        state=item.status if services or not stale else "stale"
        color="mint" if state in ("online","running","run","sleep","idle") else "rose" if state in ("alarm","stopped","offline") else "dim"
        box.put(x,header+y,"◆" if i%2==0 else "●",color)
        box.hit(x,header+y,1,1,("service",item.name) if services else ("entity",item.key))
    if not orbit:
        x,y=ellipse(left*.49,(plot_h-1)*.52,left*.42,max(.5,plot_h*.29),phase*.25)
        box.put(max(0,min(left-1,round(x))),header+max(0,min(plot_h-1,round(y))),"✦","mint")
    # Guest towers are grouped into districts on small screens; select the highlighted guest if present.
    count=max(1,min(12,(right+1)//5))
    if live_city:
        slots=[(s.rtt if s.status=="online" else None,s.name,s.status) for s in services[:count]]
    elif entities:
        slots=[]
        for i in range(min(count,len(entities))):
            group=entities[i*len(entities)//min(count,len(entities)):(i+1)*len(entities)//min(count,len(entities))]
            chosen=next((e for e in group if e.key==selected_key),None)
            if chosen is None:chosen=max(group,key=lambda e:e.memory_pct if e.memory_pct is not None else -1)
            slots.append((None if stale else chosen.memory_pct,chosen.key,chosen.status))
    else:
        cores=local.get("cores",[])
        slots=[]
        for i in range(min(count,len(cores))):
            group=cores[i*len(cores)//min(count,len(cores)):(i+1)*len(cores)//min(count,len(cores))]
            v=[n for n in group if n is not None]
            slots.append((sum(v)/len(v) if v else None,None,"running"))
    if not slots:
        box.put(left+1,header+plot_h//2,"— no data","dim",right)
    ceiling=max((value for value,_,_ in slots if value is not None),default=100) if entities or live_city else 100
    for i,(val,key,status) in enumerate(slots):
        x=left+1+i*right//len(slots)
        end=left+1+(i+1)*right//len(slots)
        width=max(1,end-x-1)
        height=1 if val is None else 1+round(max(0,plot_h-2)*min(1,val/max(ceiling,.001)))
        floor=header+plot_h-1
        style="mint" if key and key==selected_key else "indigo" if i%2 else "sea"
        if status in ("stopped","template") or val is None:style="quiet"
        box.put(x,floor-height+1,("┌"+"─"*max(0,width-2)+"┐")[:width] if val is not None else "┄"*width,style)
        for y in range(floor-height+2,floor+1):
            if width<3: building="▥"*width
            else:
                windows="".join("▪" if (k*3+i+y+int(phase*.65))%5 else " " for k in range(width-2))
                building="│"+windows+"│"
            box.put(x,y,building,style if y%3 else ("lilac" if style=="indigo" else style))
        if height>=4 and width>=4:
            roof_y=floor-height
            if roof_y>=header:box.put(x+width//2,roof_y,"╵","gold" if key==selected_key else "indigo")
        if key:box.hit(x,floor-height+1,width,height,("service" if live_city else "entity",key))
    if box.h>=8:
        box.put(0,box.h-1,"◈  "+(local.get("hostname") or "Linux"),"dim",left-1)
        box.put(left+1,box.h-1,"▔"*right,"ochre")
        traffic=(local.get("rx") or 0)+(local.get("tx") or 0)
        if traffic>0 and right>4:
            pos=int(phase*(1+min(4,math.log10(1+traffic))))%(right-2)
            box.put(left+1+pos,box.h-1,"╺━","gold")
