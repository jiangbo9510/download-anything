"""Optional, task-local browser. Never open or import a personal profile."""

import base64
import json
import os
import re
import sys
import time
from contextlib import suppress
from http.cookiejar import Cookie, CookieJar, DefaultCookiePolicy
from pathlib import Path
from urllib.parse import urldefrag

from messages import text
from network import MAX_PAGE, file_type, is_challenge, origin, resource_name, unique, url_name, validate


def public_images(url, sources, directory):
    """Recover only visible, page-generated images in an anonymous headless shell."""
    from playwright.sync_api import sync_playwright

    os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(Path(sys.prefix) / "renderer"))
    files = {}
    try:
        with sync_playwright() as driver, BrowserSession(True) as scope:
            scope.prepare(url)
            scope._browser = driver.chromium.launch(headless=True, chromium_sandbox=True,
                                                     args=["--no-proxy-server"])
            context = scope._browser.new_context(accept_downloads=False, service_workers="block")
            context.route_web_socket("**/*", lambda ws: ws.close())
            scope._page = page = context.new_page()

            def restrict(route):
                request = route.request
                if (request.method != "GET" or request.resource_type in {"media", "font", "ping"}
                        or re.search(r"(?i)\.(m3u8|mpd|mp4)(?:[?#]|$)", request.url)):
                    return route.abort()
                if (request.url not in sources and (request.resource_type == "image"
                        or re.search(r"(?i)\.(gif|jpe?g|png|webp)(?:[?#]|$)", request.url))):
                    return route.abort()
                return scope._route(route)

            context.route("**/*", restrict)
            response = page.goto(url, wait_until="domcontentloaded", timeout=45000)
            if not response or not response.ok or origin(page.url) != scope.site or is_challenge(page.content()):
                return files
            attributes = page.locator("img").evaluate_all("""imgs => imgs.flatMap(img =>
                [...img.attributes].filter(a => a.name.endsWith('-image-loader-url'))
                    .map(a => [a.name, a.value, new URL(a.value, document.baseURI).href]))""")
            images = {}
            for name, value, target in attributes:
                if target not in sources or not re.fullmatch(r"[a-z0-9-]+", name):
                    continue
                # Lazy loading inserts other images while scrolling. Never match by position.
                image = page.locator(f"img[{name}={json.dumps(value)}]").first
                with suppress(Exception):
                    image.evaluate("img => img.scrollIntoView({block:'center'})", timeout=3000)
                    page.wait_for_timeout(200)
                    images[target] = image
            deadline = time.monotonic() + 35
            while images and time.monotonic() < deadline:
                for target, image in list(images.items()):
                    try:
                        value = image.evaluate("""async img => {
                            const src = img.currentSrc || img.src;
                            if (!img.complete || !img.naturalWidth || !img.getClientRects().length) return '';
                            if (src.startsWith('data:image/') && src.length < 16777300) return src;
                            if (!src.startsWith('blob:' + location.origin + '/')) return '';
                            let blob;
                            try {
                                blob = await (await fetch(src)).blob();
                            } catch {
                                // A page may release its temporary URL immediately after decoding.
                                if (img.naturalWidth * img.naturalHeight > 16000000) return '';
                                const canvas = document.createElement('canvas');
                                canvas.width = img.naturalWidth;
                                canvas.height = img.naturalHeight;
                                canvas.getContext('2d').drawImage(img, 0, 0);
                                const png = canvas.toDataURL('image/png');
                                return png.length < 16777300 ? png : '';
                            }
                            if (blob.size > 12582912) return '';
                            return new Promise(resolve => {
                                const reader = new FileReader();
                                reader.onload = () => resolve(reader.result);
                                reader.onerror = () => resolve('');
                                reader.readAsDataURL(blob);
                            });
                        }""", timeout=1500)
                        if not value:
                            continue
                        del images[target]
                        data = base64.b64decode(value.partition(";base64,")[2], validate=True)
                        ext = file_type(data, "")
                        if ext not in {".jpg", ".png", ".gif", ".webp", ".avif"} or len(data) > MAX_PAGE:
                            continue
                        name = resource_name(url_name(target), ext=ext, fallback=f"image-{sources.index(target)+1:03d}")
                        path = unique(directory / name)
                        path.write_bytes(data)
                        files[target] = path
                    except Exception:
                        continue
                if images:
                    page.wait_for_timeout(350)
    except Exception:
        if not files:
            raise RuntimeError("独立图片渲染器不可用，请检查安装和页面访问条件") from None
    return files


class _Stopped(RuntimeError):
    """A fixed, user-facing message, never a raw browser error."""


class _SameOrigin(DefaultCookiePolicy):
    def __init__(self, site):
        super().__init__()
        self.site = site

    def return_ok(self, cookie, request):
        return origin(request.full_url) == self.site and super().return_ok(cookie, request)

    def set_ok(self, cookie, request):
        return origin(request.full_url) == self.site and super().set_ok(cookie, request)


class BrowserSession:
    def __init__(self, enabled):
        self.enabled = enabled
        self.site = self._driver = self._browser = self._page = None
        self._visible = self._logged_in = self._prompted = False
        self._target = self._download = None
        self._attempted = set()
        self._status = 0

    def __enter__(self):
        return self

    def __exit__(self, *_):
        with suppress(Exception):
            if self._browser:
                self._browser.close()
        with suppress(Exception):
            if self._driver:
                self._driver.stop()
        self._driver = self._browser = self._page = self.site = None
        self._visible = self._logged_in = self._prompted = False
        self._target = self._download = None
        self._attempted.clear()

    def _route(self, route):
        request = route.request
        try:
            validate(request.url)
            if origin(request.url) != self.site:
                if request.is_navigation_request() and request.frame == self._page.main_frame:
                    return route.abort()
                if {"authorization", "cookie"} & request.all_headers().keys():
                    return route.abort()
        except (RuntimeError, ValueError):
            return route.abort()
        route.continue_()

    def _response(self, response):
        if response.request.resource_type == "document" and response.frame == self._page.main_frame:
            self._status = response.status

    def _capture(self, download):
        if self._download is None and urldefrag(download.url).url == self._target:
            self._download = download
        else:
            with suppress(Exception):
                download.cancel()

    def take_download(self, url) -> tuple[Path, str] | None:
        """Consume the requested attachment once, before the browser context closes."""
        if self._download is None or urldefrag(url).url != self._target:
            return None
        download = self._download
        self._download = self._target = None
        try:
            path = download.path()  # Waits for completion and raises on failure.
            if path.is_file() and not path.is_symlink() and path.stat().st_size:
                return path, download.suggested_filename
        except Exception:
            pass
        raise RuntimeError("浏览器下载未完成，请手动重试")

    def _open(self, url, visible=False):
        if not self._driver:
            from playwright.sync_api import sync_playwright
            self._driver = sync_playwright().start()
        if not self._browser or (visible and not self._visible):
            if self._browser:
                self._browser.close()
            self._logged_in = False
            self._browser = self._driver.chromium.launch(channel="chrome", headless=not visible)
            self._visible = visible
            context = self._browser.new_context(accept_downloads=True, service_workers="block")
            context.route("**/*", self._route)
            context.route_web_socket("**/*", lambda ws: ws.close())
            self._page = context.new_page()
            self._page.on("response", self._response)
            self._page.on("download", self._capture)
        self._status = 0
        try:
            self._page.goto(url, wait_until="domcontentloaded", timeout=25000)
        except Exception as exc:
            # Chromium can abort navigation just before the download event arrives.
            if self._download is None:
                if not re.search(r"Download is starting|net::ERR_ABORTED", str(exc)):
                    raise
                self._page.wait_for_event("download", timeout=2000)
                if self._download is None:
                    raise

    def _state(self, url, need_login=False, html=None):
        self._logged_in = False
        page = self._page
        if not page or page.is_closed():
            return "closed"
        if origin(page.url) != self.site:
            return "denied"
        if html is None:
            html = page.content()
        if len(html.encode("utf-8")) > MAX_PAGE:
            return "denied"

        def visible(selector):
            return page.locator(selector).first.is_visible()

        if is_challenge(html):
            return "manual" if visible('input[type=checkbox], iframe[title*="captcha" i], '
                                       '[role=checkbox], [aria-label*="验证"]') else "waiting"
        title = page.title().strip()
        if visible('input[type=password]') or re.match(r'(?i)^(login|log in|sign in|登录)', title):
            return "manual"
        if self._status >= 400 or re.match(r'(?i)^(403|404|access denied|forbidden|not found|error 5\d\d)', title):
            return "denied"
        if urldefrag(page.url).url.rstrip("/") != urldefrag(url).url.rstrip("/"):
            return "waiting"
        if 200 <= self._status < 300 and (
            visible("article, main, video, audio, img") or page.locator("body").inner_text(timeout=1000).strip()
        ):
            self._logged_in = visible('a[href*="/logout"], form[action*="/logout"], [data-logged-in="true"]')
            if need_login and not self._logged_in:
                return "manual"
            return "ready"
        return "waiting"

    def prepare(self, url):
        if self.enabled and self.site is None:
            validate(url)
            self.site = origin(url)

    def cookies_for(self, url):
        if not self.enabled or not self._logged_in or origin(url) != self.site:
            return None
        try:
            if self._state(self._page.url, need_login=True) != "ready":
                return None
            jar = CookieJar(policy=_SameOrigin(self.site))
            for item in self._page.context.cookies([url]):
                # Only conventional login cookies. Leave verification and tracking data in Chrome.
                if not re.fullmatch(r"(?i)(?:__(?:Host|Secure)-)?(?:session(?:_?id)?|sid|jsessionid|"
                                    r"phpsessid|auth_token|connect\.sid)", item["name"]):
                    continue
                expires = item["expires"]
                if expires != -1 and expires <= time.time():
                    continue
                jar.set_cookie(Cookie(0, item["name"], item["value"], None, False,
                                      self.site[1], False, False, item["path"], True, item["secure"],
                                      None if expires == -1 else int(expires), True, None, None, {}))
            return jar if len(jar) else None
        except Exception:
            return None

    def recover(self, url, reason):
        if not self.enabled or self.site != origin(url):
            raise RuntimeError("需要原站验证，请在授权后使用 --browser 重试")
        if url in self._attempted:
            raise RuntimeError("再次遇到验证，请稍后手动重试")
        validate(url)
        self._attempted.add(url)
        self._target = urldefrag(url).url
        self._download = None
        try:
            if self._page and self._page.is_closed():
                raise _Stopped("浏览器不可用或已关闭，请安装 Chrome 和 Playwright 后重试")
            if not self._page or urldefrag(self._page.url).url != self._target:
                self._open(url)
            deadline = time.monotonic() + 120
            while time.monotonic() < deadline:
                if self._download is not None:
                    return True
                state = self._state(url, "登录" in str(reason))
                if state == "ready":
                    return True
                if state in ("denied", "closed"):
                    raise _Stopped("访问被拒绝或验证页已关闭，未完成项可手动重试")
                if state == "manual" and not self._prompted:
                    self._prompted = True
                    self._open(url, visible=True)
                    self._page.bring_to_front()
                    print(text("请在原站浏览器中完成登录或验证，完成后自动继续。",
                               "Finish signing in or verifying on the site. The download will resume automatically."),
                          file=sys.stderr)
                self._page.wait_for_timeout(500)
        except _Stopped:
            raise
        except Exception:
            raise RuntimeError("浏览器验证未完成，请在本机浏览器确认后重试") from None
        raise RuntimeError("等待原站验证超时，未完成项可手动重试")

    def render(self, url):
        if not self.enabled or self.site != origin(url):
            return None
        try:
            if not self._page or origin(self._page.url) != self.site:
                return None
            html = self._page.content()
            if self._state(url, html=html) != "ready":
                return None
            # Only hand the existing document to the snapshot sanitizer. No navigation.
            from bs4 import BeautifulSoup
            soup = BeautifulSoup(html, "html.parser")
            for element in soup.select("script, form, input, textarea, iframe, object, embed, meta, [hidden]"):
                element.decompose()
            for element in soup.find_all(True):
                for key in list(element.attrs):
                    if key.startswith("on") or key in ("value", "srcdoc", "nonce"):
                        del element[key]
            return str(soup)
        except Exception:
            return None
