# browserkit Community Marketplace / 社区插件市场

Local-first plugin marketplace for browserkit. It prioritizes **adapting tools and scripts that already exist** in the agent gjb toolkit (via `registry.json`) instead of re-inventing them; community contributions are plain JSON + zip/directory plugins with explicit permissions.

本地优先的 browserkit 插件市场：**优先适配 agent gjb 已有工具/脚本生态**（读取 `registry.json` 自动包装为 adapter），社区贡献以 JSON 清单 + zip/目录插件提交，权限显式声明。

## What is in the box / 仓库内置

| Path | Purpose / 用途 |
|---|---|
| `marketplace/index.json` | Curated community index (30 entries: captcha, download, capture, extract, automation, media, storage, browser extensions). 精选索引，条目均为已有开源工具/脚本/浏览器扩展的适配。 |
| `marketplace/schema.json` | JSON Schema for index entries and `plugin.json`. 清单与条目的 JSON Schema。 |
| `marketplace/CONTRIBUTING.md` | How to submit / review rules. 投稿与审核规则。 |
| `plugins/action-audit/` | Built-in hook plugin example (off by default via `hooks_auto=false`). 内置 hook 插件示例，默认不随动作触发。 |
| `docs/PLUGINS.md` | Full bilingual guide (lifecycle, permissions, security, CLI/MCP). 完整双语手册。 |

## Quick commands / 常用命令

```bash
bk plugin status                         # counts: installed / builtin / ecosystem adapters / curated / registries
bk plugin search download                # searches existing ecosystem adapters + curated + remote registries
bk plugin index                          # curated marketplace index (no network)
bk plugin info cat-catch                 # permissions, license, adaptation target
bk plugin install cat-catch              # adapt existing agent gjb tool (no code copied; enabled adapter)
bk plugin run cat-catch -- --help        # run enabled plugin, JSON-wrapped result
bk plugin new my-plugin --kind script    # scaffold
bk plugin validate ./my-plugin           # author self-check
bk plugin registry add https://example.org/browserkit-index.json
bk plugin registry update                # fetch metadata JSON only; never installs code
bk plugin ecosystem                      # third-party ecosystem matrix
bk plugin extension discover             # Chrome/Edge extensions: ecosystem + installed browser profiles
bk plugin extension install cat-catch --enable
bk plugin extension attach cat-catch-ext -p chrome
bk plugin userscript install demo.user.js --enable
bk plugin userscript attach us-demo -p default
```

## Trust & security model / 信任与安全模型

- **No auto-download / no auto-execute** when browsing or searching; `install` from HTTP(S) or registry `download_url` requires `--yes`; downloaded zips are checked for path traversal, 50MB limit, optional `sha256`.
- **Installed disabled by default** (`--enable` or `bk plugin enable <id>` required before `run`); local author scaffolding is enabled for convenience.
- **Hooks off by default** (`hooks_auto=false`); `bk plugin hooks on` enables auto dispatch after actions. Hook payloads contain only safe metadata (event/action/profile/ok/code/duration_ms), never page content or cookies.
- **Ecosystem adapters are wrappers**, not copies: they point at existing `tools/<id>/<id>.cmd` discovered via `registry.json`; disabling one is reversible.
- **Permissions are declared, not enforced by a sandbox**: `network`, `local_files`, `browser`, `credentials`, `clipboard` are shown in `info`/`list` for informed consent. Run untrusted plugins only after reviewing their source. Browser extension entries are not redistributed: install them from a local unpacked directory, `.zip`/`.crx`, or an extension already installed on this machine (`.crx` unpacking does not verify publisher signatures).

## License / 许可

Entries describe third-party tools and keep their upstream licenses in the `license` field; plugins you submit must declare a license in `plugin.json`. See repository `THIRD_PARTY_NOTICES.md` and `SECURITY.md`.
