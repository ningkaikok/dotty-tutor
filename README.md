# Dotty Tutor

**中文** | [English](README.en.md)

[![CI](https://github.com/ningkaikok/dotty-tutor/actions/workflows/ci.yml/badge.svg)](https://github.com/ningkaikok/dotty-tutor/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/ningkaikok/dotty-tutor)](https://github.com/ningkaikok/dotty-tutor/releases)
[![License](https://img.shields.io/badge/License-Apache--2.0-blue.svg)](LICENSE)
[![Python 3.12](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![React 19](https://img.shields.io/badge/React-19-61DAFB?logo=react&logoColor=black)](https://react.dev/)

**以防幻觉 AI 教学为场景的全栈 AI Engineering 参考架构。**

面向中文教材、试卷与个人错题复习，Dotty Tutor 探索的核心问题是：**当大语言模型天然存在幻觉与行为漂移时，如何用确定性程序、不可变证据链和单人可维护的工程纪律，构建一个严肃、可审计、可恢复的 AI 应用系统。**

> 当前定位为可本地运行与受控内测的工程参考实现；软件行为已有完整自动化门禁覆盖，但真实课堂教学效果、多租户与公网商业化尚未开展。

![Dotty Tutor 互动练习界面](demo-verified.png)

## 5 个核心 AI 工程设计

相比把 Prompt 套在聊天框外的常见 AI Demo，这个仓库把精力花在了**约束模型权限、降低系统熵增**的工程边界上：

| 设计主题 | 核心机制 | 源码与决策记录 |
| --- | --- | --- |
| **把 LLM 关进确定性护栏** | 代码独占陪练状态机（`diagnose → explain → practice → verify`），对话永不直接标记 `mastered`，必须过变式验证；答案等价性由受限 AST 白名单驱动的 SymPy 三态判等器裁决（防注入与嵌套幂 DoS） | [stateful_tutor.py](apps/api/application/services/stateful_tutor.py) · [answer_solver.py](apps/api/domain/questions/answer_solver.py) · [ADR-002](docs/adr/002-deterministic-tutor-guardrails.md) |
| **来源锚定与证据派生** | 教材课件回填真实物理页码与原句 ID，防止模型抄写 OCR 时静默改字；掌握度抛弃累加 EMA，按 `(publication_id, question_id)` 不可变作答证据实时派生，支持教师复核推翻与讲评清单追溯 | [mastery.py](apps/api/domain/learning/mastery.py) · [lecture_checklist.py](apps/api/application/services/lecture_checklist.py) · [ADR-001](docs/adr/001-knowledge-point-identity-and-mastery-v2.md) |
| **随多模态演进做架构减法** | 错题拍照默认原生多模态直读，失败自动回退 OCR；支持可选单次合并出题（`DOTTY_SINGLE_PASS_GENERATION=1`）并仍走 SymPy 验算；连续重构精简 1.28 万+ 行冗余胶水代码 | [mistake_recognition.py](apps/api/mistake_recognition.py) · [lesson_generation.py](apps/api/application/services/lesson_generation.py) · [ADR-003](docs/adr/003-multimodal-pipeline-simplification.md) |
| **无中间件的生产级异步任务** | 直接用 PostgreSQL 实现租约队列、心跳续租、幂等续做与 SSE 流式进度推送；批处理熔断器区分上游 401/429/超时与单题业务隔离；入队冻结非密钥 `RunSnapshot` 防止运行时配置漂移 | [job_store.py](apps/api/persistence/job_store.py) · [job_worker.py](apps/api/application/job_worker.py) · [ADR-004](docs/adr/004-postgres-job-store-and-circuit-breaker.md) |
| **反 AI-Slop 工程纪律** | CI 脚本强制只准在外部边界（模型/OCR/TTS）使用 Mock，禁止业务时间逻辑用 `time.sleep`；按 Python 真实导入图精准跑受影响测试；OpenAPI → TypeScript 漂移门禁与反证消融记录 | [check_test_discipline.py](scripts/check_test_discipline.py) · [test-changed.py](scripts/test-changed.py) · [ADR-005](docs/adr/005-anti-slop-testing-and-ablation.md) |

## 系统边界一览

前后端采用模块化单体分层：React 19 只通过 `/api` 与 SSE 通信，所有不确定性外部依赖被隔离在后端 Runtime 适配器之后，核心状态转换、判题和证据持久化完全留在确定性代码与 PostgreSQL 事务中。

```mermaid
flowchart LR
  Web["React 19 + TS 前端<br/>学生空间 / 教师工作台"] -->|"/api & SSE"| API["FastAPI 路由与编排"]

  subgraph Guardrails["确定性护栏层（代码与事务）"]
    SM["陪练状态机<br/>StatefulTutor"]
    Solver["受限 AST + SymPy<br/>三态判等器"]
    Evidence["不可变快照 / 来源锚定<br/>Mastery v2 派生"]
    Jobs["PostgreSQL Job Store<br/>租约 · 熔断 · RunSnapshot"]
  end

  subgraph Nondeterministic["不确定性外部边界（可替换适配器）"]
    LLM["多模态 / 推理模型<br/>OpenAI-Compatible · DeepSeek · Ollama · Codex · Mock"]
    OCR["OCR 双路<br/>MinerU · pypdf"]
    TTS["语音三级回退<br/>Azure · Qwen3-TTS · Web Speech"]
  end

  API --> Guardrails
  Jobs --> Worker["并发 Python Worker"]
  Guardrails --> DB[("PostgreSQL JSONB + FTS")]
  Guardrails -.->|"严格 Schema + 回退"| Nondeterministic
```

## 3 分钟零密钥开箱体验

不需要配置任何大模型 API Key 或 GPU。使用 Docker Compose 的 `demo` profile 启动，会自动完成数据库迁移并幂等灌入一套完全合成的示范数据（三人班级、已发布互动试卷、错题归因、到期复习与教师复核推翻记录）：

```bash
git clone https://github.com/ningkaikok/dotty-tutor.git
cd dotty-tutor

cp .env.docker.example .env
# 编辑 .env，为 POSTGRES_PASSWORD 设置一个仅含字母/数字/下划线/短横线的随机密码
docker compose --profile demo up --build --detach
```

启动完成后打开 <http://localhost:8080>，可直接体验：

- **学生学习空间（`/learn`）**：打开预置互动试卷作答，体验分层提示、确定性判题证据、可展开的 **AI 护栏透视面板**与断网可恢复会话。
- **AI 错题陪练（`/mistakes`）**：查看已归因错题，体验代码控制的多轮状态机陪练、**AI 护栏透视（含服务端 Shadow 工具审计）**、变式验证与间隔复习。
- **教师工作台（`/teacher`）**：查看合成演示班的知识点掌握分布、教师推翻复核证据与自动聚合的共性错题讲评清单。
- **内容生产与教材管理（`/studio`）**：体验可续传 PDF 上传、教材课件制作与不可变发布流程（接入 Ollama / DeepSeek / OpenAI 兼容接口后可用真实模型）。

如需干净空库启动（不灌入演示数据），直接运行 `docker compose up --build --detach`。本地热更新开发（复用本机 MinerU / Codex / Ollama）见 [本地开发指南](docs/development.md)。

## 功能范围与实验性边界

- **核心主链路（持续维护）**：教材/试卷导入与来源锚定课件制作、学生互动练习与连续学习、原生多模态错题陪练与变式复习、教师班级看板与共性错题讲评清单。
- **可选 / 实验性模块**：教学短视频渲染（SVG → CairoSVG → FFmpeg）、步骤语音追问（本地 Whisper / 云转写）以及系统内模型匿名盲评与金标准统计（`/studio/metrics`）。核心体验不依赖这些模块。
- **明确暂缓**：多租户 SaaS、公网商业化运营、账号找回与大规模真实教学对照试验。

## 技术栈与质量门禁

| 层 | 选型与门禁 |
| --- | --- |
| 前端 | React 19、React Router、TypeScript、Vite、KaTeX；ESLint、Vitest + RTL、Playwright E2E、`pnpm check:api` OpenAPI 类型漂移检查 |
| 后端 | FastAPI、Pydantic、SQLAlchemy、Alembic、SymPy；Ruff、Pyright、隔离模板库并行 PostgreSQL 测试、反滥用 Mock 纪律检查 |
| 数据与异步 | PostgreSQL（JSONB、GIN 全文检索、行锁与 advisory lock）、PostgreSQL Job Store + 并发 Worker、SSE 进度推送、可选私有对象存储 |
| 外部 Runtime | OpenAI 兼容接口 / DeepSeek / Ollama / Codex CLI / Mock；MinerU / pypdf；Azure Speech / Qwen3-TTS / Web Speech |
| 工程结构 | pnpm workspace monorepo + `uv.lock` 精确锁定；GitHub Actions 按路径分流执行全套门禁、Docker 健康检查与 CodeQL |

完整本地验证命令见 [AGENTS.md](AGENTS.md#验证与交付)。

## 文档与架构决策导航

- **架构决策记录（推荐先读）**：[ADR-001 知识点与掌握度](docs/adr/001-knowledge-point-identity-and-mastery-v2.md) · [ADR-002 确定性护栏](docs/adr/002-deterministic-tutor-guardrails.md) · [ADR-003 多模态瘦身](docs/adr/003-multimodal-pipeline-simplification.md) · [ADR-004 PG 队列与熔断](docs/adr/004-postgres-job-store-and-circuit-breaker.md) · [ADR-005 测试纪律与消融](docs/adr/005-anti-slop-testing-and-ablation.md)
- **常青文档**：[文档总索引](docs/README.md) · [系统架构](docs/architecture.md) · [代码地图](docs/codebase-guide.md) · [API 契约](docs/api.md) · [用户任务与反证消融](docs/user-task-ablation.md)
- **开发与运维**：[本地开发](docs/development.md) · [部署运维](docs/deployment.md) · [变更记录](CHANGELOG.md) · [参与贡献](CONTRIBUTING.md) · [安全策略](SECURITY.md)

## 许可证

除另有声明外，本项目代码与原创文档使用 [Apache License 2.0](LICENSE) 授权。第三方依赖、模型、教材和用户上传内容分别遵循其原始许可证或权利声明。
