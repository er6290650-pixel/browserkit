"""Agent Protocol v1：结构化观察（稳定 handle、语义区域、affordance、blocked、diff）。"""
from __future__ import annotations
from ..log_utils import ignore as _log_ignore

import time
from pathlib import Path

from .. import paths
from .contract import SCHEMA_VERSION, SUPPORTED_CAPTCHA_FAMILIES

OBSERVE_JS = r"""
(args) => {
  const MAXE = Math.max(1, Number(args.max_elements || 120));
  const OFFSET = Math.max(0, Number(args.offset || 0));
  const MODE = args.mode || 'viewport';
  const FRAME = Number(args.frame_index || 0);
  const MT = Math.max(200, Number(args.max_text || 4000));
  const PREFIX = FRAME ? ('f' + FRAME + '_') : '';
  const vw = window.innerWidth || 0, vh = window.innerHeight || 0;
  const dpr = window.devicePixelRatio || 1;
  const scrollX = Math.round(window.scrollX || 0), scrollY = Math.round(window.scrollY || 0);
  const roots = [];
  const walkRoots = (root) => {
    roots.push(root);
    let all = [];
    try { all = root.querySelectorAll('*'); } catch (e) {}
    for (const el of all) { if (el.shadowRoot) walkRoots(el.shadowRoot); }
  };
  walkRoots(document);

  const deepQuery = (sel) => {
    const out = [];
    for (const root of roots) {
      try { root.querySelectorAll(sel).forEach(el => out.push(el)); } catch (e) {}
    }
    return out;
  };
  const isVisible = (el) => {
    try {
      const st = window.getComputedStyle(el);
      if (st.visibility === 'hidden' || st.display === 'none' || parseFloat(st.opacity || '1') === 0) return false;
      const r = el.getBoundingClientRect();
      return r.width >= 2 && r.height >= 2;
    } catch (e) { return false; }
  };
  const inViewport = (r) => (r.bottom > 0 && r.top < vh && r.right > 0 && r.left < vw);
  const clean = (s, n) => String(s || '').replace(/\s+/g, ' ').trim().slice(0, n || 100);
  const deepContains = (parent, child) => {
    let n = child, guard = 0;
    while (n && guard++ < 120) {
      if (n === parent) return true;
      n = n.parentNode || n.host;
    }
    return false;
  };
  const roleOf = (el) => {
    const r = el.getAttribute('role');
    if (r) return r;
    const t = el.tagName.toLowerCase();
    const ty = (el.getAttribute('type') || '').toLowerCase();
    if (t === 'a') return 'link';
    if (t === 'button' || t === 'summary') return 'button';
    if (t === 'select') return 'combobox';
    if (t === 'textarea') return 'textbox';
    if (/^h[1-6]$/.test(t)) return 'heading';
    if (t === 'input') {
      if (ty === 'submit' || ty === 'button' || ty === 'reset') return 'button';
      if (ty === 'checkbox') return 'checkbox';
      if (ty === 'radio') return 'radio';
      if (ty === 'file') return 'file';
      return 'textbox';
    }
    if (el.isContentEditable) return 'textbox';
    return t;
  };
  const nameOf = (el) => {
    const t = el.tagName.toLowerCase();
    const ty = (el.getAttribute('type') || '').toLowerCase();
    let n = (el.getAttribute('aria-label') || '').trim();
    if (!n) {
      const lb = el.getAttribute('aria-labelledby');
      if (lb) {
        const rn = el.getRootNode ? el.getRootNode() : null;
        n = lb.split(/\s+/).map(id => {
          const x = (rn && rn.getElementById ? rn.getElementById(id) : null) || document.getElementById(id);
          return x ? (x.innerText || '') : '';
        }).join(' ').trim();
      }
    }
    if (!n && el.labels && el.labels.length) {
      n = Array.from(el.labels).map(x => (x.innerText || '')).join(' ').trim();
    }
    if (!n && t === 'input' && (ty === 'submit' || ty === 'button' || ty === 'reset')) n = el.value || '';
    if (!n) n = el.getAttribute('placeholder') || '';
    if (!n) n = el.getAttribute('title') || '';
    if (!n) n = el.getAttribute('alt') || '';
    if (!n) n = el.getAttribute('name') || '';
    if (!n) n = el.innerText || el.textContent || '';
    return clean(n, 100);
  };

  // 语义区域
  const regionSel = 'form,[role="form"],nav,[role="navigation"],main,[role="main"],header,[role="banner"],footer,[role="contentinfo"],[role="region"],table,[role="table"],dialog,[role="dialog"],[role="alertdialog"],[aria-modal="true"]';
  const regionEls = deepQuery(regionSel).filter(isVisible);
  const regionMap = new Map();
  const regionList = [];
  let rid = 0;
  for (const el of regionEls) {
    if (rid >= 30) break;
    rid += 1;
    const id = PREFIX + 'r' + rid;
    regionMap.set(el, id);
    let rname = clean(el.getAttribute('aria-label') || '', 60);
    if (!rname) {
      const lb = el.getAttribute('aria-labelledby');
      if (lb) {
        const rn = el.getRootNode ? el.getRootNode() : null;
        rname = lb.split(/\s+/).map(x => {
          const n = (rn && rn.getElementById ? rn.getElementById(x) : null) || document.getElementById(x);
          return n ? n.innerText : '';
        }).join(' ').trim();
      }
    }
    if (!rname) {
      const h = el.querySelector ? el.querySelector('h1,h2,h3,h4,h5,h6,legend') : null;
      if (h) rname = clean(h.innerText || h.textContent || '', 60);
    }
    const role = (el.getAttribute('role') || '').toLowerCase() || (
      el.tagName.toLowerCase() === 'form' ? 'form' :
      el.tagName.toLowerCase() === 'nav' ? 'navigation' :
      el.tagName.toLowerCase() === 'main' ? 'main' :
      el.tagName.toLowerCase() === 'header' ? 'banner' :
      el.tagName.toLowerCase() === 'footer' ? 'contentinfo' :
      el.tagName.toLowerCase() === 'table' ? 'table' :
      el.tagName.toLowerCase() === 'dialog' ? 'dialog' : 'region'
    );
    regionList.push({id: id, role: role, name: rname || el.tagName.toLowerCase(), handles: []});
  }
  const regionById = {};
  for (const r of regionList) regionById[r.id] = r;
  const findRegion = (el) => {
    let n = el, guard = 0;
    while (n && guard++ < 120) {
      if (regionMap.has(n)) return regionMap.get(n);
      n = n.parentNode || n.host;
    }
    return null;
  };

  // 模态框
  let modalEl = null, modalArea = -1;
  for (const el of deepQuery('dialog,[role="dialog"],[role="alertdialog"],[aria-modal="true"]')) {
    if (el.tagName === 'DIALOG' && !el.open) continue;
    if (!isVisible(el)) continue;
    const r = el.getBoundingClientRect();
    const area = r.width * r.height;
    if (area > modalArea) { modalArea = area; modalEl = el; }
  }
  let modalInfo = null;
  if (modalEl) {
    modalInfo = {
      role: modalEl.getAttribute('role') || 'dialog',
      name: nameOf(modalEl) || '',
      region: regionMap.get(modalEl) || null,
      handles: []
    };
  }

  // 验证码识别（当前只做可靠的结构/iframe 识别，不猜）
  const captchaHits = [];
  for (const f of deepQuery('iframe')) {
    if (!isVisible(f)) continue;
    const src = ((f.getAttribute('src') || '') + ' ' + (f.getAttribute('title') || '')).toLowerCase();
    if (src.includes('recaptcha')) captchaHits.push('recaptcha');
    else if (src.includes('hcaptcha')) captchaHits.push('hcaptcha');
    else if (src.includes('challenges.cloudflare.com') || src.includes('turnstile')) captchaHits.push('cloudflare_turnstile');
    else if (src.includes('aliyun') || src.includes('aliyuncaptcha')) captchaHits.push('aliyun_seamless');
  }
  for (const el of deepQuery('[id],[class]')) {
    if (!isVisible(el)) continue;
    const tag = ((el.id || '') + ' ' + String(el.className || '')).toLowerCase();
    if (tag.includes('aliyuncaptcha')) captchaHits.push('aliyun_seamless');
    else if (tag.includes('g-recaptcha')) captchaHits.push('recaptcha');
    else if (tag.includes('h-captcha')) captchaHits.push('hcaptcha');
    else if (tag.includes('cf-turnstile')) captchaHits.push('cloudflare_turnstile');
  }
  let blocked = null;
  if (captchaHits.length) {
    const family = captchaHits.includes('aliyun_seamless') ? 'aliyun_seamless' : captchaHits[0];
    const supported = ['recaptcha', 'hcaptcha', 'cloudflare_turnstile'].includes(family);
    blocked = {
      reason: 'captcha',
      widget_family: family,
      supported_by_captcha_plugin: supported,
      human_required: !supported,
      page_action: null
    };
  }
  // 通用「长按类」人机挑战识别（Press and Hold / Press again / 长按 / 按住）。
  // 不绑定域名：只要可见按钮文案命中长按语义，且按钮自带 challenge/human/verify 上下文或页面存在 iframe，
  // 就返回结构化 blocked + suggested_action，Agent 可直接用通用 hold 动作处理。
  if (!blocked) {
    const holdRe = /press\s*(?:&|and)?\s*hold|press\s*again|长按|按住/i;
    const ctxRe = /challenge|human|verify|captcha|accessib|验证|人机/i;
    let hasVisibleIframe = false;
    try { hasVisibleIframe = deepQuery('iframe').some(isVisible); } catch (e) {}
    let holdName = '';
    try {
      for (const el of deepQuery('button,[role="button"],a,[tabindex],label')) {
        if (!isVisible(el)) continue;
        const label = clean(
          (el.getAttribute('aria-label') || '') + ' ' +
          (el.getAttribute('title') || '') + ' ' +
          (el.innerText || el.textContent || ''), 160);
        if (!label || !holdRe.test(label)) continue;
        if (ctxRe.test(label) || hasVisibleIframe) {
          holdName = /press\s*again/i.test(label) ? 'Press again' : (holdRe.exec(label)[0] || label);
          break;
        }
      }
    } catch (e) {}
    if (holdName) {
      blocked = {
        reason: 'challenge',
        widget_family: 'press_and_hold',
        supported_by_captcha_plugin: false,
        human_required: false,
        requires_interaction: true,
        frame: FRAME,
        hint_text: holdName,
        suggested_action: {
          action: 'hold',
          duration_ms: 5000,
          jitter: true,
          target_hint: {role: 'button', name_contains: holdName}
        }
      };
    }
  }

  // 候选元素
  const SEL = 'a[href],button,input:not([type="hidden"]),textarea,select,summary,[role="button"],[role="link"],[role="textbox"],[role="checkbox"],[role="radio"],[role="combobox"],[role="tab"],[role="menuitem"],[role="option"],[contenteditable=""],[contenteditable="true"],[onclick],h1,h2,h3,h4,[role="heading"],[role="alert"]';
  const seen = new Set();
  const filtered = [];
  for (const el of deepQuery(SEL)) {
    if (seen.has(el)) continue;
    seen.add(el);
    const t = el.tagName.toLowerCase();
    const ty = (el.getAttribute('type') || '').toLowerCase();
    const isFile = t === 'input' && ty === 'file';
    const visible = isVisible(el);
    if (!visible && !isFile) continue;
    if (modalEl && !deepContains(modalEl, el)) continue;
    const r = el.getBoundingClientRect();
    if (MODE === 'viewport' && !isFile && !inViewport(r)) continue;
    filtered.push({el, r, visible, isFile});
  }
  const totalElements = filtered.length;
  const slice = filtered.slice(OFFSET, OFFSET + MAXE);
  const elements = [];
  const handles = [];
  let focusedHandle = null;
  const newUid = () => {
    try {
      if (window.crypto && window.crypto.randomUUID) {
        return 'h_' + window.crypto.randomUUID().replace(/-/g, '').slice(0, 12);
      }
    } catch (e) {}
    return 'h_' + Math.random().toString(36).slice(2, 10) + Date.now().toString(36).slice(-4);
  };
  for (const item of slice) {
    const el = item.el, r = item.r;
    const t = el.tagName.toLowerCase();
    const ty = (el.getAttribute('type') || '').toLowerCase();
    const role = roleOf(el);
    const name = nameOf(el);
    const nameLower = name.toLowerCase();
    let uid = el.getAttribute('data-bk-uid');
    if (!uid) {
      uid = newUid();
      try { el.setAttribute('data-bk-uid', uid); } catch (e) {}
    }
    const frame = FRAME;
    const region = findRegion(el);
    const state = {
      visible: !!item.visible,
      enabled: !(el.disabled || el.getAttribute('aria-disabled') === 'true'),
      readonly: !!(el.readOnly || el.getAttribute('aria-readonly') === 'true'),
      checked: !!el.checked,
      selected: !!el.selected,
      expanded: el.getAttribute('aria-expanded') === 'true',
      focused: el === document.activeElement,
      offscreen: !inViewport(r)
    };
    if (el.getAttribute('aria-invalid') === 'true') state.invalid = true;
    const affordance = [];
    if (['link', 'button', 'menuitem', 'tab', 'option', 'checkbox', 'radio', 'switch'].includes(role)) affordance.push('click');
    if (['textbox', 'searchbox'].includes(role) || el.isContentEditable) affordance.push('fill', 'type');
    if (role === 'combobox') affordance.push('select');
    if (role === 'file' || item.isFile) affordance.push('upload');
    let risk = 'safe';
    if (/(删除|移除|清空|注销|delete|remove|destroy|reset all)/.test(nameLower)) risk = 'destructive';
    else if (/(支付|付款|下单|购买|结算|pay|buy|purchase|checkout)/.test(nameLower)) risk = 'payment';
    else if (/(提交|确认|登录|注册|保存|发送|发布|submit|confirm|login|sign in|sign up|save|send|publish|order)/.test(nameLower)) risk = 'submit';
    else if (role === 'link' && (el.getAttribute('href') || '').startsWith('http') && !String(el.getAttribute('href') || '').startsWith(location.origin)) risk = 'external';
    const out = {
      handle: uid,
      role: role,
      name: name,
      region: region,
      frame: frame,
      bbox: [Math.round(r.left), Math.round(r.top), Math.round(r.width), Math.round(r.height)],
      state: state,
      affordance: affordance,
      risk: risk
    };
    if (el.getAttribute('aria-description')) out.description = clean(el.getAttribute('aria-description'), 100);
    const href = el.getAttribute('href');
    if (href && role === 'link') out.href = String(href).slice(0, 160);
    if (t === 'input' || t === 'textarea' || t === 'select') {
      if (ty) out.type = ty;
      if (ty === 'password' || el.getAttribute('data-bk-secret') === '1') {
        out.secret = true;
        out.value_len = String(el.value || '').length;
      } else if (el.value !== undefined && el.value !== null && String(el.value) !== '') {
        out.value = String(el.value).slice(0, 80);
      }
    }
    if (el.isContentEditable) {
      const txt = clean(el.innerText || '', 80);
      if (txt) out.value = txt;
    }
    if (state.focused) focusedHandle = uid;
    elements.push(out);
    handles.push(uid);
    if (region && regionById[region]) regionById[region].handles.push(uid);
    if (modalInfo && modalEl && deepContains(modalEl, el)) modalInfo.handles.push(uid);
  }

  // 页面文本
  let bodyText = '';
  try { bodyText = (document.body ? document.body.innerText : '') || ''; } catch (e) {}
  bodyText = String(bodyText).replace(/\n{3,}/g, '\n\n').trim();
  const textTotal = bodyText.length;
  const textOut = {content: bodyText.slice(0, MT), total_chars: textTotal, truncated: textTotal > MT};

  // 登录/2FA 提示（不直接 blocked，避免登录任务无法填表）
  let loginForm = false, twoFactor = false;
  try {
    loginForm = deepQuery('input[type="password"]').some(isVisible);
    twoFactor = deepQuery('input[autocomplete="one-time-code"],input[name*="otp"],input[name*="code"]').some(el => isVisible(el) && (el.getAttribute('type') || '').toLowerCase() !== 'password');
  } catch (e) {}

  return {
    ok: true,
    url: location.href,
    title: document.title || '',
    page_state: {
      ready: document.readyState,
      loading: document.readyState === 'loading',
      modal: modalInfo,
      focused: focusedHandle,
      viewport: {width: vw, height: vh, dpr: dpr},
      scroll: {x: scrollX, y: scrollY, max_y: Math.max(0, (document.documentElement ? document.documentElement.scrollHeight : 0) - vh)},
      hints: {login_form: loginForm, two_factor: twoFactor}
    },
    blocked: blocked,
    regions: regionList,
    elements: elements,
    text: textOut,
    truncated: {elements: totalElements > OFFSET + elements.length, total_elements: totalElements, next_offset: (OFFSET + elements.length < totalElements) ? OFFSET + elements.length : null, text: textOut.truncated}
  };
}
"""


def _agent_state(session):
    if not hasattr(session, "_agent_snap_seq"):
        session._agent_snap_seq = 0
    if not hasattr(session, "_agent_last_obs"):
        session._agent_last_obs = None
    return session._agent_last_obs


def _diff(prev, cur):
    if not prev:
        return {
            "from_snapshot_id": None,
            "added": [], "removed": [], "changed": [],
            "url_changed": False, "title_changed": False,
            "blocked_changed": False,
        }
    prev_e = {e["handle"]: e for e in prev.get("elements", [])}
    cur_e = {e["handle"]: e for e in cur.get("elements", [])}
    added = [h for h in cur_e if h not in prev_e]
    removed = [h for h in prev_e if h not in cur_e]
    changed = []
    for h, c in cur_e.items():
        p = prev_e.get(h)
        if not p:
            continue
        cmp_keys = ("role", "name", "value", "check", "checked", "state", "risk")
        if any(p.get(k) != c.get(k) for k in ("role", "name", "value", "risk")) or p.get("state") != c.get("state"):
            changed.append(h)

    def bs(o):
        b = (o or {}).get("blocked")
        return None if not b else (b.get("reason"), b.get("widget_family"))

    return {
        "from_snapshot_id": prev.get("snapshot_id"),
        "added": added,
        "removed": removed,
        "changed": changed,
        "url_changed": prev.get("url") != cur.get("url"),
        "title_changed": prev.get("title") != cur.get("title"),
        "text_changed": ((prev.get("text") or {}).get("content") or "") != ((cur.get("text") or {}).get("content") or ""),
        "blocked_changed": bs(prev) != bs(cur),
    }


async def agent_observe(session, payload: dict | None = None, _auto_depth: int = 0) -> dict:
    payload = payload or {}
    mode = payload.get("mode") or "viewport"
    max_elements = max(1, min(300, int(payload.get("max_elements") or 120)))
    max_text = max(200, min(12000, int(payload.get("max_text") or 4000)))
    offset = max(0, int(payload.get("offset") or 0))
    include_screenshot = bool(payload.get("include_screenshot"))
    include_full_page = bool(payload.get("include_full_page"))

    frames = session._frames()
    all_elements, all_regions, frames_info = [], [], []
    main_data = None
    frame_blocked = None
    remaining = max_elements
    total_elements_sum = 0
    for idx, fr in enumerate(frames[:10]):
        if idx > 0 and remaining <= 0:
            break
        try:
            data = await fr.evaluate(OBSERVE_JS, {
                "max_elements": remaining if idx > 0 else max_elements,
                "offset": offset if idx == 0 else 0,
                "mode": mode,
                "max_text": max_text if idx == 0 else 0,
                "frame_index": idx,
            })
        except Exception as e:  # noqa: BLE001
            if idx == 0:
                raise
            frames_info.append({"index": idx, "error": str(e)[:160]})
            continue
        got = data.get("elements") or []
        total_elements_sum += int((data.get("truncated") or {}).get("total_elements", len(got)))
        if idx == 0:
            main_data = data
            remaining = max(0, max_elements - len(got))
        else:
            remaining = max(0, remaining - len(got))
            if data.get("blocked") and frame_blocked is None:
                frame_blocked = data.get("blocked")
                frame_blocked.setdefault("frame", idx)
            frames_info.append({
                "index": idx, "url": data.get("url"), "name": (fr.name or "")[:80],
                "refs_count": len(got),
            })
        all_elements.extend(got)
        all_regions.extend(data.get("regions") or [])

    if main_data is None:
        raise RuntimeError("主文档观察失败（页面可能已关闭）")

    _agent_state(session)
    session._agent_snap_seq += 1
    snapshot_id = f"snap_{session._agent_snap_seq:06d}"
    prev = session._agent_last_obs
    obs = {
        "schema_version": SCHEMA_VERSION,
        "snapshot_id": snapshot_id,
        "url": main_data.get("url") or session.page.url,
        "title": main_data.get("title") or await session._safe_title(),
        "page_state": main_data.get("page_state") or {},
        "blocked": main_data.get("blocked") or frame_blocked,
        "regions": all_regions,
        "elements": all_elements,
        "text": main_data.get("text") or {"content": "", "total_chars": 0, "truncated": False},
        "truncated": {
            "elements": len(all_elements) < total_elements_sum or (main_data.get("truncated") or {}).get("next_offset") is not None,
            "total_elements": total_elements_sum,
            "next_offset": (main_data.get("truncated") or {}).get("next_offset"),
            "text": bool((main_data.get("text") or {}).get("truncated")),
        },
    }
    try:
        info = session.info()
        obs["network"] = {
            "proxy": info.get("proxy"),
            "proxy_mode": info.get("proxy_mode"),
            "fallback": info.get("fallback"),
            "fallback_active": info.get("fallback_active"),
            "last_nav": info.get("last_nav"),
        }
    except Exception:
        _log_ignore(__name__, "line 504")
    if frames_info:
        obs["frames"] = frames_info
    obs["diff"] = _diff(prev, obs)
    session._agent_last_obs = obs

    # 验证码自动调度：仅当调用方显式开启 auto_captcha，且验证码族被 YesCaptcha 支持
    if obs.get("blocked") and payload.get("auto_captcha") and not _auto_depth:
        from .captcha_auto import try_auto_solve

        summary = await try_auto_solve(session, obs.get("blocked"), payload)
        if summary is not None:
            obs["captcha_auto"] = summary
            session._agent_last_obs = obs
            if summary.get("ok"):
                try:
                    await session.page.wait_for_timeout(300)
                except Exception:
                    _log_ignore(__name__, "line 522")
                next_payload = dict(payload)
                next_payload["auto_captcha"] = False
                solved_obs = await agent_observe(session, next_payload, _auto_depth=_auto_depth + 1)
                solved_obs["captcha_auto"] = summary
                solved_obs["captcha_solved_from"] = {
                    "snapshot_id": obs.get("snapshot_id"),
                    "url": obs.get("url"),
                    "blocked": obs.get("blocked"),
                }
                return solved_obs

    if include_screenshot:
        try:
            paths.SHOTS_DIR.mkdir(parents=True, exist_ok=True)
            p = paths.SHOTS_DIR / f"agent_{session.profile}_{snapshot_id}.png"
            await session.screenshot(path=str(p), full_page=include_full_page)
            obs["screenshot"] = {
                "path": str(p),
                "full_page": include_full_page,
                "marks": [
                    {"mark": i + 1, "handle": e["handle"], "bbox": e.get("bbox")}
                    for i, e in enumerate(all_elements[:120])
                ],
            }
        except Exception as e:  # noqa: BLE001
            obs["screenshot"] = {"error": f"{type(e).__name__}: {e}"}

    session._agent_last_obs = obs
    return obs
