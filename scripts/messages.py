"""Localize tool output without changing error signals used by the downloaders."""

import locale
import os
import re


def language():
    tag = (os.getenv("DOWNLOAD_ANYTHING_LANG") or os.getenv("LC_ALL") or os.getenv("LC_MESSAGES")
           or os.getenv("LANG") or locale.getlocale()[0] or "en")
    return "zh" if re.match(r"^(zh|chinese)(?:[-_. @]|$)", tag.strip(), re.I) else "en"


def text(zh, en):
    return zh if language() == "zh" else en


# Internal errors are also used to decide whether to retry or request consent.
# Translate known messages only at the output boundary, never source content.
_ERRORS = {
    "请输入单个 HTTP(S) URL，或使用 --doctor [--refresh]；详见 --help": "Provide one HTTP(S) URL or use --doctor [--refresh]. See --help.",
    "请输入一个有效的 HTTP(S) 链接，不得包含账号密码": "Provide a valid HTTP(S) URL without credentials.",
    "请指定 chrome 或已授权的 chrome:Profile 编号": "Specify chrome or an authorized Chrome profile such as chrome:Profile 1.",
    "只允许为单条 HTTPS YouTube 视频授权浏览器会话": "A browser session requires a single HTTPS YouTube video URL.",
    "禁止访问非公网地址": "Only public network addresses are allowed.",
    "禁止访问本地地址": "Local addresses are not allowed.",
    "域名解析失败，请检查网络": "DNS lookup failed. Check your connection.",
    "域名解析到非公网地址": "The host resolves to a non-public address.",
    "拒绝从 HTTPS 跳转到不安全的 HTTP": "Blocked a redirect from HTTPS to HTTP.",
    "下载器支持情况未知，无法生成快照。请检查 --doctor 和 Python 环境": "Could not determine site support. No snapshot was saved. Run --doctor and check Python.",
    "下载器没有返回有效媒体": "The downloader returned no valid media.",
    "下载器返回了无效路径": "The downloader returned an invalid path.",
    "下载器没有返回完整文件": "The downloaded file is incomplete.",
    "媒体实际为网页或清单": "Received a webpage or manifest instead of media.",
    "资源返回网页，未保存为附件": "The resource returned a webpage. No attachment was saved.",
    "没有匹配的匿名下载失败记录，或该次重试已使用或过期": "No matching anonymous failure was found, or the retry has expired or was already used.",
    "未获同意，未使用浏览器登录态，下载失败": "Download failed. No browser session was used because consent was not granted.",
    "本站登录态已失效或不可用，下载失败": "Download failed. The browser session expired or is unavailable.",
    "无法确认本站下载器，已停止登录态重试": "Could not identify a supported downloader. The session retry was stopped.",
    "DRM 保护": "DRM-protected media",
    "不支持直播录制": "Live recording is unsupported.",
    "请提供单条帖子或图集链接": "Provide a link to a single post or gallery.",
    "需要浏览器验证": "Browser verification is required.",
    "需要登录": "Sign-in is required.",
    "拒绝访问": "Access denied.",
    "网络超时": "The network request timed out.",
    "站点限流": "The site is rate-limiting requests.",
    "资源不可用": "The resource is unavailable.",
    "资源不存在": "Resource not found.",
    "媒体组件不可用或合并失败": "A media tool is unavailable or merging failed.",
    "TLS 证书校验失败": "TLS certificate verification failed.",
    "网络连接失败": "Network connection failed.",
    "未取得有效媒体，请检查链接、站点权限和组件版本": "No valid media was returned. Check the link, access permissions and tool versions.",
    "成品不可读或缺少预期音视频轨道": "The saved file is unreadable or lacks expected audio or video tracks.",
    "未知的下载器": "Unknown downloader.",
    "请求失败": "Request failed.",
    "请求失败，请检查网络和站点地址": "Request failed. Check the connection and URL.",
    "目标站点返回错误信息": "The site returned an error.",
    "目标站点返回错误页": "The site returned an error page.",
    "网页超过 12 MiB，未保存不完整的快照": "The page exceeds 12 MiB. No incomplete snapshot was saved.",
    "重试返回网页，未保存为文件": "The retry returned a webpage. No file was saved.",
    "重试返回的文件类型已改变": "The file type changed on retry.",
    "响应不是可直接保存的图片": "The response did not contain a standalone image.",
    "文件头与媒体类型不符，未保存": "The file header did not match the media type. Nothing was saved.",
    "意外的分段响应，未保存残缺文件": "Unexpected partial response. No incomplete file was saved.",
    "目标文件已存在": "The destination file already exists.",
    "传输中断或文件不完整，请重试": "Transfer interrupted or file incomplete. Please retry.",
    "独立图片渲染器不可用，请检查安装和页面访问条件": "The image renderer is unavailable. Check the installation and page access.",
    "浏览器下载未完成，请手动重试": "The browser download did not finish. Please retry manually.",
    "需要原站验证，请在授权后使用 --browser 重试": "The site requires verification. Retry with --browser after approval.",
    "再次遇到验证，请稍后手动重试": "Verification was requested again. Retry manually later.",
    "再次受阻，请稍后手动重试": "The site blocked the retry. Retry manually later.",
    "浏览器不可用或已关闭，请安装 Chrome 和 Playwright 后重试": "The browser is unavailable or closed. Check Chrome and Playwright and retry.",
    "访问被拒绝或验证页已关闭，未完成项可手动重试": "Access was denied or the verification page closed. Retry unfinished items manually.",
    "浏览器验证未完成，请在本机浏览器确认后重试": "Browser verification did not finish. Verify locally and retry.",
    "等待原站验证超时，未完成项可手动重试": "Site verification timed out. Retry unfinished items manually.",
}


def translate(message):
    if language() == "zh":
        return message
    match = re.fullmatch(r"(HTTP [0-9]{3} |(?:yt-dlp|gallery-dl|ffprobe)：)(.+)", message)
    if match:
        prefix, message = match.groups()
        return prefix.replace("：", ": ") + _ERRORS.get(message, message)
    return _ERRORS.get(message, message)
