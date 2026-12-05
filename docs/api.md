# API 接口

前端独立部署时可设置 `VITE_API_ORIGIN`；请求路径和响应契约不变，教材预览图片与 API 请求使用同一后端来源。未设置时使用同源 `/api`。此配置不包含密钥，不替代 Cookie/CORS 的身份验证配置。

可选云端适配复用现有 ModelRuntime 和 OCRRuntime：配置 DEEPSEEK_API_KEY 后模型目录显示
DeepSeek；配置 OPENAI_COMPATIBLE_BASE_URL/API_KEY/MODELS 后显示通用 OpenAI 兼容接口（provider
`openai_compatible`，用于跨厂商模型评测）。JSON 响应仍经过本地结构校验；MinerU 优先使用本机命令，不可用时可通过
MINERU_API_KEY 使用云端上传、轮询和产物下载。云端 OCR 会向所配置服务上传教材页；
启用前确认材料允许发送。API 与 Worker 必须使用同一组配置，密钥不进入任务快照或前端。
现有 Codex/Ollama/Mock 和本机文件目录配置保持兼容。


开发环境默认地址为 <http://127.0.0.1:8010>，前端通过同源 `/api` 路径调用。

`/`、`/learn`、`/studio`、`/studio/metrics`、`/teacher`、`/mistakes` 是前端页面路径，不是 API。错题拍照确认使用独立的
`/api/mistakes` 命名空间。

FastAPI 交互文档启动后可从以下地址查看：

- Swagger UI：<http://127.0.0.1:8010/docs>
- OpenAPI JSON：<http://127.0.0.1:8010/openapi.json>

Swagger/OpenAPI 的版本号由 `apps/api/pyproject.toml` 的 `project.version` 读取，发布时不再单独修改应用工厂。

前端 API 类型由应用自身的 OpenAPI 文档生成，不要手工修改
`apps/web/src/types/generated/api.ts`。接口响应模型变更后，在 `apps/web` 目录执行：

```bash
pnpm generate:api  # 重新生成
pnpm check:api     # 只校验，过期时返回非零状态
```

生成器使用与 API 应用相同的 `app.openapi()`；生成类型只作为 API 层的契约，页面领域类型仍可通过适配器保留。

## 身份与权限

`AUTH_MODE=demo` 是本机可信操作者、合成数据的匿名演示模式；Compose Web 和 PostgreSQL 只绑定回环接口。
`AUTH_MODE=protected` 要求 HTTPS、`AUTH_COOKIE_SECURE=1` 和至少 32 字符的 `TEACHER_BOOTSTRAP_SECRET`，否则 API 启动失败。
教师用引导凭证创建会话，再签发 24 小时一次性学生邀请；会话为服务端存储的 12 小时 opaque token，数据库仅保存哈希。
浏览器使用 HttpOnly、SameSite=Strict、Secure Cookie；退出会撤销服务端会话。写请求校验 Origin，学生 learnerId 由会话决定，跨学生资源访问返回 404。

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| `GET` | `/api/auth/config` | 返回是否启用受保护模式；不返回凭证或会话信息 |
| `POST` | `/api/auth/sessions` | 用教师引导凭证或一次性学生邀请创建会话；凭证只放 JSON body，不放 URL |
| `GET` | `/api/auth/sessions` | 返回当前会话角色、学生身份和过期时间 |
| `DELETE` | `/api/auth/sessions` | 撤销当前会话并清除 Cookie |
| `POST` | `/api/auth/invites` | 教师签发 24 小时一次性学生邀请，响应中的令牌仅显示一次 |
| `DELETE` | `/api/auth/sessions/{sessionId}` | 教师撤销指定服务端会话 |

## 来源关联章节课程

章节使用已有 OCR 产物，来源可指定上传任务及页范围，或提供有页码的文本。页码/区域、来源版本和指纹随修订保留。

来源 `pageFlags[].flags` 和 `pages[].flags` 支持 `formula_mismatch`，表示人工发现 OCR 公式与原页不一致。
该标记随来源修订持久化并阻止章节发布及课件确认和发布；应通过 `POST /api/chapters/{id}/revisions` 提交核对后的新来源并重新审核。
公式结构损坏也会生成来源 `issues`，现有来源在发布边界重新校验。自动结构检查不证明符号或数值识别正确。
工作台接口用于教师审阅；学生只读取已发布视图并提交自己的答案与原文依据。
数学作答复用已有学习证据与掌握度，英语作答单独记录，不进入数学定量门槛。

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| `POST` | `/api/chapters` | 创建数学或英语章节来源草稿 |
| `GET` | `/api/chapters` | 教师列出章节工作台摘要，草稿不属于学生目录 |
| `DELETE` | `/api/chapters/{chapter_id}` | 教师软删除课程，取消当前生成任务，保留来源、发布及作答记录；已删除课程返回 `404` |
| `GET` | `/api/chapters/{chapter_id}` | 教师读取来源修订、当前课程与复核项 |
| `POST` | `/api/chapters/{chapter_id}/revisions` | 追加来源修订，保留历史发布版本与作答 |
| `POST` | `/api/chapters/{chapter_id}/generate` | 从当前来源生成有限课程模板；不调用新 OCR，不自动发布 |
| `POST` | `/api/chapters/{chapter_id}/generate-ai` | 携带 `expectedRecordVersion`，以 `202` 返回绑定来源快照的 AI 草稿任务 |
| `GET` | `/api/chapters/{chapter_id}/sources/{revision_id}/pages/{page}/preview` | 教师查看对应修订的原 PDF 页 PNG；无原文件返回 `404`，原文件变化或渲染失败返回 `409` |
| `PUT` | `/api/chapters/{chapter_id}/lessons/{lesson_id}` | 教师补齐来源关联检查题与评分依据；修改后需要重新复核 |
| `PATCH` | `/api/chapters/{chapter_id}/lessons/{lesson_id}/review` | 显式批准或要求修改；不能绕过来源完整性门禁 |
| `POST` | `/api/chapters/{chapter_id}/publish` | 所有当前课程通过复核后，创建已有课程体系中的不可变发布版本 |
| `GET` | `/api/chapters/{chapter_id}/published` | 学生读取已发布课程的安全投影；可用 `publicationId` 回看固定版本，不含标准答案和内部复核字段 |
| `POST` | `/api/chapters/{chapter_id}/attempts` | 以 `attemptId` 提交答案与独立 `evidenceRefs`；服务端判定，证据不足保持 `needs_review` |
| `GET` | `/api/chapters/{chapter_id}/attempts/{attempt_id}` | 恢复当前学生的提交与反馈，其他学生不可读取 |
| `GET` | `/api/chapters/{chapter_id}/review-attempts/{attempt_id}` | 教师按作答编号读取英语提交，用于人工复核；学生不能访问 |
| `PATCH` | `/api/chapters/{chapter_id}/attempts/{attempt_id}/review` | 教师追加英语待复核简答的审核决策，保留原始作答与判定，不写数学掌握度 |

章节创建请求及章节/发布/列表响应含 `teachingMode: practice | tutorial`，默认 `practice` 兼容旧课程；
自动教材制作使用 `tutorial`。教程 AI 草稿包含学习目标、讲解、教材示例和总结四个带来源引用的内容块，
不含检查题；作者与学生响应中的 `questionPayload.question` 为 `null`，前端隐藏作答面板。
教程复核与发布校验内容块引用，并要求教师批准，不要求虚构答案；模板出题、题目编辑及作答接口对教程返回 `409`。
`GET /api/chapters` 摘要新增 `uploadId`（最初来源上传）和 `pageStart`（最初章节起页），供列表按一本教材归并及目录排序。
旧版阅读草稿保留，保留在原教材历史区；制作新教程后目录与数量只统计教程章节，教师可显式重新制作讲解教程，不自动覆盖旧草稿或发布版本。

来源修订、课程编辑及审核请求必须携带当前 `expectedRecordVersion`，陈旧页面返回 `409` 并要求刷新重审。学生作答省略 `learnerId` 时由会话解析；显式传入其他身份会被拒绝。章节发布使用现有课程存储，但旧数学试卷目录和学习会话不能绕过章节依据判定，学生使用 `/learn/chapters/{chapterId}?publicationId=...` 分享链接。

教师管理响应增加 `generationJobId`，刷新后用既有 `/api/jobs/{jobId}` 恢复状态；来源页增加由服务端生成的
`previewUrl`，来源修订保存 `sourceFileSha256`。预览不接受客户端文件路径，校验上传目录、内容哈希和修订页范围；
响应为 `private, no-store`，受保护模式下学生不能读取原页接口。粘贴文本的来源没有原页预览。
来源请求和修订响应支持 `sourceTitle`、HTTPS `sourceUrl`、`attributionText`，随许可和页面进入来源指纹；
后续视频分镜保留这些归属信息。填写来源字段不等于许可已经人工确认。

AI 任务同一来源/记录版本重复入队返回同一任务，单次执行失败后由教师通过既有任务重试接口追加一次预算；
不自动重复消耗模型用量。任务固定 generation Runtime 非密钥配置、Prompt/Schema 哈希和来源指纹，
来源或课程被编辑后拒绝旧结果，取消时清理尚未审核的生成草稿。数学草稿包含概念、条件、例题、三级提示和检查题；
英语覆盖词义、指代、明示信息和推断，答案变体与评分要点只是待审建议。引用校验只能证明定位存在，不能证明语义正确。
所有草稿仍需教师显式审核才可发布；教师保存数字答案及改写题干后，课程块与判题内容同步。
编辑字段增加 `exampleText`、`hints` 和 `teacherVariants`；英语原文阅读块不被 `conceptMarkdown` 覆盖。

实施、测试与真实教材人工验收边界见 [A/B 计划](chapter-ab-implementation-plan.md)。

## 系统内质量复核

受保护模式仅教师可访问，演示模式用于可信本机数据。审核者身份从服务端取得，
`displayName` 只作显示备注；当前共享教师账号与演示身份都不能证明独立双审。

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| `POST` | `/api/quality-reviews/packages` | 导入带来源 URL/许可/版本/哈希、定位及预期/实际的案例包；拒绝客户端文件路径与计数字段 |
| `GET` | `/api/quality-reviews/packages` | 列出复核包与待审/已记录意见数量 |
| `GET` | `/api/quality-reviews/inbox` | 教材/章节复核收件箱；按 `chapterId`、`uploadId` 筛选当前来源案例和当前发布版本的媒体待办 |
| `GET` | `/api/quality-reviews/packages/{package_id}/cases` | 列出该包固定版本的案例 |
| `GET` | `/api/quality-reviews/cases/{case_id}` | 查看来源定位、预期/实际、指纹、版本和意见历史 |
| `GET` | `/api/quality-reviews/cases/{case_id}/source-page` | 校验受管 PDF 哈希后返回指定原页 PNG；无受管素材拒绝预览 |
| `POST` | `/api/quality-reviews/cases/{case_id}/revisions` | 携带旧 `expectedRecordVersion` 创建新输入/预期/实际快照，保留旧修订与意见 |
| `POST` | `/api/quality-reviews/cases/{case_id}/decisions` | 携带 `expectedRecordVersion` 追加决定和理由；旧版本冲突返回 `409` |

案例的 `sourceKind` 与 `counted` 由服务端决定，开放教材案例不计人工金标准。
来源通过 `sourceAssetId` 对应的配置受管素材或已有 `uploadId` 解析，服务端校验实际 SHA-256 与原页摘录；文件路径不接受客户端指定。`sourceVerifiedHash` 记录实际文件哈希。来源核验未完成时决定保持 `provisional`，状态为 `decision_recorded_pending_source`，不能宣称教材验收通过。
保存人工意见不占模型工作配额。可用范围和未完成的人工条件见[验收记录](quality-media-voice-acceptance.md)。

收件箱的 `chapterId` 与 `uploadId` 同时提供时取交集。`includeReviewed` 默认 `false`，控制来源案例 `items` 是否包含已完成决定；`pendingCount`、`reviewedCount`、`unlinkedCount` 始终统计该筛选范围，`total` 是返回的 `items` 数量。待审包括未核验、待人工复核、已记录临时决定及要求修改的案例；接受或拒绝当前版本视为已记录最终意见。

案例附带服务端生成的 `sourceTitle`、`sourceKey`、`uploadId` 和 `chapterIds`。来源关联要求服务端已核验文件 SHA-256，与章节最新来源修订的文件哈希相同，且案例页码同时位于修订范围和实际页面快照中；旧修订、已删除章节和客户端标题不能制造关联。`sourceKey` 用于分组，同名不同 PDF 不合并；它不授予来源验证或发布权限。没有关联章节的旧案例仍在全局收件箱中保留。

`mediaTasks` 来自未删除章节的当前发布快照及媒体系列最新版本，包含 `mediaId`、`chapterId`、`publicationId`、`lessonId`、`sourceRevisionId`、`sourceKey`、`uploadId`、`version`、`title`、`status`。媒体来源绑定该发布快照，可能与最新未发布教材修订不同；其分组键取冻结来源 SHA-256，无有效哈希时按发布 ID 隔离，不能借用当前草稿的来源。`mediaPendingCount` 统计草稿、等待一致性审核、检查失败及要求修改的最新媒体；渲染中的媒体可显示进度，但不计入待审数。来源案例接受不会改变课程或媒体状态。

### 受限模型对照与匿名评分

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| `GET` | `/api/quality-review-runs/models` | 已配置的真实模型目录；不调用模型 |
| `POST` | `/api/quality-review-runs` | 固定案例版本与 A/B 分配，排入共享 Worker；唯一模型工作配额端点 |
| `GET` | `/api/quality-review-runs` | 当前审核者的运行记录 |
| `GET` | `/api/quality-review-runs/{run_id}` | 查询进度、冻结输入、匿名输出与人工评分；读取不启动任务 |
| `POST` | `/api/quality-review-runs/{run_id}/cancel` | 请求取消，正在执行的外部调用受原超时约束 |
| `POST` | `/api/quality-review-runs/{run_id}/ratings` | 对成功的两臂输出提交 A/B 通过、偏好与理由；重复评分返回 `409` |
| `GET` | `/api/quality-review-runs/{run_id}/summary` | 人工评分的探索性配对统计；`formalRankingAvailable=false` |
| `GET` | `/api/quality-review-runs/gold-export` | 检查受信作者、不同身份双审、固定版本/指纹与 50 案覆盖门槛；不足时 `ready=false`、`jsonl=null` |

模型目录与创建校验共用生成角色能力门禁，已知 embedding-only 模型不出现在对照选项中，提交此类模型会被拒绝。
`GET /api/models` 的 `modelDetails.capabilities` 可包含 `embeddings`，其 `roles` 为空，不作为生成/审校/陪练候选。

创建体含 `caseIds`（1～6 个不重复案例）、`taskInstruction`、不同的 `baseline` / `candidate`
（`provider` / `model`）、`perCallTimeoutSeconds`（1～60）、`totalBudgetSeconds`（1～300）、
`maxOutputTokens`（100～700）。运行固化来源、输入、输出指纹及 `recordVersion`，排队时间也计入总预算。
完成前与成功案例全部评分前保持匿名，失败臂不可评分，不自动重试收费调用；未知 Token/货币成本保持 `null`。
当前共享教师和演示身份不能证明独立个人身份，公开教材与合成夹具不计正式人工金标准。

## 教学视频

教师媒体入口接收已发布教程的 `chapterId`、`publicationId`、`lessonId` 与 `sourceRevisionId`。
分镜与来源原句匹配，修订创建不可变新版本；渲染成功后仍需人工审校和显式发布。

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| `POST` | `/api/lesson-media/drafts` | 创建来源关联分镜草稿 |
| `GET` | `/api/lesson-media/lessons/{chapter_id}/{publication_id}/{lesson_id}` | 列出该教程的媒体版本 |
| `GET` | `/api/lesson-media/{media_id}` | 教师读取分镜、来源快照、任务与一致性检查 |
| `GET` | `/api/lesson-media/{media_id}/asset` | 教师读取待审 MP4，禁止公共缓存 |
| `GET` | `/api/lesson-media/{media_id}/captions` | 教师读取待审 VTT 字幕 |
| `POST` | `/api/lesson-media/{media_id}/revisions` | 按 `expectedVersion` 创建片段修订，重新渲染与审校 |
| `POST` | `/api/lesson-media/{media_id}/render` | `202` 创建有界渲染任务，复用通用 job 状态/重试接口 |
| `DELETE` | `/api/lesson-media/{media_id}/render` | 请求取消当前版本渲染 |
| `POST` | `/api/lesson-media/{media_id}/review` | 服务端审核者追加批准或要求修改，不接受客户端审计身份 |
| `POST` | `/api/lesson-media/{media_id}/publish` | 一致性与人工批准通过后发布固定媒体版本 |
| `GET` | `/api/chapters/{chapter_id}/media/published` | 使用 `publicationId`、`lessonId` 读取学生安全的已发布媒体目录 |
| `GET` | `/api/chapters/{chapter_id}/media/published/{media_id}/asset` | 按来源、发布和分发范围校验后读取 MP4 |
| `GET` | `/api/chapters/{chapter_id}/media/published/{media_id}/captions` | 同一已发布版本的 VTT 字幕 |

媒体记录包含 `sourceSnapshot`、`scenes`、`distributionScope`、`consistencyReview`、`durationSeconds`
与产物哈希；学生目录只返回播放 URL、字幕 URL 和必要来源信息。
视频第一版目标为 60～120 秒，渲染任务有 10 分钟上限及有限重试。
`local_only` 来源不能通过学生媒体目录或资源接口分发。观看不创建作答或掌握度记录。

## 当前步骤语音追问

受保护模式须学生会话，`X-Learner-ID` 与会话一致；恢复及写操作还须 `X-Voice-Session-Token`。
语音会话固定到已发布课程内容块，不接受检查题标准答案作为上下文。

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| `GET` | `/api/voice/status` | 查询可选转写能力，不含学生数据或本地模型路径 |
| `POST` | `/api/voice/sessions` | 创建当前发布步骤的语音会话，返回一次恢复凭据 |
| `GET` | `/api/voice/sessions/{session_id}` | 验证学生归属和凭据后恢复转写/对话 |
| `PUT` | `/api/voice/sessions/{session_id}/transcript` | 保存手动或浏览器识别草稿，不能自动作答 |
| `POST` | `/api/voice/sessions/{session_id}/transcribe` | 转写最长 60 秒、最多 16 MB 的受支持音频，返回待确认文本和置信诊断 |
| `POST` | `/api/voice/sessions/{session_id}/confirm-transcript` | 确认具体转写版本，陈旧版本返回 `409` |
| `POST` | `/api/voice/sessions/{session_id}/responses` | 按 `turnId`、转写版本与 `expectedGeneration` 请求有界追问，重复轮次幂等 |
| `POST` | `/api/voice/sessions/{session_id}/responses/stream` | 以 SSE（`text/event-stream`）流式返回语音追问分片（`delta` / `done` / `error`），降低首字延迟并保持相同的凭据与版本并发约束 |
| `GET` | `/api/jobs/{job_id}/events` | 以 SSE（`text/event-stream`）推送后台任务进度（`progress` / `complete` / `error`），支持 `poll_interval_ms` 与 `max_seconds` 有界参数 |
| `POST` | `/api/voice/sessions/{session_id}/cancel` | 推进响应代际，旧结果不得覆盖，取消不占模型工作槽位 |

原始录音在转写期间临时保存并清理，持久化会话文本与确认记录。
未配置实际模型/转写能力时明确返回不可用，不以静态替身充当真实模型；浏览器可回放录音或手动确认文本。
语音追问与学习作答分开，不更新掌握度；响应朗读复用既有 `/api/tts` 及浏览器回退。

## 健康与运行时

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| `GET` | `/api/health` | 检查 API、数据库连接和 schema readiness；成功响应包含 `schema: current`；schema 落后时返回 `503 + SCHEMA_OUT_OF_DATE`，details 会列出缺失表/列/索引/外键及 orphan count，并以 `autoFixable`/`manualActionRequired` 区分可自动补齐项与需人工处理项，不会等业务查询触发缺列 `500` |
| `GET` | `/api/system/dependency-preflight` | 环境依赖自检（MinerU/pypdf/Ollama/Codex CLI/Azure Speech/Qwen3-TTS/PostgreSQL）：`response_model=DependencyPreflightReport`，返回 `{ok, checks: [{key, label, ok, detail, optional}]}`；任何一项检查内部失败都会被收敛成 `ok: false` 的记录而不是异常响应，整体 `ok` 只看非 optional 项（当前只有 `pypdf`、`postgresql` 是必需项）。前端页面见 `/studio/dependency-preflight` |
| `GET` | `/api/models` | 返回可用 Ollama、Codex、DeepSeek、OpenAI 兼容接口和 Mock 模型；每个模型附带 `modelDetails`（角色、能力标签、上下文上限、延迟/成本级别、回退建议、健康状态） |
| `POST` | `/api/models/select` | 切换当前进程使用的生成模型 |
| `GET` | `/api/review-models` | 返回当前统一审核模型和可用模型目录 |
| `POST` | `/api/review-models/select` | 切换后续题目使用的统一审核模型（文字与图片共用） |
| `GET` | `/api/tutor-models` | 返回错题陪练独立使用的模型目录 |
| `POST` | `/api/tutor-models/select` | 切换后续陪练轮次使用的模型，不影响生成/审核/OCR 选择 |
| `POST` | `/api/tutor-model-evaluations` | 内容工作台从 50 条已确认合成案例中选 42 条文本案例，发起当前陪练模型与候选模型的配对评测；8 条图像案例待实际传图后纳入。返回进程内任务 ID，不会自动切换模型 |
| `GET` | `/api/tutor-model-evaluations/{run_id}` | 轮询配对评测进度；完成后返回总体统计、任务维度汇总和逐题输出，服务进程重启后记录会丢失 |
| `GET` | `/api/ocr` | 返回 OCR provider 和自动探测结果 |
| `POST` | `/api/ocr/select` | 切换 `auto`、`mineru` 或 `pypdf` |
| `GET` | `/api/tts/status` | 返回当前 TTS provider 和可用状态 |
| `GET` | `/api/metrics/model-calls?days=7` | 模型调用边界指标聚合（只读）：按 runtime/task/provider/model 分组的调用数、失败数、平均耗时、输出 token 合计，以及提示词稳定段占比 `stablePromptShare`（未做前缀切分的调用为 `null`，不计入分母） |
| `GET` | `/api/reports/learning-cost?learnerId=local-demo&days=7` | 学习效果与模型成本代理指标联合报告；学习为学生累计快照，模型为全局最近窗口，成本不表示货币金额或因果关系 |

## 班级、作业与教师看板

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| `GET` | `/api/learners` | 教师读取班级花名册。仅 `demo` 模式下学生界面会读取名单用于本机身份选择；受保护模式拒绝学生访问 |
| `GET` | `/api/classes` | 列出本地单库中的教学班级和成员数 |
| `POST` | `/api/classes` | 创建班级；受保护模式仅教师会话可用 |
| `GET` | `/api/classes/{classId}` | 读取班级、成员和已布置作业 |
| `POST` | `/api/classes/{classId}/members` | 添加或更新一个 `learnerId` 的班级成员 |
| `POST` | `/api/classes/{classId}/assignment-plans` | 根据班级和一份已发布互动试卷生成并保存分析草稿；只读聚合证据，不创建 assignment |
| `GET` | `/api/classes/{classId}/assignment-plans/{planId}` | 恢复作业计划草稿、目标、证据引用、覆盖度和提醒 |
| `POST` | `/api/classes/{classId}/assignment-plans/{planId}/personalized` | 根据仍有效且有班级个性化证据的草稿，一次生成 1–5 道新题并返回可确认的最终 plan；模型回退、坏答案或质量门禁失败均失败关闭 |
| `POST` | `/api/classes/{classId}/assignments` | 确认计划后指派已发布互动试卷；必须携带 `planId`、`publicationId`、`sourceFingerprint` 和 `confirmWarnings`，同一计划重复确认幂等 |
| `GET` | `/api/classes/{classId}/dashboard?assignmentId=...` | 返回该班级某次作业的完成率、学生进度和知识点掌握分布；不传 assignmentId 时读取最近一次作业 |
| `GET` | `/api/classes/{classId}/assignments/{assignmentId}/lecture-checklist?limit=5` | 只读返回该作业的共性错题、错因分布、涉及学生和 `evidenceRefs`；`limit` 为 1–50，按涉及人数、错误率、原题序排序，最新作答去重，教师最新 `overturned` 覆盖展示，缺失错因保留为 `unknown`，并返回 `attributionSource` 与对应的 `mistakeEvidenceRef` |
| `POST` | `/api/classes/{classId}/assignments/{assignmentId}/reviews` | 追加教师复核、推翻判定或知识点掌握度覆盖；原始作答和 AI 判题不被改写 |
| `GET` | `/api/assignments?learnerId=local-demo` | 返回学生所属班级的作业及服务端派生进度 |

生成模型、统一审核模型和 OCR 选择目前是 FastAPI 进程级状态，不按用户或教材隔离。
`modelDetails.health` 是进程内连续失败计数（阈值 3 次），只用于候选筛选提示；它不会改写任何
已开始运行的审计快照，成功调用会立即复位。

## 题目与教材导入

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| `GET` | `/api/question` | 返回内置示例题和讲解 |
| `POST` | `/api/textbook/import` | 上传单页图片或小 PDF，返回一道结构化题目；题目包含 `sourceProvenance`，模型运行记录的 `stages` 标识原题抽取、独立求解、答案核验和教学脚本阶段；题目的 `verification.solverAgreement` 由确定性符号等价判等（`answer_solver.py`）算出，不是模型自报，详情见 `verification.solverCheck`（`status: agree/disagree/undecidable`、`method`、`solverVersion`） |
| `POST` | `/api/uploads/init` | 初始化最大 500 MB 的 PDF 分块任务 |
| `PUT` | `/api/uploads/{uploadId}/chunks/{index}` | 幂等上传一个 5 MB 分块 |
| `GET` | `/api/uploads/{uploadId}/status` | 查询上传、OCR 和生成进度 |
| `POST` | `/api/uploads/{uploadId}/complete` | 创建 PDF 合并、OCR 与整本生成任务，返回 `202 + jobId`；支持 `Idempotency-Key` |
| `POST` | `/api/uploads/{uploadId}/batches/{batchId}/process` | 创建后续批次处理或重生成任务，返回 `202 + jobId` |
| `POST` | `/api/uploads/{uploadId}/full-paper` | 快速预览后排队整卷生成任务（默认上限 100 题）；Worker 会先生成 `summary.qualityReport`，阻断项存在时暂停模型调用；显式 `MODEL_PROVIDER=mock` 时仅保留 OCR 来源题干并返回标记为 synthetic 的预览，答案与讲解待人工确认且题目保持 `needs_review`，不会直接发布；返回 `202 + jobId`；支持 `Idempotency-Key` |
| `GET` | `/api/uploads/{uploadId}/full-paper/summary` | 读取整卷任务按批次持久化的成功/失败/隔离/跳过汇总、`summary.qualityReport`、各批次 `examIRByBatch` 和题目载荷；批次循环连续命中系统性失败（API key 过期/配额耗尽、429 限流、上游超时）达到阈值时会提前停止剩余批次，此时 `summary.haltedEarly=true` 且 `summary.haltReason` 给出具体原因（如 `rate_limit: 429 ...`），已成功批次不受影响 |
| `POST` | `/api/uploads/{upload_id}/courseware/whole-book` | 教师明确选择整本教材制作后创建或恢复同一来源任务，返回 `202` 与完整批次进度；试卷材料拒绝进入此流程 |
| `GET` | `/api/uploads/{upload_id}/courseware/whole-book` | 读取该教材最近一次整本任务及批次状态；未启动时返回 `404` |
| `GET` | `/api/courseware/whole-book-runs/{run_id}` | 读取整本任务状态、已完成页数、当前批次和异常信息 |
| `POST` | `/api/courseware/whole-book-runs/{run_id}/pause` | 用唯一 `commandId` 请求暂停续做，返回 `202` |
| `POST` | `/api/courseware/whole-book-runs/{run_id}/resume` | 用唯一 `commandId` 从未完成批次继续，返回 `202` |
| `GET` | `/api/jobs/{jobId}` | 教师查询后台任务状态、进度、结果或失败详情；受保护模式下学生仅能查询自己发起的错题图片导入任务，响应去除运行时错误详情 |
| `POST` | `/api/jobs/{jobId}/cancel` | 教师取消任意任务；受保护模式下学生只能取消本人错题图片导入任务 |
| `POST` | `/api/jobs/{jobId}/retry` | 教师重试任意失败任务；受保护模式下学生只能重试本人错题图片导入任务 |
| `POST` | `/api/uploads/{uploadId}/questions/{sourceQuestionKey}/regenerate` | 修复单题；传 `refreshOcr=true` 时先重新 OCR |
| `GET` | `/api/uploads/{uploadId}/review-queue` | 返回题目审核队列；每项包含 `provenance`、`issues`、`stageRuns` 和当前题目载荷 |
| `GET` | `/api/uploads/{uploadId}/review-queue/{sourceQuestionKey}` | 读取单题来源证据、诊断和阶段运行摘要 |
| `POST` | `/api/uploads/{uploadId}/questions/{sourceQuestionKey}/stages/{stage}/rerun` | 从指定阶段开始，重跑该阶段及下游；核验非 `verified` 时不调用教学脚本模型 |
| `PATCH` | `/api/uploads/{uploadId}/questions/{sourceQuestionKey}` | 人工编辑题干/选项/标准答案/引导卡文本；必须带 `baseRevisionId` 做乐观并发，且编辑结果要过与模型生成路径相同的质量门禁 |
| `GET` | `/api/runs/{runId}` | 查询冻结的运行配置、状态和结果/失败证据 |
| `GET` | `/api/uploads/{uploadId}/questions/{sourceQuestionKey}/revisions` | 按来源题键读取不可变题目修订链；每条记录带 `revisionSource`（`model_generated`/`manual_edit`） |
| `POST` | `/api/uploads/{uploadId}/questions/{sourceQuestionKey}/revisions/{revisionId}/activate` | 把题目当前展示版本回滚/指向某条历史修订；只移动指针，不追加新 revision |

PDF 会在浏览器上传前和后端合并后检查 `%PDF-` 文件头与 `%%EOF` 结束标记。文件缺少
`%%EOF` 通常表示源 PDF 本身被截断，需要重新下载或重新导出。

默认文件后端仍为本机 `DOTTY_DATA_DIR`。可选启用 Supabase 私有存储时，已校验的分块会在分块接口确认成功前持久化；合并后的 `source.pdf` 会在 OCR/模型处理和删除分块前保存。状态查询只读数据库进度，不下载文件；Worker 在处理时按需恢复原 PDF 或所需上传分块，原页和题图资源接口只恢复被请求的文件。错题导入也会在成功响应前保存学生原图，识别后的题图与 `/source`、`/assets/{filename}` 读取同样支持跨缓存恢复。存储配置、私有桶要求和迁移说明见[部署文档](deployment.md#可选私有-supabase-文件存储)；未配置远端时保留现有本机行为。

后台任务状态为 `queued`、`running`、`succeeded`、`failed` 或 `cancelled`。任务创建请求可以携带稳定
`Idempotency-Key`；相同任务和幂等键不会重复入队。前端应以 `jobId` 轮询，不要持续占用创建任务的 HTTP
连接。失败详情中的 `code` 与 `retryable` 用于决定展示“重试”还是“重新上传”，不要解析 Python 异常字符串。

整本导入的 `qualityReport` 是确定性 OCR 检查结果：`ready` 表示可继续生成，`warning` 允许继续但需人工留意，
`blocked` 表示检测到题号/图片归属等阻断项，Worker 不会继续调用模型。报告同时返回预计题数、题号范围、重复
题号、缺失页、图片归属冲突以及坐标归属审计 `imageAttributionAudit`，便于定位后重新上传或修复 OCR。审计条目
向后兼容保留 `image`、`status`、`reason`，并可提供 `previousQuestionNumber`、`candidates`（含分数）、
`selectedQuestionNumber`、`attributionSource` 和 `abstainReason`；显式图注优先于 bbox，bbox 低置信/相对路径歧义
会移除旧线性归属并进入 `needs_review`，因此 `readyForFullPaper` 为 `false`。

整本教材续做由教师显式启动，不改变原试卷生产入口。服务端从已完成识别的 PDF 与来源目录确定批次，最多接受 1000 个物理页，并按 `ceil(pageCount / 30)` 分为最多 34 批；每批最多 30 个物理页、45 个生成课件页。773 页教材为 26 批；未解决的来源或内容问题会进入异常状态，已发布和人工编辑的内容不会被覆盖。进度读取不创建后台任务；启动、暂停和继续均需显式写请求。

题目来源优先读取批次目录中的 `source.content_list.json` 与 `source.middle.json`，并写入
`assets/{batchId}/exam-ir.json`。每个 `QuestionIR` 保留真实 `sourceBlockIds`、页码、bbox、`textHash`、
图片 ID、顺序和来源 origin；缺失结构化产物时明确标记 `markdown-fallback`。审核队列会暴露
`SOURCE_BLOCK_MISSING`、`SOURCE_TEXT_NOT_RECONSTRUCTABLE`、`PAGE_RANGE_INVALID`、
`IMAGE_OWNER_CONFLICT`、`ANSWER_REFERENCE_AMBIGUOUS` 和 `BOUNDARY_LOW_CONFIDENCE` 等诊断。

## 学习与语音

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| `POST` | `/api/lessons` | 校验并保存带版本的可编程课程文档 |
| `GET` | `/api/lessons/{lessonId}` | 读取课程内容块和发布状态 |
| `POST` | `/api/publications` | 创建由多个课程组成的互动试卷草稿 |
| `GET` | `/api/publications?status=published` | 列出学生可见的已发布互动试卷 |
| `GET` | `/api/publications/{publicationId}` | 读取一份已发布试卷及其题目 |
| `PATCH` | `/api/publications/{publicationId}/status` | 将试卷送审、发布或归档 |
| `POST` | `/api/publications/{publicationId}/revisions` | 从原 PDF 整套重新生成并创建审核新版 |
| `GET` | `/api/publications/source/{sourceUploadId}` | 内容生产页刷新后恢复该教材最新试卷版本和工作区题目 |
| `POST` | `/api/learning/sessions` | 使用 `learnerId`、`publicationId` 创建互动试卷学习会话 |
| `GET` | `/api/learning/sessions/{sessionId}` | 恢复学习会话和已同步作答 |
| `POST` | `/api/learning/sessions/{sessionId}/attempts` | 校验题目属于当前发布试卷，服务端解析知识点并保存作答、更新 mastery-v2 |
| `POST` | `/api/learning/sessions/{sessionId}/sync` | 批量补传离线期间排队的作答记录；按 `attemptId` 幂等 |
| `GET` | `/api/learning/mastery/{learnerId}` | 查询包含 `knowledgePointId`、`score`、`rawScore`、`evidenceCount`、`evidenceConfidence`、`algorithmVersion` 和 `computedAt` 的掌握度 |
| `POST` | `/api/help` | 判定学生答案或返回下一层提示 |
| `POST` | `/api/tts` | 调用 Azure Speech 或代理 Qwen3-TTS；受保护模式下登录学生可提交最多 2,000 字符的朗读文本 |

发布状态只有 `draft`、`in_review`、`published` 和 `archived`。允许的主路径是
`draft → in_review → published → archived`，归档内容可恢复为草稿；接口拒绝跳过审核直接发布。
发布时若只有部分题目未通过自动修复，响应包含 `qualityRecovery`，异常题被隔离，其余题目正常发布；
若全部题目均不合格，接口返回 `409`，`detail.code` 为 `publication_quality_blocked`，并包含脱敏后的
题目 ID 与校验错误，便于日志聚合和开发排查。
发布时要求试卷内每道题的质量状态明确为 `ready`，学生接口只返回 `published` 试卷。课程块 Schema、
渲染器扩展方式和掌握度计算见
[可编程课程与学习闭环](programmable-learning.md)。

作答同步请求中的每个 `attemptId` 应由客户端稳定生成。请求只提交 `questionId`、答案和判定，不提交可信的
知识点字符串；服务端使用当前会话绑定的 `publicationId` 查找发布题目并解析知识点。题目不属于试卷时返回
`404`，客户端伪造标签不会改变知识点实体。服务端按该 ID 幂等写入，网络重试不会重复
增加掌握度证据；同一 ID 不能跨学习会话复用。`createdAt` 使用 Unix 秒时间戳并记录真实作答时间，
离线补传不会把旧作答记成刚刚完成；浏览器暂时离线时，学生端会将记录放入本地待同步队列。
会话查询响应中的 `attempts` 是按作答时间排序的答案快照，包含 `questionId`、`knowledgePointId`、`response`、判定和提示层级；
学生端用它恢复已提交题目的选择、填空、数值或画线状态。模型讲解文本不作为恢复数据，避免旧反馈串题。
学习会话请求使用 `publicationId` 指向已发布试卷；作业入口同时携带 `assignmentId`，服务端会校验学生属于该班级且作业与试卷匹配。自由练习可以不带 `assignmentId`；题目 `lessonId` 不作为会话输入。

班级看板的完成率按“该学生是否作答了作业中的全部题目”计算。知识点分布只统计有作答证据的学生，
分为未开始、需帮助（score < 0.4）、发展中（0.4 ≤ score < 0.7）和已掌握（score ≥ 0.7）；
没有证据的学生显示为“未开始”，不会被当成掌握度为 0。`assignment_id` 已加入学习会话，旧的自由练习会话允许为空。

教师复核请求的 `action` 为 `reviewed`、`overturned` 或 `mastery_override`。前两者需要 `questionId`，
推翻还需要 `correctedAssessment`；掌握度覆盖需要 `knowledgePointId` 和 0 到 1 的 `masteryScore`。
事件写入 `teacher_review_events` 后只追加不更新，dashboard 返回原始 `assessment`、最新复核状态、覆盖后的有效分数，
以及按作业计算的 `judgedCount`、`reviewedCount`、`overturnedCount`、`reviewRate` 和 `overturnRate`。
测试新库由 PostgreSQL 测试夹具先升级到当前 head；已有数据库依次使用统一 CLI 的
`preflight`、`upgrade` 和 `verify` 命令，运行时不会自动建表。
`preflight`/`verify` 会报告 `missingForeignKeys`、`orphanCounts` 以及 `autoFixable`/`manualActionRequired`（其中包含列、索引和外键分类）；PostgreSQL 添加 assignment 外键前会先检查非空孤儿引用，发现后拒绝迁移，
不删除或改写数据。schema 不完整或存在孤儿引用时会保持 not-ready，并要求先完成迁移或人工修复。

作业计划的 `result` 包含班级掌握度、`selfReported`/`aiAttributed`/`effective` 三套错因统计、试卷覆盖度、
确定性目标和 `fallback` 状态。计划输入快照不保存姓名、learnerId、原始答案或聊天内容；发送给模型的内容只含
聚合统计和无身份 `evidenceRef`。跨 publication 的掌握度只能以 `normalized_name` 形成临时
`planningTopicKey`，不能直接按 `knowledgePointId` 聚合。计划确认时若班级证据、成员或发布版本改变，返回 `409`
要求重新生成；存在提醒且未确认也返回 `409`。历史 assignment 的 `assignmentPlanId` 可以为 `null`。

旧的无计划直创建路径已拒绝：缺少必需的 `planId` 或 `sourceFingerprint` 返回 `422`。

mastery-v2 对每个 `(publicationId, questionId)` 只取最新作答：正确为 `1`、部分正确为 `0.55`、错误为 `0`；
不同题证据数的置信度上限依次为 1/2/3/4/5 道题的 `0.6/0.7/0.8/0.9/1.0`。`rawScore` 是最新题证据平均分，
`score = rawScore × evidenceConfidence`。旧数据库依次使用统一 CLI 的
`preflight`、`upgrade` 和 `verify` 命令迁移；迁移会保留旧掌握度表、补齐实体和作答归属，
再从可用作答日志重建 mastery-v2 投影；没有作答证据的旧投影会明确标记为 legacy，重复执行为 no-op。

试卷新版不会覆盖原课程文档。接口为每道题创建新的 `lessonId`，将试卷 `version` 加一并记录
`revisionOf`；新版本从 `in_review` 开始，仍须通过质量门禁后发布。若原 PDF、来源批次或 OCR 所需文件
已经丢失，接口返回 `409`，需要重新上传原 PDF，而不是使用已污染的题干继续猜测。

内容生产操作会返回审计摘要：`question_repair` 复用 OCR，`question_reocr` 显式刷新 OCR，
`batch_regenerate` 重新生成批次，`publication_rereview` 创建整套审核新版，`question_manual_edit`
是老师人工编辑字段，`question_revision_activate` 是把当前展示版本回滚到某条历史修订。摘要包含
`runId`、题目 `revisionNumber`、实际模型/审核/OCR provider 及 Prompt/Schema/validator 版本或摘要；
不会返回完整 Prompt、密钥或学生数据。运行配置创建后冻结，只允许从 `running` 终结为 `succeeded` 或 `failed`。

模型调用的 `modelRun` 增加 `modelRequest` / `modelResult`，记录任务、请求及实际 Provider/Model、
超时、显式回退策略、Schema 摘要、耗时、usage 和错误类型。保留既有顶层字段；契约摘要不复制 Prompt 或模型输出。
每轮错题陪练以 `operation=tutor_turn`、`scope=tutor` 创建运行快照，记录阶段转换和工具决策计数。
内部 action 关联 `runId`，学生响应仍过滤该字段；相同 `Idempotency-Key` 重试复用既有响应，不新增作答或快照。

人工字段级编辑（PATCH）只接受题目内容字段（`prompt`、`options`、`correctAnswer`、`correctAnswers`、
`guideCards`）以及教师明确选择的 `objectiveType`、`gateMode`、`policyVersion`；三项 policy 字段必须同时提供，
否则仍保持 `unknown:legacy`，模型生成 payload 不能自动启用 typed policy。绝不接受 `sourceProvenance`、`modelRun`、`verification` 等溯源/审计字段——服务端按白名单
过滤，未列出字段直接 `422`。请求必须带 `baseRevisionId`（从 `review-queue` 响应的 `currentRevisionId`
读取，或上一次编辑/回滚返回的 `revision.revisionId`）；服务端当前版本一旦与之不一致（说明期间有人也改过
这道题），返回 `409` 并在 `detail` 里带回服务端当前的 `currentRevisionId` 和完整 `questionPayload`，不做
字段级合并，客户端必须整体拒绝并基于最新内容重试。编辑结果会重新跑一次与模型生成路径完全相同的质量门禁
（`apply_question_quality_gate`），门禁不通过整体拒绝，不会把更差的题目静默保存。写入的 revision 标记
`revisionSource=manual_edit`，区别于模型生成/重跑产生的 `model_generated`。

回滚（`.../revisions/{revisionId}/activate`）不会创建新的 revision，只把题目当前展示版本这个指针指回历史
某一条；`question_revisions` 追加写入链不受影响，历史证据永远不会被覆盖或删除，这与整份内容不可变审计的
既有原则一致。

Help 示例：

```bash
curl -X POST http://127.0.0.1:8010/api/help \
  -H 'Content-Type: application/json' \
  -d '{
    "questionId": "geometry-perpendicular-bisector",
    "studentInput": "我不知道怎么开始",
    "hintLevel": 0,
    "language": "zh",
    "mode": "help"
  }'
```

`/api/help` 会返回回复文本、判定结果、引导上下文、下一提示层级、画布动作和实际模型运行信息。

结构化题型的作答字段：

```json
{
  "questionType": "fill-blank",
  "blanks": [
    {"id": "blank-1", "answerType": "numeric", "correctAnswers": ["4"], "tolerance": 0, "unit": ""}
  ]
}
```

- `multi-select`：前端提交 `interactionResult.selectedOptions`，后端比较完整的 `correctAnswers` 集合。
- `fill-blank`：前端提交 `interactionResult.blankAnswers`，逐空比较文本或数值；非纯文本的表达式答案会复用
  标量/显式解集三态判等。`x=1 或 x=2`、`{x=2;x=1}` 等明确解集写法按集合语义比较，坐标/区间/函数参数
  内部逗号不会被拆开。
- `numeric`：前端提交 `interactionResult.numericAnswer`，按 `answerSpec.tolerance` 判定数值误差；归一化无法判定时
  复用同一套符号判等。
- `subQuestions`：多小问各自声明 `id`、`questionType` 和 `evaluation.mode`；前端提交
  `interactionResult.subQuestionAnswers`，键为小问 `id`，值沿用选择、填空、数值或文本字段。
  `deterministic` 小问复用对应题型判题，`tutor` 小问只进入陪练反馈，不自动判分。学生投影中
  `subQuestions[].evaluation` 只保留 `mode`，判分理由等内部字段不下发。
- 没有明确答案规格的题目继续交给模型和分层引导卡处理。确定性契约遇到 `undecidable` 时 `/api/help` 不返回
  deterministic incorrect，写入 `/api/learning/sessions/{sessionId}/attempts` 或 `/sync` 也会拒绝客户端自报判定
  （422），避免污染 mastery 证据。

多小问响应的 `guideContext.evaluationSummary` 会列出每个小问的 `status`、可判分数量、完成情况和
`masteryEligible`。该字段只用于解释本轮结果，不能作为学习证据授权；掌握度投影会根据已发布题目契约在服务端
重新判断是否含 tutor-only 小问。确定性小问的正确和错误都可形成学习证据；含 tutor-only 小问的作答保留审计，
但整题不进入 mastery。

示例：

```json
{
  "questionType": "short-answer",
  "subQuestions": [
    {
      "id": "part-1",
      "label": "（1）",
      "prompt": "说明理由。",
      "questionType": "short-answer",
      "evaluation": {"mode": "tutor", "reason": "开放性证明"},
      "correctAnswer": null,
      "correctAnswers": null,
      "options": null,
      "blanks": null,
      "answerSpec": null,
      "interaction": null,
      "contentBlocks": []
    }
  ]
}
```

## 资源与教材库

前端统一 `/studio` 入口并行读取 `/api/library` 与 `/api/chapters`，不新增合并接口，也不改变原记录、
教师权限和学生安全投影。`/studio/import?uploadId=...` 通过既有教材详情接口恢复练习；
教材从 `/studio/courseware?uploadId=...` 进入互动课件制作，先明确学科、完整来源页段、许可与署名，再生成规划。旧章节练习入口继续管理已有课程。

统一上传页面在单页表单和 PDF 完成请求中传 `autoDetect=true`（旧客户端默认 `false` 保持题目流程）。
首批 OCR 自动判断 `materialKind: paper | textbook | unknown`，附 `detectionReason`；教材或类型不明时
保存原文件和 OCR，响应为来源预览，不含 `modelRun`/`questionPayload`，`questionPayloads=[]`，不执行整卷拆题。
`GET /api/library` 也返回 `materialKind`，旧记录缺少类型时按已有文件名与持久化原文补充识别；依据不足仍为 `unknown`。

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| `POST` | `/api/chapters/from-upload/{upload_id}` | 教师提交 `CoursewareSourcePreparationRequest`，返回 `202 BackgroundJobSummary`；只准备教材来源章节，不自动生成旧讲解或题目 |

任务类型为 `courseware.source.prepare`，复用 `/api/jobs/{jobId}` 查询、取消和显式重试。
请求包含显式 `subject`、成对的 `pageStart/pageEnd`（最多 80 页）、标题、`sourceTitle/sourceUrl/license/attributionText/distributionScope`。
`autoGenerate=true`（前端默认）将页段限制到 30 页，来源准备成功后自动提交教学规划，并在结构/引用校验通过后启动页面生成；任务结果含 `planJobId`。`autoPublish=true`（新前端默认同时启用）继续自动检查、修复及保存教程；必须同时启用 `autoGenerate`。两者服务端默认 false，保留旧客户端和手动模式。
任务会复用已保存的逐页来源；缺失页从受管原 PDF 经现有 OCR 路由逐页读取，检查点与识别记录保存到上传结果的内部 `coursewareSource`，不改写原始 OCR 文本。
未知材料须传 `confirmedMaterialKind="textbook"`，试卷拒绝进入此路径；未注册学科拒绝，不能回退为数学。
完成返回来源章节及 `requiresHumanReview`；自动完成模式为 false，手动模式为 true，这个字段不表示已经生成或通过检查。复用持久化逐页文本和原 PDF，不自动扫描前五章。

### 教材互动课件

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| `GET` | `/api/courseware/profiles` | 列出已注册学科配置，当前内置英语、数学和科学教师复核试点 |
| `POST` | `/api/chapters/{chapter_id}/courseware-plan` | 教师选择受众、语言、目标、时长和来源范围，创建绑定来源与提示词/模型配置的规划任务，返回 `202`；`supplement: true` 时保留已确认规划的课时为 `retainedBatches`，只接受未规划、未生成、未发布的原页，当前规划未确认时拒绝 |
| `GET` / `PUT` | `/api/chapters/{chapter_id}/courseware-plan` | 读取或修改完整教学目标、课时、页面大纲和覆盖映射；修改要求 `expectedRecordVersion` |
| `POST` | `/api/chapters/{chapter_id}/courseware-plan/approve` | 明确确认 `planVersion` 与 `expectedRecordVersion`，以 `commandId` 幂等创建课件及逐页生成任务，返回 `202` |
| `GET` | `/api/chapters/{chapter_id}/courseware` | 列出该章节的课件制作记录 |
| `GET` / `DELETE` | `/api/courseware/{courseware_id}` | 教师读取私有草稿或以版本条件撤回未发布草稿 |
| `PUT` | `/api/courseware/{courseware_id}/pages/{page_id}` | 编辑完整页面 DTO，保留 block ID、作者属性与句子/区域来源；修改使审核失效 |
| `POST` | `/api/courseware/{courseware_id}/pages/{page_id}/regenerate` | 以版本、原因和 `commandId` 重生成单页，返回 `202`，保留其他已完成页面 |
| `POST` | `/api/courseware/{courseware_id}/review` | 教师会话身份追加审核记录；全部页面通过后才进入待发布状态 |
| `GET` | `/api/courseware/{courseware_id}/ai-review` | 教师读取 AI 初审：逐页结论、问题定位、分流（`needs_review` / `bulk_confirmable` / `stale` / `not_reviewed` / `decided`）、抽检比例、教师与 AI 的一致/漏报/误报统计；`countsAsHumanReview` 恒为 false |
| `POST` | `/api/courseware/{courseware_id}/ai-review` | 教师按 `expectedRecordVersion` 发起 AI 初审，返回 `202` 与 `pagesToReview`（即将调用审核模型的次数）、`cachedPages`；相同输入不重复调用模型，AI 不批准任何页面 |
| `GET` / `POST` | `/api/quality-review/cases/{case_id}/ai-opinion` | 教师读取或按 `expectedRecordVersion` 请求来源案例的 AI 参考意见（POST 返回 `202`）；不写入人工决定、不计入金标准，案例修订后旧意见标记 `stale` |
| `POST` | `/api/courseware/{courseware_id}/publish` | 校验来源、结构、许可、资产与审核，保存不可变发布快照 |
| `GET` | `/api/courseware/{courseware_id}/presentation` | 教师播放投影，包含讲稿与按步骤揭晓内容 |
| `GET` | `/api/courseware/{courseware_id}/published` | 学生安全投影，不含答案、评分依据和教师讲稿；可指定 `publicationId` |
| `GET` | `/api/courseware/{courseware_id}/assets/{asset_id}` | 读取受控教材原页素材；学生必须绑定可分发发布版本 |
| `POST` | `/api/courseware/{courseware_id}/attempts` | 可选互动提交绑定会话学习者及发布版本，以 `commandId` 幂等；开放回答保持待复核 |

一次规划最多选择 30 个物理页，序列化来源超过 80,000 字符会明确拒绝，要求选择较小的完整教学范围，不静默裁切。
课件不要求包含练习，讲解可以独立发布；互动提交不写入原试卷掌握度。公开活动字段 `selectionMode=single|multiple` 决定单选或多选；选择题提交 `response.selectedOptions`，单选也接受标量 `selectedOption`/`answer`，单元素列表与标量必须得出同一结论；多选仍要求完整集合相等。单填空提交 `response.text`，开放回答返回 `needs_review`。私有正确项不会随该模式字段公开。
规划生成失败后，新 Idempotency-Key 可创建新版本；相同命令仍返回原任务。仅模型生成的课时总时长从页面时长汇总，手工编辑仍校验完整时长关系。教材摘录审核检查原页文字，改写或翻译不能标为 `source_excerpt`。
任务按来源修订、规划、文档、页面版本以及 Worker 认领次数保存检查点。旧认领或教师修改后的迟到结果不能覆盖当前内容。
规划请求可传 `autoGeneratePages=true`，校验后的大纲自动进入页面生成。再传 `autoPublish=true` 时自动检查并完成教程，后者要求前者为 true；两者默认 false。发布请求可传 `confirmReview=true`，以当前教师身份在同一事务内记录最终预览确认与不可变发布；检查失败时全部回滚。默认 false 保留原先分开审核、发布的协议。
课件及课件列表返回可空的 `automation`：`status` 为 `generating/checking/repairing/ready/needs_attention/paused`，`repairs` 保存逐页修复次数（每页最多两次），`message` 为当前说明，`jobId` 标识后台任务，`retryable` 表示可经现有 `/api/jobs/{job_id}/retry` 恢复。正常制作不调用人工审核/发布端点；后台检查所有引用原页，问题页自动重做。检查、修复或发布仍不能完成时才转为异常，关闭页面不影响后台任务。手动修改/审核暂停自动流程。自动发布沿用所选分发范围、素材许可和教师/学生数据投影；默认私有。`reviewRecords.decision=automated_approve`、`actorId=system:courseware-automation` 区分自动完成与教师复核，不计入人工样本。

发布响应的 `reviewRecords` 与草稿记录保持一致，`pageIds` 为字符串列表。摘录校验忽略 OCR 产生的标题和行内格式标记，保留措辞一致性检查；它不证明讲解语义正确。
私有教程可在没有对外分发许可的情况下保存教师快照，学生接口仍拒绝读取；课堂和公开发布仍要求真实许可与署名。草稿预览仅在教师端复用已有数据与播放器，不提交学生作答。

旧教材产物清理由独立 CLI 的精确 manifest 撤回，不新增删除 HTTP 端点。保留上传完成状态、原文件、OCR 与来源修订；普通读取应过滤 manifest 内旧生成 ID。
工程验收、真实教材复核及实际清理结果见 [验收记录](textbook-courseware-acceptance.md)，不能把接口存在视为验收通过。


| 方法 | 路径 | 说明 |
| --- | --- | --- |
| `GET` | `/api/uploads/{uploadId}/assets/{batchId}/{filename}` | 读取持久化题图 |
| `GET` | `/api/uploads/{uploadId}/artifacts/{batchId}/{filename}` | 读取 OCR Markdown 或模型提示词 |
| `GET` | `/api/library` | 列出已持久化教材 |
| `GET` | `/api/library/{uploadId}` | 恢复教材和已生成题目 |
| `DELETE` | `/api/library/{uploadId}` | 软删除教材（保留源文件和数据库记录，可恢复） |

## 错误与安全边界

应用错误统一返回 Problem JSON 风格字段：`errorCode`、`message`、`requestId`、`retryable` 和可选
`details`；FastAPI 校验错误可能同时携带框架生成的 `detail`。未知异常不会向浏览器暴露堆栈、文件路径、
密钥或完整模型响应；详细证据只进入脱敏日志和任务的内部错误记录。

- 不支持的文件类型返回 `415`。
- 文件、分块或 PDF 结构校验失败返回 `4xx`。
- 数据库、TTS 或模型服务不可用通常返回 `503`。
- 管理员调试入口：`GET /api/debug/errors?request_id=` 返回最近失败请求的脱敏摘要
  （错误类型 + 截断消息，无完整堆栈）。三重门控：环境变量 `DOTTY_DEBUG_TOKEN` 未配置时
  端点返回 404；token 不匹配返回 403；匹配才返回数据。生产默认关闭（不配置即隐藏）。
- 默认 `AUTH_MODE=demo` 用于可信本机演示；`AUTH_MODE=protected` 已提供教师/学生服务端会话、角色与学生资源归属检查，配置和限制见[身份与权限](#身份与权限)。当前没有多租户隔离或完整账号管理。
- `PUBLIC_PROTECTION_ENABLED=true` 可启用进程内请求、模型调用配额、请求大小和并发限制；计数随进程重启清空，多实例部署仍需边缘限流。受保护身份与公共请求保护分别配置，开启其中一个不会自动开启另一个。受保护模式下认证/角色拒绝（401/403）同样经过限流与体积检查并带请求 ID；模型并发槽只在请求真正要调用模型时占用。
- OCR Markdown 和模型提示词属于调试资源，生产环境应限制为管理员访问。

## 错题录入与确认

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| `POST` | `/api/mistakes/import` | 上传最大 10 MB 的单张图片，OCR 并创建待确认错题 |
| `POST` | `/api/mistakes/import-jobs` | 持久化图片并以 `202` 创建错题 OCR/结构化后台任务；按 `captureId` 幂等，返回 job 状态、进度、重试次数和取消标记 |
| `GET` | `/api/mistakes?learnerId=local-demo` | 列出个人错题本，默认不含已归档记录 |
| `GET` | `/api/mistakes/{mistakeId}` | 读取学生安全的题目快照、原答案和两路归因；服务端保留的运行信息不下发 |
| `PATCH` | `/api/mistakes/{mistakeId}` | 确认题干、学段、学科、章节和知识点；错误原因不再是确认时的必填项，改为陪练首轮自评时回填 |
| `PATCH` | `/api/mistakes/{mistakeId}/archive` | 归档或恢复错题 |
| `GET` | `/api/mistakes/{mistakeId}/source` | 读取持久化错题原图 |
| `GET` | `/api/mistakes/{mistakeId}/assets/{filename}` | 读取 OCR 提取题图 |

当启用可选私有文件存储时，普通导入会在 `200` 响应前保存学生照片；后台导入会在 `202` 返回前保存排队原图，识别生成的题图在完成写入前保存。读取原图或题图时，服务端仅在确认错题及学生归属后恢复到当前缓存目录；私有存储不可用或指纹校验失败时返回服务端错误，不返回外部存储凭据。默认 `local` 后端不改变已有接口行为。

`import-jobs` 返回的 `jobId` 使用通用后台任务接口：`GET /api/jobs/{jobId}` 查询，`POST /api/jobs/{jobId}/cancel` 请求取消，`POST /api/jobs/{jobId}/retry` 对失败任务增加一次有限重试预算。运行中的取消在 Worker 安全点收敛，并以租约和终态检查防止取消与完成竞态下旧 Worker 覆盖状态；不承诺回滚已完成的 OCR/模型副作用。演示模式教师端可见失败详情；受保护模式学生只能操作与本人会话 `learnerId` 匹配的错题导入任务，且返回文案和结果经过学生视图投影，不包含 worker 异常、文件路径或内部题目答案。

互动试卷自动记录的错题先进入 `pending_confirmation`，不会根据一次错答自动填写 `errorReason`；学生确认错误原因后才进入
`unmastered` 并允许开始陪练。纸质错题沿用相同确认契约。错题响应中的 `errorReason` 是学生自评归因；
`aiErrorReason` 与 `aiErrorReasonConfidence` 是陪练轮次中通过证据/置信度门禁后的 AI 判断，未通过门禁时保持原值不变。

导入使用 `multipart/form-data`：`file` 必填；`sourceText`、`originalAnswer` 和 `learnerId` 可选。
浏览器会先完成裁切，再上传裁切后的文件。确认请求中的 `errorReason` 可省略；传值时必须是：

```text
concept | reading | calculation | missing_step | unknown | careless
```

`unknown` 作为 `errorReason` 时表示学生明确自评为“完全不会”，不等于跳过自评；跳过自评不会写入任何值。

`pending_confirmation` 表示 AI 结果尚未由学生确认；确认后进入 `unmastered`。当前匿名演示仍使用
`local-demo`，不能据此实现多用户隔离。

## 有状态单题陪练

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| `POST` | `/api/mistakes/{mistakeId}/thread` | 为已确认错题创建或恢复唯一线程 |
| `GET` | `/api/tutor/threads/{threadId}` | 获取当前阶段、摘要和最近最多 40 条消息 |
| `POST` | `/api/tutor/threads/{threadId}/messages` | 提交文字或结构化答案并完成一轮辅导；`Idempotency-Key` 可在 24 小时内回放原结果，同 key 不同输入返回 `409`；并发旧线程版本返回 `409` |
| `POST` | `/api/tutor/threads/{threadId}/inputs` | 创建统一 TutorInput；可携带文字、结构化答案、`photo`/`questionImage`、公式识别候选和 `math-canvas-v1` 画布状态 |
| `PATCH` | `/api/tutor/inputs/{inputId}/observations` | 确认、修正或拒绝观察结果；低置信度输入未确认前不能提交判题 |
| `GET` | `/api/tutor/inputs/{inputId}/artifacts/{artifactId}` | 读取当前学生拥有的证据资源 |
| `GET` | `/api/tutor/threads/{threadId}/tool-events` | 读取服务端工具提案策略和 shadow 审计 |
| `GET` | `/api/tutor/search?q=...&publicationId=...` | 在已建立索引的发布题目中进行 PostgreSQL 全文检索，返回发布/课程/题目引用；当前构建索引的 `sourcePages` 为空，不代表教材原文页码定位 |
| `POST` | `/api/tutor/search/rebuild` | 为已发布互动试卷建立或刷新全文检索索引 |

选择题可以同时携带用户可读文字和结构化答案：

```json
{
  "content": "我选择 B",
  "mode": "answer",
  "hintLevel": 0,
  "interactionResult": { "selectedOptions": ["B"] }
}
```

请求提示时允许没有答案：

```json
{
  "content": "",
  "mode": "help",
  "hintLevel": 1,
  "interactionResult": {}
}
```

响应中的 `stage` 是 `diagnose`、`explain`、`practice` 或 `verify`；`assessment` 是确定性判题产生的
`correct`、`partial` 或 `incorrect`；`action` 描述本轮是否推进阶段。模型只负责解释、提示和追问，
不能自行修改正确性或把错题标记为已掌握。

TutorInput 的 `schemaVersion` 为 `tutor-input-v1`。图片观察返回 `facts`、`confidence` 和归一化
`evidenceRegions`；置信度低于 0.80、缺少证据区域或使用回退适配器时，状态为 `needs_confirmation`。
公式识别候选同样默认为待确认。`toolProposals` 只允许五种固定工具名、理由和证据引用，服务端按当前阶段、
输入确认状态和证据引用做策略判定，当前不会执行工具。

待确认或已归档错题返回 `409`；线程不存在返回 `404`；`answer` 模式没有任何有效文字或结构化内容时
返回 `422`。当前匿名 Demo 使用 `local-demo`，它不是可靠鉴权。

## 变式掌握验证

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| `GET` | `/api/mistakes/{mistakeId}/variations` | 按生成顺序读取该错题的验证题和作答结果 |
| `GET` | `/api/mistakes/{mistakeId}/evidence` | 读取单道错题的错误原因、变式策略、每次验证作答证据和 versioned review schedule（旧任务可能是 `unknown:legacy`） |
| `POST` | `/api/mistakes/{mistakeId}/variations` | 陪练进入 `practice`/`verify` 后生成或复用该错题唯一的验证题 |
| `POST` | `/api/variations/{variationId}/answer` | 提交结构化答案并完成确定性判题；答错可对同一道题重新提交 |

答案请求沿用 `{ "attemptId": "...", "content": "...", "interactionResult": {...} }` 契约，`attemptId` 用于网络重试幂等。
每次新提交都会追加一条不可变验证证据；答错后改对不会覆盖此前答案。答对后的验证题不能再次提交，新的请求返回 `409`；
同一 `attemptId` 重试会返回原次结果。答错或部分正确的题目可以修改后再次提交。生成结果不是选择、多选、填空或数值题，或者直接复制原题时返回 `422`。模型决定新题内容，
正确性仍由答案结构和确定性判题器决定。

每道变式题会固化 `variationStrategyVersion`、目标、教学目标和难度。作答响应额外包含 `mastery.correctStreak`、`requiredCorrect`、`answeredCount` 和 `mastered`，以及本次 `evaluationEvidence`。
唯一验证题
判定为 `correct` 后，服务把错题状态从 `unmastered` 更新为 `mastered`；在此之前的错误结果保留在同一题上
并允许修正。Evidence API 返回 `unmastered → mastered` 状态变化和每次验证证据，不接受客户端传入掌握结论。

## 间隔复习与学习进度

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| `GET` | `/api/learning/next?learnerId=local-demo` | 只读汇总作业、错题和复习证据，按服务端顺序给出下一项与计数；不创建会话或调用模型 |
| `POST` | `/api/learning/next/start` | 学生明确开始后返回下一项；当下一项是到期复习时准备或恢复一题，其他项目导航到既有学习流程 |
| `GET` | `/api/reviews?learnerId=local-demo` | 读取按到期时间排序的 versioned review schedule 和服务器时间；缺少策略元数据的旧任务标记为 `unknown:legacy` |
| `POST` | `/api/reviews/{taskId}/start` | 生成或恢复该任务的同知识点迁移题，允许提前复习 |
| `POST` | `/api/reviews/{taskId}/answer` | 提交一次结构化复习答案，响应返回并持久化确定性判题结果及客观判题证据 |
| `GET` | `/api/progress?learnerId=local-demo` | 返回掌握率、待复习数、完成数、复习正确率、变式验证正确率、复习完成率、同知识点再错率和知识点聚合 |
| `GET` | `/api/funnel?learnerId=local-demo` | 学习效果漏斗快照：导入→确认→陪练→验证→复习各阶段计数与比率（分母为零时比率为 null）；受保护模式下 learnerId 取自学生会话 |

复习任务响应还会返回 `objectiveType`、`gateMode`、`policyVersion`、`profile`、`policy`、`gate` 和 `nextAction`。`quantitative` gate 同时要求准确率与最少证据数，`qualitative` gate 要求受约束 rubric 通过、置信度达到门槛且存在 evidenceRefs；没有可靠 evaluator 或缺少这些证据时保持 `needs_review`。只有教师明确编辑契约中的三项 typed metadata 才能启用策略；缺少策略元数据的历史任务使用 `unknown:legacy` 与 legacy 1/3/7 天兼容行为。`nextAction` 可能为 `stay`、`advance`、`test_out` 或 `needs_review`，不接受客户端直接提交掌握结论。

掌握验证通过后，服务端按题目/知识点中的 typed policy 创建 versioned schedule，任务带有
`scheduleVersion`、`policyVersion`、`profile`、`sequenceNo`、`triggerEvidenceRef`，并记录被替代任务的
`supersededAt`。相同 `(mistakeId, scheduleVersion, sequenceNo)` 幂等，网络重试不会重复排期；这不承诺固定三任务。
缺少策略元数据的旧任务使用 `unknown:legacy` 与 legacy 1/3/7 天兼容行为。任务状态依次为
`scheduled → ready → completed`；已完成任务不能重复提交，定性 gate 未取得可靠证据时保持 `needs_review`。

连续学习入口按未完成作业续做、待确认错题、已确认错题订正、到期复习和新的自由练习排序；服务端仍以学习会话、作答、错题阶段和复习计划作为事实来源。`GET /api/learning/next` 只读取这些记录，复习变式题只由显式 `POST /api/learning/next/start` 准备；完成某一步后，前端继续使用既有作答、订正或复习接口。

本地运行后可访问 <http://127.0.0.1:8010/docs> 查看 FastAPI 自动生成的完整 OpenAPI 页面。

具体数据模型和交付顺序见[AI 错题陪练产品规划](mistake-coach-plan.md)。
### 个性化作业和归因快照补充

个性化作业生成的是全班共用的一份新试卷，不按学生拆分；模型只接收学科、学段、聚合掌握度/错因、目标、无身份
`evidenceRefs` 和来源题示例，不包含 learnerId、姓名、原始答案或聊天内容。返回的最终 plan 的 `publicationId`
不同于来源试卷，确认指派时继续使用现有 assignments API，并提交最终 plan 的 publicationId 与 sourceFingerprint。
重复请求复用最终 plan，不重复模型调用或创建试卷；来源指纹过期或没有 mastery/mistake 证据返回 `409`。

每道变式题会固化 `variationStrategyVersion`、目标、教学目标、难度和 `attributionSource`（`ai`、`self` 或 `unknown`）。
采信顺序统一为门禁后的 AI 归因、学生自评、unknown；列表和 Evidence API 使用题目快照，不会按当前错题重新计算。
数据库另有 append-only `mistake_attributions` 历史表，保存 source、category、confidence、evidence、modelVersion、
createdAt 和 acceptedAt。历史 `error_reason`、`ai_error_reason` 与置信度会在迁移时幂等回填；后续确认或通过门禁的 AI
归因会与旧兼容列在同一事务内双写。旧列暂不删除，待观察窗口结束后再单独评估 contract/drop。
错题确认中的 `errorReason` 省略或为 `null` 都表示“不修改已有学生自评”，不是清除；首次没有已有值仍保存为 `null`，非法枚举返回 `422`。
旧变式无法反推来源，统一迁移为 `unknown`；使用统一 CLI 的 `preflight`、`upgrade` 和 `verify` 完成迁移。

### 提示词模板身份（运行记录）

题目生成与陪练的 `modelRun.promptTemplates`、生成阶段的 `modelRun.stages[].promptTemplates`
及运行快照对应配置可包含模板身份列表：`id`（模板标识）、`version`（模板版本）、
`contentHash`（UTF-8 模板正文 SHA-256，64 位十六进制）。内容哈希针对未插值模板，
既有 Runtime `config.prompt` 继续表示实际调用的输入摘要。评测结果同样包含模板身份。
旧记录、未调用模型的阶段或未迁移链路可能不包含该字段，或返回空列表；
生成阶段缺少模板身份时 `promptVersion` 为 `null`；不得据此推断使用当前模板。
这些身份不包含教材或学生输入。内容生产预览提供按标识、版本和哈希跳转归档正文的入口。
运行快照的 `model.promptStages` 仅保存各阶段名称与模板身份，不包含正文和输入。

### 内容平台提示词管理

所有端点要求请求头 `X-Content-Token`。服务器配置 `DOTTY_CONTENT_EDITOR_TOKEN` 和
`DOTTY_CONTENT_PUBLISHER_TOKEN`，两者必须不同；未配置返回 503，凭据不匹配返回 403。
这是匿名 Demo 的能力凭据，不是个人账号身份。响应设置 `Cache-Control: no-store`。
发布接口在服务端校验发布凭据，不能用前端按钮可见性代替授权。

| 方法 | 端点 | 行为 |
| --- | --- | --- |
| GET | `/api/content/prompts` | 模板目录、变量契约、不可变修订及发布事件，返回 `canPublish` |
| GET | `/api/content/prompts/{templateId}` | 当前生效指针和全部归档版本；内容平台按版本/哈希定位 |
| POST | `/api/content/prompts/{templateId}/drafts` | `{text, baseRevisionId}` 保存为新草稿；正文变量必须与声明完全一致；评分标准禁止编辑 |
| POST | `/api/content/prompts/{templateId}/preview` | `{revisionId, variables}` 渲染已保存版本，变量值必须为字符串；不调用模型、不保存变量，成功标记已预览 |
| POST | `/api/content/prompts/{templateId}/activate` | `{revisionId, expectedActiveRevisionId, action: publish 或 rollback}` 原子切换并追加发布事件；仅发布凭据可操作 |

草稿版本标识为 `online-<不可变修订 ID>`，Git 基线沿用原版本号。
未预览草稿拒绝发布；回滚只能指向基线或曾发布修订。生效指针已变化时返回 409，要求刷新后比较。
保存草稿不改变生效版本，发布影响新任务，单次生成/陪练/评测固定开始时的模板快照。
评分标准在此入口只读，Schema、判题和质量门禁不开放在线编辑。

章节课程只经 `/api/chapters/{chapter_id}/published` 的安全投影读取（教师可预览）；旧 `/api/publications/{publication_id}` 与普通数学会话入口拒绝章节课程，避免绕过来源依据及复核边界。


### 可选公网请求保护

app_factory 装配 public_protection.py 中的进程内保护，PUBLIC_PROTECTION_ENABLED 默认 false；
不替代角色、资源归属和会话验证。启用时，每客户端默认 120 次/60 秒普通请求，
6 次/60 秒及 60 次/24 小时模型工作请求，同时最多 2 个模型路由请求。
健康检查与 OPTIONS 豁免，普通 GET 读取不占模型工作额度。计数进程内保存，重启重置，
多副本与后台 Worker 不共享该并发限制。TRUST_PROXY_HEADERS 默认 false，仅可信代理后才启用。
Content-Length 超过 12 MiB 返回 413 REQUEST_TOO_LARGE，无效长度返回 400 INVALID_CONTENT_LENGTH；
无该头的流式请求需由网关限制。配额超限返回 429 PUBLIC_RATE_LIMITED，并发超限返回
429 MODEL_CONCURRENCY_LIMITED；429 包含 Retry-After，沿用标准 problem-details 和请求 ID。

自动课程任务优先采用 PDF 实际章节目录；仅在缺目录时扫描前 80 页。OCR 使用任务内自动路由，不改变上传的全局选择；任务消息包含当前章及物理页码，失败前已读取文本保存以供重试。列表删除仅隐藏记录，删除课程不会删除来源 PDF 或历史发布。

长章节的单次 AI 草稿使用最多 12000 字符的原句节选，并在课程里标明教学范围；完整来源修订不被截断。模型提交引用句子 ID，服务端核验所属页及修订后回填逐字原句；若模型自行提供伪造引文仍会拒绝。

### 课件覆盖、媒体与语音扩展

| 方法 | 路径 | 行为 |
| --- | --- | --- |
| GET | `/api/chapters/{chapter_id}/courseware-coverage` | 教师读取当前来源完整物理页段的覆盖及缺口；不能视为教学质量验收 |
| GET | `/api/chapters/{chapter_id}/courseware-completion` | 教师只读取得连续缺口分批与后续动作；`maxPagesPerBatch` 默认 5、范围 1–20，不创建规划/任务；已确认且生成完成的规划返回 `supplementsExistingPlan: true`，前端以补齐方式新建规划 |
| POST / GET | `/api/courseware/{courseware_id}/media` | 教师创建或列出固定 publicationId 的课件媒体；创建需 sourceRevisionId 和 3–8 个不同 pageIds |
| GET | `/api/courseware/{courseware_id}/media/published` | 按 publicationId 查询仅已批准、可分发的课件媒体 |
| GET | `/api/courseware/{courseware_id}/media/published/{media_id}/asset` | 绑定课件和发布版本的受控 MP4 |
| GET | `/api/courseware/{courseware_id}/media/published/{media_id}/captions` | 同一受控版本的 VTT；`/download` 提供下载 |
| POST | `/api/courseware/{courseware_id}/voice-sessions` | learnerId/publicationId/pageId/blockId；protected 模式验证学生会话及 X-Learner-ID，拒绝活动答案块 |

Coverage 返回 source/planned/generated/reviewed/publishedPages 和 missingSource/unplanned/ungenerated/unreviewed/unpublishedPages，`complete` 是结构交集，`qualityAcceptance=requires_teacher_validation`。
课件 Asset 增加 sourceRegionId/sourceFileSha256/crop/fallbackReason；crop 必须与冻结原页区域完全匹配，缺可信坐标只返回整页。
QualityReviewInbox 增加 `coursewareTasks`（当前规划版本的未发布课件及 pendingPageCount）和 `coursewarePendingCount`，与来源意见、旧课程、视频分别计数。语音持久化会话增加 `sourceKind` 和 `coursewareId`，历史 chapter 会话保持原恢复协议。

`CoursewareCompletion` 返回 `chapterId/sourceRevisionId/expectedRecordVersion`、`maxPagesPerBatch`、`batches`（pageStart/pageEnd/sourcePages）、`blockedPages`、`alreadyGeneratedPages`、`alreadyPlannedPages`、`pendingGenerationPages`、`pendingReviewPages`、`pendingPublicationPages`，以及 `existingPlan`、`canCreatePlan`、`action`、固定为 true 的 `requiresHumanReview`。action 为 create_plan/continue_plan/wait_generation/review_generated/repair_source/complete。既有规划身份含来源修订、规划/记录版本、状态、页段和 stale；不构成替换规划授权。客户端选批次仅填写现有表单，实际创建仍走原 POST 的章节版本校验、Worker 和教师确认流程。撤回章节或原 PDF 哈希变化拒绝读取建议。
渲染、审校、发布与后续语音轮次仍使用既有 `/api/lesson-media`、`/api/voice` 接口。

## 单元目录、续学位置与教材证据

| 方法 | 端点 | 内容与访问边界 |
| --- | --- | --- |
| GET | `/api/courseware-units` | 当前学习者可访问的单元，含课时、活动摘要和继续位置；受保护模式要求学生会话 |
| GET | `/api/courseware/{courseware_id}/unit` | 学生安全单元目录；只包含可访问发布与本人进度 |
| GET | `/api/chapters/{chapter_id}/courseware-unit` | 教师单元目录，包含草稿和保留批次；不开放给学生 |
| GET | `/api/courseware/{courseware_id}/teaching-unit` | 从教师课件打开其所属单元 |
| PUT | `/api/courseware/{courseware_id}/progress` | 保存本人阅读位置；正文 `publicationId,pageId,expectedVersion,commandId`，页必须属于指定发布。`commandId` 幂等：响应丢失后可用相同命令与版本重试，服务端已提交时返回当前位置；版本不匹配返回 `409 COURSEWARE_POSITION_CONFLICT`，需刷新目录而不是覆盖 |
| GET | `/api/courseware/{courseware_id}/source-search` | `publicationId,q,limit`；搜索当前发布批准页明确引用的教材句子 |
| POST | `/api/courseware/{courseware_id}/source-search/explain` | 正文 `publicationId,question`；复用生成模型，返回附证据讲解或明确缺口。计入公网保护的模型工作额度与并发限制 |
| GET | `/api/courseware/{courseware_id}/source-search/evidence/{document_id}/preview` | `publicationId` 必填；重新验证证据归属后返回原 PDF 页 PNG，`Cache-Control: private, no-store` |

单元以现有 `chapterId` 标识。`lessons` 返回 `coursewareId,title,order,pageStart,pageEnd,durationMinutes,status,currentBatch,sourceRevisionId,publicationId,publicationVersion`，以及 `activityCount,answeredActivityCount,needsCorrectionCount,activityStatus,progress`。
`activityStatus` 为 `not_started/answered/needs_correction`，表示作答情况，不是掌握度。
`progress` 和单元 `resume` 包含 `coursewareId,publicationId,pageId,version,updatedAt,available`；旧发布不可读时 `available=false`，不得把旧作答套到新发布。

位置写入的 `expectedVersion=0` 仅创建位置，后续必须带已读版本；同一命令和输入重复提交返回已保存位置，竞争更新返回 409。demo 模式可传 `learnerId` 查询参数选择本机学习者；受保护会话传不同学习者返回 403，不信任请求体身份。课件作答 POST 同样支持 demo 的 `learnerId` 查询参数，保护模式始终校验会话归属。

检索 `items` 每项包含 `documentId,coursewareId,publicationId,publicationVersion,sourceRevisionId,sourcePage,coursewarePageId,title,excerpt,sourceRef,previewUrl,rank`。
讲解返回 `status=answered/insufficient_evidence/unavailable`、`explanation,evidence,run`；无模型时仍提供原文，伪造证据 ID 不作为回答。run 只含安全用量/时延/实际模型元数据，不返回提示词、地址或密钥。
教材证据接口允许已认证学生和教师读取可分发的发布；匿名在保护模式返回 401。私有、错配、撤回、原文件变化或来源修订后的旧证据不再返回；历史发布在来源修订未变时可以按原 publicationId 查证。新增索引与旧题目全文检索分类隔离。

PDF 导出使用原 `published/presentation/assets` 端点重新校验固定版本与素材，再由浏览器打印，不新增下载 API。学生版与教师答案版分别复用原安全投影和教师认证边界。
