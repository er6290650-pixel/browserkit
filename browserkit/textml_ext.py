"""TextML 的 VW 适配、评估与 MCP 分发（从 textml.py 拆出，experimental）。"""
from __future__ import annotations

from .textml import (
    SCHEMA_VERSION,
    HashNgramModel,
    _PRIVACY_NOTE,
    _err,
    _has_mod,
    _load_builtin_model,
    _ner_metrics,
    _now_iso,
    _ok,
    _read_json,
    _safe_name,
    _write_json,
    classification_metrics,
    load_classification_examples,
    load_ner_examples,
    load_tabular_examples,
    models_dir,
    predict_tabular,
    predict_task,
    tokenize,
)

# ---------- 6. Vowpal Wabbit adapter + builtin hashing online ----------
def _train_vw_real(examples: list[dict], name: str, epochs: int, lr: float, nbits: int):
    from vowpalwabbit import pyvw  # type: ignore
    labels = sorted({e["label"] for e in examples})
    k = len(labels)
    lmap = {lab: i + 1 for i, lab in enumerate(labels)}
    model_path = models_dir() / f"{name}.vw"
    if k > 2:
        vw = pyvw.Workspace(oaa=k, loss_function="logistic", learning_rate=max(0.01, min(float(lr), 1.0)),
                            ngram=2, b=int(nbits), quiet=True)
    else:
        vw = pyvw.Workspace(loss_function="logistic", learning_rate=max(0.01, min(float(lr), 1.0)),
                            ngram=2, b=int(nbits), quiet=True)
    for _ in range(max(1, min(int(epochs or 10), 100))):
        for ex in examples:
            y = lmap[ex["label"]] if k > 2 else (1 if ex["label"] == labels[1] else -1)
            toks = tokenize(ex["text"], char_ngrams=(2, 3), include_word=True)
            vw.learn(f"{y} |text " + " ".join(t.replace(" ", "_") for t in toks[:2000]))
    vw.save(str(model_path))
    return model_path, labels


def train_vw(dataset: str, name: str = "vw", backend: str = "auto", epochs: int = 10,
             lr: float = 0.1, nbits: int = 14, seed: int = 42) -> dict:
    try:
        name = _safe_name(name)
        examples = load_classification_examples(dataset)
    except Exception as e:
        return _err("BAD_INPUT", f"{type(e).__name__}: {e}", "需要 JSONL {text,label}")
    backend = (backend or "auto").lower()
    if backend not in ("auto", "builtin", "vw", "vowpalwabbit"):
        return _err("BAD_BACKEND", f"未知 backend: {backend}", "可选 auto / vw / builtin")
    want_vw = backend in ("vw", "vowpalwabbit")
    if want_vw and not _has_mod("vowpalwabbit"):
        return _err("BACKEND_MISSING", "未安装 vowpalwabbit",
                    "pip install vowpalwabbit，或使用 --backend auto/builtin（内置 hashing-trick 在线 logistic）")
    if backend in ("auto", "vw", "vowpalwabbit") and _has_mod("vowpalwabbit"):
        try:
            model_path, labels = _train_vw_real(examples, name, epochs, lr, nbits)
            meta = {"v": SCHEMA_VERSION, "type": "vw_meta", "name": name, "backend": "vowpalwabbit",
                    "created_at": _now_iso(), "experimental": True, "labels": labels,
                    "config": {"epochs": epochs, "lr": lr, "nbits": nbits},
                    "artifact": model_path.name, "samples": len(examples)}
            _write_json(models_dir() / f"{name}.vw.json", meta)
            return _ok(task="vw", name=name, backend="vowpalwabbit", model=str(model_path),
                       classes=labels, samples=len(examples), note=_PRIVACY_NOTE)
        except Exception as e:
            if want_vw:
                return _err("BACKEND_ERROR", f"VW 训练失败: {type(e).__name__}: {e}", "检查数据格式与 vowpalwabbit 安装")
    hm = HashNgramModel(nbits=nbits)
    try:
        hm.fit(examples, epochs=max(5, int(epochs)), lr=lr, seed=seed)
    except Exception as e:
        return _err("TRAIN_FAILED", f"{type(e).__name__}: {e}")
    preds = [hm.predict(e["text"])["label"] for e in examples]
    metrics = {"train": classification_metrics([e["label"] for e in examples], preds)}
    model = {"v": SCHEMA_VERSION, "type": "vw_builtin", "name": name, "backend": "builtin_hash_online",
             "created_at": _now_iso(), "experimental": True, "hash_model": hm.to_dict(),
             "config": {"epochs": epochs, "lr": lr, "nbits": nbits, "seed": seed},
             "classes": hm.clf.classes, "samples": len(examples), "metrics": metrics}
    p = models_dir() / f"{name}.json"
    _write_json(p, model)
    return _ok(task="vw", name=name, backend="builtin_hash_online", model=str(p), classes=hm.clf.classes,
               samples=len(examples), metrics=metrics,
               warning="未安装 vowpalwabbit，已回退内置 hashing-trick 在线线性模型",
               note=_PRIVACY_NOTE)


def predict_vw(name: str, texts: list[str]) -> dict:
    try:
        name = _safe_name(name)
    except ValueError as e:
        return _err("BAD_NAME", str(e))
    meta_path = models_dir() / f"{name}.vw.json"
    if meta_path.is_file():
        meta = _read_json(meta_path)
        if not _has_mod("vowpalwabbit"):
            return _err("BACKEND_MISSING", "模型由 Vowpal Wabbit 训练，但当前环境未安装 vowpalwabbit",
                        "pip install vowpalwabbit，或重新用 --backend builtin 训练")
        try:
            from vowpalwabbit import pyvw  # type: ignore
            labels = [str(x) for x in (meta.get("labels") or [])]
            art = models_dir() / str(meta.get("artifact") or f"{name}.vw")
            k = len(labels)
            vw = (pyvw.Workspace(initial_regressor=str(art), oaa=k, quiet=True) if k > 2
                  else pyvw.Workspace(initial_regressor=str(art), quiet=True))
            preds = []
            for t in texts:
                toks = tokenize(t, char_ngrams=(2, 3), include_word=True)
                raw = vw.predict("|text " + " ".join(tok.replace(" ", "_") for tok in toks[:2000]))
                if k > 2:
                    try:
                        lab = labels[int(raw) - 1]
                    except Exception:
                        lab = labels[0] if labels else None
                else:
                    lab = labels[1] if float(raw) > 0 and len(labels) > 1 else (labels[0] if labels else None)
                preds.append({"text": t, "label": lab, "raw_score": raw})
            return _ok(task="vw", name=name, backend="vowpalwabbit", count=len(preds), predictions=preds)
        except Exception as e:
            return _err("PREDICT_FAILED", f"{type(e).__name__}: {e}")
    doc, err = _load_builtin_model(name, "vw_builtin")
    if err:
        return err
    try:
        hm = HashNgramModel.from_dict(doc.get("hash_model") or {})
        preds = []
        for t in texts:
            r = hm.predict(t)
            preds.append({"text": t, "label": r["label"], "confidence": r["confidence"], "scores": r["scores"]})
    except Exception as e:
        return _err("PREDICT_FAILED", f"{type(e).__name__}: {e}")
    return _ok(task="vw", name=name, backend="builtin_hash_online", count=len(preds), predictions=preds)


def update_vw(name: str, dataset: str, epochs: int = 1, lr: float = 0.1,
              l2: float = 1e-4, seed: int = 42) -> dict:
    """对内置 VW 兼容模型做在线增量更新（不重置权重与类别）。"""
    doc, err = _load_builtin_model(name, "vw_builtin")
    if err:
        if err.get("code") == "MODEL_TYPE_MISMATCH":
            return _err("BACKEND_UNSUPPORTED", "该 VW 模型由外部 vowpalwabbit 训练，当前不支持在线增量更新",
                        "重新用 --backend builtin 训练，或继续用原后端离线训练")
        return err
    try:
        examples = load_classification_examples(dataset)
    except (OSError, ValueError) as e:
        return _err("BAD_INPUT", f"{type(e).__name__}: {e}", "需要 JSONL {text,label} 或 TSV label\\ttext")
    try:
        hm = HashNgramModel.from_dict(doc.get("hash_model") or {})
        before_pred = [hm.predict(e["text"])["label"] for e in examples]
        before = classification_metrics([e["label"] for e in examples], before_pred)
        hm.partial_fit(examples, epochs=epochs, lr=lr, l2=l2, seed=seed)
        after_pred = [hm.predict(e["text"])["label"] for e in examples]
        after = classification_metrics([e["label"] for e in examples], after_pred)
    except ValueError as e:
        return _err("UPDATE_FAILED", f"{type(e).__name__}: {e}",
                    "增量更新只允许已有类别；新类别请重新完整训练")
    except (OSError, KeyError, TypeError) as e:
        return _err("UPDATE_FAILED", f"{type(e).__name__}: {e}")
    doc["hash_model"] = hm.to_dict()
    doc["samples"] = int(doc.get("samples") or 0) + len(examples)
    doc["updated_at"] = _now_iso()
    cfg = dict(doc.get("config") or {})
    cfg["last_update"] = {"samples": len(examples), "epochs": int(epochs), "lr": float(lr),
                          "l2": float(l2), "seed": int(seed)}
    doc["config"] = cfg
    metrics = dict(doc.get("metrics") or {})
    metrics["last_update"] = {"before": before, "after": after}
    doc["metrics"] = metrics
    p = models_dir() / f"{name}.json"
    _write_json(p, doc)
    return _ok(task="vw", name=name, backend="builtin_hash_online", model=str(p),
               updated_samples=len(examples), total_samples=doc["samples"],
               before=before, after=after, metrics=metrics, note=_PRIVACY_NOTE)


def evaluate_task(task: str, name: str, dataset: str) -> dict:
    """在带标签数据集上评估已保存模型：分类指标/混淆矩阵或 NER token/entity 指标。"""
    t = (task or "").lower()
    try:
        name = _safe_name(name)
    except ValueError as e:
        return _err("BAD_NAME", str(e))
    if t in ("tfidf", "tfidf_linear", "fasttext", "vw", "vowpalwabbit"):
        try:
            examples = load_classification_examples(dataset)
        except (OSError, ValueError) as e:
            return _err("BAD_INPUT", f"{type(e).__name__}: {e}", "需要 JSONL {text,label} 或 TSV label\\ttext")
        texts = [e["text"] for e in examples]
        pr = predict_task(t, name, texts)
        if not pr.get("ok"):
            return pr
        preds = [p.get("label") for p in pr.get("predictions") or []]
        gold = [e["label"] for e in examples]
        metrics = classification_metrics(gold, preds) if len(preds) == len(gold) else {
            "error": "prediction_count_mismatch", "expected": len(gold), "predicted": len(preds)}
        errors = []
        for ex, p, pred in zip(examples[:200], pr.get("predictions") or [], preds):
            if pred != ex["label"] and len(errors) < 20:
                errors.append({"text": ex["text"][:120], "expected": ex["label"],
                               "predicted": pred, "confidence": p.get("confidence")})
        return _ok(task=t, name=name, backend=pr.get("backend"), samples=len(examples),
                   metrics=metrics, error_examples=errors, note=_PRIVACY_NOTE)
    if t in ("tabular", "table"):
        try:
            examples = load_tabular_examples(dataset)
        except (OSError, ValueError) as e:
            return _err("BAD_INPUT", f"{type(e).__name__}: {e}", "需要 JSONL {text,features,label}")
        pr = predict_tabular(name, examples)
        if not pr.get("ok"):
            return pr
        preds = [p.get("label") for p in pr.get("predictions") or []]
        gold = [e["label"] for e in examples]
        metrics = classification_metrics(gold, preds) if len(preds) == len(gold) else {
            "error": "prediction_count_mismatch", "expected": len(gold), "predicted": len(preds)}
        errors = []
        for ex, p, pred in zip(examples[:200], pr.get("predictions") or [], preds):
            if pred != ex["label"] and len(errors) < 20:
                errors.append({"text": ex["text"][:120], "expected": ex["label"],
                               "predicted": pred, "confidence": p.get("confidence")})
        return _ok(task="tabular", name=name, backend=pr.get("backend"), samples=len(examples),
                   metrics=metrics, error_examples=errors, note=_PRIVACY_NOTE)
    if t == "ner":
        try:
            examples = load_ner_examples(dataset)
        except (OSError, ValueError) as e:
            return _err("BAD_INPUT", f"{type(e).__name__}: {e}", "需要 JSONL {tokens:[],labels:[]}")
        doc, err = _load_builtin_model(name, "structured_perceptron_ner")
        if err:
            return err
        labels = [str(x) for x in (doc.get("labels") or ["O"])]
        weights = doc.get("weights") or {}
        try:
            metrics = _ner_metrics(examples, labels, weights)
        except (KeyError, ValueError, TypeError, IndexError) as e:
            return _err("EVAL_FAILED", f"{type(e).__name__}: {e}")
        return _ok(task="ner", name=name, backend="builtin", samples=len(examples),
                   metrics=metrics, note=_PRIVACY_NOTE)
    return _err("BAD_TASK", f"未知评估 task: {task}", "可选 tfidf / fasttext / tabular / ner / vw")


def mcp_eval_update(act: str, args: dict) -> dict:
    """MCP browser_textml 的 eval / vw_update 分发。"""
    if act == "eval":
        task = str(args.get("task") or "").lower()
        if not task or not args.get("dataset") or not args.get("name"):
            return {"ok": False, "experimental": True, "code": "BAD_ARGS",
                    "error": "eval 需要 task(tfidf/fasttext/tabular/ner/vw)、name 与 dataset"}
        return evaluate_task(task, args["name"], args["dataset"])
    if not args.get("name") or not args.get("dataset"):
        return {"ok": False, "experimental": True, "code": "BAD_ARGS",
                "error": "vw_update 需要 name 与 dataset"}
    kw = {k: args[k] for k in ("epochs", "lr", "l2", "seed") if args.get(k) is not None}
    return update_vw(args["name"], args["dataset"], **kw)
