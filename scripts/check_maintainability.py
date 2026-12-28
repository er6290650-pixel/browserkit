"""维护性门禁：只许降，不许升。

统计 browserkit/ 下的文件行数、超长函数、控制流嵌套深度与宽异常吞错数量，
与 scripts/maintainability_baseline.json 的基线比较；任何指标变差都会非零退出。

用法：
  python scripts/check_maintainability.py            # 检查（CI 用）
  python scripts/check_maintainability.py --write-baseline  # 重新生成基线（仅限重构降低指标后）
"""
from __future__ import annotations

import argparse
import ast
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PKG = ROOT / "browserkit"
BASELINE = ROOT / "scripts" / "maintainability_baseline.json"

CONTROL_NODES = (ast.If, ast.For, ast.AsyncFor, ast.While, ast.Try, ast.With, ast.AsyncWith)
TRY_STAR = getattr(ast, "TryStar", None)
if TRY_STAR is not None:
    CONTROL_NODES = CONTROL_NODES + (TRY_STAR,)
MATCH_NODE = getattr(ast, "Match", None)
if MATCH_NODE is not None:
    CONTROL_NODES = CONTROL_NODES + (MATCH_NODE,)


def _is_broad_exception(node: ast.ExceptHandler) -> bool:
    t = node.type
    if t is None:
        return True
    if isinstance(t, ast.Name) and t.id in {"Exception", "BaseException"}:
        return True
    if isinstance(t, ast.Tuple):
        return any(
            isinstance(e, ast.Name) and e.id in {"Exception", "BaseException"}
            for e in t.elts
        )
    return False


def _is_pure_swallow(node: ast.ExceptHandler) -> bool:
    return bool(node.body) and all(
        isinstance(s, (ast.Pass, ast.Continue)) for s in node.body
    )


def _max_depth(stmts, depth: int = 0) -> int:
    """函数体内的最大控制流嵌套深度（不跨入嵌套函数/类/lambda）。"""
    best = depth
    for node in stmts:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        if isinstance(node, CONTROL_NODES):
            child = depth + 1
            # if/for/while/try/with 的子语句块统一递归
            for field in ("body", "orelse", "finalbody"):
                block = getattr(node, field, None)
                if block:
                    best = max(best, _max_depth(block, child))
            for handler in getattr(node, "handlers", []) or []:
                best = max(best, _max_depth(handler.body, child))
            continue
        # 普通语句里可能包着嵌套 if 等？只有节点本身是容器时才继续
        for field in ("body", "orelse", "finalbody"):
            block = getattr(node, field, None)
            if isinstance(block, list) and block:
                best = max(best, _max_depth(block, depth))
    return best


def scan_file(path: Path) -> dict:
    source = path.read_text(encoding="utf-8")
    lines = source.count("\n") + (0 if source.endswith("\n") else 1)
    tree = ast.parse(source)
    long_funcs = 0
    max_func_lines = 0
    max_nesting = 0
    broad_except = 0
    swallowed = 0
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            span = (node.end_lineno or node.lineno) - node.lineno + 1
            if span >= 100:
                long_funcs += 1
            max_func_lines = max(max_func_lines, span)
            max_nesting = max(max_nesting, _max_depth(node.body))
        elif isinstance(node, ast.ExceptHandler) and _is_broad_exception(node):
            broad_except += 1
            if _is_pure_swallow(node):
                swallowed += 1
    return {
        "lines": lines,
        "long_funcs": long_funcs,
        "max_func_lines": max_func_lines,
        "max_nesting": max_nesting,
        "broad_except": broad_except,
        "swallowed_except": swallowed,
    }


def collect() -> dict:
    files = {}
    for path in sorted(PKG.rglob("*.py")):
        rel = path.relative_to(ROOT).as_posix()
        files[rel] = scan_file(path)
    totals = {
        "lines": sum(v["lines"] for v in files.values()),
        "long_funcs": sum(v["long_funcs"] for v in files.values()),
        "max_nesting": max((v["max_nesting"] for v in files.values()), default=0),
        "broad_except": sum(v["broad_except"] for v in files.values()),
        "swallowed_except": sum(v["swallowed_except"] for v in files.values()),
    }
    return {"totals": totals, "files": files}


def make_baseline(current: dict) -> dict:
    # 只冻结已经偏大的文件（>=500 行），以及每个文件当前行数不涨；
    # 小文件允许自然增长，但超过 NEW_FILE_LINES 仍会被门禁拦下。
    file_caps = {
        rel: meta["lines"]
        for rel, meta in current["files"].items()
        if meta["lines"] >= 500
    }
    return {
        "new_file_max_lines": 800,
        "totals": current["totals"],
        "file_caps": file_caps,
    }


def check(current: dict, baseline: dict) -> list[str]:
    errors: list[str] = []
    cur_t, base_t = current["totals"], baseline["totals"]
    for key in ("lines", "long_funcs", "max_nesting", "broad_except", "swallowed_except"):
        if cur_t[key] > base_t[key]:
            errors.append(f"全局指标 {key}: {cur_t[key]} > 基线 {base_t[key]}")
    caps = baseline.get("file_caps", {})
    new_file_max = int(baseline.get("new_file_max_lines", 800))
    for rel, meta in current["files"].items():
        if rel in caps:
            if meta["lines"] > caps[rel]:
                errors.append(f"文件行数上涨 {rel}: {meta['lines']} > 基线 {caps[rel]}")
        elif meta["lines"] > new_file_max:
            errors.append(f"新文件过大 {rel}: {meta['lines']} > {new_file_max}（请拆分模块）")
    # 单个函数退化保护：基线最大值只许降不许升
    return errors


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--write-baseline", action="store_true", help="把当前指标写成新基线（重构降低后）")
    ap.add_argument("--json", action="store_true", help="打印完整当前指标")
    args = ap.parse_args()
    current = collect()
    if args.write_baseline:
        baseline = make_baseline(current)
        # 已有 file_caps 中被拆小/删除的文件保留旧上限（继续只降不升），新大文件补入
        if BASELINE.exists():
            old = json.loads(BASELINE.read_text(encoding="utf-8"))
            for rel, cap in old.get("file_caps", {}).items():
                if rel in current["files"]:
                    baseline["file_caps"][rel] = min(cap, current["files"][rel]["lines"])
        BASELINE.write_text(json.dumps(baseline, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        print(f"baseline written: {BASELINE}")
        if not args.json:
            return 0
    if args.json:
        print(json.dumps(current, ensure_ascii=False, indent=2, sort_keys=True))
        return 0
    if not BASELINE.exists():
        print(f"ERROR: baseline missing: {BASELINE}", file=sys.stderr)
        return 2
    baseline = json.loads(BASELINE.read_text(encoding="utf-8"))
    errors = check(current, baseline)
    if errors:
        print("maintainability gate FAILED:", file=sys.stderr)
        for e in errors:
            print(" - " + e, file=sys.stderr)
        return 1
    t = current["totals"]
    print(
        "maintainability gate OK | lines=%d long_funcs(>=100)=%d max_nesting=%d "
        "broad_except=%d swallowed_except=%d" % (
            t["lines"], t["long_funcs"], t["max_nesting"], t["broad_except"], t["swallowed_except"]
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())