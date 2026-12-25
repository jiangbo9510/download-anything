"""Save the readable part of an unsupported page without executing page code."""

import hashlib
import json
import re
from collections.abc import Callable
from http.client import HTTPException
from html import escape, unescape
from pathlib import Path
from urllib.parse import quote, urldefrag, urljoin, urlsplit

from bs4 import BeautifulSoup, NavigableString
from markdownify import markdownify

from messages import language, text, translate
from network import NotImage, redact as _clean, resource_name, unique, url_name

_STYLE = """
body{max-width:48rem;margin:3rem auto;padding:0 1.25rem;color:#24282d;
font:17px/1.8 system-ui,sans-serif;overflow-wrap:anywhere}
img,video,audio{max-width:100%;height:auto}figure{margin:1em 0}
h1,h2,h3{line-height:1.4}pre,blockquote{background:#f4f6f8;padding:1em;overflow:auto}
table{display:block;overflow:auto;border-collapse:collapse}
td,th{padding:.35em .65em;border:1px solid #cfd7df}a{color:#18588f}
"""
_TAGS = set("article main section div p span h1 h2 h3 h4 h5 h6 b strong i em s u "
            "sub sup small del ins mark code kbd pre blockquote br hr ul ol li dl dt dd "
            "figure figcaption table caption thead tbody tfoot tr th td details summary "
            "a img video audio time cite q abbr samp var ruby rt rp".split())
_MEDIA_URL = re.compile(
    r"""["']([^"'<>\s\\]+?\.(?:m3u8|mpd|mp4|webm|m4v|m4a|mp3)(?:\?[^"'<>\s\\]*)?)["']""",
    re.I,
)
_DIRECTORIES = {"image": "images", "video": "videos", "hls": "videos",
                "dash": "videos", "audio": "audio", "attachment": "attachments"}


def _absolute(base, src):
    try:
        target = urldefrag(urljoin(base, src.strip())).url
        parts = urlsplit(target)
        if src.strip() and parts.scheme in ("http", "https") and parts.hostname and not parts.username:
            return target
    except ValueError:
        pass
    return ""


def _kind(src, mime="", fallback=None):
    path = src.split("?", 1)[0].split("#", 1)[0].lower()
    if path.endswith(".m3u8") or "mpegurl" in mime.lower():
        return "hls"
    if path.endswith(".mpd") or "dash+xml" in mime.lower():
        return "dash"
    if path.endswith((".mp4", ".webm", ".m4v", ".mov", ".mkv")):
        return "video"
    if path.endswith((".mp3", ".ogg", ".m4a", ".wav", ".flac")):
        return "audio"
    if path.endswith((".pdf", ".zip", ".7z", ".rar", ".epub", ".doc", ".docx",
                      ".xlsx", ".xls", ".ppt", ".pptx", ".csv")):
        return "attachment"
    return fallback


def _image_source(tag):
    for name in ("data-original", "data-src", "data-lazy-src", "data-actualsrc", "data-url"):
        if tag.get(name):
            return tag[name]
    for name, value in tag.attrs.items():
        if name.endswith("-image-loader-url") and isinstance(value, str) and value:
            return value
    candidates = tag.get("data-srcset") or tag.get("srcset")
    if not candidates and tag.parent.name == "picture":
        source = tag.parent.find("source", srcset=True)
        candidates = source and source["srcset"]
    if candidates:
        options = [part.split() for part in candidates.split(",") if part.strip()]
        if options:
            def size(item):
                return float(item[-1][:-1]) if re.fullmatch(r"\d+(?:\.\d+)?[wx]", item[-1]) else 0
            return max(options, key=size)[0]
    return tag.get("src", "")


def _is_citation(tag):
    # A paper cited in a bibliography is not an attached download.
    if tag.has_attr("download") or re.search(r"下载|\bdownload\b", tag.get_text(), re.I):
        return False
    listing = tag.find_parent(["ul", "ol"])
    heading = listing and listing.find_previous_sibling()
    return bool(heading and heading.name in ("h2", "h3", "h4") and re.fullmatch(
        r"references?|bibliography|参考(?:文献|资料|链接)[:：]?", heading.get_text(strip=True), re.I))


def _config_media(config):
    try:
        data = json.loads(config)
    except (ValueError, RecursionError):
        return _MEDIA_URL.findall(config)
    if isinstance(data, dict):
        # Alternate encodings describe one video. Ignore the player's ad slots.
        for key in ("video", "video_h265"):
            video = data.get(key)
            src = video.get("url") if isinstance(video, dict) else None
            if isinstance(src, str) and _kind(src) in ("hls", "dash", "video"):
                return [src]
        for key in ("ad", "ads", "advertisement"):
            data.pop(key, None)
    return _MEDIA_URL.findall(json.dumps(data, ensure_ascii=False))


def _page_name(soup, content, url):
    social = soup.select_one('meta[property="og:title"], meta[name="og:title"]')
    heading = content.find("h1") or soup.find("h1")
    slug = re.sub(r"(?i)\.(?:php|aspx?)$", "", url_name(url))
    titles = (soup.title.get_text() if soup.title else "", social.get("content", "") if social else "",
              heading.get_text() if heading else "")
    return resource_name(*(re.sub(r"\s+", " ", t) for t in titles), slug, urlsplit(url).hostname,
                         ext=".html", fallback="index")


def snapshot(html: str, url: str, folder: Path,
             fetch: Callable[[str, str, Path], Path | Callable[[], Path]]) -> list[dict]:
    soup = BeautifulSoup(html, "html.parser")
    lang = soup.html.get("lang", "") if soup.html else ""
    if not re.fullmatch(r"[A-Za-z]{2,8}(?:-[A-Za-z0-9]{1,8})*", lang):
        lang = language()
    title = _clean(soup.title.get_text(strip=True)) if soup.title else ""
    base = (_absolute(url, soup.base.get("href", "")) if soup.base else "") or url
    for tag in soup.select("nav, aside, footer, form, noscript, template, [hidden], [role=navigation], "
                           ".post-actions, .display-none"):
        tag.decompose()
    content = soup.find("article") or soup.find("main") or soup.select_one(
        '[role="main"], .post-content, .entry-content, .article-content, #article-content'
    ) or soup.body or soup
    page_path = unique(folder / _page_name(soup, content, url))
    body = content.select_one(".post-content, .entry-content, .article-content, #article-content")
    if body and (body.get_text(strip=True) or body.select_one("img, video, audio, [data-config]")):
        heading = content.find("h1")
        if heading:
            title = _clean(heading.get_text(strip=True))
        content = body
    # Collect literal, directly embedded media references only. Never evaluate JS.
    embedded = []
    for tag in soup.select("script, [data-config], [data-video], [data-src]"):
        config = tag.get_text() if tag.name == "script" else tag.get("data-config", "")
        config = unescape(config.replace(r"\/", "/").replace(r"\u0026", "&"))
        if config:
            embedded.extend(_MEDIA_URL.findall(config) if tag.name == "script" else _config_media(config))
        if tag.name not in ("img", "source", "video", "audio"):
            src = tag.get("data-video") or tag.get("data-src") or ""
            if _kind(src) in ("hls", "dash", "video"):
                embedded.append(src)
    for tag in content.select("head, script, style, iframe, object, embed, svg, math, textarea, "
                              "button, canvas, title, input, select, link, meta, base"):
        tag.decompose()
    for node in content.find_all(string=True):
        if type(node) is not NavigableString:
            node.extract()
        else:
            node.replace_with(_clean(str(node)))
    has_text = any(node.strip() and not node.find_parent(["video", "audio", "a"])
                   for node in content.find_all(string=True))
    if not (content.get_text(strip=True) or content.find(["img", "video", "audio"]) or embedded):
        raise RuntimeError(text("页面没有可保存的正文或媒体，请确认页面可访问或使用已授权的渲染结果。",
                                "No text or media found. Check page access or use an authorized browser session."))

    results, saved, hashes = [], {}, {}
    deferred, nodes = [], []
    lazy = list(dict.fromkeys(_absolute(base, _image_source(img)) for img in content.select("img")
                              if any(key.endswith("-image-loader-url") for key in img.attrs)))
    rendered = None

    def load(target, kind, directory):
        nonlocal rendered
        if kind != "image" or target not in lazy:
            return fetch(target, kind, directory)
        if rendered is None:
            try:
                return fetch(target, kind, directory)
            except NotImage as error:
                from browser_session import public_images
                rendered = {}
                remaining = [u for u in lazy if u and saved.get(u, {}).get("status") != "ok"]
                rendered = public_images(url, remaining, directory)
                if target not in rendered:
                    raise error
        if target in rendered:
            return rendered[target]
        return fetch(target, kind, directory)

    def resolve(target, item, resume=None):
        kind = item["kind"]
        try:
            directory = folder / _DIRECTORIES[kind]
            if resume is None:
                directory.mkdir(exist_ok=True)
                file = load(target, kind, directory)
                if callable(file):
                    deferred.append((target, item, file))
                    return
            else:
                file = resume()
            if (file.is_symlink() or not file.resolve().is_relative_to(directory.resolve())
                    or not file.is_file() or not file.stat().st_size):
                raise ValueError
            if kind == "image":
                with file.open("rb") as stream:
                    digest = hashlib.file_digest(stream, "sha256").digest()
                original = hashes.setdefault(digest, file)
                if original != file:
                    file.unlink()
                    file = original
            item.update(status="ok", path=file.resolve().relative_to(folder.resolve()).as_posix(), error="")
        except RuntimeError as exc:
            item["error"] = translate(_clean(str(exc)))[:160] or text("资源下载失败", "Download failed.")
        except (OSError, HTTPException, ValueError):
            item["error"] = text("无法读取或保存资源", "Could not read or save this file.")

    def collect(tag, src, kind, label):
        target = _absolute(base, src)
        item = saved.get(target)
        if item is None:
            item = dict(kind=kind, status="failed", path="", error=text("资源地址无效", "Invalid resource URL."))
            results.append(item)
            if target:
                saved[target] = item
                resolve(target, item)
        nodes.append((tag, item, kind, label))

    def replacement(item, kind, label):
        if error := item["error"]:
            return soup.new_string(text(f"〔{label}未保存：{error}〕", f"({label} — not saved. {error})"))
        link = quote(item["path"])
        if kind == "image":
            return soup.new_tag("img", src=link, alt=label)
        anchor = soup.new_tag("a", href=link)
        anchor.string = label
        if kind == "attachment":
            return anchor
        player = soup.new_tag("audio" if kind == "audio" else "video", src=link, controls="")
        player.append(anchor)
        return player

    # Rewrite all source attributes before rendering. No original page markup is trusted.
    for tag in list(content.find_all(["video", "audio", "a", "img"])):
        if tag.parent is None or tag.find_parent(["video", "audio"]):
            continue
        if tag.name == "img":
            alt = _clean(tag.get("alt", "")) or text("图片", "Image")
            collect(tag, _image_source(tag), "image", alt)
        elif tag.name == "a":
            src = tag.get("href", "")
            kind = _kind(src, fallback="attachment" if tag.has_attr("download") else None)
            if (not kind or not src or tag.find(["img", "video", "audio"])
                    or (kind == "attachment" and _is_citation(tag))):
                tag.unwrap()
            else:
                collect(tag, src, kind, tag.get_text(strip=True) or text("打开文件", "Open file"))
        else:
            source = next((item for item in [tag, *tag.find_all("source")]
                           if item.get("data-src") or item.get("src")), None)
            if source:
                src = source.get("data-src") or source["src"]
                kind = _kind(src, source.get("type", ""), tag.name)
                label = text("打开音频", "Open audio") if tag.name == "audio" else text("打开视频", "Open video")
                collect(tag, src, kind, label)
            else:
                tag.decompose()

    for src in dict.fromkeys(embedded):
        if _absolute(base, src) not in saved:
            collect(None, src, _kind(src), text("打开媒体", "Open media"))

    # A verification prompt may block. Finish all public requests before
    # resuming those items, then render each reference in its original place.
    for target, item, resume in deferred:
        resolve(target, item, resume)
    if results and not has_text and all(item["status"] == "failed" for item in results):
        raise RuntimeError(text("页面没有可保存的正文，资源全部失败：",
                                "The page had no text and all downloads failed. ") + results[0]["error"])
    for tag, item, kind, label in nodes:
        node = replacement(item, kind, label)
        if tag is None:
            content.append(node)
        else:
            tag.replace_with(node)

    for tag in list(content.find_all(True)):
        if tag.name not in _TAGS:
            tag.unwrap()
        elif tag.name not in ("img", "a", "audio", "video"):
            safe_style = [part for part in tag.get("style", "").split(";") if re.fullmatch(
                r"\s*(?:text-align|font-weight|font-style|color|background-color|text-decoration)"
                r"\s*:\s*[-a-zA-Z0-9# .%]+", part)]
            tag.attrs = {"style": ";".join(safe_style)} if safe_style else {}
    if title and not content.find("h1"):
        heading = soup.new_tag("h1")
        heading.string = title
        content.insert(0, heading)
    body = content.decode_contents()
    page = f"""<!doctype html>
<html lang="{lang}"><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src 'self'; media-src 'self'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{escape(title or text("离线快照", "Offline snapshot"))}</title><style>{_STYLE}</style></head>
<body><main>{body}</main></body></html>"""
    # Markdown players are links. Avoid wrapping a fallback link in a second link.
    for player in content.select("video, audio"):
        player.unwrap()
    for img in content.select("img"):
        img["alt"] = re.sub(r"[][<>\\]", "", img.get("alt", ""))
    markdown = markdownify(content.decode_contents(), heading_style="ATX", escape_misc=True)
    (folder / "article.md").write_text(markdown, encoding="utf-8")
    page_path.write_text(page, encoding="utf-8")
    return [dict(kind="page", path=page_path.name, status="ok", error=""),
            dict(kind="text", path="article.md", status="ok", error=""), *results]
