import io
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from http.cookiejar import CookieJar
from pathlib import Path
from unittest.mock import MagicMock, patch
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import media
from components import Components, find_executable
from gallery_dl import extractor
from gallery_dl.downloader.http import HttpDownloader
from gallery_dl.extractor.message import Message
from yt_dlp import YoutubeDL
from yt_dlp.downloader.external import FFmpegFD
from yt_dlp.networking import Response
from yt_dlp.postprocessor import ffmpeg as postprocessor
from requests.cookies import create_cookie

YT = "https://www.youtube.com/watch?v=BaW_jenozKc"
IG = "https://www.instagram.com/reel/Chunk8-jurw/"
X = "https://x.com/captainamerica/status/719944021058060289"
GALLERY = "https://nhentai.net/g/000000/"
ARTICLE = "https://draven.co/whys-the-design-mysql-b-plus-tree/"


class MediaTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name).resolve()
        self.components = MagicMock()
        self.components.require.side_effect = find_executable

    def test_match_real_extractors_offline(self):
        expected = {
            YT: (True, False), GALLERY: (False, True), IG: (True, True),
            X: (True, True), X.replace("x.com", "twitter.com"): (True, True),
            ARTICLE: (False, False), "https://example.org/video-000000.htm": (False, False),
            "https://example.org/archives/000000/": (False, False),
        }
        with patch("socket.getaddrinfo", side_effect=AssertionError("network")):
            for url, result in expected.items():
                with self.subTest(url):
                    self.assertEqual(media.detect(url), result)

    def test_failed_match_is_unknown(self):
        with patch.object(extractor, "find", side_effect=TimeoutError):
            self.assertEqual(media.detect(ARTICLE), (False, None))
        with patch("yt_dlp.extractor.gen_extractor_classes", side_effect=ImportError):
            self.assertEqual(media.detect(GALLERY), (None, True))

    def gallery(self, mixed=False, items=None):
        ex = extractor.find(GALLERY)
        if items is None:
            items = [(name, {"filename": "../../untrusted"}) for name in ("2.jpg", "2.jpg", "1.jpg")]
        if mixed:
            items.extend([("video.mp4", {"extension": "mp4"})] * 2)

        def posts():
            yield Message.Directory, "", {}
            for name, metadata in items:
                yield Message.Url, "https://cdn.example/" + name, {"extension": "jpg", **metadata}
            yield Message.Queue, "https://example.org/author", {}

        def save(url, pathfmt):
            Path(pathfmt.temppath).write_bytes(b"\xff\xd8\xff" + url.encode())
            return True

        ex.items = posts
        find = self.enterContext(patch.object(extractor, "find", return_value=ex))
        get = self.enterContext(patch.object(HttpDownloader, "download", side_effect=save))
        return find, get

    def test_order_duplicates_and_no_author_recursion(self):
        find, get = self.gallery()
        paths = media.download(GALLERY, self.folder, "gallery-dl", self.components)
        self.assertEqual(get.call_count, 2)
        self.assertEqual([p.name for p in paths], ["2.jpg", "1.jpg"])
        self.assertEqual([p.read_bytes()[-5:] for p in paths], [b"2.jpg", b"1.jpg"])
        self.assertTrue(all(p.parent == self.folder for p in paths))
        find.assert_called_once_with(GALLERY)

    def test_gallery_original_names_and_fallbacks(self):
        self.gallery(items=[
            ("2.jpg", {"filename": "海报 100%20 #1.v2"}),
            ("1.png", {"filename": "海报 100%20 #1.v2.png", "extension": "png"}),
            ("A%20B.JPEG?token=SECRET", {"filename": "A B"}),
            ("%E5%9B%BE%20%2520.jpg?token=SECRET", {"filename": "token=SECRET"}),
            ("?token=SECRET", {"title": "原图（全幅）"}),
            ("x" * 50 + ".jpg", {}),
            ("7.jpg", {"filename": "源%20文件.jpg?key=SECRET"}),
        ])
        paths = media.download(GALLERY, self.folder, "gallery-dl", self.components)
        self.assertEqual([p.name for p in paths], [
            "海报 100%20 #1.v2.jpg", "海报 100%20 #1.v2-1.jpg", "A B.JPEG",
            "图 %20.jpg", "原图（全幅）.jpg", "item-0006.jpg", "源 文件.jpg",
        ])
        self.assertEqual([p.read_bytes()[-5:] for p in paths[:2]], [b"2.jpg", b"1.png"])

    def test_video_titles_applied_after_probe(self):
        title = "花絮 · 100%20 #1.v2"
        existing = self.folder / (title + ".mp4")
        existing.write_bytes(b"old")

        def extract(ydl, url, download):
            items = [(title, "1.mp4"), (title, "2.mp4"), ("token=SECRET", "3.mp4"),
                     (None, "合集%2001.mp4"), (None, "videoplayback")]
            for i, (value, name) in enumerate(items):
                ydl.process_ie_result({
                    "id": str(i), "extractor": "test", "title": value, "ext": "mp4",
                    "url": f"https://cdn.example/{name}?token=SECRET",
                }, download=download)

        def local_response(req):
            return Response(io.BytesIO(b"video"), req.url, {"Content-Length": "5"})

        with patch.object(YoutubeDL, "extract_info", extract), \
                patch.object(YoutubeDL, "urlopen", side_effect=local_response), patch.object(media, "_probe") as probe:
            paths = media.download(YT, self.folder, "yt-dlp", self.components)
        self.assertEqual([call.args[0].name for call in probe.call_args_list],
                         [f"video-{i:03}.mp4" for i in range(1, 6)])
        self.assertEqual([p.name for p in paths], [
            title + "-1.mp4", title + "-2.mp4", "3.mp4", "合集 01.mp4", "video-005.mp4",
        ])
        self.assertEqual(existing.read_bytes(), b"old")

    def test_mixed_post_uses_both_once(self):
        _, get = self.gallery(True)
        with patch.object(media, "_video", return_value=[self.folder / "one.mp4"]) as video:
            paths = media.download(X, self.folder, "both", self.components)
        self.assertEqual(get.call_count, 2)
        video.assert_called_once()
        self.assertEqual([p.suffix for p in paths], [".jpg", ".jpg", ".mp4"])

    def test_video_failure_preserves_images(self):
        self.gallery(True)
        errors = []
        with patch.object(media, "_video", side_effect=RuntimeError("需要登录")):
            paths = media.download(X, self.folder, "both", self.components, errors=errors)
        self.assertEqual(len(paths), 2)
        self.assertEqual(errors, ["需要登录"])

    def test_reel_and_failures_do_not_log_secrets(self):
        for err, reason in [("login required", "需要登录"), ("403 Forbidden", "拒绝访问"),
                            ("CAPTCHA challenge", "需要浏览器验证"), ("DRM", "DRM")]:
            with self.subTest(err), patch.object(media, "_gallery") as gallery, \
                    patch.object(YoutubeDL, "extract_info", side_effect=Exception(err + " ?token=SECRET")), \
                    redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as stderr:
                with self.assertRaisesRegex(RuntimeError, reason) as raised:
                    media.download(IG, self.folder, "both", self.components)
                gallery.assert_not_called()
                self.assertNotIn("SECRET", str(raised.exception) + out.getvalue() + stderr.getvalue())

    def test_bad_probe_and_local_only(self):
        with patch("subprocess.run", return_value=MagicMock(stdout=b'{"streams":[{"codec_type":"video"}]}')) as run:
            with self.assertRaisesRegex(RuntimeError, "ffprobe"):
                media._probe(self.folder / "clip.mp4", "ffprobe", {"video", "audio"})
        cmd = run.call_args.args[0]
        self.assertEqual(cmd[cmd.index("-protocol_whitelist") + 1], "file")

    def test_windows_media_commands_are_local_and_use_native_directory(self):
        tools = self.folder / "媒体 工具"
        tools.mkdir()
        probe, encoder = str(tools / "FFPROBE.EXE"), str(tools / "ffmpeg.exe")
        self.components.require.side_effect = {"yt-dlp": "yt-dlp.exe", "ffprobe": probe}.__getitem__
        settings = {}

        def inspect(ydl, url, download):
            settings.update(ydl.params)
            postprocessor.Popen.run([probe, "-show_streams", "clip.mp4"])
            postprocessor.Popen.run([encoder, "-i", "video.mp4", "-i", "audio.m4a"])
            ydl.params["post_hooks"][0](str(self.folder / "clip.mp4"))

        with patch.object(YoutubeDL, "extract_info", inspect), patch.object(media, "_probe"), \
                patch.object(postprocessor.Popen, "run") as run, patch.object(media, "find_executable", return_value=None):
            media.download(YT, self.folder, "yt-dlp", self.components)
        self.assertEqual(settings["ffmpeg_location"], str(tools))
        self.assertEqual(settings["js_runtimes"], {})
        self.assertEqual([call.args[0] for call in run.call_args_list], [
            [probe, "-protocol_whitelist", "file", "-show_streams", "clip.mp4"],
            [encoder, "-protocol_whitelist", "file", "-i", "video.mp4",
             "-protocol_whitelist", "file", "-i", "audio.m4a"],
        ])

    def test_cookie_scope_and_disabled_external_network(self):
        jar = CookieJar()
        jar.set_cookie(create_cookie("auth", "SECRET", domain=".youtube.com"))
        jar.set_cookie(create_cookie("other", "OMIT", domain=".example.org"))
        observed = []

        def inspect(ydl, url, download):
            observed.append(set(ydl._request_director.handlers))
            observed.append(ydl.cookiejar.get_cookie_header(url))
            for other in ("https://cdn.www.youtube.com/", "https://www.youtube.com:444/",
                          "http://www.youtube.com/", "https://example.org/"):
                observed.append(ydl.cookiejar.get_cookie_header(other))
            FFmpegFD(ydl, {}).real_download("never.mp4", {})

        with patch.object(YoutubeDL, "extract_info", inspect), \
                patch.object(FFmpegFD, "_call_downloader") as external, \
                self.assertRaisesRegex(RuntimeError, "yt-dlp"):
            media.download(YT, self.folder, "yt-dlp", self.components, cookies=jar)
        external.assert_not_called()
        self.assertEqual(observed[:2], [{"Urllib"}, "auth=SECRET"])
        self.assertFalse(any(observed[2:]))

    def test_youtube_login_check_is_local_scoped_and_private(self):
        from gallery_dl import cookies
        from yt_dlp.extractor.youtube import YoutubeIE
        from unittest.mock import PropertyMock
        fake = create_cookie("session", "PRIVATE_MARK", domain=".youtube.com")
        other = create_cookie("other", "OMIT", domain=".example.org")
        with patch.object(cookies, "load_cookies", return_value=[fake, other]) as load, \
                patch("socket.getaddrinfo", side_effect=AssertionError("network")), \
                patch("browser_session.BrowserSession._open") as opening, \
                patch.object(YoutubeIE, "is_authenticated", new_callable=PropertyMock) as signed_in, \
                redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err:
            for invalid in [ARTICLE, YT.replace("youtube.com", "youtube.com.evil.org"),
                            YT.replace("https:", "http:"), YT.replace(".com/", ".com:8443/"),
                            "https://www.youtube.com/", "https://www.instagram.com/example/"]:
                self.assertIsNone(media.browser_session(invalid)[1])
            load.assert_not_called()
            signed_in.return_value = True
            target, jar, state = media.browser_session(YT, "chrome")
            self.assertEqual(target, YT)
            self.assertEqual(state, "authenticated")
            load.assert_called_once_with(("chrome", "Default", None, None, ".youtube.com"))
            self.assertEqual(jar.get_cookie_header(YT), "session=PRIVATE_MARK")
            self.assertFalse(jar.get_cookie_header("https://cdn.youtube.com/"))
            self.assertFalse(jar.get_cookie_header("https://example.org/"))
            signed_in.return_value = False
            self.assertEqual(media.browser_session(YT, "chrome:Profile 1"), (YT, None, "not_logged_in"))
            self.assertEqual(load.call_args.args[0][1], "Profile 1")
            load.side_effect = PermissionError("PRIVATE_MARK")
            self.assertEqual(media.browser_session(YT, "chrome"), (YT, None, "unavailable"))
            self.assertNotIn("PRIVATE_MARK", out.getvalue() + err.getvalue())
            opening.assert_not_called()

    def test_gallery_login_uses_only_the_site_rule_for_the_selected_entry(self):
        from gallery_dl import cookies
        with patch.object(cookies, "load_cookies") as load, \
                patch("socket.getaddrinfo", side_effect=AssertionError("network")), \
                patch("browser_session.BrowserSession._open") as opening:
            for src, target in [(IG, IG), (X.replace("x.com", "twitter.com"), X)]:
                ex = extractor.find(target)
                required = [create_cookie(name, "PRIVATE_MARK", domain=ex.cookies_domain)
                            for name in ex.cookies_names]
                for invalid in ([create_cookie("guest", "visitor", domain=ex.cookies_domain)],
                                [create_cookie(c.name, c.value, domain=".example.org") for c in required],
                                [create_cookie(c.name, c.value, domain=c.domain, expires=1) for c in required]):
                    load.return_value = invalid
                    self.assertEqual(media.browser_session(src), (target, None, "not_logged_in"))
                load.return_value = required
                canonical, jar, state = media.browser_session(src)
                load.assert_called_with(("chrome", "Default", None, None, ex.cookies_domain))
                self.assertEqual((canonical, state), (target, "authenticated"))
                self.assertTrue(jar.get_cookie_header(target))
                self.assertFalse(jar.get_cookie_header("https://cdn.example.org/"))
                if src != target:
                    self.assertFalse(jar.get_cookie_header(src))
            opening.assert_not_called()

    def test_gallery_retry_recognizes_the_narrowed_session_without_forwarding_it(self):
        from gallery_dl import cookies
        from requests import Request
        for url in (IG, X):
            ex = extractor.find(url)
            fake = [create_cookie(name, "PRIVATE_MARK", domain=ex.cookies_domain) for name in ex.cookies_names]
            with patch.object(cookies, "load_cookies", return_value=fake):
                _, jar, _ = media.browser_session(url)
            observed = []
            def posts():
                observed.append(ex.cookies_check(ex.cookies_names))
                for dst in (url, "https://cdn.example.org/media"):
                    req = ex.session.prepare_request(Request("GET", dst))
                    if dst != url:
                        req.headers["Cookie"] = "PRIVATE_MARK"
                    ex.session.send(req)
                yield Message.Directory, "", {}
                yield Message.Url, "https://cdn.example.org/media", {"extension": "jpg"}

            def save(url, pathfmt):
                Path(pathfmt.temppath).write_bytes(b"\xff\xd8\xffimg")
                return True

            ex.items = posts
            with patch.object(extractor, "find", return_value=ex), \
                    patch("requests.Session.send") as send, patch.object(HttpDownloader, "download", side_effect=save):
                media.download(url, self.folder, "gallery-dl", self.components, cookies=jar)
                self.assertEqual(observed, [True])
                self.assertEqual(send.call_count, 2)
                self.assertIn("PRIVATE_MARK", send.call_args_list[0].args[0].headers.get("Cookie", ""))
                self.assertNotIn("Cookie", send.call_args_list[1].args[0].headers)

    def test_native_hls_and_dash_without_network(self):
        ffdir = os.path.dirname(find_executable("ffmpeg") or "")
        if not ffdir or not find_executable("ffprobe"):
            import ffmpeg
            ffdir = str(Path(ffmpeg.FFMPEG_PATH).parent)
        with patch.dict(os.environ, PATH=ffdir + os.pathsep + os.environ["PATH"]):
            components = Components()
            for name in ("ffmpeg", "ffprobe"):
                self.assertEqual(components.local(name)["availability"], "available")
            for ext, fmt in (("m3u8", "hls"), ("mpd", "dash")):
                with self.subTest(fmt):
                    self.manifest(ext, fmt)

    def manifest(self, ext, fmt):
        source = self.folder / (fmt + "-source")
        source.mkdir()
        folder = self.folder / ("媒体 100% %(id)s " + fmt)
        folder.mkdir()
        name = "movie." + ext
        subprocess.run([find_executable("ffmpeg"), "-loglevel", "error", "-f", "lavfi", "-i",
                        "color=blue:s=96x64:r=10:d=1", "-f", "lavfi", "-i",
                        "sine=duration=1", "-c:v", "libx264", "-c:a", "aac", "-f", fmt, name],
                       cwd=source, check=True, timeout=20)
        url = "https://example.org/" + name + "?token=SECRET"

        def local_response(req):
            target = source / Path(urlsplit(req.url).path).name
            data = target.read_bytes()
            mime = ("application/vnd.apple.mpegurl" if fmt == "hls" else "application/dash+xml")
            return Response(io.BytesIO(data), req.url, {
                "Content-Type": mime if target.name == name else "application/octet-stream",
                "Content-Length": str(len(data)),
            })

        # yt-dlp uses a Popen subclass internally. Capture the actual child argv.
        commands = []
        start = subprocess.Popen.__init__

        def record(proc, cmd, *args, **kwargs):
            commands.append(cmd)
            return start(proc, cmd, *args, **kwargs)

        with patch.object(YoutubeDL, "urlopen", side_effect=local_response), \
                patch.object(subprocess.Popen, "__init__", record):
            paths = media.download(url, folder, "yt-dlp", self.components)
        self.assertEqual(paths, [folder / "movie.mp4"])
        media._probe(paths[0], find_executable("ffprobe"), {"video", "audio"})
        self.assertTrue(any("-i" in command for command in commands))
        for cmd in commands:
            self.assertNotIn("SECRET", repr(cmd))
            self.assertNotIn("https://", repr(cmd))
            if "-i" in cmd:
                self.assertEqual(cmd.count("-protocol_whitelist"), cmd.count("-i"))
            if "-show_streams" in cmd or "-show_entries" in cmd:
                self.assertEqual(cmd[cmd.index("-protocol_whitelist") + 1], "file")


if __name__ == "__main__":
    unittest.main()
