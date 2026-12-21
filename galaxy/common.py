"""Small data contracts shared by the collectors and terminal."""
from __future__ import annotations

import math
import os
import re
from dataclasses import dataclass
from typing import Optional

Number = Optional[float]
MISSING = "—"
SAFE_ENV = ("PATH", "HOME", "USER", "LOGNAME", "LANG", "LC_ALL", "LC_CTYPE", "TZ",
            "TERM", "SSH_AUTH_SOCK", "SSH_AGENT_PID")


def safe_env(extra=None):
    """Minimal environment for helper processes; credentials are never inherited."""
    env = {name: os.environ[name] for name in SAFE_ENV if name in os.environ}
    for name, value in (extra or {}).items():
        if isinstance(value, str):
            env[name] = value
    return env


def number(value, maximum=None):
    if type(value) not in (int, float) or not 0 <= value <= 1e30 or not math.isfinite(value):
        return None
    if maximum is not None and value > maximum:
        return None
    return value


def percent(part, whole):
    if number(part) is None or not number(whole) or part > whole:
        return None
    return 100 * part / whole


def rate(now, before, seconds):
    if now is None or before is None or seconds <= 0 or now < before:
        return None
    return (now - before) / seconds


def label(value, fallback="", size=48):
    # Inventory identifiers only. Never display arbitrary HTTP text, command lines or descriptions.
    if not isinstance(value, str) or not 1 <= len(value) <= size:
        return fallback
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9 ._:@+-]*", value):
        return fallback
    if re.search(r"\d{7}|[A-Za-z0-9]{24}|(?:^|[-_])(?:key|secret|token)(?:[-_]|$)|^(?:pst_|gh[pousr]_|sk-|akia|xox[bap]-)", value, re.I):
        return fallback
    return value


def model_label(value):
    if isinstance(value, dict):
        value = value.get("id")
    if not isinstance(value, str) or len(value) > 160:
        return ""
    leaf = value.rsplit("/", 1)[-1]
    if not re.match(r"^(gpt|gemini|claude|grok|llama|qwen|mistral|deepseek|glm|kimi|o[134])", leaf, re.I):
        return ""
    return label(leaf)


def qty(n, digits=1):
    if n is None:
        return MISSING
    for suffix in ("B", "K", "M", "G", "T", "P"):
        if n < 1024 or suffix == "P":
            return f"{n:.{digits if 0 < n < 100 and suffix != 'B' else 0}f}{suffix}"
        n /= 1024


def pct(n):
    return MISSING if n is None else f"{n:.0f}%"


def duration(n):
    if n is None:
        return MISSING
    n = int(max(0, n))
    if n >= 86400:
        return f"{n//86400}d{n%86400//3600:02}h"
    if n >= 3600:
        return f"{n//3600}h{n%3600//60:02}"
    if n >= 60:
        return f"{n//60}m{n%60:02}"
    return f"{n}s"


@dataclass(frozen=True)
class Entity:
    key: str
    name: str
    kind: str
    ident: int
    status: str
    node: str = ""
    pool: str = ""
    tags: tuple = ()
    cpu: Number = None
    used: Number = None
    limit: Number = None
    disk: Number = None
    capacity: Number = None
    seconds: Number = None
    rx: Number = None
    tx: Number = None
    threads: Number = None
    rd: Number = None
    wr: Number = None

    @property
    def memory_pct(self):
        return percent(self.used, self.limit)

    @property
    def groups(self):
        groups = [f"node:{self.node}"] if self.node else []
        if self.pool:
            groups.append(f"pool:{self.pool}")
        return (*groups, *(f"tag:{t}" for t in self.tags))


@dataclass(frozen=True)
class Service:
    name: str
    vmid: int | None
    status: str
    rtt: Number = None
    uptime: Number = None
    model: str = ""
    model_source: str = ""
    call_ms: Number = None
    call_count: int | None = None
    modules: int | None = None
    hist: tuple = ()
    at: float = 0
    failed_since: Number = None
    last_success: Number = None


def spark(values, width, ceiling=None):
    values = list(values)[-max(1, width):]
    observed = [v for v in values if v is not None]
    if not observed:
        return MISSING
    top = max(ceiling if ceiling is not None else max(observed), 0.00001)
    return "".join("·" if v is None else "▁▂▃▄▅▆▇█"[int(min(1, max(0, v / top)) * 7 + 0.5)] for v in values)


def valid_id(value):
    if type(value) is int and 0 < value < 10_000_000:
        return value
    if isinstance(value, str) and re.fullmatch(r"[1-9]\d{0,6}", value):
        return int(value)
