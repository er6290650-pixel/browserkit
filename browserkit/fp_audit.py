"""v1.21：外部指纹基准审计（opt-in 在线，仅本地摘要，不保存完整页面/不自动上传）。

定位：在 `bk fp check` 的“本机信号自洽/真机基线对照”之外，提供对公开测试页的显式审计。
- 默认（online=False）：不发起任何网络请求，只返回本地 fp check 结果与提示。
- 显式 online=True：在当前会话的新标签页依次访问公开测试页，等待渲染后只提取关键词片段、
  失败行数量等摘要；不保存截图、完整正文、Cookie 或页面 HTML，输出中的 IP 会脱敏。
- 只用于自有/授权站点的 QA、可访问性与合规自动化测试，不承诺任何站点 100% 不识别，也不提供绕过能力。
"""
from __future__ import annotations

import ipaddress
import re
import time

SITES = {
    "sannysoft": {
        "url": "https://bot.sannysoft.com/",
        "wait_ms": 3500,
        "title": "Sannysoft bot detection",
    },
    "creepjs": {
        "url": "https://abrahamjuliot.github.io/creepjs/",
        "wait_ms": 8000,
        "title": "CreepJS fingerprint / lie detection",
    },
    "browserscan": {
        "url": "https://www.browserscan.net/bot-detection",
        "wait_ms": 8000,
        "title": "BrowserScan bot detection",
    },
    "browserleaks_webrtc": {
        "url": "https://browserleaks.com/webrtc",
        "wait_ms": 5000,
        "title": "BrowserLeaks WebRTC",
    },
    "browserleaks_tls": {
        "url": "https://browserleaks.com/tls",
        "wait_ms": 5000,
        "title": "BrowserLeaks TLS (JA3/JA4)",
    },
    "deviceinfo": {
        "url": "https://deviceandbrowserinfo.com/are_you_a_bot",
        "wait_ms": 6000,
        "title": "deviceandbrowserinfo Are you a bot",
    },
}
DEFAULT_SITES = ("sannysoft", "creepjs", "browserscan", "browserleaks_webrtc")

DISCLAIMER_ZH = (
    "外部基准审计仅用于自有或明确授权站点的 QA/可访问性/合规自动化测试；"
    "结果是公开测试页的观测摘要，不代表任何具体站点的风控结论，也不保证 100% 不被识别；"
    "不得用于绕过登录、验证码、访问控制、付费墙、风控或限流。"
)
DISCLAIMER_EN = (
    "The external benchmark audit is only for QA, accessibility and compliant automation testing on sites "
    "you own or are explicitly authorized to test. Results are observations from public test pages, not a "
    "guarantee about any specific site or 100% undetectability, and it must not be used to bypass login, "
    "CAPTCHA, access controls, paywalls, risk controls or rate limits."
)

AUDIT_EXTRACT_JS = r"""
() => {
  const txt = ((document.body && document.body.innerText) || "").replace(/\s+/g, " ").trim();
  const lower = txt.toLowerCase();
  const keywords = ["normal", "human", "robot", "bot detected", "bad bot", "headless", "webdriver",
                    "lies", "stealth", "failed", "pass", "consistent", "trustworthy", "proxy detected",
                    "timezone", "webrtc", "ja3", "ja4", "trust score"];
  const hits = [];
  const seen = new Set();
  for (const kw of keywords) {
    let pos = 0, n = 0;
    while (n < 3) {
      const i = lower.indexOf(kw, pos);
      if (i < 0) break;
      const snip = txt.slice(Math.max(0, i - 55), Math.min(txt.length, i + kw.length + 75)).trim();
      const key = snip.slice(0, 50);
      if (!seen.has(key)) { seen.add(key); hits.push({ kw, text: snip }); }
      pos = i + kw.length;
      n++;
    }
  }
  const failedRows = [];
  try {
    document.querySelectorAll("table tr").forEach((tr) => {
      const t = (tr.innerText || "").replace(/\s+/g, " ").trim();
      if (!t) return;
      const hasFail = /\bfailed\b|\bfail\b|\bwarning\b/i.test(t) ||
        !!tr.querySelector("td.failed, .failed, .red, [style*='red'], [style*='#f00'], [style*='#ff0000']");
      if (hasFail) failedRows.push(t.slice(0, 180));
    });
  } catch (e) {}
  const redHits = [];
  try {
    document.querySelectorAll("span,div,td").forEach((el) => {
      if (redHits.length >= 8 || el.children.length > 0) return;
      const t = (el.innerText || "").replace(/\s+/g, " ").trim();
      if (!t || t.length > 120) return;
      const cs = getComputedStyle(el);
      const red = /rgb\(\s*(2[0-5]\d|1[5-9]\d|\d{1,2})\s*,\s*(?:[0-9]{1,2}|1[0-4]\d)\s*,\s*(?:[0-9]{1,2}|1[0-4]\d)/.test(cs.color) || /red/i.test(cs.color);
      if (red && /failed|detected|\bbot\b|robot|headless|\blies\b|proxy|webrtc|not pass|missing/i.test(t) &&
          !/passed|normal|human|trustworthy/i.test(t)) redHits.push(t.slice(0, 140));
    });
  } catch (e) {}
  return {
    title: document.title || "",
    url: location.href || "",
    rendered_len: txt.length,
    hits: hits.slice(0, 15),
    failed_rows: Array.from(new Set(failedRows)).slice(0, 10),
    red_hits: Array.from(new Set(redHits)).slice(0, 8),
  };
}
"""

_IPV4_RE = re.compile(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])")
_IPV6_CAND_RE = re.compile(r"(?<![0-9a-fA-F:])(?:[0-9a-fA-F]{0,4}:){2,7}[0-9a-fA-F]{0,4}(?![0-9a-fA-F:])")


def _mask_v6(m):
    tok = m.group(0)
    try:
        ipaddress.IPv6Address(tok)
        return "<ipv6>"
    except ValueError:
        return tok


def mask_ips(text):
    """脱敏摘要中的 IPv4/IPv6，避免把代理出口 IP 写进回执/日志。"""
    if not isinstance(text, str) or not text:
        return text
    out = _IPV4_RE.sub("<ip>", text)
    return _IPV6_CAND_RE.sub(_mask_v6, out)


def select_sites(only=None):
    """解析 --only：None=默认核心站点；all=全部；否则逗号分隔的站点名。"""
    if not only:
        return list(DEFAULT_SITES)
    if isinstance(only, (list, tuple)):
        names = [str(x).strip() for x in only if str(x).strip()]
    else:
        names = [x.strip() for x in str(only).split(",") if x.strip()]
    if not names:
        return list(DEFAULT_SITES)
    if "all" in [n.lower() for n in names]:
        return list(SITES.keys())
    unknown = [n for n in names if n not in SITES]
    if unknown:
        raise ValueError(f"未知审计站点: {', '.join(unknown)}；可选: {', '.join(SITES)} 或 all")
    seen = set()
    out = []
    for n in names:
        if n not in seen:
            seen.add(n)
            out.append(n)
    return out


def summarize_site(name, site, status=None, extracted=None, elapsed_ms=None, error=None):
    """把单站点提取结果整理为脱敏摘要（纯函数，可离线单测）。"""
    ex = extracted if isinstance(extracted, dict) else {}
    hits = []
    for h in (ex.get("hits") or [])[:15]:
        if not isinstance(h, dict):
            continue
        hits.append({"kw": str(h.get("kw") or "")[:40], "text": mask_ips(str(h.get("text") or "")[:260])})
    keywords = []
    for h in hits:
        if h["kw"] and h["kw"] not in keywords:
            keywords.append(h["kw"])
    suspicious_hits = 0
    positive_hits = 0
    for h in hits:
        text = h["text"]
        low = text.lower()
        suspicious = bool(re.search(r"robot|headless|failed|not passed|missing \(failed\)|\bdetected\b|\blies\b|proxy detected|bad bot", low))
        if "webdriver" in low and not suspicious and "passed" not in low and re.search(r"\bpresent\b|\btrue\b", low):
            suspicious = True
        if suspicious:
            suspicious_hits += 1
        if re.search(r"\bnormal\b|\bhuman\b|\bpass(?:ed)?\b|consistent|trustworthy|not detected", text, re.I):
            positive_hits += 1
    failed_rows = [mask_ips(str(x)[:200]) for x in (ex.get("failed_rows") or [])[:10]]
    red_hits = [mask_ips(str(x)[:160]) for x in (ex.get("red_hits") or [])[:8]]
    out = {
        "name": name,
        "url": site.get("url"),
        "title": mask_ips(str(ex.get("title") or site.get("title") or "")[:120]),
        "ok": error is None,
        "elapsed_ms": round(float(elapsed_ms or 0), 1),
        "rendered_len": int(ex.get("rendered_len") or 0),
        "http_status": status,
        "keywords": keywords,
        "suspicious_hits": suspicious_hits,
        "positive_hits": positive_hits,
        "failed_rows": failed_rows,
        "red_hits": red_hits,
        "hits": hits[:8],
    }
    if error:
        out["error"] = str(error)[:220]
    return out


def summarize_online(sites):
    rows = sites if isinstance(sites, list) else []
    ok_count = sum(1 for x in rows if x.get("ok"))
    suspicious = sum(int(x.get("suspicious_hits") or 0) for x in rows)
    failed_rows = sum(len(x.get("failed_rows") or []) for x in rows)
    return {
        "sites": len(rows),
        "ok": ok_count,
        "errors": len(rows) - ok_count,
        "suspicious_hits": suspicious,
        "failed_rows": failed_rows,
        "verdict": ("observed" if ok_count else ("error" if rows else "none")),
        "note": "公开测试页观测摘要，仅用于授权 QA，不代表具体站点结论；不含完整页面/截图/Cookie，IP 已脱敏。",
    }


def build_report(local_report, online_requested=False, sites=None, online_error=None):
    local = local_report if isinstance(local_report, dict) else {}
    rows = sites if isinstance(sites, list) else []
    online = {
        "requested": bool(online_requested),
        "visited": bool(online_requested and rows),
        "sites": rows,
        "summary": summarize_online(rows),
        "disclaimer": {"zh": DISCLAIMER_ZH, "en": DISCLAIMER_EN},
    }
    if not online_requested:
        online["hint"] = "未联网：默认仅本地检查。显式加 --online 才会访问公开测试页（或 MCP online=true）。"
    if online_error:
        online["error"] = str(online_error)[:220]
    return {
        "ok": bool(local.get("ok")),
        "profile": local.get("profile"),
        "engine": local.get("engine"),
        "mode": local.get("mode"),
        "score": local.get("score"),
        "grade": local.get("grade"),
        "local": local,
        "online": online,
        "checked_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }