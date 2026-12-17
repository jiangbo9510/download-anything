"""Exercise the README commands offline. Only application calls and the web are stubbed on Windows."""
import hashlib
import os
import re
import shutil
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
POWERSHELL = shutil.which("pwsh") or shutil.which("powershell.exe")
CLIENTS = {"codex": ".agents/skills", "claude-code": ".claude/skills",
           "antigravity": ".gemini/config/skills", "cursor": ".cursor/skills"}

STUBS = r"""
$ErrorActionPreference = 'Stop'
$env:PATH = Join-Path $env:USERPROFILE 'bin'
function Invoke-RestMethod($Uri, [switch]$UseBasicParsing, $ErrorAction) {
    if ($Uri -ne 'https://raw.githubusercontent.com/jiangbo9510/download-anything/main/install.ps1') { throw 'URL' }
    Get-Content -LiteralPath ./install.ps1 -Raw
}
function Invoke-WebRequest($Uri, $OutFile, [switch]$UseBasicParsing) {
    if ($env:FAIL_WEB) { throw 'offline' }
    if ($Uri -like '*/uv-x86_64-pc-windows-msvc.zip') {
        Copy-Item -LiteralPath ./uv.zip -Destination $OutFile
    } elseif ($Uri -eq 'https://github.com/jiangbo9510/download-anything/archive/refs/heads/main.zip') {
        Copy-Item -LiteralPath ./fixture.zip -Destination $OutFile
    } else { throw 'URL' }
}
function Invoke-Stub($program) {
    $global:LASTEXITCODE = 0
    $dir = $env:EXPECTED_VENV
    if (-not $dir) { $dir = Join-Path $env:USERPROFILE '.agents/skills/download-anything/.venv' }
    if ($args[0] -eq 'venv' -or $args[2] -eq 'venv') {
        if ($args[3] -ne $dir) { throw 'venv path' }
        $null = New-Item -ItemType File -Path (Join-Path $dir 'Scripts/python.exe') -Force
    } elseif ($args -contains 'install' -and $args -contains '-r') {
        Copy-Item -LiteralPath $args[-1] -Destination (Join-Path $env:USERPROFILE 'deps.txt') -Force
        if ($env:FAIL_PIP) { $global:LASTEXITCODE = 1 }
    } elseif ($args[2] -eq 'playwright') {
        if ($env:PLAYWRIGHT_BROWSERS_PATH -ne (Join-Path $dir 'renderer')) { throw 'renderer path' }
    } elseif ($args[1] -eq '-c') {
        if ($args[2] -like '*components.local*') {
            if ($args[2] -notlike '*components.local(name, timeout=60)*') { throw 'preflight timeout' }
            if ($env:FAIL_CHECK) { $global:LASTEXITCODE = 1 }
        }
    } else { throw "Unexpected arguments $args" }
}
"""


def commands(path):
    return re.findall(r"`(\.\\install\.ps1[^`\n]*)`\n\n```powershell\n([^\n]+)\n```",
                      (ROOT / path).read_text(encoding="utf-8"))


@unittest.skipUnless(POWERSHELL, "PowerShell required")
class PowerShellTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.home = self.root / "本地 user"
        self.bin = self.home / "bin"
        self.bin.mkdir(parents=True)
        self.tool("uv")
        self.skill = self.home / CLIENTS["codex"] / "download-anything"
        script = (ROOT / "install.ps1").read_text(encoding="ascii")
        if os.name != "nt":
            # PowerShell on Unix has symbolic links instead of NTFS junctions.
            script = script.replace("[Environment]::OSVersion.Platform -eq 'Win32NT'", "$true")
            script = script.replace("'Junction'", "'SymbolicLink'")
        script = re.sub(r"& (\$(?:Program|python|candidate))\b", r"Invoke-Stub \1", script)
        (self.root / "install.ps1").write_text(script, encoding="ascii")
        with zipfile.ZipFile(self.root / "fixture.zip", "w") as archive:
            for file in ["SKILL.md", "docs/requirements.md", "agents/openai.yaml",
                         *(p.relative_to(ROOT) for p in (ROOT / "scripts").glob("*.py"))]:
                dest = self.root / file
                dest.parent.mkdir(exist_ok=True)
                shutil.copyfile(ROOT / file, dest)
                archive.write(dest, Path("download-anything-main") / file)

    def tool(self, name):
        path = self.bin / (name + ".exe")
        path.touch()
        path.chmod(0o755)

    def install(self, command, error=None, **options):
        env = dict(os.environ, HOME=str(self.home), USERPROFILE=str(self.home), TMPDIR=str(self.root),
                   TEMP=str(self.root), TMP=str(self.root), POWERSHELL_TELEMETRY_OPTOUT="1", **options)
        result = subprocess.run([POWERSHELL, "-NoProfile", "-NonInteractive", "-Command", STUBS + command],
                                env=env, cwd=self.root, capture_output=True, timeout=40)
        output = (result.stdout + result.stderr).decode(errors="replace")
        self.assertEqual(result.returncode == 0, error is None, output)
        if error:
            self.assertIn(error, output)
        self.assertFalse(list(self.root.glob("download-anything-*")))

    def test_readmes_and_upgrade(self):
        pairs = commands("README.md")
        self.assertEqual(pairs, commands("docs/README.zh-CN.md"))
        self.assertEqual(len(pairs), 5)
        for target, (local, remote) in zip([*CLIENTS, "all"], pairs):
            with self.subTest(target=target):
                self.assertTrue(remote.endswith(" -Target " + target))
                self.assertEqual(local, r".\install.ps1" + ("" if target == "all" else " " + target))
                for command in (local, remote):
                    self.install(command)
                    self.assertEqual((self.skill / "SKILL.md").read_bytes(), (ROOT / "SKILL.md").read_bytes())
                    self.assertEqual((self.skill / "requirements.txt").read_bytes(), (ROOT / "docs/requirements.md").read_bytes())
                    for name, folder in CLIENTS.items():
                        path = self.home / folder / "download-anything"
                        if name in ("codex", target) or target == "all":
                            self.assertTrue(path.samefile(self.skill))
                        else:
                            self.assertFalse(path.exists())
                    (self.skill / "SKILL.md").write_text("outdated", encoding="utf-8")
                shutil.rmtree(self.home / ".agents")
                for folder in (".claude", ".gemini", ".cursor"):
                    if (self.home / folder).exists():
                        shutil.rmtree(self.home / folder)

    def test_bootstrap_verifies_archive_before_using_uv(self):
        (self.bin / "uv.exe").unlink()
        archive = self.root / "uv.zip"
        with zipfile.ZipFile(archive, "w") as tmp:
            tmp.writestr("uv.exe", b"test only")
        self.install(r".\install.ps1", error="SHA-256")
        self.assertFalse(self.skill.exists())
        script = self.root / "install.ps1"
        checksum = hashlib.sha256(archive.read_bytes()).hexdigest()
        script.write_text(re.sub("[a-f0-9]{64}", checksum, script.read_text(encoding="ascii")), encoding="ascii")
        self.install(r".\install.ps1")
        self.assertTrue((self.skill / ".venv/Scripts/python.exe").is_file())

    def test_local_runtime_does_not_register_or_replace_the_skill(self):
        self.skill.mkdir(parents=True)
        for name in ("install.ps1", "SKILL.md"):
            shutil.copyfile(self.root / name, self.skill / name)
        for name in ("scripts", "agents", "docs"):
            shutil.copytree(self.root / name, self.skill / name)
        before = {p: p.read_bytes() for p in self.skill.rglob("*") if p.is_file()}
        self.install(f"& '{self.skill / 'install.ps1'}' runtime", FAIL_WEB="1")
        self.assertTrue((self.skill / ".venv/Scripts/python.exe").is_file())
        self.assertEqual((self.home / "deps.txt").read_bytes(), (self.skill / "docs/requirements.md").read_bytes())
        self.assertFalse((self.skill / "requirements.txt").exists())
        for folder in (".claude", ".gemini", ".cursor"):
            self.assertFalse((self.home / folder).exists())
        link = self.home / "client"
        link_type = "Junction" if os.name == "nt" else "SymbolicLink"
        self.install(f"New-Item -ItemType {link_type} -Path '{link}' -Value '{self.skill}'\n"
                     f"& '{link / 'install.ps1'}' runtime")
        self.assertTrue(link.samefile(self.skill))
        self.assertEqual(before, {p: p.read_bytes() for p in self.skill.rglob("*")
                                  if p.is_file() and ".venv" not in p.parts})
        self.install(r".\install.ps1 codex", error="unmanaged")

    def test_project_runtime_preserves_other_installations(self):
        self.skill.mkdir(parents=True)
        venv = self.root / ".venv"
        self.install(r".\install.ps1 runtime", EXPECTED_VENV=str(venv), FAIL_CHECK="1", error="failed with exit code")
        self.install(r".\install.ps1 runtime", EXPECTED_VENV=str(venv))
        self.assertTrue((venv / "Scripts/python.exe").is_file())
        self.assertFalse((self.root / ".installed-by-download-anything").exists())
        self.assertEqual(list(self.skill.iterdir()), [])

    def test_runtime_rejects_remote_script_or_linked_environment(self):
        self.install(r"& ([scriptblock]::Create((Get-Content .\install.ps1 -Raw))) runtime",
                     error="local copy", FAIL_WEB="1")
        link_type = "Junction" if os.name == "nt" else "SymbolicLink"
        self.install(f"New-Item -ItemType {link_type} -Path ./.venv -Value '{self.bin}'\n"
                     r".\install.ps1 runtime", error="existing link")
        self.assertFalse((self.home / "deps.txt").exists())
        self.assertFalse(self.skill.exists())
        self.assertFalse((self.bin / "Scripts").exists())

    def test_invalid_or_failed_install(self):
        for args in ("unknown", "codex cursor"):
            self.install(r".\install.ps1 " + args, error="")
        self.install(commands("README.md")[0][1], error="offline", FAIL_WEB="1")
        self.assertFalse(self.skill.exists())
        (self.bin / "uv.exe").unlink()
        self.tool("python")
        self.install(r".\install.ps1", error="failed with exit code", FAIL_PIP="1")
        self.assertFalse((self.skill / "SKILL.md").exists())
        self.assertIn("ffmpeg-binaries", (self.home / "deps.txt").read_text())
        self.tool("ffmpeg")
        self.tool("ffprobe")
        self.install(r".\install.ps1", error="failed with exit code", FAIL_CHECK="1")
        self.assertFalse((self.home / ".claude").exists())
        self.install(r".\install.ps1")
        self.assertNotIn("ffmpeg-binaries", (self.home / "deps.txt").read_text())

    def test_preserve_unmanaged_and_misdirected_entries(self):
        self.skill.mkdir(parents=True)
        self.install(r".\install.ps1", error="unmanaged")
        self.skill.rmdir()
        cursor = self.home / CLIENTS["cursor"] / "download-anything"
        cursor.parent.mkdir(parents=True)
        link_type = "Junction" if os.name == "nt" else "SymbolicLink"
        self.install(f"New-Item -ItemType {link_type} -Path '{cursor}' -Value '{self.bin}'\n"
                     r".\install.ps1", error="Refusing to overwrite")
        self.assertFalse(self.skill.exists())
        self.install(r".\install.ps1 codex")
        self.assertTrue(cursor.samefile(self.bin))
        (self.skill / "SKILL.md").unlink()
        os.link(self.home / "deps.txt", self.skill / "SKILL.md")
        self.install(r".\install.ps1 codex", error="existing link")
        self.assertIn("ffmpeg-binaries", (self.home / "deps.txt").read_text())
