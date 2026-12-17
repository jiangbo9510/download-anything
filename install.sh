#!/bin/sh
# Run from a checkout, or pipe the complete file to sh. No sudo or shell profile changes.
set -eu

fail() { printf '%s\n' "$*" >&2; exit 1; }

install_skill() {
    umask 077
    case $HOME in /*) ;; *) fail 'HOME 必须是绝对路径' ;; esac
    skill=$HOME/.agents/skills/download-anything
    claude=$HOME/.claude/skills/download-anything
    antigravity=$HOME/.gemini/config/skills/download-anything
    cursor=$HOME/.cursor/skills/download-anything
    usage='用法: ./install.sh [codex|claude-code|antigravity|cursor|all|runtime]'
    [ "$#" -le 1 ] || fail "$usage"
    # Codex reads the shared directory directly. Other clients use links to it.
    target=${1-all}
    case $target in
        codex|runtime) set -- ;;
        claude-code) set -- "$claude" ;;
        antigravity) set -- "$antigravity" ;;
        cursor)      set -- "$cursor" ;;
        all)         set -- "$claude" "$antigravity" "$cursor" ;;
        *)           fail "$usage" ;;
    esac
    tmp=$(mktemp -d "${TMPDIR:-/tmp}/download-anything.XXXXXXXX")
    trap 'rm -rf "$tmp"' EXIT
    trap 'exit 1' HUP INT TERM
    case $0 in
        */install.sh|install.sh) source_dir=$(CDPATH= cd -P "$(dirname "$0")" && pwd) ;;
        *)
            [ "$target" != runtime ] || fail 'Run sh ./install.sh runtime from the installed skill folder.'
            source_dir=$tmp/source
            GIT_TERMINAL_PROMPT=0 git clone --quiet --depth 1 --branch main \
                https://github.com/jiangbo9510/download-anything.git "$source_dir" </dev/null
            ;;
    esac
    cd "$source_dir"
    for file in SKILL.md agents/openai.yaml docs/requirements.md scripts/download.py; do
        [ -f "$file" ] || fail "缺少安装文件 $file"
    done

    if [ "$target" = runtime ]; then
        skill=$source_dir
    elif [ -L "$skill" ] || { [ -e "$skill" ] && [ ! -f "$skill/.installed-by-download-anything" ]; }; then
        fail "保留已有目录，请先检查 $skill"
    fi
    for link in "$@"; do
        if [ -L "$link" ]; then
            [ "$(readlink "$link")" = "$skill" ] || fail "保留已有链接 $link"
        elif [ -e "$link" ]; then
            fail "保留已有目录 $link"
        fi
    done
    for path in .venv .venv/bin .venv/renderer agents scripts docs SKILL.md requirements.txt docs/requirements.md agents/openai.yaml scripts/*.py; do
        [ ! -L "$skill/$path" ] || fail "保留已有链接 $skill/$path"
    done

    if [ "$target" != runtime ]; then
        mkdir -p "$skill"
        touch "$skill/.installed-by-download-anything"
    fi
    requirements=docs/requirements.md
    system_media=no
    if command -v ffmpeg >/dev/null && command -v ffprobe >/dev/null; then
        system_media=yes
        requirements=$tmp/requirements.txt
        sed '/^ffmpeg-binaries[>=]/d' docs/requirements.md >"$requirements"
    fi
    py=$skill/.venv/bin/python
    if command -v uv >/dev/null; then
        [ -x "$py" ] || uv venv --python 3.13 "$skill/.venv"
        uv pip install --python "$py" --upgrade -r "$requirements"
    else
        python3 -I -c 'import sys; sys.exit(sys.version_info < (3, 11))' ||
            fail '请先安装 uv 或 Python 3.11+（含 venv）'
        [ -x "$py" ] || python3 -I -m venv "$skill/.venv"
        "$py" -I -m pip --version >/dev/null 2>&1 || "$py" -I -m ensurepip
        "$py" -I -m pip install --upgrade -r "$requirements"
    fi
    # GUI clients often start with a much smaller PATH than the install shell.
    for tool in ffmpeg ffprobe node deno pikpak; do
        case "$tool" in ff*) [ "$system_media" = yes ] || continue ;; esac
        source_tool=$(command -v "$tool") || continue
        dest=$skill/.venv/bin/$tool
        [ -e "$dest" ] || ln -s "$source_tool" "$dest"
    done
    "$py" -I -c '
import bs4, gallery_dl, markdownify, packaging, playwright, yt_dlp
import os, pathlib, subprocess, sys
os.environ["PATH"] = str(pathlib.Path(sys.executable).parent) + os.pathsep + os.environ["PATH"]
try:
    import ffmpeg
    if getattr(ffmpeg, "FFMPEG_PATH", None):
        os.environ["PATH"] = str(ffmpeg.FFMPEG_PATH.parent) + os.pathsep + os.environ["PATH"]
except ImportError:
    pass
for name in ("ffmpeg", "ffprobe"):
    subprocess.run([name, "-version"], check=True, stdout=subprocess.DEVNULL)
'
    # Keep the anonymous page renderer separate from all personal browser profiles.
    PLAYWRIGHT_BROWSERS_PATH="$skill/.venv/renderer" "$py" -I -m playwright install --only-shell chromium ||
        printf '%s\n' '独立渲染器安装失败，部分动态图片可能无法保存。可重新运行安装器。' >&2
    if [ "$target" = runtime ]; then
        printf 'Runtime ready at %s\n' "$skill/.venv"
        return 0
    fi
    mkdir -p "$skill/agents" "$skill/scripts"
    cp docs/requirements.md "$skill/requirements.txt"
    cp agents/openai.yaml "$skill/agents/"
    cp scripts/*.py "$skill/scripts/"
    cp SKILL.md "$skill/"
    for link in "$@"; do
        mkdir -p "$(dirname "$link")"
        [ -L "$link" ] || ln -s "$skill" "$link"
    done
    printf '已安装到 %s\n诊断命令 "%s" "%s/scripts/download.py" --doctor\n' "$skill" "$py" "$skill"
}

# Keep execution last so that a truncated pipe cannot run a partial function.
install_skill "$@"
