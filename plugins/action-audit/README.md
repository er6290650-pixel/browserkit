# action-audit (builtin hook example)

A minimal local-only hook plugin showing the browserkit v1.13 plugin contract.

- Trigger: `after_action` (auto only when `bk plugin hooks on`; or manually `bk plugin hook after_action --payload '{"action":"click","ok":true}'`).
- Input: safe hook metadata JSON on stdin / `BK_PLUGIN_CONTEXT.hook_payload`.
- Output: `data/plugins/action-audit/audit.jsonl` with event/action/profile/ok/code/duration_ms.
- Never reads page content, cookies, URLs or credentials; no network access.

Disable: `bk plugin disable action-audit`; turn auto hooks off: `bk plugin hooks off`.
