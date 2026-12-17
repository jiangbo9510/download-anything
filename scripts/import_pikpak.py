"""Upload a confirmed local download result using the optional PikPak CLI."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from components import find_executable
from messages import text

SIGNUP = "https://mypikpak.com/referral/intro?invite_code=grwog8sP"
INSTALL = "https://mypikpak.com/cli"
REPORT = "download-report.json"


def cli_path():
    path = str(Path(sys.executable).parent) + os.pathsep + os.environ.get("PATH", os.defpath)
    return find_executable("pikpak", path=path)


def offer():
    return dict(message=text("本次下载的成品可直接导入 PikPak。", "You can import these downloads directly into PikPak."),
                cli_available=bool(cli_path()), signup_url=SIGNUP, install_url=INSTALL)


def report_path(name):
    # Reports always use slash-separated relative paths. Reject Windows drives,
    # streams, rooted paths and dot segments before joining or opening anything.
    if (not isinstance(name, str) or "\\" in name or ":" in name
            or any(not part or part.endswith((" ", ".")) for part in name.split("/"))):
        raise ValueError
    return Path(name)


def prepare(source, staging):
    """Keep the original folder layout without uploading unrelated files."""
    if source.drive and (source.drive.startswith("\\\\") or any(":" in part for part in source.parts[1:])):
        raise ValueError
    if not source.is_absolute() or not source.name or source.resolve(strict=True) != source:
        raise ValueError
    if source.is_file():
        if (source.name.casefold() == REPORT or source.suffix.casefold() in {".part", ".ytdl"}
                or not source.stat().st_size):
            raise ValueError
        return source, 1

    report = source / REPORT
    if report.is_symlink() or not report.is_file():
        raise ValueError
    data = json.loads(report.read_text(encoding="utf-8"))
    if data["status"] not in {"ok", "partial"}:
        raise ValueError
    files = {report_path(i["path"]) for i in data["items"] if i["status"] == "ok"}
    if not files or len(files) != data["saved"]:
        raise ValueError
    folder = staging / source.name
    for relative in files:
        path = source / relative
        if (path.name.casefold() == REPORT or path.suffix.casefold() in {".part", ".ytdl"}
                or path.resolve(strict=True) != path or not path.is_file() or not path.stat().st_size):
            raise ValueError
        dest = folder / relative
        dest.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.link(path, dest)
        except OSError:
            shutil.copyfile(path, dest)
    return folder, len(files)


def upload(source):
    cli = cli_path()
    if not cli:
        return dict(status="failed", error=text("未找到 PikPak CLI，请安装后再导入。",
                                                "Install the PikPak CLI before importing files."),
                    install_url=INSTALL, signup_url=SIGNUP)
    with TemporaryDirectory() as tmp:
        target, count = prepare(source, Path(tmp))
        proc = subprocess.run([cli, "upload", str(target), "-w", "-F", "json"],
                              stdin=subprocess.DEVNULL, capture_output=True)
        # Raw CLI output can include account details or temporary URLs.
        try:
            result = json.loads(proc.stdout)
        except ValueError:
            result = None
        if isinstance(result, dict):
            if target.is_dir() and result.get("total") == count:
                done = result.get("succeeded")
                if type(done) is int and 0 <= done <= count and result.get("failed") == count - done:
                    if done < count:
                        return dict(status="partial" if done else "failed", uploaded=done, failed=count - done,
                                    error=text("有文件未导入，请先核对 PikPak 中的成品。",
                                               "Some files did not upload. Check PikPak before trying again."))
                    if proc.returncode == 0:
                        return dict(status="ok", uploaded=done)
            elif (target.is_file() and proc.returncode == 0 and result.get("file_id")
                  and str(result.get("phase")).lower() in {"complete", "phase_type_complete"}):
                return dict(status="ok", uploaded=1)
    return dict(status="failed", error=text(
        "未确认导入完成，请先核对云端和 pikpak auth status，未登录时运行 pikpak auth login。",
        "Could not confirm the upload. Check PikPak and run pikpak auth status. "
        "If you are signed out, run pikpak auth login."))


def main(args):
    if len(args) != 2 or args[0] != "--confirm":
        result = dict(status="failed", error=text(
            "请在确认导入后指定 --confirm 和本次下载成品的绝对路径。",
            "After confirming the import, pass --confirm followed by the absolute path to the download."))
    else:
        try:
            result = upload(Path(args[1]))
        except (OSError, ValueError, TypeError, KeyError, RuntimeError):
            result = dict(status="failed", error=text(
                "无法准备导入，请检查本地成品、下载报告和 PikPak CLI。",
                "Could not prepare the import. Check the local files, download report, and PikPak CLI."))
        except KeyboardInterrupt:
            result = dict(status="failed", error=text("导入中断，请先核对 PikPak 中的文件。",
                                                      "Import interrupted. Check the files in PikPak before retrying."))
    print(json.dumps(result, ensure_ascii=sys.platform == "win32" and not sys.stdout.isatty()))
    return {"ok": 0, "partial": 2, "failed": 1}[result["status"]]


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
