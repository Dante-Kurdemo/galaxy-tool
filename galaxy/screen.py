"""One-cell glyphs, clipped drawing, one alternate screen and differential ANSI output."""
from dataclasses import dataclass
import os
import re
import sys

# (foreground, background, fallback foreground, fallback background, bold)
BG="080f1c"
CARD="0d1929"
RAIL="111f33"
STYLES={
    "base":("96aabd",BG,249,233,False), "card":("a3b8c8",CARD,250,234,False),
    "edge":("354d65",CARD,60,234,False), "edge2":("51788b",CARD,66,234,False),
    "dim":("839aad",CARD,109,234,False), "quiet":("566e86",CARD,66,234,False),
    "white":("e1ecf3",CARD,255,234,True), "mint":("61e0c3",CARD,79,234,False),
    "cyan":("65cce8",CARD,81,234,False), "lilac":("bcabff",CARD,147,234,False),
    "gold":("ffd191",CARD,222,234,False), "rose":("ff8e9e",CARD,210,234,False),
    "sea":("27646b",CARD,30,234,False), "indigo":("615c94",CARD,61,234,False),
    "ochre":("a67b54",CARD,137,234,False), "hot":("fff2cb",CARD,230,234,True),
    "brand":("75efd4",BG,86,233,True), "brand2":("b5abfc",BG,147,233,True),
    "chrome":("9bb2c4",BG,110,233,False), "muted":("647d95",BG,66,233,False),
    "tab":("bed0e2",RAIL,252,236,False), "active":("9bf7dc","193c40",122,23,True),
    "sel":("d0ffef","183539",158,23,True), "ink":("9cb5cb",RAIL,110,236,False),
}
DEFAULT=(" ","base")
BIDI="\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069"
ANSI=re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)?|\x1b\[[0-?]*[ -/]*[@-~]|\x1b[@-_]")


def clean_text(text):
    """Remove terminal control, DEL, C1 and bidirectional override characters."""
    text=ANSI.sub("",str(text))
    return "".join(ch for ch in text if (ord(ch) >= 32 and ord(ch) != 127
                    and not 0x80 <= ord(ch) <= 0x9f and ch not in BIDI))


def ansi(style,truecolor,mono=False):
    a,b,lo,back,bold=STYLES[style]
    attrs="1" if bold else "22"
    if mono:
        return "\x1b[0;"+attrs+(" ;7" if style in ("active","sel") else "").replace(" ","")+"m"
    if truecolor:
        rgb=lambda text:";".join(str(int(text[i:i+2],16)) for i in (0,2,4))
        return f"\x1b[{attrs};38;2;{rgb(a)};48;2;{rgb(b)}m"
    return f"\x1b[{attrs};38;5;{lo};48;5;{back}m"


def tone(value,normal="mint"):
    if value is None:return "dim"
    if value>=90:return "rose"
    if value>=72:return "gold"
    return normal


def shorten(text,width):
    text=str(text)
    if width<=0:return ""
    return text if len(text)<=width else text[:width-1]+"…"


class Frame:
    def __init__(self,width,height):
        self.w,self.h=width,height
        self.rows=[[DEFAULT]*width for _ in range(height)]
        self.hits=[]

    def put(self,x,y,text,style="card"):
        if not 0<=y<self.h:return
        text=clean_text(text)
        left=max(0,x)
        right=min(self.w,x+len(text))
        if left<right:
            self.rows[y][left:right]=[(c,style) for c in text[left-x:right-x]]

    def hit(self,x,y,w,h,action):
        self.hits.append((x,y,w,h,action))

    def action_at(self,x,y):
        for left,top,w,h,action in reversed(self.hits):
            if left<=x<left+w and top<=y<top+h:return action
        return None


class Terminal:
    def __init__(self):
        true=os.getenv("COLORTERM","").lower() in ("truecolor","24bit") or "direct" in os.getenv("TERM","")
        self.colors={name:ansi(name,true,"NO_COLOR" in os.environ) for name in STYLES}
        self.previous=None

    def paint(self,frame):
        prev=self.previous
        if prev and (prev.w,prev.h)!=(frame.w,frame.h):prev=None
        parts=[]
        for y,row in enumerate(frame.rows):
            old=prev.rows[y] if prev else None
            if row==old:continue
            last=-1
            color=None
            for x,cell in enumerate(row):
                if old and cell==old[x]:continue
                ch,style=cell
                if x!=last:parts.append(f"\x1b[{y+1};{x+1}H")
                if style!=color:
                    parts.append(self.colors[style]);color=style
                parts.append(ch)
                last=x+1
        if parts:
            sys.stdout.write("".join(parts));sys.stdout.flush()
        self.previous=frame


@dataclass
class Box:
    f: Frame
    x: int
    y: int
    w: int
    h: int

    def put(self,x,y,text,style="card",limit=None):
        if not 0<=y<self.h or x>=self.w:return
        text=clean_text(text)
        if x<0:text=text[-x:];x=0
        self.f.put(self.x+x,self.y+y,shorten(text,min(self.w-x,limit) if limit is not None else self.w-x),style)

    def hit(self,x,y,w,h,action):
        self.f.hit(self.x+x,self.y+y,min(w,self.w-x),min(h,self.h-y),action)


def card(f,rect,num,title,color,extra="",focus=False):
    x,y,w,h=rect
    border="edge2" if focus else "edge"
    f.put(x,y,"╭"+"─"*(w-2)+"╮",border)
    for i in range(1,h-1):
        f.put(x,y+i,"│",border)
        f.rows[y+i][x+1:x+w-1]=[(" ","card")]*(w-2)
        f.put(x+w-1,y+i,"│",border)
    if h>=2:f.put(x,y+h-1,"╰"+"─"*(w-2)+"╯",border)
    head=f" {num} {title} "
    f.put(x+2,y,shorten(head,w-6),color)
    extra=shorten(extra,max(0,w-len(head)-9))
    if extra:f.put(x+w-5-len(extra),y,extra,"dim")
    f.put(x+w-4,y," − ",color)
    f.hit(x,y,w,1,("toggle",num))
    return Box(f,x+2,y+1,max(0,w-4),max(0,h-2))


def meter(box,x,y,width,value,color):
    if width<=0:return
    if value is None:
        box.put(x,y,"·"*width,"quiet");return
    amount=min(width,max(0,width*value/100))
    full=int(amount)
    box.put(x,y,"━"*width,"quiet")
    box.put(x,y,"━"*full,color)
    if full<width:box.put(x+full,y,"╸" if amount-full>=.5 else "╺",color)


def area_plot(box,x,y,width,height,values,color,inverse=False):
    """Signed stacked eighth-blocks. Empty columns are time for which we have no sample."""
    if width<=0 or height<=0:return
    values=list(values)[-width:]
    peak=max((v for v in values if v is not None),default=0)
    offset=width-len(values)
    levels=" ▁▂▃▄▅▆▇█"
    for i,val in enumerate(values):
        if val is None:continue
        n=round(height*8*val/peak) if peak else 0
        for line in range(height):
            blocks=min(8,max(0,n-8*line))
            if blocks:
                box.put(x+offset+i,y+(line if inverse else height-1-line),levels[blocks],color)
            elif line==0:
                box.put(x+offset+i,y+(0 if inverse else height-1),"·","quiet")
