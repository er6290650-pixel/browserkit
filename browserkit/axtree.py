"""v1.7.0 无障碍树（可访问性树）。

- Chromium 引擎：优先走 CDP `Accessibility.getFullAXTree`（真·无障碍树，含 role/name/层级）。
- 其他引擎（Camoufox/Gecko）或 CDP 失败：回退到页面内 DOM/ARIA 语义树（landmark + heading + 可交互元素的 role/name）。

输出统一为扁平节点列表：{"role", "name", "depth", "ref"?}，可直接给 AI 当页面骨架，省掉大量 refs 文本。
"""
from __future__ import annotations

AX_JS = r"""
(args) => {
  const MAX = (args && args.max) || 200;
  const nodes = [];
  const VIS = (el) => {
    const st = window.getComputedStyle(el);
    if (st.display === 'none' || st.visibility === 'hidden') return false;
    const r = el.getBoundingClientRect();
    return r.width >= 1 && r.height >= 1;
  };
  const ROLES = {
    header: 'banner', nav: 'navigation', main: 'main', footer: 'contentinfo',
    aside: 'complementary', form: 'form', section: 'region', article: 'article',
    h1: 'heading', h2: 'heading', h3: 'heading', h4: 'heading', h5: 'heading', h6: 'heading',
    img: 'img', ul: 'list', ol: 'list', li: 'listitem', table: 'table', dialog: 'dialog',
    button: 'button', select: 'combobox', textarea: 'textbox', summary: 'button',
    a: 'link', input: 'textbox'
  };
  const roleOf = (el) => {
    const explicit = (el.getAttribute('role') || '').trim();
    if (explicit) return explicit.split(/\s+/)[0];
    const t = el.tagName.toLowerCase();
    if (t === 'input') {
      const ty = (el.getAttribute('type') || 'text').toLowerCase();
      if (ty === 'hidden') return null;
      if (ty === 'checkbox') return 'checkbox';
      if (ty === 'radio') return 'radio';
      if (ty === 'submit' || ty === 'button' || ty === 'reset') return 'button';
      if (ty === 'file') return 'file';
      if (ty === 'search') return 'searchbox';
      return 'textbox';
    }
    if (t === 'a') return el.hasAttribute('href') ? 'link' : null;
    if (t === 'img') return el.getAttribute('alt') ? 'img' : null;
    if (t === 'section' || t === 'article') {
      // 仅带名字的区域才算 landmark，避免整页噪声
      const nm = (el.getAttribute('aria-label') || el.getAttribute('aria-labelledby') || '').trim();
      return nm ? ROLES[t] : null;
    }
    return ROLES[t] || null;
  };
  const nameOf = (el, role) => {
    let n = (el.getAttribute('aria-label') || '').trim();
    if (!n && el.getAttribute('aria-labelledby')) {
      n = el.getAttribute('aria-labelledby').split(/\s+/).map(id => {
        const x = document.getElementById(id); return x ? (x.innerText || x.textContent || '') : '';
      }).join(' ').trim();
    }
    if (!n && el.labels && el.labels.length) {
      n = Array.from(el.labels).map(x => (x.innerText || x.textContent || '')).join(' ').trim();
    }
    const t = el.tagName.toLowerCase();
    if (!n && t === 'img') n = el.getAttribute('alt') || '';
    if (!n && t === 'input' && (el.type === 'submit' || el.type === 'button' || el.type === 'reset')) n = el.value || '';
    if (!n) n = el.getAttribute('placeholder') || el.getAttribute('title') || el.getAttribute('name') || '';
    if (!n && role !== 'textbox' && role !== 'combobox' && role !== 'searchbox' && role !== 'checkbox' && role !== 'radio') {
      n = (el.innerText || el.textContent || '').trim();
    } else if (!n && el.value) {
      n = el.value;
    }
    return String(n).replace(/\s+/g, ' ').trim().slice(0, 100);
  };
  const depthOf = (el) => {
    let d = 0, p = el.parentElement;
    while (p && d < 44) { d++; p = p.parentElement; }
    return d;
  };
  const all = document.querySelectorAll('*');
  for (const el of all) {
    if (nodes.length >= MAX) break;
    const role = roleOf(el);
    if (!role) continue;
    if (!VIS(el)) continue;
    const name = nameOf(el, role);
    if (!name && !['main', 'navigation', 'banner', 'contentinfo', 'complementary', 'form', 'img'].includes(role)) continue;
    const item = {role: role, name: name, depth: depthOf(el)};
    if (role === 'heading') item.level = Number((el.tagName.match(/^H(\d)$/) || [0, 1])[1]);
    const ref = el.getAttribute('data-bk-ref');
    if (ref) item.ref = ref;
    if (el.tagName === 'INPUT') { const ty = (el.getAttribute('type') || 'text').toLowerCase(); if (ty) item.type = ty; }
    nodes.push(item);
  }
  return {nodes: nodes, count: nodes.length, generator: 'dom-aria'};
}
"""


async def _dom_ax(session, max_nodes: int) -> dict:
    frames = session._frames()[:1] or []
    if not frames:
        return {"ok": False, "code": "NO_PAGE", "error": "页面没有可用 frame"}
    data = await frames[0].evaluate(AX_JS, {"max": int(max_nodes)})
    return data


def _flatten_cdp(nodes: list[dict], max_nodes: int) -> list[dict]:
    by_id = {n.get("nodeId"): n for n in nodes}
    roots = [n for n in nodes if not n.get("parentId")]
    root = roots[0] if roots else (nodes[0] if nodes else None)
    out: list[dict] = []

    def walk(n, depth):
        if n is None or len(out) >= max_nodes:
            return
        rid = n.get("nodeId")
        role = ((n.get("role") or {}).get("value") or "").strip()
        name = ((n.get("name") or {}).get("value") or "").strip().replace("\n", " ")[:100]
        ignored = bool(n.get("ignored"))
        if not ignored and role and role not in ("none", "generic", "InlineTextBox", "StaticText") or (role in ("StaticText",) and name):
            if role and (role != "StaticText" or name):
                item = {"role": role, "name": name, "depth": depth}
                props = {p.get("name"): (p.get("value") or {}).get("value") for p in (n.get("properties") or [])}
                if role == "heading" and props.get("level"):
                    item["level"] = props.get("level")
                if props.get("modal"):
                    item["modal"] = True
                if props.get("disabled"):
                    item["disabled"] = True
                out.append(item)
        for cid in (n.get("childIds") or []):
            w = (depth + 1) if (not ignored and role not in ("none", "generic", "StaticText")) else depth
            walk(by_id.get(cid), w)

    walk(root, 0)
    return out[:max_nodes]


async def ax_tree(session, max_nodes: int = 200) -> dict:
    max_nodes = max(1, min(int(max_nodes or 200), 600))
    # 1) Chromium CDP 真无障碍树
    if getattr(session, "engine_kind", "") == "chromium":
        try:
            cdp = await session.ctx.new_cdp_session(session.page)
            try:
                await cdp.send("Accessibility.enable")
                res = await cdp.send("Accessibility.getFullAXTree", {"depth": -1})
                flat = _flatten_cdp(res.get("nodes") or [], max_nodes)
                if flat:
                    return {"ok": True, "source": "cdp", "generator": "Accessibility.getFullAXTree",
                            "count": len(flat), "nodes": flat,
                            "hint": "role/name 即无障碍语义；带 ref 的可直接用 bk click eN（CDP 树无 ref，需操作请用 snap 的 refs）"}
            finally:
                try:
                    await cdp.detach()
                except Exception:
                    pass
        except Exception:
            pass
    # 2) 回退：DOM/ARIA 语义树（两引擎通用）
    try:
        data = await _dom_ax(session, max_nodes)
        nodes = data.get("nodes") or []
        return {"ok": True, "source": "dom", "generator": "dom-aria", "count": len(nodes), "nodes": nodes,
                "hint": "role/name/ref 是页面语义骨架；带 ref 的为当前快照 ref（先用 snap 或 snap --ax 再 ax 可拿到 ref）"}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "code": "AX_FAILED", "error": f"{type(e).__name__}: {e}"}