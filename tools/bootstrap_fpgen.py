"""确保 fpgen 指纹模型就绪（安装 → 校验 → 解压 values.dat）。

流程：
  1) 优先调用 camoucore 的固定 pin 安装（网络通畅时一步到位）
  2) 失败时用 curl.exe 多轮重试下载归档到 cache/ 后本地安装（应对 GitHub 连接不稳）
  3) 调用 fix_fpgen_model.py 解压 values.dat 并通过 sha256 校验
可重复执行，幂等。
"""
import hashlib
import pathlib
import subprocess
import sys
import warnings

warnings.filterwarnings("ignore")

HERE = pathlib.Path(__file__).resolve().parent
TOOL_ROOT = HERE.parent
CACHE_DIR = TOOL_ROOT / "cache"
ARCHIVE = CACHE_DIR / "fpgen-model-release.zip"


def _curl_download(url, dest, attempts=12):
    dest.parent.mkdir(parents=True, exist_ok=True)
    for i in range(1, attempts + 1):
        if dest.exists():
            dest.unlink()
        subprocess.run(
            ["curl.exe", "-4", "-sS", "-L", "--http1.1", "--connect-timeout", "15",
             "--max-time", "120", "-o", str(dest), url],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        size = dest.stat().st_size if dest.exists() else 0
        print(f"[fpgen] curl 下载第 {i} 次 -> {size} bytes")
        if size > 100_000:
            return True
    return False


def main():
    import camoucore.fpgen_model as fm

    try:
        fm.ensure_fpgen_model()
        print("[fpgen] 固定模型已就绪（pinned）")
    except Exception as e:  # noqa: BLE001
        print(f"[fpgen] 自动安装失败（{type(e).__name__}: {str(e)[:160]}），改用 curl 重试下载归档 ...")
        if not _curl_download(fm.PIN["url"], ARCHIVE):
            print("[!] 归档下载失败：请检查网络后重跑本脚本")
            raise SystemExit(1)
        fm.ensure_fpgen_model(force=True, archive=ARCHIVE)
        print("[fpgen] 已从本地归档安装固定模型（pinned）")

    # 解压 values.dat（校验 sha256），解决 IndexedZstdFile 在部分路径下不可用的问题
    r = subprocess.run([sys.executable, "-W", "ignore", str(HERE / "fix_fpgen_model.py")])
    if r.returncode != 0:
        raise SystemExit(r.returncode)

    import importlib.util
    spec = importlib.util.find_spec("fpgen")
    values = pathlib.Path(spec.origin).parent / "data" / "values.dat"
    if not values.exists():
        print("[!] values.dat 未生成")
        raise SystemExit(1)
    sha = hashlib.sha256(values.read_bytes()).hexdigest()
    print(f"[fpgen] 完成：{values} (sha256={sha[:12]}…, {values.stat().st_size // 1048576} MB)")


if __name__ == "__main__":
    main()