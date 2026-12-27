"""v1.20 一键发布编排：校验 -> 测试 -> 绿色包 -> 冒烟 -> 同步 -> 提交 -> 推送 -> CI。

设计目标：把此前手工串行的发布步骤固化为可重复、可预演（`--dry-run`）的本地脚本，
不把个人机器路径写进仓库；路径与 GitHub 仓库名放在被 git 忽略的 `release.local.json`
（或命令行参数）中。

典型用法 / Usage:
  python scripts/release.py --dry-run
  python scripts/release.py --skip-tests --skip-build --skip-smoke --commit --push --wait-ci

步骤 / Steps:
  1. preflight  版本一致性（browserkit/__init__.py = pyproject.toml）、git 状态、目标目录、gh 登录
  2. tests      compileall + pytest tests/unit
  3. build      scripts/build_lite.py -> dist/browserkit-lite-<version>.zip
  4. smoke      scripts/smoke_bundle.py（默认含真实浏览器冒烟，可用 --skip-browser-smoke 跳过）
  5. sync       复制仓库跟踪文件到 truth_dir / release_dir；生成 Skill SKILL.md 与 references；追加留言板
  6. commit     git add -A && git commit（可选）
  7. push       通过 gh GraphQL/REST Git Data API 上传变更并更新分支，自动对齐本地 hash（可选）
  8. ci         轮询 GitHub Actions 结果（可选）

安全边界 / Safety boundary:
  - 默认只做本地步骤，不联网；只有显式 `--push` / `--wait-ci` 才访问 GitHub（通过你已登录的 `gh`）；
  - 不读取、不保存、不打印任何 GitHub token；不会自动上传绿色包或发布到第三方市场；
  - 同步只覆盖仓库跟踪文件与文档/Skill，不删除目标目录里的 data/config/.venv 等运行时文件；
  - 本工具不是沙箱，不构成任何明示或默示担保；推送前请先 `--dry-run` 并确认变更。

免责声明 / Disclaimer (中文):
  本脚本仅用于本地发布自动化，按“现状”提供，不保证适销性、特定用途适用性或不侵权。
  脚本会执行本地构建、测试、文件同步与 git/gh 命令；当显式开启 `--push` / `--wait-ci`
  时会通过本机已登录的 `gh` 访问 GitHub。你应自行核对提交内容、许可证合规、目标目录
  与仓库权限，并对任何发布结果负责。作者不对数据丢失、错误发布、权限泄露或第三方服务
  中断承担任何责任。

Disclaimer (English):
  This release helper is provided "AS IS", without warranty of any kind, express or implied,
  including merchantability, fitness for a particular purpose and non-infringement. It runs
  local build, test, file-sync and git/gh commands; with explicit `--push` / `--wait-ci` it
  contacts GitHub through your already-authenticated `gh` CLI. You are responsible for
  reviewing changes, license compliance, target directories and repository permissions.
  The authors are not liable for data loss, mispublication, credential exposure or outages.
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_BRANCH = "main"
DEFAULT_CONFIG_NAME = "release.local.json"

CONFIG_KEYS = (
    "github_repo", "branch", "gh_cli", "truth_dir", "release_dir", "skill_dir",
    "board", "build_site_packages", "ci_workflow",
)

SKIP_REPO_FILES = {
    ".gitignore",  # 仍同步无害；保留在跟踪文件里
}
EXCLUDED_NAMES = {"release.local.json", ".git"}
EXCLUDED_PARTS = {".git", "dist", ".pytest_cache", "__pycache__", ".venv", "data"}


class ReleaseError(RuntimeError):
    """可读的发布失败原因。"""


def _abs(p: str | Path) -> Path:
    """逻辑绝对路径（不解析 junction/符号链接，避免改写用户可见路径）。"""
    return Path(os.path.abspath(os.fspath(p)))


def _within(child: Path, parent: Path) -> bool:
    try:
        c = os.path.normcase(os.path.abspath(str(child)))
        p = os.path.normcase(os.path.abspath(str(parent)))
        return os.path.commonpath([c, p]) == p
    except ValueError:
        return False


# ---------------------------------------------------------------------------
# 纯函数 / pure helpers（便于离线单测）
# ---------------------------------------------------------------------------

def _read_version_from_init(path: Path) -> str:
    text = path.read_text(encoding="utf-8")
    m = re.search(r'__version__\s*=\s*["\']([^"\']+)["\']', text)
    return m.group(1) if m else ""


def _read_version_from_pyproject(path: Path) -> str:
    text = path.read_text(encoding="utf-8")
    m = re.search(r'(?ms)^\[project\].*?^version\s*=\s*["\']([^"\']+)["\']', text)
    return m.group(1) if m else ""


def check_versions(repo: Path = ROOT) -> dict:
    """校验 browserkit/__init__.py 与 pyproject.toml 版本一致。"""
    init_v = _read_version_from_init(repo / "browserkit" / "__init__.py")
    py_v = _read_version_from_pyproject(repo / "pyproject.toml")
    if not init_v or not py_v:
        raise ReleaseError(f"无法读取版本号: __init__={init_v!r}, pyproject={py_v!r}")
    if init_v != py_v:
        raise ReleaseError(f"版本不一致: browserkit/__init__.py={init_v} != pyproject.toml={py_v}")
    return {"version": init_v, "init_version": init_v, "pyproject_version": py_v}


def load_config(path: Path | None = None, overrides: dict | None = None) -> dict:
    """读取 release.local.json 并合并命令行覆盖；相对路径相对配置文件所在目录解析。"""
    base = Path(path).resolve() if path else (ROOT / DEFAULT_CONFIG_NAME)
    cfg: dict = {}
    if base.exists():
        try:
            raw = json.loads(base.read_text(encoding="utf-8"))
        except json.JSONDecodeError as e:
            raise ReleaseError(f"配置文件 JSON 无法解析: {base}: {e}") from e
        if not isinstance(raw, dict):
            raise ReleaseError(f"配置文件必须是 JSON 对象: {base}")
        cfg = raw
    for k, v in (overrides or {}).items():
        if v is not None and v != "":
            cfg[k] = v
    # 处理路径键：相对路径按配置文件父目录解析
    for k in ("truth_dir", "release_dir", "skill_dir", "board"):
        v = cfg.get(k)
        if v:
            p = Path(str(v)).expanduser()
            if not p.is_absolute():
                p = (base.parent / p).resolve()
            cfg[k] = str(p)
    cfg.setdefault("branch", DEFAULT_BRANCH)
    cfg.setdefault("github_repo", "")
    cfg.setdefault("gh_cli", "gh")
    cfg.setdefault("ci_workflow", "ci")
    cfg["_config_file"] = str(base)
    return cfg


def render_skill_md(
    src_text: str,
    *,
    truth_dir: str | None = None,
    repo_dir: str | None = None,
    version: str = "",
    bundle_path: str | None = None,
) -> str:
    """把仓库 docs/SKILL.md 渲染为真身 Skill：description 的 docs/ -> references/，工具本体行写实际路径。"""
    lines = src_text.splitlines()
    if len(lines) >= 3 and lines[2].startswith("description: "):
        lines[2] = lines[2].replace("docs/", "references/")
    elif lines and lines[0].startswith("description: "):
        lines[0] = lines[0].replace("docs/", "references/")
    out = "\n".join(lines) + ("\n" if src_text.endswith("\n") else "")
    if truth_dir:
        tool_line = (
            f"- 工具本体：`{str(_abs(truth_dir))}{os.sep}`"
            f"（版本 {version}，以 `bk.cmd --version` 为准；"
            f"源码仓 `{str(_abs(repo_dir or ROOT))}` 已同步；"
            f"绿色包 `{str(_abs(bundle_path)) if bundle_path else ''}`）"
        )
        old = next((l for l in out.splitlines() if l.startswith("- 工具本体：")), None)
        if old:
            out = out.replace(old, tool_line, 1)
        else:
            out = out.rstrip("\n") + "\n" + tool_line + "\n"
    return out


def sync_files(repo: Path, dest: Path, rel_paths: list[str], dry_run: bool = False) -> dict:
    """把 repo 内指定相对路径文件复制到 dest（不删除 dest 里的额外文件）。"""
    repo = _abs(repo)
    dest = _abs(dest)
    if os.path.normcase(str(dest)) == os.path.normcase(str(repo)):
        raise ReleaseError("同步目标不能是仓库自身")
    copied = 0
    missing: list[str] = []
    if not dest.exists():
        if dry_run:
            pass
        else:
            dest.mkdir(parents=True, exist_ok=True)
    for rel in rel_paths:
        src = _abs(repo / rel)
        if not _within(src, repo):
            raise ReleaseError(f"非法路径（越界）: {rel}")
        if not src.is_file():
            missing.append(rel)
            continue
        target = _abs(dest / rel)
        if not _within(target, dest):
            raise ReleaseError(f"非法同步目标: {rel}")
        if not dry_run:
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, target)
        copied += 1
    return {"dest": str(dest), "copied": copied, "missing": missing, "dry_run": dry_run}


def collect_repo_files(repo: Path = ROOT) -> list[str]:
    """收集仓库跟踪文件 + 未忽略的新文件（排除本地配置与运行时/构建产物）。"""
    repo = _abs(repo)
    rels: set[str] = set()
    for args in (["git", "ls-files", "-z"], ["git", "ls-files", "--others", "--exclude-standard", "-z"]):
        p = subprocess.run(args, cwd=str(repo), capture_output=True)
        if p.returncode != 0:
            raise ReleaseError(f"git 失败: {' '.join(args)}: {p.stderr.decode('utf-8', 'replace')[:200]}")
        for item in p.stdout.decode("utf-8").split("\0"):
            if item:
                rels.add(item)
    out = []
    for rel in sorted(rels):
        parts = Path(rel).parts
        if Path(rel).name in EXCLUDED_NAMES or any(x in EXCLUDED_PARTS for x in parts):
            continue
        if (repo / rel).is_file():
            out.append(rel)
    return out


def sync_docs_flat(repo: Path, dest_dir: Path, doc_names: list[str], dry_run: bool = False) -> dict:
    """把 repo/docs/*.md 平铺复制到 Skill 的 references/ 目录。"""
    repo = _abs(repo)
    dest = _abs(dest_dir)
    if not dry_run:
        dest.mkdir(parents=True, exist_ok=True)
    copied = 0
    missing: list[str] = []
    for name in doc_names:
        src = _abs(repo / "docs" / name)
        if not _within(src, repo) or not src.is_file():
            missing.append(name)
            continue
        if not dry_run:
            shutil.copy2(src, dest / name)
        copied += 1
    return {"dest": str(dest), "copied": copied, "missing": missing, "dry_run": dry_run}


def append_board_note(board_path: Path, note_text: str, dry_run: bool = False) -> dict:
    """追加留言板记录；按第一个 `## ` 标题去重。"""
    note = (note_text or "").strip()
    if not note:
        raise ReleaseError("留言板内容为空")
    heading = next((ln.strip() for ln in note.splitlines() if ln.strip().startswith("## ")), note.splitlines()[0].strip())
    p = Path(board_path)
    existing = p.read_text(encoding="utf-8") if p.exists() else ""
    if heading and heading in existing:
        return {"appended": False, "skipped": True, "reason": "duplicate heading", "heading": heading, "board": str(p)}
    if not dry_run:
        p.parent.mkdir(parents=True, exist_ok=True)
        prefix = ""
        if existing and not existing.endswith("\n"):
            prefix += "\n"
        if existing and not existing.endswith("\n\n"):
            prefix += "\n"
        with p.open("a", encoding="utf-8", newline="\n") as f:
            f.write(prefix + note + "\n")
    return {"appended": True, "skipped": False, "heading": heading, "board": str(p), "dry_run": dry_run}


def _last_json_object(text: str) -> dict:
    s = (text or "").strip()
    start = s.find("{")
    end = s.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("no JSON object in output")
    obj = json.loads(s[start:end + 1])
    if not isinstance(obj, dict):
        raise ValueError("JSON root is not object")
    return obj


# ---------------------------------------------------------------------------
# 外部命令 / process helpers
# ---------------------------------------------------------------------------

def _run(cmd: list[str], cwd: Path = ROOT, env: dict | None = None, timeout: float = 600.0) -> tuple[int, str, str]:
    p = subprocess.run(
        cmd, cwd=str(cwd), env=env, capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=timeout,
    )
    return p.returncode, p.stdout or "", p.stderr or ""


def _git(args: list[str], repo: Path = ROOT, timeout: float = 120.0) -> tuple[int, str, str]:
    return _run(["git"] + args, cwd=repo, timeout=timeout)


def _gh(cfg: dict, endpoint: str, payload: dict | None = None, method: str = "POST",
        timeout: float = 120.0, retries: int = 8) -> dict:
    gh = str(cfg.get("gh_cli") or "gh")
    last = ""
    for i in range(retries):
        if payload is None:
            cmd = [gh, "api", endpoint]
            inp = None
        else:
            cmd = [gh, "api", "--method", method, endpoint, "--input", "-"]
            inp = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        try:
            p = subprocess.run(cmd, input=inp, capture_output=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            last = "timeout"
            print(f"[release] gh api 超时，重试 {i + 1}/{retries}: {endpoint}", file=sys.stderr, flush=True)
            time.sleep(min(20, 3 + i * 3))
            continue
        if p.returncode == 0:
            text = p.stdout.decode("utf-8", "replace").strip()
            return json.loads(text) if text else {}
        last = p.stderr.decode("utf-8", "replace")[-400:]
        print(f"[release] gh api 失败，重试 {i + 1}/{retries}: {endpoint}: {last[:140]}",
              file=sys.stderr, flush=True)
        time.sleep(min(20, 3 + i * 3))
    raise ReleaseError(f"gh api 失败: {endpoint}: {last}")


def preflight(repo: Path, cfg: dict, need_gh: bool, dry_run: bool) -> dict:
    versions = check_versions(repo)
    branch = ""
    dirty: list[str] = []
    rc, out, err = _git(["rev-parse", "--is-inside-work-tree"], repo)
    if rc != 0:
        raise ReleaseError(f"不是 git 仓库: {repo}: {err[:200]}")
    rc, out, _ = _git(["rev-parse", "--abbrev-ref", "HEAD"], repo)
    if rc == 0:
        branch = out.strip()
    rc, out, _ = _git(["status", "--porcelain"], repo)
    if rc == 0:
        dirty = [ln for ln in out.splitlines() if ln.strip()]
    for rel in ("browserkit/__init__.py", "pyproject.toml", "scripts/build_lite.py",
                "scripts/smoke_bundle.py", "docs/SKILL.md"):
        if not (repo / rel).is_file():
            raise ReleaseError(f"缺少必要文件: {rel}")
    for key in ("truth_dir", "release_dir", "skill_dir"):
        v = cfg.get(key)
        if v and not Path(v).exists():
            raise ReleaseError(f"配置的 {key} 不存在: {v}")
    if cfg.get("board") and not Path(cfg["board"]).exists():
        raise ReleaseError(f"配置的 board 文件不存在: {cfg['board']}")
    gh_info = None
    if need_gh:
        gh = str(cfg.get("gh_cli") or "gh")
        rc, out, err = _run([gh, "--version"], timeout=30)
        if rc != 0:
            raise ReleaseError(f"gh CLI 不可用（{gh}）: {err[:200]}")
        gh_info = out.splitlines()[0] if out.strip() else "gh"
        if not dry_run:
            rc, out, err = _run([gh, "auth", "status"], timeout=45)
            if rc != 0:
                raise ReleaseError("gh 未登录或登录已失效，请运行 `gh auth login` 后重试")
        if not cfg.get("github_repo"):
            raise ReleaseError("启用 --push/--wait-ci 需要在配置或参数中提供 github_repo（owner/name）")
    return {
        "version": versions["version"],
        "branch": branch,
        "dirty_files": len(dirty),
        "gh": gh_info,
        "dry_run": dry_run,
    }


def run_tests(repo: Path, dry_run: bool, env: dict | None = None) -> dict:
    env = env or os.environ.copy()
    env["PYTHONPATH"] = str(repo) + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    steps = []
    compile_targets = [p for p in ("browserkit", "proxyd", "scripts") if (repo / p).exists()]
    cmd1 = [sys.executable, "-m", "compileall", "-q"] + compile_targets
    if dry_run:
        steps.append({"name": "compileall", "cmd": cmd1, "dry_run": True})
    else:
        rc, out, err = _run(cmd1, cwd=repo, env=env, timeout=300)
        steps.append({"name": "compileall", "rc": rc, "ok": rc == 0, "tail": (out + err)[-800:]})
        if rc != 0:
            return {"ok": False, "steps": steps}
    cmd2 = [sys.executable, "-m", "pytest", "-q", "tests/unit"]
    if dry_run:
        steps.append({"name": "pytest", "cmd": cmd2, "dry_run": True})
        return {"ok": True, "steps": steps}
    rc, out, err = _run(cmd2, cwd=repo, env=env, timeout=900)
    tail = (out + "\n" + err).strip().splitlines()[-8:]
    steps.append({"name": "pytest", "rc": rc, "ok": rc == 0, "tail": tail})
    return {"ok": rc == 0, "steps": steps}


def build_bundle(repo: Path, cfg: dict, version: str, dry_run: bool, skip_build: bool,
                 env: dict | None = None) -> dict:
    out = repo / "dist" / f"browserkit-lite-{version}.zip"
    if skip_build:
        if not out.exists() and not dry_run:
            raise ReleaseError(f"--skip-build 但绿色包不存在: {out}")
        return {"ok": True, "skipped": True, "zip": str(out), "exists": out.exists()}
    env = env or os.environ.copy()
    site = cfg.get("build_site_packages")
    if site:
        env["BK_BUILD_SITE_PACKAGES"] = str(site)
    cmd = [sys.executable, "scripts/build_lite.py", "--out", str(out)]
    if dry_run:
        return {"ok": True, "skipped": True, "dry_run": True, "zip": str(out), "cmd": cmd}
    rc, so, se = _run(cmd, cwd=repo, env=env, timeout=900)
    info = {}
    if rc == 0:
        try:
            info = _last_json_object(so)
        except Exception:  # noqa: BLE001
            info = {"raw_tail": so[-500:]}
    return {"ok": rc == 0, "zip": str(out), "rc": rc, "size_mb": info.get("size_mb"),
            "files": info.get("files"), "embedded_python": info.get("embedded_python"),
            "tail": (so + se)[-1200:] if rc != 0 else ""}


def smoke_bundle(repo: Path, zip_path: Path, version: str, dry_run: bool, skip_smoke: bool,
                 skip_browser: bool, env: dict | None = None) -> dict:
    if skip_smoke:
        return {"ok": True, "skipped": True}
    env = env or os.environ.copy()
    cmd = [sys.executable, "scripts/smoke_bundle.py", "--bundle", str(zip_path),
           "--expect-version", version]
    if not skip_browser:
        cmd.append("--browser")
    if dry_run:
        return {"ok": True, "skipped": True, "dry_run": True, "cmd": cmd}
    rc, so, se = _run(cmd, cwd=repo, env=env, timeout=1200)
    try:
        doc = _last_json_object(so)
    except Exception:  # noqa: BLE001
        doc = {"ok": False, "raw_tail": (so + "\n" + se)[-1200:]}
    return {"ok": rc == 0 and doc.get("ok") is True, "rc": rc, "summary": doc,
            "tail": se[-600:] if rc != 0 and not doc.get("checks") else ""}


def sync_release_targets(repo: Path, cfg: dict, version: str, zip_path: Path,
                         note_file: Path | None, dry_run: bool) -> dict:
    result: dict = {"targets": {}, "board": None, "skill": None}
    files = None
    for key in ("truth_dir", "release_dir"):
        dest = cfg.get(key)
        if not dest:
            continue
        if files is None:
            files = collect_repo_files(repo)
        r = sync_files(repo, Path(dest), files, dry_run=dry_run)
        result["targets"][key] = r
    skill_dir = cfg.get("skill_dir")
    if skill_dir:
        skill_dir_p = Path(skill_dir)
        src_skill = (repo / "docs" / "SKILL.md").read_text(encoding="utf-8")
        rendered = render_skill_md(
            src_skill, truth_dir=cfg.get("truth_dir"), repo_dir=str(repo),
            version=version, bundle_path=str(zip_path),
        )
        if not dry_run:
            (skill_dir_p / "references").mkdir(parents=True, exist_ok=True)
            (skill_dir_p / "SKILL.md").write_text(rendered, encoding="utf-8", newline="\n")
        docs = sorted(p.name for p in (repo / "docs").glob("*.md") if p.name != "SKILL.md")
        ref_res = sync_docs_flat(repo, skill_dir_p / "references", docs, dry_run=dry_run)
        result["skill"] = {
            "skill_dir": str(skill_dir_p), "docs_refs": len(docs),
            "refs": ref_res, "rendered": rendered,
        }
    if note_file:
        board = cfg.get("board")
        if not board:
            raise ReleaseError("提供了 --note-file 但未配置 board 文件")
        note = Path(note_file).read_text(encoding="utf-8") if str(note_file) != "-" else sys.stdin.read()
        result["board"] = append_board_note(Path(board), note, dry_run=dry_run)
    elif cfg.get("board"):
        result["board"] = {"appended": False, "skipped": True, "reason": "no --note-file"}
    return result


def commit_changes(repo: Path, message: str, dry_run: bool, do_commit: bool) -> dict:
    if not do_commit:
        return {"ok": True, "skipped": True, "reason": "no --commit"}
    if dry_run:
        return {"ok": True, "dry_run": True, "message": message}
    rc, out, err = _git(["add", "-A"], repo)
    if rc != 0:
        raise ReleaseError(f"git add 失败: {err[:300]}")
    rc, out, _ = _git(["diff", "--cached", "--quiet"], repo)
    if rc == 0:
        return {"ok": True, "skipped": True, "reason": "nothing to commit"}
    rc, out, err = _git(["commit", "-m", message], repo, timeout=180)
    if rc != 0:
        raise ReleaseError(f"git commit 失败: {(out + err)[-500:]}")
    rc, sha, _ = _git(["rev-parse", "HEAD"], repo)
    return {"ok": True, "commit": sha.strip(), "message": message}


def github_publish(repo: Path, cfg: dict, branch: str, base: str, local: str) -> dict:
    """用 GitHub Git Data API 推送本地提交（带重试），随后 fetch 并对齐本地 HEAD。"""
    gh_repo = str(cfg["github_repo"])
    # 1) 读取远端 base commit/tree
    base_commit = _gh(cfg, f"repos/{gh_repo}/git/commits/{base}", payload=None)
    base_tree = base_commit["tree"]["sha"]
    # 2) 计算本地相对 base 的变更（关闭 rename 检测，统一成 A/M/D）
    rc, out, err = _git(["diff", "--no-renames", "--name-status", "-z", base, local], repo)
    if rc != 0:
        raise ReleaseError(f"git diff 失败: {err[:300]}")
    parts = out.split("\0")
    entries = []
    uploads = 0
    i = 0
    while i < len(parts) - 1:
        status = parts[i].strip()
        if not status:
            i += 1
            continue
        path = parts[i + 1]
        i += 2
        if status.startswith("D"):
            entries.append({"path": path, "mode": "100644", "type": "blob", "sha": None})
            continue
        if status.startswith(("A", "M", "T")):
            # 从本地提交对象读取（而不是工作区原始字节）：确保走 .gitattributes 的 LF 归一化，
            # 避免 Windows 工作区 CRLF 被原样上传导致 GitHub tree 与本地提交不一致。
            proc = subprocess.run(["git", "-C", str(repo), "cat-file", "blob", f"{local}:{path}"],
                                  capture_output=True)
            if proc.returncode != 0:
                raise ReleaseError(f"读取本地 blob 失败: {path} {proc.stderr.decode('utf-8', 'replace')[:200]}")
            data = proc.stdout
            blob = _gh(cfg, f"repos/{gh_repo}/git/blobs", {
                "content": base64.b64encode(data).decode("ascii"), "encoding": "base64",
            })
            uploads += 1
            # 文件模式：保留可执行位
            rc, ls, _ = _git(["ls-tree", local, "--", path], repo)
            mode = "100755" if ls.startswith("100755") else "100644"
            entries.append({"path": path, "mode": mode, "type": "blob", "sha": blob["sha"]})
        else:
            raise ReleaseError(f"不支持的 git diff 状态: {status} {path}")
    if not entries:
        raise ReleaseError("本地与远端没有文件差异，无法推送")
    tree = _gh(cfg, f"repos/{gh_repo}/git/trees", {"base_tree": base_tree, "tree": entries})
    rc, msg, _ = _git(["log", "-1", "--pretty=%B", local], repo)
    commit = _gh(cfg, f"repos/{gh_repo}/git/commits", {
        "message": (msg.strip() + "\n") if msg.strip() else "release\n",
        "tree": tree["sha"], "parents": [base],
    })
    _gh(cfg, f"repos/{gh_repo}/git/refs/heads/{branch}", {"sha": commit["sha"], "force": False}, method="PATCH")
    # 3) fetch 并核对 tree，随后对齐 hash（GitHub 会归一化 commit message 末尾换行）
    rc, out, err = _git(["fetch", "origin", branch], repo, timeout=180)
    if rc != 0:
        raise ReleaseError(f"推送成功但 git fetch 失败: {err[:300]}")
    rc, remote_sha, _ = _git(["rev-parse", f"origin/{branch}"], repo)
    remote_sha = remote_sha.strip()
    rc, remote_tree, _ = _git(["rev-parse", f"{remote_sha}^{{tree}}"], repo)
    rc, local_tree, _ = _git(["rev-parse", f"{local}^{{tree}}"], repo)
    if remote_tree.strip() != local_tree.strip():
        raise ReleaseError(f"推送后 tree 不一致: remote={remote_tree.strip()} local={local_tree.strip()}")
    rc, _, err = _git(["reset", "--soft", remote_sha], repo)
    if rc != 0:
        raise ReleaseError(f"对齐本地 HEAD 失败: {err[:300]}")
    return {"ok": True, "remote_sha": remote_sha, "tree": remote_tree.strip(),
            "uploaded_blobs": uploads, "local_aligned": True}


def push_release(repo: Path, cfg: dict, dry_run: bool, do_push: bool) -> dict:
    if not do_push:
        return {"ok": True, "skipped": True, "reason": "no --push"}
    branch = str(cfg.get("branch") or DEFAULT_BRANCH)
    if dry_run:
        return {"ok": True, "dry_run": True, "branch": branch}
    rc, branch_now, _ = _git(["rev-parse", "--abbrev-ref", "HEAD"], repo)
    if rc == 0 and branch_now.strip() != branch:
        raise ReleaseError(f"--push 要求在分支 {branch} 上（当前 {branch_now.strip()}）")
    rc, porcelain, _ = _git(["status", "--porcelain"], repo)
    if rc == 0 and porcelain.strip():
        raise ReleaseError("--push 要求工作区干净；请先提交或去掉未提交更改")
    rc, out, err = _git(["fetch", "origin", branch], repo, timeout=180)
    if rc != 0:
        raise ReleaseError(f"git fetch 失败: {err[:300]}")
    rc, base, _ = _git(["rev-parse", f"origin/{branch}"], repo)
    rc, local, _ = _git(["rev-parse", "HEAD"], repo)
    base, local = base.strip(), local.strip()
    if base == local:
        return {"ok": True, "skipped": True, "reason": "already up to date", "sha": local}
    # 确认本地包含远端 base（避免非快进覆盖）
    rc, _, _ = _git(["merge-base", "--is-ancestor", base, local], repo)
    if rc != 0:
        raise ReleaseError("本地分支不包含 origin/main，拒绝推送；请先合并远端")
    res = github_publish(repo, cfg, branch, base, local)
    res["branch"] = branch
    return res


def wait_ci(cfg: dict, sha: str, timeout: float = 900.0, interval: float = 15.0,
            workflow: str | None = None) -> dict:
    gh_repo = str(cfg.get("github_repo") or "")
    if not gh_repo:
        raise ReleaseError("--wait-ci 需要 github_repo")
    deadline = time.time() + max(30.0, timeout)
    last_runs: list[dict] = []
    while True:
        data = _gh(cfg, f"repos/{gh_repo}/actions/runs?head_sha={sha}&per_page=20", payload=None)
        runs = data.get("workflow_runs") or []
        if workflow:
            filtered = [r for r in runs if r.get("name") == workflow]
            if filtered:
                runs = filtered
        last_runs = [{
            "name": r.get("name"), "status": r.get("status"),
            "conclusion": r.get("conclusion"), "url": r.get("html_url"),
        } for r in runs]
        if runs and all(r.get("status") == "completed" for r in runs):
            ok = all(r.get("conclusion") in ("success", "skipped", "neutral") for r in runs)
            return {"ok": ok, "sha": sha, "runs": last_runs, "timed_out": False}
        if time.time() >= deadline:
            return {"ok": False, "sha": sha, "runs": last_runs, "timed_out": True,
                    "error": f"等待 CI 超时（{int(timeout)}s）"}
        time.sleep(max(2.0, interval))


def build_plan(args, cfg: dict, version: str) -> list[str]:
    """生成人类可读的执行计划（dry-run 输出）。"""
    steps = ["preflight: 版本一致性 / git 状态 / 目标目录"]
    if not args.skip_tests:
        steps.append("tests: compileall + pytest -q tests/unit")
    if args.skip_build:
        steps.append(f"build: 跳过，使用已有 dist/browserkit-lite-{version}.zip")
    else:
        steps.append(f"build: scripts/build_lite.py -> dist/browserkit-lite-{version}.zip")
    if args.skip_smoke:
        steps.append("smoke: 跳过")
    else:
        ts = " (含真实浏览器 open/snap/close)" if not args.skip_browser_smoke else ""
        steps.append(f"smoke: scripts/smoke_bundle.py{ts}")
    if args.skip_sync:
        steps.append("sync: 跳过")
    else:
        targets = [k for k in ("truth_dir", "release_dir", "skill_dir", "board") if cfg.get(k)]
        steps.append("sync: " + (", ".join(targets) if targets else "未配置目标，跳过"))
    steps.append("commit: " + ("git add -A && git commit: " + (args.message or f"release: v{version}")
                               if args.commit else "跳过（需显式 --commit）"))
    steps.append("push: " + (f"gh Git Data API -> {cfg.get('github_repo') or '?'}:{cfg.get('branch')}"
                             if args.push else "跳过（需显式 --push）"))
    steps.append("ci: " + ("轮询 GitHub Actions" if args.wait_ci else "跳过（需显式 --wait-ci）"))
    return steps


def run_release(args) -> dict:
    repo = _abs(args.repo_dir or ROOT)
    overrides = {
        "github_repo": args.github_repo, "branch": args.branch, "gh_cli": args.gh_cli,
        "truth_dir": args.truth_dir, "release_dir": args.release_dir, "skill_dir": args.skill_dir,
        "board": args.board, "build_site_packages": args.build_site_packages,
        "ci_workflow": args.ci_workflow,
    }
    cfg = load_config(Path(args.config) if args.config else None, overrides)
    ver = check_versions(repo)["version"]
    plan = build_plan(args, cfg, ver)
    need_gh = bool(args.push or args.wait_ci)
    summary: dict = {"ok": True, "version": ver, "dry_run": bool(args.dry_run), "plan": plan,
                     "config_file": cfg["_config_file"], "steps": {}}
    pre = preflight(repo, cfg, need_gh=need_gh, dry_run=args.dry_run)
    summary["preflight"] = pre

    # tests
    if not args.skip_tests:
        r = run_tests(repo, args.dry_run)
        summary["steps"]["tests"] = r
        if not r.get("ok"):
            summary["ok"] = False
            return summary

    # build
    zip_path = repo / "dist" / f"browserkit-lite-{ver}.zip"
    r = build_bundle(repo, cfg, ver, args.dry_run, args.skip_build)
    summary["steps"]["build"] = r
    if not r.get("ok"):
        summary["ok"] = False
        return summary

    # smoke
    r = smoke_bundle(repo, zip_path, ver, args.dry_run, args.skip_smoke, args.skip_browser_smoke)
    summary["steps"]["smoke"] = r
    if not r.get("ok"):
        summary["ok"] = False
        return summary

    # sync
    if not args.skip_sync:
        note_file = Path(args.note_file) if args.note_file else None
        r = sync_release_targets(repo, cfg, ver, zip_path, note_file, args.dry_run)
        # 不在 JSON 里输出完整 SKILL 文本，避免冗长
        if isinstance(r.get("skill"), dict):
            r["skill"].pop("rendered", None)
        summary["steps"]["sync"] = r
    else:
        summary["steps"]["sync"] = {"skipped": True}

    # version check in truth/release after sync
    if not args.dry_run and not args.skip_sync:
        for key in ("truth_dir", "release_dir"):
            dest = cfg.get(key)
            if dest:
                got = _read_version_from_init(Path(dest) / "browserkit" / "__init__.py")
                if got != ver:
                    summary["ok"] = False
                    summary["steps"].setdefault("sync", {})["version_mismatch"] = {key: got}
                    return summary

    # commit
    r = commit_changes(repo, args.message or f"release: v{ver}", args.dry_run, bool(args.commit))
    summary["steps"]["commit"] = r
    if not r.get("ok"):
        summary["ok"] = False
        return summary

    # push
    r = push_release(repo, cfg, args.dry_run, bool(args.push))
    summary["steps"]["push"] = r
    if not r.get("ok"):
        summary["ok"] = False
        return summary

    # ci
    if args.wait_ci:
        if args.dry_run:
            summary["steps"]["ci"] = {"ok": True, "dry_run": True}
        else:
            sha = (summary["steps"].get("push") or {}).get("remote_sha") or \
                  (summary["steps"].get("push") or {}).get("sha")
            if not sha:
                rc, sha, _ = _git(["rev-parse", "HEAD"], repo)
                sha = sha.strip()
            r = wait_ci(cfg, sha, timeout=float(args.ci_timeout),
                        workflow=cfg.get("ci_workflow") or None)
            summary["steps"]["ci"] = r
            if not r.get("ok"):
                summary["ok"] = False
    else:
        summary["steps"]["ci"] = {"skipped": True}
    return summary


def _utf8_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass


def main(argv=None) -> int:
    _utf8_stdio()
    ap = argparse.ArgumentParser(description="browserkit 一键发布编排（默认本地、不联网；--push/--wait-ci 需显式开启）")
    ap.add_argument("--dry-run", action="store_true", help="只预演，不执行测试/构建/写入/提交/推送/联网")
    ap.add_argument("--repo-dir", default="", help="仓库目录（默认脚本所在仓库）")
    ap.add_argument("--config", default="", help=f"本地配置文件（默认 {DEFAULT_CONFIG_NAME}，git 忽略）")
    ap.add_argument("--truth-dir", default="", help="真身工具目录（如 tools/browserkit）")
    ap.add_argument("--release-dir", default="", help="release 镜像目录")
    ap.add_argument("--skill-dir", default="", help="Skill 目录（写 SKILL.md 与 references/）")
    ap.add_argument("--board", default="", help="留言板 Markdown 文件")
    ap.add_argument("--note-file", default="", help="本次追加到留言板的 Markdown 文件（- 表示 stdin）")
    ap.add_argument("--github-repo", default="", help="GitHub 仓库 owner/name")
    ap.add_argument("--branch", default="", help="发布分支（默认 main）")
    ap.add_argument("--gh-cli", default="", help="gh 可执行文件路径（默认 PATH 中的 gh）")
    ap.add_argument("--ci-workflow", default="", help="CI workflow 名称（默认 ci）")
    ap.add_argument("--build-site-packages", default="", help="传给 build_lite.py 的 BK_BUILD_SITE_PACKAGES")
    ap.add_argument("--skip-tests", action="store_true", help="跳过 compileall/pytest")
    ap.add_argument("--skip-build", action="store_true", help="跳过构建绿色包（要求 zip 已存在）")
    ap.add_argument("--skip-smoke", action="store_true", help="跳过绿色包冒烟")
    ap.add_argument("--skip-browser-smoke", action="store_true", help="只做基础冒烟，不跑真实浏览器")
    ap.add_argument("--skip-sync", action="store_true", help="跳过真身/release/Skill/留言板同步")
    ap.add_argument("--commit", action="store_true", help="git add -A 并提交")
    ap.add_argument("--message", default="", help="提交信息（默认 release: v<version>）")
    ap.add_argument("--push", action="store_true", help="推送当前分支到 GitHub（通过 gh Git Data API，带重试）")
    ap.add_argument("--wait-ci", action="store_true", help="推送后轮询 GitHub Actions 直到结束")
    ap.add_argument("--ci-timeout", type=float, default=900.0, help="CI 等待超时秒数（默认 900）")
    args = ap.parse_args(argv)
    try:
        summary = run_release(args)
    except ReleaseError as e:
        summary = {"ok": False, "error": str(e)}
    except Exception as e:  # noqa: BLE001
        summary = {"ok": False, "error": f"{type(e).__name__}: {e}"}
    print(json.dumps(summary, ensure_ascii=False, indent=1))
    return 0 if summary.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())