# 系统架构与调用流程

前端可通过 `VITE_API_ORIGIN` 指向独立后端：`api/client.ts` 在入口装配请求地址，教材原页图片也通过同一地址解析。未设置时保留 `/api` 同源请求和本地 Vite 代理；跨域受保护会话仍需另行验证 Cookie 与 CORS，配置地址不代表完成身份部署。

可选云端适配复用现有 ModelRuntime 和 OCRRuntime：配置 DEEPSEEK_API_KEY 后模型目录显示
DeepSeek；配置 OPENAI_COMPATIBLE_BASE_URL/API_KEY/MODELS 后显示通用 OpenAI 兼容接口（provider
`openai_compatible`，用于跨厂商模型评测）。JSON 响应仍经过本地结构校验；MinerU 优先使用本机命令，不可用时可通过
MINERU_API_KEY 使用云端上传、轮询和产物下载。云端 OCR 会向所配置服务上传教材页；
启用前确认材料允许发送。API 与 Worker 必须使用同一组配置，密钥不进入任务快照或前端。
现有 Codex/Ollama/Mock 和本机文件目录配置保持兼容。


本文描述 Dotty Tutor 当前 MVP 的组件边界、核心调用链、持久化方式和运行限制。产品按角色拆为学生学习
空间、教师工作台和内容生产工作台；AI 错题陪练属于学生空间。各流程共用 OCR、题目生成和数据库基础设施，但保持页面、
路由和业务存储分离。

## 总体架构

项目采用前后端分离结构。React 只通过 `/api` 调用 FastAPI；模型、OCR、审校、存储和
TTS 都由后端编排，浏览器不直接接触模型密钥或本地模型进程。

```mermaid
flowchart LR
  User["学生 / 教师"] --> Home["产品首页 /"]
  Home --> Student["学生学习空间 /learn"]
  Home --> Teacher["教师工作台 /teacher"]
  Home --> Studio["我的教材 /studio"]
  Student --> Mistakes["AI 错题陪练 /mistakes"]
  Student --> Papers["已发布互动试卷"]
  Teacher --> Classroom["班级、作业与掌握度看板"]
  Teacher --> TeacherWeb["教师工作台 UI /teacher"]
  Studio --> Import["上传与练习编辑 /studio/import"]
  Studio --> Chapters["课程编辑 /studio/chapters/:id"]
  Import --> Web["React + Vite :59174"]
  Chapters --> Web
  Student --> Web
  TeacherWeb --> Web
  Mistakes --> Web
  Web -->|"/api/*"| API["FastAPI :8010"]

  subgraph Backend["后端编排层"]
    API --> Pipeline["短请求：单页、Help、学习"]
    API --> JobStore["PostgreSQL Job Store"]
    JobStore --> Worker["独立 Python Worker"]
    Worker --> Processing["PDF 完成与批次处理"]
    Worker --> WholeBook["整本教材续做控制器"]
    WholeBook --> Processing
    WholeBook --> Courseware["课件规划与自动制作"]
    API --> Learning["课程与学习记录"]
    API --> ContinuousLearning["连续学习入口"]
    ContinuousLearning --> Learning
    ContinuousLearning --> MistakeStore
    ContinuousLearning --> ReviewStore["ReviewStore"]
    API --> ClassroomAPI["班级与作业指派"]
    ClassroomAPI --> ClassroomStore["ClassroomStore"]
    ClassroomAPI --> Planning["AssignmentPlanningService"]
    Planning --> PlanningStore["AssignmentPlanningStore"]
    API --> Metrics["学习效果 / 模型成本报告"]
    Pipeline --> OCR["OCR Runtime"]
    Pipeline --> Model["Model Runtime"]
    Pipeline --> Review["Review Runtime"]
    Pipeline --> Store["AppStore"]
    Processing --> OCR
    Processing --> Model
    Processing --> Review
    Processing --> Store
    Store --> FileAssets["FileAssetStore"]
    Learning --> Store
    ClassroomAPI --> Store
    ClassroomStore --> PostgreSQL
    PlanningStore --> PostgreSQL
    Metrics --> MetricsStore["MetricsStore"]
    API --> TTS["TTS Router"]
    API --> MistakeStore["MistakeStore"]
    MistakeStore --> FileAssets
    API --> Tutor["StatefulTutor"]
    Tutor --> ThreadStore["TutoringStore"]
    Review --> Model
  end

  OCR --> MinerU["MinerU 子进程"]
  OCR --> PyPDF["pypdf 文字层"]
  Model --> Ollama["Ollama :11434"]
  Model --> Codex["Codex CLI"]
  Model --> Mock["Mock 回退"]
  Store --> PostgreSQL["PostgreSQL"]
  JobStore --> PostgreSQL
  MistakeStore --> PostgreSQL
  ThreadStore --> PostgreSQL
  MetricsStore --> PostgreSQL
  MistakeStore --> MistakeFiles["错题原图 / 题图"]
  Store --> Files["PDF / Markdown / 题图"]
  FileAssets --> PrivateStorage["可选私有对象存储"]
  TTS --> Azure["Azure Speech"]
  TTS --> Qwen["Qwen3-TTS :8020"]
  Web -. "音频失败" .-> BrowserTTS["浏览器 speechSynthesis"]
```

Vite 开发服务器在 `59174` 端口运行，并把 `/api` 代理到 FastAPI 的 `8010` 端口。
Ollama、MinerU 和 Qwen3-TTS 是可选的独立进程；Azure Speech 是可选外部服务。

当前前端使用 React Router 的声明式浏览器路由，并按产品入口动态加载代码。路由匹配、动态参数、
前进后退和未知路径回退不再由项目自行维护。Vite 开发服务器与生产 Nginx 都会把
`/learn`、`/studio`、`/studio/metrics`、`/teacher`、`/mistakes` 等直接访问回退到 `index.html`。


## 技术栈与工程化总览

仓库为 pnpm workspace 单仓双应用布局；质量门禁在 CI 中强制执行，
本地可通过 pre-commit 获得秒级反馈。

```mermaid
flowchart TB
  subgraph Layout["仓库布局（pnpm workspace）"]
    direction LR
    Root["根清单：package.json / pnpm-workspace.yaml / pyrightconfig.json"]
    WebApp["apps/web：React 19 + TS + Vite"]
    ApiApp["apps/api：FastAPI + Python 3.12+<br/>pyproject.toml / uv.lock"]
  end

  Root --- WebApp
  Root --- ApiApp

  subgraph BackendChecks["后端检查（并行）"]
    direction LR
    Ruff["Ruff check"]
    Pyright["Pyright basic"]
    Unittest["unittest 全量"]
  end
  subgraph FrontendChecks["前端检查（并行）"]
    direction LR
    ESLint["ESLint（react-hooks）"]
    Vitest["Vitest 单测"]
    Tsc["tsc --noEmit"]
    ApiCheck["check:api 类型漂移"]
    Build["Vite build"]
  end
  E2E["Playwright E2E（独立门禁）"]
  CodeQL["CodeQL（独立工作流）"]
  Docker["Docker 构建 + 健康检查"]

  WebApp -.-> FrontendChecks
  ApiApp -.-> BackendChecks
  Ruff --> BackendDone["后端检查通过"]
  Pyright --> BackendDone
  Unittest --> BackendDone
  ESLint --> FrontendDone["前端检查通过"]
  Vitest --> FrontendDone
  Tsc --> FrontendDone
  ApiCheck --> FrontendDone
  Build --> FrontendDone
  BackendDone --> Docker
  FrontendDone --> Docker
  Docker --> PRGate["PR 质量门禁"]
  E2E --> PRGate
  CodeQL --> PRGate
```

图中同一检查组内的任务可并行执行；Docker 只有在后端和前端检查通过后才运行，E2E 与 CodeQL 分别作为独立门禁。

包管理约定（单一来源）：JS 侧 pnpm（锁文件 `pnpm-lock.yaml`），Python 侧 uv
（依赖声明在 `apps/api/pyproject.toml`，锁文件 `apps/api/uv.lock`）。Docker 与 CI 均使用
同一把锁安装，不再维护范围声明式的 requirements 文件。本地提交前检查见
[development](development.md) 的 pre-commit 说明。

## 组件职责

| 组件 | 主要文件 | 责任边界 |
| --- | --- | --- |
| 产品路由 | `apps/web/src/App.tsx` | React Router 根入口、懒加载与页面标题；不持有教材或错题业务状态 |
| 产品首页 | `apps/web/src/apps/home/ProductHome.tsx` | 展示学生学习、教师和内容生产三个角色入口 |
| 教师工作台 | `apps/web/src/apps/teacher/TeacherClassroomApp.tsx`、`AssignmentComposer.tsx`、`AssignmentPlanReview.tsx` | 生成/审阅班级分析计划，按需生成全班共享的新试卷，确认后指派并查看看板 |
| 讲评清单 | `LectureChecklistPanel.tsx`、`useLectureChecklist.ts`、`lecture_checklist.py` | assignment 级只读聚合共性错题、错因分布、学生和 evidenceRefs；限制 1–50，附 `attributionSource`/`mistakeEvidenceRef`；不生成教案或修改学习状态 |
| 学生学习空间 | `apps/web/src/apps/student/StudentLearningApp.tsx` | 汇总互动试卷、错题本和复习入口；不加载生产配置 |
| 连续学习页面 | `apps/web/src/apps/student/ContinuousLearningApp.tsx`、`apps/web/src/api/continuousLearning.ts` | 读取下一项并在明确开始后导航到既有作答、订正或复习页面；刷新恢复使用服务端状态 |
| 已发布试卷播放器 | `apps/web/src/apps/student/PublishedPaperApp.tsx` | 读取已发布试卷、提交作答、离线排队和恢复学习会话 |
| 学生题目工作区 | `apps/web/src/apps/student/StudentQuestionWorkspace.tsx` | 只展示作答、按需提示与学生反馈，不包含生产诊断和重新生成 |
| 学生学习会话 Hook | `apps/web/src/apps/student/usePublishedLearningSession.ts` | 恢复失效会话、持久化离线队列、批量补传和幂等重试 |
| 学生作业队列 | `apps/web/src/apps/student/useStudentTodayQueue.ts` | 读取服务端作业指派，并把已发布试卷保留为自由练习 |
| 统一教材页面与 Hook | `apps/web/src/apps/materials/MaterialsApp.tsx`、`useMaterials.ts` | 同页展示已有上传与数学/英语课程；独立加载失败提示、搜索、带来源创建课程；复用原 API 和数据 |
| 内容生产编排 | `apps/web/src/apps/textbook/TextbookApp.tsx` | 教材、当前题目、发布状态和互动预览状态编排；预览不写学习记录 |
| 试卷发布 Hook | `apps/web/src/apps/textbook/usePaperPublication.ts` | 保存课程、创建试卷并约束送审和发布请求 |
| 错题陪练编排 | `apps/web/src/apps/mistake/MistakeCoachApp.tsx` | 错题本、录入、确认子路径和浏览器历史导航 |
| 错题页面组件 | `apps/web/src/apps/mistake/components/` | 图片裁切、错题录入、确认表单和列表 |
| TutorInput 交互 | `apps/web/src/apps/mistake/components/TutorInputComposer.tsx`、`TutorObservationReview.tsx`、`useTutorInput.ts` | 统一文字、结构化答案、题图/步骤图、公式候选和画布输入；低置信度观察确认 |
| 判题证据展示 | `apps/web/src/components/EvaluationEvidence.tsx` | 复用在陪练、变式、复习和学生试卷反馈中的折叠证据视图；仅展示学生侧已知事实 |
| AI 护栏透视 | `apps/web/src/components/GuardrailInspector.tsx`、`guardrailInspectorView.ts` | 复用在错题陪练与学生做题反馈中的折叠护栏面板，按四段可视化“非确定性模型生成 → 状态机门禁 → 确定性/SymPy 验算 → PostgreSQL 证据入库”及按需读取的 shadow 工具审计，不暴露标准答案 |
| 教材导入页面 | `apps/web/src/TextbookImport.tsx` | 组合上传和处理链路；运行时与旧教材恢复默认折叠 |
| 教材导入状态机 | `apps/web/src/apps/textbook/import/useTextbookImport.ts` | 多文件队列、每项分块续传、独立轮询、并发上限、运行时切换及陪练模型配对评测轮询 |
| 教材导入组件 | `apps/web/src/apps/textbook/import/` | 文件校验、运行时选择、教材库、队列进度和处理结果展示 |
| 课程播放器 | `apps/web/src/lesson/LessonPlayer.tsx` | 播放、步骤导航、语音和画布动作 |
| 内容块注册表 | `apps/web/src/lesson/rendererRegistry.tsx` | Markdown、公式、图形、动画、标注、练习和提示渲染 |
| 内容预览工作区 | `apps/web/src/components/PracticeWorkspace.tsx` | 内容生产端题目导航、重新生成、质量信息和预览反馈 |
| 题型作答 | `apps/web/src/components/QuestionAnswer.tsx`、`apps/web/src/answerAssembly.ts` | 选择、多选、判断、填空、数值、画线和多小问输入及答案组装 |
| 题目展示 | `apps/web/src/questionPresentation.ts`、`QuestionContent.tsx` | 题干、LaTeX、题图和选项规范化渲染；旧题目仅在完整图片选项佐证下清理题干中的整行 A-D 标签 |
| API 契约 | `apps/web/src/api/`、`apps/web/src/types/` | 按产品域组织请求和类型 |
| 内容渲染 | `QuestionContent.tsx`、`RichText.tsx`、`richTextParser.ts`、`MathText.tsx` | 普通文字、显式 LaTeX、题图和选项 |
| 交互画布 | `DrawLineCanvas.tsx`、`GeometryCanvas.tsx`、`apps/web/src/InteractiveMathCanvas.tsx` | 画线作答、几何演示和 Tutor 最小点放置画布 |
| ASGI 组合根 | `apps/api/app.py`、`apps/api/app_factory.py` | 创建 FastAPI、注册路由和注入共享适配器；不承载业务流程 |
| 教材 HTTP 边界 | `apps/api/routers/textbook_routes.py` | 单页导入、PDF 分块接收、状态查询、资源响应和 Help 接口 |
| 教材处理服务 | `apps/api/application/services/textbook_processing.py`（及 `textbook_base.py`、`textbook_batch_pipeline.py`、`textbook_question_review.py`） | PDF 合并校验、首批 OCR/生成、整卷熔断批处理与单题编辑回滚，可由 Route 或 Worker 调用 |
| 后台任务用例 | `apps/api/application/textbook_jobs.py` | 把任务 payload 还原为应用服务调用；不复制 OCR 或生成业务流程 |
| Worker 循环 | `apps/api/application/job_worker.py`、`apps/api/worker.py` | 原子领取任务、续租、取消检查、有限重试和最终状态收敛 |
| 连续学习入口 | `apps/api/routers/continuous_learning_routes.py`、`apps/api/application/services/continuous_learning.py` | GET 只读聚合学生的作业、错题和到期复习；显式 start 才会准备一项复习题 |
| 整本教材续做 | `apps/api/routers/whole_book_routes.py`、`apps/api/application/services/whole_book.py`、`apps/api/application/whole_book_jobs.py` | 教师明确启动后以持久任务按批编排来源准备、课件自动制作与续批；接入共享 Worker 注册表 |
| Job Store | `apps/api/persistence/job_store.py` | 持久化任务、幂等键、租约、运行快照、错误和结果；PostgreSQL 负责并发领取 |
| 应用错误契约 | `apps/api/application/errors.py` | 将业务失败映射为稳定错误码、可重试标记和请求 ID |
| 批次题目处理 | `apps/api/application/services/question_processing.py` | 与 HTTP 解耦的生成、审校、规范化和质量门禁 |
| 教材库路由 | `apps/api/routers/library_routes.py` | 教材列表、恢复和软删除 |
| 教材 OCR 编排 | `apps/api/textbook_ocr_pipeline.py` | 页面探测、连续页段路由、局部 Provider 升级、矢量图页面渲染、结果缓存和审计记录 |
| OCR 路由与缓存 | `apps/api/ocr_pipeline.py` | 页面信号、Provider 选择、内容寻址缓存键和原子缓存文件 |
| OCR 来源质量 | `apps/api/ocr_quality.py` | 页面/题块质量门禁、有限重试建议和隔离决策纯函数 |
| 课程生成 | `apps/api/application/services/lesson_generation.py`（及 `lesson_normalization.py`、`lesson_staged_pipeline.py`） | 单次多模态/四阶段 JSON 生成、稳定题目契约、来源绑定、SymPy 核验合并与审校缓存 |
| OCR 题源切分 | `apps/api/domain/questions/source.py` | 按题号切分 Markdown；显式图注优先、独立题号 bbox 高置信绑定、否则线性回退；歧义图片 fail closed 并审计 |
| 导入质量报告 | `apps/api/domain/questions/quality.py` | 在整本生成前汇总题数、题号序列、未识别页和图片归属冲突，决定是否允许继续 |
| 应用工厂 | `apps/api/app_factory.py` | FastAPI 初始化、中间件、安全响应头和请求日志 |
| 上传状态注册 | `apps/api/infrastructure/files/upload_registry.py` | 上传任务缓存、相对数据目录映射、PDF 边界校验及可选私有文件命名空间恢复 |
| 文件资产适配器 | `apps/api/infrastructure/files/file_storage.py`、`storage_migration.py` | 默认沿用本机目录；可选使用 Supabase 私有桶，按文件指纹拆分并校验对象，通过数据库 manifest 跨 DOTTY_DATA_DIR 缓存恢复；迁移命令只盘点或显式复制，不删除原件 |
| 课程与学习路由 | `apps/api/routers/learning_routes.py` | 课程、学习会话、作答和掌握度接口 |
| 班级路由 | `apps/api/routers/classroom_routes.py` | 班级、成员、作业计划、个性化作业生成、确认式作业指派和教师看板接口 |
| 作业计划服务 | `apps/api/application/services/assignment_planning.py`、`apps/api/domain/assignment_planning.py` | 脱敏聚合、三套错因统计、确定性目标排序、模型受约束表达和 stale/fallback 校验 |
| 个性化作业服务 | `apps/api/application/services/personalized_assignment.py`、`apps/api/application/services/lesson_generation.py` | 复用计划只读上下文，一次批量生成新题，校验题目/答案/来源差异，写入新 publication 并提供幂等最终 plan |
| 试卷发布路由 | `apps/api/routers/publication_routes.py` | 试卷创建、送审、发布、归档和学生可见目录 |
| 可编程课程契约 | `apps/api/domain/contracts/lesson.py` | `LessonDocument`、内容块和学习数据请求校验 |
| 题目契约 | `apps/api/domain/questions/contracts.py` | 模型 JSON Schema、默认示例题和请求/响应模型 |
| 题目流水线 | `apps/api/domain/questions/pipeline.py` | 题型提示词、OCR 规范化、内容块和质量门禁 |
| 确定性判题 | `apps/api/answer_evaluator.py` | 多选集合、填空答案、数值容差和公式文本的可解释核对 |
| 运行时路由 | `apps/api/routers/runtime_routes.py` | 健康检查、模型/OCR 选择、陪练模型切换前评测、TTS 和学习效果/模型成本联合报告 |
| 陪练模型评测 | `apps/api/application/services/tutor_model_evaluation.py` | 从 50 条用户确认的合成案例中选 42 条文本案例，显式调用当前/候选模型，返回配对结构匹配、延迟、Token 和逐题预览；8 条图像案例待实际传图后再纳入，调用指标单独标记 `tutor-model-evaluation`，不修改当前模型，也不计入人工金标准 |
| 模型适配与后台配置快照 | `apps/api/infrastructure/runtime/model_runtime.py`、`review_runtime.py`、`job_snapshot.py` | Ollama、Codex CLI、DeepSeek、通用 OpenAI 兼容接口、Mock 和 JSON Schema 调用；支持评测显式指定模型不改写进程默认选择，排队时快照 generation/review provider-model 与 OCR provider，Worker 用任务局部上下文执行，凭证仍取受控环境变量 |
| 离线评测 | `apps/api/evaluation/` | 确定性语料重放、Badcase 登记、按需 LLM-as-Judge 报告和前后版本比较；不写生产状态 |
| OCR 适配 | `apps/api/infrastructure/runtime/ocr_runtime.py` | MinerU、页范围识别、产物落盘和 pypdf 回退 |
| 统一模型审校 | `apps/api/infrastructure/runtime/review_runtime.py` | OCR 规范化、文字复核、题图复核和冲突修复；文字与图片复用同一个审核模型选择 |
| 持久化基础 | `apps/api/persistence/base.py`、`database.py`、`schema.py`、`schema_registry.py` | PostgreSQL 引擎生命周期、数据库配置、按领域 metadata 注册和 Upsert；业务运行时不执行 DDL |
| 数据库迁移 | `apps/api/alembic.ini`、`apps/api/migrations/`、`persistence/migration_support.py`、`persistence/migration_cli.py`、Compose `db-migrate` | 唯一版本链、adoption/增量升级、幂等回填、readiness 检查；PostgreSQL 使用事务 advisory lock，容器启动在迁移成功前阻断 API/Worker；迁移 0028 注册托管文件 manifest |
| 教材与学习存储 | `apps/api/persistence/app_store.py`、`learning_store.py`、`schema.py` | 应用组合 Store 共享引擎；`knowledge_points` 建立发布版本作用域内的实体身份，作答保存 `knowledge_point_id`，掌握度按最新不同题证据派生 |
| 班级与作业存储 | `apps/api/persistence/classroom_store.py`、`schema.py` | 保存班级成员和 plan-backed 作业指派；按 assignment 关联学习会话，追加教师复核证据并聚合有效掌握度与看板指标 |
| 作业计划存储 | `apps/api/persistence/assignment_planning_store.py`、`schema.py` | 保存脱敏输入快照、结构化结果、提醒和 sourceFingerprint；确认计划与创建 assignment 使用同一事务 |
| 掌握度领域算法 | `apps/api/domain/learning/mastery.py` | 规范化旧知识点名称；按 `(publication_id, question_id)` 去重，正确/部分/错误映射为 1/0.55/0，并按 1–5 道不同题提供 0.6–1.0 证据置信度 |
| 可观测性 | `apps/api/observability.py` | JSON 日志、请求 ID、耗时、异常和关键流水线事件 |
| 本地语音 | `apps/api/infrastructure/runtime/qwen_tts_service.py` | 加载 Qwen3-TTS 并提供 `/health` 和 `/tts` |
| 系统内质量复核 | `apps/api/routers/quality_review_routes.py`、`application/services/quality_review.py`、`persistence/quality_review_store.py` | 来源与输入输出指纹绑定的案例、版本冲突校验、追加式人工意见；单审不计独立双审金标准 |
| 教学媒体 | `apps/api/application/services/lesson_media.py`、`application/lesson_media_renderer.py`、`persistence/lesson_media_store.py` | 已发布教程转换为来源分镜，复用 TTS 与 Job Worker，固定 SVG/CairoSVG/FFmpeg 渲染，人工审校后发布 |
| 语音步骤追问 | `apps/api/application/services/voice_tutor.py`、`persistence/voice_store.py`、`infrastructure/runtime/voice_transcription.py` | 绑定学生及固定发布步骤，录音转写须确认；取消与旧响应隔离，不写作答或掌握度 |
| 错题路由与契约 | `apps/api/routers/mistake_routes.py`、`apps/api/domain/contracts/mistake.py` | 图片校验、错题确认和稳定错误原因枚举 |
| 错题识别适配 | `apps/api/mistake_recognition.py` | 以依赖注入方式复用 OCR、题目生成和内容块构建 |
| 错题持久化 | `apps/api/persistence/mistake_store.py` | 独立维护 `mistake_items`、append-only `mistake_attributions`、相对原图路径和错题状态；注入 FileAssetStore 后可恢复学生原图与 OCR 题图；旧归因列作为兼容投影保留 |
| 多轮辅导 | `apps/api/application/services/stateful_tutor.py`、`apps/api/routers/tutoring_routes.py` | 状态转换、有限上下文和线程 API |
| 辅导输入与观察 | `apps/api/application/services/tutor_input_service.py`、`domain/tutoring/observations.py`、`infrastructure/runtime/tutor_observation_adapter.py` | 统一文字/结构化/图片/公式/画布输入，输出置信度与证据区域，低置信度要求学生确认 |
| 辅导持久化 | `apps/api/persistence/tutoring_store.py` | 原子保存每轮消息、摘要、阶段、TutorInput 和工具策略 shadow 事件；通过 message_count 条件提交拦截旧生成，并持久化 Idempotency-Key 响应 |
| 工具策略 | `apps/api/domain/tutoring/tools.py` | 五种固定 ToolProposal、阶段门禁、证据引用和策略版本 |
| Tutor 检索 | `apps/api/persistence/search_store.py`、`apps/api/routers/tutor_search_routes.py` | PostgreSQL `tsvector + GIN` 检索已发布题目的题干、条件和标题；返回发布/课程/题目引用，当前索引构建的 `sourcePages` 为空，未实现教材原文页码检索 |
| Tutor 评测 | `apps/api/evaluation/tutor/` | 六维度 30 case 的确定性语料检查、质量和延迟/成本指标 |
| 变式验证 | `apps/api/variation_service.py`、`practice_routes.py` | 按错误原因选择策略、限制可判题题型并编排生成与提交 |
| 验证持久化 | `apps/api/persistence/variation_store.py`、`apps/api/persistence/migration_cli.py` | 保存唯一验证题快照、固化归因来源、最新状态投影，以及追加式 `variation_attempts` 验证证据；旧迁移脚本仅作兼容包装器 |
| 模型指标持久化 | `apps/api/persistence/metrics_store.py` | 追加保存逻辑 Runtime 调用的耗时、失败和可选 Token，并提供按时间窗口的只读汇总；不估算货币成本 |
| 间隔复习 | `apps/api/routers/review_routes.py`、`apps/api/persistence/review_store.py` | 按 versioned policy 幂等排期，保存 `scheduleVersion`/`sequenceNo`/`profile`/`supersededAt`、复习题和作答证据并聚合进度 |
| 复习策略 | `apps/api/domain/learning/mastery_policy.py`、`review_scheduler.py` | 按目标类型使用定量/定性双门槛、按表现推进或回退；旧 metadata 缺失时兼容 legacy 策略 |
| Shadow 画像 | `apps/api/domain/tutoring/learner_profile.py`、`apps/api/application/services/learner_context.py` | 仅聚合确定性 mastery、已确认错因、提示依赖和最近练习；事实有 scope/证据/生命周期，默认不注入 Tutor |
| AI 评测实验 | `apps/api/evaluation/benchmark/`、`prefix_cache_probe.py`、`evaluation/tutor/` | 金标准契约、合成案例匿名人工审核包、配对统计、工具安全和离线 Prefix probe；不把实验结果写入生产学习状态 |

## 来源关联章节课程与英语阅读

教材库、章节编辑、课件管理、教师目录与授课页复用 `MaterialsHeader`；导入和试卷预览通过 `AppHeader.onBack` 保留清理状态的返回回调，并使用同一品牌、返回和操作位置。管理页以 `PageHeader` 保持单一页面标题，表单与卡片沿用 Bright UI 变量。教师播放器在外围已有导航时关闭内部品牌，授课工具与互动保持完整。材料卡片、任务状态和课程列表在 `materials.css` 维护一致的布局与移动端样式。`MaterialDeleteAction` 提供就地确认与失败重试，`useMaterials` 在接口成功后移除对应卡片；试卷、教材课程与待识别材料可筛选。章节软删除写入现有 JSON 中的删除时间，保留发布与作答记录并取消当前生成任务。

教材库按章节读取现有课件列表，独立于旧版课程计数，直接展示课件份数、页数和可授课数量。已发布课件链接冻结 publication ID，打开教师播放不要求重新生成或审核；教程目录同样进入课件工作区，以实际发布状态代替旧章节的草稿状态。课件列表读取失败保持原材料可见并提示重试，不冒报为零。来源评测样例保留在可选抽检中，不计入主制作待办；真实课程、课件异常和视频任务仍保留处理入口。

`CoursewarePlanWorkspace` 优先显示已有课件和真实制作进度；已有课件时将新制作收起，新教材直接显示来源设置。`useCoursewarePlanWorkflow` 分别保存学科、章节和课件的读取状态与失败重试，旧章节请求不能覆盖新章节；读取失败不会被当作没有课件。`coursewareWorkspaceView.ts` 将服务端制作和发布状态映射为中文展示。唯一且已配置的关联章节学科自动带入，整本制作仍需明确启动，刷新和普通读取不创建制作任务。

上传入口统一为“上传试卷或教材”，通过首批 OCR 自动识别类型。教材不会先拆成考试题；原文件与 OCR
保存后，从 `/studio/courseware?uploadId=...` 选择学科及物理页段。默认自动模式一次最多 30 页，串联来源准备、规划与页面生成，检查与有限修复通过后直接保存为可播放教程；详细规划和逐页修订保持可选。
`MaterialCourseService` 复用保存的逐页来源；首批 MinerU 整段文本不能确定物理页码时，从受管原 PDF 对所选页逐页使用既有 OCR 路由与内容缓存。`ChapterStore.checkpoint_courseware_source` 在活跃 Worker 租约与上传版本保护下保存 `coursewareSource` 页快照和 OCR 记录；原始上传文本不被替换。手动来源模式最多 80 页，不自动生成页面。
准备任务及子章节生成任务共享现有持久化 Worker、运行选择快照、幂等与取消机制；重试复用来源记录。
许可默认未确认；课堂或公开分发沿用授权依据与现有发布门禁，私有教程按既有自动检查流程保存。自动识别结果不代表已取得分发许可。

章节制作从统一“我的教材”入口进入；PDF 与课程分别持久化，前端合并导航及列表，使用 `domain/contracts/chapter.py`、
`application/services/chapter_courses.py`（共享来源修订底座，并将第一代 AI 草稿与学科作答隔离在 `chapter_base.py`、`chapter_ai_generation.py`、`chapter_learning.py`）和 `persistence/chapter_store.py`。互动课件主线由 `application/services/courseware.py`（按阶段拆分为 `courseware_base.py`、`courseware_plan_validation.py`、`courseware_planning.py`、`courseware_generation.py`、`courseware_publishing.py`）复用该来源修订层编排规划、逐页生成、审核与不可变发布。
纯来源处理与有限模板构造分别在 `domain/chapters/source.py` 和 `templates.py`，沿用已有 OCR 页标记；
来源保存页范围、页文本、归一化区域、版本与指纹；来源变更追加修订并要求重新审核，
已发布课程继续通过原有 `lesson_publications` 保存，不覆盖历史题目和作答。

确定性课程模板按来源页构造概念、原文例式、提示和检查题：数学只识别有限关系式，英语只自动构造有限地点明示题。
另有来源约束的 AI 草稿路径：`application/chapter_jobs.py` 装配既有 Worker，服务在锁外调用 ModelRuntime，
`domain/chapters/quality.py` 校验来源版本、页与句/区域引用，再在事务内比较章节版本后写入待审草稿。
模型单次只接收不超过 12000 字符的原句节选，保留原句 ID 与物理页码，输出契约将引用版本、页码及句子 ID 限定为当前节选中的真实值，引用原句由服务端按校验后的 ID 回填，避免模型抄写 OCR 时改变文字；长章的草稿明确展示本次教学范围，不声称覆盖整章，完整来源快照保持不变。数学输出概念、条件、例题、三级提示与检查题；英语输出四类阅读题及待审变体/rubric。定位通过不代表内容正确，
必须教师审核；未知改写仍进入人工复核。AI 调用只执行一次，失败后人工重试追加预算，避免自动重复消费。
任务持久化来源指纹、Prompt/Schema 哈希及安全 Runtime 诊断；取消与版本冲突不能覆盖教师编辑或历史发布。
课程使用既有 `LessonBlock`；前端 `LessonPlayer` 可直接消费课程文档，同时兼容旧题目 payload。
来源不足或存在缺页、图文、条件问题时进入待复核，生成不等于发布。教师补齐检查题并显式审核后才能发布。
章节写操作用 PostgreSQL 章节锁串行化，`DatabaseStore.atomic/read_connection` 让嵌套领域读写共享同一事务，避免发布或修订失败后留下部分状态；编辑与审核请求携带当前记录版本防止旧页面批准新内容。
数学检查题复用确定性判题和学习存储；英语答案与所选原文依据分别保存，英语不写数学掌握度。
未校准简答需要人工确认，不能把字符串不匹配直接视为语义错误。教师通过专用作答编号查询入口追加审核记录；学生恢复接口绑定自身会话。前端恢复按学习者、章节和发布版本隔离，只信任服务端反馈。

`application/services/chapter_source_preview.py` 复用 OCR Runtime 的原 PDF 页渲染适配器，按文件哈希隔离缓存；
上传目录与缓存路径均受限制，预览固定来源修订，文件替换后拒绝展示历史原页。前端在真实原页上叠加归一化区域，
支持放大；缺失或加载失败明确提示，文字回看不会冒充原页。

离线 `evaluation/chapter/baseline.py` 保留原创合成场景；新增 `real_sources.py` 从外部开放教材 PDF 的文本层
准备带来源许可、版本、哈希、页码及预期/实际的待复核包，英语复用生产判定器重放。
两者均不执行 OCR 或模型质量评测。人工决策导入验证材料、包与案例哈希，单次审核始终不计双审金标准。真实教材人工复核、跨模型质量和真实参与者学习效果仍需独立验证。

## 系统内复核、教学媒体与语音

来源复核从 `/studio` 的「我的教材 → 待我复核」进入，关联章节后嵌入课程编辑的第 2 步「复核内容」。
共享案例面板将来源定位、预期、实际和决定保存在 PostgreSQL，`/studio/quality-review` 保留旧案例链接及未关联来源的详情入口。
收件箱按服务端已核验文件哈希和章节最新来源页码关联；同名文件不作为关联依据，未关联旧案例仍可发现。
当前发布版本的媒体待办另按冻结来源与课时筛选，章节内媒体审校面板从指定已发布快照获取课时，避免混入新草稿。
客户端不能通过姓名制造独立审核者，也不能把开放教材改名计入人工金标准。
当前 shared teacher 凭据只能证明同一教师账号，演示模式身份也未经验证。
未核验的来源决定保持临时状态；技术运行成功、单次人工复核和正式金标准分别呈现。

模型盲评位于高级教学工具 `/studio/metrics?tab=evaluation`，普通来源复核无需先配置模型或导入 JSON。
质量复核的模型对照由 `QualityReviewRunsService` 固定案例版本、指纹与匿名 A/B 分配，
通过既有 JobStore/Worker 执行一次有界任务；GET 只查询，不恢复收费工作。
每臂在真实 Provider 的 HTTP/CLI 超时边界内执行，无隐式回退；人工评分追加保存，成功案例全部评分后揭盲。
`quality_review_runs_store.py` 保存审计状态，队列与租约仍归共享 JobStore。
受管素材通过 `quality_review_sources.py` 校验文件哈希并复用原页渲染器；未核验摘录只作为声明。

教学媒体固定引用已审核且发布的教程版本及原句。分镜修订创建新版本，旧视频、字幕及来源快照保留；
正文与归属信息先做画幅预检，复杂公式明确要求人工改写，不静默删除符号。
配音复用 Azure/Qwen 边界并记录实际模型；渲染使用受控 SVG 数据，经 CairoSVG 和 FFmpeg
产生固定尺寸视频、轻量平移缩放及 VTT 侧车字幕。任务通过现有 Worker 的租约、取消、超时和重试边界执行。
时长、字幕、音视频流和来源检查均通过后仍须教师审校，学生只读取符合分发范围的已发布投影。
观看视频不改变学习证据。FFmpeg/Cairo/CJK 字体属于 API 与 Worker 的运行依赖。

语音面板从课程播放器取得当前已发布内容块。录音可回放，转写支持显式配置的本地离线 Whisper、
兼容云 API、浏览器识别和手动输入；低置信度或未知置信度均保留并要求确认。
服务端绑定 learnerId 与恢复凭据哈希，响应按转写版本和 generation 条件提交，取消后旧响应不能覆盖当前步骤。
音频只在有界转写中临时保存；持久化文本与辅导会话，不将未确认转写、口头追问或观看次数写入作答/掌握度。
浏览器录音、转写服务和 TTS 的可用性分别处理，缺能力时提供可见回退。

## 错题录入与确认

```text
浏览器选择或拍摄单张图片
  → Canvas 按学生选择裁切
  → POST /api/mistakes/import
  → 原图写入 data/mistakes/{mistakeId}
  → 复用 MinerU OCR 与结构化题目生成
  → mistake_items 保存题目快照和运行信息（待确认）
  → 学生修正题干、学段、章节、知识点和原答案
  → 可选填写学生自评错误原因并 PATCH 确认（待掌握）
```

错题域使用独立 `MistakeStore` 和 SQLAlchemy metadata，避免继续扩张应用组合 `AppStore`。它与教材域
共享数据库引擎和数据根目录，但没有把错题生命周期耦合到教材批次表。确认后的错题可以创建唯一
辅导线程。完成陪练后，独立的 `VariationStore` 保存唯一验证题和结构化作答，避免自由对话被误算为掌握证据。
`error_reason` 的语义是学生自评归因；陪练首轮的学生输入由模型提出 `misconception`，其中
`category` 与证据、置信度一起经过既有门禁。陪练路由只在 `needsConfirmation=false` 时把
`category`/`confidence` 写入 `ai_error_reason`/`ai_error_reason_confidence`，否则保留既有 AI 判断。
变式策略优先使用本轮通过门禁的 AI 归因，其次使用学生自评，最后仅在策略选择时回退 `unknown`；
该来源记录在 `errorStrategy.source`，便于回放审计。前端在学生完成或跳过自评后，才把线程中最后一条可信 AI 归因与学生自评并列展示；
两者都没有时不渲染对照区块。每次验证提交先追加 `variation_attempts`，再更新同一道题的最新状态投影；答错时允许修正但不覆盖原证据。
答对一次时 `MistakeStore` 只负责执行明确的 `unmastered → mastered` 状态转换。前端据此将题目分到错题本或进阶本，不保存第二份题目副本。
掌握转换成功后，`ReviewStore.schedule` 按题目/知识点的 versioned policy 以该次作答时间为锚点幂等创建带
`scheduleVersion`、`sequenceNo`、`profile` 和 `triggerEvidenceRef` 的任务；重排时以 `supersededAt` 标记旧任务，
不假定固定三任务。缺少策略元数据时使用 `unknown:legacy` 的 legacy 1/3/7 天兼容行为。复习任务保存自己的题目
快照、答案和确定性判题证据，不参与首次掌握连续计数；复习作答的响应和后续读取都会带上 `evaluationEvidence`；`/api/mistakes/{mistakeId}/evidence` 汇总错误原因、策略、验证证据和复习任务，
`/api/progress` 只从服务端证据实时聚合验证正确率、复习完成率和发布版本内同知识点再错率。

## 有状态单题陪练

```mermaid
sequenceDiagram
  participant UI as MistakeTutor
  participant API as Tutoring Router
  participant Check as Deterministic Evaluator
  participant Tutor as StatefulTutor
  participant Audit as RunSnapshot
  participant DB as PostgreSQL

  UI->>API: 创建或恢复 mistake thread
  API->>DB: 读取阶段、摘要和有限消息
  UI->>API: 提交文字或结构化答案
  API->>Tutor: 当前线程 + 错题快照 + 最近消息
  API->>Audit: 冻结 Tutor 配置并记录 runId
  Tutor->>Check: 复用 TutorEngine 确定性判题
  Check-->>Tutor: correct / partial / incorrect
  Tutor->>Tutor: 生成解释并计算下一阶段
  Tutor-->>API: 归一化 misconception（含门禁结果）
  API->>DB: 仅持久化通过门禁的 AI 归因
  Tutor->>DB: 同一事务保存学生和助手消息
  API->>Audit: 收敛 succeeded/failed 与无内容摘要
  DB-->>UI: 新阶段、回复和结构化 action
```

状态转换由代码控制，而不是交给模型自由决定：

```mermaid
stateDiagram-v2
  [*] --> diagnose
  diagnose --> explain: 错误或需要诊断
  diagnose --> practice: 回答正确
  explain --> explain: 仍错误 / 请求提示
  explain --> practice: 回答正确
  practice --> explain: 回答错误
  practice --> verify: 回答正确
  verify --> verify: 阶段三终点
```

阶段三不会写入 `mastered`。阶段四必须生成不同变式并连续验证正确后，才能更新掌握状态。

```mermaid
erDiagram
  mistake_items ||--|| tutor_threads : "one confirmed mistake"
  tutor_threads ||--o{ tutor_messages : "bounded history"
```

线程摘要最多保留 2,000 个字符；模型提示只包含摘要尾部、最近六条消息以及当前错题信息。数据库可
保留更多审计消息，但读取 API 默认最多返回 40 条，避免页面和模型上下文无限增长。

## 连续学习入口与整本教材续做

`GET /api/learning/next` 将班级作业进度、错题阶段和到期复习按固定顺序投影为下一项，不创建学习会话、验证题或复习任务，也不调用模型。学生明确点击开始后，`POST /api/learning/next/start` 才能准备或恢复到期复习题；作业、订正和其他练习继续复用既有页面与提交接口。

整本教材任务只在教师针对已完成识别的教材显式选择“整本”后创建。`WholeBookService` 把最多 1000 个物理页切为最多 34 个、每批不超过 30 页的批次，调用现有来源准备和课件自动制作服务；773 页教材为 26 批，每批生成课件页上限为 45 页。Worker 注册表通过 `add_whole_book_completion_hooks` 包装现有来源/课件任务，阶段完成后追加幂等续做任务。暂停、继续和来源变化沿用持久 Job Store 状态；已发布或人工编辑内容保持原样。该链路不替代试卷生产路径。

## 页面初始化

根路径显示角色导航；`/learn` 通过 `useStudentTodayQueue` 读取作业、练习、错题和复习队列，
不加载模型/OCR 等生产配置。进入 `/studio` 后，上传页首次加载时并行调用：

1. `GET /api/models`：探测 Ollama 模型并返回可用生成方式。目录同时携带能力元数据（`modelDetails`：角色、embeddings/json-schema/vision/math/long-context 能力标签、上下文上限、延迟与成本级别、回退建议）和轻量健康状态（连续失败计数 + 最近失败原因，成功即复位）；健康只影响候选筛选，绝不覆盖已开始运行的 `RunSnapshot`。
2. `GET /api/ocr`：探测 MinerU，计算 `auto` 实际使用的解析器。
3. `GET /api/library`：从 PostgreSQL 恢复已完成教材。

模型和 OCR 选择目前仍写入当前 FastAPI 进程的全局运行时，不按用户或教材隔离；联网使用时应由教师统一管理运行时。

## 本机演示与受保护身份

Compose 默认绑定回环地址并以 `AUTH_MODE=demo` 启动，适合可信的本机演示数据，不提供独立学生设备的身份隔离。
显式配置 `AUTH_MODE=protected`、至少 32 字符的 `TEACHER_BOOTSTRAP_SECRET` 和 HTTPS Secure Cookie 后，API
才启用服务端会话鉴权。教师用 bootstrap secret 建立会话并签发一次性、限时学生邀请；API 只保存 opaque token
的 SHA-256 哈希，Cookie 为 HttpOnly、SameSite=Strict、受保护模式要求 Secure。会话可过期或撤销，教师和学生的
角色由服务端会话解析；学生资源读取同时检查资源所属 learnerId，客户端传入的 learnerId 不能变更身份。跨站来源
写请求被拒绝。学生只可查看、取消或重试本人错题图片导入任务；任务状态投影隐藏 worker 错误和运行信息。学习漏斗按会话 learnerId 汇总。
迁移 `0014_protected_sessions` 校准会话角色约束和索引；`0015_tutor_turn_idempotency` 确保辅导提交回放表与索引存在；回滚到旧版本前须先切回可信本机演示并撤下外部入口。
保护模式的邀请签发不是账号找回或多租户系统，教师 bootstrap 凭据应由部署环境安全管理。

## 单页导入

`POST /api/textbook/import` 是快速体验路径：

```text
浏览器校验文件（最大 10 MB）
  → FastAPI 读取内容
  → 手工原文优先，否则使用 MinerU / PDF 文字层
  → 生成一道题、四步讲解和三层引导卡
  → 返回 QuestionPayload
```

该路径不持久化原文件，也不执行完整 PDF 路径中的来源绑定、统一模型审校和质量门禁。

## 整本 PDF 导入

完整 PDF 使用可续传路径：

1. 浏览器检查 `%PDF-` 和 `%%EOF`，文件最大 500 MB。
2. `POST /api/uploads/init` 创建任务和资源目录。
3. 浏览器按 5 MB 调用分块上传接口，暂停后只补传缺失块。
4. `POST /api/uploads/{uploadId}/complete` 使用幂等键创建 `queued` 任务，快速返回 `202 + jobId`。
5. 独立 Worker 领取租约后合并文件并校验大小、SHA-256 和页数；随后每 5 页规划一个批次，删除已合并分块并保留 `source.pdf`。
6. 首批先读取每页文字层和图片数量，计算扫描、公式和图形信号；电子文本页默认走 pypdf，扫描页、公式页
   或含“如图/左视图/展开图”等视觉提示的页面优先走 MinerU。
7. 自动模式下，pypdf 页面先经过页面质量门禁；空文字、疑似扫描或内容损坏的页段局部升级到 MinerU。
   显式选择 pypdf 时不偷偷升级，显式选择 MinerU 时按连续页段执行。Provider 不可用时保留回退原因，
   不把“识别成功”伪装成高质量结果。
8. 每个 Provider 页段按 PDF 内容哈希、起止页、Provider 和流水线版本生成缓存键，缓存 Markdown、图片 URL
   和运行元数据；重复处理默认命中缓存，只有“刷新 OCR 重生成”才跳过缓存。
9. 将 Markdown 按题号切分，合并跨页续题，截断答案/解析章节，并把题号、页码和图片引用绑定到稳定的
   `sourceQuestionKey`。上传完成任务默认自动执行整卷流水线；已有预览任务也可以显式触发整卷任务，每批最多扩展到
   20 题，避免一次模型调用过大。
10. 每道题进入独立生成循环：结构化生成 → 来源绑定 → 审核 → 确定性规范化 → 内容块重建 → 质量门禁。
    质量失败时只携带当前题的错误证据重试，最多额外重试 1 次；最终仍失败的题目保留给工作台诊断并隔离，
    不进入学生可见发布。
11. 批次结果写入课程文档、题目当前视图和 revision 审计链；任务成功时保存结果，失败时保存结构化错误。
12. 前端每 800 ms 查询 `/api/jobs/{jobId}` 与上传领域状态，分别展示多个文件的任务进度；后续批次也通过 `202` 任务执行。
13. 上传完成任务会在首批校验后继续调用整卷编排；也可调用 `POST /api/uploads/{uploadId}/full-paper` 恢复或补跑整卷生成。服务端最多处理 50 页、100 道题，
    运维可通过 `DOTTY_MAX_FULL_PAPER_PAGES`、`DOTTY_MAX_FULL_PAPER_QUESTIONS` 进一步降低上限，但不能突破硬限制。
    每批复用 OCR 缓存和 `process_batch`，成功批次由稳定 `sourceQuestionKey` 持久化；Worker 重试跳过已成功批次，单批异常记录在
    `summary.batches` 后继续。`totalBatches`、`processedBatches`、`succeededBatches`、`failedBatches`、
    `quarantinedQuestions`、`skippedBatches`、`questionCount` 和 `limitReached` 组成可恢复结果汇总。整批重生成会替换
    题目当前视图并清除不再存在的旧题，但保留不可变 revision 审计链。批次循环带一个熔断：只识别三类系统性
    失败信号（API key 过期/配额耗尽、429 限流、上游超时，判据复用 `application/job_worker.py` 的
    `RETRYABLE_HTTP_STATUS_CODES` 状态码集合，不可用时退回错误文案关键词；纯文本里的数字只在明确的
    HTTP 措辞（如 `HTTP 429`、`status_code=401`）中当作状态码，题号/页码不会被误判成认证或限流故障），连续命中默认 3 次
    （`DOTTY_SYSTEMIC_FAILURE_HALT_THRESHOLD`）就把 `summary.haltedEarly`/`haltReason` 置位并停止剩余批次，
    不再逐题磨到失败；已经成功或跳过的批次不受影响，其他业务失败（OCR 解析、质量不达标等）仍按原样逐题
    记录、不计入熔断。

取消采用协作式边界：排队任务直接收敛为 `cancelled`，运行任务设置 `cancel_requested`，应用服务在合并、OCR
和题目循环的安全点终止。Worker 必须持有有效租约且任务未进入终态才可提交成功或失败，避免取消与完成竞态下由旧执行者覆盖新结果；已完成的 OCR/模型副作用不回滚。

## 运行治理的当前边界与目标

当前系统已经具备统一模型适配、OCR 页面路由、不可变运行快照、PostgreSQL `background_jobs`、单 Worker、
领域状态机、结构化日志和请求 ID。PDF 完成与批次处理已经脱离 HTTP 请求；它是模块化单体中的可恢复任务，
不是 Redis 队列、分布式调度平台或 Agent 编排框架。

环境依赖（MinerU、pypdf、Ollama、Codex CLI、Azure Speech、Qwen3-TTS、PostgreSQL）也有一次性自检：
`apps/api/dependency_preflight.py` 逐项探测，任何一项检查内部异常都被收敛成 `{key, label, ok, detail,
optional}` 失败记录而不是向上抛出；整体 `ok` 只看非 optional 项（当前只有 pypdf 和 PostgreSQL 没有等价
回退路径，标记为必需）。只读端点 `GET /api/system/dependency-preflight`
（`apps/api/routers/dependency_preflight_routes.py`，`response_model=DependencyPreflightReport`）暴露
同一份报告。这条检查的是**环境**能否跑通，和检查页面**内容**的 `ocr_preflight.py` 是两件事，两者复用
同一套报告结构但不合并。内容生产端 `/studio/dependency-preflight`（`DependencyPreflightApp.tsx`）提供
对应的自检页，入口在 `/studio` 首屏顶栏，学生端不可见。

下一阶段按以下最小边界演进：

- **Run Snapshot**：运行开始时固定生成模型、审核模型、OCR、提示词、Schema 和校验器版本；后续切换只
  影响新运行。
- **Run Events**：使用 `run_id` 串联 OCR 路由、局部重试、生成、审校、隔离、发布和结束事件。
- **PostgreSQL Job Store（已完成）**：使用独立任务表和单个 Worker 执行 PDF/OCR/批量生成，HTTP 返回
  `202 + jobId`；支持幂等、取消、有限重试和租约恢复，不预先引入 Redis。
- **离线评测**：`evaluation.replay` 无模型重放确定性语料；`evaluation.judge_cli` 按需调用独立审核模型。
  Judge 报告固定记录语料版本、样本哈希、审核模型/Prompt 版本、每样本成功率/耗时/逻辑调用数/Provider
  实际尝试数/token/Schema 降级，以及聚合 `judgeMetrics`。`evaluation.compare` 对确定性报告做结构回归，
  对 Judge 报告只比较配置一致时的共同成功样本配对评分；评分变化不自动阻断。测试不依赖真实模型调用。
- **轻量 Model Gateway（已完成）**：现有 Runtime 在每次结构化调用前构造内容无关的 `ModelRequest`
  （任务、请求 Provider/Model、超时、回退许可和 Schema 摘要），并用 `ModelResult` 统一实际
  Provider/Model、耗时、错误和 usage；随后适配为兼容的 `modelRun`。Prompt 与模型 output 不进入这两个
  持久化元数据块，也没有新增独立服务或隐式跨 Provider 回退。异步队列与熔断取舍见 [ADR-004](adr/004-postgres-job-store-and-circuit-breaker.md)。

## OCR 到题目：一条请求的实际流水线

下面的流程描述的是 `TextbookProcessingService` 和 `question_processing` 当前真正执行的顺序。它把“识别”
与“出题”拆成两个边界：OCR 只负责还原来源，模型只负责提出候选结构，最终能否发布由确定性门禁决定。

```mermaid
flowchart TD
  A[PDF source.pdf] --> B[读取页数与 PDF 校验]
  B --> C[按 5 页规划 batch]
  C --> D[逐页读取文字层 / 图片数量]
  D --> E[probe_page 页面信号]
  E --> F{选择 Provider}
  F -->|电子文本| G[pypdf 文字层]
  F -->|扫描 / 公式 / 图形页| H[MinerU 页段 OCR]
  G --> I[页面质量门禁]
  H --> I
  I -->|需要升级且 auto| H
  I --> J[内容寻址 OCR 缓存]
  J --> K[版面章节识别 + 题块语义切分]
  K --> L[跳过考试说明 / 跨页合并 / 答案区截断 / 图片绑定]
  L --> M[ExamIR / QuestionIR：边界与来源证据]
  M --> N[原题结构抽取：不求解、不补题]
  N --> O[独立求解：答案与判题契约]
  O --> P[独立核验：冲突与待审核]
  P --> Q[教学脚本：四步讲解与三张提示卡]
  Q --> R[统一审核模型：文字 + 题图]
  R --> S[重新绑定来源图片]
  S --> T[公式、选项、contentBlocks 规范化]
  T --> U[题目质量门禁]
  U -->|ready| V[保存 lesson + question revision]
  U -->|needs_review| W{还有有限重试?}
  W -->|是| N[重新执行当前题的阶段编排]
  W -->|否| X[隔离题目，不发布]
```

### 1. 页面路由与 OCR

`apps/api/ocr_pipeline.py` 只做低成本决策，不直接启动 OCR。`probe_page` 根据文字长度、PDF 图片数量、
公式命令和图形提示计算页面信号：

- `pypdf`：电子文本且没有明显公式/图形依赖时，速度快，输出文字层。
- `MinerU`：扫描页、公式页、图形页或视觉提示明显时，输出 Markdown、LaTeX 和图片资源。
- `auto`：先用 pypdf 预检，质量状态为 `retry` 时只升级失败页段；不会重新处理整本 PDF。
- `ocr_preflight.classify_page` 在路由前对每页做互斥主类别分类（空白/出版信息/公式密集/图文混排/
  疑似题目/无图纯文字），逐页携带命中原因随 `pageRoutes` 持久化，批次聚合写入 `ocrRun.preflight`
  脏页摘要。预检参与路由的位置只有一处：空白页（无文字层且无图片对象）在 auto 模式跳过 MinerU
  升级——扫描页绝不误跳过。预检不删除任何页面，质量门禁和局部重试不变。

`apps/api/textbook_ocr_pipeline.py` 再把相邻且 Provider 相同的页面合并成连续 span，调用
`OcrResultCache` 保存结果。缓存命中仍会返回 `pageRoutes`、`quality`、`retries` 和 `spans`，因此页面能够解释
“为什么使用这个 Provider”，而不是只返回一段不可追踪的 Markdown。

### 2. 从 Markdown 到稳定题块

`apps/api/domain/questions/source.py` 负责题源切分。它采用“版面信号优先、语义黑名单兜底、题号白名单落块”的
两阶段策略：

1. 先匹配“选择题/填空题/解答题”等章节标题；标题中的空格和 OCR 换行会被容忍，例如“一 、 选\n择 题”。
2. 章节标题缺失或落在上一页时，对题号候选块检查“注意事项、准考证、答题卡、考试时间、涂黑”等考试说明信号，
   跳过说明块后再开始切题；题号重复不能作为去重依据，因为说明和真实第 1 题都可能使用 `1.`。
3. 只把题号行作为候选起点；相邻同号跨页内容会合并，图片引用按来源顺序去重；遇到答案、解析或答案章节会截断。

`apps/api/domain/questions/pipeline.py` 还会在模型调用后的统一质量门禁中再次检查题源。疑似考试说明的来源即使被
模型包装成合法 JSON，也会以 `needs_review` 隔离，不进入学生可见发布。`limited_question_sources` 继续限制单批最多
5 题，避免一次模型请求过大。

这条边界不是只依赖提示词：提示词负责约束模型，确定性切分负责降低误切，发布门禁负责最后兜底。这样 OCR 变形、
分页丢标题或模型误解时，都会留下可解释的失败证据。

处理服务会为每个题块保留：

- `sourceQuestionKey`：批次、题号和索引组成的稳定定位键；
- OCR 原始题块和 `sourceHash`；
- 页码范围、OCR Provider、缓存键和图片引用；
- `sourceArtifactUrl`、`promptArtifactUrl`，方便在内容生产端查看原文和送给模型的提示。

题目切分规则有独立版本号（当前为 `question-segmentation-v4`）。已生成的 `source.md`、`model-prompt.md` 和题目
revision 是不可变证据；规则修复不会偷偷改写历史产物，必须通过“刷新 OCR/重新生成”创建新 revision。这能区分
“代码已修复但页面仍展示旧结果”和“新运行再次误切”两类问题，也便于回放同一份 OCR 输入。人工编辑
（`PATCH .../questions/{sourceQuestionKey}`）遵守同一条规则：编辑结果同样只会追加一条新 revision
（`revisionSource=manual_edit`），不会覆盖旧的；回滚（`.../revisions/{revisionId}/activate`）也不追加新
revision，只移动"当前展示版本"这个指针，历史证据链条完整保留。

这里的“切题”不是单纯的正则分割：题型章节标题允许 OCR 空格/换行；标题缺失时先用考试说明语义黑名单跳过
“注意事项、准考证、答题卡、涂黑”等前置块，再以题号白名单创建候选题。模型生成前后的门禁都保留这条来源边界。
这样做是业界常用的“版面分区 + 文档分类 + 结构化校验”组合，能避免把看似合法的考试说明 JSON 当成题目。

### 3. IR、分阶段生成、统一审核与确定性修复

```text
题块 + 来源图片
  → ExamIR/QuestionIR 保存题号、原始块、页码、sourceBlockIds 和 visualAssetIds
  → 原题抽取模型只输出题型、选项、条件和小问，不输出答案
  → 独立求解模型只接收 QuestionIR，输出答案、空格/数值/画线判题契约
  → 独立核验模型检查题干完整性、选项对齐和公式/单位冲突，只如实抄录来源答案原文
  → answer_solver.py 用确定性符号等价（sympy 兜底）核对求解结论与来源答案是否一致，
    得到 solverAgreement——这一步不再由模型自证
  → 教学脚本模型只接收 QuestionIR + SolutionIR，输出四步讲解和三张引导卡
  → 确定性校验占位符数量与顺序，再恢复原始图片引用
  → attach_question_source 绑定题号、页码、题干图和选项图
  → 统一审核模型检查文字、公式、单位、讲解，以及题干图/选项图的归属和事实
  → 审核后再次绑定来源图片，防止模型删除图片或把文件名写进正文
  → 确定性规范化：公式命令、选项标签、图片顺序、contentBlocks
 → 质量门禁：题号、选项数量、答案泄漏、图片归属、公式环境和语义冲突
```

四个生成阶段与审核模型之间的职责是严格分开的：抽取模型可以提出结构候选，但不能覆盖 OCR 来源事实；求解模型
不能改写 QuestionIR；脚本模型不能改写题目或答案。核验冲突或来源不足时，题目进入 `needs_review`，不会用默认
答案掩盖失败。`modelRun.stages` 保留各阶段的 provider、model 和回退状态，`sourceProvenance` 保留题目级
页码、OCR 块 ID、图片 ID、置信度和诊断。

显式使用 `MODEL_PROVIDER=mock` 的整卷演示会保留 OCR 来源题干并生成 `modelRun.synthetic=true` 的来源预览；答案和讲解不冒充模型产物，质量状态固定为 `needs_review`，发布前需要人工确认。真实 Provider 的调用错误仍按原有失败/隔离流程处理。

`verification.solverAgreement` 是确定性程序算出来的，不是模型自我断言的布尔值：`answer_solver.py` 把
求解阶段的答案（`answerSpec.expected`/`correctAnswer`）与核验阶段抄录的来源答案文本做标量或显式解集的
符号等价判等（文本/数值容差 → sympy 符号化简，只判等价、不解方程），得到 agree/disagree/undecidable 三态。
解集只拆花括号、顶层“或/or/分号”以及同一变量重复赋值的逗号；坐标、区间和函数参数内部逗号不拆，元素按
集合语义去重并一一匹配。三态而不是
两态的原因是核验阶段面对的多数是几何证明、开放题——CAS 判不了是常态，必须能区分"判不了"和"判定冲突"。
`disagree` 会把 `status` 强制改成 `conflict` 并要求人工复核（确定性证据的否决权）；`agree`/`undecidable`
都不会把模型给出的 `needs_review` 提升为 `verified`，因为核验阶段其余检查（题干完整性、选项对齐、单位）
仍然只能靠模型或人工，代码没有证据替它们背书——只做否决、不做提升。详细判定过程记录在
`verification.solverCheck`（status/method/solverVersion/比较的两段文本），供审校面板解释"为什么"。

文字审核和图片审核不是两个可独立选择的模型。`ReviewRuntime` 使用同一组
`REVIEW_PROVIDER`/`REVIEW_MODEL`，但在有图片时会产生独立的 `textModelRun` 和 `visionModelRun` 审计记录，
这样可以分别定位文字检查和视觉检查耗时，同时保证同一题的裁判模型一致。视觉冲突还会触发一次讲解复修；
复修仍使用同一个审核模型，不会悄悄切换到另一个模型。

质量门禁发现“来源只有 A-D、模型却生成 E”时，会暂时隐藏多余选项并标记 `needs_review`；这只是可逆的工作台
诊断修复，不代表题目通过。只有重新生成/修复后门禁为 `ready`，题目才允许送审或发布。

## 单题生成与审校

```text
OCR 题块 + 来源图片
  → ExamIR/QuestionIR 固化题号、题干边界、块 ID、页码和图片 ID
  → 生成模型前将 Markdown 图片引用替换为 `⟦IMG_N⟧` 占位符
  → extraction 按 JSON Schema 输出候选结构，不输出答案或教案
  → solving 只根据 QuestionIR 输出答案契约
  → verification 独立检查题干完整性、选项对齐和公式/单位冲突；solverAgreement 由
    answer_solver.py 做确定性符号等价判等，不是模型自我断言
  → tutor-script 只在题目结构稳定后输出 4 步/3 卡
  → 确定性校验占位符数量与顺序，再恢复原始图片引用
  → attach_question_source 绑定来源
  → 同一个审核模型以相同占位符执行文字审核；有图片时继续执行视觉审核
  → 审校返回后再次校验并恢复图片引用
  → 审核后再次绑定来源，避免模型改坏图片归属
  → 确定性修复公式、`(A)`/`A.` 等选项标记和图片结构
  → 构建 contentBlocks
  → 质量门禁校验来源、图片顺序、选项、公式命令和单位语义
  → 失败时携带校验错误仅重跑当前题对应阶段（最多额外 1 次）
  → 通过后写入 PostgreSQL 和 revision 审计链；失败则隔离
```

质量门禁发现错误时会把 `publicationStatus` 标记为 `needs_review`，流水线使用同一份 OCR 来源和题图
局部重试，不重复处理整本 PDF。模型或审校服务不可用时立即熔断，避免把网络超时放大为多次等待。
重试后仍失败的候选题会被隔离；发布接口自动发布其余合格题。若整份试卷没有任何合格题，则保持
`in_review` 并返回结构化错误，同时记录 `publication.quality.blocked` 供开发排查。

模型输出不是最终真相。即使第一遍生成使用能力较强的模型，后续审校仍可能把正确的 `\%`、摄氏度等
LaTeX 改写成 KaTeX 不支持的字面命令。因此流水线在所有模型之后执行确定性规范化，并把“题干使用百分比、
选项却全部是温度值”这类无法安全猜测的冲突标记为 `needs_review`，而不是静默改题或发布。

生成模型和统一审核模型是两个独立进程级 Runtime。工作台分别调用 `/api/models/select` 和
`/api/review-models/select`；切换审核模型不会改变 Help 或题目生成模型。整套重新审核不会直接改写旧
`lesson_documents`，而是让处理服务以 transient 模式重新运行来源批次，再用新题目 ID 创建下一版
`lesson_publications`。旧版、学习会话和作答记录因此仍能回放和回滚。

## 后续批次与重新生成

- 下一题已经在前端题库时只切换本地状态。
- 到达未处理批次时，前端按需调用批次处理接口。
- 后续批次会额外读取前一页，补齐跨页题干。
- 已有匹配 PDF 内容哈希、页范围和 Provider 版本的 OCR 结果时复用缓存；升级 Provider 后自动使用新缓存键。
- `force=true` 会跳过已保存题目并重新调用生成/审核流水线；OCR 中间结果仍按内容哈希复用，避免重复解析 PDF。
  每次成功生成都会获得新的题目修订 ID，但 `sourceQuestionKey` 保持稳定，便于批次定位和历史版本追踪。
- 内容生产工作台的“修复本题”调用 `/api/uploads/{uploadId}/questions/{sourceQuestionKey}/regenerate`，只重跑当前题的生成、审校和质量门禁，默认复用 OCR 缓存；同批其它题目和排序不变。
- 当页面本身疑似识别错误时，内容生产者可使用“刷新 OCR 重生成”或在批次接口传 `refreshOcr=true`。这是显式的整批 OCR 刷新操作，不会让每次单题修复都重复运行 MinerU。
- 图片绑定在审核后再次依据 OCR 原始引用顺序重建。对于“题干图 + A-D 四张选项图”，四张选项图会写入
  `optionImageUrls` 和 options 内容块，模型误写的 `images/...` 文件名不会泄漏到学生页面；当前数据必须以
  `contentBlocks`、`imageUrls` 和 `optionImageUrls` 为图片事实来源。
- 题干里的图片引用清理对**每一道题**生效，而不只是 A-D 图片选择题。清理发生在
  `apply_question_quality_gate()` 内、构建 `contentBlocks` 之前；`build_question_content_blocks()`
  和 `replace_question_prompt()`（错题确认改写题干）必须使用同一个解析入口 `_prompt_content_blocks()`。
  两条路径各自实现一套解析规则，正是图片路径和表格标签反复以文字形式泄漏到学生页面的原因。
- 题干图按其在题干中出现的位置就地渲染，而不是整批贴在文字之后。清理图片引用时会同时记录
  每张图在清理后文本中的偏移（`extract_image_placements`），内容块据此在原位插入 `image` 块。
  只有当记录到的位置覆盖全部题干图、且顺序与 OCR 来源一致时才启用；任何不一致都回退到整批追加，
  宁可版式不理想也不要把图放到错误位置。生成和文字审校模型看到的是 `⟦IMG_N⟧` 占位符，返回后
  才恢复为原始 Markdown；占位符丢失或乱序会被质量门禁标记为 `needs_review`。
- MinerU 会把统计表输出成原始 `<table>` HTML。这类内容由后端用标准库 `html.parser` 解析成结构化
  `table` 内容块，并保留在题干中的原始位置；前端只渲染结构化块，不做 HTML 解析。
  `prompt` 字段仍保留原始 OCR 文本作为来源审计事实，只有 `contentBlocks` 会渲染给学生。
- PDF 中的几何线框图、统计图等矢量对象不一定能被 `pypdf` 或 MinerU 当作图片提取。页面文字出现
  “如图/左视图/转盘”等视觉提示且没有局部资源时，OCR 编排器会用 `pdftoppm` 渲染对应页，
  将渲染图放入题块并记录到 `ocrRun.imageUrls`；这是一张页面级兜底图，不伪造不存在的局部裁剪。
- 当 `content_list.json` 同时提供题号文字块与图片/图表的 `page_idx`、`bbox` 时，归属优先级为显式结构化/文本
  图注、独立题号 bbox、线性 Markdown fallback。bbox 会检查所有没有显式图注的结构化图片，即使图片已经被线性
  分配；高置信唯一候选会纠正旧绑定，候选接近、相对路径/同 basename 歧义、缺少独立题号 bbox 或 bbox 无效时移除
  旧绑定并保持未归属。`imageAttributionAudit` 向后兼容保留旧字段，同时记录 `previousQuestionNumber`、候选/分数、
  `selectedQuestionNumber`、`attributionSource` 和 `abstainReason`；任何 `needs_review` 都让整卷质量报告阻断继续生成。
  合并 text block 无法提供独立题号坐标时不使用整块 bbox 猜测。当前实现的 `.72` 最低分和 `.12` 候选间隔仍待真实
  纯位置坏样本回放校准；仓库没有已确认的纯位置真实坏样本，因此不宣称已根治该类语料。

### 多小问答案边界

模型输出中的 `subQuestions` 是可选结构；每个小问有稳定 `id`、题型、独立 prompt 和 `evaluation.mode`。
`deterministic` 小问携带自己的 `answerSpec`/答案字段并复用统一判题器，`tutor` 小问只保留学生作答和陪练上下文。
质量门禁拒绝“检测到多小问但缺少结构”以及父题答案与小问答案并存的载荷。前端按小问维护答案映射，后端返回
逐小问状态；`evaluationSummary.masteryEligible` 是本轮可解释摘要，掌握度投影不信任客户端字段，而是从已发布题目
契约重新判断 tutor-only 边界。确定性小问的正确和错误都保留为学习证据，含 tutor 小问的整题不进入 mastery。
- 前端快速预览模式最多展示 5 道题；整卷生成模式上限为 100 题（`FULL_PAPER_QUESTION_LIMIT`）。

## 学生作答与 Help

学生今日入口以“下一步需要做什么”为组织原则：未完成作业、待确认错题、到期复习和待订正错题
进入待办，已完成作业移到回看区，自由练习单独列出。`useStudentTodayQueue` 将作业、发布目录、
错题和复习进度的四路请求合成 learnerId 绑定快照；失败项留空，切换身份立即隐藏旧快照，
迟到响应不能覆盖新学生的数据。部分失败时保留成功内容并提示列表不完整，全部失败不展示空任务结论。
这些是本机身份选择的展示隔离，不构成登录授权。设计判断与消融证据见
[用户任务与消融审视](user-task-ablation.md)。

前端向 `POST /api/help` 提交学生文本、提示层级、作答模式和画线结果；多小问额外提交
`interactionResult.subQuestionAnswers`：

1. 多选题比较 `selectedOptions` 与 `correctAnswers` 的完整集合。
2. 填空题逐空比较文本、数值或公式答案，可配置 `tolerance` 和 `unit`。
3. 数值题使用 `answerSpec` 做数值容差或等价文本核对。
4. 判断题优先使用明确答案做确定性判题。
5. 画线题比较 `requiredConnections` 与学生连接集合。
6. 多小问逐项判定；开放性小问只生成陪练反馈，不产生客观正确分。
7. 其他题先检查学生等式是否与题干或标准步骤冲突。
8. 真实模型结合标准步骤、当前引导卡和学生输入生成下一步反馈。
9. 模型不可用时回退到已存三层引导卡，每次最多推进一级。

判定完成后，前端将作答、耗时、提示层级和判定写入当前互动试卷学习会话；符号判题返回 undecidable 时不包装成
deterministic incorrect，服务端拒绝用客户端自报结果写入确定性题目的学习证据；只有确定判定后才更新知识点掌握度，
并把 `incorrect` / `partial` 作答幂等写入个人错题本。前端在学习证据卡显示当前知识点分数与累计作答，
答错时给出错题本入口；离线记录补传后走相同自动归档逻辑。掌握度与判题护栏详见 [ADR-001](adr/001-knowledge-point-identity-and-mastery-v2.md) 与 [ADR-002](adr/002-deterministic-tutor-guardrails.md)。

## TTS 回退

```text
POST /api/tts
  → Azure 凭据完整：Azure Speech Neural
  → 否则尝试 Qwen3-TTS :8020
  → API 失败：浏览器 speechSynthesis(zh-CN)
```

`GET /api/tts/status` 返回当前可用 provider。浏览器回退发生在前端，不是后端音频服务。
受保护模式下，学生可调用文本上限 2,000 字符的 `POST /api/tts` 完成辅导朗读；状态探测和其它 TTS 管理路径仍要求教师会话。

## 持久化

- `upload_jobs.result_json` 保存上传任务和教材结果。
- `batch_questions.payload_json` 保存结构化题目和审校信息，是题目"当前展示版本"的唯一存储位置；
  `batch_questions.current_revision_id` 指向 `question_revisions` 里对应的那一条，人工编辑靠比较这个
  指针做乐观并发，回滚也只移动这个指针，绝不修改或删除 `question_revisions` 里的任何一行。
- `question_revisions` 是追加写入的题目修订链，`revision_source` 区分 `model_generated`（生成/重跑产生）
  和 `manual_edit`（人工编辑产生）；回滚不会在这张表里新增行。
- `guide_cards_json` 保存分层提示。
- `lesson_documents` 保存带版本的课程内容块。
- `learning_classes`、`class_memberships` 和 `assignments` 保存本地班级、学生名单和不可变发布版本指派；
  `assignment_plans` 保存教师确认前的脱敏分析草稿，`assignments.assignment_plan_id` 将正式作业绑定到唯一确认计划；
  `learning_sessions.assignment_id` 将学生学习会话绑定到具体作业，旧的自由练习会话允许为空。
- `learning_sessions.publication_id` 绑定整份互动试卷；`knowledge_points` 使用发布版本和规范化名称生成稳定
  `knowledge_point_id`，`exercise_attempts` 保存服务端解析出的题目归属，`mastery_states` 以
  `(learner_id, knowledge_point_id)` 为键保存 `raw_score`、`score`、`evidence_confidence`、`evidence_count`、
  `algorithm_version` 和 `computed_at` 等掌握度投影。重复作答仍保留在日志中，但派生时每个发布版本的每道题只
  取最新作答，因此离线乱序不会污染结果。
  `teacher_review_events` 追加保存教师对具体判定的复核/推翻和知识点掌握度覆盖；教师覆盖参与看板有效投影，
  但不会删除或改写原始作答、AI 判定或 mastery-v2 证据。

作业布置链路是 `POST /api/classes/{classId}/assignment-plans` → 教师审阅 →
`POST /api/classes/{classId}/assignments`。计划输入按班级成员聚合，掌握度按
`normalized_name` 形成临时 planningTopicKey；无证据学生计入 `notObserved`，不参与平均分。
模型只能表达/排序已存在的目标和 evidenceRef，非法 JSON、超时或虚构引用会回退确定性规则，且不会
直接创建 assignment。确认请求必须带 `planId`、`sourceFingerprint` 和提醒确认值；标题、截止日期可在
确认前修改，不会改变分析指纹。
- `mistake_items` 保存错题快照、学生原答案、章节知识点、学生自评 `error_reason`、通过门禁的 AI
  `ai_error_reason`/`ai_error_reason_confidence` 和确认状态；跳过自评不写入 `unknown`。
- `mistake_attributions` 保存 `self`/`ai`/`teacher` 的追加式归因、置信度、证据 JSON、模型版本和接受时间。
  历史列通过确定性主键只回填一次；`MistakeStore.confirm` 与 `update_ai_error_reason` 在同一事务内同时更新
  旧列和新表，读取旧 API 仍保持不变。
- `tutor_threads` 保存每道错题的当前阶段、摘要、提示层级和消息计数。
- `tutor_messages` 保存学生/助手消息、确定性判定、结构化动作和模型运行记录；内部 action 的 `runId`
  关联每轮 `tutor_turn` 运行快照，学生投影不返回该字段。
- `run_snapshots` 对陪练只保存版本化 Tutor 配置、阶段转换、判定、模型身份、工具决策计数和失败类型，
  不保存学生输入、模型回复或 Provider 原始错误。
- `variation_exercises` 保存验证题和最新答案状态；`variation_attempts` 追加保存每次验证作答、`EvaluationEvidence`、判定和时间，网络重试按 `attempt_id` 幂等。
- JSON 文档在 PostgreSQL 中使用 JSONB。
- `data/uploads/{uploadId}/source.pdf` 保存合并后的原 PDF。
- 批次资源目录保存 OCR Markdown、模型提示词和题图。
- `data/mistakes/{mistakeId}/` 保存错题原图和识别产生的题图。
- 内存中的任务和题目只作为读取缓存，未命中时从 PostgreSQL 恢复。

文件恢复默认关闭，`DOTTY_FILE_STORAGE_BACKEND=local` 继续使用现有 `DOTTY_DATA_DIR`。可选配置 Supabase 私有 Storage 后，API 与 Worker 通过共享的 `managed_file_objects` manifest 找到私有对象；每个文件按 4 MiB 切块，逐块读回校验后才登记完整清单。恢复时会再次校验块与整文件 SHA-256，缓存目录变化时重新落盘到当前实例的数据根目录。该边界覆盖教材原 PDF、上传分块、OCR 题图和学生错题照片/识别图；source.pdf 会在开始 OCR 和清理分块前持久化。路由与 Worker 仍执行原有上传、文件名、学生身份和来源指纹校验。

现有 500 MB PDF 上传上限不因对象存储变小；4 MiB 对象低于 Supabase 单对象 50 MB 限制。对象桶必须预先创建为私有，服务端密钥仅由 API/Worker 环境读取。`storage_migration.py inspect` 只读盘点，`migrate` 显式复制并可重复运行，不删除本机原文件。配置步骤、限制与恢复命令见[部署文档](deployment.md#可选私有-supabase-文件存储)。

### Schema 生命周期与隔离

数据库设计从本地文件/SQLite 快速开发到当前 PostgreSQL + Alembic 治理的完整演进记录见
[数据库设计与治理演进](database-evolution.md)。当前权威边界是：PostgreSQL 作为正式运行时唯一数据库，
Alembic 作为 schema 版本权威，SQLAlchemy metadata 只描述当前模型，业务进程不得执行 DDL。

正式入口是 `cd apps/api && uv run python -m persistence.migration_cli <command>`，可用命令为
`current`、`head`、`preflight`、`upgrade` 和 `verify`。`preflight`/`verify` 只读且输出不包含连接串；
PostgreSQL 的业务请求不会补表或加列。健康检查会在连接可用但 schema 落后时返回 `503` 和
`SCHEMA_OUT_OF_DATE`，并返回缺失外键、orphan count 以及按列/索引/外键分类的 `autoFixable`/`manualActionRequired`，避免业务查询先触发缺列 `500`。PostgreSQL 迁移添加
 assignment 外键前会拒绝非空 orphan 数据；schema 不完整时报告会保持 not-ready，并要求先完成正式迁移。
Docker Compose 使用一次性 `db-migrate` 服务执行相同的 Alembic upgrade；API 和 Worker 以
`service_completed_successfully` 依赖该服务，因此空库、旧库或迁移失败都不会绕过 schema 门禁。

每个 worktree/session 必须使用独立可写 PostgreSQL 数据库；测试使用独立
`DOTTY_TEST_POSTGRES_ADMIN_URL` 创建的一次性数据库。不要让多个 worktree 共享同一个可写开发库；迁移发布顺序为
`backup → preflight → upgrade → verify → deploy/restart`。

错题域的确定性判题与状态机边界详见 [ADR-002](adr/002-deterministic-tutor-guardrails.md)。

### 讲评清单、复习策略与实验边界（2026-09）

讲评清单从 `classroom_routes.py` 的独立 GET 端点进入 `LectureChecklistService`。服务只读取该班级、该作业的发布题目、成员、学习会话、作答、错题归因和教师复核事件：每个学生/题目保留最新作答，教师最新 `overturned` 事件只改变清单中的有效判定，不覆盖原始证据；缺少可用错因统一保留为 `unknown`。`limit` 约束为 1–50，输出按涉及学生数、错误率、原题顺序排序，并带 `evidenceRefs`、`attributionSource` 和对应的 `mistakeEvidenceRef`。前端 `LectureChecklistPanel` 只展示结果，不生成课堂时间表。

复习策略由无副作用的 `mastery_policy`/`review_scheduler` 计算。只有教师明确编辑的 `objectiveType`、`gateMode`、`policyVersion` 才能启用 typed policy；记忆和程序目标要求定量准确率与最少证据，概念和设计目标要求受约束 rubric 通过、置信度和非空证据引用。缺少可靠定性 evaluator 或 evidence 时保持 `needs_review`；答对可进入更长间隔，答错从重试间隔重新开始，`test_out` 表示达到策略末端。历史知识点缺少策略元数据时保持 `unknown:legacy` 的 legacy 1/3/7 天行为，不能把实验策略追溯写入旧证据。

错题后台导入使用同一 `background_jobs`/Worker：`/api/mistakes/import-jobs` 快速返回 job，前端通过通用 jobs 查询、取消和有限重试；取消是协作式安全点，不保证中断已经完成的 OCR/模型调用。学生端作答离线队列按 learner/publication/session 隔离，无法验证归属的旧记录进入 quarantine，不猜测迁移。移动端布局、画布键盘等价操作、归档对话框 Escape/焦点循环和术语表属于前端体验层，不改变后端判题语义。

评测与画像均保持实验边界：人工金标准校验器只把 `sourceKind=human` 且 annotator/reviewer 独立的 case 计入 50 条门槛，并拒绝少于 50 条、缺 reviewer、标注/复核同人、重复 ID 或覆盖不足；synthetic/public/fixture 不计入，仓库只提供少量明确的测试 fixture。Prefix probe 只读取离线 warm/cold/control fixture；只有 warm 阶段高于 cold/control 缓存基线的增量 `cacheHitTokens`，或 explicit 状态有官方 source，才能判支持。三阶段相同的 hidden baseline 不能证明应用前缀复用，缺增量证据时为 `unknown`/`inconclusive`。学习者画像是 feature-flag/shadow context，事实过期、冲突、跨 publication 或包含聊天/敏感字段时排除，不直接改变 mastery 或排期；工具执行仍是 shadow。

当前架构以仓库实际布局、本文件及 [docs/adr/](adr/) 中的架构决策记录为准，不再维护外部架构图，避免与代码脱节。
### 班级个性化作业 MVP

`POST /api/classes/{classId}/assignment-plans/{planId}/personalized` 复用 `AssignmentPlanningService` 的只读聚合上下文，
只把学科、学段、班级聚合 mastery/错因、目标、无身份 evidenceRefs 和来源题示例交给独立的 lesson-generation 契约。
模型必须一次返回 1–5 道带 `planningTopicKey + LESSON_SCHEMA` 的新题；服务端拒绝回退、复制来源题、不可确定判题、答案不完整或质量门禁失败。
通过后保存带 `sourcePlanId`、`sourcePublicationId`、`planningTopicKey`、证据引用和 schema/prompt 版本的 lesson，创建不同于来源的 published publication，
再保存一个可继续确认的 final plan。来源 plan 记录 final plan ID，重复请求不重复模型调用或 publication；确认阶段仍进入现有 `assignments` 事务。

### 内容平台提示词管理与版本溯源

内容生产工作台的 `/studio/prompts` 提供模板查看、草稿编辑、样例变量预览、版本比较、
发布和回滚。授课老师/学生页面不提供编辑入口。当前系统仍为匿名单用户 Demo，没有账号角色
系统；管理接口通过服务端配置的独立编辑/发布凭据区分能力，记录凭据角色而非个人身份。
评分标准只读，防止内容优化时同时改变衡量标准。

`apps/api/prompts/` 管理四个题目生成阶段、陪练稳定段/动态段和独立评测模板。
`catalog.json` 定义稳定标识、变量契约及 Git 基线版本，`templates/*.txt` 保存基线正文。
在线正文修订写入 `prompt_revisions`，只追加、不改写；`prompt_heads` 保存生效指针，
`prompt_release_events` 记录发布/回滚、前后修订和凭据角色。
首次访问归档 Git 基线，升级代码只归档新基线，不覆盖已发布在线版本。

`PromptStore` 负责持久化与发布事务：草稿须完成已保存版本的变量预览后才能发布；
发布使用行锁和 `expectedActiveRevisionId`，拒绝过期页面覆盖其他人的发布。
回滚只能指向基线或曾发布版本，不能绕过草稿预览。预览只验证替换契约，不调用模型，
不等于数学正确性或教学效果评测；发布者应先审查版本比较及教学内容。
`routers/prompt_routes.py` 校验内容凭据、请求契约和发布能力，禁止匿名访问及浏览器缓存。

启用内容凭据时，组合根配置 PostgreSQL 发布来源；生成、陪练、独立评测入口通过
`freeze_prompts` / `ContextVar` 固定单次任务的整套模板。API 和导入组合根的 Worker
读取同一发布指针，新任务生效，运行中的任务不会被发布打断；不同任务的快照互相隔离。
未启用内容管理时继续使用 Git 基线，无需额外数据库查询。

运行记录保留模板标识、版本和 SHA-256；`config.prompt` 仍为实际渲染输入的摘要。
阶段缓存继续包含渲染后的提示词、已选模板版本、模型和 Schema。旧产物局部复用保留
原模板身份，缺少身份时保持未知。内容预览中的版本链接按标识/版本/哈希定位归档正文，
未归档的历史版本明确提示无法恢复，不能冒充为当前版本。

上下文裁剪、JSON Schema、来源保真、确定性判题和发布质量门禁继续由业务代码维护。
在线变量预览不持久化变量或学生输入；正文应仅保存通用教学模板。审核、变式、个性化作业、
旧单阶段生成及评测专用讲解模板暂未迁移。维护与启用说明见 `apps/api/prompts/README.md`。


### 可选公网请求保护

app_factory 装配 public_protection.py 中的进程内保护，PUBLIC_PROTECTION_ENABLED 默认 false；
不替代角色、资源归属和会话验证。启用时，每客户端默认 120 次/60 秒普通请求，
6 次/60 秒及 60 次/24 小时模型工作请求，同时最多 2 个模型路由请求。
健康检查与 OPTIONS 豁免，普通 GET 读取不占模型工作额度。计数进程内保存，重启重置，
多副本与后台 Worker 不共享该并发限制。TRUST_PROXY_HEADERS 默认 false，仅可信代理后才启用。
Content-Length 超过 12 MiB 返回 413 REQUEST_TOO_LARGE，无效长度返回 400 INVALID_CONTENT_LENGTH；
无该头的流式请求需由网关限制。配额超限返回 429 PUBLIC_RATE_LIMITED，并发超限返回
429 MODEL_CONCURRENCY_LIMITED；429 包含 Retry-After，沿用标准 problem-details 和请求 ID。
认证与角色拒绝（401/403）同样经过请求限流、体积检查，并带请求 ID 与安全头；模型并发槽只在
请求已通过会话与角色检查、且确实要调用模型时才占用。教材讲解
`POST /api/courseware/{id}/source-search/explain` 计入模型工作额度，同一路由下的检索和证据预览不计。

### 教材互动课件与试卷分流

题目、章节和课件复用 `ocr_quality.formula_problems` 检查 OCR 公式的分隔符及花括号结构；
章节保存来源问题，发布时重验已有来源，课件在规划、审核和发布时检查选定页。
来源页 `formula_mismatch` 标记保存人工发现的语义错识，不能通过批准生成内容消除；需要修订来源再审核。
结构检查不推断正确答案、不改写 OCR，也不能自动发现格式正确的符号或数值替换。

教材上传保留原 PDF 和逐页来源，`MaterialCourseService` 经 `courseware.source.prepare`
创建来源章节。教师明确材料类型、已注册学科、完整教学页段和分发范围；不再自动制作前五章的旧讲解。
一本教材仍按 upload 归并，章节在其中管理；试卷和已有练习继续原题目/课程链路。

借鉴本地 OpenMAIC 的规划、确认、页面生成与播放边界，采用共享课件契约及英语/数学 profile。
`CoursewareService` 复用 ModelRuntime、PromptStore 和原页预览服务，先生成包含目标、课时、页面大纲与来源覆盖的规划，
默认自动模式经结构校验后创建逐页生成任务；手动模式仍可确认或修改规划。来源准备最多 80 页，自动制作/一次规划最多 30 页/80,000 个序列化字符；超限显式拒绝，不能静默节选后声称完整覆盖。
模型输出通过 `model_output.py` 转为严格 JSON 协议：模型传输中的 coverageMap 用有限字段条目列表，领域契约恢复为映射；对象关闭额外字段，生成规划按页面时长汇总环节和课时。已失败的规划可用新命令生成新版本，同一命令仍保持幂等。
页面内容按受限块渲染，不接受模型生成可执行脚本。教材原页资产标记 `source_page`；只有冻结来源中已保存合法 ChapterRegion 坐标的素材才生成 `source_image` 裁图，缺失坐标标记回退原因。

`CoursewareStore` 使用同一 PostgreSQL Engine：`courseware_records` 保存规划和课件 JSONB，
`courseware_publications` 保存不可变发布快照，`courseware_attempts` 保存按学习者/发布/命令幂等的可选互动。
迁移 `0023_courseware`、`0024_legacy_textbook_cleanup`、`0025_courseware_voice_context` 注册到唯一 schema 链；0025 为历史语音默认保留 chapter 来源并增加 courseware 标识，扩展媒体 science 约束。`0026_ai_reviews` 新增只追加的 `ai_reviews` 表保存 AI 初审与参考意见，降级不删除这些审计记录。
共享 Worker 用 job ID、worker ID、认领次数、实时租约和来源/规划/页面版本保护检查点；单页失败保留已完成页面，迟到执行不能覆盖教师修改。

页面编辑保留完整私有 DTO 中的句子/区域引用、作者属性和 ID。手动修改暂停自动流程并保留原发布；用户可选择预览后保存。结构校验与 AI 检查不等于独立人工内容复核。标为 source_excerpt 的文字必须与引用原页一致（允许 PDF 换行差异），翻译或改写应标为补充讲解。
模型输出边界将生成文字和活动中误报的 `teacher_authored` 归一为 `ai_supplement`；明确的教师编辑仍可保留教师署名。逐页提示词要求使用页面 ID 前缀，避免跨页标识冲突。单页重做从持久化 JSON 引用读取物理页，只向模型提供该页的冻结来源，保留其他页内容。
默认前端同时请求 `autoGenerate` / `autoPublish`。`CoursewareAutomationService` 通过 `courseware.automation` 后台任务衔接原页检查、单页修复与不可变发布。页面生成与后继任务在同一事务提交；关闭浏览器不影响制作。每页最多自动修复两次，生成提示包含具体检查意见，未变化页面与相同输入检查证据复用。检查必须覆盖全部引用原页图像；纯文字回退、来源阻断、修复耗尽或许可问题转为单个异常入口，不要求正常页面人工逐项确认。发布仍复用来源、结构、素材和许可门禁，默认私有，不扩大分发范围。

自动化状态保存在课件 JSON 的 `automation`，旧课件为 null。状态包括 `generating/checking/repairing/ready/needs_attention/paused`，另有逐页修复次数、说明和任务 ID。终止或失去租约的任务在读取时投影为异常，失败任务可通过原重试接口恢复，避免改写冻结输入版本。自动动作受实时租约、取消、章节锁、来源与文档版本保护；人工修改和审核优先，过期任务不能发布。自动完成记录为 `system:courseware-automation` / `automated_approve`，不冒充教师决定。制作中的任务不进入人工收件箱；未解决异常才出现。

短教材默认选择全文，唯一配置学科自动带入。未知材料在教材制作入口选择教材并生成即表达教材用途，去掉重复勾选，服务端仍拒绝已识别试卷；多学科仍需选择，长教材仍需限定页段。教学要求、手动规划、逐页修改和审核保留为可选入口。

详情页复用 `MaterialsHeader` 和既有课件播放器：管理预览保留内容、来源与翻页导航，独立授课页保留完整工具栏；草稿预览不创建发布或学习作答。详情按发布、制作、待处理和未发布状态展示操作，已发布版本提供直接授课入口；手动发布继续沿用现有事务与权限门禁，课堂/公开分发仍校验许可和署名，私有教程可以不先登记分发许可但学生无法读取私有发布。讲解不强制包含练习。

生成协议按当前冻结原页限制 revision、页码、句子、区域与素材 ID，仍保留生成后的来源校验。模型输出的页面建议时长合计不足十分钟时，按页面均匀补足现有课时下限并记录 `minimumTimingAdjusted`，原始输入不修改；手工编辑继续校验完整时长关系。Codex 子进程超时会停止整个进程组，错误不回显教材提示词。
教师播放投影提供讲稿与逐步揭晓；学生只读安全发布投影。页面状态按发布和角色/学习者隔离恢复，可选回答不影响原数学试卷掌握度。封面与普通页复用输入、检查表和活动状态；多选由公开的 selectionMode 控制，单填空接受 text 输入；开放作答保持 needs_review。桌面长页在课件区内滚动，环节和翻页导航保持可见。

旧错误教材产物经 `LegacyTextbookCleanupService` 和独立 CLI 精确撤回。
先写只含 ID、版本、环境与来源指纹的 manifest/恢复快照（POSIX `0600`；Windows 继承输出目录 ACL，文件仍同步落盘），阻止试卷、人工修改、发布或学生关联记录清理；
保留 upload 完成状态、PDF、OCR 和来源修订，以墓碑及精确 ID marker 隐藏旧章节/生成题目/讲解。
恢复只处理当前 manifest 拥有且内容未变的墓碑，递增版本，不重开取消任务。
清理先锁目标 upload 行 `FOR UPDATE` 再盘点；旧派生产物写路径通过共用 guard 先取 `FOR SHARE`
再检查 active marker。两侧按同一把行锁交接，不能单靠清理事务的隔离级别声称并发安全。英语真实样本接受后才运行数学代数/几何内容验收；新增 profile 的 smoke 不能视为全学科已支持。

## 前端组件与课件质量扩展

Bright 基础 token 独立在 `components/ui/tokens.css`，基础组件的低优先级样式在 `ui.css`。页面负责组合；教师工作台、课件媒体和发布读取各自使用 Hook。共享 Button/ButtonLink 保留原生操作和路由语义，Field 关联标签、提示与错误，Dialog 使用浏览器原生模态焦点与 Escape 行为。开发目录只在 DEV 注册，生产构建不包含目录。深色课堂播放器保留投影布局与独立颜色变量。

完整单元覆盖以当前来源修订的全部物理页为基准，列出缺原文、未规划、未生成、未审核、未发布页。`complete` 只表示工程覆盖交集满足；`qualityAcceptance` 始终要求教师验证。小页段、图像页 OCR 或结构测试均不表示整单元教学质量通过。异常公式保留原 OCR，加入来源不可读标记；客户端遗漏标记不能取消服务端复核门禁。

课件媒体固定 publication ID、来源修订、页 ID 与发布内容指纹。只将 text/formula/image caption/word cards 的公开讲解交给既有渲染和语音域；活动答案、教师笔记、揭晓步骤不会进入旁白或语音上下文。媒体仍经过原渲染、一致性检查、教师审校和发布链路，学生资产核验批准、关联、文件哈希与许可。语音会话明确区分 chapter/courseware，复用原能力令牌、学习者身份、恢复、确认和取消协议。

### 完整单元与评测准备

教师的 `courseware-completion` 读取当前不可变来源，在章节锁和同一事务下汇总可生成页、已有规划/任务及待审页。建议只将连续且未规划、未生成、来源可用的原页拆为最多 20 页的批次；来源缺失/空文本/阻断标记不进入建议。既有规划、生成中任务和旧来源的身份显式保留，读取不创建模型任务。前端只有章节来源与版本一致、确实无规划且服务端允许时才提供填表按钮；规划请求失败不会被当成不存在。

完整单元按批次增量补齐：章节仍只有一条规划记录，但以 `supplement` 新建规划时，已确认的规划连同其教学目标与课件 ID 转入 `retainedBatches`。`domain/courseware/batches.py` 统一判定“当前规划或保留批次”拥有的课件，读取、编辑、重做、发布、复核收件箱和生成任务回写都按此判定；保留课件的编辑与重做使用其批次冻结的目标。补齐范围不得与已规划、已生成、已发布或保留批次的原页重叠，编辑补齐规划也不能扩入保留页段。非补齐的新建规划仍整体替换，旧草稿不再可编辑，其未发布页重新成为缺口；已发布内容不受规划版本影响，始终计入覆盖且不会被建议重做。

AI 初审是教师审核前的建议层，不是审批者。教师发起后，`courseware.ai_review` 任务用任务快照里固定的审核模型（`REVIEW_PROVIDER`/`REVIEW_MODEL`）逐页对照被引用原页的文字与渲染图（渲染不可用时退回纯文字并标记 `textOnly`），按严格 schema 返回通过/存疑/不通过与可定位问题；自相矛盾的结论会被拒绝并重试。结论只追加写入 `ai_reviews` 表，绑定页面版本与输入哈希（页面内容、原页文字、提示词版本、审核模型），同一输入不重复调用模型，页面被编辑或重做后旧结论标记过期。`domain/courseware/ai_review.py` 确定性地分流：不通过/存疑及按页面版本哈希抽中的通过页（默认 10%）进入教师细看，其余通过页可由教师批量确认——批量确认仍是普通教师审核记录。一致率只统计教师实际被分流去看的页面，避免未抽检的批量确认虚增一致；自动制作由独立编排使用这些检查证据，按下述规则自动完成；人工抽检统计只描述人工样本，自动完成不计入一致率或金标准。来源案例的 AI 参考意见走 `quality_review.ai_opinion` 任务，只作展示，不写入人工决定、不改变案例状态、不计入金标准。

离线 readiness 复用既有 `admit_case` 与 `validate_records`，只在内存核验已提供证据，报告候选来源分类、独立双审数和维度/分层缺口。输出不含学生原文、审核者标识或源引文，不创建批准数据集或模型排名。
教材候选准备复用 pypdf、来源句子定位与 `ChapterCreate`，绑定原 PDF 和来源内容哈希；当前科学候选只包含真实数字 PDF 页段，没有 OCR、模型生成或教师批准。空文本、词语粘连和公式风险保留原结果并标待核对。所有候选文件与原 PDF 位于 Git 忽略目录，现有应用数据库和人工修改不受影响。

科学是第三学科工程试点，包含单位、观察/解释、证据/假设、因果与实验安全规则；真实科学教材和教师效果仍待验收。人工金标准准入要求同一内容哈希的两名独立真人批准和外部身份登记，正式评测另需覆盖门槛、完整模型两臂和两名独立盲审。分歧保留为待人工裁决，合成/公开来源不能计入 50 案。

## 单元学习、教材证据与导出

一个现有章节对应一个单元，`CoursewareUnitService` 汇总当前规划及保留批次课时，按来源起页、规划版本、创建时间和课件 ID 稳定排序。教师目录包含可编辑草稿与授课版本；学生目录只包含当前来源和当前/保留批次中可访问的正式发布，复用原发布投影隐藏答案和教师笔记。旧阅读位置保留其 publicationId，目录明确标记不可用版本。

迁移 0027 新增 `courseware_reading_positions`，以学习者与课件为主键，保存发布、页面、版本、最后命令和更新时间。`CoursewareUnitStore` 使用数据库比较版本写入与命令幂等，拒绝旧设备覆盖；学生身份来自受保护会话，demo 模式才接受本机所选 learnerId。阅读位置与掌握度分离；活动数量、已答和待订正由指定发布的原作答记录汇总，不因观看末页增加学习证据。前端 `useCoursewareUnitProgress` 串行保存位置，网络失败或可重试的 5xx/429 会保留同一 `commandId`、页面和期望版本，下次翻页继续补发（服务端已提交时按命令幂等返回，不产生版本冲突）；409/403 等明确拒绝则停止写入并提示刷新目录，不会自动覆盖其他设备位置。学习空间提供继续本人原发布的入口。

`CoursewareSearchService` 只把已批准发布页明确引用的教材句子放入现有 PostgreSQL 全文索引；不索引活动答案或教师笔记。`TutorSearchStore` 按文档类型隔离教材来源与原题索引，原有通用题目检索不会搜出新增教材正文。检索、原图预览和模型讲解的前后均校验课件/发布归属、分发范围、章节撤回和原文件指纹；新增来源修订后不再返回旧来源教材正文，同一来源的历史发布仍按冻结引用读取。索引残留不能绕过检查。原图通过现有 `ChapterSourcePreview` 读取，响应禁止缓存。

依据讲解复用原 ModelRuntime，模型只能返回本次证据包里的 ID；无证据、伪造引用和模型不可用有独立结果状态。结构有效和引用存在不等于事实正确，界面持续提供原文核对入口。前端检索 Hook 在学习者或发布变化时清除结果、取消旧请求；不缓存原 PDF 图片。

函数探索是现有 `fill_blank` 活动的可选 `responseSchema.interaction=linear_function` 配置，复用 `InteractiveMathCanvas` 和现有答案提交。改变参数支持触控和键盘，方程/静态表始终可见，只有明确提交答案才写原活动作答。参数恢复沿用学习者/课件/发布范围。

`CoursewareExport` 每次打印前重新读取固定发布及受控图片，复用 `BlockView` 的图文与公式显示、来源署名和页码，用浏览器打印保存 PDF。学生版始终使用学生安全投影；教师答案版需要教师选择并通过原授课接口认证。导出不新增文件服务、PDF 引擎或 Word 依赖。

评测图像由 `evaluation/benchmark/images.py` 校验路径、文件类型、大小及哈希后交给 Runtime 的真实 image_paths；SVG 复用已有转换器，记录原始和实际传入素材指纹。缺素材、无视觉能力与失败案例保留在报告，未知费用保持未知。`evaluation/chapter/source_review_report.py` 保存原始文本、人工转写和页级差异/指纹，输出科学待审清单；它不修改原始 OCR、审批或金标准身份。
