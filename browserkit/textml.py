"""Geodesic TextML — 实验性传统机器学习文本工具链（零第三方依赖可运行）。

六项实验性能力（全部默认本地、不联网、不上传）：
1. tfidf_linear : TF-IDF（词 + 字符 n-gram）→ 线性 softmax 分类器；可选 jieba 分词
2. fasttext     : fastText 监督分类适配器；未安装 fasttext 时回退内置 hashed n-gram 线性模型
3. tabular      : 文本 TF-IDF + 结构化/枚举特征融合的线性分类器
4. ner          : 结构化感知机序列标注 / NER（BIO 标签）
5. bm25         : 纯本地 BM25 检索索引与搜索
6. vw           : Vowpal Wabbit 在线学习适配器；未安装 vowpalwabbit 时回退内置 hashing-trick 在线线性模型

注意：模型与 BM25 索引可能包含训练语料的词表或原文，属于本地数据（默认 data/textml/），
不会自动上传；可用 `bk textml clear --yes` 或 `bk data clean --what textml --yes` 清理。
"""
from __future__ import annotations
from .log_utils import ignore as _log_ignore
import hashlib
import importlib.util
import json
import math
import os
import random
import re
import shutil
import sys
import tempfile
import time
import uuid
from collections import Counter, defaultdict
from pathlib import Path

from . import paths

SCHEMA_VERSION = 1
EXPERIMENTAL = True
STABILITY = "experimental"
DEFAULT_MAX_FEATURES = 20000
DEFAULT_CHAR_NGRAMS = (2, 3)
DEFAULT_MAX_CHARS = 50000

_PRIVACY_NOTE = (
    "实验性传统机器学习文本工具链：所有训练、预测、索引均在本地执行，不联网、不上传。"
    "模型/索引可能包含训练语料的词表或 BM25 原文，保存于本地 data/textml/；"
    "训练数据请自行确保已获授权并脱敏，勿把敏感密钥/个人隐私放入训练语料。"
)

DISCLAIMER_ZH = (
    "TextML 为实验性功能（experimental），参数、模型格式与行为可能调整。"
    "全部推理在本地 CPU 完成，不调用外部模型/网络；传统 ML 需要标注数据，"
    "语义泛化能力弱于深度模型/LLM。模型与索引可能含训练数据词表或原文，"
    "默认只保存在本机 data/textml/，不会自动上传；清理用 bk textml clear --yes。"
)
DISCLAIMER_EN = (
    "TextML is an experimental local classical-ML text toolkit. All training/inference runs "
    "locally on CPU with no external calls. Classical models require labeled data and have "
    "weaker semantic generalization than deep models/LLMs. Models and BM25 indexes may contain "
    "training vocabulary or raw text and stay under local data/textml/ unless you clear them."
)

FEATURES = [
    {"id": "tfidf_linear", "name": "TF-IDF + 线性分类", "cli": "bk textml tfidf",
     "description": "词 + 字符 n-gram TF-IDF，多项逻辑回归（softmax SGD），可选 jieba 分词"},
    {"id": "fasttext", "name": "fastText 监督分类", "cli": "bk textml fasttext",
     "description": "fastText 适配器；缺失时回退内置 hashed n-gram 线性模型"},
    {"id": "tabular", "name": "文本 + 结构化特征融合", "cli": "bk textml tabular",
     "description": "文本 TF-IDF 与数值/类别特征拼接后训练线性分类器；可选 CatBoost/LightGBM 由环境提供"},
    {"id": "ner", "name": "序列标注 / NER", "cli": "bk textml ner",
     "description": "内置结构化感知机（BIO 标签 + Viterbi 解码）；sklearn-crfsuite 可用时报告可选后端"},
    {"id": "bm25", "name": "BM25 检索", "cli": "bk textml bm25",
     "description": "纯 Python BM25Okapi 索引与搜索；适合本地文档检索/相似匹配"},
    {"id": "vw", "name": "Vowpal Wabbit 在线学习", "cli": "bk textml vw",
     "description": "VW 适配器；缺失时回退内置 hashing-trick 在线 logistic 模型"},
]

_WORD_RE = re.compile(r"[a-z0-9_]+|[\u4e00-\u9fff]")
_NAME_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
_TAG_RE = re.compile(r"^[^\s]{1,48}$")


# ---------- paths / common helpers ----------
def textml_dir() -> Path:
    custom = os.environ.get("BK_TEXTML_DIR")
    if custom:
        return Path(custom).expanduser()
    return paths.DATA_DIR / "textml"


def models_dir() -> Path:
    return textml_dir() / "models"


def indexes_dir() -> Path:
    return textml_dir() / "indexes"


def _ok(**kw):
    d = {"ok": True, "experimental": EXPERIMENTAL, "stability": STABILITY, "v": SCHEMA_VERSION}
    d.update(kw)
    return d


def _err(code: str, error: str, hint: str = "", **kw):
    d = {"ok": False, "experimental": EXPERIMENTAL, "stability": STABILITY,
         "code": code, "error": error}
    if hint:
        d["hint"] = hint
    d.update(kw)
    return d


def _has_mod(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, AttributeError, ValueError, TypeError):
        return False


def backends_status() -> dict:
    names = ("sklearn", "jieba", "fasttext", "catboost", "lightgbm", "xgboost",
             "sklearn_crfsuite", "rank_bm25", "vowpalwabbit")
    return {n: _has_mod(n) for n in names}


def _safe_name(name: str, what: str = "model") -> str:
    n = str(name or "").strip()
    if not _NAME_RE.match(n) or n in (".", ".."):
        raise ValueError(f"非法 {what} 名：只允许字母/数字/._-，长度 1-64")
    return n


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def _write_json(path: Path, obj) -> None:
    _atomic_write(path, json.dumps(obj, ensure_ascii=False, separators=(",", ":")))


def _read_json(path: Path) -> dict:
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
        return doc if isinstance(doc, dict) else {}
    except (OSError, ValueError, TypeError):
        return {}


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


def _new_run_id() -> str:
    return uuid.uuid4().hex[:10]


def _parse_ngrams(value) -> tuple:
    if value is None:
        return DEFAULT_CHAR_NGRAMS
    if isinstance(value, (list, tuple)):
        vals = value
    else:
        vals = str(value).replace("，", ",").split(",")
    out = []
    for x in vals:
        try:
            n = int(str(x).strip())
        except (TypeError, ValueError, OverflowError):
            _log_ignore(__name__, "line 169"); continue
        if 1 <= n <= 8 and n not in out:
            out.append(n)
    return tuple(sorted(out)) or DEFAULT_CHAR_NGRAMS


def _check_label(label) -> str:
    s = str(label or "").strip()
    if not s or len(s) > 64 or any(ch.isspace() for ch in s):
        raise ValueError("label 必须是非空、无空白、长度 <=64 的字符串")
    return s


# ---------- tokenization / vectorization ----------
def tokenize(text, use_jieba: bool = False, char_ngrams=DEFAULT_CHAR_NGRAMS,
             include_word: bool = True, max_chars: int = DEFAULT_MAX_CHARS) -> list[str]:
    """轻量分词：拉丁词/CJK 单字 + 字符 n-gram；可选 jieba（缺失时自动回退）。"""
    s = str(text or "")[:max(0, int(max_chars or DEFAULT_MAX_CHARS))].lower()
    if not s.strip():
        return []
    ngrams = _parse_ngrams(char_ngrams)
    tokens: list[str] = []
    if include_word:
        jieba_ok = False
        if use_jieba and _has_mod("jieba"):
            try:
                import jieba  # type: ignore
                words = [w.strip() for w in jieba.lcut(s) if w.strip()]
                tokens.extend("w:" + w for w in words)
                jieba_ok = True
            except (ImportError, OSError, AttributeError, TypeError, ValueError):
                jieba_ok = False
        if not jieba_ok:
            tokens.extend("w:" + w for w in _WORD_RE.findall(s))
    # 字符 n-gram：压缩空白后滑窗
    compact = re.sub(r"\s+", " ", s).strip()
    for n in ngrams:
        if n <= 0 or len(compact) < n:
            continue
        for i in range(len(compact) - n + 1):
            g = compact[i:i + n]
            if g.strip():
                tokens.append(f"c{n}:{g}")
    if len(tokens) > 60000:
        tokens = tokens[:60000]
    return tokens


def _l2_normalize(vec: dict) -> dict:
    norm = math.sqrt(sum(float(v) * float(v) for v in vec.values()))
    if norm <= 0:
        return {}
    return {k: round(float(v) / norm, 6) for k, v in vec.items() if abs(float(v)) > 1e-12}


class TfidfVectorizer:
    """纯 Python 稀疏 TF-IDF（词 + 字符 n-gram），JSON 可序列化。"""

    def __init__(self, include_word: bool = True, char_ngrams=DEFAULT_CHAR_NGRAMS,
                 use_jieba: bool = False, min_df: int = 1, max_features: int = DEFAULT_MAX_FEATURES,
                 max_chars: int = DEFAULT_MAX_CHARS):
        self.include_word = bool(include_word)
        self.char_ngrams = tuple(_parse_ngrams(char_ngrams))
        self.use_jieba = bool(use_jieba)
        self.min_df = max(1, int(min_df or 1))
        self.max_features = max(1, int(max_features or DEFAULT_MAX_FEATURES))
        self.max_chars = max(1000, int(max_chars or DEFAULT_MAX_CHARS))
        self.vocab: dict[str, int] = {}
        self.idf: dict[str, float] = {}
        self.n_docs = 0

    def _tokens(self, text):
        return tokenize(text, use_jieba=self.use_jieba, char_ngrams=self.char_ngrams,
                        include_word=self.include_word, max_chars=self.max_chars)

    def fit(self, docs):
        df = Counter()
        n = 0
        for d in docs:
            n += 1
            df.update(set(self._tokens(d)))
        items = [(t, c) for t, c in df.items() if c >= self.min_df]
        items.sort(key=lambda x: (-x[1], x[0]))
        items = items[:self.max_features]
        self.vocab = {t: i for i, (t, _) in enumerate(items)}
        self.idf = {t: round(math.log((1.0 + n) / (1.0 + c)) + 1.0, 6) for t, c in items}
        self.n_docs = n
        return self

    def transform(self, text) -> dict:
        toks = self._tokens(text)
        if not toks:
            return {}
        cnt = Counter(toks)
        vec = {}
        for t, c in cnt.items():
            if t in self.idf:
                vec[t] = (1.0 + math.log(c)) * self.idf[t]
        return _l2_normalize(vec)

    def to_dict(self) -> dict:
        return {
            "kind": "tfidf",
            "include_word": self.include_word,
            "char_ngrams": list(self.char_ngrams),
            "use_jieba": self.use_jieba,
            "min_df": self.min_df,
            "max_features": self.max_features,
            "max_chars": self.max_chars,
            "n_docs": self.n_docs,
            "vocab_size": len(self.vocab),
            "idf": self.idf,
        }

    @classmethod
    def from_dict(cls, doc: dict):
        obj = cls(include_word=doc.get("include_word", True),
                  char_ngrams=doc.get("char_ngrams", DEFAULT_CHAR_NGRAMS),
                  use_jieba=bool(doc.get("use_jieba", False)),
                  min_df=int(doc.get("min_df", 1) or 1),
                  max_features=int(doc.get("max_features", DEFAULT_MAX_FEATURES) or DEFAULT_MAX_FEATURES),
                  max_chars=int(doc.get("max_chars", DEFAULT_MAX_CHARS) or DEFAULT_MAX_CHARS))
        obj.idf = {str(k): float(v) for k, v in (doc.get("idf") or {}).items()}
        obj.vocab = {t: i for i, t in enumerate(sorted(obj.idf.keys()))}
        obj.n_docs = int(doc.get("n_docs", 0) or 0)
        return obj


class SparseLinearClassifier:
    """纯 Python 多项式逻辑回归（稀疏特征 + softmax SGD + L2）。"""

    def __init__(self):
        self.classes: list[str] = []
        self.weights: list[dict[str, float]] = []
        self.bias: list[float] = []

    def fit(self, X: list[dict], y: list[str], epochs: int = 30, lr: float = 0.5,
            l2: float = 1e-4, seed: int = 42):
        if not X:
            raise ValueError("训练样本为空")
        classes = sorted({str(v) for v in y})
        if len(classes) < 2:
            raise ValueError("至少需要 2 个类别")
        cidx = {c: i for i, c in enumerate(classes)}
        k = len(classes)
        weights = [defaultdict(float) for _ in range(k)]
        bias = [0.0] * k
        idx = list(range(len(X)))
        rng = random.Random(int(seed))
        epochs = max(1, min(int(epochs or 30), 500))
        lr = max(1e-5, min(float(lr or 0.5), 10.0))
        l2 = max(0.0, min(float(l2 or 0.0), 1.0))
        for _ in range(epochs):
            rng.shuffle(idx)
            for ii in idx:
                x = X[ii]
                yi = cidx[str(y[ii])]
                scores = []
                for c in range(k):
                    w = weights[c]
                    s = bias[c]
                    for t, v in x.items():
                        wv = w.get(t)
                        if wv:
                            s += wv * v
                    scores.append(s)
                m = max(scores)
                ex = [math.exp(s - m) for s in scores]
                z = sum(ex) or 1.0
                probs = [e / z for e in ex]
                for c in range(k):
                    g = probs[c] - (1.0 if c == yi else 0.0)
                    if abs(g) < 1e-10:
                        continue
                    bias[c] -= lr * g
                    wc = weights[c]
                    for t, v in x.items():
                        old = wc.get(t, 0.0)
                        new = old - lr * (g * v + l2 * old)
                        if abs(new) < 1e-7:
                            wc.pop(t, None)
                        else:
                            wc[t] = new
        self.classes = classes
        self.weights = [{t: round(float(v), 6) for t, v in w.items() if abs(v) > 1e-6} for w in weights]
        self.bias = [round(float(b), 6) for b in bias]
        return self

    def partial_fit(self, X: list[dict], y: list[str], epochs: int = 1, lr: float = 0.1,
                    l2: float = 1e-4, seed: int = 42):
        """在已有权重上继续 SGD 增量更新；未知标签报错，不重置已有类别。"""
        if not X:
            raise ValueError("增量训练样本为空")
        if not self.classes or len(self.weights) != len(self.classes):
            raise ValueError("模型缺少可增量更新的类别权重，请先完整训练")
        cidx = {c: i for i, c in enumerate(self.classes)}
        unknown = sorted({str(v) for v in y if str(v) not in cidx})
        if unknown:
            raise ValueError(f"增量训练包含未知标签: {unknown[:5]}")
        weights = [defaultdict(float, {k: float(v) for k, v in w.items()}) for w in self.weights]
        bias = [float(b) for b in self.bias]
        k = len(self.classes)
        idx = list(range(len(X)))
        rng = random.Random(int(seed))
        epochs = max(1, min(int(epochs or 1), 100))
        lr = max(1e-5, min(float(lr or 0.1), 1.0))
        l2 = max(0.0, min(float(l2 or 1e-4), 1.0))
        for _ in range(epochs):
            rng.shuffle(idx)
            for ii in idx:
                x = X[ii]
                yi = cidx[str(y[ii])]
                scores = [bias[c] + sum(weights[c].get(t, 0.0) * v for t, v in x.items()) for c in range(k)]
                m = max(scores)
                ex = [math.exp(sc - m) for sc in scores]
                z = sum(ex) or 1.0
                probs = [e / z for e in ex]
                for c in range(k):
                    g = probs[c] - (1.0 if c == yi else 0.0)
                    if abs(g) < 1e-10:
                        continue
                    bias[c] -= lr * g
                    wc = weights[c]
                    for t, v in x.items():
                        old = wc.get(t, 0.0)
                        new = old - lr * (g * v + l2 * old)
                        if abs(new) < 1e-7:
                            wc.pop(t, None)
                        else:
                            wc[t] = new
        self.weights = [{t: round(float(v), 6) for t, v in w.items() if abs(v) > 1e-6} for w in weights]
        self.bias = [round(float(b), 6) for b in bias]
        return self

    def decision_scores(self, x: dict) -> list[float]:
        out = []
        for c, w in enumerate(self.weights):
            s = float(self.bias[c]) if c < len(self.bias) else 0.0
            for t, v in x.items():
                wv = w.get(t)
                if wv:
                    s += wv * v
            out.append(round(s, 6))
        return out

    def predict_proba(self, x: dict) -> dict:
        sc = self.decision_scores(x)
        if not sc:
            return {}
        m = max(sc)
        ex = [math.exp(s - m) for s in sc]
        z = sum(ex) or 1.0
        return {c: round(e / z, 6) for c, e in zip(self.classes, ex)}

    def predict(self, x: dict) -> dict:
        sc = self.decision_scores(x)
        if not sc:
            return {"label": None, "confidence": 0.0, "scores": []}
        best = max(range(len(sc)), key=lambda i: (sc[i], self.classes[i]))
        prob = self.predict_proba(x)
        order = sorted(range(len(sc)), key=lambda i: (-sc[i], self.classes[i]))
        return {
            "label": self.classes[best],
            "confidence": round(float(prob.get(self.classes[best], 0.0)), 6),
            "scores": [{"label": self.classes[i], "score": sc[i]} for i in order[:5]],
        }

    def to_dict(self) -> dict:
        return {"kind": "sparse_linear_softmax", "classes": self.classes,
                "weights": self.weights, "bias": self.bias}

    @classmethod
    def from_dict(cls, doc: dict):
        obj = cls()
        obj.classes = [str(c) for c in (doc.get("classes") or [])]
        obj.weights = [{str(k): float(v) for k, v in (w or {}).items()} for w in (doc.get("weights") or [])]
        obj.bias = [float(b) for b in (doc.get("bias") or [])]
        return obj


# ---------- dataset loading ----------
def _read_text(path: str) -> str:
    if str(path) == "-":
        return sys.stdin.read()
    return Path(path).expanduser().read_text(encoding="utf-8-sig")


def _iter_jsonl(raw: str):
    text = raw.lstrip("\ufeff").strip()
    if not text:
        return []
    if text[0] in "[{":
        try:
            doc = json.loads(text)
            if isinstance(doc, list):
                return doc
            if isinstance(doc, dict):
                for key in ("examples", "data", "items", "records"):
                    if isinstance(doc.get(key), list):
                        return doc[key]
                return [doc]
        except (OSError, ValueError, TypeError):
            _log_ignore(__name__, "line 471")
    out = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
            if isinstance(obj, dict):
                out.append(obj)
        except (TypeError, ValueError):
            _log_ignore(__name__, "line 482"); continue
    return out


def load_classification_examples(path: str) -> list[dict]:
    raw = _read_text(path)
    items = _iter_jsonl(raw)
    if items:
        out = []
        for i, it in enumerate(items):
            if not isinstance(it, dict):
                continue
            text = it.get("text")
            if text is None:
                text = it.get("content", it.get("sentence", ""))
            label = it.get("label")
            if label is None:
                label = it.get("target", it.get("class"))
            if label is None:
                lab = it.get("labels")
                if isinstance(lab, list) and lab:
                    label = lab[0]
            try:
                out.append({"text": str(text or ""), "label": _check_label(label)})
            except ValueError as e:
                raise ValueError(f"第 {i + 1} 条样本 label 无效: {e}")
        if not out:
            raise ValueError("未找到有效分类样本")
        return out
    out = []
    for i, line in enumerate(raw.splitlines()):
        line = line.strip()
        if not line:
            continue
        if "\t" in line:
            lab, text = line.split("\t", 1)
        elif line.startswith("__label__") and " " in line:
            lab, text = line.split(" ", 1)
            lab = lab[len("__label__"):]
        else:
            raise ValueError(f"无法解析第 {i + 1} 行；请用 JSONL（text/label）或 TSV（label\\ttext）")
        out.append({"text": text, "label": _check_label(lab)})
    if not out:
        raise ValueError("训练样本为空")
    return out


def load_tabular_examples(path: str) -> list[dict]:
    items = _iter_jsonl(_read_text(path))
    out = []
    for i, it in enumerate(items):
        if not isinstance(it, dict):
            continue
        label = it.get("label", it.get("target"))
        try:
            label = _check_label(label)
        except ValueError as e:
            raise ValueError(f"第 {i + 1} 条样本 label 无效: {e}")
        feats = it.get("features")
        if not isinstance(feats, dict):
            feats = {k: v for k, v in it.items() if k not in ("text", "label", "target", "id")}
        out.append({"text": str(it.get("text") or ""), "features": feats, "label": label})
    if not out:
        raise ValueError("未找到有效 tabular 样本（JSONL 需含 text/features/label）")
    return out


def load_ner_examples(path: str) -> list[dict]:
    items = _iter_jsonl(_read_text(path))
    out = []
    for i, it in enumerate(items):
        if not isinstance(it, dict):
            continue
        tokens = it.get("tokens")
        labels = it.get("labels")
        if tokens is None and isinstance(it.get("text"), str) and isinstance(labels, list):
            raw_tokens = list(it["text"]) if any("\u4e00" <= c <= "\u9fff" for c in it["text"]) else it["text"].split()
            tokens = raw_tokens
        if not isinstance(tokens, list) or not isinstance(labels, list) or len(tokens) != len(labels) or not tokens:
            raise ValueError(f"第 {i + 1} 条 NER 样本需含等长非空 tokens[] 与 labels[]")
        out.append({"tokens": [str(t) for t in tokens], "labels": [_check_label(x) for x in labels]})
    if not out:
        raise ValueError("未找到有效 NER 样本")
    return out


def load_docs(path: str) -> list[dict]:
    raw = _read_text(path)
    items = _iter_jsonl(raw)
    docs = []
    if items:
        for i, it in enumerate(items):
            if not isinstance(it, dict):
                continue
            text = str(it.get("text", it.get("content", "")) or "")
            if not text.strip():
                continue
            docs.append({"id": str(it.get("id") or f"doc-{i + 1}"), "text": text})
    else:
        for i, line in enumerate(raw.splitlines()):
            line = line.strip()
            if line:
                docs.append({"id": f"doc-{i + 1}", "text": line})
    if not docs:
        raise ValueError("未找到有效文档（JSONL 需含 text；或纯文本每行一篇）")
    return docs


# ---------- shared metrics ----------
def classification_metrics(y_true: list[str], y_pred: list[str]) -> dict:
    n = len(y_true)
    if not n:
        return {"accuracy": None, "macro_f1": None, "labels": {}}
    labels = sorted(set(y_true) | set(y_pred))
    per = {}
    f1s = []
    precs = []
    recs = []
    confusion: dict[str, dict[str, int]] = {}
    for a, b in zip(y_true, y_pred):
        row = confusion.setdefault(str(a), {})
        row[str(b)] = row.get(str(b), 0) + 1
    for lab in labels:
        tp = sum(1 for a, b in zip(y_true, y_pred) if a == lab and b == lab)
        fp = sum(1 for a, b in zip(y_true, y_pred) if a != lab and b == lab)
        fn = sum(1 for a, b in zip(y_true, y_pred) if a == lab and b != lab)
        p = tp / (tp + fp) if (tp + fp) else 0.0
        r = tp / (tp + fn) if (tp + fn) else 0.0
        f1 = 2 * p * r / (p + r) if (p + r) else 0.0
        per[lab] = {"precision": round(p, 4), "recall": round(r, 4), "f1": round(f1, 4), "support": tp + fn}
        f1s.append(f1)
        precs.append(p)
        recs.append(r)
    return {
        "accuracy": round(sum(1 for a, b in zip(y_true, y_pred) if a == b) / n, 4),
        "macro_f1": round(sum(f1s) / len(f1s), 4) if f1s else None,
        "macro_precision": round(sum(precs) / len(precs), 4) if precs else None,
        "macro_recall": round(sum(recs) / len(recs), 4) if recs else None,
        "samples": n,
        "labels": per,
        "confusion": confusion,
    }


def _split_examples(examples: list[dict], test_ratio: float = 0.0, seed: int = 42):
    if not test_ratio or test_ratio <= 0 or len(examples) < 4:
        return examples, []
    n_test = max(1, min(len(examples) - 1, int(round(len(examples) * min(float(test_ratio), 0.9)))))
    idx = list(range(len(examples)))
    random.Random(int(seed)).shuffle(idx)
    test_idx = set(idx[:n_test])
    train = [ex for i, ex in enumerate(examples) if i not in test_idx]
    test = [ex for i, ex in enumerate(examples) if i in test_idx]
    if len({e["label"] for e in train}) < 2:
        return examples, []
    return train, test


def _classify_predict_texts(examples, texts):
    return [{"text": t, **examples.predict(t)} for t in texts]


# ---------- 1. TF-IDF + linear ----------
def train_tfidf(dataset: str, name: str = "tfidf", epochs: int = 30, lr: float = 0.5,
                l2: float = 1e-4, min_df: int = 1, max_features: int = DEFAULT_MAX_FEATURES,
                char_ngrams=DEFAULT_CHAR_NGRAMS, include_word: bool = True, use_jieba: bool = False,
                test_ratio: float = 0.0, seed: int = 42, backend: str = "auto") -> dict:
    try:
        name = _safe_name(name)
        examples = load_classification_examples(dataset)
    except (OSError, ValueError, TypeError) as e:
        return _err("BAD_INPUT", f"{type(e).__name__}: {e}",
                    "需要 JSONL {text,label} 或 TSV label\\ttext；name 仅允许字母数字._-")
    backend = (backend or "auto").lower()
    if backend not in ("auto", "builtin"):
        if backend == "sklearn" and not _has_mod("sklearn"):
            return _err("BACKEND_MISSING", "未安装 scikit-learn",
                        "pip install scikit-learn，或使用 --backend auto/builtin（零依赖内置 logistic）")
        if backend == "sklearn":
            return _err("BACKEND_UNSUPPORTED", "当前实验版 TF-IDF 内置后端为纯 Python softmax 线性模型",
                        "请使用 --backend builtin/auto；如需 sklearn 可直接调用 scikit-learn pipeline")
        return _err("BAD_BACKEND", f"未知 backend: {backend}", "可选 auto / builtin")
    train_ex, test_ex = _split_examples(examples, test_ratio, seed)
    vec = TfidfVectorizer(include_word=include_word, char_ngrams=char_ngrams, use_jieba=use_jieba,
                          min_df=min_df, max_features=max_features)
    try:
        vec.fit([e["text"] for e in train_ex])
        X = [vec.transform(e["text"]) for e in train_ex]
        y = [e["label"] for e in train_ex]
        clf = SparseLinearClassifier().fit(X, y, epochs=epochs, lr=lr, l2=l2, seed=seed)
    except (ValueError, TypeError, KeyError, IndexError, ZeroDivisionError, OverflowError) as e:
        return _err("TRAIN_FAILED", f"{type(e).__name__}: {e}", "检查标签是否至少有 2 类、样本是否非空")
    train_pred = [clf.predict(x)["label"] for x in X]
    metrics = classification_metrics(y, train_pred)
    holdout = None
    if test_ex:
        te_pred = [clf.predict(vec.transform(e["text"]))["label"] for e in test_ex]
        holdout = classification_metrics([e["label"] for e in test_ex], te_pred)
        holdout["samples"] = len(test_ex)
    model = {
        "v": SCHEMA_VERSION, "type": "tfidf_linear", "name": name, "backend": "builtin",
        "created_at": _now_iso(), "experimental": True,
        "config": {"epochs": epochs, "lr": lr, "l2": l2, "use_jieba": bool(use_jieba),
                   "jieba_used": bool(use_jieba and _has_mod("jieba")), "char_ngrams": list(_parse_ngrams(char_ngrams)),
                   "include_word": bool(include_word), "seed": seed},
        "vectorizer": vec.to_dict(), "classifier": clf.to_dict(),
        "metrics": {"train": metrics, "holdout": holdout},
        "samples": len(train_ex),
    }
    p = models_dir() / f"{name}.json"
    _write_json(p, model)
    return _ok(task="tfidf_linear", name=name, model=str(p), backend="builtin",
               classes=clf.classes, samples=len(train_ex), vocab_size=len(vec.idf),
               metrics=model["metrics"], warning=(None if (not use_jieba or _has_mod("jieba")) else "jieba 未安装，已回退字符 n-gram + 单字分词"),
               note=_PRIVACY_NOTE)


def _load_builtin_model(name: str, expected_type: str) -> tuple[dict | None, dict | None]:
    try:
        name = _safe_name(name)
    except ValueError as e:
        return None, _err("BAD_NAME", str(e))
    p = models_dir() / f"{name}.json"
    if not p.is_file():
        return None, _err("MODEL_NOT_FOUND", f"找不到模型: {name}",
                          f"先运行训练命令，或 bk textml list 查看已有模型")
    doc = _read_json(p)
    if not doc:
        return None, _err("MODEL_INVALID", f"模型文件无法解析: {p}")
    if doc.get("type") != expected_type:
        return None, _err("MODEL_TYPE_MISMATCH", f"模型 {name} 类型为 {doc.get('type')}，不是 {expected_type}")
    return doc, None


def predict_tfidf(name: str, texts: list[str]) -> dict:
    doc, err = _load_builtin_model(name, "tfidf_linear")
    if err:
        return err
    try:
        vec = TfidfVectorizer.from_dict(doc["vectorizer"])
        clf = SparseLinearClassifier.from_dict(doc["classifier"])
        preds = []
        for t in texts:
            x = vec.transform(t)
            r = clf.predict(x)
            preds.append({"text": t, "label": r["label"], "confidence": r["confidence"], "scores": r["scores"]})
    except (ValueError, TypeError, KeyError, IndexError, ZeroDivisionError, OverflowError, AttributeError) as e:
        return _err("PREDICT_FAILED", f"{type(e).__name__}: {e}")
    return _ok(task="tfidf_linear", name=name, backend="builtin", count=len(preds), predictions=preds)


# ---------- 2. fastText adapter + builtin hash ngram ----------
class HashNgramModel:
    """fastText 风格的 hashed n-gram 线性分类器（纯 Python 回退）。"""

    def __init__(self, nbits: int = 14, char_ngrams=DEFAULT_CHAR_NGRAMS,
                 include_word: bool = True, use_jieba: bool = False,
                 max_chars: int = DEFAULT_MAX_CHARS):
        self.nbits = max(4, min(int(nbits or 14), 20))
        self.char_ngrams = tuple(_parse_ngrams(char_ngrams))
        self.include_word = bool(include_word)
        self.use_jieba = bool(use_jieba)
        self.max_chars = max(1000, int(max_chars or DEFAULT_MAX_CHARS))
        self.clf = SparseLinearClassifier()

    def featurize(self, text) -> dict:
        toks = tokenize(text, use_jieba=self.use_jieba, char_ngrams=self.char_ngrams,
                        include_word=self.include_word, max_chars=self.max_chars)
        if not toks:
            return {}
        cnt = Counter(toks)
        mod = 1 << self.nbits
        vec = {}
        for t, c in cnt.items():
            h = int.from_bytes(hashlib.blake2b(t.encode("utf-8"), digest_size=8).digest(), "big")
            key = "h:" + str(h % mod)
            vec[key] = vec.get(key, 0.0) + (1.0 + math.log(c))
        return _l2_normalize(vec)

    def fit(self, examples: list[dict], epochs=20, lr=0.5, l2=1e-4, seed=42):
        X = [self.featurize(e["text"]) for e in examples]
        y = [e["label"] for e in examples]
        self.clf.fit(X, y, epochs=epochs, lr=lr, l2=l2, seed=seed)
        return self

    def partial_fit(self, examples: list[dict], epochs=1, lr=0.1, l2=1e-4, seed=42):
        X = [self.featurize(e["text"]) for e in examples]
        y = [e["label"] for e in examples]
        self.clf.partial_fit(X, y, epochs=epochs, lr=lr, l2=l2, seed=seed)
        return self

    def predict(self, text: str) -> dict:
        return self.clf.predict(self.featurize(text))

    def to_dict(self) -> dict:
        return {"kind": "hash_ngram", "nbits": self.nbits, "char_ngrams": list(self.char_ngrams),
                "include_word": self.include_word, "use_jieba": self.use_jieba,
                "max_chars": self.max_chars, "classifier": self.clf.to_dict()}

    @classmethod
    def from_dict(cls, doc: dict):
        obj = cls(nbits=doc.get("nbits", 14), char_ngrams=doc.get("char_ngrams", DEFAULT_CHAR_NGRAMS),
                  include_word=doc.get("include_word", True), use_jieba=bool(doc.get("use_jieba", False)),
                  max_chars=int(doc.get("max_chars", DEFAULT_MAX_CHARS) or DEFAULT_MAX_CHARS))
        obj.clf = SparseLinearClassifier.from_dict(doc.get("classifier") or {})
        return obj


def _fasttext_real_available() -> bool:
    return _has_mod("fasttext")


def _train_fasttext_real(examples: list[dict], name: str, epoch: int, lr: float,
                         word_ngrams: int, dim: int):
    import fasttext  # type: ignore
    fd, tmp_path = tempfile.mkstemp(prefix="bk-ft-", suffix=".txt", text=True)
    os.close(fd)
    try:
        with open(tmp_path, "w", encoding="utf-8") as fh:
            for ex in examples:
                toks = tokenize(ex["text"], use_jieba=False, char_ngrams=(2, 3), include_word=True)
                # fastText 需要空格分隔 token；仅保留不含空白的 token
                words = [t.replace(" ", "_") for t in toks if t and not any(ch.isspace() for ch in t)]
                fh.write("__label__" + ex["label"] + " " + " ".join(words[:2000]) + "\n")
        model = fasttext.train_supervised(input=tmp_path, epoch=max(1, int(epoch)), lr=max(1e-4, float(lr)),
                                          wordNgrams=max(1, int(word_ngrams)), dim=max(2, int(dim)),
                                          verbose=0, seed=42)
        model_path = models_dir() / f"{name}.fasttext.bin"
        model.save_model(str(model_path))
        return model_path, model
    finally:
        try:
            os.remove(tmp_path)
        except OSError:
            _log_ignore(__name__, "line 816")


def train_fasttext(dataset: str, name: str = "fasttext", backend: str = "auto",
                   epoch: int = 5, lr: float = 0.1, word_ngrams: int = 2, dim: int = 16,
                   nbits: int = 14, seed: int = 42) -> dict:
    try:
        name = _safe_name(name)
        examples = load_classification_examples(dataset)
    except (OSError, ValueError, TypeError) as e:
        return _err("BAD_INPUT", f"{type(e).__name__}: {e}", "需要 JSONL {text,label}；name 仅允许字母数字._-")
    backend = (backend or "auto").lower()
    if backend not in ("auto", "builtin", "fasttext"):
        return _err("BAD_BACKEND", f"未知 backend: {backend}", "可选 auto / fasttext / builtin")
    if backend == "fasttext" and not _fasttext_real_available():
        return _err("BACKEND_MISSING", "未安装 fasttext",
                    "pip install fasttext-wheel（或 fasttext）；也可用 --backend builtin/auto 的内置 hashed n-gram 线性模型")
    if backend in ("auto", "fasttext") and _fasttext_real_available():
        try:
            model_path, model = _train_fasttext_real(examples, name, epoch, lr, word_ngrams, dim)
            labels = sorted({e["label"] for e in examples})
            meta = {"v": SCHEMA_VERSION, "type": "fasttext_meta", "name": name, "backend": "fasttext",
                    "created_at": _now_iso(), "experimental": True, "labels": labels,
                    "config": {"epoch": epoch, "lr": lr, "word_ngrams": word_ngrams, "dim": dim},
                    "artifact": model_path.name, "samples": len(examples),
                    "metrics": {"train": classification_metrics(
                        [e["label"] for e in examples],
                        [model.predict(e["text"])[0][0].replace("__label__", "", 1) for e in examples])}}
            _write_json(models_dir() / f"{name}.fasttext.json", meta)
            return _ok(task="fasttext", name=name, backend="fasttext", model=str(model_path),
                       classes=labels, samples=len(examples), metrics=meta["metrics"], note=_PRIVACY_NOTE)
        except Exception as e:
            if backend == "fasttext":
                return _err("BACKEND_ERROR", f"fastText 训练失败: {type(e).__name__}: {e}",
                            "检查训练数据格式与输入文本")
            # auto 下回退内置实现
    try:
        hm = HashNgramModel(nbits=nbits)
        hm.fit(examples, epochs=max(5, int(epoch) * 4), lr=lr, seed=seed)
    except (ValueError, TypeError, KeyError, IndexError, ZeroDivisionError, OverflowError) as e:
        return _err("TRAIN_FAILED", f"{type(e).__name__}: {e}", "检查标签至少 2 类、样本是否非空")
    preds = [hm.predict(e["text"])["label"] for e in examples]
    metrics = {"train": classification_metrics([e["label"] for e in examples], preds)}
    model = {"v": SCHEMA_VERSION, "type": "fasttext_builtin", "name": name, "backend": "builtin_hash_ngram",
             "created_at": _now_iso(), "experimental": True, "hash_model": hm.to_dict(),
             "config": {"epoch": epoch, "lr": lr, "nbits": nbits, "seed": seed},
             "classes": hm.clf.classes, "samples": len(examples), "metrics": metrics}
    p = models_dir() / f"{name}.json"
    _write_json(p, model)
    return _ok(task="fasttext", name=name, backend="builtin_hash_ngram", model=str(p),
               classes=hm.clf.classes, samples=len(examples), metrics=metrics,
               warning="未安装 fasttext，已回退内置 hashed n-gram 线性模型（算法等价于词袋+线性分类，不是原生 fastText）",
               note=_PRIVACY_NOTE)


def predict_fasttext(name: str, texts: list[str]) -> dict:
    try:
        name = _safe_name(name)
    except ValueError as e:
        return _err("BAD_NAME", str(e))
    meta_path = models_dir() / f"{name}.fasttext.json"
    if meta_path.is_file():
        meta = _read_json(meta_path)
        bin_path = models_dir() / str(meta.get("artifact") or f"{name}.fasttext.bin")
        if not _fasttext_real_available():
            return _err("BACKEND_MISSING", "模型由 fastText 训练，但当前环境未安装 fasttext",
                        "pip install fasttext-wheel；或重新用 --backend builtin 训练")
        try:
            import fasttext  # type: ignore
            model = fasttext.load_model(str(bin_path))
            preds = []
            for t in texts:
                labs, probs = model.predict(t, k=min(5, len(meta.get("labels") or []) or 5))
                clean = [str(l).replace("__label__", "", 1) for l in labs]
                preds.append({"text": t, "label": clean[0] if clean else None,
                              "confidence": round(float(probs[0]), 6) if len(probs) else 0.0,
                              "scores": [{"label": l, "score": round(float(p), 6)} for l, p in zip(clean, probs)]})
            return _ok(task="fasttext", name=name, backend="fasttext", count=len(preds), predictions=preds)
        except Exception as e:
            return _err("PREDICT_FAILED", f"{type(e).__name__}: {e}")
    doc, err = _load_builtin_model(name, "fasttext_builtin")
    if err:
        return err
    try:
        hm = HashNgramModel.from_dict(doc.get("hash_model") or {})
        preds = []
        for t in texts:
            r = hm.predict(t)
            preds.append({"text": t, "label": r["label"], "confidence": r["confidence"], "scores": r["scores"]})
    except (ValueError, TypeError, KeyError, IndexError, ZeroDivisionError, OverflowError, AttributeError) as e:
        return _err("PREDICT_FAILED", f"{type(e).__name__}: {e}")
    return _ok(task="fasttext", name=name, backend="builtin_hash_ngram", count=len(preds), predictions=preds)


# ---------- 3. text + structured features ----------
def _struct_features(features: dict) -> dict:
    out = {}
    if not isinstance(features, dict):
        return out
    for k, v in list(features.items())[:256]:
        key = str(k)[:64]
        if isinstance(v, bool):
            out[f"n:{key}"] = 1.0 if v else 0.0
        elif isinstance(v, (int, float)) and not isinstance(v, bool):
            try:
                fv = float(v)
                if math.isfinite(fv):
                    # 数值特征做 signed log1p 缩放，避免大金额/大计数把线性 logit 压倒
                    scaled = math.copysign(math.log1p(min(abs(fv), 1e12)), fv)
                    out[f"n:{key}"] = round(scaled, 6)
            except (TypeError, ValueError, OverflowError):
                _log_ignore(__name__, "line 927")
        elif isinstance(v, (list, tuple, set)):
            for item in list(v)[:32]:
                s = str(item)[:80]
                if s:
                    out[f"c:{key}={s}"] = 1.0
        elif v is not None:
            s = str(v)[:80]
            out[f"c:{key}={s}"] = 1.0
    return out


def train_tabular(dataset: str, name: str = "tabular", epochs: int = 40, lr: float = 0.5,
                  l2: float = 1e-4, max_features: int = DEFAULT_MAX_FEATURES,
                  char_ngrams=DEFAULT_CHAR_NGRAMS, use_jieba: bool = False,
                  test_ratio: float = 0.0, seed: int = 42, backend: str = "auto") -> dict:
    try:
        name = _safe_name(name)
        examples = load_tabular_examples(dataset)
    except (OSError, ValueError, TypeError) as e:
        return _err("BAD_INPUT", f"{type(e).__name__}: {e}", "需要 JSONL {text, features:{}, label}")
    backend = (backend or "auto").lower()
    if backend not in ("auto", "builtin", "linear"):
        if backend in ("catboost", "lightgbm") and not _has_mod(backend):
            return _err("BACKEND_MISSING", f"未安装 {backend}",
                        f"pip install {backend}，或使用 --backend auto/builtin（内置文本+特征线性融合）")
        return _err("BACKEND_UNSUPPORTED", f"当前融合后端为内置线性模型；{backend} 适配未在本实验版启用",
                    "使用 --backend builtin/auto")
    train_ex, test_ex = _split_examples(examples, test_ratio, seed)
    vec = TfidfVectorizer(char_ngrams=char_ngrams, use_jieba=use_jieba, max_features=max_features)
    try:
        vec.fit([e["text"] for e in train_ex])
        def featurize(ex):
            tv = vec.transform(ex["text"])
            out = {"t:" + k: v for k, v in tv.items()}
            out.update(_struct_features(ex.get("features") or {}))
            return out
        X = [featurize(e) for e in train_ex]
        y = [e["label"] for e in train_ex]
        clf = SparseLinearClassifier().fit(X, y, epochs=epochs, lr=lr, l2=l2, seed=seed)
    except (ValueError, TypeError, KeyError, IndexError, ZeroDivisionError, OverflowError) as e:
        return _err("TRAIN_FAILED", f"{type(e).__name__}: {e}", "检查标签至少 2 类、样本非空")
    train_metrics = classification_metrics(y, [clf.predict(x)["label"] for x in X])
    holdout = None
    if test_ex:
        te_pred = [clf.predict(featurize(e))["label"] for e in test_ex]
        holdout = classification_metrics([e["label"] for e in test_ex], te_pred)
        holdout["samples"] = len(test_ex)
    model = {
        "v": SCHEMA_VERSION, "type": "tabular_linear", "name": name, "backend": "builtin_linear_fusion",
        "created_at": _now_iso(), "experimental": True,
        "config": {"epochs": epochs, "lr": lr, "l2": l2, "use_jieba": bool(use_jieba), "seed": seed,
                   "catboost_available": _has_mod("catboost"), "lightgbm_available": _has_mod("lightgbm")},
        "vectorizer": vec.to_dict(), "classifier": clf.to_dict(),
        "feature_keys": sorted({k for e in examples for k in _struct_features(e.get("features") or {}).keys()})[:500],
        "metrics": {"train": train_metrics, "holdout": holdout}, "samples": len(train_ex),
    }
    p = models_dir() / f"{name}.json"
    _write_json(p, model)
    return _ok(task="tabular", name=name, model=str(p), backend="builtin_linear_fusion",
               classes=clf.classes, samples=len(train_ex), metrics=model["metrics"],
               feature_keys=model["feature_keys"],
               note="文本 TF-IDF 与结构化/枚举特征拼接后训练线性 softmax；CatBoost/LightGBM 为可选环境能力",
               privacy=_PRIVACY_NOTE)


def predict_tabular(name: str, rows: list[dict]) -> dict:
    doc, err = _load_builtin_model(name, "tabular_linear")
    if err:
        return err
    try:
        vec = TfidfVectorizer.from_dict(doc["vectorizer"])
        clf = SparseLinearClassifier.from_dict(doc["classifier"])
        preds = []
        for row in rows:
            text = str(row.get("text") or "") if isinstance(row, dict) else str(row or "")
            feats = row.get("features") if isinstance(row, dict) and isinstance(row.get("features"), dict) else (
                {k: v for k, v in row.items() if k != "text"} if isinstance(row, dict) else {})
            x = {"t:" + k: v for k, v in vec.transform(text).items()}
            x.update(_struct_features(feats))
            r = clf.predict(x)
            preds.append({"text": text, "features": feats, "label": r["label"],
                          "confidence": r["confidence"], "scores": r["scores"]})
    except (ValueError, TypeError, KeyError, IndexError, ZeroDivisionError, OverflowError, AttributeError) as e:
        return _err("PREDICT_FAILED", f"{type(e).__name__}: {e}")
    return _ok(task="tabular", name=name, backend="builtin_linear_fusion", count=len(preds), predictions=preds)


# ---------- 4. sequence labeling / NER ----------
def _ner_tokenize(text: str) -> list[str]:
    s = str(text or "")
    if any("\u4e00" <= ch <= "\u9fff" for ch in s):
        return list(s)
    return s.split()


def _ner_features(tokens: list[str], i: int, prev_label: str | None) -> list[str]:
    w = tokens[i] if 0 <= i < len(tokens) else ""
    feats = ["bias", "w0=" + w, "prev=" + (prev_label or "<S>")]
    feats.append("w-1=" + (tokens[i - 1] if i > 0 else "<BOS>"))
    feats.append("w+1=" + (tokens[i + 1] if i + 1 < len(tokens) else "<EOS>"))
    feats.append("w-2=" + (tokens[i - 2] if i > 1 else "<BOS>"))
    feats.append("w+2=" + (tokens[i + 2] if i + 2 < len(tokens) else "<EOS>"))
    feats.append("prev+w0=" + (prev_label or "<S>") + "|" + w)
    for n in (2, 3):
        if i + n <= len(tokens):
            feats.append(f"ng{n}=" + "".join(tokens[i:i + n]))
        if i - n + 1 >= 0:
            feats.append(f"ng{n}b=" + "".join(tokens[i - n + 1:i + 1]))
    if w:
        feats.append("pre2=" + w[:2])
        feats.append("suf2=" + w[-2:])
        feats.append("shape=" + ("digit" if w.isdigit() else "alpha" if w.isalpha() else "punct" if not w.isalnum() else "mixed"))
    return feats


def _ner_score(weights: dict, feats: list[str], label: str) -> float:
    s = 0.0
    for f in feats:
        d = weights.get(f)
        if d:
            s += float(d.get(label, 0.0))
    return s


def _ner_viterbi(tokens: list[str], labels: list[str], weights: dict) -> list[str]:
    if not tokens:
        return []
    dp: dict[str, float] = {}
    back: list[dict[str, str | None]] = []
    for lab in labels:
        dp[lab] = _ner_score(weights, _ner_features(tokens, 0, None), lab)
    back.append({lab: None for lab in labels})
    for i in range(1, len(tokens)):
        new_dp: dict[str, float] = {}
        bp: dict[str, str | None] = {}
        for lab in labels:
            best_prev = None
            best_score = -1e18
            for prev in labels:
                sc = dp.get(prev, -1e18) + _ner_score(weights, _ner_features(tokens, i, prev), lab)
                if sc > best_score:
                    best_score = sc
                    best_prev = prev
            new_dp[lab] = best_score
            bp[lab] = best_prev
        dp = new_dp
        back.append(bp)
    last = max(labels, key=lambda l: (dp.get(l, -1e18), l))
    seq = [last]
    cur = last
    for i in range(len(tokens) - 1, 0, -1):
        cur = back[i].get(cur)
        seq.append(cur if cur is not None else labels[0])
    seq.reverse()
    return seq


def _ner_entities(tokens: list[str], tags: list[str]) -> list[dict]:
    ents = []
    i = 0
    while i < len(tokens):
        tag = tags[i] if i < len(tags) else "O"
        if tag.startswith(("B-", "S-")):
            typ = tag[2:]
            j = i + 1
            while j < len(tokens) and tags[j].startswith(("I-", "E-", "S-")) and tags[j][2:] == typ:
                j += 1
            ents.append({"type": typ, "start": i, "end": j, "text": "".join(tokens[i:j]) if tokens and len(tokens[i]) <= 1 else " ".join(tokens[i:j])})
            i = j
        else:
            i += 1
    return ents


def _split_ner_examples(examples: list[dict], test_ratio: float = 0.0, seed: int = 42):
    if not test_ratio or test_ratio <= 0 or len(examples) < 4:
        return examples, []
    n_test = max(1, min(len(examples) - 1, int(round(len(examples) * min(float(test_ratio), 0.9)))))
    idx = list(range(len(examples)))
    random.Random(int(seed)).shuffle(idx)
    test_idx = set(idx[:n_test])
    train = [ex for i, ex in enumerate(examples) if i not in test_idx]
    test = [ex for i, ex in enumerate(examples) if i in test_idx]
    return train, test


def _ner_metrics(examples: list[dict], labels: list[str], weights: dict) -> dict:
    total = 0
    correct = 0
    ent_tp = ent_fp = ent_fn = 0
    for ex in examples:
        toks, gold = ex["tokens"], ex["labels"]
        pred = _ner_viterbi(toks, labels, weights)
        for p, g in zip(pred, gold):
            total += 1
            correct += (p == g)
        gold_ents = {(e["type"], e["start"], e["end"], e["text"]) for e in _ner_entities(toks, gold)}
        pred_ents = {(e["type"], e["start"], e["end"], e["text"]) for e in _ner_entities(toks, pred)}
        ent_tp += len(gold_ents & pred_ents)
        ent_fp += len(pred_ents - gold_ents)
        ent_fn += len(gold_ents - pred_ents)
    prec = ent_tp / (ent_tp + ent_fp) if (ent_tp + ent_fp) else 0.0
    rec = ent_tp / (ent_tp + ent_fn) if (ent_tp + ent_fn) else 0.0
    f1 = 2 * prec * rec / (prec + rec) if (prec + rec) else 0.0
    return {
        "sequences": len(examples), "tokens": total,
        "token_accuracy": round(correct / total, 4) if total else 0.0,
        "entity_precision": round(prec, 4), "entity_recall": round(rec, 4),
        "entity_f1": round(f1, 4),
        "entity_counts": {"tp": ent_tp, "fp": ent_fp, "fn": ent_fn},
    }


def train_ner(dataset: str, name: str = "ner", epochs: int = 12, seed: int = 42,
              backend: str = "auto", test_ratio: float = 0.0) -> dict:
    try:
        name = _safe_name(name)
        examples = load_ner_examples(dataset)
    except (OSError, ValueError, TypeError) as e:
        return _err("BAD_INPUT", f"{type(e).__name__}: {e}", "需要 JSONL {tokens:[], labels:[]}（BIO 标签）")
    backend = (backend or "auto").lower()
    if backend not in ("auto", "builtin"):
        if backend == "crf" and not _has_mod("sklearn_crfsuite"):
            return _err("BACKEND_MISSING", "未安装 sklearn-crfsuite",
                        "pip install sklearn-crfsuite，或使用 --backend auto/builtin（内置结构化感知机序列标注）")
        return _err("BACKEND_UNSUPPORTED", "当前实验版 NER 内置后端为结构化感知机",
                    "使用 --backend builtin/auto；sklearn-crfsuite 仅登记为可选环境能力")
    train_ex, test_ex = _split_ner_examples(examples, test_ratio, seed)
    labels = sorted({lab for ex in train_ex for lab in ex["labels"]} | {"O"})
    weights: dict[str, dict[str, float]] = {}
    def upd(feats, lab, delta):
        for f in feats:
            d = weights.setdefault(f, {})
            nv = d.get(lab, 0.0) + delta
            if abs(nv) < 1e-7:
                d.pop(lab, None)
            else:
                d[lab] = nv
    train_acc = 0.0
    epochs = max(1, min(int(epochs or 12), 100))
    for _ in range(epochs):
        correct = 0
        total = 0
        for ex in train_ex:
            toks, gold = ex["tokens"], ex["labels"]
            pred = _ner_viterbi(toks, labels, weights)
            for p, g in zip(pred, gold):
                total += 1
                correct += (p == g)
            if pred != gold:
                for i, g in enumerate(gold):
                    fg = _ner_features(toks, i, gold[i - 1] if i > 0 else None)
                    fp = _ner_features(toks, i, pred[i - 1] if i > 0 else None)
                    upd(fg, g, 1.0)
                    upd(fp, pred[i], -1.0)
        train_acc = round(correct / total, 4) if total else 0.0
    # 保存前裁剪零权重、取整
    clean_w = {f: {l: round(float(wv), 6) for l, wv in d.items() if abs(float(wv)) > 1e-6}
               for f, d in weights.items()}
    clean_w = {f: d for f, d in clean_w.items() if d}
    metrics = {"train_token_accuracy": train_acc}
    if test_ex:
        metrics["holdout"] = _ner_metrics(test_ex, labels, clean_w)
    model = {"v": SCHEMA_VERSION, "type": "structured_perceptron_ner", "name": name, "backend": "builtin",
             "created_at": _now_iso(), "experimental": True,
             "config": {"epochs": epochs, "seed": seed, "test_ratio": test_ratio}, "labels": labels,
             "weights": clean_w, "samples": len(train_ex), "metrics": metrics}
    p = models_dir() / f"{name}.json"
    _write_json(p, model)
    return _ok(task="ner", name=name, model=str(p), backend="builtin", labels=labels,
               samples=len(examples), metrics=model["metrics"],
               note="内置结构化感知机序列标注（BIO + Viterbi）；适合小规模/本地实体抽取，需标注语料",
               privacy=_PRIVACY_NOTE)


def tag_ner(name: str, texts: list[str]) -> dict:
    doc, err = _load_builtin_model(name, "structured_perceptron_ner")
    if err:
        return err
    labels = [str(x) for x in (doc.get("labels") or ["O"])]
    weights = doc.get("weights") or {}
    out = []
    try:
        for t in texts:
            toks = _ner_tokenize(t)
            tags = _ner_viterbi(toks, labels, weights)
            ents = _ner_entities(toks, tags)
            out.append({"text": t, "tokens": toks, "labels": tags, "entities": ents})
    except (ValueError, TypeError, KeyError, IndexError, ZeroDivisionError, OverflowError, AttributeError) as e:
        return _err("PREDICT_FAILED", f"{type(e).__name__}: {e}")
    return _ok(task="ner", name=name, backend="builtin", count=len(out), results=out)


# ---------- 5. BM25 retrieval ----------
class BM25Index:
    def __init__(self, k1: float = 1.5, b: float = 0.75, char_ngrams=DEFAULT_CHAR_NGRAMS,
                 use_jieba: bool = False):
        self.k1 = float(k1)
        self.b = float(b)
        self.char_ngrams = tuple(_parse_ngrams(char_ngrams))
        self.use_jieba = bool(use_jieba)
        self.docs: list[dict] = []
        self.doc_tfs: list[Counter] = []
        self.doc_lens: list[int] = []
        self.avgdl: float = 0.0
        self.df: Counter = Counter()

    def _tok(self, text):
        return tokenize(text, use_jieba=self.use_jieba, char_ngrams=self.char_ngrams, include_word=True)

    def fit(self, docs: list[dict]):
        self.docs = [{"id": str(d.get("id") or f"doc-{i + 1}"), "text": str(d.get("text") or "")}
                     for i, d in enumerate(docs)]
        self.doc_tfs = []
        self.doc_lens = []
        self.df = Counter()
        for d in self.docs:
            toks = self._tok(d["text"])
            tf = Counter(toks)
            self.doc_tfs.append(tf)
            self.doc_lens.append(len(toks))
            self.df.update(tf.keys())
        self.avgdl = (sum(self.doc_lens) / len(self.doc_lens)) if self.doc_lens else 0.0
        return self

    def search(self, query: str, top_k: int = 5) -> list[dict]:
        q = Counter(self._tok(query))
        if not q or not self.docs:
            return []
        N = len(self.docs)
        avg = self.avgdl or 1.0
        scored = []
        for i, tf in enumerate(self.doc_tfs):
            dl = self.doc_lens[i] or 1
            score = 0.0
            for term, qf in q.items():
                f = tf.get(term, 0)
                if not f:
                    continue
                df = self.df.get(term, 0) or 0.5
                idf = math.log(1.0 + (N - df + 0.5) / (df + 0.5))
                denom = f + self.k1 * (1.0 - self.b + self.b * dl / avg)
                score += qf * idf * (f * (self.k1 + 1.0) / denom)
            if score > 0:
                scored.append((score, i))
        scored.sort(key=lambda x: (-x[0], self.docs[x[1]]["id"]))
        out = []
        for score, i in scored[:max(1, min(int(top_k or 5), 100))]:
            d = self.docs[i]
            txt = d["text"]
            out.append({"id": d["id"], "score": round(score, 6), "text": txt[:400],
                        "text_chars": len(txt), "truncated": len(txt) > 400})
        return out

    def to_dict(self) -> dict:
        return {"v": SCHEMA_VERSION, "type": "bm25", "k1": self.k1, "b": self.b,
                "char_ngrams": list(self.char_ngrams), "use_jieba": self.use_jieba,
                "avgdl": round(self.avgdl, 4), "docs": self.docs,
                "df": dict(self.df), "doc_lens": self.doc_lens,
                "doc_tfs": [{k: v for k, v in tf.items()} for tf in self.doc_tfs]}

    @classmethod
    def from_dict(cls, doc: dict):
        obj = cls(k1=doc.get("k1", 1.5), b=doc.get("b", 0.75),
                  char_ngrams=doc.get("char_ngrams", DEFAULT_CHAR_NGRAMS),
                  use_jieba=bool(doc.get("use_jieba", False)))
        obj.docs = doc.get("docs") or []
        obj.doc_lens = [int(x) for x in (doc.get("doc_lens") or [])]
        obj.doc_tfs = [Counter(d or {}) for d in (doc.get("doc_tfs") or [])]
        obj.df = Counter(doc.get("df") or {})
        obj.avgdl = float(doc.get("avgdl") or 0.0)
        return obj


def index_bm25(dataset: str, name: str = "bm25", k1: float = 1.5, b: float = 0.75,
               char_ngrams=DEFAULT_CHAR_NGRAMS, use_jieba: bool = False) -> dict:
    try:
        name = _safe_name(name)
        docs = load_docs(dataset)
    except (OSError, ValueError, TypeError) as e:
        return _err("BAD_INPUT", f"{type(e).__name__}: {e}", "需要 JSONL {id,text} 或每行一篇纯文本")
    try:
        idx = BM25Index(k1=k1, b=b, char_ngrams=char_ngrams, use_jieba=use_jieba).fit(docs)
    except (ValueError, TypeError, KeyError, IndexError, ZeroDivisionError, OverflowError) as e:
        return _err("INDEX_FAILED", f"{type(e).__name__}: {e}")
    doc = idx.to_dict()
    doc.update({"name": name, "created_at": _now_iso(), "experimental": True})
    p = indexes_dir() / f"{name}.json"
    _write_json(p, doc)
    return _ok(task="bm25", name=name, index=str(p), docs=len(docs),
               vocab=len(idx.df), avgdl=round(idx.avgdl, 2),
               note="BM25 索引保存原始文档文本于本地 data/textml/indexes/；请勿放入未脱敏隐私数据",
               privacy=_PRIVACY_NOTE)


def search_bm25(name: str, query: str, top_k: int = 5) -> dict:
    try:
        name = _safe_name(name)
    except ValueError as e:
        return _err("BAD_NAME", str(e))
    p = indexes_dir() / f"{name}.json"
    if not p.is_file():
        return _err("INDEX_NOT_FOUND", f"找不到 BM25 索引: {name}", "先运行 bk textml bm25 index --data FILE --name NAME")
    doc = _read_json(p)
    if doc.get("type") != "bm25":
        return _err("INDEX_INVALID", f"索引类型不是 bm25: {p}")
    try:
        idx = BM25Index.from_dict(doc)
        results = idx.search(query, top_k=top_k)
    except (ValueError, TypeError, KeyError, IndexError, ZeroDivisionError, OverflowError, AttributeError) as e:
        return _err("SEARCH_FAILED", f"{type(e).__name__}: {e}")
    return _ok(task="bm25", name=name, query=query, top_k=top_k, count=len(results), results=results)


# ---------- status / list / clear ----------
def list_models() -> dict:
    items = []
    for d, kind in ((models_dir(), "model"), (indexes_dir(), "index")):
        if not d.is_dir():
            continue
        for p in sorted(d.glob("*.json")):
            doc = _read_json(p)
            if not doc:
                continue
            items.append({"name": doc.get("name") or p.stem, "kind": kind, "type": doc.get("type"),
                          "backend": doc.get("backend"), "path": str(p),
                          "bytes": p.stat().st_size, "created_at": doc.get("created_at"),
                          "samples": doc.get("samples"), "docs": doc.get("docs") if kind == "index" and isinstance(doc.get("docs"), int) else None})
    return _ok(task="list", count=len(items), items=items, dir=str(textml_dir()))


def status() -> dict:
    return _ok(task="status", dir=str(textml_dir()), models_dir=str(models_dir()),
               indexes_dir=str(indexes_dir()), backends=backends_status(), features=FEATURES,
               local_only=True, auto_upload=False, counts={
                   "models": len(list(models_dir().glob("*.json"))) if models_dir().is_dir() else 0,
                   "indexes": len(list(indexes_dir().glob("*.json"))) if indexes_dir().is_dir() else 0,
               },
               disclaimer={"zh": DISCLAIMER_ZH, "en": DISCLAIMER_EN})


def clear(yes: bool = False) -> dict:
    if not yes:
        return _err("CONFIRM_REQUIRED", "清理 TextML 模型与索引需要 --yes",
                    "bk textml clear --yes；或 bk data clean --what textml --yes")
    root = textml_dir()
    removed = 0
    bytes_removed = 0
    if root.is_dir():
        for p in root.rglob("*"):
            if p.is_file():
                try:
                    removed += 1
                    bytes_removed += p.stat().st_size
                except OSError:
                    _log_ignore(__name__, "line 1383")
        shutil.rmtree(root, ignore_errors=True)
    return _ok(task="clear", removed_files=removed, removed_bytes=bytes_removed, dir=str(root))


def predict_task(task: str, name: str, texts: list[str], rows: list[dict] | None = None) -> dict:
    t = (task or "").lower()
    if t in ("tfidf", "tfidf_linear"):
        return predict_tfidf(name, texts)
    if t == "fasttext":
        return predict_fasttext(name, texts)
    if t in ("tabular", "table"):
        if rows is None:
            rows = [{"text": x, "features": {}} for x in texts]
        return predict_tabular(name, rows)
    if t == "ner":
        return tag_ner(name, texts)
    if t in ("vw", "vowpalwabbit"):
        return predict_vw(name, texts)
    return _err("BAD_TASK", f"未知预测 task: {task}", "可选 tfidf / fasttext / tabular / ner / vw")


def train_task(task: str, dataset: str, name: str, **kw) -> dict:
    t = (task or "").lower()
    if t in ("tfidf", "tfidf_linear"):
        return train_tfidf(dataset, name=name, **kw)
    if t == "fasttext":
        return train_fasttext(dataset, name=name, **kw)
    if t in ("tabular", "table"):
        return train_tabular(dataset, name=name, **kw)
    if t == "ner":
        keys = {k: kw[k] for k in ("epochs", "seed", "backend", "test_ratio") if k in kw}
        return train_ner(dataset, name=name, **keys)
    if t in ("vw", "vowpalwabbit"):
        return train_vw(dataset, name=name, **kw)
    return _err("BAD_TASK", f"未知训练 task: {task}", "可选 tfidf / fasttext / tabular / ner / vw")
from .textml_ext import train_vw, predict_vw, update_vw, evaluate_task, mcp_eval_update  # noqa: E402,F401
