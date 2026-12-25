# ADR-002：确定性护栏——用代码状态机与受限 SymPy AST 约束 AI 陪练

- 状态：已接受
- 日期：2026-10-03
- 范围：单题多轮陪练、答案核验、掌握度状态转换与表达式安全边界

## 摘要

在 AI 教学场景里，最危险的故障不是“模型答不出来”，而是“模型顺着学生的话胡乱给对、跳过练习直接宣布已掌握”。我们把**教学权限与生成权限彻底拆开**：语言模型只负责解释、追问和给提示；判题等价性由受限 AST 白名单驱动的 SymPy 判等器（`answer_solver.py`）裁决，阶段推进由代码状态机（`StatefulTutor`）独占，错题是否进入 `mastered` 必须经过独立变式题的确定性验证。这套设计的代价是牺牲了一部分开放式题型的自动判分覆盖率——所有判不出的题目统一落到 `undecidable` 或人工复核，绝不靠模型猜测凑数。

## 要解决的问题

早期版本在两个关键点上过度信任了大模型的自我断言：

1. **核验阶段的虚假“求解器一致”**：出题核验曾让模型自己输出布尔值 `solverAgreement`，字段名暗示跑过求解器，实际上只是模型给自己盖章。
2. **对话里的状态漂移**：当学生在陪练中回复“我懂了”或给出似是而非的口头解释时，仅靠 Prompt 约束的模型很容易直接表扬并结束辅导，甚至跳过变式验证把错题标为已掌握。

一旦这两类误判写入数据库，后续的班级看板、错因统计和间隔复习全都会建立在错误事实上。

## 决策

### 1. 判题权收回确定性程序，且采用三态结果

`apps/api/domain/questions/answer_solver.py`（`SOLVER_VERSION = "answer-solver-v5"`）只做数学等价性验证（`simplify(a - b) == 0` / `Expr.equals`），绝不代为解题：

- **分层判等**：优先走 `answer_evaluator.parse_number` 处理教材常见的分数、百分号和千分位；数值层解不了再升级到符号层。
- **三态输出（`agree` / `disagree` / `undecidable`）**：面对几何证明、开放简答或含中文说明的答案，宁可返回 `undecidable` 交给人看，也不强行猜对错。预处理前通过 ASCII 字符白名单过滤中文与非数学符号，防止 SymPy 把“见解析”偷偷造出假符号而误判为 `disagree`。
- **防表达式注入与 DoS 预算**：学生输入的 `numericAnswer` 不可信，绝不进入 `eval` 或无限制的 `sympy.sympify`。我们改用 Python `ast` 白名单构造表达式，并在构造前卡死七项上限：长度 `<= 512`、AST 节点 `<= 64`、嵌套深度 `<= 16`、指数 `<= 100`、整数位数 `<= 4096`、展开项数 `<= 128`、多项式次数 `<= 64`；函数只放行单参 `sqrt`。任何超预算输入直接返回 `undecidable`。

### 2. 陪练状态机由代码独占，对话永远不能写入 `mastered`

`apps/api/application/services/stateful_tutor.py` 将单题陪练拆成 `TutorEngine`（单轮判题与引导）与 `StatefulTutor`（跨请求状态转换）两个边界：

```mermaid
stateDiagram-v2
  [*] --> diagnose
  diagnose --> explain: 答错或求助
  diagnose --> practice: 确定性答对 / 确认就绪
  explain --> explain: 仍错误或继续追问
  explain --> practice: 确定性答对 / 确认就绪
  practice --> explain: 答错
  practice --> verify: 确定性答对
  verify --> verify: 辅导终点（不直接写 mastered）
```

以一个典型场景为例：学生拍照上传一道解方程错题，在 `explain` 阶段看懂思路后输入“明白了，下一题”。模型此前常把这句话当成“未作答”而原地循环追问；现在 `infer_student_intent` 把它识别为确定性动作 `confirm-ready`，由代码推进到 `practice`，再经独立 `VariationStore` 生成不同变式题并完成确定性判题，通过后才由 `MistakeStore` 执行 `unmastered → mastered` 并触发复习排期。

### 3. 归因门禁与证据可回放

模型在陪练中提出的 `misconception`（错因假设）必须带置信度与证据经过门禁，只有 `needsConfirmation=false` 时才持久化为 `ai_error_reason`，否则保留既有判断；学生自评归因与 AI 归因分开存储，变式出题策略记录实际采信来源（`errorStrategy.source`），保证每一条教学建议都能追溯到原始证据。

## 比较过的方案

| 方案 | 优点 | 为什么不选 |
| --- | --- | --- |
| 纯 Prompt + LLM-as-Judge 判题与推进阶段 | 实现快，覆盖开放题 | 模型容易被学生话术带偏，同一答案多次调用结果漂移，无法审计 |
| 直接调用 `sympy.sympify(student_input)` | 几行代码即可支持任意数学式 | 存在动态解析安全风险，且嵌套幂（如 `9**9**9`）会直接打死 Worker CPU |
| 对话结束即标记 `mastered` | 体验丝滑、少一步验证 | 把“听懂了”等同于“会做了”，严重高估真实掌握率 |

## 代价、风险与当前边界

- **开放题与复杂证明无法自动判对**：几何证明、英语开放简答仍需教师人工确认，系统只做结构辅助与原句依据校验（见 `domain/chapters/english.py`）。
- **变式题质量仍依赖生成模型**：状态机保证了“不过关不算掌握”，但变式题本身是否贴合目标错因，仍受所选底座模型质量影响。
- **未验证项**：该闭环的软件状态转换已有完整单测与 PostgreSQL 集成测试（`tests/test_answer_solver.py`、`tests/test_stateful_tutoring.py`），但真实学生长期使用的提分效果尚未经过对照组试验验证。
