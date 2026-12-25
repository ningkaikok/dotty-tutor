# ADR-004：单维护者异步架构——用 PostgreSQL 租约队列与系统性熔断替代独立消息中间件

- 状态：已接受
- 日期：2026-10-15
- 范围：后台长任务调度、多进程并发 Worker、SSE 进度推送与批处理容错

## 摘要

整本 PDF 合并、OCR、逐页课件生成和教学视频渲染动辄耗时数分钟，不能阻塞 HTTP 请求。但引入 Redis + Celery/RQ 会立刻把本地开发、Docker 编排和故障排查的运维面翻倍。我们选择**直接用现有 PostgreSQL 实现持久化 Job Store（`persistence/job_store.py`）与独立 Worker（`application/job_worker.py`）**，通过行级原子认领、租约心跳续期、任务配置快照、SSE 流式进度以及针对上游 401/429/超时的系统性熔断，在不新增任何外部中间件的前提下覆盖单机到中小规模并发需求。

## 要解决的问题

AI 内容生产类任务有四个和常规 Web 后台任务不同的特点：

1. **耗时长且花钱**：一次整本教材或整卷处理会触发几十次模型/OCR 调用，进程崩溃后如果无脑重跑已完成批次，会白白烧掉大量费用。
2. **上游故障容易雪崩**：API Key 过期、触发 429 限流或上游大面积超时时，逐题重试只会把剩余几十道题全部磨到失败。
3. **运行时配置会漂移**：用户在任务排队期间在 UI 切换了模型，正在等待执行的任务不应莫名其妙换用新模型。
4. **单维护者复杂度预算有限**：这个仓库面向一名维护者快速启动和演示，每多一个常驻容器（Broker、Result Backend、Scheduler）都会抬高部署和测试门槛。

## 决策

### 1. 用 PostgreSQL 承载队列、租约与幂等状态

`apps/api/persistence/job_store.py` 与 `apps/api/application/job_worker.py` 直接复用现有 PostgreSQL 实例：

- **原子领取与租约续期**：Worker 启动后先回收过期租约（`recover_expired_leases`），再原子领取下一条 `queued` 任务（默认租约 `lease_seconds = 60.0`），并在独立心跳线程里每 `lease_seconds / 3` 续租一次；一旦租约丢失或被取消，立即停止提交结果，避免“僵尸 Worker 覆盖新结果”。
- **幂等键与断点续做**：上传完成、批次处理和整本续做都带幂等键；整卷与整本任务按 `sourceQuestionKey` 或页段检查点落盘，重试时跳过已成功批次。
- **并发与实时体验**：Worker 通过 `--concurrency` / `DOTTY_WORKER_CONCURRENCY` 支持并发消费，前端通过 `GET /api/jobs/{job_id}/events` 订阅 SSE 进度并保留轮询回退。

### 2. 入队冻结 `RunSnapshot`，执行期通过 `ContextVar` 绑定

`apps/api/infrastructure/runtime/job_snapshot.py` 在任务入队时快照非密钥配置（`generation` / `review` 的 provider 与 model、OCR provider、Prompt/Schema 哈希），Worker 执行时在任务局部上下文应用该快照，API 密钥仍从受控环境变量实时读取、绝不落库。这样既保证任务可复现，也不存在密钥泄露进任务表的问题。

### 3. 区分“系统性上游故障”与“单题业务失败”

在 `apps/api/application/services/textbook_processing.py` 的整卷循环里，我们加了一个领域级熔断器：

- 只统计三类系统性故障信号：**认证/配额失效、429 限流、上游超时**（状态码集合复用 `job_worker.py` 的 `RETRYABLE_HTTP_STATUS_CODES`；文案兜底只匹配明确的 HTTP 措辞如 `HTTP 429`、`status_code=401`，避免把“第 401 题”误判为认证失败）。
- 连续命中阈值（默认 3 次，可通过 `DOTTY_SYSTEMIC_FAILURE_HALT_THRESHOLD` 调整）后立即置位 `summary.haltedEarly` 并停止后续批次，保留已成功批次结果，等待运维修复凭证或额度后恢复。
- 单题 OCR 解析失败或质量门禁不通过不计入熔断，照常隔离为 `quarantinedQuestions`，不影响同卷其余正常题目。

## 比较过的方案

| 方案 | 优点 | 为什么不选 |
| --- | --- | --- |
| Celery + Redis | 生态成熟、吞吐上限高 | 新增 Redis 运维与双份状态同步；业务数据本就在 PG，跨存储事务难以保证幂等 |
| FastAPI `BackgroundTasks` 进程内跑 | 零额外进程 | 进程重启即丢任务，无法续租、取消或限制跨请求并发 |
| 通用分布式熔断器（跨实例共享状态） | 适合多机集群 | 当前为单机模块化单体，引入共享熔断状态超出复杂度预算 |

## 代价、风险与当前边界

- **吞吐上限受限于数据库轮询**：PostgreSQL 队列表在几十并发以内表现极稳，但如果未来扩展到每秒上千任务的高吞吐多租户 SaaS，应迁移到专用队列或引入 `LISTEN/NOTIFY` + 分区表。
- **不提供跨节点分布式限流**：当前的 `public_protection.py` 请求/模型并发保护属于进程内控制，多副本横向扩展 API 时需要把限流外移到网关或 Redis。
- **租约心跳依赖进程存活**：Worker 所在线程若因底层 C 扩展彻底卡死而非异常退出，需等 `lease_seconds` 过期后才会被其他 Worker 接管。
