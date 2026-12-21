"""Non-secret site configuration; credentials, if used, come from the environment."""
from __future__ import annotations

import os
import re
import shutil
import stat
import tomllib
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from .common import label, valid_id

ENV_NAME = re.compile(r"GALAXY_[A-Z0-9_]{1,48}")
IDENTIFIER = re.compile(r"[a-zA-Z_][a-zA-Z0-9_]{0,63}")
ROUTE = re.compile(r"[A-Za-z0-9_-]+(?:/[A-Za-z0-9_-]+)*")
LOOPBACK = {"127.0.0.1", "localhost", "::1"}


@dataclass(frozen=True)
class Endpoint:
    name: str
    url: str
    vmid: int | None
    http_only: bool
    subject_field: str = "service"


@dataclass(frozen=True)
class Config:
    title: str
    mode: str
    pve_url: str
    ca: str
    peer: str
    cache: str
    endpoints: tuple
    panel: bool
    session: str
    session_env: str = "GALAXY_PANEL_SESSION"
    cookie_name: str = "session"
    subject_param: str = "service"
    public_health_path: str = "/healthz"
    models_route: str = "models"
    token_env: str = "GALAXY_PVE_TOKEN"
    allow_panel_inventory: bool = False
    panel_base: str = "http://127.0.0.1:8090"


def peer_name(value):
    if not isinstance(value, str) or not re.fullmatch(r"(?:[a-zA-Z0-9_][\w.-]*@)?[a-zA-Z0-9][a-zA-Z0-9._-]{0,150}", value):
        raise ValueError("invalid SSH alias")
    return value


def env_name(value, field="environment variable name"):
    if not isinstance(value, str) or not ENV_NAME.fullmatch(value):
        raise ValueError(f"invalid {field}")
    return value


def endpoint_url(url, https=False, loopback_only=False):
    if not isinstance(url, str) or len(url) > 512 or not url.isascii() or any(ord(c) <= 32 for c in url):
        raise ValueError("invalid URL")
    parts = urlsplit(url)
    if parts.scheme not in (("https",) if https else ("http", "https")):
        raise ValueError("invalid URL scheme")
    if not parts.hostname or parts.username is not None or parts.password is not None or parts.query or parts.fragment:
        raise ValueError("URL must be HTTP(S) without credentials or query parameters")
    _ = parts.port
    if loopback_only and parts.hostname not in LOOPBACK:
        raise ValueError("panel URL must use a loopback host")
    return url


def _read_config(path):
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0)
    fd = os.open(Path(path), flags)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("configuration must be a regular file")
        chunks = []
        total = 0
        while total <= 1_000_000:
            chunk = os.read(fd, min(65536, 1_000_001 - total))
            if not chunk:
                break
            total += len(chunk)
            if total > 1_000_000:
                raise ValueError("configuration too large")
            chunks.append(chunk)
        data = b"".join(chunks)
    finally:
        os.close(fd)
    if b"\0" in data:
        raise ValueError("configuration must be text")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError("configuration must be UTF-8") from exc


def _text_field(value, name, allow_empty=True):
    if not isinstance(value, str) or (not allow_empty and not value.strip()) or any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise ValueError(f"invalid {name}")
    if len(value) > 4096:
        raise ValueError(f"{name} too long")
    return value


def _bool_field(table, name, default=False):
    if name not in table:
        return default
    value = table[name]
    if not isinstance(value, bool):
        raise ValueError(f"{name} must be true or false")
    return value


def _identifier(value, name):
    if not isinstance(value, str) or not IDENTIFIER.fullmatch(value):
        raise ValueError(f"invalid {name}")
    return value


def _route(value, name):
    if not isinstance(value, str) or not ROUTE.fullmatch(value):
        raise ValueError(f"invalid {name}")
    return value


def load_config(path=None, mode=None, peer=None):
    if path:
        text = _read_config(path)
    else:
        directory = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
        candidates = [directory / "galaxy-tool/config.toml", Path("/etc/galaxy-tool/config.toml")]
        config_file = next((p for p in candidates if p.is_file()), None)
        text = _read_config(config_file) if config_file else ""
    raw = tomllib.loads(text)
    if not isinstance(raw, dict):
        raise ValueError("configuration must be a table")
    raw_title = raw.get("title", "")
    if not isinstance(raw_title, str):
        raise ValueError("title must be text")
    _text_field(raw_title, "title")
    pve = raw.get("proxmox", {})
    if not isinstance(pve, dict):
        raise ValueError("proxmox must be a table")
    for field in ("url", "ca", "cache", "peer", "mode", "token_env"):
        if field in pve and not isinstance(pve[field], str):
            raise ValueError(f"proxmox.{field} must be text")
    if peer is not None and not isinstance(peer, str):
        raise ValueError("invalid SSH alias")
    configured_mode = pve.get("mode", "auto")
    if not isinstance(configured_mode, str):
        raise ValueError("unknown Proxmox mode")
    mode = "ssh" if peer is not None else mode or configured_mode
    if mode == "auto":
        configured_url = pve.get("url", "")
        override = os.environ.get("GALAXY_PVE_URL", "")
        if override:
            if configured_url and endpoint_url(override, https=True).rstrip("/") != endpoint_url(configured_url, https=True).rstrip("/"):
                raise ValueError("GALAXY_PVE_URL conflicts with proxmox.url")
            url = override
        else:
            url = configured_url
        mode = "api" if url else "native" if Path("/etc/pve").is_dir() and shutil.which("pvesh") else "off"
    else:
        url = pve.get("url", "")
    if mode not in ("api", "native", "cache", "ssh", "off"):
        raise ValueError("unknown Proxmox mode")
    if mode == "api":
        if not url:
            raise ValueError("proxmox.url is required in api mode")
        url = endpoint_url(url, https=True)
        if urlsplit(url).path not in ("", "/"):
            raise ValueError("PVE URL must point to the server root without a path")
    elif url:
        endpoint_url(url)
    peer = peer if peer is not None else pve.get("peer", "")
    if peer is None:
        peer = ""
    if not isinstance(peer, str):
        raise ValueError("invalid SSH alias")
    if mode == "ssh":
        peer_name(peer)
    ca = _text_field(pve.get("ca", ""), "CA path")
    cache = _text_field(pve.get("cache", "/run/galaxy-tool/cluster.json"), "cache path", allow_empty=False)
    token_env = env_name(pve.get("token_env", "GALAXY_PVE_TOKEN"), "token_env")
    panel = raw.get("panel", {})
    if not isinstance(panel, dict):
        raise ValueError("panel must be a table")
    for field in ("session_env", "cookie_name", "subject_field", "subject_param",
                  "public_health_path", "models_route", "base_url"):
        if field in panel and not isinstance(panel[field], str):
            raise ValueError(f"panel.{field} must be text")
    panel_enabled = _bool_field(panel, "enabled", False)
    allow_panel_inventory = _bool_field(panel, "allow_panel_inventory", False)
    session_env = env_name(panel.get("session_env", "GALAXY_PANEL_SESSION"), "session_env")
    if token_env == session_env:
        raise ValueError("token_env and session_env must be different")
    cookie_name = _identifier(panel.get("cookie_name", "session"), "cookie name")
    subject_param = _identifier(panel.get("subject_param", "service"), "subject parameter")
    subject = _identifier(panel.get("subject_field", "service"), "subject field")
    health_route = "/" + _route(panel.get("public_health_path", "healthz"), "public health path")
    models_route = _route(panel.get("models_route", "models"), "models route")
    panel_base = endpoint_url(panel.get("base_url", "http://127.0.0.1:8090"), loopback_only=True)
    services_raw = raw.get("service", [])
    if not isinstance(services_raw, list):
        raise ValueError("service must be a list of tables")
    if len(services_raw) > 48:
        raise ValueError("maximum 48 services")
    endpoints = []
    for row in services_raw:
        if not isinstance(row, dict):
            raise ValueError("service entries must be tables")
        if not isinstance(row.get("name"), str):
            raise ValueError("service name must be text")
        name = label(row.get("name"))
        if not name or any(e.name == name for e in endpoints):
            raise ValueError("service names must be unique")
        if not isinstance(row.get("url"), str):
            raise ValueError("service URL must be text")
        check = row.get("check", "json")
        if check not in ("json", "http"):
            raise ValueError("unknown probe type")
        raw_vmid = row.get("vmid")
        if raw_vmid is None or raw_vmid == "":
            vmid = None
        else:
            vmid = valid_id(raw_vmid)
            if vmid is None:
                raise ValueError("invalid service vmid")
        endpoints.append(Endpoint(name, endpoint_url(row.get("url")), vmid, check == "http", subject))
    session = raw.get("session", "galaxy")
    if not isinstance(session, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,32}", session):
        raise ValueError("invalid session name")
    return Config(
        label(os.environ.get("GALAXY_TITLE", raw_title)), mode, url.rstrip("/"), ca, peer,
        cache, tuple(endpoints), panel_enabled, session, session_env, cookie_name,
        subject_param, health_route, models_route, token_env, allow_panel_inventory, panel_base.rstrip("/"),
    )
