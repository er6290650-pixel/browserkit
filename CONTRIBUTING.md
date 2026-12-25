# Contributing to browserkit / 贡献指南

Thanks for helping! A few ground rules that keep this project useful for agents. / 感谢参与，以下约定帮助项目持续对 Agent 友好：

## Good first PRs

- **fix:** engine launch issues on Linux/macOS, version bumps for Camoufox/Patchright
- **feat:** response-body improvements — `console_errors`, `changed` diff after actions, `find` by text (see roadmap issues)
- **docs:** translation, examples, troubleshooting entries in `docs/resilience-playbook.md`
- **provider:** new captcha/proxy adapters behind the existing adapter interface (never commit keys)

## Design rules (please keep)

1. **One command = one action = one JSON object.** Don't add multi-step magic to a primitive.
2. **Every reply carries a compass.** New commands must return `ok`, `code` on failure, and a `next_action` / `hint` when the caller has an obvious next step.
3. **Constraints belong in the response, not in docs only.** If the agent must remember something, put it in `hint`/`next_action`/`captcha_alert`.
4. **No secrets in repo.** Keys go in provider config; profiles/state go in `data/`.
5. **No site-specific workaround recipes in this repo.** Site packs live in the separate `browserkit-packs` repo under its acceptable-use policy.

## Dev setup

```bash
python -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"
python -m camoufox fetch
python -W ignore -m browserkit doctor
```

## Tests

`tests/smoke_test.py` and `tests/agent_protocol_regression.py` are end-to-end scripts that launch a real browser; the offline unit tests run in CI (`pytest -q tests/unit`). Run the smoke test before opening a PR that touches session/actions/captcha.

## Commit / PR

- Conventional commits preferred (`fix:`, `feat:`, `docs:`).
- One topic per PR; describe **what the agent sees differently** in the return body.
- By contributing you agree your work is licensed under Apache-2.0.