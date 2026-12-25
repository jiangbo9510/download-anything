# download-anything

[English](../README.md)

把视频、图集、文件或文章链接发给 **Codex、Claude Code、Antigravity 或 Cursor**，即可将内容下载到本地。下载完成后，也可以让助手直接导入 PikPak。

## 一条命令安装

### Windows 10/11 x64 · PowerShell

在 Windows PowerShell 5.1 或 PowerShell 7 中选择一条命令运行。安装到当前用户的本地 NTFS 目录，无需管理员权限、WSL、Bash 或 Git。安装器优先使用 [uv](https://docs.astral.sh/uv/)，其次使用带 `venv` 和 `pip` 的 Python 3.11 及以上版本。两者都没有时，会下载临时版 uv，核对 SHA-256 后用它安装 Python。

在任意目录运行对应平台下方的 GitHub 安装命令即可。已有源码时，在仓库根目录运行平台名旁的本地命令。

**Codex** · 本地安装 `.\install.ps1 codex`

```powershell
& ([scriptblock]::Create((Invoke-RestMethod -UseBasicParsing -Uri 'https://raw.githubusercontent.com/jiangbo9510/download-anything/main/install.ps1' -ErrorAction Stop))) -Target codex
```

**Claude Code** · 本地安装 `.\install.ps1 claude-code`

```powershell
& ([scriptblock]::Create((Invoke-RestMethod -UseBasicParsing -Uri 'https://raw.githubusercontent.com/jiangbo9510/download-anything/main/install.ps1' -ErrorAction Stop))) -Target claude-code
```

**Antigravity** · 本地安装 `.\install.ps1 antigravity`

```powershell
& ([scriptblock]::Create((Invoke-RestMethod -UseBasicParsing -Uri 'https://raw.githubusercontent.com/jiangbo9510/download-anything/main/install.ps1' -ErrorAction Stop))) -Target antigravity
```

**Cursor** · 本地安装 `.\install.ps1 cursor`

```powershell
& ([scriptblock]::Create((Invoke-RestMethod -UseBasicParsing -Uri 'https://raw.githubusercontent.com/jiangbo9510/download-anything/main/install.ps1' -ErrorAction Stop))) -Target cursor
```

**全部平台** · 本地安装 `.\install.ps1`

```powershell
& ([scriptblock]::Create((Invoke-RestMethod -UseBasicParsing -Uri 'https://raw.githubusercontent.com/jiangbo9510/download-anything/main/install.ps1' -ErrorAction Stop))) -Target all
```

### macOS / Linux · Bash

在 macOS 或 Linux 终端中选一条命令运行即可。需要 [uv](https://docs.astral.sh/uv/) 或带 `venv` 和 `pip` 的 Python 3.11 及以上版本。

使用 Bash、curl 和 Git，可在任意目录运行对应平台下方的 GitHub 安装命令。已有源码时，在仓库根目录运行平台名旁的本地命令。

**Codex** · 本地安装 `./install.sh codex`

```sh
bash -o pipefail -c 'curl -fsSL https://raw.githubusercontent.com/jiangbo9510/download-anything/main/install.sh | sh -s -- codex'
```

**Claude Code** · 本地安装 `./install.sh claude-code`

```sh
bash -o pipefail -c 'curl -fsSL https://raw.githubusercontent.com/jiangbo9510/download-anything/main/install.sh | sh -s -- claude-code'
```

**Antigravity** · 本地安装 `./install.sh antigravity`

```sh
bash -o pipefail -c 'curl -fsSL https://raw.githubusercontent.com/jiangbo9510/download-anything/main/install.sh | sh -s -- antigravity'
```

**Cursor** · 本地安装 `./install.sh cursor`

```sh
bash -o pipefail -c 'curl -fsSL https://raw.githubusercontent.com/jiangbo9510/download-anything/main/install.sh | sh -s -- cursor'
```

**全部平台** · 本地安装 `./install.sh`

```sh
bash -o pipefail -c 'curl -fsSL https://raw.githubusercontent.com/jiangbo9510/download-anything/main/install.sh | sh -s -- all'
```

### 安装目录与更新

各平台共用 `~/.agents/skills/download-anything` 中的 Skill 和 Python 环境。Codex 直接读取该目录，其他平台按需添加链接，Windows 使用 NTFS 目录联接。再次运行同一命令即可更新。部分 YouTube 格式还需要 Node.js 或 Deno。

### 通过 Skills CLI 安装

已安装 Node.js 时，可在项目目录执行以下命令，仅为当前项目安装。

```sh
npx skills add jiangbo9510/download-anything --project
```

首次使用时，助手会询问是否在该 Skill 目录内安装依赖。也可进入该目录，手动运行 `sh ./install.sh runtime`（macOS 或 Linux）或 `.\install.ps1 runtime`（Windows PowerShell）。此操作只准备当前副本的 Python 环境、媒体工具和 Chromium 渲染器。后续通过原渠道更新，避免在同一路径混用 Skills CLI 全局安装和独立安装器。

## 下载一个链接

用你习惯的语言告诉助手要保存什么。下载结果、授权询问、错误说明和 PikPak 链接文字会跟随你的语言。只发送网址时，助手会沿用当前对话的语言。

> 用 $download-anything 保存 https://draven.co/whys-the-design-mysql-b-plus-tree/ ，我要离线阅读，保留正文图片。

默认保存到 `~/Downloads/download-anything`。你也可以指定其他目录，已有文件会保留。

| 输入 | 下载结果 |
| --- | --- |
| 视频、音频或图集帖子 | 由 `yt-dlp` 或 `gallery-dl` 下载当前条目。图文视频混合的帖子可以同时使用两个工具。 |
| 文件直链 | 原始文件。 |
| HLS 或 DASH 清单 | 由 `yt-dlp` 下载并保存为本地媒体文件。 |
| 两个下载器均不支持的网页 | 以网页标题命名的 HTML 快照、`article.md`、本地图片和可下载的媒体。页面内的 HLS 和 DASH 视频交给 `yt-dlp`。 |

下载时尽量保留视频原标题、图片原文件名和网页原标题。取不到原名时，会从网址提取名称或使用默认名。文件名不安全或过长时会做调整，重名时在扩展名前加 `-1`、`-2` 等序号。

**只有两个下载器都明确不支持该网页时才会生成快照。** 下载报错、需要登录等情况不会触发快照。

### 下载失败时

首次下载走匿名访问。无论因何失败，Skill 都会判断本站能否复用本地 Chrome 登录态。支持检查的站点包括 YouTube、X 和 Instagram。检查不会打开个人浏览器，macOS 可能弹出钥匙串权限提示。Windows 若无法读取 Chrome 登录态，Skill 会保留原始错误并停止。

检测到登录态后，Skill 会先征求你的同意。拒绝则结束下载，同意则**仅为当前条目重试一次**。重试前会重新确认登录态，因此系统可能再次提示。无法确认登录态时会保留原始错误。请勿在聊天中粘贴 Cookie 或密码。

使用浏览器 Cookie 下载可能导致账号受限或封号，相关风险由你自行承担。请只下载你有权保存的内容。详见 [yt-dlp 的说明](https://github.com/yt-dlp/yt-dlp/wiki/Extractors#exporting-youtube-cookies)。

## 直接导入 PikPak

下载有成品时，助手会提醒你可以直接导入 PikPak。**只有你明确要求导入时才会上传。** 使用浏览器 Cookie 的许可仅用于下载。

还没有账号？[通过本项目的邀请链接注册 PikPak](https://mypikpak.com/referral/intro?invite_code=grwog8sP)。

1. 安装 [PikPak 官方 CLI](https://mypikpak.com/zh-CN/cli)，在终端执行 `pikpak auth login` 登录。
2. 用 `pikpak auth status` 确认要导入的账号。
3. 告诉助手“把这次下载的文件导入 PikPak”。

Skill 通过 [`pikpak upload`](https://github.com/pikcloud/skills/blob/main/skills/pikpak-cli/SKILL.md) 将成品导入当前账号的云盘根目录。多文件结果会保留目录结构，只上传 `download-report.json` 中标记成功的文件。下载报告和无关文件留在本地。上传中断时，请先核对云端再决定是否重试，本地文件会保留。

## 在终端使用

直接运行脚本时，中文系统语言使用中文提示，其他语言使用英文。可在单次命令的环境中将 `DOWNLOAD_ANYTHING_LANG` 设为 `zh` 或 `en`。原文、路径和 JSON 键名保持不变。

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

下载命令最后一行输出 JSON，`path` 是成品路径。退出码 `0` 表示成功，`2` 表示部分成功，`1` 表示失败。带签名的链接请用 `-` 代替 URL，通过标准输入传入链接。给 `--doctor` 加上 `--refresh` 可以立即检查更新，不会自动安装。

确定要上传后，将下面的示例路径替换为本次下载结果中 `path` 的完整绝对路径。

**Windows PowerShell**

```powershell
.\.venv\Scripts\python.exe .\scripts\import_pikpak.py --confirm "$HOME\Downloads\本次下载的文件或目录"
```

**macOS / Linux**

```sh
.venv/bin/python scripts/import_pikpak.py --confirm "/本次下载的文件或目录的绝对路径"
```
