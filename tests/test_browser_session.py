import base64
import io
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.request import Request

from bs4 import BeautifulSoup

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import browser_session as browser
import network


URL = "https://example.org/article"
CHECK = "<title>Just a moment...</title>"
CAPTCHA = CHECK + '<input type="checkbox">'
ARTICLE = "<title>Article</title><article>Verified text</article>"
ACCOUNT = ARTICLE + '<a href="/logout">Log out</a>'


class BrowserTests(unittest.TestCase):
    def test_public_image_renderer_uses_anonymous_shell_and_validates_bytes(self):
        source = URL + "/photo.jpeg"
        with tempfile.TemporaryDirectory() as d, patch.dict(os.environ), \
                patch("playwright.sync_api.sync_playwright") as factory:
            launch = factory.return_value.__enter__.return_value.chromium.launch
            context = launch.return_value.new_context
            page = context.return_value.new_page.return_value
            page.url = URL
            page.content.return_value = ARTICLE
            images = page.locator.return_value
            images.evaluate_all.return_value = [
                ["z-image-loader-url", source, source],
                ["x-image-loader-url", "/ad.jpeg", URL + "/ad.jpeg"]]
            image = images.first
            data = b"\xff\xd8\xff" + b"rendered"
            image.evaluate.side_effect = [None, "data:image/jpeg;base64," + base64.b64encode(data).decode()]
            files = browser.public_images(URL, [source], Path(d))
            self.assertEqual(set(files), {source})
            self.assertEqual(files[source].name, "photo.jpeg")
            self.assertEqual(files[source].read_bytes(), data)
            self.assertTrue(launch.call_args.kwargs["headless"])
            self.assertNotIn("channel", launch.call_args.kwargs)
            context.return_value.cookies.assert_not_called()
            self.assertNotIn("storage_state", context.call_args.kwargs)
            image.evaluate.side_effect = [None, "data:image/jpeg;base64,PGh0bWw+"]
            self.assertFalse(browser.public_images(URL, [source], Path(d)))
            page.content.return_value = CHECK
            self.assertFalse(browser.public_images(URL, [source], Path(d)))
            self.assertEqual(len(list(Path(d).iterdir())), 1)

    def setUp(self):
        check = patch.object(browser, "validate", lambda url: network.validate(url, resolve=False))
        check.start()
        self.addCleanup(check.stop)
        self.page = Mock(url=URL)
        self.page.is_closed.return_value = False
        self.page.locator.side_effect = self.locator
        self.page.content.return_value = ARTICLE
        self.page.title.return_value = "Article"
        self.session = browser.BrowserSession(True)
        self.session._page = self.page
        self.session._status = 200
        self.session._open = Mock()

    def locator(self, selector):
        node = BeautifulSoup(self.page.content.return_value, "html.parser").select_one(selector)
        loc = Mock()
        loc.first.is_visible.return_value = bool(node)
        loc.inner_text.return_value = node.get_text() if node else ""
        return loc

    def test_disabled_never_opens_or_reads_profile(self):
        self.session.enabled = False
        with self.session as s:
            s.prepare(URL)
            self.assertIsNone(s.cookies_for(URL))
            self.assertIsNone(s.render(URL))
            with self.assertRaisesRegex(RuntimeError, "--browser"):
                s.recover(URL, "需要登录")
        self.session._open.assert_not_called()
        self.assertEqual(self.page.mock_calls, [])

    def test_authorization_alone_does_not_start_chrome(self):
        with browser.BrowserSession(True) as s, patch("playwright.sync_api.sync_playwright") as factory:
            s.prepare(URL)
            s.prepare("https://other.test/")
            self.assertEqual(s.site, network.origin(URL))
            self.assertIsNone(s.cookies_for(URL))
            self.assertIsNone(s.render(URL))
            self.assertIsNone(s.take_download(URL))
            with self.assertRaisesRegex(RuntimeError, "--browser"):
                s.recover("https://other.test/", "需要登录")
            factory.assert_not_called()

    def test_temporary_browser_cleanup_after_error(self):
        with patch("playwright.sync_api.sync_playwright") as factory:
            driver = factory.return_value.start.return_value
            chrome = driver.chromium.launch.return_value
            context = chrome.new_context.return_value
            context.new_page.return_value = self.page
            with self.assertRaises(KeyboardInterrupt), browser.BrowserSession(True) as s:
                s.prepare(URL)
                factory.assert_not_called()
                self.page.goto.side_effect = lambda *a, **kw: setattr(s, "_status", 200)
                self.assertTrue(s.recover(URL, "需要浏览器验证"))
                raise KeyboardInterrupt
            driver.chromium.launch.assert_called_once_with(channel="chrome", headless=True)
            chrome.new_context.assert_called_once_with(accept_downloads=True, service_workers="block")
            self.page.goto.assert_called_once_with(URL, wait_until="domcontentloaded", timeout=25000)
            chrome.close.assert_called_once()
            driver.stop.assert_called_once()
            self.assertIsNone(s.site)

    def test_confirmed_login_limits_cookie_scope_and_lifetime(self):
        self.page.context.cookies.return_value = [
            dict(name=name, value="MARKER", secure=True, expires=expires, path="/")
            for name, expires in (("sessionid", -1), ("cf_clearance", -1), ("unknown", -1), ("sid", 1))
        ]
        with self.session as s:
            s.prepare(URL)
            self.assertIsNone(s.cookies_for(URL))
            self.page.context.cookies.assert_not_called()
            self.page.content.return_value = ACCOUNT
            s.recover(URL, "需要登录")
            jar = s.cookies_for(URL + "/img")
            self.assertEqual([c.name for c in jar], ["sessionid"])
            for target in ("https://cdn.example.org", "https://example.org:444", "http://example.org"):
                self.assertIsNone(s.cookies_for(target))
                req = Request(target)
                jar.add_cookie_header(req)
                self.assertFalse(req.has_header("Cookie"))
                with self.assertRaises(RuntimeError):
                    s.recover(target, "需要登录")
            self.page.content.return_value = ARTICLE
            self.assertIsNone(s.cookies_for(URL))
        self.assertIsNone(s.cookies_for(URL))

    def test_silent_check_and_repeated_challenge(self):
        self.page.content.return_value = CHECK
        self.page.wait_for_timeout.side_effect = lambda _: setattr(self.page.content, "return_value", ARTICLE)
        with self.session as s, patch("sys.stderr", new_callable=io.StringIO) as stderr:
            s.prepare(URL)
            self.assertIsNone(s.render(URL))
            self.assertTrue(s.recover(URL, "需要浏览器验证"))
            self.assertIn("Verified text", s.render(URL))
            with self.assertRaisesRegex(RuntimeError, "再次"):
                s.recover(URL, "需要浏览器验证")
            self.assertEqual(stderr.getvalue(), "")
            self.page.bring_to_front.assert_not_called()
            s._open.assert_not_called()

    def test_silent_attachment_taken_once_even_if_navigation_aborts(self):
        with (patch("playwright.sync_api.sync_playwright") as factory,
              patch("sys.stderr", new_callable=io.StringIO) as stderr,
              tempfile.TemporaryDirectory() as tmp, browser.BrowserSession(True) as s):
            path = Path(tmp) / "browser-file"
            path.write_bytes(b"file")
            download = Mock(url=URL, suggested_filename="原始标题.mp4")
            download.path.return_value = path
            chrome = factory.return_value.start.return_value.chromium.launch.return_value
            chrome.new_context.return_value.new_page.return_value = self.page
            self.page.goto.side_effect = RuntimeError("Page.goto: Download is starting")
            self.page.wait_for_event.side_effect = lambda *a, **kw: s._capture(download)
            s.prepare(URL)
            self.assertTrue(s.recover(URL, "需要浏览器验证"))
            self.page.on.assert_any_call("download", s._capture)
            self.page.goto.assert_called_once()
            self.page.bring_to_front.assert_not_called()
            self.assertEqual(stderr.getvalue(), "")
            self.assertIsNone(s.take_download(URL + "/other"))
            self.assertEqual(s.take_download(URL), (path, "原始标题.mp4"))
            self.assertIsNone(s.take_download(URL))
            download.path.assert_called_once()
        self.assertIsNone(s.take_download(URL))

    def test_unsolicited_and_failed_downloads_are_not_returned(self):
        with self.session as s:
            s.prepare(URL)
            s.recover(URL, "需要浏览器验证")
            for other in ("https://other.test/article", URL + "/other", URL + "?extra"):
                download = Mock(url=other)
                s._capture(download)
                download.cancel.assert_called_once()
                download.path.assert_not_called()
                self.assertIsNone(s.take_download(URL))
            failed = Mock(url=URL)
            failed.path.side_effect = RuntimeError("MARKER")
            s._capture(failed)
            with self.assertRaisesRegex(RuntimeError, "未完成") as error:
                s.take_download(URL)
            self.assertNotIn("MARKER", str(error.exception))
            self.assertIsNone(s.take_download(URL))

    @patch.dict(os.environ, DOWNLOAD_ANYTHING_LANG="zh")
    def test_shared_manual_verification_rechecks_each_resource(self):
        with self.session as s, patch("sys.stderr", new_callable=io.StringIO) as stderr:
            s.prepare(URL)
            for suffix in ("/a", "/b", "/c"):
                self.page.url = URL + suffix
                self.page.content.return_value = CAPTCHA
                self.page.wait_for_timeout.side_effect = lambda _: setattr(self.page.content, "return_value", ARTICLE)
                self.assertTrue(s.recover(self.page.url, "需要浏览器验证"))
            self.assertEqual(stderr.getvalue().count("请在原站"), 1)
            self.page.bring_to_front.assert_called_once()
            self.assertEqual(self.page.wait_for_timeout.call_count, 3)

    @patch.dict(os.environ, DOWNLOAD_ANYTHING_LANG="en")
    def test_english_manual_verification(self):
        with self.session as s, patch("sys.stderr", new_callable=io.StringIO) as stderr:
            s.prepare(URL)
            self.page.content.return_value = CAPTCHA
            self.page.wait_for_timeout.side_effect = lambda _: setattr(self.page.content, "return_value", ARTICLE)
            self.assertTrue(s.recover(URL, "需要浏览器验证"))
            self.assertIn("resume automatically", stderr.getvalue())
            self.page.bring_to_front.assert_called_once()

    def test_login_must_return_to_target_with_account_evidence(self):
        self.page.content.return_value = '<input type="password">'
        steps = iter([(URL, ARTICLE), (URL + "/profile", ACCOUNT), (URL, ACCOUNT)])

        def advance(_):
            self.page.url, self.page.content.return_value = next(steps)

        self.page.wait_for_timeout.side_effect = advance
        with self.session as s, patch("sys.stderr", new_callable=io.StringIO):
            s.prepare(URL)
            self.assertTrue(s.recover(URL, "需要登录"))
            s._open.assert_called_with(URL, visible=True)
            self.assertEqual(self.page.wait_for_timeout.call_count, 3)

    def test_reject_denial_timeout_cancellation_and_unsafe_errors(self):
        with self.session as s:
            s.prepare(URL)
            self.page.content.return_value = CHECK
            with patch.object(browser.time, "monotonic", side_effect=[0, 121]):
                with self.assertRaisesRegex(RuntimeError, "超时"):
                    s.recover(URL, "需要浏览器验证")
            self.page.content.return_value = ARTICLE
            s._status = 403
            self.assertIsNone(s.render(URL))
            with self.assertRaisesRegex(RuntimeError, "拒绝"):
                s.recover(URL + "/denied", "需要浏览器验证")
            self.page.is_closed.return_value = True
            with self.assertRaisesRegex(RuntimeError, "已关闭"):
                s.recover(URL + "/cancel", "需要登录")
            self.page.is_closed.return_value = False
            s._open.side_effect = RuntimeError("MARKER-leaked-signed-URL")
            with self.assertRaises(RuntimeError) as error:
                s.recover(URL + "/error", "需要登录")
            self.assertNotIn("MARKER", str(error.exception))
            self.page.bring_to_front.assert_not_called()

    def test_render_only_safe_content_from_open_target(self):
        self.page.content.return_value = ARTICLE + """
            <form><input value="MARKER"></form><iframe src="MARKER"></iframe>
            <script>MARKER</script><img src="/media" onerror="MARKER">
            <span hidden>MARKER</span>"""
        with self.session as s:
            s.prepare(URL)
            rendered = s.render(URL)
            self.assertNotIn("MARKER", rendered)
            self.assertIn("/media", rendered)
            self.assertIsNone(s.render(URL + "/other"))
            self.page.content.return_value = '<input type="password">'
            self.assertIsNone(s.render(URL))
            self.page.url = "https://thirdparty.test/"
            self.assertIsNone(s.render(URL))
            s._open.assert_not_called()

    def test_browser_blocks_unsafe_navigation_and_credentials(self):
        with self.session as s:
            s.prepare(URL)
            for target, navigation, headers in (
                ("http://127.0.0.1", False, {}),
                ("https://other.test", True, {}),
                ("https://other.test", False, {"cookie": "MARKER"}),
                ("https://other.test", False, {"authorization": "MARKER"}),
            ):
                route = Mock()
                route.request.url = target
                route.request.frame = self.page.main_frame
                route.request.is_navigation_request.return_value = navigation
                route.request.all_headers.return_value = headers
                s._route(route)
                route.abort.assert_called_once()
                route.continue_.assert_not_called()
