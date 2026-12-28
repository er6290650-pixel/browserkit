"""自然节奏输入（interaction pacing）：真实鼠标轨迹 + 点击节奏 + 键盘输入 + 惯性滚动。

- 鼠标轨迹优先复用开源库 **cursory**（Patchright 作者 Vinyzu 维护，基于真实鼠标轨迹数据集，
  支持曲线、超调、修正与多峰速度；MIT/Apache 许可）。未安装时退回内置贝塞尔轨迹。
- 点击增加 press/release 间隔；打字用对数正态节奏（词边界/标点停顿、偶发思考停顿）；
  滚动做惯性衰减并偶尔停顿，模拟阅读。
- Chromium(Patchright) 走本模块；Camoufox 引擎在驱动层已开 humanize=True。
"""
from .log_utils import ignore as _log_ignore
import asyncio
import math
import random

try:  # 开源真实轨迹库
    from cursory import generate_trajectory as _cursory_traj
except Exception:  # pragma: no cover
    _cursory_traj = None

_MOUSE = {}


async def human_pause(a=0.05, b=0.18):
    await asyncio.sleep(random.uniform(a, b))


def _idle_start(page):
    vp = page.viewport_size or {"width": 1280, "height": 720}
    return (random.uniform(vp["width"] * 0.2, vp["width"] * 0.8),
            random.uniform(vp["height"] * 0.2, vp["height"] * 0.8))


async def human_move(page, x, y):
    key = id(page)
    start = _MOUSE.get(key)
    if start is None:
        start = _idle_start(page)
    sx, sy = start
    dist = math.hypot(x - sx, y - sy)
    if dist < 4:
        await page.mouse.move(x, y)
        _MOUSE[key] = (x, y)
        return

    used_cursory = False
    if _cursory_traj is not None and dist > 12:
        try:
            directness = random.uniform(0.55, 0.82)
            pts, times = _cursory_traj((sx, sy), (x, y), frequency=60,
                                       frequency_randomizer=1, directness=directness)
            if len(pts) >= 3:
                prev_t = times[0] if times else 0
                n = len(pts)
                stride = 1 if n <= 90 else max(1, n // 90)
                for i in range(stride, n, stride):
                    px, py = pts[i]
                    dt_ms = (times[i] - prev_t) if i < len(times) else 16
                    prev_t = times[i] if i < len(times) else prev_t
                    if i != n - 1:
                        px += random.uniform(-0.6, 0.6)
                        py += random.uniform(-0.6, 0.6)
                    await page.mouse.move(px, py)
                    await asyncio.sleep(max(0.001, min(dt_ms, 90)) / 1000.0)
                # 最终落点精确修正
                await page.mouse.move(x, y)
                used_cursory = True
        except Exception:
            used_cursory = False

    if not used_cursory:
        steps = max(10, min(70, int(dist / random.uniform(7, 14))))
        # 垂直方向随机偏移的控制点，形成自然弧线；长距离加一点过冲+回修
        bow = random.uniform(0.12, 0.28) * random.choice((-1, 1))
        cx = (sx + x) / 2 + bow * (y - sy)
        cy = (sy + y) / 2 - bow * (x - sx)
        ox = x + random.uniform(-6, 6) if dist > 300 else x
        oy = y + random.uniform(-6, 6) if dist > 300 else y
        for i in range(1, steps + 1):
            t = i / steps
            e = 1 - (1 - t) ** 3
            px = (1 - e) ** 2 * sx + 2 * (1 - e) * e * cx + e ** 2 * ox
            py = (1 - e) ** 2 * sy + 2 * (1 - e) * e * cy + e ** 2 * oy
            px += random.uniform(-1.2, 1.2)
            py += random.uniform(-1.2, 1.2)
            await page.mouse.move(px, py)
            await asyncio.sleep(random.uniform(0.006, 0.02) * (1.7 if i < 3 else 1.0))
            if i == steps // 2 and random.random() < 0.15:
                await asyncio.sleep(random.uniform(0.04, 0.12))
        if dist > 300:
            await asyncio.sleep(random.uniform(0.03, 0.08))
            await page.mouse.move(x, y)

    _MOUSE[key] = (x, y)
    await human_pause(0.05, 0.16)


async def human_click(page, locator, button="left", click_count=1):
    try:
        await locator.scroll_into_view_if_needed(timeout=5000)
    except Exception:
        _log_ignore(__name__, "line 99")
    box = await locator.bounding_box()
    if not box:
        await locator.click(button=button, click_count=click_count)
        return
    tx = box["x"] + box["width"] * random.uniform(0.3, 0.7)
    ty = box["y"] + box["height"] * random.uniform(0.3, 0.7)
    await human_move(page, tx, ty)
    await human_pause(0.04, 0.14)
    if int(click_count) == 1:
        await page.mouse.down(button=button)
        await asyncio.sleep(random.uniform(0.05, 0.13))
        await page.mouse.up(button=button)
    else:
        await page.mouse.click(tx, ty, button=button, click_count=click_count)


async def human_type(page, text):
    for ch in text:
        await page.keyboard.type(ch)
        # 对数正态节奏：多数键 50~100ms，长尾偶发慢键
        delay = random.lognormvariate(math.log(0.07), 0.32)
        delay = max(0.025, min(0.35, delay))
        if ch in " ，。,.!?；;：:":
            delay += random.uniform(0.06, 0.22)
        elif ch == "\n":
            delay += random.uniform(0.1, 0.3)
        if random.random() < 0.035:
            delay += random.uniform(0.18, 0.45)
        await asyncio.sleep(delay)


async def human_scroll(page, dy):
    remaining = abs(dy)
    sign = 1 if dy > 0 else -1
    await human_pause(0.04, 0.12)
    while remaining > 0:
        # 惯性：开始步幅大、越到后面越细
        ratio = max(0.15, remaining / max(abs(dy), 1))
        step = min(remaining, random.uniform(55, 150) * (0.6 + 0.5 * ratio))
        await page.mouse.wheel(0, sign * step)
        remaining -= step
        await asyncio.sleep(random.uniform(0.035, 0.11))
        if random.random() < 0.12:
            # 阅读停顿
            await asyncio.sleep(random.uniform(0.2, 0.55))
    await human_pause(0.12, 0.3)
