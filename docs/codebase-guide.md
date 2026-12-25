# 代码结构、复用决策与扩展指南

`apps/web/src/api/client.ts` 同时承载可选的 API 来源地址装配及 API 图片地址解析，`src/main.tsx` 仅装配这一传输配置；章节来源组件复用解析函数，不自行拼接部署域名。

可选云端适配复用现有 ModelRuntime 和 OCRRuntime：配置 DEEPSEEK_API_KEY 后模型目录显示
DeepSeek；配置 OPENAI_COMPATIBLE_BASE_URL/API_KEY/MODELS 后显示通用 OpenAI 兼容接口（provider
`openai_compatible`，用于跨厂商模型评测）。JSON 响应仍经过本地结构校验；MinerU 优先使用本机命令，不可用时可通过
MINERU_API_KEY 使用云端上传、轮询和产物下载。云端 OCR 会向所配置服务上传教材页；
启用前确认材料允许发送。API 与 Worker 必须使用同一组配置，密钥不进入任务快照或前端。
现有 Codex/Ollama/Mock 和本机文件目录配置保持兼容。


完整文档分类与维护职责见 [文档索引](README.md)。本文面向第一次阅读或继续维护 Dotty Tutor 的开发者，回答四个问题：代码放在哪里、一次请求如何流动、
哪些能力直接复用开源实现，以及新增功能时应在哪个边界修改。

## 设计目标

Dotty Tutor 是个人技术 Demo，不追求微服务数量或企业框架完整度。架构选择按以下顺序判断：

1. 演示路径是否稳定、可解释。
2. 一名维护者能否在十分钟内找到相关代码。
3. 相同能力是否已有成熟依赖或仓库内实现。
4. 外部模型/OCR/TTS 能否用测试替身隔离，数据库和浏览器能否使用各自测试夹具独立验证。
5. 只有真实出现第二种实现时，才增加新的抽象层。

因此，本项目采用模块化单体：一个 React 前端、一个 FastAPI 后端、一个 PostgreSQL 数据库，
可选模型/OCR/TTS 通过适配器连接。内容生产、学生学习和错题陪练共享基础设施，但保持页面职责与业务
数据边界清晰。

## 顶层目录

从用户任务重新审视结构、重复状态与测试的依据见
[用户任务与消融审视](user-task-ablation.md)。学生今日入口的四路读取在
`useStudentTodayQueue` 中形成绑定 learnerId 的单一快照；`StudentLearningApp`
把待办、自由练习、已完成作业回看分开呈现，不用本机会话记录推断完成状态。
`/learn/continue` 通过 `continuous_learning.py` 读取服务端作业、错题和复习证据，明确开始后仍进入原有学习流程。

```text
dotty-tutor/
├── package.json                # pnpm 工作区根清单（packageManager 固定 pnpm 版本）
├── pnpm-workspace.yaml         # 工作区声明：当前仅 apps/web
├── pnpm-lock.yaml              # JS 依赖精确锁
├── pyrightconfig.json          # Python 静态类型基线配置（basic，CI 已接门禁）
├── apps/
│   ├── api/                    # FastAPI、领域编排、适配器和测试
│   │   ├── pyproject.toml      # 依赖唯一来源与工具配置（ruff/pyright）
│   │   ├── uv.lock             # Python 依赖精确锁（uv sync --frozen）
│   │   ├── Dockerfile          # API/Worker 镜像
│   │   ├── app.py              # ASGI 组合根；只装配，不写业务逻辑
│   │   ├── app_factory.py      # 中间件、安全头、CORS、请求日志
│   │   ├── auth_context.py     # demo/protected 身份解析与学生资源归属校验
│   │   ├── routers/            # HTTP 协议边界；按产品域拆分 APIRouter
│   │   │   ├── textbook_routes.py # 教材 HTTP、分块接收和文件响应
│   │   │   ├── chapter_routes.py # 来源关联章节、人工复核、发布与学科作答
│   │   │   ├── courseware_routes.py # 课件规划确认、逐页编辑、审核发布与独立学生投影
│   │   │   ├── courseware_unit_routes.py # 教师/学生单元目录、本人续学位置
│   │   │   ├── courseware_search_routes.py # 当前发布教材原文检索、引用讲解与证据原页
│   │   │   ├── continuous_learning_routes.py # 学生只读下一项与显式开始 API
│   │   │   ├── whole_book_routes.py # 教师整本制作启动、进度、暂停与继续 API
│   │   │   ├── courseware_delivery_routes.py # 课件视频和语音到已有领域服务的薄路由
│   │   │   ├── quality_review_runs_routes.py # 受限模型对照、匿名评分、统计与金标准门禁
│   │   │   ├── quality_review_routes.py # 教师案例导入、来源复核与追加决定
│   │   │   ├── lesson_media_routes.py # 教师分镜、渲染审校与已发布学生媒体
│   │   │   ├── voice_routes.py # 学生录音转写确认、当前步骤追问与取消
│   │   │   ├── auth_routes.py  # 会话、一次性学生邀请和教师撤销 API
│   │   │   ├── tutoring_routes.py # 错题陪练线程 API、工具策略审计
│   │   │   ├── tutor_input_routes.py # 文字/结构化/图片/公式/画布输入 API
│   │   │   ├── tutor_search_routes.py # Tutor PostgreSQL 全文检索 API
│   │   │   ├── dependency_preflight_routes.py # GET /api/system/dependency-preflight（环境依赖自检只读端点）
│   │   │   └── ...             # 学习、发布、运行时和错题路由
│   │   ├── application/services/ # 可由 HTTP 或 Worker 调用的业务编排
│   │   │   ├── material_courses.py # 受管原页 OCR 检查点与自动来源→规划→页面链路
│   │   │   ├── continuous_learning.py # 按服务端进度选择下一项；GET 不创建学习任务
│   │   │   ├── review_task_start.py # 显式开始后准备或恢复一项复习题
│   │   │   ├── whole_book.py # 整本教材有界批次、进度、暂停和恢复编排
│   │   │   ├── courseware.py # 课件服务组合入口（委托 base/plan_validation/planning/generation/publishing 子模块）
│   │   │   ├── courseware_base.py # 课件共享来源校验、引用检查、事务锁与审计原语
│   │   │   ├── courseware_plan_validation.py # 整本规划空白页与非教学页跳过校验
│   │   │   ├── courseware_planning.py # 课件覆盖、规划创建、生成、编辑与批准
│   │   │   ├── courseware_generation.py # 受控来源素材解析与逐页生成任务
│   │   │   ├── courseware_publishing.py # 逐页编辑、审核、不可变发布、播放投影与作答
│   │   │   ├── courseware_assets.py # 可信区域裁图、原页回退与哈希缓存
│   │   │   ├── courseware_coverage.py # 完整来源页段的规划/生成/审核/发布缺口
│   │   │   ├── courseware_completion.py # 当前来源连续缺口分批建议，不创建任务或覆盖已有规划
│   │   │   ├── courseware_unit.py # 按章节组织保留批次、发布课时与作答摘要
│   │   │   ├── courseware_search.py # 冻结引用入全文索引，每次重新验证来源/分发范围
│   │   │   ├── courseware_automation.py # 无人值守原页检查、单页修复与自动完成；独立于人工复核
│   │   │   ├── courseware_ai_review.py # AI 初审与来源案例 AI 参考意见：估算调用、任务执行、状态视图；从不批准或决定
│   │   │   ├── courseware_publication.py # 冻结课件到视频与语音的公开讲解适配
│   │   │   ├── courseware_restore.py # 幂等恢复原始草稿，保留待审状态
│   │   │   ├── review_restore.py # 待审案例包恢复指纹与事务锁
│   │   │   ├── quality_review_courseware.py # 当前课件版本的逐页复核收件箱
│   │   │   ├── legacy_textbook_cleanup.py # 精确 manifest、环境指纹、安全撤回与恢复
│   │   │   ├── textbook_processing.py # 教材上传合并与服务组合入口（委托 textbook_base/batch_pipeline/question_review）
│   │   │   ├── textbook_base.py # 系统性故障识别、锁、快照同步与题目持久化原语
│   │   │   ├── textbook_batch_pipeline.py # 批次 OCR、整卷熔断循环与批次处理
│   │   │   ├── textbook_question_review.py # 单题重生成、审核队列、阶段重跑、人工编辑与回滚
│   │   │   ├── lesson_generation.py # 单次多模态合并出题、公开生成入口与个性化出题（委托 lesson_normalization/staged_pipeline）
│   │   │   ├── lesson_normalization.py # 载荷归一化、兜底构造、SymPy 核验合并与缓存
│   │   │   ├── lesson_staged_pipeline.py # 四阶段串行出题流水线与阶段缓存
│   │   │   ├── question_processing.py # 批次生成、审校和质量门禁
│   │   │   ├── personalized_assignment.py # 全班共享个性化作业生成与幂等 publication
│   │   │   ├── chapter_courses.py # 来源修订底座（供 courseware 复用）与章节审核/编辑/发布（委托 chapter_base/ai_generation/learning）
│   │   │   ├── chapter_base.py # 章节共享查询、锁装饰器与引用校验原语
│   │   │   ├── chapter_ai_generation.py # 第一代章节 AI 草稿异步生成与取消回滚
│   │   │   ├── chapter_learning.py # 已发布章节学生投影、学科作答与英语人工复核
│   │   │   ├── chapter_source_preview.py # 固定修订的原 PDF 页渲染与文件边界
│   │   │   ├── quality_review_runs.py # 固定快照、共享任务入队、真实模型超时与匿名评分
│   │   │   ├── quality_review.py # 来源包校验、稳定审核者身份与人工决定
│   │   │   ├── lesson_media.py # 来源分镜版本、TTS、渲染任务与人工发布门禁
│   │   │   ├── voice_tutor.py # 已发布步骤上下文、已确认转写与代际提交
│   │   │   ├── lecture_checklist.py # 作业范围讲评清单的确定性聚合
│   │   │   ├── learner_context.py # 有限生命周期画像的 shadow context 组装
│   │   │   ├── stateful_tutor.py # 有状态陪练编排
│   │   │   ├── tutor_model_evaluation.py # 内容工作台切换陪练模型前的已确认合成文本配对评测
│   │   │   ├── tutor_input_service.py # 输入证据与低置信度确认门禁
│   │   │   ├── tutor_search_service.py # 已发布题目检索索引编排
│   │   │   └── learning_funnel.py # 学习效果漏斗聚合（GET /api/funnel）
│   │   ├── application/chapter_jobs.py # 章节 AI 草稿 Worker 注册、取消与错误分类
│   │   ├── application/courseware_jobs.py # 规划与逐页课件 Worker 注册、租约/认领门禁
│   │   ├── application/whole_book_jobs.py # 整本控制任务与现有来源/课件阶段完成钩子
│   │   ├── application/ai_review_jobs.py # AI 初审/参考意见 Worker 注册；格式错误重试一次后可见失败
│   │   ├── application/quality_review_sources.py # 受管素材哈希、原句与既有 PDF 预览适配
│   │   ├── application/quality_review_runs_jobs.py # 共用 Worker 的一次性有界模型对照
│   │   ├── application/lesson_media_jobs.py # 共用 Worker 的有界媒体渲染任务
│   │   ├── application/lesson_media_renderer.py # 固定 SVG 数据、CairoSVG/FFmpeg、动画与 VTT 字幕
│   │   ├── textbook_ocr_pipeline.py # 页面级 OCR 路由、局部升级和缓存编排
│   │   ├── ocr_pipeline.py     # 页面探测、路由和内容寻址缓存纯函数
│   │   ├── ocr_quality.py      # 页面/题块公式结构门禁和有限重试；题目、章节、课件共用
│   │   ├── ocr_preflight.py    # 正式 OCR 前的页面预检分类和脏页摘要（检查内容）
│   │   ├── public_protection.py # 显式启用的进程内请求/模型配额与并发保护
│   │   ├── dependency_preflight.py # 运行环境依赖自检：MinerU/pypdf/Ollama/Codex CLI/Azure Speech/Qwen3-TTS/PostgreSQL（检查环境，与 ocr_preflight 不合并）
│   │   ├── textbook_ocr.py     # 手工文本/MinerU/pypdf 的回退策略
│   │   ├── domain/             # 跨业务域契约、题目、学习和陪练规则
│   │   │   ├── contracts/      # 稳定请求/响应契约
│   │   │   │                   # courseware.py、quality_review.py、quality_review_runs.py、lesson_media.py、voice.py 定义新增协议
│   │   │   │   ├── whole_book.py # 整本启动、批次进度与暂停/继续契约
│   │   │   ├── chapters/       # material.py 文档分类与章节边界；source.py 定位；templates.py 有限模板；quality.py AI 草稿引用校验；english.py 依据判定
│   │   │   ├── courseware/     # profiles.py 学科配置；quality.py 来源与页面发布门禁；assessment.py 可选练习判分；model_output.py 严格模型输出协议；batches.py 当前规划与保留批次的课件归属；ai_review.py AI 初审输入哈希、确定性抽检、分流与一致率
│   │   │   ├── questions/      # 题目来源、IR、Schema 和质量纯函数
│   │   │   │   └── answer_solver.py # 核验阶段 solverAgreement 的标量/显式解集三态判等（sympy 兜底，只判等价不解题）
│   │   │   ├── learning/       # 知识点身份和 mastery-v2 派生算法
│   │   │   │   ├── mastery_policy.py # 按目标类型选择掌握 gate 与复习策略
│   │   │   │   └── review_scheduler.py # 动态间隔与失败回退的纯调度函数
│   │   │   ├── tutoring/       # 判题、陪练策略和状态机纯函数（含观察、工具、画布）
│   │   │   │   └── learner_profile.py # 带证据、过期时间和 publication scope 的 shadow 画像
│   │   │   └── assignment_planning.py # 跨 publication 聚合、错因统计和目标排序
│   │   ├── mistake_recognition.py # 复用教材流水线的错题识别适配
│   │   ├── variation_service.py # 错题变式验证题生成、归因采信和题型门禁
│   │   ├── answer_evaluator.py # 结构化题型与多小问的确定性答案判定
│   │   ├── publication_revision.py # 不可变试卷新版编排
│   │   ├── run_audit.py        # 运行快照与题目修订审计
│   │   ├── worker.py            # 独立后台 Worker 入口（PostgreSQL Job Store）
│   │   ├── prompts/            # Git 基线模板、变量校验与任务快照
│   │   │                       # 在线版本：persistence/prompt_store.py
│   │   │                       # 管理契约：domain/prompts/contracts.py
│   │   │                       # 管理路由：routers/prompt_routes.py
│   │   ├── infrastructure/     # Runtime、文件和外部 Provider 适配器
│   │   │   ├── runtime/        # 模型、OCR、审校和 TTS Provider；contracts.py 统一 ModelRequest/ModelResult
│   │   │   │   ├── tts_runtime.py # 共用 Azure/Qwen 配音与实际模型元数据
│   │   │   │   ├── voice_transcription.py # 可选本地 Whisper/兼容云转写边界
│   │   │   │   ├── voice_audio.py # 受限容器、协议、字节与时长校验
│   │   │   │   ├── local_whisper_stt.py # 独立模型 Python 中的离线 CLI
│   │   │   │   └── job_snapshot.py # 后台任务入队时的 generation/review/OCR 非密钥配置快照及执行期绑定
│   │   │   └── files/          # 上传注册、目录校验和可选私有文件恢复
│   │   │       ├── file_storage.py # 私有对象分块、manifest 校验与缓存恢复
│   │   │       ├── storage_migration.py # 只读盘点或显式、非破坏性本地文件迁移
│   │   │       └── upload_registry.py # 上传状态缓存、路径映射与命名空间恢复
│   │   ├── evaluation/         # 脱敏语料、Badcase、重放、Judge 和 Tutor 评测工具
│   │   │   ├── chapter/        # 合成基线与 real_sources.py 真实材料待复核包/人工决策导入
│   │   │   ├── benchmark/      # 人工金标准契约、合成案例匿名审核包、校验、只读 readiness 诊断和配对统计
│   │   │   └── prefix_cache_probe.py # 离线 warm/cold/control 能力探针
│   │   └── persistence/        # 数据库基础设施和按领域拆分的 Store
│   │       ├── base.py         # PostgreSQL 引擎、健康检查和通用 Upsert
│   │       ├── schema_registry.py # 各领域 metadata 注册和重复表名检查
│   │       ├── migration_support.py # Alembic revision 共用的幂等升级与 readiness 报告
│   │       ├── migration_cli.py # current/head/preflight/upgrade/verify 统一命令
│   │       ├── textbook_store.py # 教材导入、题目批次和教材库；`batch_questions.current_revision_id` 是当前展示版本指针，人工编辑/回滚都靠它做乐观并发和指针移动
│   │       ├── learning_store.py # 课程、学习会话、作答和掌握度
│   │       ├── chapter_store.py # 章节来源修订、两学科提交/依据及英语人工审核；数学确判沿用学习证据
│   │       ├── quality_review_runs_store.py # 模型对照审计、冻结输入、A/B 分配与人工评分
│   │       ├── quality_review_store.py # 版本绑定的复核包、案例与追加人工意见
│   │       ├── courseware_store.py # 规划/课件 JSONB、逐页检查点、发布快照与可选作答
│   │       ├── courseware_unit_store.py # 学习者阅读位置 CAS/幂等命令；不写掌握度
│   │       ├── legacy_textbook_cleanup_store.py # 精确关联盘点、墓碑 CAS 与恢复 metadata
│   │       ├── legacy_cleanup_guards.py # 上传共享行锁与精确墓碑 ID 读写门禁
│   │       ├── lesson_media_store.py # 不可变视频版本、产物指纹与审校事件
│   │       ├── voice_store.py # 学生归属、凭据哈希、转写版本与响应代际
│   │       ├── voice_schema.py # 独立语音会话 metadata
│   │       ├── classroom_store.py # 班级、成员、作业指派、教师复核和看板聚合
│   │       ├── assignment_planning_store.py # 脱敏计划、最终个性化 plan 与确认事务
│   │       ├── metrics_store.py # 模型调用追加指标与报告级聚合
│   │       ├── tutoring_store.py # TutorInput、线程、工具事件
│   │       ├── mistake_store.py # 错题状态、归因和学生原图/识别资产路径恢复
│   │       ├── auth_store.py   # opaque 会话/邀请令牌哈希、过期和撤销
│   │       ├── search_store.py # PostgreSQL FTS 文档和证据引用
│   │       └── schema.py        # 教材/学习领域表及托管文件 manifest 声明
│   │   ├── alembic.ini          # Alembic 配置；连接串来自环境变量
│   │   └── migrations/           # 唯一正式 schema migration 版本链（含 Tutor 多模态/工具/检索）
│   │       ├── env.py            # registry target metadata、事务和 PostgreSQL advisory lock
│   │       └── versions/         # adoption、mastery、assignment、review/variation、身份会话与托管文件迁移
│   │   └── tests/                # 纯逻辑测试与隔离 PostgreSQL 数据库测试
│   │       ├── postgres_test_support.py # 一次性 PG admin/runtime 数据库生命周期
│   │       ├── postgres_test_runner.py # 按模块多进程并行运行后端测试，每个进程独立运行时库
│   │       └── test_postgres_integration.py # 迁移、JSONB、外键、锁和 Store 契约
│   ├── web/                    # React 前端与 Playwright 用户路径
│   │   ├── src/
│   │   │   ├── App.tsx         # React Router 顶层路由和懒加载
│   │   │   ├── auth/           # protected 模式登录、邀请兑换、当前会话和退出
│   │   │   ├── components/ui/ # Bright token、布局、表单、反馈、导航、原生对话框与开发目录
│   │   │   ├── apps/teacher/useTeacherClassroomWorkspace.ts # 教师工作台请求、并发状态与派生视图
│   │   │   ├── apps/home/      # 角色入口选择
│   │   │   ├── apps/materials/ # 统一教材列表；useMaterials 读取 PDF、章节与实际课件；MaterialCoursewareSummary 展示页数及直接授课；来源样例为可选抽检；MaterialsHeader 供课件规划工作区复用，MaterialDeleteAction 确认软删除
│   │   │   ├── apps/student/   # 学生学习空间；ContinuousLearningApp 统一入口，PublishedChapterApp 固定发布版本课程
│   │   │   ├── apps/chapters/  # 章节工作台、来源/课程复核；useChapterPublishedMedia 读取冻结发布课时
│   │   │   ├── apps/courseware/ # 来源准备/规划确认/逐页审核与 Deck/Rail 播放；useCoursewarePlanWorkflow/useCoursewareDocumentWorkflow/useCoursewarePresentation 网络 Hook、完整编辑 DTO 与学生安全播放视图；coursewareDocumentStatus.ts 课件管理状态与发布动作视图；coursewareWorkspaceView.ts 章节列表中文状态
│   │   │   ├── apps/quality-review/ # CaseReviewPanel 与 useQualityReviewInbox 共享来源复核，保留模型运行组件
│   │   │   ├── apps/media/     # useLessonMediaStudio 管理版本切换；教师分镜审校与学生视频/字幕播放器
│   │   │   ├── apps/voice/     # 录音、转写回放、明确确认与可打断追问
│   │   │   ├── apps/teacher/   # 班级、作业计划审阅、指派和教师掌握度看板
│   │   │   │   ├── LectureChecklistPanel.tsx # 共性错题、错因分布和涉及学生
│   │   │   │   └── useLectureChecklist.ts # assignment-scoped 讲评清单请求
│   │   │   ├── apps/textbook/  # 内容生产、互动预览与发布子模块
│   │   │   ├── apps/mistake/   # 错题本、录入、确认和陪练
│   │   │   ├── InteractiveMathCanvas.tsx # 最小点放置数学画布
│   │   │   ├── InteractiveMathCanvas.css # 画布自有样式，课件与错题页面共用
│   │   │   ├── apps/metrics/   # 学习效果与模型成本联合报告；DependencyPreflightApp 环境依赖自检页
│   │   │   ├── productTerms.ts # 用户可见术语集中表，不重命名 API/type
│   │   │   ├── components/     # 跨教材题型复用的作答组件与富文本渲染
│   │   │   ├── answerAssembly.ts # 多小问及画线等交互答案的统一组装
│   │   │   ├── richTextParser.ts # 普通文本与显式数学片段的安全分词
│   │   │   ├── lesson/         # 课程文档和内容块渲染器
│   │   │   ├── api/            # 按产品域拆分的 API
│   │   │   └── types/          # 按领域拆分的稳定类型
│   │   ├── Dockerfile          # Web 构建镜像（corepack 固定 pnpm 版本）
│   │   └── e2e/                # Playwright 用户路径
├── scripts/migrate_mastery_v2.py # deprecated：兼容旧调用，委托 Alembic 支持模块
├── scripts/migrate_class_assignments.py # deprecated：兼容旧调用
├── scripts/migrate_assignment_plans.py # deprecated：兼容旧调用
├── scripts/migrate_teacher_review_events.py # deprecated：兼容旧调用
├── scripts/migrate_variation_attribution.py # deprecated：兼容旧调用
├── scripts/seed_classroom_demo.py # 显式创建班级看板演示数据，不在启动时自动运行
├── scripts/seed_demo_bundle.py # 固定 ID 的合成三人课堂 bundle，支持 --verify
├── scripts/cleanup_legacy_textbook_content.py # 默认 dry-run，精确 manifest 的 apply/restore
├── examples/demo-pack/manifest.json # demo bundle 的隐私声明和固定数据契约
├── scripts/test-backend-postgres.sh # 使用一次性 PostgreSQL 数据库并行运行后端测试，可选覆盖率
├── scripts/upgrade-local.ps1 # Windows 本机一键升级：已最新则跳过，否则备份→预检→升级→校验，可选重启 8010 API
├── scripts/test-changed.py # 本地按导入关系只跑受影响的后端测试与 vitest related；不确定时退回全量
├── scripts/ci-changed-areas.sh # CI 按改动路径决定 backend/frontend/e2e/docker；后端固定 Python 3.12
├── docs/                       # 常青文档与架构决策记录（docs/adr/）
└── compose.yaml                # PostgreSQL、一次性迁移/卷初始化、可选 demo-seed 与应用服务编排
```

前端 API 和类型按领域分别位于 `apps/web/src/api/` 与 `apps/web/src/types/` 目录。后端规范代码必须进入
`apps/api/routers`、`apps/api/application/services`、`apps/api/domain`、`apps/api/infrastructure` 或
`apps/api/persistence`；跨领域组合只在明确的应用入口完成。

教材课件领域链路与试卷生成分开：

OCR 公式结构检查由 `ocr_quality.formula_problems` 统一提供，题目发布、章节来源 issues 与课件来源就绪检查复用。
`formula_mismatch` 是来源页人工标记，经章节来源修订进入课件规划、审核和发布边界；修订不改写历史发布内容。

连续学习与整本制作使用既有业务能力：

```mermaid
flowchart LR
  Student[学生] --> Next[GET /api/learning/next]
  Next --> Queue[ContinuousLearningService / 作业、错题、复习证据]
  Queue --> Start[显式 POST /api/learning/next/start]
  Start --> Existing[既有作答、订正或复习页面]
  Teacher[教师] --> StartBook[POST /api/uploads/{id}/courseware/whole-book]
  StartBook --> WholeBook[WholeBookService / 最多 1000 页、最多 34 批、每批 30 页]
  WholeBook --> Shared[共享 Worker 与来源/课件任务]
  Shared --> Hooks[阶段完成后幂等续做]
  Hooks --> WholeBook
```

```mermaid
flowchart LR
  Source[上传 PDF / 逐页来源] --> Prepare[MaterialCourseService / source.prepare]
  Prepare --> Chapter[来源章节 / 修订]
  Chapter --> Plan[CoursewareService / 教学规划]
  Plan --> Confirm[自动通过结构校验 / 可选手动规划]
  Confirm --> Worker[courseware_jobs / 页面检查点]
  Worker --> Draft[CoursewareStore / 课件草稿]
  Draft --> Auto[CoursewareAutomationService / 原页检查]
  Auto --> Repair[仅修复问题页 / 每页最多两次]
  Repair --> Worker
  Auto --> Publication[校验通过后自动保存不可变发布]
  Auto --> Exception[仅未解决异常交给用户]
  Draft --> Review[可选手动预览 / 逐页修改]
  Review --> Publication
  Publication --> Teacher[教师播放投影]
  Publication --> Student[学生安全投影 / 可选互动]
  Publication --> Unit[CoursewareUnitService / 单元目录]
  Unit --> Position[CoursewareUnitStore / 本人续学位置]
  Publication --> Evidence[CoursewareSearchService / 冻结教材引用]
  Evidence --> FTS[TutorSearchStore / 分类隔离全文检索]
  Evidence --> Preview[ChapterSourcePreview / 原 PDF 页]
  Source --> Paper[试卷原题流水线]
  Old[旧教材派生产物] --> Manifest[精确清理 manifest]
  Manifest --> Tombstone[墓碑 / ID 过滤 / 可恢复]
```

共享协议在 `domain/contracts/courseware.py`；学科差异在 `domain/courseware/profiles.py`
及英语、数学、科学六份 plan/page 提示词中维护，结构门禁在 `domain/courseware/quality.py`。

单元与检索协议分别在 `domain/contracts/courseware_unit.py`、`courseware_search.py`；迁移 0027 只新增阅读位置。
`CoursewareUnitNavigation`/`useCoursewareUnitProgress` 连接学生学习空间与多课时播放器；`useCoursewareUnitProgress` 串行保存阅读位置：网络失败或可重试的 5xx/429 沿用同一 commandId/页面/期望版本，下次翻页补发，409 等明确拒绝则停止并提示刷新。`SourceSearchPanel`/`useCoursewareSourceSearch` 管理提问、取消和身份/发布切换。
`CoursewareFunctionExplorer` 复用 `InteractiveMathCanvas` 与原活动判题；`CoursewareExport` 用固定发布投影和现有 `BlockView` 打印为 PDF，不创建另一套公式渲染器。
`evaluation/benchmark/images.py` 校验图像路径/指纹并交给模型 Runtime，SVG 使用已有转换器；`evaluation/chapter/source_review_report.py` 对照原始文字与人工转写，输出待审差异，不改教材或批准状态。
默认低干预模式以 `autoGenerate` 串联来源、规划和页面任务，`autoGeneratePages` 控制规划自动推进；手动发布仍通过 `confirmReview` 请求完成现有发布事务。`CoursewareDocumentWorkspace` 复用 `MaterialsHeader`，按已发布、制作中、需要处理和未发布状态展示操作；默认草稿预览使用 `CoursewarePlayer` 的嵌入展示模式，只去掉独立授课工具栏，并把唯一翻页导航放在预览内容前，覆盖、AI 参考意见和逐页编辑仍在可选详情中；发布动作由管理页统一提供，展开编辑不会再出现第二个发布按钮。`draftPlaybackDocument` 与正式投影复用同一播放器转换，预览不产生学习证据。
`CoursewarePlanWorkspace` 将已有章节课件和可授课入口放在新制作之前，有内容时折叠制作设置、新教材直接展开；`useCoursewarePlanWorkflow` 分开处理学科、章节、课件读取失败和重试，并拒绝旧章节晚返回。`coursewareWorkspaceView.ts` 是纯状态展示映射。导入和试卷预览使用 `AppHeader.onBack` 保留返回时的清理回调；教师单元目录和播放外层复用 `MaterialsHeader`，播放器可通过 `showBrand=false` 避免重复品牌。
来源任务 ID 保存在制作页面查询参数中，刷新后继续轮询既有任务；发布响应丢失时先读取已持久化结果，避免要求重复发布。
清理工具保留来源和真实学习记录，其工程与真实内容验收结果单独记录，不能由图示推断已通过。

### 2026-09 学习闭环新增边界

- `LectureChecklistService` 读取单次 assignment 的成员、发布题目、最新作答、教师复核和错题归因，按涉及学生数、错误率、原题序排序；它是只读投影，不改变 mastery 或原始证据。
- `mastery_policy.py` 与 `review_scheduler.py` 是纯函数：只有教师明确编辑的 `objectiveType`、`gateMode`、`policyVersion` 才能启用 typed policy；记忆/程序目标使用定量门槛，概念/设计目标使用受约束 rubric、置信度和证据引用的定性门槛；缺少策略元数据的历史记录保持 `unknown:legacy` 的 legacy 1/3/7 天行为，定性证据不足时为 `needs_review`。
- `learner_profile.py` 和 `learner_context.py` 只做 shadow 实验。画像事实必须带 publication scope、evidenceRef、observedAt、expiresAt 和 profileVersion；过期、冲突、跨 publication 或敏感/聊天字段会排除并记录原因。
- `evaluation/benchmark` 的人工金标准 JSONL 校验和配对统计只服务离线实验；只有 `sourceKind=human` 且 annotator/reviewer 独立的 case 计入 50 条，synthetic/public/fixture 不计入，当前仍没有 50+ 条人工金标准，也没有真实跨模型结论。`prefix_cache_probe.py` 只消费外部采集的运行结果或 fixture，不自行调用 Provider；只有 warm 阶段高于 cold/control 缓存基线的增量命中，或带官方 source 的 explicit 证据，才能判支持。GPT-5.6/Luna 的官方能力和 CLI cached token 字段已确认，但本轮三阶段均为 8960 的 hidden baseline，应用前缀复用仍为 inconclusive。
- `scripts/seed_demo_bundle.py` 与 `examples/demo-pack/manifest.json` 提供固定 ID、完全合成、幂等且不删除其他数据的教师演示数据；`--verify` 只读检查，不依赖 OCR、模型或网络。

### P0～P3 后端分层边界

本轮已完成一次可回滚的模块化单体分层：

| 优先级 | 范围 | 验收标准 |
| --- | --- | --- |
| P0 | `apps/api/routers`、`apps/api/application/services`、`apps/api/domain/*`、`apps/api/infrastructure/*`、`apps/api/persistence/` 包边界 | `app.py` 只装配；规范新代码不依赖旧根路径 |
| P1 | 路由与协议层 | 路由只做 HTTP 校验、依赖注入和响应映射，长流程委托 Service |
| P2 | 应用服务与领域规则 | 题目、陪练、教材处理可脱离 FastAPI 复用和单元测试 |
| P3 | Runtime、文件和 Store 基础设施 | 外部 Provider、文件系统和数据库边界可替换，当前入口清晰可测试 |

后端根目录仅保留真实的 ASGI、Worker、OCR 编排和领域服务入口；模块导入必须使用规范包路径。

如果希望按完整用户路径学习前端状态归属、可恢复上传、题型复用和 TTS 竞态处理，参见
[前端架构学习指南](frontend-learning-guide.md)。

## 后端依赖方向

```mermaid
flowchart LR
  App["app.py 组合根"] --> Routes["APIRouter 路由"]
  Routes --> Services["application/services"]
  Services --> Domain["domain 规则与契约"]
  Routes --> Stores["persistence Store"]
  Services --> Runtime["infrastructure/runtime"]
  Services --> Prompts["prompts：任务模板快照"]
  Prompts --> PromptStore["persistence/prompt_store：修订与发布指针"]
  Services --> Contracts["domain/contracts"]
  Stores --> PostgreSQL[(PostgreSQL)]
  Runtime --> External["MinerU / Ollama / Codex / DeepSeek / OpenAI 兼容接口 / Azure / Qwen TTS"]
```

依赖只能向右。Runtime、Store 和领域函数不得导入 `app.py`，否则会产生循环依赖并让单元测试必须启动
整个 Web 应用。

### 本机与 Docker 的 Runtime 边界

模型生成、审核和 Tutor 共用 `infrastructure/runtime/contracts.py` 的 `ModelRequest` / `ModelResult`：
前者冻结任务、请求模型、超时、回退许可和 Schema 摘要，后者记录实际模型、耗时、错误和 usage。
两个契约都不持有 Prompt；兼容层生成的 `modelRun` 也只嵌入不含 output 的结果元数据。

运行时下拉框展示的是后端进程的能力，不是浏览器本身的能力。开发脚本会优先探测仓库根目录
`.mineru-venv/bin/mineru`；因此本机后端（`8010`）能选择 MinerU 时，浏览器应使用
`scripts/dev-local.sh` 启动的 API。Docker API 运行在 Linux 容器中，不能执行宿主机 macOS
虚拟环境，也不会自动继承宿主机安装的模型。容器没有 Linux MinerU 或独立 OCR 服务时，
`/api/ocr` 必须把 MinerU 标记为不可用，前端保留“自动选择”和“PDF 文字层”，避免选择后静默
回退导致用户误以为扫描图已经被识别。Docker 中可配置 MinerU 云端密钥；也可使用 Linux OCR 镜像或独立服务。
未配置云端密钥且没有本机 MinerU 时仍明确报告不可用。

### `app.py` 为什么保持很小

`app.py` 是 Uvicorn 的固定入口。它负责：

- 调用 `create_app()`。
- 注册 Runtime、学习、教材和错题路由。
- 将同一个数据库引擎及 OCR/生成函数注入错题域。
- 为旧测试和脚本保留少量导出符号。

上传、模型调用、SQL 或响应拼装都不应重新写入该文件。

### 教材链路

统一上传通过 `domain/chapters/material.py` 自动分流：试卷继续题目流水线，教材或类型不明的来源保存 OCR。
`CoursewareSourcePrepare` 选择学科与物理页段，默认自动制作；未知类型才需要额外确认。
`POST /api/chapters/from-upload/{upload_id}` → `application/chapter_jobs.py` 的 `courseware.source.prepare`
→ `application/services/material_courses.py`（逐页 OCR / 来源检查点）→ `ChapterCourseService` 来源修订
→ `CoursewareService` 自动教学规划和页面任务；原 PDF、原始 OCR、来源指纹与一次最终确认继续保留。

```text
apps/api/routers/textbook_routes.py（HTTP、上传状态）
  → infrastructure/files/upload_registry.py（状态读数据库快照；不在轮询时恢复文件）
  → application/services/textbook_processing.py（PDF 合并、首批/后续批次编排）
  → infrastructure/files/file_storage.py（Worker 合并前按需取回分块/原 PDF；资源 GET 只恢复请求文件）
  → textbook_ocr_pipeline.py（页面探测 → 预检分类 → pypdf/MinerU → 局部升级 → 缓存）
  → ocr_pipeline.py / ocr_preflight.py / ocr_quality.py（无副作用路由、预检与质量决策）
  → domain/questions/source.py（按题号提出候选边界；显式图注优先，独立题号 bbox 高置信纠正线性图片归属，歧义 fail closed 并审计；
     切分失败且 `looks_like_multi_question_document()` 判定为多题文档时，由调用方报 422，
     不走"整页当作一道题"的兜底）
  → domain/questions/exam_ir.py + ir.py（把候选提升为 ExamIR/QuestionIR，保留页码、块 ID、图片 ID、置信度）
  → domain/questions/quality.py（导入质量报告：题数、题号、页面和图片归属）
  → application/services/question_processing.py（按 QuestionIR 生成、审校、确定性修复和质量门禁）
  → persistence/textbook_store.py（题目和上传任务）
  → persistence/learning_store.py（生成后的课程文档）
```

可选私有存储不会改变 `/api/uploads/{id}/status` 的响应和缓存边界。合并任务在 Worker 中按需恢复原件或分块；教材题图/中间产物出口各自只读取单个受管路径。新缓存使用数据库保存的相对目录定位文件，不把旧实例的 `DOTTY_DATA_DIR` 绝对路径写回任务。

`TextbookProcessingService` 和 `question_processing.py` 已把长流程与 APIRouter 分离。Route 只创建
`background_jobs` 并返回 `202`；`application/textbook_jobs.py` 从 payload 调用 `complete_upload()` 或
`process_batch()`。Worker 不复制 OCR、生成、审校和持久化逻辑，也不应按每个 HTTP 端点创建一个类。

`persistence/job_store.py` 只管理任务生命周期、幂等、租约和错误，不管理教材批次；教材领域进度仍由
`upload_registry.py` 与教材 Store 负责。保持这两层分离可以避免一次任务重试篡改教材当前视图。

`generate_full_paper` 的批次循环带一个熔断：`_systemic_failure_signal`（同文件内）只识别三类"系统性
失败"——API key 过期/配额耗尽、429 限流、上游超时——连续命中默认 3 次（`DOTTY_SYSTEMIC_FAILURE_HALT_
THRESHOLD` 可调）就把 `summary.haltedEarly`/`haltReason` 置位并停止剩余批次，不再逐题磨到失败；其他
失败（OCR 解析、题目质量不达标等）继续按原样逐题记录，不参与计数。判据状态码复用
`application/job_worker.py` 里的 `RETRYABLE_HTTP_STATUS_CODES`（`textbook_jobs.py` 的 Worker 重试分类
同样引用这个常量），状态码不可用时才退回错误文案关键词兜底；文案里的孤立数字只在明确的 HTTP 措辞
（如 `HTTP 429`、`status_code=401`）中被读成状态码，`第 401 题`这类题号/页码不会触发熔断。

题目生成的模型边界分为四次调用：`staged_contracts.py` 定义原题结构抽取、独立求解、答案核验和教学脚本四个严格
Schema；`lesson_generation.py` 只把前一阶段的结果传给后一阶段。原题题干、题号、选项和图片归属以
`QuestionIR`/OCR 为准，模型不能通过提示词改变题目边界或凭空补题。最终 `modelRun.stages` 保留每次调用的
provider、model 和回退状态；前端继续消费原有的 `questionPayload` 契约。

### 统一教材入口与课程链路

教材卡片通过既有章节课件接口读取实际课件数量、页数和发布 ID，`MaterialCoursewareSummary` 提供直接授课与制作进度入口；教程目录指向课件工作区，已发布课件显示可授课；旧版 `currentLessonIds` 仅在历史内容中统计。读取失败单独提示，不显示为零课件。主待处理计数仅包含课程、课件与视频任务，来源评测样例收进可选“来源质量抽检”，保留原记录与深链。

内容生产统一从 `/studio` 的 `MaterialsApp` 进入，可筛选教材课程、试卷及待识别材料。`MaterialDeleteAction` 组合确认、取消和失败提示，`useMaterials` 调用上传或课程软删除接口，成功后更新列表。`useMaterials` 分别读取既有 `/api/library` 与
`/api/chapters`，按摘要的 `uploadId/pageStart` 归并成一本教材的教程目录并按页码排序，不搬迁数据；新教程生成后旧练习进入历史区，教程数量不包含历史草稿；一侧失败不会隐藏另一侧内容。已有 PDF 可直接恢复练习，
或带 `uploadId` 进入 `/studio/courseware`，自动准备所选教材范围并制作教程。上传及旧练习编辑位于
`/studio/import`，`useTextbookImport` 负责深链接恢复；旧 `/studio/chapters` 列表链接重定向到统一教材页。

课程创建默认单页，来源版本、问题标记和区域坐标按需展开。课程编辑按生成、复核、发布组织，
原文、历史和学生答案复核折叠；评分要点使用文字列表，保留后台原有审核状态及其他 rubric 字段。


```text
已有上传/OCR产物或人工提供的页段文本
  → domain/contracts/chapter.py（学科、页码/区域、修订及作答请求）
  → routers/chapter_routes.py
  → application/services/material_courses.py（所选页段 OCR → 来源章节 → 自动规划与页面任务）
  → domain/chapters/source.py / templates.py（来源定位与 practice 课程纯构造）
  → application/services/chapter_courses.py（复核、修订、发布与作答编排）
  → AI：application/chapter_jobs.py → 既有 Job Store/Worker → ModelRuntime
       → domain/chapters/quality.py（有界原句节选、引用定位及原文回填；tutorial 生成目标/讲解/示例/总结，practice 生成检查题）→ 比较来源/记录版本后保存待审草稿
  → persistence/chapter_store.py（章节草稿及来源版本）
  → persistence/learning_store.py（已有课程与不可变发布快照）
  → tutorial：无检查题，内容引用校验与人工批准 → LessonPlayer 播放
  → practice 数学：已有确定性判题、exercise_attempts 与掌握度派生
  → 英语：答案与依据分别记录，存疑结果待复核，不写数学掌握度
```

`domain/chapters/english.py` 对已审核客观答案和显式简答变体作确定性判定，同时检查引用的来源版本、句与区域。未知改写和不受原文支持的推断保持待复核；选择多个冲突答案、伪造或混入非法引用不会被当作正确。

`chapter_source_preview.py` 经教师原页接口检查文件哈希与路径边界，复用 OCR Runtime 的 PDF 渲染；
`ChapterSourceReview` 在原页上显示区域，`useChapterStudio` 恢复生成任务、进度及失败重试。
服务保留现有来源/复核/发布事务边界；生成的纯校验已分到 `quality.py`，异步任务注册在 `chapter_jobs.py`，
不在 `app.py` 增加流程。章节服务目前仍较长，后续拆分以业务职责与独立替身为依据。

`evaluation/chapter/baseline.py` 使用合成产物；`real_sources.py` 使用仓库外的真实开放 PDF、文本层与生产英语判定器，
提供待复核案例和校验过的人工决策导入。两者均不证明真实 OCR/模型质量或学习效果；单审不计双审金标准。

### 系统内质量复核、媒体与语音链路

```text
我的教材待审 / 章节复核 → quality_review_routes.py /inbox → QualityReviewService
  → QualityReviewStore + ChapterStore + TextbookStore（当前来源哈希/页码关联，保留未关联案例）
  → LessonMediaStore（系列最新版本、当前发布快照的媒体待办）
  → useQualityReviewInbox → MaterialsApp / ChapterStudioApp

来源复核包 → quality_review_routes.py → QualityReviewService
  → quality_review_sources.py（配置的受管素材或已有上传、服务端哈希/原句校验、原页预览）
  → quality_review_store.py（案例快照、来源/输入/输出指纹、追加复核与修订）
  → CaseReviewPanel / useQualityReview（章节内及兼容详情共用；原页对照与追加决定）

固定案例快照 → quality_review_runs_routes.py → QualityReviewRunsService
  → quality_review_runs_store.py（匿名分配、真实调用结果、人工评分和失败）
  → quality_review_runs_jobs.py → 既有 JobStore / Worker → ModelRuntime（真实超时、无回退）
  → ModelMetricsApp 高级模型评测 → 全部成功案例评分后揭盲；独立双审与 50 案覆盖不足时不导出正式 gold

已审核发布 tutorial → lesson_media_routes.py → LessonMediaService
  → lesson_media_store.py（每次修改生成新媒体版本，保留旧分镜与审校）
  → lesson_media_jobs.py → 既有 JobStore / Worker
  → TtsRuntime → lesson_media_renderer.py（固定 SVG、CairoSVG、受限 FFmpeg、VTT）
  → ChapterStudioApp 内 MediaStudioPanel（绑定已发布课时）→ 人工一致性审校 → 独立发布 → MediaPlayer

已发布课程当前讲解步骤 → voice_routes.py → VoiceTutorService
  → voice_audio.py / VoiceTranscriptionRuntime（格式/时长/资源边界、本地或云端转写）
  → VoiceStore（learner 与会话凭据绑定、转写草稿、显式确认、generation/CAS）
  → ModelRuntime（仅返回追问解释） → useVoiceTutor / VoiceTutorPanel
```

来源核验和人的意见分层保存；共享教师凭据及 demo 身份不证明独立双审，开放教材和合成样本不计人工金标准。
视频观看、语音转写和追问均不写作答或掌握度。未确认转写不能发起导师回复，打断后迟到结果不能追加到会话。

### 错题链路

```text
apps/api/routers/mistake_routes.py
  → mistake_recognition.py（复用 OCR 与课程生成）
  → persistence/mistake_store.py（独立 mistake_items 表、相对路径与学生资产恢复）
  → infrastructure/files/file_storage.py（可选私有保存原图和 OCR 题图；按学生分区校验）
  → apps/api/routers/tutoring_routes.py（线程 HTTP 边界）
  → application/services/stateful_tutor.py（判题、提示和状态转换）
  → persistence/tutoring_store.py（线程与消息）
  → persistence/variation_store.py（验证题与追加式 EvaluationEvidence）
  → apps/api/routers/review_routes.py（复习判题与进度 HTTP 边界）
  → persistence/review_store.py（review_tasks 快照、答案与 evaluation_evidence_json）
```

错因双归因沿着同一条链路流动：`mistake_items.error_reason` 是学生自评，陪练模型把带证据的
`misconception.category` 交给 `turn_plan.normalize_misconception()` 复用证据/置信度门禁；
`tutoring_routes.py` 只在门禁通过后写入 `ai_error_reason` 与置信度。`build_tutor_turn_plan()`
按 AI → 学生自评 → `unknown` 兜底选择变式策略，并在变式题快照 `variationAttributionSource` 记录采信来源；
兜底的 `unknown` 只用于策略选择，跳过自评不会写入数据库。陪练在自评完成或跳过后，
由 `attribution.ts` 从线程消息取最后一条可信 AI 归因，并由 `MistakeAttribution.tsx` 与学生自评并列展示；
错题本也复用 `errorReasons.ts` 区分显示两种标签。

错题域不复制 OCR 或题目生成代码。`mistake_recognition.py` 通过函数注入复用教材能力，因此测试时能
直接替换为确定性识别器，也避免导入 ASGI 应用。

### 数据库迁移链路

数据库从早期本地文件/SQLite 到当前 PostgreSQL、领域 Store 和 Alembic 治理的历史，以及完全退出
SQLite 的三阶段路线，见[数据库设计与治理演进](database-evolution.md)。

```text
显式 CLI / Compose db-migrate
  → DATABASE_URL / POSTGRES_*
  → apps/api/persistence/migration_cli.py
  → Alembic env.py（schema_registry 的 6 个 metadata）
  → 0001 adoption
  → 0002 mastery-v2
  → 0003 assignment governance
  → 0004 teacher review + variation provenance
  → 0005 mistake_attributions + legacy column backfill
  → 0008 tutor_multimodal_input
  → 0009 tutor_tools_and_canvas
  → 0010 tutor_search_and_tools
```

`DatabaseStore` 及各领域 Store 只连接 PostgreSQL，且不执行 DDL；只有显式 Alembic 命令会修改生产
schema，并在 PostgreSQL 事务内持有 advisory lock。数据库测试通过 `PostgresTestCase` 创建一次性
数据库，普通 Store 测试在每个测试前清理业务表，legacy/adoption 测试则显式使用未迁移空库。旧的
`scripts/migrate_*.py` 仅保留兼容包装，事实来源是版本链和
`migration_support.py`。readiness 报告和健康检查会用 `autoFixable`/`manualActionRequired` 区分可自动补齐的
表/列/索引与需人工处理的字段、索引、外键或 orphan 数据；`mistake_items` 的旧归因列暂时保留，经过观察窗口后才考虑 contract/drop。
Compose 的 API 与 Worker 依赖一次性 `db-migrate` 成功退出，空库或旧库会先升级，迁移失败则不会启动业务进程。

## 前端依赖方向

```mermaid
flowchart LR
  Router["App.tsx / React Router"] --> Page["apps/* 页面编排"]
  Page --> Hook["状态机 Hook"]
  Page --> UI["展示组件"]
  Hook --> API["api/"]
  UI --> Shared["共享题型、公式和课程组件"]
  API --> Backend["/api"]
```

教材导入是参考实现：

- `TextbookImport.tsx` 只负责页面组合。
- `useTextbookImport.ts` 负责多文件队列、每项断点上传、独立轮询、模型切换和错误状态；页面只负责组合列表与右侧结果。
- `fileValidation.ts` 只包含纯校验和常量。
- `RuntimeSettings`、`TextbookLibrary`、`UploadPanel`、`PipelinePanel` 各自负责一个视觉区域。
  其中 `RuntimeSettings` 收在默认折叠的抽屉里：模型与 OCR 属于低频设置，不应把首屏让给它们而把上传挤到下方。
- `PublicationStatusBar` 只渲染发布状态机（草稿→审核中→已发布）和该状态下可用的动作，自身不持有 state；
  发布相关按钮从顶栏移出后，顶栏只保留导航与当前教材/模型标识。

互动试卷沿用相同分层：`TextbookApp.tsx` 组合内容预览，`usePaperPublication.ts` 负责显式发布状态流；
`PublishedPaperApp.tsx` 组合学生作答，`usePublishedLearningSession.ts` 负责刷新恢复、数据库重建后的旧会话
替换、离线批量补传和掌握度投影；`PaperLearningProgress.tsx` 只展示确定性学习证据，
`PaperQuestionProgress.tsx` 是题号与完成态的唯一展示位（顶栏和题目标题不再重复题号）。
答对后不立即切题：先让"回答正确"反馈可见 1.2 秒再自动推进，学生也可以点"继续下一题"跳过等待。
内容生产端使用 `PracticeWorkspace` 展示重新生成、审核和诊断信息，学生端使用
`StudentQuestionWorkspace` 表达作答、求助和反馈；两者只复用无副作用的 `QuestionAnswer` 与课程渲染器。
多小问由 `QuestionAnswer` 按 `subQuestionAnswers` 分小问提交，后端仅对声明为
`deterministic` 的小问自动判分，`tutor` 小问进入陪练但不会进入 mastery。课程、陪练历史和回退消息
统一通过 `RichText` 渲染普通文字与显式 `$...$` 数学片段，避免把普通文本整段送入公式解析器。
这种边界避免为了复用视觉外壳而把作者权限和内部术语带入学生任务流。

学生首页 `/learn` 是一条今日任务队列（班级作业 → 待确认错题 → 今日复习 → 待订正错题），数据由
`useStudentTodayQueue.ts` 并发读取作业指派、已发布练习、错题和复习进度。作业通过
`assignmentId` 打开学习会话，已发布试卷仍保留在队列下方作为自由练习。教师从 `/teacher` 管理本地班级、
成员和作业；`classroom_store.py` 按单次作业聚合学生完成状态和发布版本内知识点分布。

教师布置作业经过 `useAssignmentPlanning.ts` → `POST /api/classes/{classId}/assignment-plans` →
`AssignmentPlanningService` → `domain/assignment_planning.py`。服务只读取班级证据，使用
`normalized_name` 生成临时 `planningTopicKey`，不跨 publication 直接合并知识点 ID；模型若不可用或
输出越界则回退确定性目标。`AssignmentPlanReview` 确认后才调用 assignments API，Planning Store 在同一
事务中校验计划、发布版本、sourceFingerprint 和提醒确认，并以 `assignment_plan_id` 保证重复确认幂等。
选择生成个性化作业时，`createPersonalizedAssignment` 进入 `PersonalizedAssignmentService`，复用同一份脱敏
计划上下文，一次生成全班共享新题；成功后创建不同 publication 和可确认 final plan，失败不产生可指派成功状态。

错因归因不在确认页收集，而在陪练首轮由学生自评（见 `MistakeTutor.tsx`）：确认页的必填项只剩题干，
分类信息收在折叠抽屉里。跳过自评时**不写入任何值**——`unknown`（完全不会）是一种真实的学生自评，
与"没有回答"含义不同，混为一谈会污染 `turn_plan.py` 的出题策略。

学生的非正确作答由 `apps/api/routers/learning_routes.py` 编排写入 `MistakeStore`。稳定错题 ID 使用学生、试卷和题目
共同生成，因此在线提交、离线补传和重复请求都只更新同一条记录；纸质错题仍走 OCR 与人工确认链路。

错题页面新增复杂状态机时也遵循同样边界，不要把 API 请求重新塞回列表或表单组件。

## 开源能力复用清单

| 能力 | 当前复用 | 本项目只负责 | 不应自建 |
| --- | --- | --- | --- |
| SPA 路由 | [React Router](https://reactrouter.com/) | 页面标题、产品路由配置 | `pushState` 监听和动态参数解析 |
| Web API | [FastAPI](https://fastapi.tiangolo.com/)、[Pydantic](https://docs.pydantic.dev/) | 业务契约和依赖装配 | 请求解析、OpenAPI 生成、Schema 校验 |
| 数据访问 | [SQLAlchemy](https://www.sqlalchemy.org/)、[psycopg](https://www.psycopg.org/) | 表结构、查询和领域状态 | 连接池、SQL 转义、PostgreSQL 驱动 |
| PDF 文字层 | [pypdf](https://pypdf.readthedocs.io/) | 页数/字符边界和回退策略 | PDF 文件格式解析器 |
| 扫描 OCR | [MinerU](https://github.com/opendatalab/MinerU) | 子进程适配、产物路径和失败回退 | 版面分析、公式 OCR、图片提取模型 |
| 数学渲染 | [KaTeX](https://katex.org/) | 文本规范化和 React 包装 | LaTeX 排版引擎 |
| 浏览器回归 | [Playwright](https://playwright.dev/) | 关键用户流程和 API Mock | 浏览器控制、Trace、截图录像框架 |
| 语音 | Web Speech、Azure Speech、Qwen3-TTS | Provider 选择、缓存和回退 | 浏览器 TTS 或语音模型训练 |
| 容器编排 | [Docker Compose](https://docs.docker.com/compose/)、[Nginx](https://nginx.org/) | 服务配置和健康检查 | 自定义进程守护与反向代理 |

新增依赖时记录以下信息：官方仓库或文档、许可证、当前维护状态、前端体积或后端运行成本、替换掉的
自维护代码。仅为了少量格式化或一个简单状态值，不引入新依赖。

## 代码拆分判断

出现以下任一信号时检查拆分：

- 页面同时负责 API 请求、状态机和三块以上独立视觉区域。
- 路由函数同时负责协议校验、模型编排、数据库写入和文件操作。
- 同一段解析、错误回退或路径安全逻辑出现第二次。
- 测试必须 Patch ASGI 入口内部变量才能验证纯业务规则。
- 修改一个题型导致无关产品入口一起重新构建或回归。

不要只按行数切文件。拆出的模块必须能用一句话描述责任，并具有较少、稳定的输入输出。

## 注释规范

应写注释的地方：

- Provider 回退顺序及选择理由。
- 文件路径、MIME、大小、缓存等安全边界。
- PDF 分块和恢复状态机的不变量。
- 模型输出被截断、规范化或确定性修复的原因。
- 内存缓存与 PostgreSQL 真相来源的区别。
- 看似多余、但用于处理浏览器或第三方工具边界情况的代码。

不应写注释的地方：

- `setLoading(true)` 上方写“设置加载状态”。
- 为每个 JSX 标签重复中文说明。
- 与代码不一致的阶段计划或历史实现。

Python 公共模块和复杂函数使用 docstring；TypeScript 状态机 Hook、纯校验函数和存在隐含约束的组件
使用 JSDoc。注释变化应和行为变化在同一个提交中完成。

## 常见扩展路径

### 增加一种题型

1. 在 `domain/questions/contracts.py` 和前端 `types/` 扩展稳定契约。
2. 在 `domain/questions/pipeline.py` 添加模型输出规范化和质量检查。
3. 在 `QuestionAnswer.tsx` 或独立题型组件增加输入。
4. 在 `answer_evaluator.py` 添加确定性判题；无法确定性处理时再调用模型。核验阶段的
   `solverAgreement`（解答是否与来源答案一致）走的是另一条独立的确定性判等——
   `domain/questions/answer_solver.py`，同一条“确定性程序判对错，模型只提议”的原则，
   不要又让模型自证。两个模块调用路径不同（学生每次提交 vs 生成时的离线核验），
   延迟约束也不同，但不是完全独立：`answer_evaluator._check_single_answer` 在结构化
   归一化判否之后，会复用 `answer_solver.check_answer_agreement` 再做一次标量/显式解集
   符号等价兜底（科学计数法、根式、代数式展开和集合顺序），只用于挽回假阴性；所有候选
   确定冲突才判错，存在 undecidable 就回退，不会把判不了包装成 deterministic incorrect。
   新增题型如果需要符号层判等，直接复用 `answer_solver`，不要另起一套。
5. 增加后端单元测试和 Playwright 用户流程。

### 增加一个模型 Provider

1. 在对应 `*_runtime.py` 内增加适配，不修改页面业务组件。
2. 输出现有统一的 provider/model/fallback/error 记录。
3. 配置通过环境变量提供，不把凭据放入 API 或数据库。
4. 为失败、超时和回退增加测试及日志。

### 扩展错题复习任务

阶段四已经提供 `review_tasks`、复习 API、进度页和 versioned schedule；任务带 `scheduleVersion`、`sequenceNo`、`profile`、`supersededAt`，验证作答由 `variation_attempts` 追加保存，复习作答的
确定性判题证据由 `review_tasks.evaluation_evidence_json` 持久化，Evidence API 负责汇总单道错题的解释链。后续扩展时继续遵循同样边界：

1. 在错题域扩展任务契约和表，不复用教材上传任务表。
2. 复用 `QuestionPayload`、确定性判题和掌握度证据，不让模型直接修改状态。
3. 前端在 `apps/web/src/apps/mistake/` 下增加页面与 Hook，通过 React Router 注册子路径。
4. 将跨请求的复习状态保存在 PostgreSQL，不依赖进程内字典。

## 测试边界

- 纯函数：直接单元测试，不启动 FastAPI。
- Runtime：仅在模型/OCR/TTS 等外部边界使用替身；Store 使用隔离 PostgreSQL 夹具。
- API：FastAPI `TestClient` 验证协议、状态码、持久化结果和状态转换。
- DOM：Vitest + Testing Library，纯逻辑用 node、组件按文件用 jsdom；`src/test/setupDom.ts` 只补 jsdom 缺失的 `<dialog>` 方法，Escape、焦点圈定与焦点返回等原生模态行为放在 Playwright 断言。
- 用户路径：Playwright 固定 API 数据，验证真实浏览器中的跨组件流程。
- Docker：只验证镜像、网络、健康检查和启动配置，不在其中重复所有业务测试。

提交前命令以 `AGENTS.md` 和 `docs/development.md` 为准。

## 30 分钟代码阅读路线

先用 3 分钟阅读 `apps/api/app.py` 和 `apps/web/src/App.tsx`，认识组合根、角色入口与懒加载边界。剩余时间只选
下面一条路径跟踪，避免同时展开所有 import：

| 学习目标 | 建议阅读顺序 | 重点观察 |
| --- | --- | --- |
| PDF 如何变成题目 | `useTextbookImport.ts` → `apps/api/routers/textbook_routes.py` → `application/services/textbook_processing.py` → `application/services/question_processing.py` → `domain/questions/pipeline.py` | 可恢复上传、服务编排、模型输出门禁 |
| 长任务将如何后台化 | `runtime-governance-plan.md` → `infrastructure/files/upload_registry.py` → `persistence/schema.py` → `application/services/textbook_processing.py` | 运行快照、Job Store、租约、幂等与 Worker 边界 |
| 试卷如何安全发布新版 | `usePaperPublication.ts` → `apps/api/routers/publication_routes.py` → `publication_revision.py` → `persistence/learning_store.py` | 显式状态机、不可变版本、事务写入顺序 |
| 学生作答如何离线同步 | `PublishedPaperApp.tsx` → `usePublishedLearningSession.ts` → `apps/api/routers/learning_routes.py` → `persistence/learning_store.py` → `domain/learning/mastery.py` | 服务端按发布题目解析 knowledgePointId、幂等 attemptId、多小问可判性和最新不同题证据掌握度投影 |
| 教师如何生成并指派个性化作业 | `TeacherClassroomApp.tsx` → `useAssignmentPlanning.ts` → `apps/api/routers/classroom_routes.py` → `application/services/assignment_planning.py` → `persistence/assignment_planning_store.py` | 脱敏班级证据、确定性回退、教师审阅、确认式幂等指派 |
| 错题如何多轮陪练 | `useMistakeTutor.ts` → `apps/api/routers/tutoring_routes.py` → `application/services/stateful_tutor.py` → `persistence/tutoring_store.py`；每轮另写 `run_snapshots` | 有限上下文、确定性判题、状态转换权限；同一 `runId` 串联启动、工具策略、完成/失败事件且不保存学生原文 |
| 内容工作台如何评测后切换陪练模型 | `RuntimeSettings.tsx` → `useTextbookImport.ts` → `POST /api/tutor-model-evaluations` → `application/services/tutor_model_evaluation.py` → `GET /api/tutor-model-evaluations/{run_id}`；确认应用后调用 `POST /api/tutor-models/select` | 当前/候选模型显式配对调用，不影响学生当前模型；50 条已确认合成案例中仅 42 条文本进入预览，图像未传入模型前排除；学生请求不传模型偏好 |

最后运行对应测试，把一个断言临时改坏再恢复，观察哪条业务约束在保护流程。推荐只跟踪一条请求，不要从最长
文件开始通读整个仓库。

## 已知架构债务

- PDF 完成和批次处理已有独立应用服务，并由 PostgreSQL Job Store 与单 Worker 异步执行；HTTP 只返回
  `202 + jobId`。后续长任务应注册同类 handler，不复制任务领取、续租和重试循环。
- `persistence/app_store.py` 只负责应用需要的教材/学习 Store 组合；错题、陪练和复习仓储继续独立。
- 模型/OCR 的运行时选择是进程级全局状态，不适合多用户公网服务。
- 文件资源仍保存在本地目录，横向扩容前需要对象存储。

这些项目属于生产化边界，不阻塞个人 Demo。异步队列、运行快照与熔断设计详见 [ADR-004](adr/004-postgres-job-store-and-circuit-breaker.md)。

### 提示词维护链路

`prompts/catalog.json → prompts/templates/*.txt → PromptStore 归档/发布指针 → freeze_prompts → render_prompt → 生成/陪练/评测 → promptTemplates 审计`。
内容平台页面位于 `apps/web/src/apps/prompts/`，网络适配在 `apps/web/src/api/prompts.ts`，
状态与操作在 `usePromptManager.ts`，页面 `PromptManagerApp.tsx` 只组合界面。
`routers/prompt_routes.py → persistence/prompt_store.py → prompt_revisions / prompt_heads / prompt_release_events`
提供草稿、预览、乐观发布和回滚；迁移 `0013_prompt_management` 增加三张表。
首批迁移四个生成阶段、陪练两段和评测提示词；审核、变式和旧单阶段模板仍由原模块维护。
新增或修改模板时检查声明变量、递增版本，并运行模板保真和相关业务测试。
模板不能承载 Python 表达式；上下文选择、输入裁剪和质量门禁留在领域/应用服务。
详见 [提示词维护说明](../apps/api/prompts/README.md)。


### 可选公网请求保护

app_factory 装配 public_protection.py 中的进程内保护，PUBLIC_PROTECTION_ENABLED 默认 false；
不替代角色、资源归属和会话验证。启用时，每客户端默认 120 次/60 秒普通请求，
6 次/60 秒及 60 次/24 小时模型工作请求，同时最多 2 个模型路由请求。
健康检查与 OPTIONS 豁免，普通 GET 读取不占模型工作额度。计数进程内保存，重启重置，
多副本与后台 Worker 不共享该并发限制。TRUST_PROXY_HEADERS 默认 false，仅可信代理后才启用。
Content-Length 超过 12 MiB 返回 413 REQUEST_TOO_LARGE，无效长度返回 400 INVALID_CONTENT_LENGTH；
无该头的流式请求需由网关限制。配额超限返回 429 PUBLIC_RATE_LIMITED，并发超限返回
429 MODEL_CONCURRENCY_LIMITED；429 包含 Retry-After，沿用标准 problem-details 和请求 ID。
认证与角色拒绝（401/403）同样经过请求限流与体积检查、带请求 ID 和安全头；模型并发槽只在请求通过
会话与角色检查且确实要调用模型时占用。教材讲解 `POST /api/courseware/{id}/source-search/explain`
计入模型工作额度，同一路由下的检索与证据预览不计。

### 课件扩展链路（2026-10-12）

`courseware_coverage` 汇总当前来源完整页段的缺口；`quality_review_courseware` 把当前规划及保留批次的未发布课件加入“我的教材 → 待我复核”。
`courseware_completion` 在相同来源/章节锁下读取覆盖与任务状态，按连续、可用、未规划且未生成的原页分批；已有任务/规划引导继续原流程，不写入规划或审批。前端 `useCoursewareCoverage` 管理请求与来源变化，`coursewareCompletionView` 负责建议可选状态；选择页段仅填写既有规划表单。规划读取失败时不将其当作“没有规划”。
已确认且生成完成的规划可按建议“补齐”：`create_plan(supplement=True)` 把旧规划转入 `retainedBatches`，`domain/courseware/batches.py` 让列表、读取、编辑、重做、发布、复核收件箱与任务回写同时接受当前规划和保留批次；前端 `useCoursewarePlanWorkflow` 的补齐模式在已确认规划之上打开新建表单并保留已有课时列表。
AI 初审：`persistence/ai_review_store.py` 只追加保存结论（迁移 0026），`domain/contracts/ai_review.py` 定义严格模型输出与状态视图，`application/services/courseware_ai_review.py` 估算并执行审核任务；前端 `CoursewareAiReviewPanel` + `useCoursewareAiReview` 显示分流与问题定位，批量确认调用原有教师审核接口；来源复核页的 `SourceCaseAiOpinion` 只展示参考意见。
`courseware_publication` 读取不可变发布 → 白名单讲解 → 既有 LessonMediaService/VoiceTutorService；不复制渲染、语音轮次或答案规则。
`courseware_assets` 从保存的 ChapterRegion 推导裁图；缺坐标明确回退原页。恢复命令为 `scripts/restore-quality-review.py` 和 `scripts/restore-courseware-drafts.py`，只恢复待审，不复建批准。

人工评测位于 `evaluation/benchmark/admission.py`（快照双审与独立身份登记）和 `formal.py`（50 案覆盖、完整两臂、离线盲审与分歧阻断），继续复用 `blind_review.py` 和 `statistics.py`。
`evaluation/benchmark/readiness.py` 只读检查候选、身份与已有审批，复用入集和覆盖校验，输出安全原因码与缺口；不会创建人工批准或排名。
`evaluation/chapter/material_candidates.py` 用既有 pypdf、来源句子和 ChapterCreate 协议准备受限页段，固定 PDF/来源哈希并保留原始文字层；粘连、空文本与公式风险仅标待核对，不自动修正。候选保持 private/pending/count=false，原 PDF 和产物只放忽略目录。
