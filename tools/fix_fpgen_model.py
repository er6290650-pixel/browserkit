"""修复 fpgen 指纹模型在含中文路径的 venv 下 IndexedZstdFile 读取失败的问题。

做法：只把 values.dat.zst 解压为 values.dat 并校验 sha256（与 camoucore 固定 pin 一致），
values.json.zst / fingerprint-network.json.zst 保持不动。可重复执行。
"""
import hashlib
from pathlib import Path

import zstandard


def main():
    import camoucore.fpgen_model as fm

    data_dir = Path(fm.fpgen_data_dir())
    pin = fm.PIN["decompressed_sha256"]["values.dat"]
    dst = data_dir / "values.dat"

    if dst.exists() and hashlib.sha256(dst.read_bytes()).hexdigest() == pin:
        print("[ok] values.dat 已是固定模型，无需处理")
        return

    src = data_dir / "values.dat.zst"
    if not src.exists():
        print("[!] 缺少 values.dat.zst，请先运行: python -m camoufox fetch")
        raise SystemExit(1)

    with open(src, "rb") as s, open(dst, "wb") as o:
        zstandard.ZstdDecompressor().copy_stream(s, o)

    h = hashlib.sha256(dst.read_bytes()).hexdigest()
    if h != pin:
        dst.unlink(missing_ok=True)
        raise SystemExit("[!] sha256 不匹配：模型版本与当前 camoufox/camoucore 不一致，请重新执行 camoufox fetch")
    src.unlink()
    print("[ok] fpgen values.dat 已解压并通过 sha256 校验")


if __name__ == "__main__":
    main()