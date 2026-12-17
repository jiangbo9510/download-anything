import gzip
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
import zipfile
from contextlib import chdir
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import components as c


class ReleaseRequestTests(unittest.TestCase):
    def test_direct_json_requests_with_and_without_gzip(self):
        payload = b'{"info":{"version":"1.2"}}'
        for encoding, body in [("", payload), ("gzip", gzip.compress(payload))]:
            with self.subTest(encoding=encoding), patch.object(c, "build_opener") as opener:
                response = io.BytesIO(body)
                response.headers = {"Content-Encoding": encoding}
                opener.return_value.open.return_value = response
                self.assertEqual(c._latest("pypi", "yt-dlp", "1.1"), "1.2")
                handler, = opener.call_args.args
                self.assertIsInstance(handler, c.ProxyHandler)
                self.assertEqual(handler.proxies, {})
                request, = opener.return_value.open.call_args.args
                self.assertEqual(request.get_header("Accept-encoding"), "gzip")
                self.assertEqual(opener.return_value.open.call_args.kwargs["timeout"], 2)

    @patch.dict(os.environ, DOWNLOAD_ANYTHING_LANG="zh")
    def test_truncated_gzip_does_not_write_cache(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(c, "build_opener") as opener:
            response = io.BytesIO(gzip.compress(b'{"info":{"version":"1.2"}}')[:-4])
            response.headers = {"Content-Encoding": "gzip"}
            opener.return_value.open.return_value = response
            cache = Path(tmp) / "versions.json"
            result = c._check(("pypi", "yt-dlp", "1.1"), cache, True, c.time.monotonic() + 2)
            self.assertEqual(result, (None, None, "版本服务不可用"))
            self.assertFalse(cache.exists())


class ComponentTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.checks = c.Components(self.root / "cache")
        self.fetch = self.enterContext(patch.object(c, "_fetch", side_effect=AssertionError("unexpected request")))
        self.enterContext(patch.dict(os.environ, PATH=str(self.root)))
        self.outputs = {}
        self.run_command = self.enterContext(patch.object(subprocess, "run", side_effect=self.version))

    def version(self, cmd, **kwargs):
        output, code = self.outputs[Path(cmd[0]).name]
        result = subprocess.CompletedProcess(cmd, code, stdout=output.encode())
        if kwargs.get("check"):
            result.check_returncode()
        return result

    def binary(self, name, output, exit_code=0):
        path = self.root / (name + ".exe" if sys.platform == "win32" else name)
        self.outputs[path.name] = output, exit_code
        path.touch()
        path.chmod(0o755)
        return path

    def test_windows_path_ignores_cwd_and_resolves_quoted_exe(self):
        folder = self.root / "媒体 工具"
        folder.mkdir()
        with chdir(self.root), patch.object(sys, "platform", "win32"):
            self.binary("ffprobe", "ffprobe version 7.1")
            (folder / "ffprobe.cmd").touch()
            os.environ["PATH"] = os.pathsep.join(["", ".", folder.name, f'"{folder}"'])
            self.assertEqual(self.checks.local("ffprobe")["availability"], "missing")
            self.run_command.assert_not_called()
            exe = folder / "ffprobe.exe"
            exe.touch()
            self.assertEqual(c.Components().local("ffprobe")["version"], "7.1")
            self.assertEqual(self.run_command.call_args.args[0], [str(exe), "-version"])

    def test_slow_first_start_gets_extra_time_only_during_installation(self):
        self.binary("ffmpeg", "ffmpeg version 7.1")

        def slow_start(cmd, **kwargs):
            if kwargs["timeout"] < 12:
                raise subprocess.TimeoutExpired(cmd, kwargs["timeout"])
            return self.version(cmd, **kwargs)

        self.run_command.side_effect = slow_start
        self.assertEqual(self.checks.local("ffmpeg", timeout=60)["version"], "7.1")
        self.assertEqual(c.Components().local("ffmpeg")["availability"], "unavailable")
        self.assertEqual([call.kwargs["timeout"] for call in self.run_command.call_args_list], [60, 5])

    @patch.dict(os.environ, DOWNLOAD_ANYTHING_LANG="zh")
    def test_local_only_reuse_unknown_version_and_missing(self):
        path = self.binary("yt-dlp", "2026.10.1")
        self.binary("gallery-dl", "nightly")
        self.binary("ffmpeg", "error", 1)
        self.assertEqual(self.checks.local("yt-dlp")["version"], "2026.10.1")
        self.assertEqual(self.checks.require("yt-dlp"), str(path))
        self.assertEqual(self.checks.require("yt-dlp"), str(path))
        self.run_command.assert_called_once()
        self.assertEqual(self.run_command.call_args.args[0], [str(path), "--version"])
        self.assertTrue(self.checks.require("gallery-dl"))
        with self.assertRaisesRegex(RuntimeError, "音视频合并"):
            self.checks.require("ffmpeg")
        with self.assertRaisesRegex(RuntimeError, "未安装"):
            self.checks.require("ffprobe")
        rows = self.checks.reports(wait=True)
        self.assertEqual([r["availability"] for r in rows], ["available", "available", "unavailable", "missing"])
        self.assertTrue(all(r["status"] == "unknown" for r in rows))
        self.fetch.assert_not_called()

    def test_language_switch_preserves_paths_and_version_cache(self):
        path = self.binary("gallery-dl", "1.0")
        self.fetch.side_effect = [{"info": {"version": "1.1"}}]
        with patch.object(c, "_origin", return_value=("pypi", "gallery-dl", "1.0")):
            for lang, purpose, update, missing in [
                ("zh", "图集下载", "可通过原渠道 pypi 更新 gallery-dl", "未安装"),
                ("en", "downloading galleries", "Update gallery-dl via pypi", "missing from PATH"),
            ]:
                with self.subTest(lang=lang), patch.dict(os.environ, DOWNLOAD_ANYTHING_LANG=lang):
                    checks = c.Components(self.checks.cache)
                    row = checks.doctor()[1]
                    self.assertEqual((row["purpose"], row["reason"]), (purpose, update))
                    self.assertEqual((row["path"], row["status"], row["latest"]), (str(path), "outdated", "1.1"))
                    with self.assertRaisesRegex(RuntimeError, missing):
                        checks.require("ffprobe")
        self.fetch.assert_called_once()

    def test_py_package_versions_and_compatibility(self):
        self.binary("gallery-dl", "1.9.0")
        with patch.object(c, "_origin", return_value=("pypi", "gallery-dl", "1.9.0")):
            for info, status in [
                ({"version": "1.9.0"}, "current"),
                ({"version": "1.10.0"}, "outdated"),
                ({"version": "1.8"}, "unknown"),
                ({"version": "2.0", "yanked": True}, "unknown"),
                ({"version": "2.0", "requires_python": ">=99"}, "unknown"),
                ({"version": "2.0rc2"}, "unknown"),
            ]:
                self.fetch.side_effect = [{"info": info}]
                rows = self.checks.doctor(refresh=True)
                self.assertEqual(len(rows), 4)
                self.assertEqual(rows[1]["status"], status, info)
                self.assertEqual(self.fetch.call_args.args[0], "https://pypi.org/pypi/gallery-dl/json")
        json.dumps(rows)

    def test_wheel_only_matches_recorded_executables(self):
        dist = self.root / "ffmpeg_binaries-1.1.dist-info"
        dist.mkdir()
        (dist / "METADATA").write_text("Name: ffmpeg-binaries\nVersion: 1.1\n")
        names = [self.binary(name, f"{name} version 7.1").name for name in ("ffmpeg", "ffprobe")]
        (dist / "RECORD").write_text("".join(f"{name},,\n" for name in names))
        self.fetch.side_effect = [{"info": {"version": "1.2"}}]
        with patch.object(sys, "path", [str(self.root), *sys.path]):
            rows = self.checks.doctor()
            self.assertEqual(rows[2]["version"], "7.1")
            self.assertEqual(rows[2]["package_version"], "1.1")
            self.assertEqual(rows[3]["status"], "outdated")
            self.assertIsNone(c._origin({"name": "ffmpeg", "path": "/another/ffmpeg"}))
        self.fetch.assert_called_once_with("https://pypi.org/pypi/ffmpeg-binaries/json")

    def test_official_channel_and_formula_branch(self):
        app = self.root / "yt-dlp"
        with zipfile.ZipFile(app, "w") as z:
            z.writestr("yt_dlp/version.py", "ORIGIN = 'yt-dlp/yt-dlp'\nCHANNEL = 'nightly'\n")
        source = c._origin(dict(name="yt-dlp", path=app, version="2026.01.01"))
        self.assertEqual(source[1], "yt-dlp/yt-dlp-nightly-builds")
        self.fetch.side_effect = [{"tag_name": "2026.1.2"}, {"versions": {"stable": "9.1"}, "revision": 0}]
        self.assertEqual(c._latest(*source), "2026.1.2")
        with self.assertRaises(ValueError):
            c._latest("homebrew", "ffmpeg@7", "7.1")

    def test_shared_formula_cache_expiry_refresh_and_corruption(self):
        cellar = self.root / "Cellar/ffmpeg/7.0_2/bin"
        cellar.mkdir(parents=True)
        for name in ("ffmpeg", "ffprobe"):
            path = self.binary(name, f"{name} version 7.0 ")
            path.rename(cellar / path.name)
        os.environ["PATH"] = str(cellar)
        self.fetch.side_effect = None
        self.fetch.return_value = {"versions": {"stable": "7.0"}, "revision": 3}
        with patch.object(c.time, "time", return_value=5000) as now:
            rows = self.checks.doctor()
            self.assertEqual(len(rows), 4)
            self.assertTrue(all(r["latest"] == "7.0_3" and r["status"] == "outdated" for r in rows[2:]))
            self.fetch.assert_called_once()
            self.assertNotIn(str(self.root), self.fetch.call_args.args[0])
            now.return_value += c.TTL - 1
            c.Components(self.checks.cache).doctor()
            self.assertEqual(self.fetch.call_count, 1)
            now.return_value += 1
            c.Components(self.checks.cache).doctor()
            self.assertEqual(self.fetch.call_count, 2)
            self.checks.doctor(refresh=True)
            self.assertEqual(self.fetch.call_count, 3)
            next(self.checks.cache.glob("*.json")).write_text("broken")
            c.Components(self.checks.cache).doctor()
            self.assertEqual(self.fetch.call_count, 4)
            with patch.object(c, "_origin", return_value=("homebrew", "ffmpeg", "7.0_3")):
                self.assertEqual(c.Components(self.checks.cache).doctor()[2]["status"], "current")
            self.assertEqual(self.fetch.call_count, 5)

    @patch.dict(os.environ, DOWNLOAD_ANYTHING_LANG="zh")
    def test_timeout_and_rate_limit_do_not_block_or_cache(self):
        self.binary("gallery-dl", "1.0")
        release = threading.Event()

        def wait_for_release(url):
            release.wait(2)
            return {"info": {"version": "1.1"}}

        self.fetch.side_effect = wait_for_release
        with patch.object(c, "_origin", return_value=("pypi", "gallery-dl", "1.0")), patch.object(c, "TIMEOUT", 0.05):
            self.checks.require("gallery-dl")
            self.assertIn("尚未完成", self.checks.reports()[0]["reason"])
            self.assertIn("超时", self.checks.reports(wait=True)[0]["reason"])
            release.set()
            next(iter(self.checks._jobs.values()))[1].result(timeout=1)
            self.fetch.side_effect = HTTPError("https://example.invalid", 429, "", {}, None)
            rows = c.Components(self.checks.cache).doctor()
            self.assertIn("429", rows[1]["reason"])
            self.assertFalse(list(self.checks.cache.glob("*.json")))


if __name__ == "__main__":
    unittest.main()
