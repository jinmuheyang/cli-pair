# /claude-pair 使用指导说明

这份说明基于当前版本的 [SKILL.md](./SKILL.md) 与 [claude_run.py](./scripts/claude_run.py) 整理，按「宿主安装 → 双模式定位 → 日常高频场景 → 默认规则与安全护栏 → 避坑与手动命令」排列，方便随时查阅。

---

## 1. 宿主安装与快速自检

`claude-pair` 是**跨宿主中立**技能，可在 **Antigravity**、**Codex CLI** 或任何支持 skills 与本地命令行的 Agent 宿主中安装使用，不依赖任何第三方 Python 包（仅需 Python 3.9+ 标准库与本地已登录的 Claude Code CLI）。

```bash
# 1. Antigravity 全局安装
git clone https://github.com/jinmuheyang/claude-pair.git ~/.gemini/config/skills/claude-pair

# 2. Codex CLI 全局安装（按你的 Codex skills 目录择一）
git clone https://github.com/jinmuheyang/claude-pair.git ~/.codex/skills/claude-pair
# 或 ~/.agents/skills/claude-pair

# 3. 通用安装方式（任意支持 skills 的宿主）
npx skills add jinmuheyang/claude-pair --skill claude-pair
# 或直接克隆到 <host_skills_dir>/claude-pair
```

安装后可执行一次干跑验证（将 `<skill_dir>` 替换为你的实际安装目录；Windows 下在前面加 `python `）：

```bash
<skill_dir>/scripts/claude_run.py start --cwd /tmp --dry-run
```

> 默认归档与 worktree 目录统一位于 `~/.cli-pair/runs/claude` 与 `~/.cli-pair/worktrees/claude`（优先级：`--runs-root` / `--worktrees-root` → 兼容环境变量 `CLAUDE_PAIR_RUNS_ROOT` / `CLAUDE_PAIR_WORKTREES_ROOT` → 统一环境变量 `CLI_PAIR_RUNS_ROOT` / `CLI_PAIR_WORKTREES_ROOT` → `CLI_PAIR_HOME`）。若磁盘上仍有旧版 `~/.claude-pair/{runs,worktrees}` 目录，程序绝不会自动删除或搬迁；可通过 `CLAUDE_PAIR_RUNS_ROOT=~/.claude-pair/runs` 按需查看或清理。

---

## 2. 核心定位与双模式协作

`/claude-pair` 让**宿主 Agent**（Antigravity、Codex CLI 等）与**本地 Claude Code CLI** 按任务性质切换两种协作模式，底层统一复用 `claude_run.py` 的零轮询与安全隔离护栏：

| 模式 | 适用场景 | 协作关系与方式 | 输出与收口 |
| :--- | :--- | :--- | :--- |
| **委派模式（Delegation）** | 蓝图已定稿的重型编码/机械重构、有测试兜底的修 Bug 闭环、**代码/diff** 独立或对抗式 Review、`--worktree` 并行副线 | 宿主 Agent 负责调研、锁定蓝图、逐项验收 diff/测试/验收覆盖度与 Git 合并；Claude 按蓝图定向执行或做高密度代码审计 | 写任务带 `=== GIT DIFF SUMMARY ===`；代码审计用 `--receipt review`（原生 `--json-schema` + 0-token 路径/行号接地预检） |
| **平等协作模式（Peer）** | 联手架构设计、方案权衡、规则/文档共审、独立第二意见 | **盲审防锚定平等对话**：宿主先把自己的独立初判落盘，不把草稿结论透给 Claude；不锁蓝图、不套代码找 Bug 模板 | 自由 Markdown 输出（不挂 `--receipt`）；遇实质分歧自动补**最多 1 轮**防惯性 `resume` 交叉质证，核查分歧与共同前提后按「共识 / 分歧与权衡 / 建议与待拍板项」汇报 |

---

## 3. 日常高频场景（怎么跟宿主 Agent 说）

直接用自然语言提出需求即可，宿主 Agent 会用精简文件路径/行号指针（**sparse pointers**）拼装提示词并异步调度 Claude：

### 场景 A：重型编码 / 机械重构（委派 · 蓝图锁定 + `blocked` 停机护栏）
- **适用**：方案已定、改动面大但规则清晰。蓝图会显式区分**已确认约束**与**待定假设**，并指示 Claude 遇到会改变方向的未定义约束时直接回报 `blocked`（在 `--receipt task` 的 `open_issues` 中列出具体问题），绝不擅自拍板；验收时会逐条核对验收条件覆盖度（不只看既有测试通过）。
- **话术示例**：
  > 「你先调研并锁定接口和改动蓝图，然后用 `/claude-pair` 交给 Claude 按蓝图批量改完，完成后你帮我验收 diff、测试和验收条件覆盖度。」

### 场景 B：测试兜底的修 Bug 闭环（委派 · 自动 `resume` 返工）
- **适用**：有明确复现命令或单测套，要求修到全绿且不准削弱断言。
- **话术示例**：
  > 「用 `/claude-pair` 让 Claude 修复这批失败用例，不许放宽断言；如果首轮未全绿，直接 `resume` 返工（最多 2–3 轮），全部验证通过后再向我汇报。」

### 场景 C：独立只读 / 对抗式代码 Review（委派 · 结构化 JSON 收据）
- **适用**（仅限代码 diff / 源码实现审计）：
  - **常规 `standard` review**：核对改动是否满足蓝图/规格、有无回归、边界与契约遗漏。
  - **对抗式 `adversarial` review**：假定改动藏着缺陷，专攻架构假设、失败/重试/回滚路径、权限/信任边界、并发竞态与规格漏洞。
- **机制**（详见 [references/review.md](./references/review.md)）：新开只读会话并启用 `--mode read-only --receipt review`（绑定 `schemas/review-receipt.json`）。宿主先核对审查基线是否仍与当前交付 diff 一致、优先排查 `grounding_warnings`，再逐条对照源码验真（高危争议项若可低成本复现则先跑最小 PoC）；汇报时按严重度列出真问题，并简短附带被排除的 `critical`/`high` 项及一行排除理由。若修复触及权限、并发、状态机或结构性重构，会对修复 diff 补跑一次轻量只读复审。
- **话术示例**：
  > 「用 `/claude-pair` 新开一个 `read-only` 会话，按对抗式 review（adversarial）模式审一下当前分支 diff，重点查权限边界和异常回滚，逐条验真后再告诉我真实问题。」

### 场景 D：盲审平等协作 / 架构权衡 / 文档规则共审（Peer 模式）
- **适用**：联手审阅 `CLAUDE.md`/`AGENTS.md`/RFC/技术方案、开放式架构选型或独立第二视角。
- **机制**（详见 [references/peer.md](./references/peer.md)）：
  1. **盲审独立初判**：宿主先把自己的独立初判落盘到 scratch，发给 Claude 的 prompt 只保留原始目标、约束与文件路径指针，严禁剧透宿主草稿结论。
  2. **自由文本传输**：走 `claude_run.py start --mode read-only`（**不挂 `--receipt`**）。
  3. **防惯性交叉质证（最多 1 轮）**：若存在实质分歧，自动在同一 `session_id` 上 `resume` 1 轮交换反驳理由，要求明确说明**哪些新证据改变了判断、哪些没有及理由**；若第 2 轮冒出全新方案，不擅自加轮，交由你决定是否追问一轮。
  4. **共同前提核查 + 双视角汇总**：不仅核实分歧点，也核查双方共同依赖的文件/配置/版本/环境前提（无法核实则显式标注不确定），输出「共识 / 分歧与权衡 / 建议与待拍板项」。
- **话术示例**：
  > 「你和 Claude 用 `/claude-pair` 盲审这份架构设计稿，各自独立看，有实质分歧就碰撞一轮，核实关键前提后把共识和分歧整理给我拍板。」

### 场景 E：轻量隔离副线（`--worktree` · Tier 1 默认模式）
- **适用**：同时推进 1–2 个互不干扰的副线，或不想弄脏主工作区。
- **机制**（详见 [references/worktree.md](./references/worktree.md)）：`claude_run.py` 在 `~/.cli-pair/worktrees/claude/<run_name>/<repo>` 托管创建 detached Git worktree，完成后自动输出 `=== GIT DIFF SUMMARY ===`。经你确认后，宿主以 `git apply --check` / `git apply --3way` + 拷贝范围内新增文件合回主区并复验，全绿后用 `git worktree remove` + `git worktree prune` 清理。
- **话术示例**：
  > 「把任务 A 和任务 B 用 `/claude-pair` 的 `--worktree` 并行派给两个 Claude，先别自动合并，验收后汇报各自改动，我确认后再合回主工作区。」

### 场景 F：复杂多波次 Spec 自动编排（`--worktree` + DAG · Tier 2 模式）
- **适用**：大型 Spec 存在依赖关系（Wave 2 依赖 Wave 1 已合入 `HEAD`），希望一次授权后在本地集成分支自动推进。
- **机制**：宿主拆分任务 DAG 并**一次性申请授权**建立专属本地集成分支（如 `claude/<task>`，不动 `main`） → 每波只并行派发当前无前置阻塞的 frontier → 核验 `base_head` 与当前集成分支 `HEAD` 一致、验收并合并提交解锁下一波 → 全波结束后跑 1 次独立只读 review 并统一收口（高危修复补跑修复 diff 复审） → 清理临时 worktree，停在本地集成分支等你验收（**绝不**自动合 `main`、`git push` 或开 PR）。

### 场景 G：长任务运行中纠偏 / 优雅中断（`--backend stream`）
- **适用**：耗时较长、容易跑偏的重型任务，希望运行中随时查询进度、软中断纠偏（支持附带 `--image` 截图）或提前优雅停止。
- **机制**：启动时指定 `--backend stream`（双向 `stream-json` + 本地原子控制通道 `run_dir/control/`），运行中随时执行 `status`、`steer` 或 `interrupt`。其中 `steer` 会在同一活进程内先发软中断再立即注入纠偏指令；`interrupt` 会以退出码 `5` 优雅结束并保留 `session_id` 以便后续 `resume`。
- **话术示例**：
  > 「用 `/claude-pair` 的 `stream` 后端让 Claude 做这个模块迁移；如果中途我需要改方案，帮我直接 `steer` 纠偏。」

### 场景 H：会话分叉（`fork`）与多模态图片输入（`--image`）
- **会话分叉 (`fork`)**：基于已有 `session_id` 执行 `fork`（底层 `--resume <id> --fork-session`，可叠加 `--worktree`，同样支持 `--thread-id` 别名），在不污染原会话的前提下尝试备选方案。
- **多模态输入 (`--image`)**：可重复传入本地 png/jpeg/webp/gif（单图上限 20 MB，自动转 base64 经 `stream-json` 发送），适用于 UI 修复、报错截图分析或视觉验稿。

---

## 4. 默认配置与安全护栏速查

| 能力项 | 默认行为 | 如何按需开启 / 调整 |
| :--- | :--- | :--- |
| **执行后端 (`--backend`)** | `print`（单轮 `claude -p --output-format stream-json --verbose`；传入 `--image` 时自动启用 `--input-format stream-json`） | 需要中途 `status`/`steer`/`interrupt` 时传 `--backend stream` |
| **会话句柄 (`--session-id`)** | `resume` / `fork` 统一使用 `--session-id <UUID>` | 同时兼容 `--thread-id <UUID>` 别名，方便从 `codex-pair` 切换 |
| **权限模式 (`--mode`)** | `workspace-write`（`acceptEdits` + POSIX OS 沙箱 `autoAllowBashIfSandboxed: true` + 禁用 `EnterWorktree`/`ExitWorktree`） | Review 与 Peer 用 `read-only`（`dontAsk` + 禁用写工具 + 只读 Bash 白名单 + OS 沙箱）；`full-access`（`bypassPermissions`）必须经用户明确授权 |
| **需用户显式授权的提权开关** | 默认全部关闭 | `--mode full-access`、`--trust`（加载项目/本地 `.claude/settings.json` hooks 与权限，默认仅 `--setting-sources user`）、`--allow-desktop`（开启 Chrome/外部桌面 MCP，默认无头隔离）、`--no-sandbox`、`--allow-nested`、`--watch-terminal` |
| **递归与自调用防环护栏** | 第 1 跳检测宿主环境变量（`CLAUDECODE` 会直接拦截自调 Claude），第 2+ 跳自动维护 `PAIR_CALL_STACK`（默认 `PAIR_MAX_DEPTH=1`）并清理子进程宿主标记 | 确有需要时须经用户明确同意并加 `--allow-nested` |
| **模型、思考与预算** | 继承 `~/.claude/settings.json` | 按需传 `--model`、`--effort`（`low`/`medium`/`high`/`xhigh`/`max`）、`--fallback-model`、`--max-budget-usd <美元上限>` |
| **结构化收据与代理降级** | 默认自由文本 `report.md`；`--receipt review/task` 或 `--output-schema` 默认走 Claude 原生 `--json-schema` 校验并落盘 `receipt.json` | 若自定义网关/中转代理不支持 `StructuredOutput` 工具层，传 `--no-native-json-schema` 退回正文 JSON 提取+校验 |
| **网络 Preflight** | 自动读取环境变量或 `~/.claude/settings.json` 中的 `ANTHROPIC_BASE_URL`；若启用了 `CLAUDE_CODE_USE_BEDROCK` / `VERTEX` / `FOUNDRY` 则自动跳过直连 Anthropic 检查 | 特殊非 HTTPS/自定义环境可用 `--no-preflight` |
| **超时与防卡死** | 异步后台执行、零轮询；默认总超时 6 小时（`--timeout 21600`） | 易挂起任务可加 `--idle-timeout <秒>`，静默超时自动中止并保留 `session_id` 与日志 |
| **运行归档与 Worktree** | `~/.cli-pair/runs/claude` 与 `~/.cli-pair/worktrees/claude`（支持 `CLAUDE_PAIR_*` / `CLI_PAIR_*` / `CLI_PAIR_HOME` 覆盖） | `runs` 查历史与花费/Token，`worktrees` 审遗留工作树，`prune` 清理旧归档 |

---

## 5. 关键铁律与避坑指南

1. **会话隔离与 `resume` 边界**
   - `resume` 只用于**同一个任务**的紧凑返工循环（通常 1–3 轮）或 Peer 模式的交叉质证（最多 1 轮）；想试备选方案用 `fork`；换新任务、做独立 review / Peer 协作、或返工 2–3 轮仍跑偏时，果断提炼最新状态并 `start` 新会话。
2. **自定义网关 / 代理报 `StructuredOutput` 或 `error_max_structured_output_retries`**
   - 部分第三方兼容网关无法正确处理原生 `--json-schema` 对应的 `StructuredOutput` 工具调用；加上 `--no-native-json-schema` 即可切回正文 JSON 提取与本地 Schema 校验（注意该参数不会自动向提示词注入 Schema，需同时在 prompt 或 `--append-system-prompt` 中指示输出符合目标 Schema 的单个 JSON 代码块）。
3. **沙箱内权限拒绝（`permission_denials`）**
   - 若摘要或 `meta.json` 出现 `permission_denials`，先核实是不是 `read-only` 白名单或 OS 沙箱按预期拦住了写入/越权命令；确需放行时优先用最小范围的 `--allowed-tools` 或 `--add-dir`，切勿未经确认直接上 `--no-sandbox` 或 `--mode full-access`。
4. **Worktree 必知细节**
   - `--worktree` 永远从当前 Git `HEAD` 分叉，**看不到主工作区未提交的改动**。
   - 在已有 worktree 里返工时，必须省略 `--worktree` 并传 `--cwd <已有 worktree 路径>`（`resume --worktree` 会直接被拦截报错）。
   - 清理必须走 `git worktree remove [--force] <path>` + `git worktree prune`，切勿手动 `rm -rf`。

---

## 6. 手动终端常用命令速查

平时由宿主 Agent 代劳即可；如需自己在终端查看进度、演练参数或维护归档（将 `<skill_dir>` 替换为实际安装目录）：

```bash
# 1. 实时查看最近一次运行中的 Claude 任务事件流（0 token 消耗，Ctrl+C 不影响后台任务）
<skill_dir>/scripts/claude_run.py watch

# 2. 回放某次历史运行日志并立即退出
<skill_dir>/scripts/claude_run.py watch \
  --run-dir ~/.cli-pair/runs/claude/<timestamp>-<job_id> --no-follow

# 3. 演练检查最终解析出的 CLI 路径、设置与命令（不实际运行、不建归档目录）
<skill_dir>/scripts/claude_run.py start \
  --cwd /abs/project/path --receipt review --dry-run

# 4. 查看当前任务状态、历史清单（含 Token 与费用）或托管 worktree 盘点
<skill_dir>/scripts/claude_run.py status
<skill_dir>/scripts/claude_run.py runs --active
<skill_dir>/scripts/claude_run.py worktrees --existing-only

# 5. 向运行中的 --backend stream 任务发送软中断纠偏或优雅中断
<skill_dir>/scripts/claude_run.py steer \
  --message "改用方案 B，保持公共 API 签名不变"
<skill_dir>/scripts/claude_run.py interrupt

# 6. 预览并清理超过 14 天的旧归档（保留最近 20 条，自动跳过运行中任务与活跃 worktree）
<skill_dir>/scripts/claude_run.py prune --days 14 --keep 20 --dry-run
```

**退出码速查**：
- `0`：正常完成（`ok`）
- `1`：Claude 执行失败（`error`）、墙钟超时（`timeout`）或静默超时（`idle_timeout`）
- `2`：参数错误、校验失败、递归/自调用防环拦截（`CLAUDECODE` / `PAIR_CALL_STACK`）或前置环境错误
- `3`：网络 preflight 未通过，或启动阶段连接失败（`network_error`）
- `5`：运行中的 `stream` 轮次已被 `interrupt` 优雅中断（`interrupted`，`session_id` 与日志已保留，可继续 `resume`）
