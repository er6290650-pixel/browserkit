"""Agent Protocol v1：候选集生成（给快决策/小模型做选择，不调用付费模型）。"""
from __future__ import annotations

import re

from .observe import agent_observe

_STOP = {"的", "了", "在", "把", "将", "请", "点击", "点", "一下", "the", "a", "an", "to", "on", "of", "click", "button"}


def _tokens(text: str) -> list[str]:
    s = (text or "").lower()
    words = re.findall(r"[a-z0-9_]+|[\u4e00-\u9fff]", s)
    out = []
    for w in words:
        if len(w) == 1 and "\u4e00" <= w <= "\u9fff":
            out.append(w)
        elif w not in _STOP and len(w) >= 2:
            out.append(w)
    # 中文词也补充原串子串匹配
    return out


def _score_element(el: dict, intent: str, intent_tokens: set[str], region_names: dict) -> float:
    score = 0.0
    name = (el.get("name") or "").lower()
    role = (el.get("role") or "").lower()
    desc = (el.get("description") or "").lower()
    region_name = (region_names.get(el.get("region")) or "").lower()
    blob = " ".join([name, role, desc, region_name]).lower()
    if intent and (intent in name or name in intent) and name:
        score += 2.0
    for tok in intent_tokens:
        if tok == role:
            score += 0.8
        if tok in name:
            score += 1.4 if len(tok) >= 2 else 0.55
        if tok in desc:
            score += 0.5
        if tok in region_name:
            score += 0.25
    if intent and intent in blob:
        score += 0.6
    state = el.get("state") or {}
    if not state.get("visible", True):
        score -= 2.0
    if not state.get("enabled", True):
        score -= 2.0
    if state.get("offscreen"):
        score -= 0.7
    afford = el.get("affordance") or []
    if afford:
        score += 0.35
    if el.get("risk") in ("destructive", "payment"):
        score -= 0.2
    return round(score, 3)


async def agent_candidates(session, payload: dict | None = None) -> dict:
    payload = payload or {}
    obs = session._agent_last_obs
    want_snap = payload.get("snapshot_id")
    if not obs or (want_snap and obs.get("snapshot_id") != want_snap):
        obs = await agent_observe(session, {"mode": payload.get("mode") or "viewport"})
    limit = max(1, min(12, int(payload.get("limit") or 8)))
    intent = str(payload.get("intent") or "").strip()
    intent_tokens = set(_tokens(intent))
    region_names = {r.get("id"): r.get("name") for r in (obs.get("regions") or [])}

    candidates = []
    for el in obs.get("elements") or []:
        afford = el.get("affordance") or []
        role = el.get("role") or ""
        # 候选只保留可交互元素，或明确被 intent 点名的元素
        if not afford and not any(t in (el.get("name") or "").lower() for t in intent_tokens):
            continue
        sc = _score_element(el, intent.lower(), intent_tokens, region_names)
        candidates.append({
            "handle": el.get("handle"),
            "role": role,
            "name": el.get("name") or "",
            "region": el.get("region"),
            "affordance": afford,
            "bbox": el.get("bbox"),
            "risk": el.get("risk") or "safe",
            "score": sc,
        })
    candidates.sort(key=lambda c: (-c["score"], c.get("bbox", [0, 99999])[1] if c.get("bbox") else 99999))
    out = candidates[:limit]
    # 没有明显匹配时，退回当前可见可交互元素，保证快模型仍有合法候选
    if not out:
        fallback = []
        for el in obs.get("elements") or []:
            if el.get("affordance"):
                fallback.append({
                    "handle": el.get("handle"), "role": el.get("role") or "",
                    "name": el.get("name") or "", "region": el.get("region"),
                    "affordance": el.get("affordance"), "bbox": el.get("bbox"),
                    "risk": el.get("risk") or "safe", "score": 0.0,
                })
            if len(fallback) >= limit:
                break
        out = fallback
    return {
        "schema_version": obs.get("schema_version"),
        "snapshot_id": obs.get("snapshot_id"),
        "intent": intent,
        "candidates": out,
    }