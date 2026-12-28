# TextML — 实验性传统机器学习文本工具链（v1.29）

> **实验性功能（experimental）/ 暂不完善**：TextML 用本地 CPU 跑传统机器学习文本能力，不调用外部 LLM、不联网、不上传。所有回执统一带 `experimental: true`、`stability: "experimental"`；参数、模型格式与行为可能调整。传统 ML 需要标注数据，语义泛化通常弱于深度模型/LLM，适合**高频、可标注、低延迟、省 token**的本地分类/标注/检索预处理。

## 1. 六项能力

| 能力 | CLI | MCP (`browser_textml`) | 内置零依赖实现 | 可选第三方后端（未装时） |
|---|---|---|---|---|
| ① TF-IDF + 线性分类 | `bk textml tfidf` | `task=tfidf` | 词 + 字符 n-gram TF-IDF → 稀疏 softmax 逻辑回归（SGD + L2） | `jieba`（中文分词；缺失自动回退单字+字符 n-gram）；`sklearn` 仅状态登记/`--backend sklearn` 返回 `BACKEND_MISSING` 提示 |
| ② fastText 监督分类 | `bk textml fasttext` | `task=fasttext` | hashed n-gram + 稀疏线性分类（确定性 blake2b 哈希，可离线复现） | `fasttext`（`--backend auto` 自动使用；显式 `--backend fasttext` 缺失报 `BACKEND_MISSING`） |
| ③ 文本 + 结构化特征融合 | `bk textml tabular` | `task=tabular` | 文本 TF-IDF 与数值/类别特征拼接后线性 softmax；数值做 signed `log1p` 缩放 | `catboost` / `lightgbm` 仅状态登记/显式请求缺失返回 `BACKEND_MISSING`；当前融合后端为内置线性模型 |
| ④ 序列标注 / NER | `bk textml ner` | `task=ner` / `action=ner_tag` | 结构化感知机（当前/前后 token、前后缀、字符组合、上一标签转移）+ Viterbi 解码（BIO 标签） | `sklearn-crfsuite` 仅状态登记/显式 `--backend crf` 缺失报 `BACKEND_MISSING`；当前内置后端为结构化感知机 |
| ⑤ BM25 检索 | `bk textml bm25 index/search` | `action=bm25_index/bm25_search` | 纯 Python BM25Okapi（`k1=1.5, b=0.75`），词 + 字符 n-gram | — |
| ⑥ Vowpal Wabbit 在线学习 | `bk textml vw` | `task=vw` | hashing-trick 稀疏线性分类（在线 SGD 风格） | `vowpalwabbit`（`--backend auto` 自动使用；显式 `--backend vw` 缺失报 `BACKEND_MISSING`） |

> 第三方后端均为**可选加速/兼容层**：没有安装任何第三方包时，六项能力仍可完全离线运行并通过测试。`bk textml status` 的 `backends` 字段会显示当前环境检测结果。

## 2. 快速上手（全部本地）

```powershell
# 0) 查看状态与可选后端
bk textml status

# 1) TF-IDF + 线性分类（JSONL {text,label} 或 TSV label\ttext）
bk textml tfidf train --data cls.jsonl --name tf_demo --epochs 30 --test-ratio 0.2
bk textml tfidf predict --name tf_demo --text "支付订单失败"
bk textml tfidf predict --name tf_demo --file preds.jsonl

# 2) fastText 适配器（缺失 fasttext 时回退内置 hashed n-gram）
bk textml fasttext train --data cls.jsonl --name ft_demo
bk textml fasttext predict --name ft_demo --text "购物车结算"

# 3) 文本 + 结构化特征融合（JSONL {text, features:{...}, label}）
bk textml tabular train --data tab.jsonl --name tab_demo
bk textml tabular predict --name tab_demo --text "支付订单" --features '{"amount":99,"channel":"web"}'

# 4) NER 序列标注（JSONL {tokens:[...], labels:[...]}，BIO 标签）
bk textml ner train --data ner.jsonl --name ner_demo
bk textml ner tag --name ner_demo --text "支付失败"

# 5) BM25 检索（JSONL {id,text} 或纯文本每行一篇）
bk textml bm25 index --data docs.jsonl --name bm_demo
bk textml bm25 search --name bm_demo --query "支付结算" --top-k 5

# 6) VW 在线学习（缺失 vowpalwabbit 时回退内置 hashing-trick 线性模型）
bk textml vw train --data cls.jsonl --name vw_demo
bk textml vw predict --name vw_demo --text "404错误"

# 管理
bk textml list
bk textml clear --yes          # 清理 data/textml 下模型与索引
bk data clean --what textml --dry-run
```

统一约定：模型/索引名仅允许字母、数字、`.`、`_`、`-`（1–64 字符）；`--backend auto` 默认优先可选真实后端、缺失自动回退；显式 `--backend fasttext|vw|sklearn|crf|catboost|lightgbm` 缺失时返回 `code=BACKEND_MISSING`，不静默伪装。

## 3. 训练数据格式

| 任务 | 格式 |
|---|---|
| 分类（tfidf / fasttext / vw） | JSONL：`{"text":"...","label":"..."}`；也可 TSV：`label\ttext`，或 fastText 风格 `__label__label text...`；或 `[{"text":...,"label":...}]` JSON 数组 |
| tabular | JSONL：`{"text":"...","features":{"amount":100,"channel":"web"},"label":"..."}`；`features` 支持数值/布尔/字符串/字符串数组；缺省时把除 `text/label/id` 外的顶层字段视作特征 |
| NER | JSONL：`{"tokens":["登","录","失","败"],"labels":["B-action","I-action","I-action","O"]}`；`tokens` 与 `labels` 等长非空；标签需无空白、≤64 字符 |
| BM25 | JSONL：`{"id":"d1","text":"..."}`；或纯文本每行一篇（自动 id=`doc-1`…） |
| 预测输入 | `--text` 可重复（`-` 读 stdin）或 `--file`：JSONL 每行 `{text, features?}` 或纯文本每行一条 |

## 4. 模型、指标与回执

- 训练回执包含：`ok`、`experimental:true`、`stability:"experimental"`、`task`、`name`、`backend`、`model` 本地路径、`classes`/`labels`、`samples`、`metrics`（训练集 accuracy/macro-F1；`--test-ratio > 0` 且样本足够时附 `holdout`），以及缺失可选后端时的 `warning`。
- TF-IDF 配置：词 token + 字符 n-gram（默认 2–3），`--min-df`、`--max-features`（默认 20000）、`--no-word`（只用字符 n-gram）、`--jieba`；文档截断上限 50,000 字符，分词上限 60,000 token。
- 持久化：模型保存在 `data/textml/models/<name>.json`（或可选 fastText/VW 的 `.bin`/`.vw` + 元数据）；BM25 索引在 `data/textml/indexes/<name>.json`。可用 `BK_TEXTML_DIR` 改根目录。
- 预测回执：`predictions[]`（`text`、`label`、`confidence`（softmax 概率）、`scores` 前 5）、NER 的 `results[]`（`tokens`、`labels`、`entities[{type,start,end,text}]`）、BM25 的 `results[]`（`id`、`score`、`text` 前 400 字符、`text_chars`、`truncated`）。


## 4.1 评估、在线更新与 holdout（实验性）

- 分类训练（tfidf/fasttext/vw/tabular）的 `metrics` 新增 `macro_precision / macro_recall / confusion`（`confusion` 为真实标签→预测标签计数），原 accuracy/macro-F1 保留。
- `bk textml eval --task <tfidf|fasttext|vw|tabular|ner> --name <model> --data <jsonl>` / MCP `browser_textml action=eval`：用带标签数据集重新评估模型；分类任务额外返回最多 20 条 `error_examples`，NER 返回 token accuracy 与实体级 precision/recall/F1（tp/fp/fn/sequences/tokens）。
- `bk textml vw update --name <model> --data <jsonl> [--epochs 1] [--lr 0.1] [--l2 1e-4] [--seed 42]` / MCP `browser_textml action=vw_update`：只支持内置 `vw_builtin`（外部 VW 模型返回 `BACKEND_UNSUPPORTED`），在已有权重与类别上继续 SGD，不重置；未知标签返回 `UPDATE_FAILED`；`metrics.last_update` 记录 before/after 与累计样本数。
- NER 训练支持 `--test-ratio`（MCP `train` 参数白名单同步）：按比例切 holdout，`metrics.holdout` 给出 `token_accuracy / entity_precision / entity_recall / entity_f1 / tp / fp / fn / sequences / tokens`；`samples` 为训练集数量，`config.test_ratio` 记录切分比例。

## 5. MCP：`browser_textml`

| action | 必填/常用参数 | 说明 |
|---|---|---|
| `status`（默认） | — | 返回能力、目录、可选后端检测、隐私声明 |
| `list` | — | 列出本地模型与索引 |
| `clear` | `yes=true` | 清理 `data/textml`（缺 `yes` 返回 `CONFIRM_REQUIRED`） |
| `train` | `task`, `dataset`, `name`；`epochs`/`lr`/`l2`/`seed`/`backend`/`char_ngrams`/`jieba`/`test_ratio`/`max_features` 等 | 训练 tfidf/fasttext/tabular/ner/vw |
| `predict` | `task`, `name`, `texts` 或 `text`；tabular 可传 `rows` 或 `features` | 预测；`task=ner` 等价标注 |
| `eval` | `task`, `name`, `dataset` | 用指定标注集重新评估已训练模型（分类返回 accuracy/macro-P/R/F1/混淆矩阵与最多 20 条错例；NER 返回 token accuracy 与实体 P/R/F1） |
| `vw_update` | `name`, `dataset`；`epochs`/`lr`/`l2`/`seed` | 对内置 `vw_builtin` 模型做增量在线更新（不重置已有权重），返回 before/after 指标与累计样本数 |
| `ner_tag` | `name`, `texts` | NER 标注（自动 `task=ner`） |
| `bm25_index` | `dataset`, `name`；`k1`/`b`/`char_ngrams`/`jieba` | 构建本地 BM25 索引 |
| `bm25_search` | `name`, `query`；`top_k`（默认 5） | 检索 |

MCP 工具数从 64 增至 65（`BK_MCP_TOOLS=core` 外的 full 集合）；`browser_textml` 不暴露任意代码执行，不调用 LLM，不联网。

## 6. 与 Geodesic 主链路的关系

- **定位**：传统 ML 是本地 CPU 预处理/低成本分类层，**不替代**浏览器最短路径主链路，也不把 LLM 清洗塞进主链路。
- 适合：网页文本粗分类（登录墙/错误页/商品页/文档页/表单类型）、页面字段/实体预标注（NER）、页面段落与本地知识库 BM25 召回、带数值/枚举特征的页面分类、在线流式轻量模型对比。
- 不适合：需要强语义理解、少样本零样本泛化、复杂推理的任务；这类仍由外部 LLM 处理，传统 ML 只负责把明显案例在本地低成本筛掉。

## 7. 隐私与清理边界

- 所有训练、推理、索引构建**只在本机 CPU 执行，不发起网络请求、不自动上传**；`status` 回执明确 `local_only: true`、`auto_upload: false`。
- 模型文件会保存 TF-IDF 词表与线性权重；fastText/VW 适配器模型可能包含哈希特征/子词信息；**BM25 索引按设计保存训练文档原文**（用于返回检索片段）。这些都属于本地数据，可能包含训练语料内容。
- 训练语料需自行脱敏并确保授权；不要把 API Key、Cookie、账号口令、未脱敏个人隐私放进训练文件。
- 清理方式：`bk textml clear --yes` 或 `bk data clean --what textml --yes`（后者遵守 `data/` 清理策略与 `--older-than` 天数）。`bk data status` 的 `textml` 类别会统计其文件数与体积。
- `data_clean` 只统计/清理 `data/textml`；若通过 `BK_TEXTML_DIR` 把模型放到其它目录，请直接清理该目录或使用 `bk textml clear --yes`（它按当前 `BK_TEXTML_DIR` 清理）。

## 8. 行业参考与选型依据

- fastText（Joulin et al., EACL 2017）：线性 n-gram 分类器训练/推理极快，准确率常与更重模型相当；上游仓库已归档但包仍可用（MIT）。<https://aclanthology.org/E17-2068.pdf> · <https://pypi.org/project/fasttext/>
- 线性分类器强基线：ACL 2023 论文显示线性 SVM/逻辑回归在不少文本分类数据集上仍具竞争力，训练比 BERT 快数百倍、模型小得多。<https://aclanthology.org/2023.acl-short.160.pdf>（论文 PDF 路径以 ACL Anthology 页面为准）
- TF-IDF/BoW 仍为强 baseline（部分单标签任务可优于预训练向量方案）：<https://www.computer.org/csdl/journal/tk/5555/01/11701407/2k1gumK8bHa>
- Vowpal Wabbit：基于 hashing trick 的在线学习/流式学习代表实现。<https://mlcourse.ai/book/topic08/topic08_sgd_hashing_vowpal_wabbit.html> · <https://arxiv.org/pdf/1312.05021>
- CatBoost 文本特征融合：<https://catboost.ai/docs/en/concepts/algorithm-main-stages_text-to-numeric>；LightGBM：<https://github.com/microsoft/LightGBM>；XGBoost：<https://pypi.org/project/xgboost/>；scikit-learn 文本分类示例：<https://scikit-learn.org/stable/auto_examples/text/plot_document_classification_20newsgroups.html>
- 说明：上述为选型依据与上游资料；TextML 内置后端是为零依赖/离线可复现设计的轻量实现，不等同于上述库的完整功能或性能承诺。

## 9. 免责声明（中英）

**中文**：TextML 为实验性功能（experimental），参数、模型格式与行为可能调整。全部训练/推理在本地 CPU 完成，不调用外部模型与网络；传统 ML 需要标注数据，语义泛化能力弱于深度模型/LLM，训练指标不构成业务效果保证。模型与 BM25 索引可能包含训练数据词表或原文，默认只保存在本机 `data/textml/`，不会自动上传；请自行确保训练数据已授权并脱敏，并在不需要时通过 `bk textml clear --yes` 或 `bk data clean --what textml --yes` 清理。本功能不用于绕过任何访问控制、验证码或风控，不提供法律/安全/医疗等专业结论。

**English**: TextML is an experimental local classical-ML text toolkit. Training and inference run locally on CPU with no external model or network calls. Classical models require labeled data and have weaker semantic generalization than deep models/LLMs; training metrics are not a guarantee of production performance. Models and BM25 indexes may contain training vocabulary or raw text and stay under local `data/textml/` unless you clear them; they are never uploaded automatically. Ensure your training data is authorized and sanitized, and remove local artifacts with `bk textml clear --yes` or `bk data clean --what textml --yes` when no longer needed. This feature is not intended to bypass access controls, CAPTCHAs or risk controls, and does not provide legal, security or medical advice.