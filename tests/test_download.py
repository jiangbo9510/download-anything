import io
import json
import os
import socket
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from email.message import Message
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import download
import media
import messages
import network as net
import snapshot

PAGE = "https://www.example.org/story"
YT = "https://www.youtube.com/watch?v=jNQXAC9IVRw"
VIDEO = b"\x00\x00\x00\x18ftypmp42" + b"x" * 16000
IMAGE = b"\x89PNG\r\n\x1a\n" + b"image"
PUBLIC = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]


def response(data, mime="text/html", url=PAGE, status=200, **headers):
    stream = io.BytesIO(data)
    stream.url, stream.status, stream.headers = url, status, Message()
    stream.headers["Content-Type"] = mime
    headers.setdefault("Content-Length", str(len(data)))
    for name, value in headers.items():
        stream.headers[name] = value
    return stream


def media_file(url, folder, engine, *args, **kwargs):
    path = folder / "clip.mp4"
    path.write_bytes(VIDEO)
    return [path]


class DownloadTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, DOWNLOAD_ANYTHING_LANG="zh"))
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.out = Path(tmp.name).resolve()
        self.tools = Mock()
        self.tools.cache = self.out / ".cache" / "versions"
        self.tools.local.return_value = {"availability": "available"}
        self.dns = self.enterContext(patch("socket.getaddrinfo", return_value=PUBLIC))
        self.fetch = self.enterContext(patch.object(net, "request", side_effect=AssertionError("network")))
        self.detect = self.enterContext(patch.object(media, "detect", return_value=(False, False)))
        self.media = self.enterContext(patch.object(media, "download", side_effect=media_file))
        self.login = self.enterContext(patch.object(media, "browser_session", return_value=(PAGE, None, "unsupported")))
        self.snap = self.enterContext(patch.object(snapshot, "snapshot", wraps=snapshot.snapshot))

    def get(self, url=PAGE, session=None):
        return download.Download(self.tools, session).run(url, self.out)

    def test_invalid_input_and_private_destinations(self):
        for args in ([], [PAGE, PAGE], ["ftp://example.org"], ["file:///etc/passwd"],
                     ["https://a:b@example.org/"], [PAGE, "--doctor"], [PAGE, "--refresh"],
                     ["http://localhost"], ["http://0.0.0.0"], ["https://[::1]/"],
                     ["http://[::ffff:127.0.0.1]"], ["http://169.254.169.254/"]):
            with self.subTest(args=args), self.assertRaises(RuntimeError):
                download.parse(args)
        self.dns.return_value = PUBLIC + [(2, 1, 6, "", ("192.168.0.1", 443))]
        with self.assertRaises(RuntimeError):
            self.get()
        self.fetch.assert_not_called()
        with self.assertRaises(PermissionError):
            net.guard_connections("socket.connect", (Mock(family=socket.AF_INET), ("10.0.1.1", 80)))
        net.guard_connections("socket.connect", (Mock(family=socket.AF_INET), ("1.1.1.1", 443)))

    def test_redirect_scope(self):
        req = Request(PAGE, headers={k: "PRIVATE_MARK" for k in (
            "Authorization", "Cookie", "Referer", "Range", "If-Range")})
        follow = lambda dst: net.Redirect().redirect_request(req, None, 302, "", {}, dst)
        for dst in ("https://10.0.0.1/", "http://example.org/", "https://127.0.0.1",
                    "file:///etc/passwd", "https://abc.local/"):
            with self.assertRaises(RuntimeError):
                follow(dst)
        self.assertNotIn("PRIVATE_MARK", str(follow("https://cdn.example.org/a").header_items()))
        self.assertEqual(follow(PAGE + "/file").get_header("Cookie"), "PRIVATE_MARK")
        with patch.dict(os.environ, {"DOWNLOAD_ANYTHING_FAKE_DNS": "1"}):
            with self.assertRaises(RuntimeError):
                net.validate("http://198.18.0.4/")

    def test_connection_retry_does_not_repeat_permission_or_rate_errors(self):
        opener = Mock()
        opener.open.side_effect = [URLError(TimeoutError()), "response"]
        self.assertEqual(net._open(opener, Request(PAGE)), "response")
        self.assertEqual(opener.open.call_count, 2)
        for code in (401, 403, 404, 429, 503):
            opener.reset_mock()
            opener.open.side_effect = HTTPError(PAGE, code, "denied", Message(), None)
            with self.assertRaises(HTTPError):
                net._open(opener, Request(PAGE))
            opener.open.assert_called_once()
        opener.reset_mock()
        opener.open.side_effect = ConnectionResetError()
        with self.assertRaises(ConnectionResetError):
            net._open(opener, Request(PAGE))
        self.assertEqual(opener.open.call_count, 2)

    def test_direct_and_interruption(self):
        src = PAGE + "?signature=PRIVATE_MARK"
        self.fetch.side_effect = [response(VIDEO, "application/octet-stream", src),
                                  response(VIDEO, "video/mp4", src),
                                  response(VIDEO[:100], "video/mp4", src, **{"Content-Length": "1234"}),
                                  response(VIDEO[:100], "video/mp4", src, **{"Content-Length": "1234"})]
        first = self.get(src)
        second = self.get(src)
        self.assertEqual(first["engine"], "direct")
        self.assertNotIn("PRIVATE_MARK", json.dumps(first))
        self.assertNotEqual(first["path"], second["path"])
        with self.assertRaises(RuntimeError):
            self.get(src)
        self.assertEqual({p.name for p in self.out.iterdir()}, {"story.mp4", "story-1.mp4"})
        for p in self.out.iterdir():
            self.assertEqual(p.read_bytes(), VIDEO)
        self.media.assert_not_called()
        self.tools.local.assert_not_called()
        self.snap.assert_not_called()

    def test_original_media_names(self):
        name = "猫咪 #1 100%20.MP4"
        header = "attachment; filename=video.mp4; filename*=UTF-8''" + quote(name)
        url = PAGE + "/photo.v2%20%2520.JPEG?signature=PRIVATE_MARK#fragment"
        self.fetch.side_effect = [
            response(VIDEO, "video/mp4", **{"Content-Disposition": header}),
            response(b"\xff\xd8\xffJPEG", "image/jpeg", url),
            response(IMAGE, "image/png", PAGE + "/cover.v2"),
            response(IMAGE, "image/png", PAGE + "/" + "a" * 64 + ".png")]
        self.assertEqual(Path(self.get()["path"]).name, name)
        self.assertEqual(Path(self.get(url)["path"]).name, "photo.v2 %20.JPEG")
        self.assertEqual(Path(self.get()["path"]).name, "cover.v2.png")
        self.assertEqual(Path(self.get(PAGE + "/封面.png")["path"]).name, "封面.png")

    def test_original_names_are_portable_and_keep_extensions(self):
        name = net.resource_name("访谈🎬 " * 90 + ".mp4", ext=".mp4", fallback="video")
        self.assertTrue(name.startswith("访谈🎬 "))
        self.assertTrue(name.endswith(".mp4"))
        self.assertLessEqual(len(name.encode()), 170)
        self.assertNotIn("�", name)
        slug = "my-special-visit-to-montreal-and-toronto-in-2026.mp4"
        self.assertEqual(net.resource_name(slug, ext=".mp4", fallback="video"), slug)
        self.assertEqual(net.resource_name('A:B/C*D?E|F', ext=".png", fallback="image"), "A_B_C_D_E_F.png")
        self.assertEqual(net.resource_name("photo.JPG", ext=".png", fallback="image"), "photo.png")
        self.assertEqual(net.resource_name("token%3DPRIVATE_MARK", ext=".png", fallback="image"), "image.png")

    def test_snapshot_report_and_links_use_the_saved_media_names(self):
        photo = "海边 #1 100%.png"
        source = "/" + quote(photo)
        clip = "访谈 第1集.mp4"
        markup = (f'<title>游记 #1</title><article>正文<img src="/one{source}">'
                  f'<img src="/two{source}"><video src="/{quote(clip)}"></video></article>')
        self.fetch.side_effect = [
            response(markup.encode()),
            response(IMAGE, "image/png", PAGE + "/one" + source + "?sig=PRIVATE_MARK"),
            response(IMAGE + b"2", "image/png", PAGE + "/two" + source),
            response(VIDEO, "video/mp4", PAGE + "/" + quote(clip))]
        folder = Path(self.get()["path"])
        html = (folder / "游记 #1.html").read_text(encoding="utf-8")
        md = (folder / "article.md").read_text(encoding="utf-8")
        report = json.loads((folder / "download-report.json").read_text(encoding="utf-8"))
        paths = [i["path"] for i in report["items"]]
        self.assertEqual(paths, ["游记 #1.html", "article.md", "images/" + photo,
                                 "images/海边 #1 100%-1.png", "videos/" + clip])
        for path in paths[2:]:
            self.assertTrue((folder / path).is_file())
            self.assertIn(quote(path), html)
            self.assertIn(quote(path), md)

    def test_unsafe_filename(self):
        for name in ("../../a/b\\bad.command", "https://cdn.example/photo.jpg?token=foo/PRIVATE_MARK"):
            self.fetch.side_effect = [response(VIDEO, "video/mp4", **{
                "Content-Disposition": f'attachment; filename="{name}"'})]
            path = Path(self.get()["path"])
            self.assertEqual(path.parent, self.out)
            self.assertEqual(path.suffix, ".mp4")
            self.assertTrue(path.name.startswith("story"))

    def test_windows_device_names(self):
        for name in ("CON", "aux.png", "PrN .txt", "NUL.tar.gz", "COM1", "LPT².jpg", "CONOUT$"):
            with self.subTest(name=name):
                self.assertEqual(net.filename(name), "_" + name)
        self.assertEqual(net.filename("COM10.jpg"), "COM10.jpg")
        self.assertEqual(net.filename("con%2Emp4"), "_con.mp4")

    def test_windows_publish_and_piped_json_without_hard_links(self):
        out = self.out / "下载 文件"
        out.mkdir()
        existing = out / "_NUL.mp4"
        existing.write_bytes(b"keep")
        self.fetch.side_effect = [response(VIDEO, "video/mp4", **{
            "Content-Disposition": 'attachment; filename="NUL.mp4"'})]
        self.tools.reports.return_value = []
        pipe = io.BytesIO()
        with patch.object(sys, "platform", "win32"), patch("os.link", side_effect=OSError()), \
                patch.object(download, "Components", return_value=self.tools), \
                patch.object(download, "offer", return_value={}), \
                io.TextIOWrapper(pipe, encoding="cp1252", write_through=True) as stdout, redirect_stdout(stdout):
            self.assertEqual(download.main([PAGE, "-o", str(out)]), 0)
            saved = Path(json.loads(pipe.getvalue())["path"])
        self.assertEqual(saved, out / "_NUL-1.mp4")
        self.assertEqual(saved.read_bytes(), VIDEO)
        self.assertEqual(existing.read_bytes(), b"keep")
        self.assertCountEqual(out.iterdir(), [saved, existing])

    def test_windows_snapshot_keeps_existing_directory(self):
        self.fetch.side_effect = [response(b"<article>first</article>"), response(b"<article>second</article>")]
        with patch.object(sys, "platform", "win32"):
            first = Path(self.get()["path"])
            second = Path(self.get()["path"])
        self.assertIn("first", (first / "story.html").read_text(encoding="utf-8"))
        self.assertIn("second", (second / "story.html").read_text(encoding="utf-8"))
        self.assertCountEqual(self.out.iterdir(), [first, second])

    def test_resume_after_validation_or_restart_only_current_file(self):
        for mode in ("same", "no-range", "changed", "bad-range"):
            with self.subTest(mode=mode):
                first = response(VIDEO[:9000], "video/mp4", **{
                    "Content-Length": str(len(VIDEO)), "ETag": '"v1"',
                    "Accept-Ranges": "none" if mode == "no-range" else "bytes"})
                if mode in ("same", "bad-range"):
                    tail = response(VIDEO[9000:], "video/mp4", status=206, **{
                        "Content-Range": f"bytes 9000-{len(VIDEO)-1}/{len(VIDEO)}",
                        "ETag": '"v1"' if mode == "same" else '"v2"'})
                else:
                    tail = response(VIDEO + b"new", "video/mp4", **{"ETag": '"v2"'})
                session = Mock()
                session.take_download.return_value = None
                self.fetch.side_effect = [first, response(b"<title>Just a moment...</title>"), tail]
                if mode == "bad-range":
                    with self.assertRaises(RuntimeError):
                        self.get(session=session)
                else:
                    path = Path(self.get(session=session)["path"])
                    self.assertEqual(path.read_bytes(), VIDEO if mode == "same" else VIDEO + b"new")
                what = self.fetch.call_args.kwargs["headers"]
                self.assertEqual(what, {} if mode == "no-range" else {"Range": "bytes=9000-", "If-Range": '"v1"'})
                session.recover.assert_called_once()
        self.assertEqual(len(list(self.out.iterdir())), 3)

    def test_all_site_match_combinations(self):
        for yt in (True, False, None):
            for gallery in (True, False, None):
                with self.subTest(yt=yt, gallery=gallery):
                    self.snap.reset_mock()
                    self.media.reset_mock()
                    self.detect.return_value = yt, gallery
                    self.fetch.side_effect = [response(b"<article>example</article>")]
                    if yt or gallery:
                        engine = "both" if yt and gallery else ("yt-dlp" if yt else "gallery-dl")
                        self.assertEqual(self.get()["engine"], engine)
                        self.media.assert_called_once()
                        self.snap.assert_not_called()
                    elif yt is False and gallery is False:
                        self.assertEqual(self.get()["engine"], "snapshot")
                        self.snap.assert_called_once()
                        self.media.assert_not_called()
                    else:
                        with self.assertRaisesRegex(RuntimeError, "未知"):
                            self.get()
                        self.snap.assert_not_called()
                        self.media.assert_not_called()

    def test_missing_components_or_errors_never_enable_snapshot(self):
        self.tools.local.return_value = {"availability": "missing"}
        self.fetch.side_effect = [response(b"<article>example</article>")]
        with self.assertRaisesRegex(RuntimeError, "未知"):
            self.get()
        self.tools.local.return_value = {"availability": "available"}
        self.detect.return_value = True, False
        self.media.side_effect = [RuntimeError("网络超时"), RuntimeError("需要登录"), []]
        for _ in range(3):
            with self.assertRaises(RuntimeError):
                self.get()
        self.snap.assert_not_called()
        self.assertFalse(list(self.out.iterdir()))

    def test_manifest_url_and_sniffed_manifest(self):
        self.fetch.side_effect = [response(b"#EXTM3U\n", "application/octet-stream")]
        for url in (PAGE + ".m3u8", PAGE + ".mpd", PAGE):
            self.assertEqual(self.get(url)["engine"], "yt-dlp")
        self.assertEqual(self.media.call_count, 3)
        self.snap.assert_not_called()

    def cli(self, *args, answer=None):
        self.tools.reports.return_value = []
        stdin = io.StringIO(answer or "")
        stdin.isatty = lambda: answer is not None
        with patch.object(download, "Components", return_value=self.tools), patch("sys.stdin", stdin), \
                redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err:
            code = download.main([*args, "-o", str(self.out)])
        self.assertNotIn("PRIVATE_MARK", out.getvalue() + err.getvalue())
        return code, json.loads(out.getvalue()), err.getvalue()

    def test_success_never_checks_login_even_with_a_selected_profile(self):
        self.detect.return_value = True, False
        for args in ([YT], ["--youtube-browser", "chrome:Profile 1", YT]):
            code, result, err = self.cli(*args, answer="yes")
            self.assertEqual((code, result["status"], err), (0, "ok", ""))
            self.assertIsNone(self.media.call_args.kwargs["cookies"])
        self.login.assert_not_called()
        for args in (["--youtube-browser", "chrome", PAGE],
                     ["--youtube-browser", "chrome:../other", YT],
                     ["--youtube-browser", "chrome", "--browser", YT],
                     ["--doctor", "--youtube-browser", "chrome"],
                     ["--doctor", "--retry-with-session", "id"],
                     ["--browser", "--retry-with-session", "id", YT]):
            with self.assertRaises(RuntimeError):
                download.parse(args)

    def test_language_precedence_and_help(self):
        with patch.dict(os.environ, LANG="zh_TW.UTF-8", LC_ALL="", LC_MESSAGES="", DOWNLOAD_ANYTHING_LANG=""):
            self.assertEqual(messages.language(), "zh")
            os.environ["LC_MESSAGES"] = "ja_JP.UTF-8"
            self.assertEqual(messages.language(), "en")
            os.environ["LC_ALL"] = "zh-Hans"
            self.assertEqual(messages.language(), "zh")
            os.environ["DOWNLOAD_ANYTHING_LANG"] = "en-GB"
            self.assertEqual(messages.language(), "en")
            with redirect_stdout(io.StringIO()) as output, self.assertRaises(SystemExit):
                download.parse(["--help"])
            self.assertIn("Output directory", output.getvalue())
            self.assertNotRegex(output.getvalue(), r"[\u4e00-\u9fff]")
        self.assertEqual(messages.language(), "zh")

    def test_language_switch_preserves_one_time_consent(self):
        self.detect.return_value = True, False
        self.login.return_value = YT, "PRIVATE_MARK", "authenticated"
        self.media.side_effect = RuntimeError("yt-dlp：需要登录")
        with patch.dict(os.environ, DOWNLOAD_ANYTHING_LANG="en"):
            code, pending, _ = self.cli(YT)
            self.assertEqual((code, pending["error"]), (1, "yt-dlp: Sign-in is required."))
            self.assertTrue(pending["consent_required"])
            self.assertIn("Chrome session for www.youtube.com", pending["prompt"])
            self.assertIn("once", pending["prompt"])
            self.assertIsNone(self.media.call_args.kwargs["cookies"])
            code, refused, prompt = self.cli(YT, answer="no")
            self.assertEqual(code, 1)
            self.assertIn("consent was not granted", refused["error"])
            self.assertEqual(prompt.count("[y/N]"), 1)
            self.assertIsNone(self.media.call_args.kwargs["cookies"])
        self.media.side_effect = media_file
        retry = (YT, "--retry-with-session", pending["retry_id"])
        code, result, _ = self.cli(*retry)
        self.assertEqual(code, 0)
        self.assertIn("导入", result["pikpak"]["message"])
        self.assertEqual(self.media.call_args.kwargs["cookies"], "PRIVATE_MARK")
        with patch.dict(os.environ, DOWNLOAD_ANYTHING_LANG="en"):
            code, error, _ = self.cli(*retry)
            self.assertEqual(code, 1)
            self.assertIn("already used", error["error"])
        self.assertEqual(self.media.call_count, 3)

    def test_english_partial_report_preserves_content_and_paths(self):
        self.out = self.out / "下载目录"
        self.fetch.side_effect = [response('<article>中文原文<img src="/x.png"></article>'.encode()),
                                  RuntimeError("HTTP 403 拒绝访问")]
        with patch.dict(os.environ, DOWNLOAD_ANYTHING_LANG="en"):
            code, result, _ = self.cli(PAGE)
        self.assertEqual(code, 2)
        self.assertEqual(result["errors"], ["HTTP 403 Access denied."])
        folder = Path(result["path"])
        self.assertTrue(folder.is_relative_to(self.out))
        self.assertIn("中文原文", (folder / "article.md").read_text(encoding="utf-8"))
        report = json.loads((folder / "download-report.json").read_text(encoding="utf-8"))
        self.assertIn("retry", report["items"][-1]["next_step"])
        self.assertIn("import", result["pikpak"]["message"])
        self.assertEqual(result["pikpak"]["signup_url"], "https://mypikpak.com/referral/intro?invite_code=grwog8sP")

    def test_all_anonymous_failures_ask_without_using_the_session(self):
        self.detect.return_value = True, False
        self.login.return_value = YT, "PRIVATE_MARK", "authenticated"
        for error in (RuntimeError("需要登录"), RuntimeError("拒绝访问"), TimeoutError(), [],
                      OSError("PRIVATE_MARK"), ValueError(), Exception("PRIVATE_MARK")):
            with self.subTest(error=error):
                self.media.reset_mock()
                self.login.reset_mock()
                self.media.side_effect = [error]
                code, result, err = self.cli(YT)
                self.assertEqual((code, result["status"], err), (1, "failed", ""))
                self.assertTrue(result["consent_required"])
                self.assertNotIn("pikpak", result)
                self.assertNotIn("封号", result["prompt"])
                self.assertIn("仅本次", result["prompt"])
                self.assertIn("www.youtube.com", result["prompt"])
                self.login.assert_called_once_with(YT, "chrome")
                self.media.assert_called_once()
                self.assertIsNone(self.media.call_args.kwargs["cookies"])
        self.snap.assert_not_called()

    def test_no_session_and_cancellation_stop_without_prompt(self):
        self.detect.return_value = True, False
        self.media.side_effect = RuntimeError("网络超时")
        for state in ("not_logged_in", "unavailable", "unsupported"):
            self.login.return_value = YT, None, state
            code, result, err = self.cli(YT, answer="y")
            self.assertEqual((code, result["error"], err), (1, "网络超时", ""))
            self.assertNotIn("consent_required", result)
        self.media.side_effect = KeyboardInterrupt
        self.login.reset_mock()
        self.assertEqual(self.cli(YT)[0], 1)
        self.login.assert_not_called()

    def test_terminal_requires_explicit_yes_and_never_reprompts(self):
        self.detect.return_value = True, False
        self.login.return_value = YT, "PRIVATE_MARK", "authenticated"
        self.media.side_effect = RuntimeError("网络超时")
        for answer in ("n", "不同意", "", "\n", "maybe", "y", "同意"):
            self.media.reset_mock()
            self.login.reset_mock()
            code, result, err = self.cli(YT, answer=answer)
            self.assertEqual((code, err.count("[y/N]")), (1, 1))
            self.assertNotIn("consent_required", result)
            expected = [None, "PRIVATE_MARK"] if answer in {"y", "同意"} else [None]
            self.assertEqual(self.login.call_count, len(expected))
            self.assertEqual([c.kwargs["cookies"] for c in self.media.call_args_list], expected)
        self.snap.assert_not_called()

    def test_terminal_acceptance_retries_the_canonical_entry_only(self):
        self.detect.return_value = True, False
        src = "https://youtu.be/jNQXAC9IVRw?si=PRIVATE_MARK"
        events = []
        def check(url, browser):
            events.append("check")
            return YT, "PRIVATE_MARK", "authenticated"
        def transfer(url, folder, engine, *args, cookies, **kwargs):
            events.append((url, cookies))
            if cookies is None:
                raise RuntimeError("网络超时")
            return media_file(url, folder, engine)
        self.login.side_effect = check
        self.media.side_effect = transfer
        with patch("browser_session.BrowserSession._open") as opening:
            code, result, err = self.cli(src, answer="yes")
            opening.assert_not_called()
        self.assertEqual((code, err.count("[y/N]")), (0, 1))
        self.assertEqual(events, [(src, None), "check", "check", (YT, "PRIVATE_MARK")])
        self.assertEqual(Path(result["path"]).read_bytes(), VIDEO)

    def test_terminal_logout_while_waiting_does_not_reuse_old_session(self):
        self.detect.return_value = True, False
        self.media.side_effect = RuntimeError("失败")
        self.login.side_effect = [(YT, "PRIVATE_MARK", "authenticated"), (YT, None, "not_logged_in")]
        code, result, _ = self.cli(YT, answer="y")
        self.assertEqual(code, 1)
        self.assertIn("失效", result["error"])
        self.media.assert_called_once()
        self.assertIsNone(self.media.call_args.kwargs["cookies"])

    def test_client_consent_rechecks_profile_and_stops_after_retry(self):
        self.detect.return_value = True, False
        args = ["--youtube-browser", "chrome:Profile 1", YT]
        self.login.return_value = YT, "PRIVATE_MARK", "authenticated"
        self.media.side_effect = RuntimeError("网络超时")
        pending = self.cli(*args)[1]
        self.assertTrue(pending["consent_required"])
        self.login.assert_called_once_with(YT, "chrome:Profile 1")
        self.media.side_effect = media_file
        code, result, err = self.cli(*args, "--retry-with-session", pending["retry_id"])
        self.assertEqual((code, result["status"], err), (0, "ok", ""))
        self.assertEqual([c.kwargs["cookies"] for c in self.media.call_args_list], [None, "PRIVATE_MARK"])
        self.login.assert_called_with(YT, "chrome:Profile 1")
        self.assertEqual(self.login.call_count, 2)
        self.media.side_effect = RuntimeError("再次失败")
        retry_id = self.cli(*args)[1]["retry_id"]
        code, result, _ = self.cli(*args, "--retry-with-session", retry_id)
        self.assertEqual((code, result["error"]), (1, "再次失败"))
        self.assertNotIn("consent_required", result)
        retry_id = self.cli(*args)[1]["retry_id"]
        self.login.return_value = YT, None, "not_logged_in"
        code, result, _ = self.cli(*args, "--retry-with-session", retry_id)
        self.assertEqual(code, 1)
        self.assertNotIn("consent_required", result)
        self.assertEqual([c.kwargs["cookies"] for c in self.media.call_args_list],
                         [None, "PRIVATE_MARK", None, "PRIVATE_MARK", None])
        self.snap.assert_not_called()

    def test_client_continuation_requires_prior_failure_and_cannot_be_replayed(self):
        self.detect.return_value = True, False
        self.login.return_value = YT, "PRIVATE_MARK", "authenticated"
        self.media.side_effect = RuntimeError("网络超时")
        self.assertEqual(self.cli(YT, "--retry-with-session", "unissued")[0], 1)
        self.login.assert_not_called()
        self.media.assert_not_called()
        url = YT + "&si=PRIVATE_MARK"
        retry = ["--retry-with-session", self.cli(url)[1]["retry_id"]]
        pending = self.tools.cache.parent / "pending"
        marker, = pending.iterdir()
        self.assertEqual(marker.read_bytes(), b"")
        self.assertNotIn("PRIVATE_MARK", marker.name)
        for args in ([YT], [url, "--youtube-browser", "chrome:Profile 1"]):
            self.assertEqual(self.cli(*args, *retry)[0], 1)
        with self.assertRaises(RuntimeError):
            download.Download(self.tools).run(url, self.out / "other", retry_with_session=retry[1])
        self.media.assert_called_once()
        self.login.assert_called_once()
        self.media.side_effect = media_file
        self.assertEqual(self.cli(url, *retry)[0], 0)
        self.assertEqual(self.cli(url, *retry)[0], 1)
        self.assertEqual(self.media.call_count, 2)
        self.assertEqual(self.login.call_count, 2)
        self.assertFalse(marker.exists())
        self.media.side_effect = RuntimeError("失败")
        retry_id = self.cli(url)[1]["retry_id"]
        marker, = pending.iterdir()
        os.utime(marker, (1, 1))
        self.assertEqual(self.cli(url, "--retry-with-session", retry_id)[0], 1)
        self.assertFalse(marker.exists())
        self.assertEqual(self.login.call_count, 3)

    def test_pikpak_reminder_only_after_files_are_saved(self):
        self.fetch.side_effect = [response(VIDEO, "video/mp4"),
                                  response(b'<article>text<img src="/missing.png"></article>'),
                                  RuntimeError("HTTP 404"), RuntimeError("HTTP 403")]
        self.tools.doctor.return_value = []
        with patch("import_pikpak.cli_path", side_effect=[None, "/bin/pikpak"]) as cli, \
                patch("subprocess.run") as run:
            for code, args in [(0, [PAGE]), (2, [PAGE]), (1, [PAGE]), (0, ["--doctor"])]:
                actual, result, _ = self.cli(*args)
                self.assertEqual(actual, code)
                if "path" in result:
                    self.assertEqual(result["pikpak"]["cli_available"], code == 2)
                    self.assertEqual(result["pikpak"]["signup_url"], "https://mypikpak.com/referral/intro?invite_code=grwog8sP")
                    self.assertIn("PikPak", result["pikpak"]["message"])
                else:
                    self.assertNotIn("pikpak", result)
            self.assertEqual(cli.call_count, 2)
            run.assert_not_called()

    def test_equal_gallery_pages_preserve_order_and_share_storage(self):
        self.detect.return_value = False, True
        def gallery(url, folder, *args, **kwargs):
            pages = [folder / f"item-{i}.png" for i in (1, 2, 3)]
            for i, path in enumerate(pages):
                path.write_bytes(IMAGE + bytes([i % 2]))
            return pages
        self.media.side_effect = gallery
        result = self.get()
        self.assertEqual(result["saved"], 3)
        path = Path(result["path"])
        pages = sorted(path.glob("*.png"))
        self.assertTrue(pages[0].samefile(pages[2]))
        self.assertFalse(pages[0].samefile(pages[1]))
        report = json.loads((path / "download-report.json").read_text(encoding="utf-8"))
        self.assertEqual([i["path"] for i in report["items"]], [p.name for p in pages])

    def test_authorized_short_link_preserves_only_the_video(self):
        expected = "https://www.youtube.com/watch?v=jNQXAC9IVRw"
        for src in ("https://youtu.be/jNQXAC9IVRw?si=PRIVATE_MARK",
                    "https://m.youtube.com/watch?v=jNQXAC9IVRw",
                    "https://youtube.com/shorts/jNQXAC9IVRw",
                    expected + "&list=other"):
            args = download.parse(["--youtube-browser", "chrome", src])
            self.assertEqual(args.url, expected)
        for src in ("https://www.youtube.com/", "https://www.youtube.com.evil.org/watch?v=jNQXAC9IVRw",
                    "http://youtu.be/jNQXAC9IVRw", "https://www.youtube.com:8443/watch?v=jNQXAC9IVRw"):
            with self.assertRaises(RuntimeError):
                download.parse(["--youtube-browser", "chrome", src])

    def test_proxy_dns_does_not_allow_private_destinations(self):
        fake = [(2, 1, 6, "", ("198.18.0.100", 443))]
        net.synthetic_dns.cache_clear()
        self.addCleanup(net.synthetic_dns.cache_clear)
        with patch.dict(os.environ, {}, clear=True):
            self.dns.side_effect = [fake, PUBLIC]
            with self.assertRaises(RuntimeError):
                net.validate(PAGE)
            net.synthetic_dns.cache_clear()
            self.dns.side_effect = [fake, fake, [(2, 1, 6, "", ("10.0.0.1", 443))]]
            self.assertEqual(net.validate(PAGE).hostname, "www.example.org")
            with self.assertRaises(RuntimeError):
                net.validate(PAGE)
            with self.assertRaises(RuntimeError):
                net.validate("https://198.18.0.1/")


    def test_mixed_page_and_partial_report(self):
        self.fetch.side_effect = [
            response(b'<article>post<img src="/a.png"><img src="/a.png">'
                     b'<video src="/v.mp4"></video><a download href="/d.pdf">file</a>'
                     b'<video src="/playlist.m3u8?sig=PRIVATE_MARK"></video>'
                     b'<video src="/v.mpd"></video><img src="http://10.0.0.4/a.png"></article>'),
            response(IMAGE, "image/png", PAGE + ".png"),
            response(VIDEO, "video/mp4", PAGE + ".mp4"), RuntimeError("HTTP 404")]
        def stream(url, folder, *args, **kwargs):
            if url.endswith(".mpd"):
                raise RuntimeError("缺少 ffmpeg")
            return media_file(url, folder, *args, **kwargs)
        self.media.side_effect = stream
        result = self.get()
        self.assertEqual((result["status"], result["saved"], result["failed"]), ("partial", 5, 3))
        self.login.assert_not_called()
        self.assertEqual(self.fetch.call_count, 4)
        self.assertEqual(self.media.call_count, 2)
        self.snap.assert_called_once()
        path = Path(result["path"])
        for name in ("story.html", "article.md", "download-report.json"):
            body = (path / name).read_text(encoding="utf-8")
            self.assertNotIn("PRIVATE_MARK", body)
            self.assertIn("ffmpeg", body)
        report = json.loads((path / "download-report.json").read_text(encoding="utf-8"))
        for item in report["items"]:
            if item["status"] == "ok":
                self.assertTrue((path / item["path"]).is_file())
            else:
                self.assertIn("重试", item["next_step"])

    def test_error_pages_and_no_retry_loop(self):
        check = b"<html><title>Just a moment...</title></html>"
        for content in [check, b"<title>403 Access Denied</title>", b'<html><input type="password">',
                        b'<form><input type = "password"></form>', b'{"error":"Access denied"}',
                        b"Access denied", b"403 Forbidden", b"not a video"]:
            self.fetch.side_effect = [response(content, "video/mp4")]
            with self.assertRaises(RuntimeError):
                self.get(PAGE + ".mp4")
        session = Mock()
        session.take_download.return_value = None
        self.fetch.side_effect = [response(check), response(check)]
        with self.assertRaisesRegex(RuntimeError, "再次受阻"):
            self.get(PAGE + ".mp4", session)
        session.recover.assert_called_once()
        self.snap.assert_not_called()
        self.assertFalse(list(self.out.iterdir()))

    def test_cli_redacts_unexpected_errors(self):
        for error in (Exception("PRIVATE_MARK"), RuntimeError(PAGE + "?token=PRIVATE_MARK"),
                      RuntimeError("Authorization: PRIVATE_MARK")):
            self.fetch.side_effect = error
            output = io.StringIO()
            with redirect_stdout(output):
                self.assertEqual(download.main([PAGE + "?sig=PRIVATE_MARK", "-o", str(self.out)]), 1)
            self.assertNotIn("PRIVATE_MARK", output.getvalue())
            self.assertEqual(json.loads(output.getvalue())["status"], "failed")

    def test_browser_file_is_checked_and_not_downloaded_twice(self):
        session = Mock()
        attachment = self.out / "received"
        attachment.write_bytes(VIDEO)
        session.take_download.return_value = attachment, "浏览器下载.mp4"
        self.fetch.side_effect = [response(b"<title>Just a moment...</title>")]
        url = PAGE + ".mp4"
        result = self.get(url, session)
        self.assertEqual(Path(result["path"]).read_bytes(), VIDEO)
        self.assertEqual(Path(result["path"]).name, "浏览器下载.mp4")
        self.fetch.assert_called_once()
        session.recover.assert_called_once()
        session.take_download.assert_called_once_with(url)
        self.fetch.side_effect = [response(b"<title>Just a moment...</title>")]
        attachment.write_text("<title>Access denied</title>", encoding="utf-8")
        with self.assertRaises(RuntimeError):
            self.get(url, session)
        self.assertEqual(len(list(self.out.glob("*.mp4"))), 1)

    def test_resource_grants_expire_and_are_not_shared(self):
        # The original endpoint authorizes each request and redirects only session A.
        url = PAGE + ".mp4"
        authorized = PAGE + "/file.mp4?signature=PRIVATE_MARK"
        sessions = [Mock(), Mock()]
        for session in sessions:
            session.take_download.return_value = None
        first, second = sessions
        token = object()
        first.cookies_for.return_value = token
        second.cookies_for.return_value = None
        def endpoint(source, cookies=None, **kwargs):
            self.assertEqual(source, url)
            if cookies is token:
                req = net.Redirect().redirect_request(Request(url), None, 302, "", {}, authorized)
                return response(VIDEO, "video/mp4", req.full_url)
            return response(b"<title>Just a moment...</title>")
        self.fetch.side_effect = endpoint
        result = self.get(url, first)
        self.assertEqual(Path(result["path"]).read_bytes(), VIDEO)
        self.assertNotIn("PRIVATE_MARK", str(result))
        first.recover.assert_not_called()
        self.fetch.assert_called_once()
        second.recover.side_effect = RuntimeError("用户取消")
        with self.assertRaisesRegex(RuntimeError, "用户取消"):
            self.get(url, second)
        second.recover.assert_called_once()
        first.cookies_for.return_value = None
        first.recover.side_effect = RuntimeError("等待超时")
        with self.assertRaisesRegex(RuntimeError, "等待超时"):
            self.get(url, first)
        self.fetch.side_effect = RuntimeError("HTTP 403 拒绝访问")
        with self.assertRaisesRegex(RuntimeError, "拒绝访问"):
            self.get(url, first)
        first.recover.assert_called_once()
        self.assertEqual(len(list(self.out.iterdir())), 1)

    def test_finish_public_items_before_interactive_recovery(self):
        page = b"""<article>text
              <a download href="/a.pdf">a</a><a download href="/b.pdf">b</a>
              <a download href="/c.pdf">c</a><a download href="/d.pdf">d</a>
              <img src="https://cdn.example.org/img.png"></article>"""
        session = Mock()
        session.take_download.return_value = None
        events = []
        def fetch(url, **kwargs):
            if url == PAGE:
                return response(page)
            name = url.split("/")[-1]
            events.append(name)
            if name == "img.png":
                return response(IMAGE, "image/png", url)
            if name == "a.pdf":
                return response(b"%PDF-document", "application/pdf", url + "?sig=PRIVATE_MARK")
            if name == "d.pdf" or events.count(name) == 1:
                return response(b"<title>Just a moment...</title>")
            return response(b"%PDF-document", "application/pdf", url)
        session.recover.side_effect = lambda url, reason: events.append("recover")
        self.fetch.side_effect = fetch
        result = self.get(PAGE, session)
        self.assertEqual(events, ["a.pdf", "b.pdf", "c.pdf", "d.pdf", "img.png",
                                  "recover", "b.pdf", "recover", "c.pdf", "recover", "d.pdf"])
        self.assertEqual((result["status"], result["saved"], result["failed"]), ("partial", 6, 1))
        report = (Path(result["path"]) / "download-report.json").read_text(encoding="utf-8")
        self.assertNotIn("PRIVATE_MARK", report)
        self.assertIn("手动重试", report)

    def test_all_assets_failed_without_article(self):
        self.fetch.side_effect = [response(b'<article><img src="/missing.png"></article>'),
                                  RuntimeError("HTTP 404")]
        output = io.StringIO()
        with patch.object(download, "Components", return_value=self.tools), redirect_stdout(output):
            self.tools.reports.return_value = []
            self.assertEqual(download.main([PAGE, "-o", str(self.out)]), 1)
        self.assertIn("HTTP 404", json.loads(output.getvalue())["error"])
        self.assertFalse(list(self.out.iterdir()))
