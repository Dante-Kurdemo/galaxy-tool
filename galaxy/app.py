"""Terminal lifecycle, escape sequences and tmux integration."""
from __future__ import annotations

import argparse
import os
import re
import select
import shutil
import signal
import subprocess
import sys
import termios
import time
import tty
from dataclasses import replace
from pathlib import Path

from .collect import Monitor
from .common import safe_env
from .config import load_config
from .dashboard import Dashboard
from .screen import Terminal

VERSION="3.1.1"
MOUSE=re.compile(rb"\x1b\[<(\d{1,4});(\d{1,5});(\d{1,5})([Mm])")
ARROWS={b"A":"up",b"B":"down",b"C":"right",b"D":"left"}
TMUX_ENV_KEYS=("DISPLAY","WAYLAND_DISPLAY","XAUTHORITY","XDG_RUNTIME_DIR","TMPDIR","SHELL",
               "COLORTERM","COLORFGBG","NO_COLOR","DBUS_SESSION_BUS_ADDRESS","XDG_SESSION_TYPE",
               "XDG_CURRENT_DESKTOP","TMUX","TMUX_PANE","TMUX_TMPDIR")


def tmux_environment():
    extra={key:os.environ[key] for key in TMUX_ENV_KEYS if key in os.environ}
    return safe_env(extra)


class Keys:
    def __init__(self):
        self.buf=b""
        self.last=0

    def decode(self,chunk):
        if chunk:
            self.buf=(self.buf+chunk)[-4096:]
            self.last=time.monotonic()
        result=[]
        while self.buf:
            b=self.buf
            if b.startswith(b"\x1b"):
                m=MOUSE.match(b)
                if m:
                    if m[4]==b"M": result.append(("mouse",int(m[1]),int(m[2])-1,int(m[3])-1))
                    self.buf=b[m.end():];continue
                if len(b)>=3 and b[1:2] in (b"[",b"O") and b[2:3] in ARROWS:
                    result.append((ARROWS[b[2:3]],));self.buf=b[3:];continue
                if b in (b"\x1b",b"\x1b[",b"\x1bO") or re.fullmatch(rb"\x1b\[<[\d;]{0,20}",b):
                    if time.monotonic()-self.last<.09:break
                    self.buf=b""
                    result.append(("esc",));continue
                seq=re.match(rb"\x1b\[[\x30-\x3f]*[\x20-\x2f]*[\x40-\x7e]",b)
                self.buf=b[seq.end():] if seq else b[1:]
                continue
            size=1 if b[0]<128 else 2 if b[0]<224 else 3 if b[0]<240 else 4
            if len(b)<size:
                if time.monotonic()-self.last>.12:self.buf=b""
                break
            c=b[:size].decode("utf-8","ignore")
            self.buf=b[size:]
            if c:result.append(("key",c))
        return result


def dispatch(d,event,frame):
    kind=event[0]
    if d.problems:
        if kind == "mouse":
            button, x, y = event[1:]
            if button in (64, 65):
                d.problem_offset += -1 if button == 64 else 1
            elif button == 0 and frame.action_at(x, y) == ("problems", 0):
                d.problems = False
        elif kind == "esc" or event in (("key", "p"), ("key", "P")):
            d.problems = False
        elif kind in ("up", "down") or event in (("key", "j"), ("key", "k")):
            d.problem_offset += -1 if kind == "up" or event == ("key", "k") else 1
        elif event == ("key", "q"):
            return False
        return True
    if kind=="mouse":
        _,button,x,y=event
        if button==0:d.action(frame.action_at(x,y))
        if button in (64,65):
            for i,(left,top,w,h) in d.regions.items():
                if i in (3,4) and left<=x<left+w and top<=y<top+h:
                    d.focus=i;d.move(-1 if button==64 else 1);break
        return True
    if kind=="esc":
        if d.search:d.search=False;d.query=d.filter
        elif d.help:d.help=False
        else:d.filter=""
        return True
    if kind in ("up","down","right","left"):
        if not d.search:
            d.move(-1 if kind in ("up","left") else 1,4 if kind in ("right","left") and d.services else d.focus)
        return True
    c=event[1]
    if d.search:
        if c in ("\r","\n"):d.filter=d.query;d.search=False
        elif c in ("\x7f","\b"):d.query=d.query[:-1]
        elif c=="\x15":d.query=""
        elif len(d.query)<48 and ((c.isascii() and c.isalnum()) or c in " ._-:"):d.query+=c
        return True
    if c=="q":return False
    if c in "1234":d.action(("toggle",int(c)))
    elif c=="0":d.visible={1,2,3,4}
    elif c=="/":d.action(("find",0))
    elif c in "[]":d.action(("group",-1 if c=="[" else 1))
    elif c.lower()=="p":d.action(("problems",0))
    elif c=="?":d.help=not d.help
    elif c=="\t":
        d.focus=4 if d.focus==3 and d.services else 3
        if d.focus==4:
            d.service_select(d.service or d.services[0].name)
    elif c in "jk":d.move(1 if c=="j" else -1)
    elif c in "+-":d.hz=max(2,min(6,d.hz+(2 if c=="+" else -2)))
    return True


def run(cfg):
    fd=sys.stdin.fileno()
    if not os.isatty(fd) or not sys.stdout.isatty():
        print("A terminal is required. Use -t when connecting over SSH.",file=sys.stderr)
        return 2
    encoding=(sys.stdout.encoding or "").lower().replace("_","-")
    if "utf" not in encoding:
        print("Galaxy requires a UTF-8 terminal locale.",file=sys.stderr)
        return 2
    if os.getenv("TMUX"):
        where=["-t",os.environ["TMUX_PANE"]] if os.getenv("TMUX_PANE") else []
        tmux_env=tmux_environment()
        sid=subprocess.run(["tmux","display-message",*where,"-p","#S"],capture_output=True,text=True,env=tmux_env).stdout.strip()
        features=subprocess.run(["tmux","display-message",*where,"-p","#{client_termfeatures}"],capture_output=True,text=True,env=tmux_env).stdout
        if "RGB" in features:os.environ["COLORTERM"]="truecolor"
        if sid==cfg.session:
            for opt,value in (("mouse","on"),("status","off")):
                subprocess.run(["tmux","set-option","-t","="+sid+":",opt,value],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,env=tmux_env)
    monitor=Monitor(cfg); d=Dashboard(cfg); terminal=Terminal(); keys=Keys()
    attr=termios.tcgetattr(fd)
    running=True
    def stop(signum,frame):
        nonlocal running
        running=False
    def restore_terminal():
        try:
            termios.tcsetattr(fd,termios.TCSADRAIN,attr)
        except (termios.error,OSError):
            pass
        try:
            sys.stdout.write("\x1b[0m\x1b[?1006l\x1b[?1000l\x1b[?7h\x1b[?25h\x1b[?1049l")
            sys.stdout.flush()
        except (BrokenPipeError,OSError):
            pass
    def enter_screen():
        sys.stdout.write("\x1b[?1049h\x1b[?25l\x1b[?7l\x1b[?1000h\x1b[?1006h")
        sys.stdout.flush()
        terminal.previous=None
    def suspend(signum,frame):
        restore_terminal()
        signal.signal(signal.SIGTSTP,signal.SIG_DFL)
        os.kill(os.getpid(),signal.SIGTSTP)
        # Execution resumes here after SIGCONT.
        signal.signal(signal.SIGTSTP,suspend)
        try:
            tty.setcbreak(fd)
            enter_screen()
        except (termios.error,OSError):
            pass
    for sig in (signal.SIGTERM,signal.SIGHUP):signal.signal(sig,stop)
    if hasattr(signal,"SIGTSTP"):signal.signal(signal.SIGTSTP,suspend)
    try:
        tty.setcbreak(fd)
        enter_screen()
        monitor.start()
        origin=time.monotonic()
        while running:
            w,h=os.get_terminal_size(fd)
            if w<=0 or h<=0:time.sleep(.1);continue
            w,h=min(w,400),min(h,200)
            frame=d.draw(w,h,monitor.snapshot(),time.monotonic()-origin)
            monitor.select_service(d.service or "")
            terminal.paint(frame)
            chunk=b""
            if select.select([fd],[],[],.10 if keys.buf else 1/d.hz)[0]:
                chunk=os.read(fd,256)
                if not chunk:break
            for event in keys.decode(chunk):
                if not dispatch(d,event,frame):running=False;break
    except KeyboardInterrupt:
        pass
    finally:
        monitor.close()
        restore_terminal()
    return 0

def direct_command(args):
    cmd=[str(Path(sys.argv[0]).resolve()),"--direct"]
    if getattr(args,"linux",False):
        cmd.append("--linux")
    for option,value in (("--config",getattr(args,"config",None)),
                         ("--pve-ssh",getattr(args,"pve_ssh",None)),
                         ("--session",getattr(args,"session",None))):
        if value is not None:
            if option=="--config":
                value=str(Path(value).expanduser().absolute())
            cmd.append(f"{option}={value}")
    return cmd


def launch_tmux(cfg,args):
    target="="+cfg.session
    cmd=direct_command(args)
    env=tmux_environment()
    if os.environ.get("TMUX"):
        where=["-t",os.environ["TMUX_PANE"]] if os.getenv("TMUX_PANE") else []
        current=subprocess.run(["tmux","display-message",*where,"-p","#S"],capture_output=True,text=True,env=env).stdout.strip()
        if current==cfg.session:return run(cfg)
        if subprocess.run(["tmux","has-session","-t",target],stderr=subprocess.DEVNULL,env=env).returncode:
            subprocess.run(["tmux","new-session","-d","-s",cfg.session,*cmd],check=True,env=env)
        os.execvpe("tmux",["tmux","switch-client","-t",target],env)
    os.execvpe("tmux",["tmux","new-session","-A","-s",cfg.session,*cmd],env)

def main():
    parser=argparse.ArgumentParser(description="Galaxy Tool: simple terminal monitor for Linux and Proxmox")
    parser.add_argument("--version",action="version",version=VERSION)
    parser.add_argument("--config",metavar="TOML",help="site configuration")
    parser.add_argument("--linux",action="store_true",help="standalone Linux, no network sources")
    parser.add_argument("--pve-ssh",metavar="HOST",help="use an existing trusted SSH login to run pvesh get")
    parser.add_argument("--tmux",action="store_true",help="start or attach to the dashboard session")
    parser.add_argument("--direct",action="store_true",help="draw in the current terminal")
    parser.add_argument("--session",help="tmux session name")
    args=parser.parse_args()
    if args.linux and args.pve_ssh:parser.error("--linux and --pve-ssh are mutually exclusive")
    if args.pve_ssh is not None and not args.pve_ssh.strip():
        parser.error("--pve-ssh requires a non-empty host")
    if args.tmux and args.direct:
        parser.error("--tmux and --direct are mutually exclusive")
    try:
        cfg=load_config(args.config,"off" if args.linux else None,args.pve_ssh)
    except (ValueError,OSError,KeyError,TypeError,AttributeError,RecursionError):
        parser.exit(2,"Galaxy: invalid or unavailable configuration.\n")
    if args.linux:cfg=replace(cfg,mode="off",endpoints=(),panel=False,session="galaxy")
    if args.session:
        if not re.fullmatch(r"[a-zA-Z0-9_-]{1,32}",args.session):parser.error("invalid session name")
        cfg=replace(cfg,session=args.session)
    has_secret=bool((cfg.mode=="api" and os.getenv(cfg.token_env)) or (cfg.panel and os.getenv(cfg.session_env)))
    if not args.direct and (args.tmux or cfg.panel) and shutil.which("tmux"):
        if has_secret:
            if args.tmux:
                print("Galaxy: tmux is disabled while credentials are in the environment; use --direct.",file=sys.stderr)
                return 2
        else:
            return launch_tmux(cfg,args)
    return run(cfg)


if __name__=="__main__":
    raise SystemExit(main())
