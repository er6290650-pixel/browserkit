"""CLI commands for traditional ML text models and humanity scoring."""
from ..log_utils import ignore as _log_ignore
import json, sys
from pathlib import Path
from .. import humanity, textml


def _read_pred_inputs(args, allow_features: bool = False):
    """TextML 预测输入：--text 可重复（- 读 stdin），或 --file JSONL/纯文本行。"""
    texts = []
    rows = []
    file_path = getattr(args, "file", None)
    if file_path:
        try:
            raw = sys.stdin.read() if file_path == "-" else Path(file_path).expanduser().read_text(encoding="utf-8-sig")
        except Exception as e:  # noqa: BLE001
            return None, None, f"读取预测文件失败: {type(e).__name__}: {e}"
        for line in raw.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
                if isinstance(obj, dict):
                    rows.append(obj)
                    texts.append(str(obj.get("text") or ""))
                    continue
            except Exception:
                _log_ignore(__name__, "line 28")
            texts.append(line)
            rows.append({"text": line})
    for t in (getattr(args, "text", None) or []):
        if t == "-":
            t = sys.stdin.read()
        texts.append(str(t))
        rows.append({"text": str(t)})
    if not texts:
        return None, None, "需要 --text TEXT（可重复，- 读 stdin）或 --file FILE"
    if allow_features and getattr(args, "features", None):
        try:
            feats = json.loads(args.features)
            if not isinstance(feats, dict):
                return None, None, "--features 必须是 JSON 对象"
        except Exception as e:  # noqa: BLE001
            return None, None, f"--features 解析失败: {e}"
        if len(rows) == 1:
            rows[0]["features"] = feats
        else:
            for r in rows:
                r.setdefault("features", feats)
    return texts, rows, None


def _cmd_textml(args):
    sub = getattr(args, "textml_cmd", None) or "status"
    if sub in ("status", None):
        return textml.status()
    if sub == "list":
        return textml.list_models()
    if sub == "clear":
        return textml.clear(yes=bool(getattr(args, "yes", False)))
    if sub == "eval":
        return textml.evaluate_task(args.task, args.name, args.data)
    if sub == "bm25":
        act = getattr(args, "textml_action", None) or "index"
        if act == "index":
            return textml.index_bm25(args.data, name=args.name, k1=args.k1, b=args.b,
                                      char_ngrams=args.char_ngrams, use_jieba=bool(args.jieba))
        return textml.search_bm25(args.name, args.query, top_k=args.top_k)
    act = getattr(args, "textml_action", None) or "train"
    if sub == "vw" and act == "update":
        return textml.update_vw(args.name, args.data, epochs=args.epochs, lr=args.lr,
                                l2=args.l2, seed=args.seed)
    if act == "train":
        kw = {}
        for k in ("backend", "epochs", "lr", "l2", "min_df", "max_features", "char_ngrams",
                  "include_word", "use_jieba", "test_ratio", "seed", "epoch", "word_ngrams", "dim", "nbits"):
            if hasattr(args, k):
                kw[k] = getattr(args, k)
        if sub == "ner":
            kw = {k: kw[k] for k in ("epochs", "seed", "backend", "test_ratio") if k in kw}
        if sub in ("fasttext", "vw"):
            keep = {"backend", "epochs", "lr", "seed", "nbits"}
            if sub == "fasttext":
                keep |= {"epoch", "word_ngrams", "dim"}
            kw = {k: kw[k] for k in keep if k in kw}
        return textml.train_task(sub, args.data, args.name, **kw)
    texts, rows, err = _read_pred_inputs(args, allow_features=(sub == "tabular"))
    if err:
        return {"ok": False, "experimental": True, "code": "MISSING_TEXT", "error": err,
                "hint": "bk textml <task> predict --name NAME --text '文本' 或 --file preds.jsonl"}
    return textml.predict_task(sub, args.name, texts, rows=rows if sub == "tabular" else None)


def _cmd_humanity(args):
    sub = getattr(args, "humanity_cmd", None) or "status"
    if sub == "clear":
        return humanity.clear(yes=bool(getattr(args, "yes", False)))
    if sub in ("on", "enable"):
        return humanity.set_enabled(True)
    if sub in ("off", "disable"):
        return humanity.set_enabled(False)
    if sub in ("history", "trend"):
        return humanity.history(profile=getattr(args, "profile", None),
                                limit=getattr(args, "limit", 20))
    if sub in ("score", "show"):
        res = humanity.snapshot(profile=getattr(args, "profile", None),
                                url=getattr(args, "url", None), host=getattr(args, "host", None))
        res["hint"] = "三组分数：strict=常用封控规则最严合集（本地代理）；sources/labels=保留来源类别（如 cf_low）；daily=日常操作分（generic + site）。正常时不会自动注入，变化显著才提示。"
        return res
    return humanity.status()
