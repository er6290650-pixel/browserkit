"""v1.26：CLI 输出契约（--brief / --fields / est_tokens）。"""
from __future__ import annotations

import copy
import json
import math
import re

_BRIEF_DROP = {
    "mode_name", "mode_features", "session_clock", "media_sniff", "auto_delta", "auto_meta",
    "fallback", "fallback_active", "trust", "ax", "warnings",
}
_BRIEF_REFS_LIMIT = 20
_BRIEF_TEXT_LIMIT = 600
_CJK_RE = re.compile(r"[\u3400-\u9fff\uf900-\ufaff]")


def parse_fields(value):
    """把 ``--fields ok,url,refs`` 解析为去重字段列表；支持点路径。"""
    if value is None:
        return None
    if isinstance(value, (list, tuple)):
        items = [str(x).strip() for x in value]
    else:
        items = [x.strip() for x in str(value).split(",")]
    out = []
    for item in items:
        if item and item not in out:
            out.append(item)
    return out


def estimate_tokens(obj) -> int:
    """粗略估算 JSON 回执 token 数（中文按 1 字≈1 token，其余按 4 字符≈1 token）。"""
    text = json.dumps(obj, ensure_ascii=False, default=str)
    cjk = len(_CJK_RE.findall(text))
    other = max(0, len(text) - cjk)
    return max(1, int(math.ceil(cjk + other / 4.0)))


def _get_path(obj, path):
    cur = obj
    for part in str(path).split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        else:
            return None, False
    return cur, True


def _brief_copy(obj: dict) -> dict:
    out = {}
    for k, v in obj.items():
        if k in _BRIEF_DROP:
            continue
        if k == "text" and isinstance(v, str) and len(v) > _BRIEF_TEXT_LIMIT:
            out[k] = v[:_BRIEF_TEXT_LIMIT]
            out["text_truncated"] = True
            out["text_original_chars"] = len(v)
            continue
        if k == "refs" and isinstance(v, list) and len(v) > _BRIEF_REFS_LIMIT:
            out[k] = copy.deepcopy(v[:_BRIEF_REFS_LIMIT])
            out["refs_truncated"] = True
            out.setdefault("refs_count", len(v))
            continue
        out[k] = copy.deepcopy(v)
    return out


def select_fields(obj: dict, fields) -> dict:
    fields = parse_fields(fields) or []
    out = {}
    if "ok" in obj and "ok" not in fields:
        out["ok"] = obj["ok"]
    for field in fields:
        val, found = _get_path(obj, field)
        if found:
            if "." in field:
                cur = out
                parts = field.split(".")
                for part in parts[:-1]:
                    cur = cur.setdefault(part, {})
                cur[parts[-1]] = copy.deepcopy(val)
            else:
                out[field] = copy.deepcopy(val)
    if obj.get("ok") is False:
        for k in ("code", "error", "hint", "next_action", "retryable", "diagnostics"):
            if k in obj and k not in out:
                out[k] = copy.deepcopy(obj[k])
    return out


def shape_output(obj, brief=False, fields=None, est_tokens=False):
    """对 CLI 输出做整形；不修改原对象。非 dict 原样返回。"""
    if not isinstance(obj, dict):
        return obj
    fields_list = parse_fields(fields) if fields else None
    if not brief and not fields_list:
        if est_tokens:
            out = copy.deepcopy(obj)
            out["_meta"] = {"view": "full", "est_tokens": estimate_tokens(obj)}
            return out
        return obj
    raw_tokens = estimate_tokens(obj)
    if fields_list:
        shaped = select_fields(obj, fields_list)
        view = "fields"
    else:
        shaped = _brief_copy(obj)
        view = "brief"
    meta = {"view": view, "est_tokens": estimate_tokens(shaped), "raw_est_tokens": raw_tokens}
    if fields_list:
        meta["fields"] = fields_list
    shaped["_meta"] = meta
    return shaped