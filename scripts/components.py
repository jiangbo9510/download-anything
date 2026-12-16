"""Local command checks and independent, read-only release checks."""

import gzip
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
import zlib
from concurrent.futures import Future
from http.client import HTTPException
from importlib import metadata
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

TOOLS = {
    "yt-dlp": "视频和流媒体下载",
    "gallery-dl": "图集下载",
    "ffmpeg": "音视频合并或封装",
    "ffprobe": "媒体轨道校验",
}
TTL = 24 * 3600
TIMEOUT = 2.0
MAX_METADATA = 8 * 1024 * 1024


def find_executable(name, *, path=None):
    if sys.platform != "win32":
        return shutil.which(name, path=path)
    # Windows may search the current working directory before PATH, even
    # for shutil.which(). Use only native executables in absolute PATH entries.
    if path is None:
        path = os.environ.get("PATH", "")
    for directory in path.split(os.pathsep):
        exe = Path(directory.strip('"')) / f"{name}.exe"
        if exe.is_absolute() and os.path.isfile(exe):
            return str(exe)


def _probe(name, timeout):
    path = find_executable(name)
    row = dict(name=name, purpose=TOOLS[name], path=None, availability="missing", version=None, source=None,
               latest=None, checked_at=None, status="unknown", reason="未安装或不在 PATH 中")
    if not path:
        found = shutil.which(name, mode=os.F_OK) if sys.platform != "win32" else None
        if found:
            row.update(path=os.path.abspath(found), availability="unavailable", reason="没有执行权限")
        return row
    row["path"] = os.path.abspath(path)
    arg = "-version" if name.startswith("ff") else "--version"
    try:
        result = subprocess.run([row["path"], arg], stdin=subprocess.DEVNULL,
                                capture_output=True, timeout=timeout, check=True)
    except (OSError, subprocess.SubprocessError):
        row.update(availability="unavailable", reason="版本命令执行失败或超时")
        return row
    line = result.stdout[:256].decode(errors="replace").strip()
    match = re.match(r"(?:(?:ffmpeg|ffprobe) version )?v?(\d[\w.+-]*)(?:\s|$)", line)
    row.update(availability="available", version=match[1] if match else None,
               reason="未查询新版" if match else "无法解析本地版本")
    return row


def _origin(row):
    """Only compare releases from a recognized installation of this exact executable."""
    path = Path(row["path"]).resolve()
    name = row["name"]
    pkg = "ffmpeg" if name.startswith("ff") else name
    cellar = re.search(rf"/Cellar/({pkg}(?:@\d+)?)/([\d._]+)/", path.as_posix())
    if cellar:
        return "homebrew", cellar[1], cellar[2]
    dist_name = "ffmpeg-binaries" if pkg == "ffmpeg" else pkg
    try:
        dist = metadata.distribution(dist_name)
        if not dist.read_text("direct_url.json") and any(
            p.name.casefold() == path.name.casefold() and dist.locate_file(p).resolve() == path
            for p in dist.files or ()
        ):
            return "pypi", dist_name, dist.version
    except (OSError, metadata.PackageNotFoundError, ValueError):
        pass

    # Official zip applications carry channel metadata. Never infer a channel
    # from an executable name or compare an unknown build against stable.
    if name == "yt-dlp" and zipfile.is_zipfile(path):
        with zipfile.ZipFile(path) as archive:
            with archive.open("yt_dlp/version.py") as stream:
                header = stream.read(4096).decode(errors="replace")
        if re.search(r"""(?m)^ORIGIN\s*=\s*['"]yt-dlp/yt-dlp['"]""", header):
            channel = re.search(r"""(?m)^CHANNEL\s*=\s*['"](stable|nightly|master)['"]""", header)
            if channel:
                suffix = "" if channel[1] == "stable" else f"-{channel[1]}-builds"
                return "github", "yt-dlp/yt-dlp" + suffix, row["version"]
    return None


def _fetch(url):
    # Use the same direct connection policy as network.request. A system
    # proxy on localhost would be rejected by the public-address guard.
    req = Request(url, headers={"Accept": "application/json", "Accept-Encoding": "gzip",
                                "User-Agent": "download-anything"})
    with build_opener(ProxyHandler({})).open(req, timeout=TIMEOUT) as response:
        if response.headers.get("Content-Encoding", "").lower() == "gzip":
            with gzip.GzipFile(fileobj=response) as stream:
                return json.loads(stream.read(MAX_METADATA))
        return json.loads(response.read(MAX_METADATA))


def _latest(source, package, current):
    from packaging.specifiers import SpecifierSet
    from packaging.version import Version

    if source == "homebrew":
        data = _fetch(f"https://formulae.brew.sh/api/formula/{package}.json")
        version = data["versions"]["stable"]
        revision = int(data["revision"])
        if "@" in package and version.split(".")[0] != package.split("@")[1]:
            raise ValueError
        return version + (f"_{revision}" if revision else "")
    if source == "github":
        return _fetch(f"https://api.github.com/repos/{package}/releases/latest")["tag_name"]
    if Version(current).is_prerelease:
        raise ValueError
    info = _fetch(f"https://pypi.org/pypi/{package}/json")["info"]
    python = SpecifierSet(info.get("requires_python") or "")
    if info.get("yanked") or not python.contains(platform.python_version()) or Version(info["version"]).is_prerelease:
        raise ValueError
    return info["version"]


def _version(value):
    from packaging.version import Version
    version, _, revision = value.partition("_")
    return Version(version), int(revision or 0)


def _check(key, cache_file, refresh, deadline):
    source, package, current = key
    try:
        if not refresh:
            try:
                cached = json.loads(cache_file.read_text())
                if 0 <= time.time() - cached["checked_at"] < TTL:
                    _version(cached["latest"])
                    return cached["latest"], cached["checked_at"], None
            except (OSError, ValueError, TypeError, KeyError, AttributeError):
                pass
        candidate = _latest(source, package, current)
        _version(candidate)
        if time.monotonic() >= deadline:
            return None, None, "查新超时"
        now = time.time()
        try:
            cache_file.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile("w", dir=cache_file.parent, delete=False) as tmp:
                json.dump({"latest": candidate, "checked_at": now}, tmp)
            os.replace(tmp.name, cache_file)
        except OSError:
            pass  # A read-only cache must not turn an otherwise successful check into an error.
        return candidate, now, None
    except HTTPError as exc:
        return None, None, f"版本服务返回 HTTP {exc.code}"
    except TimeoutError:
        return None, None, "查新超时"
    except (OSError, HTTPException, EOFError, zlib.error):
        return None, None, "版本服务不可用"
    except (ValueError, TypeError, KeyError, AttributeError, ImportError):
        return None, None, "无可比较的兼容版本"


class Components:
    def __init__(self, cache_dir=None):
        base = Path(os.getenv("XDG_CACHE_HOME") or Path.home() / ".cache")
        self.cache = Path(cache_dir) if cache_dir else base / "download-anything" / "versions"
        self._local = {}
        self._sources = {}
        self._jobs = {}

    def local(self, name, *, timeout=5):
        """For site matching, do not start a network request."""
        if name not in TOOLS:
            raise ValueError("未知组件")
        if name not in self._local:
            self._local[name] = _probe(name, timeout)
        return self._local[name].copy()

    def require(self, name, *, refresh=False):
        row = self.local(name)
        if row["availability"] != "available":
            raise RuntimeError(f"{name} {row['reason']}，请安装或修复该组件以用于{TOOLS[name]}")
        if row["version"] and name not in self._sources:
            try:
                key = _origin(row)
                if key:
                    _version(key[2])
            except (ImportError, ValueError, OSError, KeyError, AttributeError, zipfile.BadZipFile, RuntimeError):
                key = None
            self._sources[name] = key
            if key and key not in self._jobs:
                identity = (*key, sys.version_info[:2], sys.platform, platform.machine())
                filename = hashlib.sha256(json.dumps(identity).encode()).hexdigest() + ".json"
                deadline = time.monotonic() + TIMEOUT
                result = Future()
                self._jobs[key] = deadline, result
                # ThreadPoolExecutor waits at interpreter exit, delaying small downloads.
                def run():
                    result.set_result(_check(key, self.cache / filename, refresh, deadline))
                try:
                    threading.Thread(target=run, daemon=True).start()
                except RuntimeError:
                    result.set_result((None, None, "无法启动版本检查"))
        return row["path"]

    def reports(self, wait=False):
        rows = []
        for name, probe in self._local.items():
            row = probe.copy()
            rows.append(row)
            if name not in self._sources:
                continue
            key = self._sources[name]
            if not key:
                row["reason"] = "无法确认安装源或发布通道"
                continue
            source, package, current = key
            row.update(source=source, package=package, package_version=current)
            deadline, result = self._jobs[key]
            try:
                latest, checked, reason = result.result(timeout=max(0, deadline - time.monotonic()) if wait else 0)
            except TimeoutError:
                row["reason"] = "查新超时" if time.monotonic() >= deadline else "任务结束时查新尚未完成"
                continue
            row.update(latest=latest, checked_at=checked, reason=reason)
            if latest:
                if _version(current) < _version(latest):
                    row.update(status="outdated", reason=f"可通过原渠道 {source} 更新 {package}")
                elif _version(current) == _version(latest):
                    row["status"] = "current"
                else:
                    row["reason"] = "本地版本高于候选版本"
        return rows

    def doctor(self, refresh=False):
        if refresh:
            self._local.clear()
            self._sources.clear()
            self._jobs.clear()
        for name in TOOLS:
            try:
                self.require(name, refresh=refresh)
            except RuntimeError:
                pass
        return self.reports(wait=True)
