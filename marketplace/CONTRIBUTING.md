# Contributing to the Marketplace / 社区市场投稿

We welcome plugins that are **general-purpose, local-friendly, and lawful**: extractors, download adapters, accessibility/QA helpers, archival tools, local media processors, and workflow hooks that make browser agents more useful without targeting a specific third-party site's protections.

欢迎提交**通用、本地友好、合法合规**的插件：抽取器、下载适配、可访问性/QA 辅助、归档工具、本地媒体处理与工作流 hook；不接受仅针对某第三方站点防护的绕过类插件。

## Two ways to contribute / 两种投稿方式

### 1) Adapter entry (preferred / 优先)

If a community tool already has a CLI and is installed in your agent gjb toolkit (`tools/<id>/<id>.cmd` in `registry.json`), add an entry to `marketplace/index.json`:

```json
{
  "id": "yt-dlp",
  "name": "yt-dlp 通用音视频下载器",
  "version": "1.0.0",
  "description": "...",
  "category": "download",
  "author": "your-name",
  "license": "Unlicense",
  "homepage": "https://github.com/yt-dlp/yt-dlp",
  "tags": ["download", "video"],
  "permissions": ["local_files", "network"],
  "type": "adapter",
  "compat": {"toolkit_id": "ytdlp", "kind": "existing-tool"},
  "bk_min_version": "1.13.0"
}
```

### 2) Packaged plugin / 打包插件

Create a directory with `plugin.json`, `main.py` (or `hooks`), `README.md`, `LICENSE`, and package it as a zip served over HTTPS. Add a catalog entry:

```json
{
  "id": "my-plugin", "name": "My Plugin", "version": "0.1.0",
  "description": "What it does and its boundaries.",
  "category": "workflow", "author": "your-name", "license": "MIT",
  "homepage": "https://github.com/you/my-plugin",
  "permissions": ["local_files"], "type": "script",
  "entry": {"type": "python", "file": "main.py"},
  "download_url": "https://github.com/you/my-plugin/releases/download/v0.1.0/my-plugin-0.1.0.zip",
  "sha256": "<64-hex sha256 of the zip>",
  "bk_min_version": "1.13.0"
}
```

## Review checklist / 审核清单

- `bk plugin validate <path>` passes; `bk plugin new` scaffold structure is respected.
- Permissions are minimal and honest (`network`, `local_files`, `browser`, `credentials`, `clipboard`). Explain each in README.
- No credential exfiltration, no hidden network calls, no auto-install of other software at import time, no targeting third-party access controls.
- License and upstream attribution included; description is bilingual or includes key English terms.
- Version is semver; `bk_min_version` matches the APIs used.
- Remote zip is HTTPS, immutable release URL, `sha256` provided.

## Review process / 流程

1. Open a PR modifying `marketplace/index.json` (and optionally `marketplace/plugins/<id>/` for example packages).
2. Keep `updated_at` current and entries sorted/clean.
3. Maintainers run `bk plugin doctor`, `bk plugin validate`, and a local smoke test of `install` + `run`.
4. Malicious, spammy, or ambiguous entries are rejected; maintainers may delist entries and ask for fixes.

## License of index / 索引许可

The index JSON and docs are Apache-2.0 (same as browserkit). Each plugin keeps its own license.
