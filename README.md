# download-anything

[简体中文](docs/README.zh-CN.md)

Save a video, gallery, file, or offline article from one link in **Codex, Claude Code, Antigravity, or Cursor**. Keep the result on your device or ask the agent to import it into PikPak.

## One-command install

### Windows 10/11 x64 · PowerShell

Choose one command in Windows PowerShell 5.1 or PowerShell 7. The installer runs in your local NTFS user profile without administrator rights, WSL, Bash, or Git. It uses [uv](https://docs.astral.sh/uv/) if available, then Python 3.11+ with `venv` and `pip`. If neither is installed, it downloads a temporary copy of uv, verifies its SHA-256 checksum, and uses it to install Python.

Run the GitHub command for your client from any directory. If you already have the source, run the local command next to the client’s name from the repository root.

**Codex** · Local `.\install.ps1 codex`

```powershell
& ([scriptblock]::Create((Invoke-RestMethod -UseBasicParsing -Uri 'https://raw.githubusercontent.com/jiangbo9510/download-anything/main/install.ps1' -ErrorAction Stop))) -Target codex
```

**Claude Code** · Local `.\install.ps1 claude-code`

```powershell
& ([scriptblock]::Create((Invoke-RestMethod -UseBasicParsing -Uri 'https://raw.githubusercontent.com/jiangbo9510/download-anything/main/install.ps1' -ErrorAction Stop))) -Target claude-code
```

**Antigravity** · Local `.\install.ps1 antigravity`

```powershell
& ([scriptblock]::Create((Invoke-RestMethod -UseBasicParsing -Uri 'https://raw.githubusercontent.com/jiangbo9510/download-anything/main/install.ps1' -ErrorAction Stop))) -Target antigravity
```

**Cursor** · Local `.\install.ps1 cursor`

```powershell
& ([scriptblock]::Create((Invoke-RestMethod -UseBasicParsing -Uri 'https://raw.githubusercontent.com/jiangbo9510/download-anything/main/install.ps1' -ErrorAction Stop))) -Target cursor
```

**All four clients** · Local `.\install.ps1`

```powershell
& ([scriptblock]::Create((Invoke-RestMethod -UseBasicParsing -Uri 'https://raw.githubusercontent.com/jiangbo9510/download-anything/main/install.ps1' -ErrorAction Stop))) -Target all
```

### macOS / Linux · Bash

Choose one command for your client on macOS or Linux. You’ll need [uv](https://docs.astral.sh/uv/) or Python 3.11+ with `venv` and `pip`.

Run the GitHub command for your client from any directory with Bash, curl, and Git. If you already have the source, run the local command next to the client’s name from the repository root.

**Codex** · Local `./install.sh codex`

```sh
bash -o pipefail -c 'curl -fsSL https://raw.githubusercontent.com/jiangbo9510/download-anything/main/install.sh | sh -s -- codex'
```

**Claude Code** · Local `./install.sh claude-code`

```sh
bash -o pipefail -c 'curl -fsSL https://raw.githubusercontent.com/jiangbo9510/download-anything/main/install.sh | sh -s -- claude-code'
```

**Antigravity** · Local `./install.sh antigravity`

```sh
bash -o pipefail -c 'curl -fsSL https://raw.githubusercontent.com/jiangbo9510/download-anything/main/install.sh | sh -s -- antigravity'
```

**Cursor** · Local `./install.sh cursor`

```sh
bash -o pipefail -c 'curl -fsSL https://raw.githubusercontent.com/jiangbo9510/download-anything/main/install.sh | sh -s -- cursor'
```

**All four clients** · Local `./install.sh`

```sh
bash -o pipefail -c 'curl -fsSL https://raw.githubusercontent.com/jiangbo9510/download-anything/main/install.sh | sh -s -- all'
```

### Installation directory and updates

The clients share one skill and Python environment in `~/.agents/skills/download-anything`. Codex reads this directory directly. The installer adds links for the other clients you select, using NTFS junctions on Windows. Run the same command again to update. Some YouTube formats also require Node.js or Deno.

### Install with the Skills CLI

For a project-local copy, run this in your project with Node.js installed.

```sh
npx skills add jiangbo9510/download-anything --project
```

On first use, the agent asks to install dependencies in the skill folder. To prepare them manually, run `sh ./install.sh runtime` on macOS or Linux, or `.\install.ps1 runtime` in Windows PowerShell, inside that folder. This prepares only the local Python environment, media tools and Chromium renderer. Update through the channel you installed from. Avoid mixing a global Skills CLI install with the standalone installer at the same path.

## Download a link

Ask in your preferred language. The agent uses it for results, consent requests, error explanations and PikPak links. If you send just a URL, the agent keeps the conversation language.

> Use $download-anything to save https://draven.co/whys-the-design-mysql-b-plus-tree/ for offline reading, including the images.

The default destination is `~/Downloads/download-anything`. You can specify a different folder. Existing files are preserved.

| Input | What you get |
| --- | --- |
| Video, audio, or gallery post | `yt-dlp` or `gallery-dl` saves the current item. Mixed posts can use both tools. |
| Direct file link | The original file. |
| HLS or DASH manifest | A local media file downloaded by `yt-dlp`. |
| Webpage unsupported by both downloaders | An HTML snapshot named after the page, `article.md`, local images, and any downloadable media. Embedded HLS and DASH videos use `yt-dlp`. |

Downloads keep the original video title, image filename, or page title when available. If a name is missing, the skill uses the URL or a generic name. It adjusts unsafe or overly long names and adds `-1`, `-2`, and so on to avoid overwriting files.

Only a page that **both downloaders explicitly reject as unsupported** gets an offline snapshot. A download error or a login requirement does not trigger a snapshot.

### When a download fails

The first attempt is anonymous. If it fails for any reason, the skill checks for local Chrome sign-in indicators on supported sites, including YouTube, X, and Instagram. It does not open your personal browser. macOS may prompt for Keychain access. If Windows blocks access to the Chrome session, the skill stops and reports the original error.

If the skill finds a session, it asks before sending cookies to that site. Declining ends the download. Approval allows **one retry for that item**. The skill checks the session again, which can trigger a second system prompt. If no session is available, the original error is reported. Never paste cookies or passwords into chat.

Using browser cookies can lead to account suspension or a ban. You assume that risk. Only download content you have permission to save. See the [yt-dlp documentation](https://github.com/yt-dlp/yt-dlp/wiki/Extractors#exporting-youtube-cookies).

## Import into PikPak

After a download, the agent offers to import the saved files. **Uploading is optional and requires your explicit request.** Permission to use browser cookies covers the download only.

New to PikPak? [Sign up with this project’s referral link](https://mypikpak.com/referral/intro?invite_code=grwog8sP).

1. Install the [official PikPak CLI](https://mypikpak.com/en-US/cli) and run `pikpak auth login` in your terminal.
2. Check the destination account with `pikpak auth status`.
3. Tell your agent, “Import the files from this download into PikPak.”

The skill runs [`pikpak upload`](https://github.com/pikcloud/skills/blob/main/skills/pikpak-cli/SKILL.md) to save the result in the root of the signed-in account. For a folder, it preserves the layout and includes only successful files listed in `download-report.json`. The report and unrelated files stay local. If an upload is interrupted, check PikPak before trying again. Your local files remain available.

## Terminal usage

Terminal messages use Chinese for Chinese locales and English otherwise. To override this for a command, set `DOWNLOAD_ANYTHING_LANG` to `zh` or `en` in its environment. Saved content, paths and JSON keys keep their original values.

**Windows PowerShell**

```powershell
Set-Location "$HOME\.agents\skills\download-anything"
.\.venv\Scripts\python.exe .\scripts\download.py 'https://draven.co/whys-the-design-mysql-b-plus-tree/' -o "$HOME\Downloads"
.\.venv\Scripts\python.exe .\scripts\download.py --doctor
```

**macOS / Linux**

```sh
cd ~/.agents/skills/download-anything
.venv/bin/python scripts/download.py 'https://draven.co/whys-the-design-mysql-b-plus-tree/' -o ~/Downloads
.venv/bin/python scripts/download.py --doctor
```

The last line of a download is JSON. Use `path` to find the result. Exit codes are `0` for success, `2` for partial success, and `1` for failure. For signed links, use `-` in place of the URL and supply the link through standard input. Add `--refresh` to `--doctor` to check for updates without installing them.

To explicitly upload a result, replace the example path with the exact absolute `path` from that download.

**Windows PowerShell**

```powershell
.\.venv\Scripts\python.exe .\scripts\import_pikpak.py --confirm "$HOME\Downloads\downloaded-file-or-folder"
```

**macOS / Linux**

```sh
.venv/bin/python scripts/import_pikpak.py --confirm "/absolute/path/to/the/downloaded/file-or-folder"
```
