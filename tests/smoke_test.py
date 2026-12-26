"""browserkit 端到端冒烟测试：双引擎 + 快照/ref + 自然节奏输入 + 登录态导出导入 + Cookie 导出 + 代理池。"""
import copy
import sys
import threading
import time
from contextlib import contextmanager
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from browserkit import client, config, paths, privacy, proxy_pool  # noqa: E402

PASS, FAIL = [], []


def check(name, cond, detail=""):
    if cond:
        PASS.append(name)
        print(f"[PASS] {name}")
    else:
        FAIL.append(name)
        print(f"[FAIL] {name} :: {detail}")


class Quiet(SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass


@contextmanager
def trusted_export():
    """临时关闭导出脱敏（默认策略会隐藏 cookies），结束后恢复 runtime.json 原样。"""
    rt = config.load_runtime()
    had_trust = "trust" in rt
    prev_trust = copy.deepcopy(rt.get("trust")) if had_trust else None
    try:
        privacy.set_trust(enabled=True, hide=[])
        yield
    finally:
        rt2 = config.load_runtime()
        if had_trust:
            rt2["trust"] = prev_trust
        else:
            rt2.pop("trust", None)
        config.save_runtime(rt2)


def start_site():
    handler = partial(Quiet, directory=str(Path(__file__).parent / "site"))
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd, httpd.server_address[1]


def find_ref(snap, role, kw):
    for r in snap.get("refs", []):
        if r.get("role") == role and (kw in (r.get("name") or "") or kw in (r.get("placeholder") or "")):
            return r["ref"]
    return None


def test_proxy_pool():
    p = proxy_pool.parse_proxy_url("http://user:p%40ss@1.2.3.4:8080")
    check("proxy 解析", p == {"server": "http://1.2.3.4:8080", "username": "user", "password": "p@ss"}, str(p))
    try:
        proxy_pool.add_proxy("http://u:p@10.0.0.1:3128", label="smoke", pid="smoke_p")
    except ValueError:
        pass
    proxy_pool.report_proxy("smoke_p", ok=True)
    proxy_pool.set_mode("sticky")
    cfg = config.get_profile("default")
    cfg["proxy"] = "auto"  # v1.25：null=直连；显式 auto 才走代理池
    e1, m1 = proxy_pool.select_proxy("smoke_a", cfg)
    e2, m2 = proxy_pool.select_proxy("smoke_a", cfg)
    check("代理 sticky 绑定", e1 is not None and e2 is not None and e1["id"] == e2["id"], f"{m1}/{m2}")
    e3, _ = proxy_pool.select_proxy("smoke_a", cfg, forced="direct")
    check("代理 direct 直连", e3 is None)
    cfg.pop("proxy", None)
    e4, m4 = proxy_pool.select_proxy("smoke_a", cfg)
    check("代理 null 默认直连", e4 is None and m4 == "direct", f"{e4}/{m4}")
    proxy_pool.set_mode("round_robin")
    proxy_pool.rotate("smoke_a")
    proxy_pool.remove_proxy("smoke_p")
    proxy_pool.set_mode("sticky")
    check("代理池增删改", "smoke_p" not in [x["id"] for x in proxy_pool.load_doc()["proxies"]])

    # --- v1.2 代理增强：批量导入 / 去重 / 标签过滤 / 停用与健康优先 ---
    before_ids = {x["id"] for x in proxy_pool.load_doc()["proxies"]}
    if any(i in before_ids for i in ("tst1", "tst2", "tst3")):
        for pid in ("tst1", "tst2", "tst3"):
            proxy_pool.remove_proxy(pid)
    text = ("# 注释行\n"
            "1.2.3.4:8080|\n"
            "http://u:p@5.6.7.8:3128 chA\n"
            "socks5://9.9.9.9:1080\n"
            "1.2.3.4:8080\n"
            "badline\n")
    r = proxy_pool.import_proxies(text, label="t", prefix="tst")
    check("proxy 批量导入", r.get("added") == 3 and r.get("skipped") == 1 and r.get("errors") == 1, str(r)[:300])
    ch = proxy_pool.list_proxies(label="chA")
    check("proxy 按标签过滤", any(x["id"] == "tst2" for x in ch["proxies"]), str(ch)[:200])
    base_stats = proxy_pool.list_proxies().get("stats", {})
    proxy_pool.set_disabled("tst3", True)
    st = proxy_pool.list_proxies().get("stats", {})
    check("proxy 停用统计", st.get("disabled") == base_stats.get("disabled", 0) + 1 and st.get("total") == base_stats.get("total", 0), f"{base_stats} -> {st}")
    proxy_pool.report_proxy("tst1", ok=False, error="smoke: unhealthy")
    proxy_pool.report_proxy("tst2", ok=True)
    elig = [x["id"] for x in proxy_pool._eligible(proxy_pool.load_doc())]
    check("proxy 健康优先选路", "tst2" in elig and "tst1" not in elig and "tst3" not in elig, str(elig))
    for pid in ("tst1", "tst2", "tst3"):
        proxy_pool.remove_proxy(pid)
    remain = {x["id"] for x in proxy_pool.load_doc()["proxies"]}
    check("proxy 批量清理", not ({"tst1", "tst2", "tst3"} & remain), str(remain))


def test_camoufox(url):
    export_state_path = None
    cookies_path = None
    for name in ("smoke_fox", "smoke_fox2"):
        try:
            config.delete_profile(name, purge=True)
        except Exception:
            pass
    config.create_profile("smoke_fox", engine="camoufox", headless=True)
    r = client.api_open("smoke_fox", url=url, proxy="direct")
    check("camoufox 打开", r.get("ok") is True and r.get("engine") == "camoufox", str(r)[:300])
    if not r.get("ok"):
        return
    check("camoufox 快照含 refs", r.get("refs_count", 0) >= 3, str(r.get("refs")))
    u = find_ref(r, "textbox", "用户名")
    pw = find_ref(r, "textbox", "密码")
    btn = find_ref(r, "button", "登录")
    check("camoufox ref 定位", all([u, pw, btn]), f"{u},{pw},{btn}")
    r = client.api_action("smoke_fox", "fill", target=u, value="张三")
    check("camoufox fill", r.get("ok") is True, str(r))
    r = client.api_action("smoke_fox", "type", target=pw, text="secret123")
    check("camoufox 自然节奏输入", r.get("ok") is True, str(r))
    r = client.api_action("smoke_fox", "click", target=btn)
    check("camoufox click(ref)", r.get("ok") is True, str(r))
    time.sleep(0.5)
    r = client.api_action("smoke_fox", "snapshot")
    check("camoufox 点击后文本", "已登录: 张三" in r.get("text", ""), r.get("text", "")[:200])
    wd = client.api_action("smoke_fox", "eval", script="navigator.webdriver")
    check("camoufox navigator.webdriver=false", wd.get("result") is False, str(wd))
    ls = client.api_action("smoke_fox", "eval", script="localStorage.getItem('bk_user')")
    check("camoufox localStorage 写入", ls.get("result") == "张三", str(ls))
    r = client.api_action("smoke_fox", "scroll", direction="down", amount=900)
    check("camoufox 滚动", r.get("ok") is True and (r.get("scrolled_y") or 0) > 100, str(r))
    r = client.api_action("smoke_fox", "screenshot")
    check("camoufox 截图", r.get("ok") is True and Path(r["path"]).exists(), str(r))
    with trusted_export():
        r = client.api_action("smoke_fox", "export_state")
    export_state_path = r.get("path")
    check("camoufox 导出登录态", r.get("ok") is True and r.get("cookies", 0) >= 1 and Path(r["path"]).exists(), str(r))
    with trusted_export():
        r = client.api_action("smoke_fox", "export_cookies", format="netscape")
    cookies_path = r.get("path")
    ok = r.get("ok") is True and cookies_path and "bk_sid" in Path(cookies_path).read_text(encoding="utf-8")
    check("camoufox 导出 cookies.txt", ok, str(r))
    client.api_close("smoke_fox")
    # 新 profile 导入登录态验证
    config.create_profile("smoke_fox2", engine="camoufox", headless=True)
    r = client.api_open("smoke_fox2", proxy="direct")
    check("camoufox 第二个 profile 打开", r.get("ok") is True, str(r)[:200])
    r = client.api_action("smoke_fox2", "import_state", path=export_state_path)
    check("导入登录态", r.get("ok") is True and r.get("cookies_added", 0) >= 1, str(r))
    client.api_action("smoke_fox2", "goto", url=url)
    ls = client.api_action("smoke_fox2", "eval", script="localStorage.getItem('bk_user')")
    ck = client.api_action("smoke_fox2", "eval", script="document.cookie")
    check("导入后 localStorage 恢复", ls.get("result") == "张三", str(ls))
    check("导入后 cookie 恢复", "bk_sid=abc123" in str(ck.get("result")), str(ck))
    client.api_close("smoke_fox2")
    for p in (export_state_path, cookies_path):
        try:
            Path(p).unlink()
        except Exception:
            pass
    config.delete_profile("smoke_fox", purge=True)
    config.delete_profile("smoke_fox2", purge=True)


def test_chromium(url):
    name = "smoke_chrome"
    try:
        config.delete_profile(name, purge=True)
    except Exception:
        pass
    config.create_profile(name, engine="chromium", headless=True)
    r = client.api_open(name, url=url, proxy="direct")
    check("chromium 打开", r.get("ok") is True and r.get("engine") == "chromium", str(r)[:300])
    if not r.get("ok"):
        return
    u = find_ref(r, "textbox", "用户名")
    pw = find_ref(r, "textbox", "密码")
    btn = find_ref(r, "button", "登录")
    check("chromium ref 定位", all([u, pw, btn]), f"{u},{pw},{btn}")
    client.api_action(name, "fill", target=u, value="李四")
    r = client.api_action(name, "type", target=pw, text="pass456")
    check("chromium 自然节奏输入", r.get("ok") is True, str(r))
    r = client.api_action(name, "click", target=btn)
    check("chromium 平滑点击", r.get("ok") is True, str(r))
    time.sleep(0.5)
    r = client.api_action(name, "snapshot")
    check("chromium 点击后文本", "已登录: 李四" in r.get("text", ""), r.get("text", "")[:200])
    wd = client.api_action(name, "eval", script="navigator.webdriver")
    check("chromium navigator.webdriver=false", wd.get("result") is False, str(wd))
    with trusted_export():
        r = client.api_action(name, "export_state")
    ok = r.get("ok") is True and r.get("cookies", 0) >= 1
    check("chromium 导出登录态", ok, str(r))
    if r.get("path"):
        try:
            Path(r["path"]).unlink()
        except Exception:
            pass
    client.api_close(name)
    config.delete_profile(name, purge=True)


def test_features(name, engine, base, lab_url):
    """1.1.0 新能力：label 取名 / shadow DOM / iframe ref / hover / select / upload / 弹窗 / 下载 / 网络日志 / Cookie。"""
    try:
        config.delete_profile(name, purge=True)
    except Exception:
        pass
    config.create_profile(name, engine=engine, headless=True)
    r = client.api_open(name, url=lab_url, proxy="direct")
    check(f"{engine} 1.1 打开 lab 页", r.get("ok") is True, str(r)[:300])
    if not r.get("ok"):
        return
    try:
        em = next((x for x in r.get("refs", []) if x.get("role") == "textbox" and x.get("name") == "邮箱"), None)
        check(f"{engine} label[for] 取名", em is not None, str(r.get("refs"))[:400])
        fb = next((x for x in r.get("refs", []) if x.get("name") == "框架按钮"), None)
        check(f"{engine} 快照含 iframe 内 ref", fb is not None and fb.get("frame") == 1, str(fb))
        check(f"{engine} 快照 frames 列表",
              any(f.get("index") == 1 and "frame.html" in (f.get("url") or "") for f in r.get("frames", [])),
              str(r.get("frames")))
        sb = next((x for x in r.get("refs", []) if x.get("name") == "影子按钮"), None)
        check(f"{engine} 快照含 shadow DOM ref", sb is not None, str(r.get("refs"))[:400])
        if sb:
            rr = client.api_action(name, "click", target=sb["ref"])
            check(f"{engine} 点击 shadow DOM 按钮", rr.get("ok") is True, str(rr)[:200])
            t = client.api_action(name, "eval", script="document.getElementById('shadowout').textContent")
            check(f"{engine} shadow 点击生效", t.get("result") == "已点击影子", str(t))
        if fb:
            rr = client.api_action(name, "click", target=fb["ref"])
            check(f"{engine} 点击 iframe 内 ref", rr.get("ok") is True, str(rr)[:200])
            time.sleep(0.3)
            t = client.api_action(name, "eval", script="document.getElementById('fmsg').textContent")
            check(f"{engine} iframe 点击生效", t.get("result") == "iframe 已点击", str(t))
        # hover
        rr = client.api_action(name, "hover", target="#hoverbox")
        check(f"{engine} hover", rr.get("ok") is True, str(rr)[:200])
        t = client.api_action(name, "eval", script="getComputedStyle(document.getElementById('hovertip')).display")
        check(f"{engine} hover 生效", t.get("result") == "inline", str(t))
        # select
        fr = next((x for x in r.get("refs", []) if x.get("role") == "combobox"), None)
        if fr:
            rr = client.api_action(name, "select", target=fr["ref"], values=["banana"])
            t = client.api_action(name, "eval", script="document.getElementById('fruitout').textContent")
            check(f"{engine} select by value", rr.get("ok") is True and t.get("result") == "banana", f"{str(rr)[:200]} {t}")
            rr = client.api_action(name, "select", target="#fruit", label=["樱桃"])
            t = client.api_action(name, "eval", script="document.getElementById('fruitout').textContent")
            check(f"{engine} select by label", rr.get("ok") is True and t.get("result") == "cherry", f"{str(rr)[:200]} {t}")
        else:
            check(f"{engine} select ref 定位", False, str(r.get("refs"))[:300])
        # upload（隐藏的 file input）
        fi = next((x for x in r.get("refs", []) if x.get("role") == "file"), None)
        report = str(Path(__file__).parent / "site" / "report.txt")
        if fi:
            check(f"{engine} 隐藏 file input 入快照", fi.get("hidden") is True, str(fi))
            rr = client.api_action(name, "upload", target=fi["ref"], files=[report])
            t = client.api_action(name, "eval", script="document.getElementById('fileout').textContent")
            check(f"{engine} upload 生效", rr.get("ok") is True and t.get("result") == "report.txt", f"{str(rr)[:200]} {t}")
        else:
            check(f"{engine} file input ref 定位", False, str(r.get("refs"))[:300])
        # 弹窗
        client.api_action(name, "click", target="#btnconfirm")
        time.sleep(0.3)
        t = client.api_action(name, "eval", script="document.getElementById('dlgout').textContent")
        check(f"{engine} confirm 默认接受", t.get("result") == "confirm:true", str(t))
        client.api_action(name, "dialog", mode="accept", prompt_text="小豆")
        client.api_action(name, "click", target="#btnprompt")
        time.sleep(0.3)
        t = client.api_action(name, "eval", script="document.getElementById('dlgout').textContent")
        check(f"{engine} prompt 输入文本", t.get("result") == "prompt:小豆", str(t))
        client.api_action(name, "dialog", mode="dismiss")
        client.api_action(name, "click", target="#btnconfirm")
        time.sleep(0.3)
        t = client.api_action(name, "eval", script="document.getElementById('dlgout').textContent")
        check(f"{engine} confirm 取消(dismiss)", t.get("result") == "confirm:false", str(t))
        dlg = client.api_action(name, "dialog")
        check(f"{engine} 弹窗记录",
              dlg.get("count", 0) >= 3 and any(d.get("type") == "prompt" for d in dlg.get("dialogs", [])),
              str(dlg)[:300])
        client.api_action(name, "dialog", mode="accept", clear=True)
        # 下载
        rr = client.api_action(name, "click", target="#dl")
        time.sleep(0.1)
        dl = client.api_action(name, "downloads", wait_seconds=15)
        got = dl.get("downloads") or []
        ok = (rr.get("ok") is True and len(got) >= 1 and got[-1].get("status") == "done"
              and Path(got[-1].get("path") or "").exists()
              and "browserkit download ok" in Path(got[-1]["path"]).read_text(encoding="utf-8"))
        check(f"{engine} download 落盘", ok, f"{str(rr)[:150]} {str(dl)[:400]}")
        if got and got[-1].get("path"):
            try:
                Path(got[-1]["path"]).unlink()
            except Exception:
                pass
        # 网络日志
        nl = client.api_action(name, "netlog", filter="lab.html")
        ok = nl.get("ok") is True and any(e.get("status") == 200 and e.get("resource_type") == "document"
                                           for e in nl.get("entries", []))
        check(f"{engine} netlog 记录请求", ok, str(nl)[:400])
        nl2 = client.api_action(name, "netlog", resource_type="document", limit=5)
        check(f"{engine} netlog resource_type 过滤",
              nl2.get("ok") is True and all(e.get("resource_type") == "document" for e in nl2.get("entries", [])),
              str(nl2)[:300])
        # Cookie
        ck = client.api_action(name, "cookies", cookie_action="set", name="bk_t", value="v1", url=base + "/")
        check(f"{engine} cookies set", ck.get("ok") is True and ck.get("added") == 1, str(ck))
        e1 = client.api_action(name, "eval", script="document.cookie")
        check(f"{engine} cookies 写入生效", "bk_t=v1" in str(e1.get("result")), str(e1))
        cg = client.api_action(name, "cookies", cookie_action="get", urls=[base + "/"])
        check(f"{engine} cookies get", cg.get("ok") is True and any(c.get("name") == "bk_t" for c in cg.get("cookies", [])), str(cg)[:300])
        cc = client.api_action(name, "cookies", cookie_action="clear")
        e2 = client.api_action(name, "eval", script="document.cookie")
        check(f"{engine} cookies clear", cc.get("ok") is True and "bk_t=v1" not in str(e2.get("result")), str(e2))
        # 未打开会话的错误码
        rr = client.api_action("no_such_profile_bk", "snapshot")
        check(f"{engine} 未打开会话错误码", rr.get("ok") is False and rr.get("code") == "NOT_OPEN", str(rr)[:200])
    finally:
        client.api_close(name)
        config.delete_profile(name, purge=True)


def main():
    httpd, port = start_site()
    base = f"http://127.0.0.1:{port}"
    url = base + "/index.html"
    lab_url = base + "/lab.html"
    try:
        # 冒烟脚本验证真实导出/登录态，默认不信任模式会脱敏 cookies/storage；仅在测试期间临时信任，结束后恢复。
        with trusted_export():
            test_proxy_pool()
            test_camoufox(url)
            test_chromium(url)
            test_features("smoke_feat_fox", "camoufox", base, lab_url)
            test_features("smoke_feat_chrome", "chromium", base, lab_url)
    finally:
        httpd.shutdown()
        try:
            client.api_close("smoke_fox")
            client.api_close("smoke_fox2")
            client.api_close("smoke_chrome")
            client.api_close("smoke_feat_fox")
            client.api_close("smoke_feat_chrome")
        except Exception:
            pass
    print(f"\n===== 结果: {len(PASS)} 通过 / {len(FAIL)} 失败 =====")
    if FAIL:
        print("失败项:", FAIL)
        sys.exit(1)


if __name__ == "__main__":
    main()