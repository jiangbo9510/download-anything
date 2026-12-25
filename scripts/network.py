"""HTTP(S) only. Never send browser credentials to a redirect target."""
import ipaddress
import mimetypes
import ntpath
import os
import re
import socket
import ssl
from email.message import Message
from email.utils import collapse_rfc2231_value
from functools import lru_cache
from http.client import HTTPException
from pathlib import Path, PureWindowsPath
from urllib.error import HTTPError
from urllib.parse import unquote, urlsplit, urlunsplit
from urllib.request import (HTTPCookieProcessor, HTTPRedirectHandler, ProxyHandler,
                            Request, build_opener)
from urllib.response import addinfourl

from messages import text as message

CHUNK = 128 * 1024
MAX_PAGE = 12 * 1024 * 1024
FAKE_IP = ipaddress.ip_network("198.18.0.0/15")


class NotImage(RuntimeError):
    """An image loader returned data that is not a standalone image."""


@lru_cache(maxsize=1)
def synthetic_dns():
    # Some local proxies synthesize addresses even for the reserved .invalid TLD.
    setting = os.getenv("DOWNLOAD_ANYTHING_FAKE_DNS")
    if setting is not None:
        return setting == "1"
    try:
        answer = socket.getaddrinfo("download-anything.invalid", 443, type=socket.SOCK_STREAM)
        return bool(answer) and all(ipaddress.ip_address(a[4][0]) in FAKE_IP for a in answer)
    except OSError:
        return False


def public(address, *, resolved=False):
    ip = ipaddress.ip_address(address.split("%")[0])
    if ip.version == 6 and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    # Some local DNS proxies return benchmark IPs only for domain names.
    if resolved and ip in FAKE_IP and synthetic_dns():
        return True
    return ip.is_global and not ip.is_multicast and not ip.is_reserved


def guard_connections(event, args):
    if event == "socket.connect":
        sock, address = args
        if sock.family in (socket.AF_INET, socket.AF_INET6) and not public(address[0], resolved=True):
            raise PermissionError("禁止访问非公网地址")


def validate(url, *, resolve=True):
    try:
        p = urlsplit(url)
        host = p.hostname
        port = p.port
        if (not host or p.scheme not in ("https", "http") or p.username is not None
                or "\\" in p.netloc or "%" in host or port == 0
                or re.search(r"[\x00-\x20\x7f]", url)):
            raise ValueError
    except ValueError:
        raise RuntimeError("请输入一个有效的 HTTP(S) 链接，不得包含账号密码") from None
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        literal = None
    if host.lower().rstrip(".").endswith((".local", ".localhost")) or host.rstrip(".") == "localhost":
        raise RuntimeError("禁止访问本地地址")
    if literal and not public(host):
        raise RuntimeError("禁止访问非公网地址")
    if resolve and not literal:
        try:
            addresses = socket.getaddrinfo(host, port or 443, type=socket.SOCK_STREAM)
        except OSError:
            raise RuntimeError("域名解析失败，请检查网络") from None
        if not addresses or not all(public(a[4][0], resolved=True) for a in addresses):
            raise RuntimeError("域名解析到非公网地址")
    return p


def origin(url):
    p = urlsplit(url)
    return p.scheme, p.hostname, p.port or (443 if p.scheme == "https" else 80)


def safe_url(url):
    p = urlsplit(url)
    return urlunsplit((p.scheme, p.netloc, "/", "", ""))


def redact(text):
    # Preserve prose and code, but never copy signed URLs or echoed secrets.
    text = re.sub(r'(?i)(?:https?:)?//[^\s<>"\']+\?[^\s<>"\']*', message('[链接已脱敏]', '[URL redacted]'), text)
    return re.sub(r'(?i)\b(?:cookie|authorization|token|access_token|signature|sig|api_key)'
                  r'\s*[:=]\s*[^\n]+', message('[已脱敏]', '[redacted]'), text)


class Redirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        validate(newurl)
        if newurl.startswith("http:") and req.type == "https":
            raise RuntimeError("拒绝从 HTTPS 跳转到不安全的 HTTP")
        request = super().redirect_request(req, fp, code, msg, headers, newurl)
        if request and origin(req.full_url) != origin(newurl):
            for name in ("Cookie", "Authorization", "Referer", "Range", "If-range"):
                request.remove_header(name)
        return request


class ScopedCookies(HTTPCookieProcessor):
    def __init__(self, jar, site):
        super().__init__(jar)
        self.site = site

    def http_request(self, request):
        if origin(request.full_url) == self.site:
            return super().http_request(request)
        return request

    def http_response(self, request, response):
        if origin(request.full_url) == self.site:
            return super().http_response(request, response)
        return response
    https_request = http_request
    https_response = http_response


def _open(opener, req):
    try:
        return opener.open(req, timeout=25)
    except OSError as exc:
        # Retry only a broken connection before the response, never an HTTP rejection.
        if not isinstance(getattr(exc, "reason", exc), (ConnectionError, TimeoutError, ssl.SSLEOFError)):
            raise
        return opener.open(req, timeout=25)


def request(url, *, referrer=None, cookies=None, headers=None):
    validate(url)
    from urllib.parse import quote
    req = Request(quote(url, safe="%:/?#[]@!$&'()*+,;=-._~"), headers={
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
                      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
        "Accept-Encoding": "identity", **(headers or {})})
    if referrer and origin(url) == origin(referrer):
        req.add_unredirected_header("Referer", safe_url(referrer))
    handlers = [ProxyHandler({}), Redirect()]
    if cookies is not None:
        handlers.append(ScopedCookies(cookies, origin(url)))
    try:
        return _open(build_opener(*handlers), req)
    except HTTPError as exc:
        with exc:
            if exc.code in (403, 503) and (exc.headers.get("cf-mitigated") == "challenge"
                      or is_challenge(exc.read(16384).decode("utf-8", "ignore"))):
                raise RuntimeError("需要浏览器验证") from None
        reason = {401: "需要登录", 403: "拒绝访问", 404: "资源不存在", 429: "站点限流"}.get(exc.code, "请求失败")
        raise RuntimeError(f"HTTP {exc.code} {reason}") from None
    except (OSError, HTTPException, ValueError):
        raise RuntimeError("请求失败，请检查网络和站点地址") from None


def attachment(path, url, suggested):
    """Use the same response checks for a completed browser download."""
    headers = Message()
    headers["Content-Length"] = str(path.stat().st_size)
    headers["Content-Type"] = mimetypes.guess_type(suggested or urlsplit(url).path)[0] or "application/octet-stream"
    if suggested:
        headers.add_header("Content-Disposition", "attachment", filename=suggested)
    return addinfourl(path.open("rb"), headers, url, 200)


def is_challenge(html):
    return bool(re.search(r"(?i)<title[^>]*>\s*(?:just a moment|attention required|security check|"
                          r"请进行安全验证|请完成验证)|(?:id=['\"]challenge-form|cf-chl-widget-)", html))


def classify(mime, data):
    b = data.lstrip(b"\xef\xbb\xbf\r\n \t")
    if re.match(rb"(?is)^(?:<!--.*?-->\s*)*<(?:!doctype\s+html|html|head|body|title|script|article|meta|form|input|main|div)\b", b):
        return "html"
    if re.match(rb'(?is)^(?:(?:40[134]|429|50[0234])\s+)?(?:access denied|forbidden|not found|unauthorized|bad gateway|service unavailable)\s*[.!]?\s*$', b):
        raise RuntimeError("目标站点返回错误信息")
    if re.match(rb'(?is)^\{\s*"(?:error|errors|error_description)"\s*:', b):
        raise RuntimeError("目标站点返回错误信息")
    if b.startswith(b"#EXTM3U") or "mpegurl" in mime:
        return "hls"
    if b"<MPD" in b[:1024] or mime == "application/dash+xml":
        return "dash"
    if mime in ("text/html", "application/xhtml+xml"):
        return "html"
    return "file"


def read_html(response, head):
    body = head + response.read(MAX_PAGE + 1 - len(head))
    if len(body) > MAX_PAGE:
        raise RuntimeError("网页超过 12 MiB，未保存不完整的快照")
    charset = response.headers.get_content_charset()
    if not charset:
        match = re.search(rb"charset\s*=\s*['\"]?([a-zA-Z0-9_-]+)", body[:4096], re.I)
        charset = match[1].decode() if match else "utf-8"
    try:
        html = body.decode(charset, "replace")
    except LookupError:
        html = body.decode("utf-8", "replace")
    if is_challenge(html):
        raise RuntimeError("需要浏览器验证")
    if re.search(r"(?i)<input\b[^>]*type\s*=\s*['\"]?password\b|<title[^>]*>\s*(?:login|log in|sign in|登录)", html):
        raise RuntimeError("需要登录")
    if re.search(r"(?i)<title[^>]*>\s*(?:403|404|access denied|not found|forbidden|error 5\d\d)\b", html):
        raise RuntimeError("目标站点返回错误页")
    return html


def url_name(url):
    return unquote(urlsplit(url).path.rstrip("/").rsplit("/", 1)[-1])


def filename(text, fallback="download", *, encoded=True):
    decoded = unquote(text)
    if ("//" in decoded and "?" in decoded) or re.search(
            r"(?i)(?:token|sig(?:nature)?|authorization|cookie|api[_-]?key|credential)\s*[:=]", decoded):
        return fallback
    # Keep long, human-readable slugs while rejecting opaque keys in paths.
    for part in re.findall(r"[a-zA-Z0-9_-]{40,}", decoded):
        if not re.fullmatch(r"(?:[A-Z]?[a-z]+[-_]){3,}(?:[A-Z]?[a-z]+|\d{1,4})", part):
            return fallback
    name = re.sub(r'[\x00-\x1f\x7f\u202a-\u202e/\\:*?"<>|]', "_", decoded if encoded else text).strip(" .")
    if not name:
        return fallback
    if len(name.encode()) > 170:
        suffix = Path(name).suffix
        if len(suffix.encode()) > 16:
            suffix = ""
        name = name.encode()[:170 - len(suffix.encode())].decode("utf-8", "ignore").rstrip(" .") + suffix
    # Keep saved files portable. Python 3.11 and 3.12 use the pathlib API.
    reserved = ntpath.isreserved(name) if hasattr(ntpath, "isreserved") else PureWindowsPath(name).is_reserved()
    return "_" + name if reserved else name


def resource_name(*candidates, ext, fallback):
    """Keep matching suffixes and dotted names, e.g. 'Beach.v2.JPEG'."""
    for candidate in candidates:
        if isinstance(candidate, str) and (name := filename(candidate, "", encoded=False)):
            break
    else:
        name = fallback
    suffix = Path(name).suffix.lower()
    if ext == ".html":
        name = re.sub(r"(?i)\.html?$", "", name)
    elif suffix:
        mime = mimetypes.guess_type("file" + suffix)[0]
        if (suffix == ext.lower() or (mime and mime == mimetypes.guess_type("file" + ext)[0])
                or (ext == ".mp4" and suffix in (".m4v", ".mov"))):
            return name
        if suffix in (".html", ".htm", ".php", ".aspx", ".js", ".sh", ".command", ".m3u8", ".mpd"):
            name = Path(name).stem
        elif ext == ".bin":
            return name
        elif mime and mime.startswith(("image/", "video/", "audio/")):
            name = Path(name).stem
    return filename(name + ext, fallback + ext, encoded=False)


def _suggested_name(headers):
    # Prefer a UTF-8 filename* when the server also supplies an ASCII fallback.
    for key, value in headers.get_params(header="Content-Disposition", failobj=[]):
        if key == "filename" and isinstance(value, tuple):
            return collapse_rfc2231_value(value)
    return headers.get_filename() or ""


def file_type(data, mime):
    if data[4:8] == b"ftyp":
        if data[8:12] in (b"avif", b"avis"):
            return ".avif"
        return ".m4a" if mime.startswith("audio/") else ".mp4"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    for magic, ext in ((b"\xff\xd8\xff", ".jpg"), (b"\x89PNG\r\n\x1a\n", ".png"),
                       (b"GIF8", ".gif"), (b"%PDF-", ".pdf"), (b"\x1aE\xdf\xa3", ".webm")):
        if data.startswith(magic):
            return ext
    return mimetypes.guess_extension(mime) or ".bin"


def _transfer(response, head, stream):
    expected = response.headers.get("Content-Length")
    start = stream.tell()
    stream.write(head)
    while chunk := response.read(CHUNK):
        stream.write(chunk)
    if not stream.tell() or (expected and stream.tell() - start != int(expected)):
        raise HTTPException("incomplete response")


def _resume(first, stream, reopen, mime, ext):
    size = first.headers.get("Content-Length", "")
    tag = first.headers.get("ETag", "")
    pos = stream.tell()
    headers = {}
    if (first.headers.get("Accept-Ranges", "").lower() == "bytes" and size.isdigit()
            and 0 < pos < int(size) and re.fullmatch(r'"[^"\r\n]+"', tag)):
        headers = {"Range": f"bytes={pos}-", "If-Range": tag}
    with reopen(headers) as new:
        if new.status == 206:
            if (not headers or new.url != first.url or new.headers.get("ETag") != tag
                    or new.headers.get("Content-Range") != f"bytes {pos}-{int(size)-1}/{size}"):
                raise HTTPException("invalid range")
            _transfer(new, b"", stream)
            if stream.tell() != int(size):
                raise HTTPException("incomplete range")
        elif new.status == 200:
            data = new.read(8192)
            actual = new.headers.get_content_type()
            if classify(actual, data) == "html":
                read_html(new, data)
                raise RuntimeError("重试返回网页，未保存为文件")
            if classify(actual, data) != "file" or (actual != mime and file_type(data, actual) != ext):
                raise RuntimeError("重试返回的文件类型已改变")
            stream.seek(0)
            stream.truncate()
            _transfer(new, data, stream)
        else:
            raise HTTPException("invalid response")


def save(response, head, directory, kind="file", *, retry=None, original_url=""):
    mime = response.headers.get_content_type()
    ext = file_type(head, mime)
    if kind == "image" and mime.endswith("/octet-stream") and ext == ".bin":
        raise NotImage("响应不是可直接保存的图片")
    if (mime in {"video/mp4", "video/webm", "image/jpeg", "image/png", "image/webp", "image/gif"}
            and file_type(head, "") == ".bin"):
        raise RuntimeError("文件头与媒体类型不符，未保存")
    if kind in {"image", "video", "audio"} and not (
            (mimetypes.guess_type("file" + ext)[0] or "").startswith(kind + "/")):
        raise RuntimeError(message(f"文件类型不匹配，期望 {kind}", f"Unexpected file type. Expected {kind}."))
    suggested = _suggested_name(response.headers)
    if "/" in suggested or "\\" in suggested:
        suggested = ""  # A server-supplied path or URL is not a filename.
    name = resource_name(suggested, url_name(response.url), url_name(original_url), ext=ext, fallback=kind)
    target = unique(directory / name)
    if getattr(response, "status", 200) == 206:
        raise RuntimeError("意外的分段响应，未保存残缺文件")
    try:
        with target.open("xb") as f:
            try:
                _transfer(response, head, f)
            except (ConnectionError, TimeoutError, HTTPException):
                if not retry:
                    raise
                retry(lambda reopen: _resume(response, f, reopen, mime, ext))
    except FileExistsError:
        raise RuntimeError("目标文件已存在") from None
    except RuntimeError:
        target.unlink(missing_ok=True)
        raise
    except (OSError, HTTPException, ValueError):
        target.unlink(missing_ok=True)
        raise RuntimeError("传输中断或文件不完整，请重试") from None
    return target


def unique(path):
    candidate = path
    i = 1
    while candidate.exists() or candidate.is_symlink():
        candidate = path.with_name(f"{path.stem}-{i}{path.suffix}")
        i += 1
    return candidate
