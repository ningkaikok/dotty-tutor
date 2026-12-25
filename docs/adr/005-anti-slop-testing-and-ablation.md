# ADR-005：AI 编程时代的工程纪律——边界 Mock 白名单、变更图测试与反证消融

- 状态：已接受
- 日期：2026-10-03
- 范围：前后端测试金字塔、CI 质量门禁、AI 协作重构治理

## 摘要

用 AI 编程代理高速迭代一个 10 万行级全栈仓库时，最隐蔽的腐化不是语法报错，而是**“测试全绿但全是自欺欺人的 AI Slop”**：大量 mock 内部方法、断言 `call_count`、用 `time.sleep` 赌运气、复制夹具、甚至留下无人调用的接口。为了在不牺牲开发速度的前提下守住代码真实性，我们把四条纪律写进了可自动执行的脚本与 CI 门禁：外部边界 Mock 白名单、显式时间注入、按真实导入图分层的变更测试，以及面向关键重构的“反证消融实验”。

## 要解决的问题

在早期高速迭代中，我们反复踩过三类坑：

1. **测试锁死实现而不是行为**：重构并未改变业务结果，却因为测试里到处 mock 同进程 Store 或断言内部调用次数而大片报红；反之，真实 PostgreSQL 事务锁、JSONB 字段和迁移问题却被 mock 掩盖。
2. **前后端契约静默漂移**：FastAPI 改了一个响应字段，前端 TypeScript 手写类型忘了同步，单测各自用假数据全绿，直到浏览器点开才报错。
3. **测试跑得太慢导致大家跳过验证**：全量后端测试包含真实 PostgreSQL 数据库夹具，串行要跑数分钟；开发过程中没人愿意每次改动都等全量，于是出现“只跑了几个单测就宣称通过”的事故。

## 决策

### 1. 用脚本强制“只准在外部边界 Mock，不准用 `time.sleep`”

`scripts/check_test_discipline.py` 在 pre-commit 与 CI 中扫描全部 `apps/api/tests/test_*.py`：

- 任何新测试文件引入 `unittest.mock` 都会直接失败，除非该文件确属外部边界（模型、OCR、TTS、环境探测 Runtime）并被显式登记到 `ALLOWED_MOCK_FILES`，在 PR diff 中接受审查。同进程的 Store、领域算法和状态机一律跑真实实现与隔离 PostgreSQL 实例。
- 任何业务时间逻辑（租约过期、幂等窗口、复习间隔）必须通过显式 `now=` 参数注入，禁止 `time.sleep()`；只有测试真实多线程/多连接竞争的 2 个文件（`test_background_jobs.py`、`test_postgres_integration.py`）在 `ALLOWED_SLEEP_FILES` 白名单中。

### 2. 用真实导入图做分层验证，而不是靠人猜该跑什么

- **快速反馈层**：`scripts/test-changed.py` 解析 `apps/api` 的真实 Python 导入关系（包含函数内延迟导入），精准挑出受影响的测试模块，交给 `tests.postgres_test_runner` 多进程并行执行；前端则调用 `vitest related`。一旦改动触及迁移、`persistence/schema*`、夹具或锁文件，自动退回全量。
- **真实数据库并行隔离**：`apps/api/tests/postgres_test_runner.py` 按迁移文件内容哈希建立模板库（`dotty_ci_test_tpl_<hash>`），为每个并行进程克隆独立运行时库，既保留真实 PostgreSQL 事务、外键和行锁语义，又把全量耗时压到可接受范围。
- **前后端零漂移门禁**：`pnpm check:api` 在 CI 中校验 OpenAPI 生成类型是否与后端契约一致，禁止手改生成文件；前端测试严格分流为 `Vitest (node)` → `Vitest + RTL (jsdom)` → `Playwright E2E`。

### 3. 对复杂重构做“反证消融实验”

在 [docs/user-task-ablation.md](../user-task-ablation.md) 中，我们按可验证症状定义 “AI Slop”（错误前提、无依据断言、无调用者接口、重复状态与夹具），而不按代码是否由 AI 生成来贴标签。

具体做法是**删除或合并代码后做一次反证**：例如把学生今日入口的 8 份分散 React 状态合并为单一身份绑定快照后，刻意临时移除 `learnerId` 守卫，验证“身份切换后读取失败”场景确实会变红，再恢复守卫确认变绿。这确保我们删掉的是冗余状态，没有悄悄把关键保护一起删掉。

## 比较过的方案

| 方案 | 优点 | 为什么不选 |
| --- | --- | --- |
| 用 SQLite 内存库替代 PostgreSQL 跑测试 | 启动更快 | 无法验证 JSONB、Alembic advisory lock、`FOR UPDATE` 行锁与全文检索 `tsvector` |
| 设固定高覆盖率红线（如 90%） | 指标直观 | 会诱导 AI 和开发者堆砌无意义断言去刷数字，反而不关注真正危险的失败路径 |
| 纯靠人工 Code Review 把关 Mock 与类型同步 | 不需维护脚本 | 在高频 AI 协助提交下人眼极易漏检，不如确定性脚本 1 秒拦截 |

## 代价、风险与当前边界

- **本地完整验证依赖 PostgreSQL 实例**：开发机未配置 `DOTTY_TEST_POSTGRES_ADMIN_URL` 时数据库测试会跳过，必须依赖 CI 兜底，且交付说明中要如实标注。
- **测试纪律脚本只做静态模式检查**：它能拦住 `unittest.mock` 和 `time.sleep`，但无法自动判断一个测试是否在写毫无业务价值的弱断言，仍需要结合人工审阅验收场景（Given/When/Then）。
- **软件门禁不等于教学效果验证**：全套单测、集成测试与 E2E 只证明状态机、持久化与交互契约按设计工作，不代替真实教材与真实学生的教学效果评估。
