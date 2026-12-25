# Third-Party Notices / 开源组件与许可

browserkit 本体（`browserkit/` 下的整合代码：守护进程、CLI、MCP、代理池、登录态、自然交互、配置管理）是本工具包自写的胶水层，可自由修改。

集成的开源项目：

| Component / 组件 | Purpose / 用途 | License / 许可 | Source / 来源 |
|---|---|---|---|
| Camoufox / Camoucat（含 camoucore、fpgen、BrowserForge 思路的环境参数生成） | Firefox 内核级浏览器环境参数、交互节拍（humanize）、GeoIP 匹配 | MPL-2.0 | https://github.com/daijro/camoufox ・ https://camoufox.com |
| Patchright (Python) | Playwright 的去检测分支，驱动系统 Chrome/Edge | Apache-2.0 | https://github.com/Kaliiiiiiiiii-Vinyzu/patchright-python |
| Playwright (Python) | 浏览器自动化底层 API | Apache-2.0 | https://github.com/microsoft/playwright-python |
| GeoIP AIO (daijro) / MaxMind GeoLite 数据 | 按代理出口 IP 自动匹配时区/语言/坐标 | 见上游说明 | camoufox fetch 自动下载 |
| fpgen 环境参数模型（scrapfly/fingerprint-generator） | 环境参数取值数据 | 见上游说明 | https://github.com/scrapfly/fingerprint-generator |

本地偏好画像模块 `browserkit/preferences.py` 为纯标准库自写实现，仅**概念参考** Mozilla Places `frecency`（频次 × 时间衰减）公开排序文档（https://github.com/mozilla-firefox/firefox/blob/main/browser/components/urlbar/docs/ranking.md ，Firefox 属 MPL-2.0）；未复制 Mozilla 任何源代码，也不依赖 Firefox。该模块仅本地运行、用于用户个人偏好调整，详见 `SECURITY.md` 免责声明。

自然交互模块 `browserkit/humanize.py` 为自写实现（贝塞尔鼠标轨迹 + 随机抖动、变速逐字输入、分段滚轮），参考了社区类人化项目的通用做法，未复制其代码。

合规提示：受管浏览器环境与多账号隔离能力请仅用于你有权访问的站点、自有账号、自动化测试、隐私保护与授权数据采集；遵守目标站点服务条款与当地法律法规。