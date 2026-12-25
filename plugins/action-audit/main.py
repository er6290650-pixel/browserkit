"""action-audit: example browserkit hook plugin (local-only, no network).

Input: hook payload JSON on stdin (safe metadata only) and BK_PLUGIN_CONTEXT env.
Output: JSON line on stdout; appends one JSONL row under data/plugins/action-audit/audit.jsonl.
"""
import json
import os
import sys
from datetime import datetime
from pathlib import Path


def main():
    raw = sys.stdin.read() if not sys.stdin.isatty() else ""
    try:
        payload = json.loads(raw) if raw.strip() else {}
    except Exception:
        payload = {}
    safe = {k: payload.get(k) for k in ("event", "at", "action", "profile", "ok", "code", "duration_ms") if payload.get(k) is not None}
    try:
        data_dir = Path(os.environ.get("BK_DATA_DIR") or ".")
        out_dir = data_dir / "plugins" / "action-audit"
        out_dir.mkdir(parents=True, exist_ok=True)
        row = {"ts": datetime.now().isoformat(timespec="seconds"), **safe}
        with open(out_dir / "audit.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
        print(json.dumps({"ok": True, "handled": safe.get("event"), "action": safe.get("action"), "written": True}, ensure_ascii=False))
        return 0
    except Exception as e:  # noqa: BLE001
        print(json.dumps({"ok": False, "error": f"{type(e).__name__}: {e}"}, ensure_ascii=False))
        return 1


if __name__ == "__main__":
    sys.exit(main())
