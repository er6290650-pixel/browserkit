"""导航 URL 安全策略（v1.25）。

默认只允许 http/https/about:blank；file:// 本地文件默认拒绝，需显式 --allow-local-file，
且即使显式允许也拒绝目录列举。javascript:/data:/chrome: 等 scheme 一律结构化拒绝。
"""
from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import unquote, urlsplit

_SCHEME_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*:")
_ALLOWED_DEFAULT = {"http", "https"}
_ALLOWED_ABOUT = {"blank"}


class UrlPolicyError(ValueError):
    code = "URL_SCHEME_NOT_ALLOWED"

    def __init__(self, code: str, message: str, hint: str = "", next_action: dict | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.hint = hint or (
            "open/goto 默认只允许 http/https/about:blank；本地 HTML 需显式 --allow-local-file，"
            "且不支持 javascript:/data:/目录列举。"
        )
        self.next_action = next_action or {
            "action": "observe",
            "why": "改用允许的 http/https URL，或显式传入 --allow-local-file 后再打开本地 HTML 文件",
        }

    def to_dict(self) -> dict:
        return {
            "ok": False,
            "code": self.code,
            "error": self.message,
            "hint": self.hint,
            "retryable": False,
            "next_action": self.next_action,
        }


def normalize_navigation_url(url) -> str:
    raw = "" if url is None else str(url).strip()
    if not raw:
        raise UrlPolicyError("URL_REQUIRED", "缺少 URL", hint="请提供 http/https 地址，例如 https://example.com 或 about:blank。")
    if not _SCHEME_RE.match(raw):
        raw = "https://" + raw
    return raw


def _file_uri_to_path(parts) -> Path | None:
    netloc = (parts.netloc or "").lower()
    if netloc not in ("", "localhost"):
        raise UrlPolicyError("LOCAL_FILE_HOST_NOT_ALLOWED", f"不允许访问远程 file:// 主机: {parts.netloc}",
                             hint="file:// 仅支持本机文件；请改用本地路径或 http/https。")
    p = unquote(parts.path or "")
    if re.match(r"^/[A-Za-z]:", p):
        p = p[1:]
    if not p:
        return None
    return Path(p)


def validate_navigation_url(url, allow_local_file: bool = False) -> str:
    """校验并规范化导航 URL；不合法时抛出 UrlPolicyError。"""
    normalized = normalize_navigation_url(url)
    try:
        parts = urlsplit(normalized)
    except Exception as e:  # noqa: BLE001
        raise UrlPolicyError("INVALID_URL", f"URL 解析失败: {e}") from e
    scheme = (parts.scheme or "").lower()
    if scheme == "file":
        if not allow_local_file:
            raise UrlPolicyError(
                "URL_SCHEME_NOT_ALLOWED",
                "默认禁止访问 file:// 本地文件/目录（防止读取本机凭据或枚举磁盘）。",
            )
        raw_path = str(parts.path or "")
        if raw_path.endswith("/") or raw_path.endswith("\\"):
            raise UrlPolicyError(
                "LOCAL_DIRECTORY_NOT_ALLOWED",
                "禁止用 file:// 打开本地目录（会暴露目录列表）。",
                hint="需要本地页面时请指向具体 HTML 文件，例如 file:///C:/path/page.html。",
            )
        local = _file_uri_to_path(parts)
        if local is None or local.is_dir():
            raise UrlPolicyError(
                "LOCAL_DIRECTORY_NOT_ALLOWED",
                "禁止用 file:// 打开本地目录（会暴露目录列表）。",
                hint="需要本地页面时请指向具体 HTML 文件，例如 file:///C:/path/page.html。",
            )
        return normalized
    if scheme == "about":
        target = (parts.path or "").lower()
        if target not in _ALLOWED_ABOUT:
            raise UrlPolicyError("URL_SCHEME_NOT_ALLOWED", f"不允许的 about: 地址: {normalized}",
                                 hint="about: 仅允许 about:blank。")
        return normalized
    if scheme not in _ALLOWED_DEFAULT:
        raise UrlPolicyError(
            "URL_SCHEME_NOT_ALLOWED",
            f"不允许的 URL scheme: {scheme}；仅支持 http/https/about:blank"
            + ("" if allow_local_file else "（本地 HTML 需显式 --allow-local-file）") + "。",
        )
    if not parts.hostname:
        raise UrlPolicyError("INVALID_URL", f"URL 缺少主机名: {normalized}")
    return normalized