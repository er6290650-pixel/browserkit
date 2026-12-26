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

## 后续（P1/P2，尚未实现）

- 全局 `MAX_SESSIONS` / 打开并发信号量、按内存压力的空闲会话 LRU 淘汰；
- pipeline worker 按可用内存/CPU 动态裁剪，同 profile 并发返回 `PROFILE_BUSY`；
- soak 压测（8 worker × 200 jobs、500 次 open/close、超时取消注入），验收子进程归零、RSS 回落、无文件/端口/session 泄漏。

## 验证

- 单测：`tests/unit/test_memory_p0.py`（9 项，覆盖轨迹上限/消费、pipeline 截断与恢复、health 指标、close 超时/强杀、进程树工具）。
- 全量：`python -m pytest tests/unit -q` → 274 passed（本机 Windows，2026-12-27）。
