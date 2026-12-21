#!/usr/bin/env python3
"""Stage immutable releases and atomically select an installed Galaxy version."""
import argparse
import fcntl
import hashlib
import os
from pathlib import Path
import re
import shutil
import tempfile

from galaxy.screen import clean_text

REQUIRED = ("galaxy-tool", "README.md", "install.py", "LICENSE")
REQUIRED_MODULES = ("__init__.py", "api.py", "app.py", "atlas.py", "bridge.py", "collect.py",
                    "common.py", "config.py", "dashboard.py", "linux.py", "proxmox.py", "screen.py")
EXAMPLE_SUFFIXES = (".toml", ".service", ".timer", ".conf")


def runtime_files(source):
    source = Path(source)
    for directory in (source, source / "galaxy", source / "examples"):
        if directory.is_symlink() or not directory.is_dir():
            raise ValueError(f"missing or invalid directory: {directory}")
    package_files = sorted((source / "galaxy").glob("*.py"))
    if any(not (source / "galaxy" / name).is_file() for name in REQUIRED_MODULES):
        raise ValueError("incomplete Galaxy package")
    files = [source / name for name in REQUIRED]
    files += package_files
    files += sorted(p for p in (source / "examples").iterdir() if p.suffix in EXAMPLE_SUFFIXES and not p.is_dir())
    for path in files:
        if path.is_symlink() or not path.is_file():
            raise ValueError(f"missing or invalid release file: {path}")
    return files


def release_id(source):
    digest = hashlib.sha256()
    for path in runtime_files(source):
        digest.update(str(path.relative_to(source)).encode() + b"\0")
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()[:16]


def valid_release(directory):
    try:
        if directory.is_symlink() or not directory.is_dir():
            return False
        entry = directory / "galaxy-tool"
        if entry.is_symlink() or not entry.is_file() or not os.access(entry, os.X_OK):
            return False
        return release_id(directory) == directory.name
    except (OSError, ValueError):
        return False


def ensure_entry(current, bin_dir):
    bin_dir = bin_dir.absolute()
    bin_dir.mkdir(parents=True, exist_ok=True)
    entry = bin_dir / "galaxy-tool"
    expected = os.path.normpath(str(current / "galaxy-tool"))
    if entry.exists() or entry.is_symlink():
        if not entry.is_symlink():
            raise ValueError(f"{entry} already exists and is not a symlink")
        raw = os.readlink(entry)
        actual = raw if os.path.isabs(raw) else os.path.join(str(entry.parent), raw)
        if os.path.normpath(actual) != expected:
            raise ValueError(f"{entry} already exists and points elsewhere")
        return
    entry.symlink_to(current / "galaxy-tool")


def install(prefix, bin_dir, activate=None, source=None):
    prefix = prefix.absolute()
    releases = prefix / "releases"
    releases.mkdir(parents=True, exist_ok=True)
    if releases.is_symlink() or not releases.is_dir():
        raise ValueError(f"{releases} is not a release directory")
    current = prefix / "current"
    with (prefix / ".install.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if current.exists() and not current.is_symlink():
            raise ValueError(f"{current} is not a release link")
        with tempfile.TemporaryDirectory(dir=releases) as work:
            staging = Path(work)
            if activate:
                if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,80}", activate):
                    raise ValueError("invalid release ID")
                target = releases / activate
                if not valid_release(target):
                    raise ValueError("unknown or invalid release")
                ensure_entry(current, bin_dir)
            else:
                source = Path(source).resolve() if source is not None else Path(__file__).resolve().parent
                files = runtime_files(source)
                package = staging / "package"
                package.mkdir(mode=0o755)
                package.chmod(0o755)
                for path in files:
                    if path.is_symlink() or not path.is_file():
                        raise ValueError(f"invalid source file: {path}")
                    dest = package / path.relative_to(source)
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    dest.parent.chmod(0o755)
                    shutil.copyfile(path, dest, follow_symlinks=False)
                    dest.chmod(0o755 if path == source / "galaxy-tool" else 0o644)
                target = releases / release_id(package)
                if target.exists():
                    if not valid_release(target):
                        raise ValueError("release directory contents differ")
                else:
                    package.rename(target)
                    target.chmod(0o755)
                ensure_entry(current, bin_dir)
            previous = Path(os.readlink(current)).name if current.is_symlink() else None
            link = staging / "link"
            link.symlink_to(Path("releases") / target.name)
            os.replace(link, current)
            print(f"Active {clean_text(target.name)} (previous {clean_text(previous or 'none')})")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prefix", type=Path, default=Path.home()/".local/opt/galaxy-tool")
    parser.add_argument("--bin-dir", type=Path, default=Path.home()/".local/bin")
    parser.add_argument("--activate", metavar="RELEASE", help="switch to an existing release by ID")
    args = parser.parse_args()
    try:
        install(args.prefix, args.bin_dir, args.activate)
    except (ValueError, OSError) as exc:
        parser.exit(1, f"Galaxy: {clean_text(exc)}\n")


if __name__ == "__main__":
    main()
