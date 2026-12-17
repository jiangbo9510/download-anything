#!/usr/bin/env python3
"""Download one URL or inspect the installed components."""
import argparse
import hashlib
import json
import os
import re
import secrets
import sys
import time
from contextlib import nullcontext, suppress
from http.client import HTTPException
from pathlib import Path
from tempfile import TemporaryDirectory

import media
import network as net
from components import Components
from import_pikpak import offer
from messages import text, translate

RETRY_WINDOW = 15 * 60


def setup():
    os.environ["PATH"] = str(Path(sys.executable).parent) + os.pathsep + os.environ.get("PATH", "")
    try:
        import ffmpeg
        if getattr(ffmpeg, "FFMPEG_PATH", None):
            # Use the native binary. The wheel's console wrapper drops the exit status.
            os.environ["PATH"] = str(Path(ffmpeg.FFMPEG_PATH).parent) + os.pathsep + os.environ["PATH"]
    except (ImportError, OSError):
        pass
    sys.addaudithook(net.guard_connections)


class Parser(argparse.ArgumentParser):
    def error(self, message):
        # argparse may echo an entire signed URL in an "unrecognized arguments" error.
        raise RuntimeError("请输入单个 HTTP(S) URL，或使用 --doctor [--refresh]；详见 --help")


def parse(argv):
    parser = Parser(description=text("下载一个 URL。直链原样保存，支持的站点用专用工具，其他网页离线归档。",
                                     "Download a file or media item, or save an unsupported webpage offline."))
    parser.add_argument("url", nargs="?", help=text("单个 HTTP(S) 链接，使用 - 从标准输入读取",
                                                  "One HTTP(S) URL, or - to read from standard input"))
    parser.add_argument("-o", "--output", type=Path, default=Path.home() / "Downloads/download-anything",
                        help=text("保存到指定目录，默认 ~/Downloads/download-anything",
                                  "Output directory (default ~/Downloads/download-anything)"))
    parser.add_argument("--doctor", action="store_true", help=text("只检查四个下载与媒体组件", "Check the four download and media tools"))
    parser.add_argument("--refresh", action="store_true", help=text("诊断时忽略版本缓存", "Ignore cached versions during diagnosis"))
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--browser", action="store_true", help=text("授权使用当前站点的临时浏览器，在原站手动验证",
                                                                  "Allow a temporary browser for manual verification on this site"))
    group.add_argument("--retry-with-session", metavar="ID",
                       help=text("仅供客户端在匿名失败、用户明确同意后，凭当次编号重试一次",
                                 "Retry an anonymous failure once, only with explicit user consent"))
    parser.add_argument("--youtube-browser", metavar="chrome",
                        help=text("仅指定匿名失败后检查的 YouTube 配置，例如 chrome:Profile 1",
                                  "Chrome profile to check after an anonymous YouTube failure, e.g. chrome:Profile 1"))
    args = parser.parse_args(argv)
    if (args.doctor == bool(args.url) or (args.refresh and not args.doctor)
            or (args.doctor and (args.browser or args.retry_with_session is not None))
            or (args.youtube_browser is not None and (args.doctor or args.browser))):
        parser.error("")
    if args.url == "-":
        args.url = sys.stdin.readline().strip()
    if not args.doctor:
        net.validate(args.url, resolve=False)
        if args.youtube_browser is not None:
            if not re.fullmatch(r"chrome(?::(?:Default|Profile [0-9]+))?", args.youtube_browser):
                raise RuntimeError("请指定 chrome 或已授权的 chrome:Profile 编号")
            args.url = media.youtube_video_url(args.url)
    return args


def route(matches):
    yt, gallery = matches
    if yt and gallery:
        return "both"
    if yt:
        return "yt-dlp"
    if gallery:
        return "gallery-dl"
    if yt is False and gallery is False:
        return "snapshot"
    raise RuntimeError("下载器支持情况未知，无法生成快照。请检查 --doctor 和 Python 环境")


def media_files(url, directory, engine, components, cookies, errors=None):
    # Downloaders work in isolation. Publish only files they report as complete.
    with TemporaryDirectory(dir=directory) as tmp:
        root = Path(tmp)
        paths = media.download(url, root, engine, components, cookies=cookies, errors=errors)
        if not paths:
            raise RuntimeError("下载器没有返回有效媒体")
        result = []
        images = {}
        for source in paths:
            if source.is_symlink() or not source.resolve().is_relative_to(root.resolve()) or not source.is_file():
                raise RuntimeError("下载器返回了无效路径")
            if not source.stat().st_size or source.suffix.lower() in {".html", ".part", ".m3u8", ".mpd"}:
                raise RuntimeError("下载器没有返回完整文件")
            with source.open("rb") as f:
                if net.classify("", f.read(2048)) != "file":
                    raise RuntimeError("媒体实际为网页或清单")
            name = net.filename(source.name, "media" + source.suffix)
            target = net.unique(directory / name)
            original = target
            if source.suffix.lower() in {".jpg", ".jpeg", ".png", ".webp", ".avif", ".gif"}:
                # Distinct page numbers may have identical artwork. Preserve both names.
                with source.open("rb") as stream:
                    digest = hashlib.file_digest(stream, "sha256").digest()
                original = images.setdefault(digest, target)
            if original == target:
                source.rename(target)
            else:
                try:
                    os.link(original, target)
                except OSError:
                    source.rename(target)
            result.append(target)
        return result


def publish(source, output):
    # Staging is on the same filesystem. Windows rename never replaces a destination.
    while True:
        target = net.unique(output / source.name)
        try:
            if sys.platform == "win32":
                source.rename(target)
            elif source.is_dir():
                target.mkdir()
                for child in source.iterdir():
                    child.rename(target / child.name)
            else:
                os.link(source, target)
            return target
        except FileExistsError:
            continue


class Download:
    def __init__(self, components, session=None, youtube_browser=None):
        self.components = components
        self.session = session
        self.engine = None
        self.retried = set()
        self.media_errors = []
        self.youtube_browser = youtube_browser
        self.login = None
        self.consent = None

    def match_page(self, matches):
        return route(tuple(
            state if self.components.local(name)["availability"] == "available" else None
            for name, state in zip(("yt-dlp", "gallery-dl"), matches)
        ))

    def page_media(self, url, folder, output, authorized=None):
        files = self.attempt(url, lambda jar: media_files(
            url, folder, self.engine, self.components, authorized or jar, self.media_errors))
        return self.finish_files(files, folder, output)

    def attempt(self, url, operation, *, defer=False):
        net.validate(url)
        try:
            return operation(self.session.cookies_for(url) if self.session else None)
        except RuntimeError as error:
            if not self.session or not any(reason in str(error) for reason in ("需要登录", "需要浏览器验证")):
                raise
            if url in self.retried:
                raise RuntimeError("再次受阻，请稍后手动重试") from None
            reason = str(error)

        def resume():
            self.retried.add(url)
            self.session.recover(url, reason)
            return self.attempt(url, operation)
        return resume if defer else resume()

    def response(self, url, jar, **kwargs):
        if self.session and url in self.retried:
            path = self.session.take_download(url)
            if path is not None:
                return net.attachment(path, url)
        return net.request(url, cookies=jar, **kwargs)

    def save(self, response, head, directory, url, kind="file", referer=None):
        def retry(resume):
            def transfer(jar):
                return resume(lambda headers: self.response(
                    url, jar, referrer=referer, headers=headers))
            return self.attempt(url, transfer)
        return net.save(response, head, directory, kind, retry=retry)

    def asset(self, url, kind, directory, referer):
        def fetch(jar):
            if kind in ("hls", "dash"):
                return media_files(url, directory, "yt-dlp", self.components, jar)[0]
            with self.response(url, jar, referrer=referer) as response:
                head = response.read(8192)
                actual = net.classify(response.headers.get_content_type(), head)
                if actual == "file":
                    return self.save(response, head, directory, url, kind, referer)
                if actual == "html":
                    net.read_html(response, head)
                    raise RuntimeError("资源返回网页，未保存为附件")
                return media_files(url, directory, "yt-dlp", self.components, jar)[0]
        return self.attempt(url, fetch, defer=True)

    def pending_retry(self, url, output, retry_id):
        # An empty file links the client's second invocation to one failed request.
        pending = self.components.cache.parent / "pending"
        nonce = secrets.token_hex(16) if retry_id is None else retry_id
        key = json.dumps([nonce, url, self.youtube_browser or "chrome", str(output.expanduser().resolve())])
        marker = pending / hashlib.sha256(key.encode()).hexdigest()
        if retry_id is None:
            pending.mkdir(mode=0o700, parents=True, exist_ok=True)
            for old in pending.iterdir():
                with suppress(OSError):
                    if re.fullmatch("[0-9a-f]{64}", old.name) and time.time() - old.stat().st_mtime >= RETRY_WINDOW:
                        old.unlink()
            marker.touch(mode=0o600, exist_ok=False)
            return nonce
        with suppress(OSError):
            age = time.time() - marker.stat().st_mtime
            marker.unlink()  # Only one concurrent attempt can consume the marker.
            if 0 <= age < RETRY_WINDOW:
                return
        raise RuntimeError("没有匹配的匿名下载失败记录，或该次重试已使用或过期")

    def run(self, url, output, *, retry_with_session=None):
        if self.session:
            return self._download(url, output)
        browser = self.youtube_browser or "chrome"
        if retry_with_session is not None:
            self.pending_retry(url, output, retry_with_session)
        else:
            try:
                return self._download(url, output)
            except Exception:
                # Any failed download qualifies, independent of the downloader's wording.
                target, jar, self.login = media.browser_session(url, browser)
                if jar is None:
                    raise
                del jar
                host = net.origin(target)[1]
                question = text(f"检测到你已在 Chrome 登录 {host}。可以使用该登录态重试一次吗？授权仅本次下载有效。",
                                f"May I use your signed-in Chrome session for {host} to retry this download once?")
                if not sys.stdin or not sys.stdin.isatty():
                    retry_id = self.pending_retry(url, output, None)
                    self.consent = dict(consent_required=True, prompt=question, retry_id=retry_id)
                    raise
                print(question, "[y/N]", file=sys.stderr, end=" ", flush=True)
                if sys.stdin.readline().strip().lower() not in {"y", "yes", "是", "同意", "允许"}:
                    raise RuntimeError("未获同意，未使用浏览器登录态，下载失败") from None
        target, jar, self.login = media.browser_session(url, browser)
        if jar is None:
            raise RuntimeError("本站登录态已失效或不可用，下载失败")
        self.media_errors.clear()
        return self._download(target, output, authorized=jar)

    def _download(self, url, output, authorized=None):
        parsed = net.validate(url)
        output = output.expanduser().resolve()
        output.mkdir(parents=True, exist_ok=True)
        if self.session:
            self.session.prepare(url)
        with TemporaryDirectory(dir=output, prefix=".incomplete-") as tmp:
            work = Path(tmp)
            folder = work / net.filename(parsed.hostname + "-" + parsed.path.strip("/").split("/")[-1], "entry")
            folder.mkdir()
            # Match original site URLs locally. Ordinary files do not need a media stack.
            path = parsed.path.lower()
            manifest = path.endswith((".m3u8", ".mpd"))
            direct = path.endswith((".mp4", ".mp3", ".m4v", ".m4a", ".webm", ".webp", ".jpg",
                                    ".jpeg", ".png", ".gif", ".pdf", ".zip", ".mov", ".flac"))
            matches = (False, False) if direct or manifest else media.detect(url)
            if authorized is not None and not any(matches):
                raise RuntimeError("无法确认本站下载器，已停止登录态重试")
            if manifest or any(matches):
                self.engine = "yt-dlp" if manifest else self.match_page(matches)
                return self.page_media(url, folder, output, authorized)

            def initial(jar):
                if url in self.retried and not direct and self.session:
                    rendered = self.session.render(url)
                    if rendered:
                        return "html", rendered, url
                with self.response(url, jar) as response:
                    head = response.read(8192)
                    kind = net.classify(response.headers.get_content_type(), head)
                    if kind == "file":
                        return kind, self.save(response, head, folder, url), response.url
                    if kind == "html":
                        return kind, net.read_html(response, head), response.url
                    return kind, None, response.url

            kind, data, final_url = self.attempt(url, initial)
            if kind == "file":
                self.engine = "direct"
                return self.finish_files([data], folder, output)
            if kind in {"hls", "dash"}:
                self.engine = "yt-dlp"
                return self.page_media(final_url, folder, output)
            if direct or final_url != url:
                matches = media.detect(final_url)
            self.engine = self.match_page(matches)
            if self.engine != "snapshot":
                return self.page_media(final_url, folder, output)
            from snapshot import snapshot
            rendered = None
            if self.session and not re.search(r"(?i)<(?:article|main|p|video|audio|img)\b", data):
                rendered = self.session.render(final_url)
            items = snapshot(rendered or data, final_url, folder,
                             lambda src, typ, dest: self.asset(src, typ, dest, final_url))
            items.insert(0, dict(kind="page", path="index.html", status="ok", error=""))
            items.insert(1, dict(kind="text", path="article.md", status="ok", error=""))
            return self.report(items, folder, output)

    def finish_files(self, files, folder, output):
        if len(files) == 1 and not self.media_errors:
            path = publish(files[0], output)
            return dict(status="ok", engine=self.engine, path=str(path), saved=1, failed=0)
        items = [dict(kind="media", path=f.name, status="ok", error="") for f in files]
        items.extend(dict(kind="media", status="failed", path="", error=str(e))
                     for e in self.media_errors)
        return self.report(items, folder, output)

    def report(self, items, folder, output):
        for item in items:
            if item["status"] == "ok":
                continue
            item["error"] = translate(net.redact(item["error"]))
            if any(name in item["error"] for name in ("ffmpeg", "ffprobe", "yt-dlp", "gallery-dl")):
                item["next_step"] = text("运行 --doctor 检查所需组件及版本，再重试该项。",
                                         "Run --doctor to check the required tools and versions, then retry this item.")
            else:
                item["next_step"] = text("确认资源地址和访问权限后重试该项。",
                                         "Check the URL and your access, then retry this item.")
        failed = sum(item["status"] != "ok" for item in items)
        summary = dict(status="partial" if failed else "ok", engine=self.engine,
                       saved=len({item["path"] for item in items if item["status"] == "ok"}), failed=failed)
        with (folder / "download-report.json").open("x", encoding="utf-8") as fp:
            json.dump(dict(**summary, items=items), fp, ensure_ascii=False, indent=2)
        summary["path"] = str(publish(folder, output))
        if failed:
            summary["errors"] = sorted({i["error"] for i in items if i["status"] != "ok"})[:8]
        return summary


def main(argv=None):
    components = Components()
    job = None
    try:
        args = parse(argv)
        if args.doctor:
            result = dict(status="ok", components=components.doctor(refresh=args.refresh))
        else:
            context = nullcontext()
            if args.browser:
                from browser_session import BrowserSession
                context = BrowserSession(enabled=True)
            with context as session:
                job = Download(components, session, args.youtube_browser)
                result = job.run(args.url, args.output, retry_with_session=args.retry_with_session)
    except RuntimeError as error:
        result = dict(status="failed", error=translate(net.redact(str(error))))
    except ImportError:
        result = dict(status="failed", error=text("缺少 Python 依赖，请检查 requirements.txt 和虚拟环境",
                                                  "Missing Python dependency. Check requirements.txt and the virtual environment."))
    except (OSError, HTTPException, ValueError):
        result = dict(status="failed", error=text("网络响应中断或本地文件写入失败，请检查地址和输出目录",
                                                  "The connection or file write failed. Check the URL and output directory."))
    except KeyboardInterrupt:
        result = dict(status="failed", error=text("任务已取消", "Cancelled."))
    except Exception:
        # External libraries may include cookies or signed URLs in exception text.
        result = dict(status="failed", error=text("处理资源失败，请检查文件类型和组件兼容性",
                                                  "Could not process this resource. Check the file type and tool compatibility."))
    if job:
        result["engine"] = job.engine
        if job.login and job.login != "unsupported":
            result["browser_session"] = job.login
        if job.consent:
            result.update(job.consent)
        result["components"] = components.reports()
        if result.get("path") and result.get("saved"):
            result["pikpak"] = offer()
    # PowerShell pipes may use a legacy code page. Keep terminal output readable.
    print(json.dumps(result, ensure_ascii=sys.platform == "win32" and not sys.stdout.isatty()))
    return {"ok": 0, "partial": 2, "failed": 1}[result["status"]]


if __name__ == "__main__":
    setup()
    raise SystemExit(main())
