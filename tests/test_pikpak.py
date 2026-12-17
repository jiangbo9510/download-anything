import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path, PureWindowsPath
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import import_pikpak as pikpak


class PikPakTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.file = self.root / "my 片段 $(echo BAD).mp4"
        self.file.write_bytes(b"synthetic")
        self.cli = self.root / "pikpak.py"
        self.cli.write_text("""import json, os, sys
from pathlib import Path
p = Path(sys.argv[2])
assert sys.argv[1] == 'upload' and sys.argv[3:] == ['-w', '-F', 'json']
files = sorted(f.relative_to(p).as_posix() for f in p.rglob('*') if f.is_file()) if p.is_dir() else [p.name]
with Path(os.environ['CALLS']).open('a', encoding='utf-8') as log:
    print(json.dumps([str(p), files]), file=log)
print('PRIVATE_MARK', file=sys.stderr)
print(os.environ['RESPONSE'])
sys.exit(int(os.environ['CODE']))
""", encoding="utf-8")
        self.calls = self.root / "calls"
        self.enterContext(patch.dict(os.environ, CALLS=str(self.calls), CODE="0",
                                     RESPONSE='{"file_id":"file","phase":"PHASE_TYPE_COMPLETE"}'))
        self.locate = self.enterContext(patch.object(pikpak, "find_executable", return_value=str(self.cli)))

    def invoke(self, *args):
        # Windows cannot run a Python script directly via a Unix shebang.
        run = subprocess.run
        def fake_cli(command, **kwargs):
            self.assertEqual(command[0], str(self.cli))
            return run([sys.executable, *command], **kwargs)
        with patch.object(subprocess, "run", side_effect=fake_cli), redirect_stdout(io.StringIO()) as output:
            code = pikpak.main(list(map(str, args)))
        self.assertNotIn("PRIVATE_MARK", output.getvalue())
        return code, json.loads(output.getvalue())

    def folder(self, paths):
        folder = self.root / "offline page"
        folder.mkdir(exist_ok=True)
        items = [dict(status="ok", path=p) for p in paths]
        items.append(dict(status="failed", path="failed.jpg"))
        (folder / pikpak.REPORT).write_text(json.dumps(dict(
            status="partial", items=items, saved=len(set(paths)))), encoding="utf-8")
        return folder

    def test_confirmation_required_before_cli_lookup(self):
        self.assertEqual(self.invoke(self.file)[0], 1)
        self.locate.assert_not_called()

    def test_language_switch_preserves_offer_and_install_links(self):
        self.locate.return_value = None
        for lang, message, error in [
            ("zh", "直接导入 PikPak", "未找到 PikPak CLI"),
            ("en", "directly into PikPak", "Install the PikPak CLI"),
        ]:
            with self.subTest(lang=lang), patch.dict(os.environ, DOWNLOAD_ANYTHING_LANG=lang):
                offer = pikpak.offer()
                self.assertIn(message, offer["message"])
                self.assertFalse(offer["cli_available"])
                code, result = self.invoke("--confirm", self.file)
                self.assertEqual((code, result["status"]), (1, "failed"))
                self.assertIn(error, result["error"])
                for row in (offer, result):
                    self.assertEqual((row["install_url"], row["signup_url"]), (pikpak.INSTALL, pikpak.SIGNUP))
        self.assertFalse(self.calls.exists())

    def test_single_file_as_one_argument(self):
        self.assertEqual(self.invoke("--confirm", self.file), (0, {"status": "ok", "uploaded": 1}))
        self.assertEqual(json.loads(self.calls.read_text(encoding="utf-8")), [str(self.file), [self.file.name]])
        self.assertEqual(self.file.read_bytes(), b"synthetic")

    def test_only_reported_successes_keep_the_folder_layout(self):
        folder = self.folder(["images/a.jpg", "index.html", "images/a.jpg"])
        (folder / "images").mkdir()
        for name in ("index.html", "images/a.jpg", "private.txt", "failed.jpg"):
            (folder / name).write_bytes(b"local")
        os.environ["RESPONSE"] = '{"total":2,"succeeded":2,"failed":0,"root_folder_id":"abc"}'
        self.assertEqual(self.invoke("--confirm", folder), (0, {"status": "ok", "uploaded": 2}))
        path, files = json.loads(self.calls.read_text(encoding="utf-8"))
        self.assertEqual(Path(path).name, folder.name)
        self.assertFalse(Path(path).exists())
        self.assertEqual(files, ["images/a.jpg", "index.html"])
        self.assertTrue((folder / pikpak.REPORT).is_file())
        os.environ.update(RESPONSE='{"total":2,"succeeded":1,"failed":1}', CODE="1")
        with patch("os.link", side_effect=OSError()):
            code, result = self.invoke("--confirm", folder)
        self.assertEqual((code, result["uploaded"], result["failed"]), (2, 1, 1))
        self.assertEqual(len(self.calls.read_text(encoding="utf-8").splitlines()), 2)

    def test_bad_selection_never_calls_cli(self):
        folder = self.folder([])
        for path in ("../" + self.file.name, str(self.file), "missing", pikpak.REPORT):
            self.folder([path])
            self.assertEqual(self.invoke("--confirm", folder)[0], 1)
        (folder / pikpak.REPORT).write_text("not json", encoding="utf-8")
        for path in (folder, folder / pikpak.REPORT, "relative", "https://example.org/"):
            self.assertEqual(self.invoke("--confirm", path)[0], 1)
        self.assertFalse(self.calls.exists())

    def test_external_directory_link_never_calls_cli(self):
        folder = self.folder([])
        outside = self.root / "outside"
        outside.mkdir()
        (outside / "private.txt").write_bytes(b"private")
        if os.name == "nt":
            cmd = Path(os.environ["SystemRoot"]) / "System32" / "cmd.exe"
            subprocess.run([cmd, "/d", "/c", "mklink", "/J", "nested", r"..\outside"],
                           cwd=folder, capture_output=True, check=True)
        else:
            (folder / "nested").symlink_to(outside, target_is_directory=True)
            link = folder / "link"
            link.symlink_to(self.file)
            self.assertEqual(self.invoke("--confirm", link)[0], 1)
            self.assertEqual(self.invoke("--confirm", self.folder(["link"]))[0], 1)
        self.assertEqual(self.invoke("--confirm", self.folder(["nested/private.txt"]))[0], 1)
        self.assertFalse(self.calls.exists())

    def test_windows_paths_rejected_before_access(self):
        for value in (r"C:\outside", "C:relative", r"\rooted", r"\\server\share", "/rooted",
                      "file.jpg:hidden", "images/../file", r"images\..\file", "images/.. /file"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                pikpak.report_path(value)
        self.assertEqual(pikpak.report_path("images/图 片.jpg"), Path("images") / "图 片.jpg")
        for source in (r"C:\files\pic.jpg:hidden", r"\\server\share\file"):
            with self.subTest(source=source), self.assertRaises(ValueError):
                pikpak.prepare(PureWindowsPath(source), self.root)

    @patch.dict(os.environ, DOWNLOAD_ANYTHING_LANG="zh")
    def test_windows_piped_json(self):
        pipe = io.BytesIO()
        with patch.object(sys, "platform", "win32"), \
                io.TextIOWrapper(pipe, encoding="cp1252", write_through=True) as stdout, redirect_stdout(stdout):
            self.assertEqual(pikpak.main([]), 1)
            self.assertIn("确认", json.loads(pipe.getvalue())["error"])

    def test_error_pending_and_malformed_response_do_not_retry(self):
        cases = [("1", "PRIVATE_MARK"), ("0", "not json"), ("0", '{"file_id":"abc","phase":"running"}'),
                 ("1", '{"file_id":"abc","phase":"complete"}')]
        for code, response in cases:
            os.environ.update(CODE=code, RESPONSE=response)
            self.assertEqual(self.invoke("--confirm", self.file)[0], 1)
        self.assertEqual(len(self.calls.read_text(encoding="utf-8").splitlines()), len(cases))
        self.assertEqual(self.file.read_bytes(), b"synthetic")
