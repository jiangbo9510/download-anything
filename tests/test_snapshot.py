import os
import sys
import tempfile
import unittest
from http.client import IncompleteRead
from pathlib import Path
from unittest.mock import patch
from urllib.parse import unquote, urlsplit

from bs4 import BeautifulSoup

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from snapshot import snapshot
from network import NotImage


class SnapshotTests(unittest.TestCase):
    def test_interrupted_asset_and_no_usable_result(self):
        def interrupted(url, kind, directory):
            if "broken" in url:
                raise IncompleteRead(b"partial")
            return self.fetch(url, kind, directory)

        with self.assertRaisesRegex(RuntimeError, "全部失败"):
            self.save('<article><img src="broken.png"></article>', interrupted)
        self.assertFalse(any(self.root.glob("*.html")))
        self.save('<article>text<img src="broken.png"><img src="working.png"></article>', interrupted)
        self.assertEqual([i["status"] for i in self.items], ["failed", "ok"])
        self.assertIn("text", self.md)
        self.assertIn("未保存", self.html)

    def setUp(self):
        self.enterContext(patch.dict(os.environ, DOWNLOAD_ANYTHING_LANG="zh"))
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.calls = []

    def fetch(self, url, kind, directory):
        self.calls.append((url, kind))
        if "fail" in url:
            raise RuntimeError("HTTP 404 " + url)
        data = b"same image" if "dupe" in url else url.encode()
        path = directory / f"文件 {len(self.calls)}.{kind}"
        path.write_bytes(data)
        return path

    def save(self, html, fetch=None, url="https://example.org/article/123"):
        page, article, *self.items = snapshot(html, url, self.root, fetch or self.fetch)
        self.assertEqual((page["kind"], article["path"]), ("page", "article.md"))
        self.page_name = page["path"]
        self.html = (self.root / self.page_name).read_text(encoding="utf-8")
        self.md = (self.root / "article.md").read_text(encoding="utf-8")
        self.soup = BeautifulSoup(self.html, "html.parser")
        for node in self.soup.select("[src], [href]"):
            path = node.get("src") or node["href"]
            self.assertFalse(urlsplit(path).scheme)
            self.assertNotIn("\\", unquote(path))
            self.assertTrue((self.root / unquote(path)).is_file(), path)
            self.assertIn(path, self.md)

    def test_page_name_uses_the_first_available_original_title(self):
        social = '<meta property="og:title" content="Social &amp; News">'
        heading = '<article><h1>第一章 <em>开篇</em></h1><div class="article-content">内容</div></article>'
        for markup, expected in (
                ('<title>新闻 #1 100%20.html</title>' + social + heading, "新闻 #1 100%20.html"),
                ('<title>  </title>' + social + heading, "Social & News.html"),
                (heading, "第一章 开篇.html"),
                ('<title>token=SECRET</title><p>正文</p>', "我的 文章.html"),
                ('<title>CON</title><p>正文</p>', "_CON.html")):
            with self.subTest(expected=expected):
                self.save(markup, url="https://example.org/我的%20文章.htm?token=SECRET#start")
                self.assertEqual(self.page_name, expected)
        self.save("<p>内容</p>", url="https://example.org/?signature=SECRET")
        self.assertEqual(self.page_name, "example.org.html")

    def test_localize_generated_labels_and_errors_only(self):
        def fetch(url, kind, directory):
            if url.endswith("private.png"):
                raise RuntimeError("HTTP 403 拒绝访问")
            return self.fetch(url, kind, directory)

        with patch.dict(os.environ, DOWNLOAD_ANYTHING_LANG="en-US"):
            self.save("""<html lang="zh-Hant"><title>原文標題</title><article>需要登录
                <img src="one.png" alt="原圖"><img src="private.png">
                <video src="clip.mp4"></video><a href="file.pdf">附件</a></article></html>""", fetch)
        self.assertEqual(self.soup.html["lang"], "zh-Hant")
        self.assertEqual(self.items[1]["error"], "HTTP 403 Access denied.")
        self.assertEqual(self.items[0]["path"], "images/文件 1.image")
        for document in (self.html, self.md):
            for phrase in ("原文標題", "需要登录", "原圖", "附件", "Open video", "not saved", "Access denied"):
                self.assertIn(phrase, document)

    def test_language_fallback_does_not_copy_untrusted_markup(self):
        html = '<html lang="en&quot; onload=&quot;bad()"><article>Text<img src="a.png"></article></html>'
        for lang, title, alt in (("en", "Offline snapshot", "Image"), ("zh", "离线快照", "图片")):
            with self.subTest(lang=lang), patch.dict(os.environ, DOWNLOAD_ANYTHING_LANG=lang):
                self.save(html)
                self.assertEqual(self.soup.html.attrs, {"lang": lang})
                self.assertEqual(self.soup.title.string, title)
                self.assertEqual(self.soup.img["alt"], alt)
                self.assertNotIn("onload", self.html)

    def test_chinese_post(self):
        self.save("""
            <title>索引</title><nav><img src="/nav"></nav><article>
            <h1>为什么用 B+ 树</h1><p style="text-align: center">中文正文</p>
            <img src="x.gif" data-src="/dupe.png">
            <img src="/dupe.png#fragment"><img src="/dupe2.png">
            <video src="clip.mp4"></video>
            <video><source src="/hls" type="application/x-mpegURL"></video>
            <script>let p = {"url":"https:\\/\\/cdn.example.org\\/file.mpd?token=SECRET"}</script>
            <a href="/file.pdf">说明书</a><a href="/more">继续阅读</a>
            </article><aside>推荐内容</aside>
        """)
        self.assertCountEqual(self.calls, [
            ("https://example.org/dupe.png", "image"),
            ("https://example.org/dupe2.png", "image"),
            ("https://example.org/article/clip.mp4", "video"),
            ("https://example.org/hls", "hls"),
            ("https://cdn.example.org/file.mpd?token=SECRET", "dash"),
            ("https://example.org/file.pdf", "attachment"),
        ])
        self.assertEqual(len(list((self.root / "images").iterdir())), 1)
        self.assertEqual(len(self.soup.select("video")), 3)
        self.assertNotIn("[[打开", self.md)
        self.assertIn("text-align: center", self.html)
        self.assertIn("中文正文", self.md)
        self.assertNotIn("推荐内容", self.html)
        self.assertNotIn("SECRET", self.html + self.md + str(self.items))

    def test_partial_failure(self):
        self.save("""<main>文章<img src="/ok.png">
                  <video src="/fail.m3u8?token=PRIVATE"></video>
                  <a href="/fail.pdf?key=PRIVATE">附件</a></main>""")
        self.assertEqual([item["status"] for item in self.items], ["ok", "failed", "failed"])
        self.assertIn("HTTP 404", self.html)
        self.assertIn("未保存", self.md)
        self.assertNotIn("PRIVATE", self.html + self.md + str(self.items))
        self.assertEqual(len(self.soup.select("a,video")), 0)

    def test_public_assets_finish_before_verification_including_embedded_media(self):
        events = []

        def fetch(url, kind, directory):
            path = urlsplit(url).path
            events.append(("fetch", path))
            if not path.startswith("/gated/"):
                return self.fetch(url, kind, directory)

            def resume():
                events.append(("resume", path))
                return self.fetch(url, kind, directory)
            return resume

        self.save("""<article>开始<img src="/gated/dupe.jpg" alt="首图">
            <a href="/gated/fail.pdf?token=SECRET">附件甲</a>
            <video src="/gated/film.m3u8"><a href="/fallback.mp4">备用</a></video>
            <img src="/dupe-public.jpg" alt="次图">
            <img src="/gated/dupe.jpg#again" alt="尾图">
            <a href="/gated/fail.pdf?token=SECRET">附件乙</a>
            <script>player({file:'/public.mpd'})</script></article>""", fetch)
        gated = ["/gated/dupe.jpg", "/gated/fail.pdf", "/gated/film.m3u8"]
        self.assertEqual(events, [("fetch", p) for p in gated + ["/dupe-public.jpg", "/public.mpd"]]
                         + [("resume", p) for p in gated])
        self.assertEqual([(i["kind"], i["status"]) for i in self.items],
                         [("image", "ok"), ("attachment", "failed"), ("hls", "ok"),
                          ("image", "ok"), ("dash", "ok")])
        self.assertEqual(self.items[0]["path"], self.items[3]["path"])
        self.assertEqual(len(list((self.root / "images").iterdir())), 1)
        self.assertEqual([t.name for t in self.soup.select("img, video")],
                         ["img", "video", "img", "img", "video"])
        for document in (self.html, self.md):
            offsets = [document.index(t) for t in ("首图", "附件甲未保存", "打开视频", "次图", "尾图", "附件乙未保存")]
            self.assertEqual(offsets, sorted(offsets))
        self.assertNotIn("SECRET", self.html + self.md + str(self.items))

    def test_styles_links_and_forms(self):
        self.save("""<html><head><title>安全</title><base href="https://cdn.example.org/">
            <meta http-equiv=refresh content="0; URL=bad"><script>doBad()</script></head>
            <body onload="doBad()"><form><input value="SECRET"></form>
            <p onclick="doBad()" style="background:url(SECRET)">正文</p><!--SECRET-->
            <a href="javascript:doBad()">继续</a><iframe src="SECRET"></iframe>
            <picture><source srcset="small.jpg 1x, large.jpg 2x"><img src="tiny.jpg"></picture>
            <span>https://example.org/v?token=SECRET</span></body></html>""")
        self.assertEqual(self.calls, [("https://cdn.example.org/large.jpg", "image")])
        for value in ("SECRET", "doBad", "onload", "onclick", "javascript:", "<iframe"):
            self.assertNotIn(value, self.html + self.md)
        self.assertIn("正文", self.md)

    def test_page_with_explicit_player(self):
        self.save("""<article><p>测试</p><video src="movie.m3u8"></video>
                    <script>player({file:'movie.m3u8'})</script></article>""")
        self.assertEqual(self.calls, [("https://example.org/article/movie.m3u8", "hls")])
        self.assertEqual(len(self.soup.select("video")), 1)

    def test_player_alternate_encoding_and_ads(self):
        self.save("""<article>正文
            <div data-config='{"video_h265":{"url":"/same-h265.m3u8"},
                "ad":{"url":"/advert.mp4"},"video":{"url":"/default.m3u8"}}'></div>
            <div data-config='{"video":{},"video_h265":{"url":"/fallback.m3u8"}}'></div>
            <div data-config='{"ads":["/promo.mp4"],"sources":["/other.mpd"]}'></div>
            </article>""")
        self.assertEqual(self.calls, [("https://example.org/default.m3u8", "hls"),
                                      ("https://example.org/fallback.m3u8", "hls"),
                                      ("https://example.org/other.mpd", "dash")])
        self.assertEqual(len(self.soup.select("video")), 3)

    def test_text_only(self):
        self.save("<article><p>只有正文</p></article>")
        self.assertEqual(self.calls, [])
        self.assertIn("只有正文", self.md)

    def test_article_body_custom_loader_and_outer_banners(self):
        self.save("""<article><h1>title</h1><img src="/banner.png" x-image-loader-url="/ad.gif">
          <div class="post-content"><p>body<img z-image-loader-url="/figure.jpeg"></p>
          <div class="post-actions"><img src="/share.png"></div>
          <div data-config='{"video":{"url":"/movie.m3u8"}}'></div></div></article>""")
        self.assertEqual(self.calls, [("https://example.org/figure.jpeg", "image"),
                                      ("https://example.org/movie.m3u8", "hls")])
        self.assertIn("title", self.md)
        self.assertNotIn("banner", self.html)

    def test_anonymous_render_once_for_loader_images_only(self):
        def opaque(url, kind, directory):
            if url.endswith("403.jpg"):
                raise RuntimeError("HTTP 403 拒绝访问")
            raise NotImage("不是图片")
        def visible(url, sources, directory):
            result = {}
            for source in sources:
                file = directory / Path(source).name
                file.write_bytes(source.encode())
                result[source] = file
            return result
        with patch("browser_session.public_images", side_effect=visible) as render:
            self.save("""<article>body<img z-image-loader-url="/one.jpg">
                       <img z-image-loader-url="/two.jpg"><img src="/403.jpg"></article>""", opaque)
        render.assert_called_once()
        self.assertEqual(render.call_args.args[1], ["https://example.org/one.jpg", "https://example.org/two.jpg"])
        self.assertEqual([i["status"] for i in self.items], ["ok", "ok", "failed"])
        self.assertIn("HTTP 403", self.html)
        self.assertEqual(len(self.soup.select("img")), 2)

    def test_technical_post(self):
        self.save("""<header><img src="/logo.png"></header><main><article>
            <h1>为什么选择 B+ 树</h1><div class="article-content">
            <p><img src="https://cdn.example.org/tree.png"></p>
            <pre style="color:#f8f8f2;background-color:#272822"><code class="language-sql">SELECT 1
FROM example</code></pre>
            <h2 id="reference">Reference</h2><ul>
            <li><a href="https://publisher.example.org/book.pdf">技术著作</a></li>
            <li><a href="/appendix.pdf" download>附录</a></li></ul>
            <p><a href="/slides.pdf">讲义</a></p></div></article></main>""")
        self.assertEqual(self.calls, [("https://cdn.example.org/tree.png", "image"),
                                      ("https://example.org/appendix.pdf", "attachment"),
                                      ("https://example.org/slides.pdf", "attachment")])
        self.assertIn("技术著作", self.md)
        self.assertIn("background-color:#272822", self.soup.pre["style"])
        self.assertIn("SELECT 1\nFROM example", self.md)

    def test_untrusted_markdown_and_invalid_images(self):
        self.save("""<article>正文 &lt;img src=x onerror=bad()&gt; [x](javascript:bad)
                  <img src="/ok.jpg" alt="x](javascript:bad)">
                  <img src="javascript:bad"><img src="http://[invalid"></article>""")
        self.assertEqual([i["status"] for i in self.items], ["ok", "failed", "failed"])
        self.assertNotRegex(self.md, r"(?<!\\)\]\(javascript:")
        self.assertNotRegex(self.md, r"(?<!\\)<img src")
        self.assertEqual(len(self.calls), 1)

    def test_no_content(self):
        with self.assertRaises(RuntimeError):
            self.save("<html><title>等待</title><body><script>load()</script></body></html>")
        self.assertFalse(any(self.root.glob("*.html")))

    def test_missing_or_empty_media_is_not_an_offline_link(self):
        def broken(url, kind, directory):
            file = directory / "empty.mp4"
            if "empty" in url:
                file.touch()
            return file
        self.save('<article>article<video src="/missing.mp4"></video>'
                  '<video src="/empty.mp4"></video></article>', broken)
        self.assertTrue(all(item["status"] == "failed" for item in self.items))
        self.assertNotIn('src="videos/', self.html)


if __name__ == "__main__":
    unittest.main()
