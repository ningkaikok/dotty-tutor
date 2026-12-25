# 文档索引

先通过 [README](../README.md) 了解项目定位、核心工程设计与 3 分钟体验路径，再按角色或任务选择下方入口。

文档分为**架构决策记录（ADR）**与**常青参考文档**两层。历史阶段计划与临时验收记录已在精简后移除（可从 Git 历史追溯）。

## 架构决策记录（ADR）

如果你想在 10 分钟内看懂这个项目为什么这样约束 LLM、如何随模型能力演进做架构减法，直接读这 5 篇：

| ADR | 主题 | 核心问题 |
| --- | --- | --- |
| [ADR-001](adr/001-knowledge-point-identity-and-mastery-v2.md) | 知识点实体身份与 mastery-v2 派生模型 | 为什么抛弃累加 EMA，改由不可变作答证据派生掌握度 |
| [ADR-002](adr/002-deterministic-tutor-guardrails.md) | 确定性护栏：状态机与受限 SymPy AST | 为什么语言模型不能裁决对错，也不能直接标记掌握 |
| [ADR-003](adr/003-multimodal-pipeline-simplification.md) | 原生多模态时代的架构瘦身 | 为什么从重型 OCR + 四阶段流水线演进到多模态直读与自动回退 |
| [ADR-004](adr/004-postgres-job-store-and-circuit-breaker.md) | 单维护者异步架构与系统性熔断 | 为什么用 PostgreSQL 租约队列而不是 Celery/Redis |
| [ADR-005](adr/005-anti-slop-testing-and-ablation.md) | AI 编程时代的测试纪律与反证消融 | 如何用边界 Mock 白名单、变更图测试和消融实验对抗代码熵增 |

## 常青参考文档

| 任务 | 入口 | 维护职责 |
| --- | --- | --- |
| 理解系统边界 | [系统架构](architecture.md) | 组件职责、核心调用链与持久化边界 |
| 查找代码与扩展点 | [代码地图](codebase-guide.md) | 文件树、依赖方向、复用与拆分原则 |
| 调用接口 | [API 契约](api.md) | 端点表、请求响应语义与错误边界（精确类型以 OpenAPI 生成产物为准） |
| 本地启动与调试 | [本地开发](development.md) | 环境准备、本机/Docker 配置、测试夹具与排错 |
| 容器部署与运维 | [部署运维](deployment.md) | Docker Compose、受保护身份模式、数据库迁移与备份恢复 |
| 排查线上问题 | [可观测性](observability.md) | 结构化日志、运行快照、指标与隐私边界 |
| 数据库迁移治理 | [数据库演进](database-evolution.md) | Alembic 迁移链、锁语义与 schema 演进背景 |
| 阅读与复盘工程治理 | [用户任务与反证消融](user-task-ablation.md) | 从用户任务反推结构取舍，以及可复现的反证实验 |
| 学习代码库设计 | [后端学习指南](backend-learning-guide.md)、[前端学习指南](frontend-learning-guide.md) | 按真实代码路径解释模块分层、状态归属与竞态处理 |

## 仓库根文档

- 代理协作与门禁命令见 [AGENTS.md](../AGENTS.md)；人类贡献与发布流程见 [CONTRIBUTING.md](../CONTRIBUTING.md)；用户可见变更见 [CHANGELOG.md](../CHANGELOG.md)。
- 后端测试夹具与纪律见 [apps/api/tests/README.md](../apps/api/tests/README.md)；评测基准与人工审校语料位于 `apps/api/evaluation/benchmark/`。

## 同步规则

- 新增顶层模块、API 响应字段或端点时，同一 PR 同步更新 `codebase-guide.md`、`architecture.md` 和 `api.md`。
- 历史过程文档不再在 `docs/` 根目录堆叠；重大架构取舍统一沉淀为新的 ADR。
