"""v1.9 指纹一致性自检：把页面真实信号与 profile 声明/当前运行模式逐项比对。

v1.20.1 增补：对齐真机屏幕/DPR、保留原生 UA-CH、增加主世界/Worker/iframe 一致性与真机屏幕基线对照。
不是「伪造更多指纹」，而是回答：这个会话对外看起来是不是自洽、是否与真机一致？
检查项：webdriver、UA/platform/声明的 OS、locale/languages、时区、Client Hints、屏幕/硬件、WebGL、
canvas、Worker/iframe 一致性、UA-CH 高熵元数据、窗口外框；输出 score + pass/warn/fail 明细。
"""
from __future__ import annotations


SIGNALS_JS = r"""
async () => {
  const safe = (fn, d = null) => { try { return fn(); } catch (e) { return d; } };
  const safeAsync = async (fn, d = null) => { try { return await fn(); } catch (e) { return d; } };
  const nav = window.navigator || {};
  const out = {
    secureContext: !!window.isSecureContext,
    ua: nav.userAgent || "",
    platform: nav.platform || "",
    language: nav.language || "",
    languages: Array.from(nav.languages || []),
    webdriver: !!nav.webdriver,
    hardwareConcurrency: nav.hardwareConcurrency || null,
    deviceMemory: (typeof nav.deviceMemory === "undefined") ? null : nav.deviceMemory,
    maxTouchPoints: nav.maxTouchPoints || 0,
    timezone: safe(() => Intl.DateTimeFormat().resolvedOptions().timeZone, null),
    timezoneOffsetMin: safe(() => new Date().getTimezoneOffset(), null),
    screen: {
      width: safe(() => screen.width, 0),
      height: safe(() => screen.height, 0),
      availWidth: safe(() => screen.availWidth, 0),
      availHeight: safe(() => screen.availHeight, 0),
      colorDepth: safe(() => screen.colorDepth, 0),
      pixelDepth: safe(() => screen.pixelDepth, 0),
      dpr: safe(() => window.devicePixelRatio, 0),
    },
    window: {
      innerWidth: safe(() => window.innerWidth, 0),
      innerHeight: safe(() => window.innerHeight, 0),
      outerWidth: safe(() => window.outerWidth, 0),
      outerHeight: safe(() => window.outerHeight, 0),
    },
    uaData: nav.userAgentData ? {
      brands: safe(() => Array.from(nav.userAgentData.brands || []), []),
      mobile: safe(() => !!nav.userAgentData.mobile, false),
      platform: safe(() => nav.userAgentData.platform || "", ""),
    } : null,
    page: { url: safe(() => location.href, ""), title: safe(() => document.title, "") },
  };
  out.uaHigh = await safeAsync(async () => {
    if (!window.isSecureContext || !nav.userAgentData || typeof nav.userAgentData.getHighEntropyValues !== "function") return null;
    const h = await nav.userAgentData.getHighEntropyValues(["architecture", "bitness", "brands", "fullVersionList", "mobile", "model", "platform", "platformVersion", "uaFullVersion", "wow64"]);
    return {
      brands: Array.from(h.brands || []),
      fullVersionList: Array.from(h.fullVersionList || []),
      fullVersion: h.uaFullVersion || "",
      platform: h.platform || "",
      platformVersion: h.platformVersion || "",
      architecture: h.architecture || "",
      model: h.model || "",
      mobile: !!h.mobile,
      bitness: h.bitness || "",
      wow64: !!h.wow64,
    };
  }, null);
  out.worker = await safeAsync(() => new Promise((resolve) => {
    try {
      const src = "self.onmessage=()=>postMessage({language:navigator.language,languages:Array.from(navigator.languages||[]),ua:navigator.userAgent,platform:navigator.platform,hardwareConcurrency:navigator.hardwareConcurrency});";
      const w = new Worker(URL.createObjectURL(new Blob([src], { type: "text/javascript" })));
      let done = false;
      const fin = (v) => { if (done) return; done = true; try { w.terminate(); } catch (e) {} resolve(v); };
      w.onmessage = (e) => fin((e && e.data) || null);
      w.onerror = () => fin(null);
      w.postMessage(1);
      setTimeout(() => fin(null), 1200);
    } catch (e) { resolve(null); }
  }), null);
  out.iframe = await safeAsync(() => {
    const f = document.createElement("iframe");
    f.style.display = "none";
    (document.body || document.documentElement).appendChild(f);
    const n = f.contentWindow.navigator;
    const o = {
      language: n.language || "",
      languages: Array.from(n.languages || []),
      ua: n.userAgent || "",
      platform: n.platform || "",
      webdriver: !!n.webdriver,
    };
    f.remove();
    return o;
  }, null);
  out.webgl = safe(() => {
    const c = document.createElement("canvas");
    const gl = c.getContext("webgl") || c.getContext("experimental-webgl");
    if (!gl) return null;
    const dbg = gl.getExtension("WEBGL_debug_renderer_info");
    return {
      vendor: dbg ? gl.getParameter(dbg.UNMASKED_VENDOR_WEBGL) : gl.getParameter(gl.VENDOR),
      renderer: dbg ? gl.getParameter(dbg.UNMASKED_RENDERER_WEBGL) : gl.getParameter(gl.RENDERER),
    };
  }, null);
  out.canvas = safe(() => {
    const c = document.createElement("canvas");
    c.width = 140; c.height = 40;
    const x = c.getContext("2d");
    if (!x) return null;
    x.fillStyle = "#f60"; x.fillRect(0, 0, 140, 40);
    x.fillStyle = "#069"; x.font = "bold 14px Arial";
    x.fillText("browserkit-fp", 8, 26);
    const s = c.toDataURL();
    let h = 0;
    for (let i = 0; i < s.length; i++) { h = ((h << 5) - h + s.charCodeAt(i)) | 0; }
    return String(h >>> 0);
  }, null);
  // v1.21：CDP 协议层离线探针（Runtime.enable 的 Error.stack getter 侧效应 + 常见自动化全局变量 + getter 原生性）
  out.cdp = safe(() => {
    const r = { runtimeEnableLeak: null, automationGlobals: [], webdriverGetterNative: null, error: null };
    try {
      let accessed = false;
      const err = new Error("bk-cdp-probe");
      Object.defineProperty(err, "stack", {
        configurable: true, enumerable: false,
        get() { accessed = true; return ""; }
      });
      console.debug(err);
      r.runtimeEnableLeak = !!accessed;
    } catch (e) { r.error = String(e).slice(0, 160); }
    try {
      const keys = Object.getOwnPropertyNames(window);
      r.automationGlobals = keys.filter((k) => /^(__playwright|__pw|__puppeteer|__selenium|cdc_|domAutomation|_selenium|__webdriver)/i.test(k) || /playwright/i.test(k)).slice(0, 20);
    } catch (e) {}
    try {
      const d = Object.getOwnPropertyDescriptor(Navigator.prototype, "webdriver");
      if (d && d.get) r.webdriverGetterNative = /\[native code\]/.test(Function.prototype.toString.call(d.get));
    } catch (e) {}
    return r;
  }, null);
  // v1.21：WebRTC 候选探针（仅本地空 STUN，不访问外部服务器；用于发现代理会话暴露内网/真实 IP）
  out.webrtc = await safeAsync(() => new Promise((resolve) => {
    if (typeof RTCPeerConnection === "undefined") { resolve({ available: false, blocked: true, candidates: [], privateIps: [], publicIps: [], mdns: [], error: null }); return; }
    const res = { available: true, blocked: false, candidates: [], privateIps: [], publicIps: [], mdns: [], error: null };
    let pc = null, done = false, timer = null;
    const finish = (v) => {
      if (done) return; done = true;
      if (timer) { try { clearTimeout(timer); } catch (e) {} }
      try { if (pc) pc.close(); } catch (e) {}
      resolve(v || res);
    };
    try {
      pc = new RTCPeerConnection({ iceServers: [] });
      pc.createDataChannel("bk-probe");
      pc.onicecandidate = (e) => {
        try {
          if (!e || !e.candidate) { finish(res); return; }
          const c = String(e.candidate.candidate || "");
          res.candidates.push(c.slice(0, 300));
          const parts = c.trim().split(/\s+/);
          const addr = parts[4] || "";
          const typ = parts[7] || "";
          const isMdns = /\.local$/i.test(addr);
          const priv = /^(10\.|192\.168\.|172\.(1[6-9]|2\d|3[0-1])\.|127\.|169\.254\.)/.test(addr) || /^(fc|fd|fe80|::1)/i.test(addr);
          if (isMdns) { if (!res.mdns.includes(addr)) res.mdns.push(addr); }
          else if (priv) { if (!res.privateIps.includes(addr)) res.privateIps.push(addr); }
          else if (addr && /[0-9a-f]/i.test(addr)) { if (!res.publicIps.includes(addr)) res.publicIps.push(addr); }
          if (typ === "relay") res.relay = true;
        } catch (e) {}
      };
      pc.createOffer().then((o) => pc.setLocalDescription(o)).catch((e) => { res.error = String(e).slice(0, 160); finish(res); });
      timer = setTimeout(() => finish(res), 1200);
    } catch (e) {
      res.blocked = true; res.error = String(e).slice(0, 160); finish(res);
    }
  }), null);
  return out;
}
"""

from .fingerprint_analysis import (  # noqa: F401
    _OS_EXPECT, _check, _norm, _same_langs, _summarize_checks, analyze,
)
