"""v1.20 发布编排与绿色包冒烟脚本的离线单测（不联网、不启动真实浏览器）。"""
from __future__ import annotations

import importlib.util
import json
import os
import sys
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _load_script(name: str):
    path = ROOT / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"bk_{name}", path)
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod


release = _load_script("release")
smoke = _load_script("smoke_bundle")


def test_repo_versions_consistent():
    info = release.check_versions(ROOT)
    assert info["version"] == info["init_version"] == info["pyproject_version"]
    assert smoke.repo_version() == info["version"]


def test_versions_mismatch_raises(tmp_path):
    (tmp_path / "browserkit").mkdir()
    (tmp_path / "browserkit" / "__init__.py").write_text('__version__ = "1.2.3"\n', encoding="utf-8")
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "x"\nversion = "1.2.4"\n', encoding="utf-8")
    with pytest.raises(release.ReleaseError, match="版本不一致"):
        release.check_versions(tmp_path)


def test_load_config_merges_and_resolves_relative(tmp_path):
    cfg_file = tmp_path / "release.local.json"
    cfg_file.write_text(json.dumps({
        "truth_dir": "tools/browserkit",
        "board": str(tmp_path / "board.md"),
        "github_repo": "owner/repo",
    }), encoding="utf-8")
    cfg = release.load_config(cfg_file, {"branch": "release", "truth_dir": str(tmp_path / "override")})
    assert cfg["branch"] == "release"
    assert cfg["truth_dir"] == str((tmp_path / "override").resolve())
    assert cfg["board"] == str((tmp_path / "board.md").resolve())
    assert cfg["github_repo"] == "owner/repo"
    assert cfg["gh_cli"] == "gh"
    # relative + override not provided -> resolved relative to config file parent
    cfg2 = release.load_config(cfg_file, {})
    assert cfg2["truth_dir"] == str((tmp_path / "tools" / "browserkit").resolve())


def test_render_skill_md_maps_description_and_tool_line():
    src = (
        "---\n"
        "name: browserkit\n"
        "description: 详细文档见 docs/ARCHITECTURE.md 与 docs/LIGHTPANDA.md。\n"
        "---\n"
        "正文保留 docs/reference.md 不变。\n"
        "- 工具本体：`/old/path`（版本 0.0.0）\n"
    )
    out = release.render_skill_md(
        src, truth_dir=r"D:\tools\browserkit", repo_dir=r"D:\repos\browserkit",
        version="1.20.0", bundle_path=r"D:\repos\browserkit\dist\browserkit-lite-1.20.0.zip",
    )
    lines = out.splitlines()
    assert lines[2].startswith("description:") and "references/ARCHITECTURE.md" in lines[2]
    assert "docs/" not in lines[2]
    assert "正文保留 docs/reference.md 不变。" in out
    tool = next(l for l in lines if l.startswith("- 工具本体："))
    assert "1.20.0" in tool and "browserkit-lite-1.20.0.zip" in tool and "D:\\tools\\browserkit" in tool


def test_sync_files_and_docs_flat_keep_extra_files(tmp_path):
    repo = tmp_path / "repo"
    (repo / "browserkit").mkdir(parents=True)
    (repo / "docs").mkdir()
    (repo / "browserkit" / "a.py").write_text("A\n", encoding="utf-8")
    (repo / "docs" / "X.md").write_text("X\n", encoding="utf-8")
    dest = tmp_path / "truth"
    (dest / "data").mkdir(parents=True)
    (dest / "data" / "keep.txt").write_text("keep\n", encoding="utf-8")

    dry = release.sync_files(repo, dest, ["browserkit/a.py", "docs/X.md"], dry_run=True)
    assert dry["copied"] == 2 and not (dest / "browserkit" / "a.py").exists()
    res = release.sync_files(repo, dest, ["browserkit/a.py", "docs/X.md"], dry_run=False)
    assert res["copied"] == 2 and res["missing"] == []
    assert (dest / "browserkit" / "a.py").read_text(encoding="utf-8") == "A\n"
    assert (dest / "docs" / "X.md").read_text(encoding="utf-8") == "X\n"
    assert (dest / "data" / "keep.txt").read_text(encoding="utf-8") == "keep\n"

    flat = tmp_path / "refs"
    r2 = release.sync_docs_flat(repo, flat, ["X.md", "missing.md"])
    assert r2["copied"] == 1 and r2["missing"] == ["missing.md"]
    assert (flat / "X.md").read_text(encoding="utf-8") == "X\n"


def test_append_board_note_dedup_and_newline(tmp_path):
    board = tmp_path / "board.md"
    board.write_text("# 留言板\n\nold", encoding="utf-8")  # no trailing newline
    note = "\n## [已完成] test 1.20.0\n\n- detail\n"
    r1 = release.append_board_note(board, note)
    assert r1["appended"] and not r1["skipped"]
    text = board.read_text(encoding="utf-8")
    assert text.endswith("old\n\n## [已完成] test 1.20.0\n\n- detail\n")
    r2 = release.append_board_note(board, note)
    assert r2["skipped"] and "duplicate heading" in r2["reason"]
    assert board.read_text(encoding="utf-8") == text
    # dry-run does not create missing file
    missing = tmp_path / "new_board.md"
    r3 = release.append_board_note(missing, note, dry_run=True)
    assert r3["appended"] and not missing.exists()


def test_parse_json_output_tolerates_prefix_and_safe_extract(tmp_path):
    doc = smoke.parse_json_output("warning: something\n{\"ok\": true, \"n\": 1}\n")
    assert doc == {"ok": True, "n": 1}
    with pytest.raises(ValueError):
        smoke.parse_json_output("no json here")

    good = tmp_path / "good.zip"
    with zipfile.ZipFile(good, "w") as z:
        z.writestr("browserkit-lite-x/bk.sh", "#!/bin/sh\n")
        z.writestr("browserkit-lite-x/LITE.md", "hi\n")
    out = tmp_path / "out"
    smoke.safe_extract(good, out)
    assert (out / "browserkit-lite-x" / "bk.sh").is_file()
    assert smoke.find_bundle_root(out).name == "browserkit-lite-x"

    bad = tmp_path / "bad.zip"
    with zipfile.ZipFile(bad, "w") as z:
        z.writestr("../evil.txt", "x")
    with pytest.raises(ValueError, match="traversal"):
        smoke.safe_extract(bad, tmp_path / "bad_out")


def _make_fake_bundle(tmp_path: Path, version: str = "9.9.9") -> Path:
    root = tmp_path / "bundle"
    root.mkdir()
    fake_py = root / "fake.py"
    fake_py.write_text(
        "import sys\n"
        "a = sys.argv[1:]\n"
        "if a[:1] == ['--version']:\n"
        f"    print('browserkit {version}')\n"
        "elif a[:1] == ['--help']:\n"
        "    print('usage: bk ... fetch ...')\n"
        "elif a[:2] == ['fetch', '--help']:\n"
        "    print('--engine http|lightpanda --obey-robots')\n"
        "elif a[:2] == ['batch', 'validate']:\n"
        "    print('{\"ok\": true}')\n"
        "elif a[:1] == ['fetch']:\n"
        "    print('{\"ok\": false, \"code\": \"LIGHTPANDA_MISSING\"}')\n"
        "elif a[:2] == ['profile', 'create']:\n"
        "    print('{\"ok\": true}')\n"
        "elif a[:1] == ['open']:\n"
        "    print('{\"ok\": true, \"engine\": \"chromium\"}')\n"
        "elif a[:1] == ['snap']:\n"
        "    print('{\"refs\": [{\"ref\": \"e1\"}], \"text\": \"browserkit smoke\"}')\n"
        "elif a[:1] in (['close'], ['stop']):\n"
        "    print('{\"ok\": true}')\n"
        "else:\n"
        "    print('{\"ok\": true}')\n",
        encoding="utf-8",
    )
    py = sys.executable.replace('"', '')
    (root / "bk.cmd").write_text(
        "@echo off\r\n"
        f"\"{py}\" \"%~dp0fake.py\" %*\r\n",
        encoding="ascii",
    )
    sh = root / "bk.sh"
    sh.write_text(
        "#!/bin/sh\n"
        f"exec \"{py}\" \"$(dirname \"$0\")/fake.py\" \"$@\"\n",
        encoding="utf-8",
    )
    sh.chmod(0o755)
    return root


def test_run_smoke_fake_bundle_browser_flow(tmp_path):
    bundle = _make_fake_bundle(tmp_path, "9.9.9")
    res = smoke.run_smoke(bundle, expect_version="9.9.9", browser=True, timeout=30)
    assert res["ok"] is True, res
    names = {c["name"] for c in res["checks"]}
    assert {"version", "help", "fetch_help", "batch_validate", "lightpanda_missing",
            "browser_profile", "browser_open", "browser_snap", "browser_close"} <= names
    snap = next(c for c in res["checks"] if c["name"] == "browser_snap")
    assert snap["ok"] and "refs" in snap["detail"]

    res_bad = smoke.run_smoke(bundle, expect_version="1.0.0", browser=False, timeout=30)
    assert res_bad["ok"] is False
    ver = next(c for c in res_bad["checks"] if c["name"] == "version")
    assert ver["ok"] is False


def test_github_publish_builds_tree_and_deletes(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    (repo / "docs").mkdir(parents=True)
    (repo / "docs" / "A.md").write_text("new A\n", encoding="utf-8")
    calls = []

    def fake_gh(cfg, endpoint, payload=None, method="POST", timeout=120, retries=8):
        calls.append((method, endpoint, payload))
        if endpoint.endswith("/git/commits/base0"):
            return {"tree": {"sha": "tree0"}}
        if endpoint.endswith("/git/blobs"):
            return {"sha": "blob1"}
        if endpoint.endswith("/git/trees"):
            return {"sha": "tree1"}
        if endpoint.endswith("/git/commits"):
            return {"sha": "commit1"}
        return {}

    def fake_git(args, repo=ROOT, timeout=120.0):
        if args[:2] == ["diff", "--no-renames"]:
            return 0, "M\0docs/A.md\0D\0docs/old.md\0", ""
        if args[:1] == ["ls-tree"]:
            return 0, "100644 blob x\tdocs/A.md\n", ""
        if args[:1] == ["log"]:
            return 0, "feat: test\n", ""
        if args[:1] == ["fetch"]:
            return 0, "", ""
        if args[:1] == ["rev-parse"] and args[1] == "origin/main":
            return 0, "commit1\n", ""
        if args[:1] == ["rev-parse"] and args[1].endswith("^{tree}"):
            return 0, "tree1\n", ""
        if args[:1] == ["reset"]:
            return 0, "", ""
        return 0, "", ""

    monkeypatch.setattr(release, "_gh", fake_gh)
    monkeypatch.setattr(release, "_git", fake_git)
    res = release.github_publish(repo, {"github_repo": "owner/repo", "gh_cli": "gh"},
                                 "main", "base0", "local0")
    assert res["ok"] and res["remote_sha"] == "commit1" and res["local_aligned"]
    tree_call = next(p for m, e, p in calls if e.endswith("/git/trees"))
    assert tree_call["base_tree"] == "tree0"
    by_path = {e["path"]: e for e in tree_call["tree"]}
    assert by_path["docs/A.md"]["sha"] == "blob1"
    assert by_path["docs/old.md"]["sha"] is None  # deletion
    commit_call = next(p for m, e, p in calls if e.endswith("/git/commits"))
    assert commit_call["parents"] == ["base0"] and commit_call["tree"] == "tree1"


def test_release_tooling_public_boundary_and_gitignore():
    for rel in ("scripts/release.py", "scripts/smoke_bundle.py", "release.local.example.json"):
        text = (ROOT / rel).read_text(encoding="utf-8")
        assert "agent gjb" not in text
        assert "er6290650" not in text
    example = json.loads((ROOT / "release.local.example.json").read_text(encoding="utf-8"))
    assert "truth_dir" in example and "github_repo" in example
    gi = (ROOT / ".gitignore").read_text(encoding="utf-8")
    assert "release.local.json" in gi.splitlines()