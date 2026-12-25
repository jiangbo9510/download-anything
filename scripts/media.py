"""Site-specific downloaders. A failed extraction never means an unsupported site."""

import copy
import json
import logging
import mimetypes
import os
import re
import subprocess
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit

from components import find_executable
from network import file_type, origin, resource_name, unique, url_name, validate

os.environ["YTDLP_NO_PLUGINS"] = "1"
YOUTUBE_HOSTS = {"www.youtube.com", "youtube.com", "m.youtube.com", "youtu.be"}
COLLECTIONS = {"user", "profile", "timeline", "search", "posts", "favorites", "bookmarks", "tag", "feed", "tweets"}


def detect(url: str) -> tuple[bool | None, bool | None]:
    """Match locally, without downloading anything or starting an update check."""
    try:
        from yt_dlp.extractor import gen_extractor_classes
        yt = any(ie.ie_key() != "Generic" and ie.suitable(url)
                 for ie in gen_extractor_classes())
    except Exception:
        yt = None
    try:
        from gallery_dl import extractor
        gallery = extractor.find(url) is not None
    except Exception:
        gallery = None
    return yt, gallery


def _failure(engine, exc):
    # A third-party exception can include a full signed URL or request headers.
    message = str(exc).lower()
    for pattern, reason in (
        (r"drm|protected content", "DRM 保护"),
        (r"live stream", "不支持直播录制"),
        (r"profile page", "请提供单条帖子或图集链接"),
        (r"captcha|challenge|verify you|confirm you.re not a bot", "需要浏览器验证"),
        (r"login|sign.in|log.in|authentication|401", "需要登录"),
        (r"forbidden|403|permission denied", "拒绝访问"),
        (r"timed out|timeout", "网络超时"),
        (r"429|rate.limit", "站点限流"),
        (r"not found|404|unavailable", "资源不可用"),
        (r"ffmpeg|ffprobe", "媒体组件不可用或合并失败"),
        (r"ssl|certificate", "TLS 证书校验失败"),
        (r"connection|network|urlopen|dns", "网络连接失败"),
    ):
        if re.search(pattern, message):
            return RuntimeError(f"{engine}：{reason}")
    return RuntimeError(f"{engine}：未取得有效媒体，请检查链接、站点权限和组件版本")


def _probe(path, executable, expected):
    try:
        result = subprocess.run(
            [executable, "-v", "error", "-protocol_whitelist", "file",
             "-show_entries", "stream=codec_type", "-of", "json", str(path)],
            capture_output=True, check=True, timeout=30,
        )
        types = {s["codec_type"] for s in json.loads(result.stdout)["streams"]}
        if not types.intersection({"video", "audio"}) or not expected <= types:
            raise ValueError
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
        raise RuntimeError("ffprobe：成品不可读或缺少预期音视频轨道") from None


def _cookies(url, jar):
    """Narrow supplied cookies to the requested host. Never read browser profiles."""
    host = urlsplit(url).hostname
    for cookie in jar or ():
        domain = cookie.domain.lstrip(".")
        if not domain or cookie.is_expired():
            continue
        if domain == host or (cookie.domain_specified and host.endswith("." + domain)):
            scoped = copy.copy(cookie)
            scoped.domain = host
            scoped.domain_specified = scoped.domain_initial_dot = False
            yield scoped


def youtube_video_url(url):
    """Keep the browser grant on the canonical origin, including for shared short links."""
    from yt_dlp.extractor.youtube import YoutubeIE
    from yt_dlp.utils import ExtractorError

    scheme, host, port = origin(url)
    if scheme == "https" and port == 443 and host in YOUTUBE_HOSTS:
        try:
            video = YoutubeIE.extract_id(url)
            return f"https://www.youtube.com/watch?v={video}"
        except ExtractorError:
            pass
    raise RuntimeError("只允许为单条 HTTPS YouTube 视频授权浏览器会话")


def browser_session(url, browser="chrome"):
    """Check only a supported entry's local login indicators. Never contact the site."""
    try:
        from gallery_dl import cookies, extractor
        from yt_dlp import YoutubeDL
        from yt_dlp.extractor.youtube import YoutubeIE
        from browser_session import _SameOrigin

        parts = validate(url, resolve=False)
        if parts.scheme != "https" or parts.port not in (None, 443):
            return url, None, "unsupported"
        ex = None
        if parts.hostname in YOUTUBE_HOSTS:
            url = youtube_video_url(url)
            domain = ".youtube.com"
        else:
            if parts.hostname in {"twitter.com", "www.twitter.com", "mobile.twitter.com", "www.x.com"}:
                url = parts._replace(netloc="x.com").geturl()
            elif parts.hostname == "instagram.com":
                url = parts._replace(netloc="www.instagram.com").geturl()
            ex = extractor.find(url)
            if not getattr(ex, "cookies_names", None) or ex.subcategory in COLLECTIONS:
                return url, None, "unsupported"
            domain = ex.cookies_domain
            if not domain or origin(url)[1] not in {domain.lstrip("."), "www." + domain.lstrip(".")}:
                return url, None, "unsupported"
        name, _, profile = browser.partition(":")
        silent = logging.Logger("browser-session")
        silent.addHandler(logging.NullHandler())
        with (patch.object(cookies, "logger", silent),
              YoutubeDL({"quiet": True, "cachedir": False, "logger": silent}) as ydl):
            jar = ydl.cookiejar
            jar.set_policy(_SameOrigin(origin(url)))
            # The built-in gallery-dl domain selector limits the browser query itself.
            for cookie in _cookies(url, cookies.load_cookies(
                    (name, profile or "Default", None, None, domain))):
                if cookie.value:
                    jar.set_cookie(cookie)
            if ex is None:
                logged_in = YoutubeIE(ydl).is_authenticated
            else:
                ex.log = silent
                ex.cookies = jar
                logged_in = ex.cookies_check(ex.cookies_names, domain=origin(url)[1])
            if logged_in:
                return url, jar, "authenticated"
            return url, None, "not_logged_in"
    except Exception:
        return url, None, "unavailable"


def _rename(path, ext, *names):
    name = resource_name(*names, ext=ext, fallback=path.stem)
    return path if name == path.name else path.rename(unique(path.with_name(name)))


def _video_name(url):
    name = url_name(url)
    mime = mimetypes.guess_type(name)[0] or ""
    if name.lower().endswith((".m3u8", ".mpd")) or mime.startswith(("video/", "audio/")):
        return name
    return ""


def _video(url, folder, components, cookies):
    components.require("yt-dlp")
    probe = components.require("ffprobe")
    from yt_dlp import YoutubeDL
    from yt_dlp.downloader.external import ExternalFD
    from yt_dlp.postprocessor import ffmpeg

    paths = []
    expected = set()
    source = _video_name(url)
    names = (source,)
    missing = None
    silent = logging.Logger("media")
    silent.addHandler(logging.NullHandler())

    class LocalFFmpeg(ffmpeg.Popen):
        # yt-dlp's ordinary postprocessor options don't cover its own ffprobe
        # calls. Restrict both commands, including each input to a merge.
        @classmethod
        def run(cls, cmd, **kwargs):
            command = cmd.copy()
            if Path(command[0]).stem.lower() == "ffprobe":
                command[1:1] = ["-protocol_whitelist", "file"]
            else:
                for i in reversed(range(len(cmd))):
                    if cmd[i] == "-i":
                        command[i:i] = ["-protocol_whitelist", "file"]
            return super().run(command, **kwargs)

    class Native(YoutubeDL):
        def build_request_director(self, handlers, preferences=None):
            return super().build_request_director(
                [h for h in handlers if h.RH_KEY == "Urllib" or
                 (h.RH_KEY == "Requests" and not cookies)], preferences)

        def process_info(self, info):
            nonlocal missing, names
            if info.get("is_live"):
                raise RuntimeError("live stream")
            formats = info.get("requested_formats") or [info]
            # yt-dlp sets fulltitle to None when it invents a placeholder title.
            title = info.get("fulltitle", info.get("title"))
            if source and info.get("extractor") == "generic":
                title = source
            names = (title, source, _video_name(info.get("url") or formats[0]["url"]))
            if len(formats) > 1:
                try:
                    components.require("ffmpeg")
                except RuntimeError as err:
                    missing = err
                    raise
            expected.clear()
            for fmt in formats:
                if (urlsplit(fmt["url"]).scheme not in {"https", "http"} or
                        fmt.get("protocol") not in {"http", "https", "m3u8", "m3u8_native",
                                                   "http_dash_segments", "http_dash_segments_generator"}):
                    raise RuntimeError("unsupported protocol")
                for kind in ("video", "audio"):
                    if fmt.get(kind[0] + "codec") not in (None, "none"):
                        expected.add(kind)
            return super().process_info(info)

        def urlopen(self, req):
            if cookies and hasattr(req, "url") and origin(req.url) != origin(url):
                for key in ("Authorization", "Cookie", "Referer"):
                    req.headers.pop(key, None)
            return super().urlopen(req)

    def finished(name):
        path = Path(name).resolve()
        if path.parent != folder:
            raise RuntimeError("invalid output directory")
        paths.append((path, expected.copy(), names))

    opts = {
        "ignoreconfig": True, "cachedir": False, "logger": silent,
        "quiet": True, "noprogress": True, "noplaylist": True,
        "geo_bypass": False, "proxy": "",
        "socket_timeout": 20, "retries": 1, "fragment_retries": 1,
        "concurrent_fragment_downloads": 4, "skip_unavailable_fragments": False,
        "hls_prefer_native": True,
        "format": "bv*+ba/b/ba", "restrictfilenames": True,
        "paths": {"home": str(folder)}, "outtmpl": "video-%(autonumber)03d.%(ext)s",
        "post_hooks": [finished],
    }
    if not re.search(r"/(?:status|p)/[^/]+/?$", urlsplit(url).path):
        opts["playlistend"] = 1
    if probe and Path(probe).suffix.lower() == ".exe":
        # The Windows installer keeps both native tools in the same directory.
        opts["ffmpeg_location"] = str(Path(probe).parent)
    opts["js_runtimes"] = {}
    for runtime in ("node", "deno"):
        if executable := find_executable(runtime):
            opts["js_runtimes"][runtime] = {"path": executable}
            break

    # Native HLS may silently switch to FFmpegFD. Disallow the fallback as well.
    def blocked(*args, **kwargs):
        raise RuntimeError("external downloader disabled")

    try:
        with (patch.object(ExternalFD, "real_download", blocked),
              patch.object(ffmpeg, "Popen", LocalFFmpeg), Native(opts) as ydl):
            if cookies:
                from browser_session import _SameOrigin
                ydl.cookiejar.set_policy(_SameOrigin(origin(url)))
            for cookie in _cookies(url, cookies):
                ydl.cookiejar.set_cookie(cookie)
            ydl.extract_info(url, download=True)
    except Exception as exc:
        if missing:
            raise missing from None
        raise _failure("yt-dlp", exc) from None
    if not paths:
        raise _failure("yt-dlp", "")
    for path, streams, _ in paths:
        _probe(path, probe, streams)
    return [_rename(path, path.suffix, *names) for path, _, names in paths]


def _gallery(url, folder, components, cookies, mixed, failures):
    components.require("gallery-dl")
    from gallery_dl import config, extractor, job

    seen = set()
    downloads = {}
    video = False
    errors = []

    class Errors(logging.Handler):
        def emit(self, record):
            errors.append(_failure("gallery-dl", record.getMessage()))

    log = logging.Logger("gallery", logging.WARNING)
    log.addHandler(Errors())

    class Current(job.DownloadJob):
        def _wrap_logger(self, logger):
            return super()._wrap_logger(log)

        def handle_queue(self, url, metadata):
            pass  # Never follow links to other posts, authors or galleries.

        def handle_url(self, url, metadata):
            nonlocal video
            if url in seen:
                return
            seen.add(url)
            ext = (metadata.get("extension") or "").lower()
            if mixed and (ext in ("mp4", "m4v", "mov", "webm", "mp3", "m3u8", "mpd")
                          or url.startswith(("ytdl:", "yt-dlp:"))):
                video = True
                return
            metadata["seq"] = len(seen)
            super().handle_url(url, metadata)
            path = folder / Path(self.pathfmt.filename).name
            if path.is_symlink() or not path.is_file() or path.suffix == ".part":
                return
            name = metadata.get("filename")
            source = url_name(url)
            if isinstance(name, str):
                if "?" in name or "://" in name:
                    name = url_name(name)
                if "/" in name or "\\" in name or name == Path(source).stem:
                    # Use the URL for invalid paths or to recover the original extension and case.
                    name = source
            downloads[path] = (name, source, metadata.get("title"))

        def download(self, url):
            if urlsplit(url).scheme not in ("https", "http"):
                return False
            return super().download(url)

    opts = {"base-directory": str(folder), "directory": [],
            "filename": "item-{seq:04d}.{extension}", "children": False,
            "proxy-env": False, "browser": False, "postprocess": False,
            "retries": 1, "timeout": 20, "async": False}
    settings = [(("extractor",), key, val) for key, val in opts.items()]
    settings.extend([(("output",), "mode", False), (("cache",), "file", ":memory:")])
    try:
        with config.apply(settings):
            ex = extractor.find(url)
            if ex.subcategory in COLLECTIONS:
                raise RuntimeError("profile page")
            current = Current(ex)
            ex._init_session()
            with ex.session:
                if cookies:
                    # gallery-dl checks login against this exact domain. Match the narrowed jar.
                    ex.cookies_domain = origin(url)[1]
                    send = ex.session.send

                    def scoped_send(request, **kwargs):
                        if origin(request.url) != origin(url):
                            for key in ("Cookie", "Authorization", "Referer"):
                                request.headers.pop(key, None)
                        return send(request, **kwargs)

                    ex.session.send = scoped_send
                for cookie in _cookies(url, cookies):
                    ex.session.cookies.set_cookie(cookie)
                status = current.run()
    except Exception as exc:
        raise _failure("gallery-dl", exc) from None
    paths = []
    for path, names in downloads.items():
        with path.open("rb") as f:
            ext = file_type(f.read(128), "")
        if not mixed and ext in (".mp4", ".webm"):
            _probe(path, components.require("ffprobe"), {"video"})
        elif ext not in (".jpg", ".png", ".gif", ".webp", ".avif"):
            status = 1
            continue
        paths.append(_rename(path, ext, *names))
    if status or (not paths and not video):
        error = errors[-1] if errors else _failure("gallery-dl", "")
        if not paths:
            raise error
        failures.append(str(error))
    return paths, video


def download(url: str, folder: Path, engine: str, components, *, cookies=None, errors=None) -> list[Path]:
    folder = folder.resolve()
    if errors is None:
        errors = []
    if engine == "yt-dlp" or (engine == "both" and re.search(
            r"/(?:reel|video|tv)/", urlsplit(url).path)):
        return _video(url, folder, components, cookies)
    if engine not in ("gallery-dl", "both"):
        raise RuntimeError("未知的下载器")
    try:
        paths, video = _gallery(url, folder, components, cookies, engine == "both", errors)
    except RuntimeError as exc:
        if engine != "both" or any(term in str(exc) for term in ("验证", "拒绝访问", "DRM", "单条帖子")):
            raise
        return _video(url, folder, components, cookies)
    if video:
        try:
            paths.extend(_video(url, folder, components, cookies))
        except RuntimeError as exc:
            if not paths:
                raise
            errors.append(str(exc))
    return paths
