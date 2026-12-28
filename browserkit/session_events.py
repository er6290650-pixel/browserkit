"""Session lifecycle and browser-event mixin (dialogs, downloads, network log).

Extracted from session.py to keep the core Session class focused on page actions.
"""
from __future__ import annotations
from .log_utils import ignore as _log_ignore

import asyncio
import re
import time

from . import paths

_BAD_FILENAME = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_NET_MAX = 1000
_NET_INDEX_MAX = 3000
_DIALOG_MAX = 50


def _safe_filename(name):
    name = _BAD_FILENAME.sub("_", str(name or "download.bin").strip()) or "download.bin"
    return name[:120]


class SessionEventsMixin:
    async def init(self):
        try:
            self.ctx.on("page", self._attach_page)
        except Exception:
            _log_ignore(__name__, "line 29")
        pages = self.ctx.pages
        self.page = pages[0] if pages else await self.ctx.new_page()
        for p in list(self.ctx.pages):
            self._attach_page(p, attach_cdp=False)
        await self._attach_cdp(self.page)
        try:
            await self.page.bring_to_front()
        except Exception:
            _log_ignore(__name__, "line 38")


    def _attach_page(self, page, attach_cdp=True):
        try:
            if not any(p is page for p in self._attached):
                self._attached.append(page)
                page.on("dialog", self._on_dialog_event)
                page.on("download", self._on_download_event)
                page.on("request", self._on_request)
                page.on("response", self._on_response)
                page.on("requestfailed", self._on_request_failed)
                page.on("console", self._on_console_event)
                page.on("pageerror", self._on_page_error)
            if attach_cdp:
                self._spawn(self._attach_cdp(page))
        except Exception:
            _log_ignore(__name__, "line 55")


    async def _attach_cdp(self, page):
        """v1.10：补丁版 Chromium 的 page.on('console'/'pageerror') 不透出页面 console.* / 未捕获异常，
        通过 CDP Runtime 通道补齐（不启用 Log.entryAdded，避免与 page.on('console') 的资源错误重复）。"""
        try:
            if any(p is page for p, _ in self._cdp) or id(page) in self._cdp_attaching:
                return
            self._cdp_attaching.add(id(page))
            try:
                cdp = await self.ctx.new_cdp_session(page)
                cdp.on("Runtime.consoleAPICalled", self._on_cdp_console)
                cdp.on("Runtime.exceptionThrown", self._on_cdp_exception)
                await cdp.send("Runtime.enable")
                self._cdp.append((page, cdp))
            finally:
                self._cdp_attaching.discard(id(page))
        except Exception:
            _log_ignore(__name__, "line 74")


    def _on_cdp_console(self, ev):
        try:
            if str((ev or {}).get("type") or "").lower() != "error":
                return
            parts = []
            for a in (ev.get("args") or []):
                if not isinstance(a, dict):
                    continue
                val = a.get("value")
                if val is None:
                    val = a.get("description")
                if val is not None:
                    parts.append(str(val))
            if parts:
                self._record_error("console", " ".join(parts))
        except Exception:
            _log_ignore(__name__, "line 93")


    def _on_cdp_exception(self, ev):
        try:
            d = (ev or {}).get("exceptionDetails") or {}
            ex = d.get("exception") or {}
            txt = ex.get("description") or d.get("text") or "Uncaught exception"
            self._record_error("pageerror", str(txt).splitlines()[0] if str(txt) else "pageerror")
        except Exception:
            _log_ignore(__name__, "line 103")


    def _spawn(self, coro):
        try:
            task = asyncio.ensure_future(coro)
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)
            return task
        except Exception:
            return None


    def alive(self):
        try:
            return any(not p.is_closed() for p in self.ctx.pages)
        except Exception:
            return False


    def ensure_live_page(self):
        try:
            if self.page is not None and not self.page.is_closed():
                return
        except Exception:
            _log_ignore(__name__, "line 128")
        try:
            pages = [p for p in self.ctx.pages if not p.is_closed()]
            if pages:
                self.page = pages[-1]
                self._attach_page(self.page)
        except Exception:
            _log_ignore(__name__, "line 135")


    def _record_error(self, kind, text):
        try:
            t = str(text or "").strip()
            if not t:
                return
            self._error_seq += 1
            self._errors.append({"seq": self._error_seq, "type": kind, "text": t[:300],
                                 "at": time.strftime("%H:%M:%S")})
        except Exception:
            _log_ignore(__name__, "line 147")


    def _on_console_event(self, msg):
        try:
            if str(getattr(msg, "type", "") or "").lower() != "error":
                return
            txt = getattr(msg, "text", None)
            if callable(txt):
                txt = txt()
            self._record_error("console", txt or str(msg))
        except Exception:
            _log_ignore(__name__, "line 159")


    def _on_page_error(self, err):
        self._record_error("pageerror", err)


    def _on_dialog_event(self, dialog):
        self._spawn(self._handle_dialog(dialog))


    async def _handle_dialog(self, dialog):
        rec = {"type": getattr(dialog, "type", "alert"), "message": getattr(dialog, "message", ""),
               "default_value": getattr(dialog, "default_value", ""), "at": time.strftime("%Y-%m-%d %H:%M:%S")}
        try:
            if self.dialog_mode == "dismiss":
                await dialog.dismiss()
                rec["action"] = "dismissed"
            elif rec["type"] == "prompt":
                val = self.dialog_prompt_text if self.dialog_prompt_text is not None else (rec.get("default_value") or "")
                await dialog.accept(val)
                rec["action"] = "accepted"
                rec["value"] = val
            else:
                await dialog.accept()
                rec["action"] = "accepted"
        except Exception as e:  # noqa: BLE001
            rec["error"] = str(e)[:200]
        self.dialogs.append(rec)
        if len(self.dialogs) > _DIALOG_MAX:
            del self.dialogs[:-_DIALOG_MAX]


    def dialog_config(self, mode=None, prompt_text=None, clear=False):
        if mode:
            if mode not in ("accept", "dismiss"):
                raise ValueError("dialog mode 只能是 accept / dismiss")
            self.dialog_mode = mode
        if prompt_text is not None:
            self.dialog_prompt_text = str(prompt_text)
        if clear:
            self.dialogs.clear()
        return {"ok": True, "mode": self.dialog_mode, "prompt_text": self.dialog_prompt_text,
                "count": len(self.dialogs), "dialogs": list(self.dialogs)}


    def _download_dir(self):
        d = paths.DOWNLOADS_DIR / self.profile
        d.mkdir(parents=True, exist_ok=True)
        return d


    def _on_download_event(self, download):
        try:
            rec = {"name": _safe_filename(getattr(download, "suggested_filename", "") or "download.bin"),
                   "url": (getattr(download, "url", "") or "")[:300],
                   "status": "downloading", "path": None, "size": None,
                   "at": time.strftime("%Y-%m-%d %H:%M:%S")}
            self.downloads.append(rec)
            task = asyncio.ensure_future(self._save_download(download, rec))
            self._pending_downloads.add(task)
            task.add_done_callback(self._pending_downloads.discard)
        except Exception:
            _log_ignore(__name__, "line 222")


    async def _save_download(self, download, rec):
        try:
            d = self._download_dir()
            target = d / rec["name"]
            if target.exists():
                stem, suf = target.stem, target.suffix
                n = 1
                while (d / f"{stem}-{n}{suf}").exists():
                    n += 1
                target = d / f"{stem}-{n}{suf}"
            await download.save_as(str(target))
            rec.update(status="done", path=str(target), size=target.stat().st_size if target.exists() else None)
        except Exception as e:  # noqa: BLE001
            rec.update(status="failed", error=str(e)[:200])


    async def get_downloads(self, wait_seconds=0):
        deadline = time.time() + max(0.0, float(wait_seconds or 0))
        wait_for_new = (not self.downloads) and deadline > time.time()
        while time.time() < deadline:
            if self._pending_downloads:
                await asyncio.wait(list(self._pending_downloads), timeout=max(0.05, deadline - time.time()))
                continue
            if wait_for_new and not self.downloads:
                # Camoufox(humanize) 等场景下载事件可能晚 1~3 秒才到：尚无记录时等一等新下载出现
                await asyncio.sleep(0.2)
                continue
            break
        return {"ok": True, "dir": str(paths.DOWNLOADS_DIR / self.profile),
                "pending": len(self._pending_downloads), "downloads": list(self.downloads)}


    def _net_key(req):
        return getattr(req, "_guid", None) or id(req)


    def _new_net_entry(self, req, now):
        entry = {"seq": self._net_seq, "method": getattr(req, "method", ""), "url": (getattr(req, "url", "") or "")[:500],
                 "resource_type": getattr(req, "resource_type", ""), "status": None, "at": round(now - self.opened_at, 3)}
        self._net_seq += 1
        self.net.append(entry)
        if len(self._net_index) > _NET_INDEX_MAX:
            live = set(id(e) for e in self.net)
            self._net_index = {k: v for k, v in self._net_index.items() if id(v["entry"]) in live}
        return entry


    def _on_request(self, req):
        try:
            key = self._net_key(req)
            if key in self._net_index:
                return
            now = time.time()
            entry = self._new_net_entry(req, now)
            self._net_index[key] = {"entry": entry, "t0": now}
        except Exception:
            _log_ignore(__name__, "line 281")


    def _on_response(self, resp):
        try:
            req = resp.request
            key = self._net_key(req)
            slot = self._net_index.get(key)
            if slot is None:
                now = time.time()
                entry = self._new_net_entry(req, now)
                slot = {"entry": entry, "t0": now}
                self._net_index[key] = slot
            entry = slot["entry"]
            entry["status"] = resp.status
            entry["ok"] = bool(resp.ok)
            try:
                ct = (resp.headers or {}).get("content-type", "")
                if ct:
                    entry["content_type"] = ct[:80]
            except Exception:
                _log_ignore(__name__, "line 302")
            entry["duration_ms"] = int((time.time() - slot["t0"]) * 1000)
            self._spawn(self._fill_sizes(req, entry))
        except Exception:
            _log_ignore(__name__, "line 306")


    async def _fill_sizes(self, req, entry):
        try:
            s = await req.sizes()
            entry["bytes"] = int(s.get("responseBodySize", 0) or 0) + int(s.get("responseHeadersSize", 0) or 0)
        except Exception:
            _log_ignore(__name__, "line 314")


    def _on_request_failed(self, req):
        try:
            slot = self._net_index.get(self._net_key(req))
            if slot is not None:
                slot["entry"]["failed"] = str(getattr(req, "failure", "") or "failed")[:200]
        except Exception:
            _log_ignore(__name__, "line 323")


    def netlog(self, limit=100, filter=None, resource_type=None, clear=False):
        entries = list(self.net)
        if filter:
            fl = str(filter).lower()
            entries = [e for e in entries if fl in (e.get("url") or "").lower()]
        if resource_type:
            entries = [e for e in entries if (e.get("resource_type") or "").lower() == str(resource_type).lower()]
        total = len(entries)
        if limit is None or int(limit) <= 0:
            out = entries
        else:
            out = entries[-int(limit):]
        if clear:
            self.net.clear()
            self._net_index.clear()
        return {"ok": True, "total": total, "count": len(out), "entries": out}
