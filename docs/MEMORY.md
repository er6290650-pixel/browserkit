# 内存与多开资源管理

目标：浏览器永远不会因为缓存、响应体或关闭卡死而把 daemon 拖进无界增长；多开时资源有观测、可定位、可回收。

## 已实现（P0）

1. **成功轨迹缓存有界并消费后删除**
   - 位置：`browserkit/route.py`（`record_trace` / `prune_traces` / `drop_trace` / `trace_stats`）、`browserkit/daemon.py`（`handle_route` / `_gc_loop`）
   - 常量：`TRACE_BUFFER_MAX=40`、`TRACE_TTL_SECONDS=600`、`TRACE_MAX_BYTES=256KB`、`TRACE_TOTAL_BYTES=8MB`
   - 单条超限直接拒收；过期/超总字节按最旧优先淘汰；蒸馏不是 dry-run 时无论成功失败都会移除该轨迹；daemon 空闲 GC 循环也会定期清理过期轨迹。

2. **pipeline 结果体量上限 + 完整结果落盘**
   - 位置：`browserkit/pipeline.py`（`compact_results`）、`browserkit/result_store.py`
   - 默认阈值：单 job 结果 >64KB 触发落盘，总结果 >512KB 触发压缩/轻量摘要（可用 `JOB_RESULT_BYTES_LIMIT` / `TOTAL_RESULTS_BYTES_LIMIT` 调整）
   - 大 job 的完整 JSON 写入 `data/results/res-*.json`，响应中对应 job 返回 `result_id`、`result_truncated`、`steps_omitted`；顶层 `result_id` 指向整份 pipeline 结果。小结果不产生额外文件。
   - 读取：`bk result get <result_id>`（MCP/batch 对应 `result_get`），分页恢复完整内容。

3. **`GET /health` 资源指标**
   - `resources` 字段（无需鉴权即可看到数值，不泄露会话名）：
     - `rss_mb`：daemon 进程常驻内存
     - `gc_objects`：Python GC 跟踪对象数
     - `sessions` / `pipeline_worker_sessions`：当前会话数与 pipeline worker 会话数
     - `open_in_progress` / `pipeline_runs_active`：进行中的 open / pipeline 请求数
     - `route_traces`：`count` / `expired` / `bytes` / `max_count` / `ttl_seconds` / `max_trace_bytes` / `max_total_bytes`
     - `results`：本机结果目录 `count` / `bytes` / `max_files` / `max_result_bytes`
   - 鉴权后仍保留原 `sessions` 列表。

4. **浏览器关闭超时与进程树强杀兜底**
   - 位置：`browserkit/session.py`（`close` 带超时与 `_release_refs`）、`browserkit/proctree.py`、`browserkit/daemon.py`（`_close_session_safe`）
   - 环境变量：`BK_CLOSE_TIMEOUT`（默认 8 秒）
   - daemon 在 open 前记录后代 PID 快照，open 成功后把新增后代登记为当前会话 `_child_pids`；open 失败会清理本次新增的残留后代。
   - 关闭超时/异常/正常关闭后都会检查并强杀仍存活的已登记后代（Windows `taskkill /F /T`，Linux `SIGKILL`），warning 写入 close 响应；关闭后释放页面/ref/net/媒体缓存等引用。
   - 局限：只回收 open 期间登记为当前 daemon 后代的进程；外部手动启动的浏览器或被系统重新挂到其他父进程的孤儿进程不在覆盖范围。

## 已实现（P1：全局准入、内存压力与动态 worker）

1. **全局会话上限 + 内存压力准入**
   - 新开浏览器（不复用已有会话）前执行 `_admission_check(profile)`：
     - 已打开会话数达到 `BK_MAX_SESSIONS`（默认 16，0=不限）→ 返回 `SESSION_LIMIT`，不会启动浏览器；复用已打开会话不受限。
     - 系统内存使用率 `used_pct >= BK_MEM_WARN_PCT`（默认 70）→ 允许打开，但回执带 `memory_warning`；`/health` 的 `resources.memory.level` 标记 `warn`。
     - `used_pct >= BK_MEM_REJECT_PCT`（默认 85）→ 返回 `MEMORY_PRESSURE`（`retryable=true`、附带 `memory` 与阈值）；若同时达到淘汰阈值则先淘汰再复查。
     - `used_pct >= BK_MEM_EVICT_PCT`（默认 90）→ 按 `last_used` 最旧优先淘汰最多 `BK_EVICT_MAX_PER_OPEN`（默认 3）个**空闲**会话（跳过正持有动作锁的会话），关闭原因记为 `memory_pressure`，然后复查内存；仍超拒绝阈值则返回 `MEMORY_PRESSURE`。
   - 内存采集：Windows `GlobalMemoryStatusEx`，Linux `/proc/meminfo`（`MemAvailable` 优先）；采集失败时 `used_pct=null`，跳过内存准入但保留会话上限与其它保护。
   - 并发边界：浏览器引擎的启动仍由 daemon 的 `CTRL_LOCK` 串行化，未并行 launch 多个引擎；这样 open 前后的后代 PID 差集才能准确归属到各自会话（避免并发 open 互相把对方浏览器登记为自己的子进程）。`MAX_SESSIONS` 限制的是已打开/占用的会话总数，不改变串行启动语义。

2. **同 profile 并发动作快速失败（`PROFILE_BUSY`）**
   - `_handle_action_inner` 与 `_handle_v1_inner` 改用非阻塞会话守卫：同一 profile 已有动作持有 `s.lock` 时立即返回：
     - `/action`：`{"ok": false, "code": "PROFILE_BUSY", "retryable": true, ...}`
     - `/v1/*`：`status: "busy"`, `code: "PROFILE_BUSY"`
   - 不同 profile 的动作互不影响；`close` 仍走原有锁等待流程。

3. **pipeline worker 按 CPU/内存动态裁剪**
   - 入口：`handle_pipeline` 调 `_worker_budget(norm)`，按 `min(校验后 workers, 任务数, MAX_WORKERS, CPU 逻辑核, 可用内存槽位)` 得到实际 worker 数，至少 1。
   - 单 worker 经验预算：Chromium 350MB（`BK_WORKER_CHROMIUM_MB`）、Camoufox 550MB（`BK_WORKER_CAMOUFOX_MB`）；系统预留 `BK_MEM_RESERVE_MB`（默认 1024MB）；`memory_slots = max(1, floor((available_mb - reserve_mb) / per_worker_mb))`。
   - 响应新增 `workers_budget`（requested/validated_workers/effective/trimmed/per_worker_mb/reserve_mb/available_mb/system_used_pct/cpu_count/cpu_slots/memory_slots/jobs）、`workers_trimmed`；dry-run 也返回估算 `workers_budget` 但不实际裁剪。

4. **关闭后短等待再确认进程树**
   - 正常 `close()` 返回后，若登记的后代 PID 仍存活，先最多等待 `BK_CLOSE_GRACE`（默认 0.5s，轮询 50ms）让进程自然退出，再执行已有的进程树强杀兜底；超时路径不等待，立即强杀。

5. **`/health` 扩展**
   - `resources.max_sessions`、`resources.memory`（total_mb/available_mb/used_pct/source/level/阈值）、`resources.limits`（会话/内存阈值、worker 预算、close grace）随 P1 一并输出。

### P1 环境变量速查

| 变量 | 默认 | 说明 |
|---|---|---|
| `BK_MAX_SESSIONS` | `16` | 全局已打开会话上限，`0` 不限制 |
| `BK_MEM_WARN_PCT` | `70` | 内存告警阈值（%），`0` 关闭 |
| `BK_MEM_REJECT_PCT` | `85` | 内存拒绝新开会话阈值（%），`0` 关闭 |
| `BK_MEM_EVICT_PCT` | `90` | 内存压力 LRU 淘汰阈值（%） |
| `BK_EVICT_MAX_PER_OPEN` | `3` | 单次准入最多淘汰的空闲会话数 |
| `BK_MEM_RESERVE_MB` | `1024` | worker 预算时为系统保留的可用内存（MB） |
| `BK_WORKER_CHROMIUM_MB` | `350` | Chromium worker 的经验内存开销（MB） |
| `BK_WORKER_CAMOUFOX_MB` | `550` | Camoufox worker 的经验内存开销（MB） |
| `BK_CLOSE_GRACE` | `0.5` | 正常 close 后等待子进程退出的宽限秒数 |

## 后续（P2，尚未实现）

- soak 压测（8 worker × 200 jobs、500 次 open/close、超时取消注入），验收子进程归零、RSS 回落、无文件/端口/session 泄漏；
- 外部手动启动浏览器 / 被系统重新挂到其他父进程的孤儿进程识别与回收；
- 阈值热更新（目前均为启动期环境变量，修改后需重启 daemon）。

## 验证

- 单测：`tests/unit/test_memory_p0.py`（9 项）、`tests/unit/test_memory_p1.py`（13 项：内存采集、health 字段、会话上限、内存拒绝/警告、LRU 淘汰跳过锁与会话、worker 预算裁剪、pipeline 接入、`PROFILE_BUSY`、close grace）。
- 全量：`python -m pytest tests/unit -q` → 287 passed（本机 Windows，2026-12-27）。
- 真机冒烟（Windows，便携 venv Chromium，临时 daemon 端口 8799，`BK_MAX_SESSIONS=2`）：`/health` 返回 `memory`（73.6% warn）与 `limits`；open 回执带 `memory_warning`；并发 action 返回 `PROFILE_BUSY`（34ms）；第三个会话返回 `SESSION_LIMIT`（0.1s，未启动浏览器）；pipeline dry-run 返回 `workers_budget`；两个会话 force close 无 warning，关闭后 sessions=0、`open_in_progress=0`，未发现残留浏览器进程。
