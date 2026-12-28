"""通用 UI 控件动作：ARIA combobox 选择、长按保持（press-and-hold）、拖拽（drag/drag_to）。

这些动作都只依赖通用 DOM/ARIA 协议，不绑定任何具体站点：
- select_control：原生 <select> 走 select_option；其它带 role=combobox 的自定义下拉（Fluent UI、Ant Design、MUI 等）
  统一按「点击展开 → 等待 role=option → 按文本/下标匹配并点击 → 读回显示值」执行。
- perform_hold：用 Playwright 页面坐标系完成按下 → 保持（可选微抖动）→ 松开，
  避开操作系统 DPI 与窗口坐标换算，适配任意长按验证/长按按钮。
- perform_drag：通用拖拽：元素中心 → 另一个元素中心 / 页面坐标 / dx,dy 偏移，
  用页面坐标系 + 平滑轨迹（缓动 + 轻微弧线 + 分段移动），不绑定具体站点或 canvas 结构。
"""
from __future__ import annotations
from .log_utils import ignore as _log_ignore

import asyncio
import math
import random
import re
import time

from . import humanize


def _norm(s) -> str:
    return re.sub(r"\s+", " ", str(s or "")).strip().casefold()


_OPTIONS_JS = r"""
(args) => {
  const roots = [];
  const walk = (root) => {
    roots.push(root);
    let all = [];
    try { all = root.querySelectorAll('*'); } catch (e) {}
    for (const el of all) { if (el.shadowRoot) walk(el.shadowRoot); }
  };
  walk(document);
  const visible = (el) => {
    try {
      const st = window.getComputedStyle(el);
      if (st.visibility === 'hidden' || st.display === 'none' || parseFloat(st.opacity || '1') === 0) return false;
      const r = el.getBoundingClientRect();
      return r.width >= 2 && r.height >= 2;
    } catch (e) { return false; }
  };
  const token = args.token || '';
  const out = [];
  for (const root of roots) {
    let els = [];
    try { els = root.querySelectorAll('[role="option"]'); } catch (e) { continue; }
    for (const el of els) {
      if (!visible(el)) continue;
      const text = String(el.innerText || el.textContent || '').replace(/\s+/g, ' ').trim();
      const label = String(el.getAttribute('aria-label') || '').replace(/\s+/g, ' ').trim();
      const value = String(el.getAttribute('data-value') || el.getAttribute('value') || '').trim();
      let idx = out.length;
      try {
        if (token) { el.setAttribute('data-bk-opt', token); }
        idx = out.length;
      } catch (e) {}
      out.push({index: idx, text: text.slice(0, 200), label: label.slice(0, 200), value: value.slice(0, 120)});
    }
  }
  return out;
}
"""


def _match_option(options: list[dict], *, wanted=None, want_index=None) -> dict | None:
    if not options:
        return None
    if want_index is not None:
        idx = int(want_index)
        for o in options:
            if int(o.get("index", -1)) == idx:
                return o
        if 0 <= idx < len(options):
            return options[idx]
        return None
    w = _norm(wanted)
    if not w:
        return options[0]
    # 1) 完全匹配（text / label / value）
    for key in ("text", "label", "value"):
        for o in options:
            if _norm(o.get(key)) == w:
                return o
    # 2) 前缀 / 包含匹配
    for key in ("text", "label", "value"):
        for o in options:
            hay = _norm(o.get(key))
            if hay and (hay.startswith(w) or w in hay):
                return o
    return None


async def _visible_options(page, token: str) -> list[dict]:
    try:
        opts = await page.evaluate(_OPTIONS_JS, {"token": token})
        return opts if isinstance(opts, list) else []
    except Exception:
        return []


async def _wait_options(page, token: str, timeout_s: float = 2.5) -> list[dict]:
    deadline = time.monotonic() + max(0.2, timeout_s)
    while True:
        opts = await _visible_options(page, token)
        if opts:
            return opts
        if time.monotonic() >= deadline:
            return []
        await asyncio.sleep(0.08)


async def select_control(page, locator, *, values=None, label=None, index=None,
                         timeout_ms: int = 15000, engine_kind: str = "chromium") -> dict:
    """通用下拉选择：原生 select + ARIA combobox。返回 {ok, selected, mode, ...}。"""
    timeout_ms = int(timeout_ms or 15000)
    await locator.wait_for(state="visible", timeout=timeout_ms)
    try:
        is_native = bool(await locator.evaluate("(el) => el.tagName === 'SELECT'"))
    except Exception:
        is_native = False

    kw = {}
    if values is not None:
        vals = [str(v) for v in values] if isinstance(values, (list, tuple)) else [str(values)]
        kw["value"] = vals
    elif label is not None:
        labs = [str(v) for v in label] if isinstance(label, (list, tuple)) else [str(label)]
        kw["label"] = labs
    elif index is not None:
        idxs = [int(v) for v in index] if isinstance(index, (list, tuple)) else [int(index)]
        kw["index"] = idxs
    else:
        raise ValueError("select 需要 values / label / index 之一")

    if is_native:
        selected = await locator.select_option(timeout=timeout_ms, **kw)
        return {"ok": True, "mode": "native_select", "selected": selected}

    # ---- ARIA combobox / 自定义下拉 ----
    wanted = None
    want_index = None
    if values is not None:
        wanted = kw["value"][0]
    elif label is not None:
        wanted = kw["label"][0]
    elif index is not None:
        want_index = kw["index"][0]

    try:
        await locator.scroll_into_view_if_needed(timeout=min(5000, timeout_ms))
    except Exception:
        _log_ignore(__name__, "line 154")
    # 展开：优先平滑点击（Chromium），失败退回原生 click
    try:
        if engine_kind == "chromium":
            await humanize.human_click(page, locator)
        else:
            await locator.click(timeout=timeout_ms)
    except Exception:
        await locator.click(timeout=timeout_ms)

    token = f"bkopt{int(time.time() * 1000) % 100000000}"
    opts = await _wait_options(page, token, timeout_s=1.8)
    if not opts:
        # 有些 combobox 需要键盘展开
        try:
            await page.keyboard.press("ArrowDown")
        except Exception:
            _log_ignore(__name__, "line 171")
        opts = await _wait_options(page, token, timeout_s=1.5)
    if not opts:
        # 再点一次（首次可能被焦点/动画吞掉）
        try:
            await locator.click(timeout=min(timeout_ms, 5000))
        except Exception:
            _log_ignore(__name__, "line 178")
        opts = await _wait_options(page, token, timeout_s=1.5)

    hit = _match_option(opts, wanted=wanted, want_index=want_index)
    if hit is None:
        try:
            await page.keyboard.press("Escape")
        except Exception:
            _log_ignore(__name__, "line 186")
        avail = [o.get("text") or o.get("label") or o.get("value") for o in opts[:12]]
        return {"ok": False, "mode": "aria_combobox", "selected": [], "requested": wanted,
                "options": avail, "error": "未找到匹配的 role=option 选项"}

    opt_token = f"{token}i{hit.get('index', 0)}"
    # 重新标记唯一命中的选项，避免同名选项误点
    await page.evaluate(
        """(args) => {
          const roots = []; const walk = (root) => { roots.push(root);
            let all = []; try { all = root.querySelectorAll('*'); } catch (e) {}
            for (const el of all) { if (el.shadowRoot) walk(el.shadowRoot); } };
          walk(document);
          const vis = (el) => { try { const st = getComputedStyle(el);
            if (st.visibility === 'hidden' || st.display === 'none' || parseFloat(st.opacity || '1') === 0) return false;
            const r = el.getBoundingClientRect(); return r.width >= 2 && r.height >= 2; } catch (e) { return false; } };
          let i = 0;
          for (const root of roots) {
            let els = []; try { els = root.querySelectorAll('[role="option"]'); } catch (e) { continue; }
            for (const el of els) {
              if (!vis(el)) continue;
              if (i === args.index) { el.setAttribute('data-bk-opt-pick', args.token); }
              i += 1;
            }
          }
        }""",
        {"index": int(hit.get("index", 0)), "token": opt_token},
    )
    pick = page.locator(f'[data-bk-opt-pick="{opt_token}"]').first
    try:
        await pick.wait_for(state="visible", timeout=min(timeout_ms, 5000))
        try:
            if engine_kind == "chromium":
                await humanize.human_click(page, pick)
            else:
                await pick.click(timeout=min(timeout_ms, 5000))
        except Exception:
            await pick.click(timeout=min(timeout_ms, 5000))
    finally:
        try:
            await page.evaluate("(t) => document.querySelectorAll(`[data-bk-opt-pick=\"${t}\"]`).forEach(el => el.removeAttribute('data-bk-opt-pick'))", opt_token)
        except Exception:
            _log_ignore(__name__, "line 228")

    await asyncio.sleep(0.18)
    try:
        display = await locator.evaluate("""(el) => {
          const val = (el.value !== undefined && el.value !== null) ? String(el.value).trim() : '';
          const txt = String(el.innerText || el.textContent || '').replace(/\\s+/g, ' ').trim();
          const active = el.getAttribute('aria-activedescendant') || '';
          let activeText = '';
          if (active) {
            const rn = el.getRootNode ? el.getRootNode() : document;
            const ae = rn.getElementById ? rn.getElementById(active) : document.getElementById(active);
            if (ae) activeText = String(ae.innerText || ae.textContent || '').trim();
          }
          return {value: val, text: txt, active_text: activeText};
        }""")
    except Exception:
        display = {}
    chosen = (display.get("value") or display.get("active_text") or display.get("text")
              or hit.get("text") or hit.get("label") or hit.get("value") or "".join(map(str, kw.get("value") or kw.get("label") or [])))
    chosen = str(chosen).strip()
    selected = [chosen] if chosen else []
    return {"ok": True, "mode": "aria_combobox", "selected": selected,
            "requested": wanted, "option": hit, "display": display}


async def perform_hold(page, locator, *, hold_ms: int = 5000, button: str = "left",
                       jitter: bool = True, timeout_ms: int = 15000,
                       engine_kind: str = "chromium") -> dict:
    """在元素中心按住指定毫秒再松开。坐标全部由 Playwright CSS 像素坐标系提供。"""
    hold_ms = max(200, min(60000, int(hold_ms or 5000)))
    timeout_ms = int(timeout_ms or 15000)
    await locator.wait_for(state="visible", timeout=timeout_ms)
    try:
        await locator.scroll_into_view_if_needed(timeout=min(5000, timeout_ms))
    except Exception:
        _log_ignore(__name__, "line 264")
    box = None
    for _ in range(8):
        try:
            box = await locator.bounding_box()
        except Exception:
            box = None
        if box and box.get("width", 0) >= 2 and box.get("height", 0) >= 2:
            break
        await asyncio.sleep(0.1)
    if not box or box.get("width", 0) < 2 or box.get("height", 0) < 2:
        raise RuntimeError("长按目标没有可见尺寸（bounding_box 为空）")

    x = box["x"] + box["width"] * random.uniform(0.35, 0.65)
    y = box["y"] + box["height"] * random.uniform(0.35, 0.65)
    if engine_kind == "chromium":
        try:
            await humanize.human_move(page, x, y)
        except Exception:
            await page.mouse.move(x, y)
    else:
        await page.mouse.move(x, y)
    await asyncio.sleep(random.uniform(0.08, 0.18))

    t0 = time.perf_counter()
    actual = 0.0
    try:
        await page.mouse.down(button=button)
        deadline = t0 + hold_ms / 1000.0
        while True:
            now = time.perf_counter()
            if now >= deadline:
                break
            step = min(deadline - now, random.uniform(0.10, 0.22))
            if step > 0:
                await asyncio.sleep(step)
            if jitter:
                # 极小幅度抖动，且始终留在元素边界内，避免 pointerleave 重置长按进度
                jx = x + random.uniform(-0.5, 0.5)
                jy = y + random.uniform(-0.5, 0.5)
                jx = min(box["x"] + box["width"] - 2, max(box["x"] + 2, jx))
                jy = min(box["y"] + box["height"] - 2, max(box["y"] + 2, jy))
                try:
                    await page.mouse.move(jx, jy)
                except Exception:
                    _log_ignore(__name__, "line 309")
        actual = round((time.perf_counter() - t0) * 1000, 1)
    finally:
        try:
            await page.mouse.up(button=button)
        except Exception:
            _log_ignore(__name__, "line 315")
    await asyncio.sleep(0.12)
    return {"ok": True, "held_ms": actual, "requested_ms": hold_ms, "button": button,
            "point": [round(x, 1), round(y, 1)],
            "box": [round(box["x"], 1), round(box["y"], 1), round(box["width"], 1), round(box["height"], 1)]}


async def _locator_point(locator, *, timeout_ms: int, label: str, center: bool = False) -> tuple[float, float, dict]:
    """等待元素可见并取页面坐标系中的投放点（Playwright bounding_box 相对主 frame 视口）。"""
    await locator.wait_for(state="visible", timeout=timeout_ms)
    try:
        await locator.scroll_into_view_if_needed(timeout=min(5000, timeout_ms))
    except Exception:
        _log_ignore(__name__, "line 328")
    box = None
    for _ in range(8):
        try:
            box = await locator.bounding_box()
        except Exception:
            box = None
        if box and box.get("width", 0) >= 2 and box.get("height", 0) >= 2:
            break
        await asyncio.sleep(0.1)
    if not box or box.get("width", 0) < 2 or box.get("height", 0) < 2:
        raise RuntimeError(f"{label}目标没有可见尺寸（bounding_box 为空）")
    if center:
        fx, fy = 0.5, 0.5
    else:
        fx, fy = random.uniform(0.35, 0.65), random.uniform(0.35, 0.65)
    x = box["x"] + box["width"] * fx
    y = box["y"] + box["height"] * fy
    return x, y, box


def _box_dict(box: dict | None) -> list[float] | None:
    if not box:
        return None
    return [round(box["x"], 1), round(box["y"], 1), round(box["width"], 1), round(box["height"], 1)]


async def perform_drag(page, source_locator=None, *, dest_locator=None,
                       source_point=None, dest_point=None, dx=None, dy=None,
                       steps: int | None = None, duration_ms: int | None = None,
                       hold_before_ms: int = 140, hold_after_ms: int = 120,
                       button: str = "left", jitter: bool = True,
                       timeout_ms: int = 15000, engine_kind: str = "chromium") -> dict:
    """通用拖拽：按下源点 → 缓动轨迹移动 → 在目标点松开。

    目标优先级：dest_locator（元素中心）> dest_point（页面坐标）> dx/dy（相对源点偏移）。
    源/目标可位于任意 iframe（bounding_box 已换算到主 frame 视口坐标）。
    """
    timeout_ms = int(timeout_ms or 15000)
    if dest_locator is None and dest_point is None and dx is None and dy is None:
        raise ValueError("drag 需要目标元素（to_target/dest_locator）、目标坐标（to_x/to_y）或偏移（dx/dy）之一")

    source_box = None
    dest_box = None
    if source_locator is not None:
        x1, y1, source_box = await _locator_point(source_locator, timeout_ms=timeout_ms, label="拖拽源", center=False)
    elif source_point is not None:
        x1, y1 = float(source_point[0]), float(source_point[1])
    else:
        raise ValueError("drag 需要源元素（target/source_locator）或源坐标（from_x/from_y）")

    if dest_locator is not None:
        # 先让目标元素可见，再回头确认源元素仍可见；拖拽通常发生在同一视口内。
        try:
            await dest_locator.wait_for(state="visible", timeout=timeout_ms)
            await dest_locator.scroll_into_view_if_needed(timeout=min(5000, timeout_ms))
        except Exception:
            _log_ignore(__name__, "line 385")
        if source_locator is not None:
            try:
                await source_locator.scroll_into_view_if_needed(timeout=min(5000, timeout_ms))
            except Exception:
                _log_ignore(__name__, "line 390")
            x1, y1, source_box = await _locator_point(source_locator, timeout_ms=timeout_ms, label="拖拽源", center=False)
        x2, y2, dest_box = await _locator_point(dest_locator, timeout_ms=timeout_ms, label="拖拽目标", center=True)
    elif dest_point is not None:
        x2, y2 = float(dest_point[0]), float(dest_point[1])
    else:
        x2, y2 = float(x1) + float(dx or 0), float(y1) + float(dy or 0)

    ddx, ddy = x2 - x1, y2 - y1
    dist = math.hypot(ddx, ddy)
    if dist < 0.5:
        raise ValueError("drag 起点和终点几乎重合")
    n_steps = int(steps or max(14, min(48, round(dist / 16.0))))
    n_steps = max(2, min(120, n_steps))
    if duration_ms is not None:
        move_total = max(0.05, min(10.0, float(duration_ms) / 1000.0))
    else:
        move_total = max(0.12, min(3.0, dist / 900.0 + random.uniform(0.12, 0.28)))
    per_step = move_total / n_steps

    # 平滑移动：先移到起点，按下停顿，再沿缓动曲线带一点垂直弧度移动。
    if engine_kind == "chromium":
        try:
            await humanize.human_move(page, x1, y1)
        except Exception:
            await page.mouse.move(x1, y1)
    else:
        await page.mouse.move(x1, y1)
    await asyncio.sleep(random.uniform(0.08, 0.18))

    nx, ny = (-ddy / dist, ddx / dist) if dist > 8 else (0.0, 0.0)
    arc = random.uniform(-1.0, 1.0) * min(4.0, max(1.0, dist * 0.012)) if (jitter and dist > 12) else 0.0
    t0 = time.perf_counter()
    try:
        await page.mouse.down(button=button)
        await asyncio.sleep(max(0.03, random.uniform(hold_before_ms * 0.8, hold_before_ms * 1.25) / 1000.0))
        for i in range(1, n_steps + 1):
            t = i / n_steps
            e = t * t * (3 - 2 * t)  # smoothstep
            px = x1 + ddx * e + nx * arc * math.sin(math.pi * e)
            py = y1 + ddy * e + ny * arc * math.sin(math.pi * e)
            if jitter and 0 < i < n_steps:
                px += random.uniform(-0.4, 0.4)
                py += random.uniform(-0.4, 0.4)
            await page.mouse.move(px, py)
            await asyncio.sleep(max(0.005, per_step * random.uniform(0.75, 1.25)))
        await asyncio.sleep(max(0.02, random.uniform(hold_after_ms * 0.75, hold_after_ms * 1.25) / 1000.0))
    finally:
        try:
            await page.mouse.up(button=button)
        except Exception:
            _log_ignore(__name__, "line 441")
    actual_ms = round((time.perf_counter() - t0) * 1000, 1)
    await asyncio.sleep(0.08)
    return {
        "ok": True,
        "from_point": [round(x1, 1), round(y1, 1)],
        "to_point": [round(x2, 1), round(y2, 1)],
        "dx": round(ddx, 1),
        "dy": round(ddy, 1),
        "steps": n_steps,
        "duration_ms": actual_ms,
        "button": button,
        "source_box": _box_dict(source_box),
        "dest_box": _box_dict(dest_box),
    }
