import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


@unittest.skipIf(os.name == "nt", "POSIX shell installer")
class InstallTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve() / "test home"
        self.bin = self.home / "bin"
        self.bin.mkdir(parents=True)
        self.skill = self.home / ".agents/skills/download-anything"
        self.links = [self.home / p / "download-anything" for p in (
            ".claude/skills", ".gemini/config/skills", ".cursor/skills")]
        self.env = dict(HOME=str(self.home), PATH=str(self.bin), TMPDIR=temp.name, FIXTURE=str(ROOT))
        for name in ("cp", "mkdir", "touch", "ln", "mktemp", "rm", "dirname", "readlink", "sed"):
            (self.bin / name).symlink_to(shutil.which(name))
        self.command("uv", """
if [ "$1" = venv ]; then
    mkdir -p "$4/bin"
    cp "$HOME/bin/python" "$4/bin/python"
else
    [ "$1 $2 $3" = "pip install --python" ]
    [ "$4" = "$HOME/.agents/skills/download-anything/.venv/bin/python" ]
    [ "$5 $6" = "--upgrade -r" ]
    cp "$7" "$HOME/installed.txt"
    [ -z "$FAIL_PIP" ]
fi""")
        self.command("python", """
if [ "$3" = playwright ]; then
    [ "$PLAYWRIGHT_BROWSERS_PATH" = "$HOME/.agents/skills/download-anything/.venv/renderer" ]
    [ "$4 $5 $6" = "install --only-shell chromium" ]
    touch "$HOME/headless"
    exit 0
fi
if [ "$3 $4" = "pip --version" ]; then exit 0; fi
if [ "$2" = -m ]; then
    cp "$7" "$HOME/installed.txt"
else
    [ "$2" = -c ]
    touch "$HOME/preflight"
fi""")

    def command(self, name, content):
        executable = self.bin / name
        executable.write_text("#!/bin/sh\nset -e\n" + content + "\n")
        executable.chmod(0o755)

    def install(self, *targets, stdin=None, success=True, root=None):
        command = [str(ROOT / "install.sh")] if stdin is None else ["/bin/sh", "-s", "--"]
        if root:
            command = ["/bin/sh", str(root / "install.sh")]
        result = subprocess.run([*command, *targets], env=self.env, cwd=self.home, input=stdin,
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode == 0, success, result.stderr)
        return result

    def test_market_runtime_only_uses_the_installed_copy(self):
        self.skill.mkdir(parents=True)
        for name in ("SKILL.md", "install.sh", "docs/requirements.md", "agents/openai.yaml",
                     "scripts/download.py", "scripts/messages.py"):
            (self.skill / name).parent.mkdir(exist_ok=True)
            shutil.copyfile(ROOT / name, self.skill / name)
        (self.skill / "SKILL.md").write_text("market copy")
        for _ in range(2):
            self.install("runtime", root=self.skill)
        self.assertTrue((self.skill / ".venv/bin/python").is_file())
        self.assertEqual((self.home / "installed.txt").read_bytes(), (ROOT / "docs/requirements.md").read_bytes())
        self.assertFalse((self.skill / "requirements.txt").exists())
        self.assertTrue((self.home / "preflight").is_file())
        self.assertTrue((self.home / "headless").is_file())
        self.assertFalse((self.skill / ".installed-by-download-anything").exists())
        self.assertFalse(any(link.parent.exists() for link in self.links))
        self.install("codex", success=False)
        self.assertEqual((self.skill / "SKILL.md").read_text(), "market copy")
        (self.skill / ".venv/renderer").symlink_to(self.home)
        self.install("runtime", root=self.skill, success=False)

    def test_select_clients_without_changing_other_entries(self):
        claude, antigravity, cursor = self.links
        self.install("codex")
        self.assertTrue((self.skill / "SKILL.md").is_file())
        for link in self.links:
            self.assertFalse(link.parent.exists())
        cursor.mkdir(parents=True)
        self.install("claude-code")
        self.install("claude-code")
        self.assertTrue(claude.samefile(self.skill))
        self.assertFalse(antigravity.parent.exists())
        self.install("antigravity")
        self.assertTrue(claude.samefile(self.skill))
        self.assertTrue(antigravity.samefile(self.skill))
        self.install("cursor", success=False)
        self.assertEqual(list(cursor.iterdir()), [])
        self.assertFalse(cursor.is_symlink())

    def test_unknown_or_extra_target_fails_before_clone_or_install(self):
        self.command("git", 'touch "$HOME/cloned"')
        self.install("runtime", stdin=(ROOT / "install.sh").read_text(), success=False)
        for args in [("unknown",), ("",), ("cursor", "codex")]:
            self.install(*args, stdin=(ROOT / "install.sh").read_text(), success=False)
            self.install(*args, success=False)
        self.assertFalse((self.home / "cloned").exists())
        self.assertFalse(self.skill.exists())

    def test_install_and_upgrade_one_copy(self):
        self.command("node", "exit 0")
        self.command("pikpak", "exit 99")
        self.install()
        self.assertTrue((self.skill / ".venv/bin/node").samefile(self.bin / "node"))
        self.assertTrue((self.skill / ".venv/bin/pikpak").samefile(self.bin / "pikpak"))
        self.assertTrue((self.skill / "scripts/import_pikpak.py").is_file())
        self.assertEqual((ROOT / "requirements.txt").read_text().strip(), "-r docs/requirements.md")
        self.assertEqual((self.skill / "requirements.txt").read_bytes(), (ROOT / "docs/requirements.md").read_bytes())
        self.assertIn("ffmpeg-binaries", (self.home / "installed.txt").read_text())
        self.assertTrue((self.home / "preflight").is_file())
        self.assertTrue((self.home / "headless").is_file())
        for link in self.links:
            self.assertTrue(link.is_symlink())
            self.assertTrue((link / ".venv/bin/python").samefile(self.skill / ".venv/bin/python"))
        self.assertFalse((self.skill / ".git").exists())
        (self.skill / "SKILL.md").write_text("old version")
        (self.skill / "local.txt").write_text("keep")
        self.install()
        self.assertEqual((self.skill / "SKILL.md").read_bytes(), (ROOT / "SKILL.md").read_bytes())
        self.assertEqual((self.skill / "local.txt").read_text(), "keep")

    def test_python_fallback_and_system_ffmpeg(self):
        (self.bin / "uv").unlink()
        for name in ("ffmpeg", "ffprobe"):
            self.command(name, "exit 0")
        self.command("python3", """
if [ "$2" = -m ]; then
    [ "$3" = venv ]
    mkdir -p "$4/bin"
    cp "$HOME/bin/python" "$4/bin/python"
fi""")
        self.install()
        deps = (self.home / "installed.txt").read_text()
        self.assertNotIn("ffmpeg-binaries", deps)
        self.assertIn("gallery-dl", deps)
        for name in ("ffmpeg", "ffprobe"):
            self.assertTrue((self.skill / ".venv/bin" / name).samefile(self.bin / name))

    def test_existing_unmanaged_directories_or_links_are_preserved(self):
        for dest in (self.skill, *self.links):
            dest.mkdir(parents=True)
            self.install(success=False)
            self.assertEqual(list(dest.iterdir()), [])
            dest.rmdir()
            dest.symlink_to(self.home / "missing")
            self.install(success=False)
            self.assertTrue(dest.is_symlink())
            dest.unlink()
        self.assertFalse((self.home / "installed.txt").exists())

    def test_failed_install_is_retryable_but_not_discoverable(self):
        self.env["FAIL_PIP"] = "1"
        self.install(success=False)
        self.assertFalse((self.skill / "SKILL.md").exists())
        self.assertFalse(any(link.is_symlink() for link in self.links))
        del self.env["FAIL_PIP"]
        self.install()
        self.assertTrue((self.skill / "SKILL.md").exists())

    def test_pipe_requires_complete_script_and_successful_clone(self):
        script = (ROOT / "install.sh").read_text()
        self.command("git", "exit 12")
        self.install(stdin=script[:len(script) // 2], success=False)
        self.install(stdin=script, success=False)
        self.assertFalse(self.skill.exists())
        self.command("git", """
[ "$1" = clone ]
[ "$7" = https://github.com/jiangbo9510/download-anything.git ]
mkdir -p "$8"
cp -R "$FIXTURE/SKILL.md" "$FIXTURE/agents" "$FIXTURE/scripts" "$FIXTURE/docs" "$8/"
""")
        self.install("cursor", stdin=script)
        self.assertTrue((self.skill / "scripts/download.py").is_file())
        self.assertTrue(self.links[2].samefile(self.skill))
        self.assertFalse(self.links[0].parent.exists())
        self.assertFalse(self.links[1].parent.exists())
        self.install("all", stdin=script)
        self.assertTrue(all(link.samefile(self.skill) for link in self.links))
        self.assertEqual(list(self.home.parent.glob("download-anything.*")), [])
