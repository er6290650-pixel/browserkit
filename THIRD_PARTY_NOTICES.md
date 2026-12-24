# 开源组件与许可

browserkit 本体（`browserkit/` 下的整合代码：守护进程、CLI、MCP、代理池、登录态、拟人化、配置管理）是本工具包自写的胶水层，可自由修改。

集成的开源项目：

| 组件 | 用途 | 许可 | 来源 |
|---|---|---|---|
| Camoufox / Camoucat（含 camoucore、fpgen、BrowserForge 思路的指纹生成） | Firefox 内核级指纹伪装、拟人输入（humanize）、GeoIP 匹配 | MPL-2.0 | https://github.com/daijro/camoufox ・ https://camoufox.com |
| Patchright (Python) | Playwright 的去检测分支，驱动系统 Chrome/Edge | Apache-2.0 | https://github.com/Kaliiiiiiiiii-Vinyzu/patchright-python |
| Playwright (Python) | 浏览器自动化底层 API | Apache-2.0 | https://github.com/microsoft/playwright-python |
| GeoIP AIO (daijro) / MaxMind GeoLite 数据 | 按代理出口 IP 自动匹配时区/语言/坐标 | 见上游说明 | camoufox fetch 自动下载 |
| fpgen 指纹模型（scrapfly/fingerprint-generator） | 指纹属性取值数据 | 见上游说明 | https://github.com/scrapfly/fingerprint-generator |

拟人化模块 `browserkit/humanize.py` 为自写实现（贝塞尔鼠标轨迹 + 随机抖动、变速逐字输入、分段滚轮），参考了社区类人化项目的通用做法，未复制其代码。

合规提示：指纹伪装与多账号隔离能力请仅用于你有权访问的站点、自有账号、自动化测试、隐私保护与授权数据采集；遵守目标站点服务条款与当地法律法规。