# cli-pair

[![CI](https://github.com/jinmuheyang/cli-pair/actions/workflows/ci.yml/badge.svg)](https://github.com/jinmuheyang/cli-pair/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/jinmuheyang/cli-pair)](https://github.com/jinmuheyang/cli-pair/releases)
[![Python 3.9+](https://img.shields.io/badge/Python-3.9%2B%20stdlib--only-3776ab.svg)](https://www.python.org/)
[![License](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](./LICENSE)

[English](./README.md) | **简体中文** · [更新日志](./CHANGELOG.md)

用一个零依赖跨宿主 Skill，把你的 AI 编程 Agent 与本地 **OpenAI Codex CLI**、**Claude Code CLI** 和 **Antigravity CLI（`agy`）** 无缝结对协作。

无论是多文件重型编码与测试闭环修复、只读对抗式代码审查、一条命令向 2–3 个模型并行扇出对比、无锚定偏见的盲审设计讨论，还是在独立 Git worktree 中并行推进多条支线——全程异步执行、零轮询、零第三方 Python 依赖。

![cli-pair 并行扇出进度流与跨模型审查对比](./docs/assets/demo-fanout.svg)

## 选择适合你的分发包

如果你同时使用多个 CLI，推荐直接安装统一包 `cli-pair`；如果只搭配单一 CLI，也可以直接选用零依赖独立仓：

| 分发包 | 适用场景 | 获取方式 |
|---|---|---|
| **`cli-pair`**（统一包） | 同时使用多个宿主（Antigravity、Claude Code、Codex CLI），一次安装维护 | 本仓库 [`dist/cli-pair/`](./dist/cli-pair/) |
| **`codex-pair`** | 仅与 OpenAI Codex CLI 结对 | [`jinmuheyang/codex-pair`](https://github.com/jinmuheyang/codex-pair) |
| **`claude-pair`** | 仅与 Claude Code CLI 结对 | [`jinmuheyang/claude-pair`](https://github.com/jinmuheyang/claude-pair) |
| **`agy-pair`** | 仅与 Antigravity CLI（`agy`）结对 | [`jinmuheyang/agy-pair`](https://github.com/jinmuheyang/agy-pair) |

四个包共用同一运行态目录（`~/.cli-pair/`），在独立包与统一包之间切换无需任何数据迁移。

## 工作原理

```mermaid
flowchart LR
    Host["宿主 Agent<br/>(Antigravity / Claude Code / Codex)"] --> Router["cli-pair<br/>防递归护栏 · 无头沙箱"]

    Router --> Single["单点委托<br/>(--worktree 或原地净增量)"]
    Router --> Fanout["只读并行扇出 fanout<br/>(同时派发 2-3 个对端 CLI)"]
    Router --> Peer["盲审对等协作<br/>(独立成文 + 最多 1 轮交锋)"]

    Single --> Providers["本地对端 CLI<br/>codex · claude · agy"]
    Fanout --> Providers
    Peer --> Providers

    Providers --> Stderr["stderr：实时进度流<br/>(单宽等齐 · 有界去重 · 自动脱敏)"]
    Providers --> Stdout["stdout：结构化回执<br/>(JSON Schema · 跨模型重叠对比 · net-delta.patch)"]
```

## 核心能力

- **重型编码与迁移**：主 Agent 先探清代码并锁定接口蓝图，再把多文件改动委托给对端 CLI 实施，完成后由主 Agent 核验 diff 与测试。
- **测试护航修复循环**：将失败用例交给对端 CLI，通过 `resume` 多轮迭代直至全绿，并确保断言不被削弱。
- **独立只读代码审查（`standard` / `adversarial`）**：在独立只读沙箱中审查分支 diff 或模块，输出经 JSON Schema 校验的结构化发现，并自动做真实文件/行号落地校验。
- **盲审对等协作（Blind Peer）**：评审架构、RFC 或 Agent 规则时避免先入为主——双方先独立形成观点，仅针对实质分歧进行最多 1 轮交叉质询，最后汇总共识与权衡项。
- **并行多模型扇出（`fanout`）**：一条指令将只读任务并行派发给 2–3 个对端 CLI（`--providers auto` 自动排除当前宿主），在 `stderr` 输出有界多路实时进度流，并在 `--receipt review` 模式下自动按行号重叠比对跨模型共识与独有发现。
- **受控 Git worktree 与零污染净增量补丁（`net-delta.patch`）**：多条并行任务可在独立 detached worktree 中互不干扰，待你审阅 diff 后再合并；即使在已有未提交改动的脏工作区原地协作，也能通过临时 `GIT_INDEX_FILE` / `GIT_OBJECT_DIRECTORY` 自动抽离仅属于本轮的 `<run_dir>/net-delta.patch`（对真实 `.git/` 零写入）。

## 日常怎么用

装好之后直接用自然语言跟你的主 Agent 说话即可，无需背命令行参数：

- *「让 Codex 对我当前分支的 diff 做一次只读对抗式审查，逐条核实代码后只汇报真实 bug。」*
- *「你先定好接口和迁移方案，然后用 `cli-pair` 让 Claude 实施改动并把测试跑绿。」*
- *「用 Antigravity CLI 对 `docs/architecture.md` 做一轮盲审——先各自独立评估，再针对分歧交叉质询，最后给我权衡结论。」*
- *「用 `cli-pair fanout` 同时让 Codex 和 Claude 对这份 diff 做对抗式审查，核实每一条发现并标出双方达成共识的问题。」*
- *「把任务 A 和 B 拆成两个并行的 `--worktree` 委托给 Codex，做完等我审完 diff 再决定是否合入。」*

## 支持的 CLI 与能力矩阵

| 能力 | Codex（`codex`） | Claude Code（`claude`） | Antigravity（`agy`） |
|---|---|---|---|
| `start` 与 `resume` | 支持（`--thread-id`） | 支持（`--session-id`） | 支持（`--conversation-id`） |
| 会话 `fork` | 支持 | 支持 | 不支持（`agy` 仅 TUI 可用） |
| 实时 `status` 与 `interrupt` | 支持（`--backend app-server`） | 支持（`--backend stream`） | 支持（优雅 `SIGINT`） |
| 运行中 `steer` 纠偏 | 支持（`--backend app-server`） | 支持（`--backend stream`） | 不支持（改用 `interrupt` + `resume`） |
| `--ephemeral` 临时会话 | 原生支持 | 原生支持 | 模拟清理（`conversations clean`） |
| 多模态 `--image` | 支持 | 支持 | 支持 |
| 受控 `--worktree` | 支持 | 支持 | 支持 |
| 每轮 `net-delta.patch` | 支持（零写入 `.git/`） | 支持（零写入 `.git/`） | 支持（零写入 `.git/`） |
| 结构化回执（`review` / `task`） | 支持 | 支持 | 支持 |

## 与同类工具的客观对比

不同工具面向不同的架构取舍，下表基于公开实现总结差异，方便按需选择：

| 对比维度 | `cli-pair` | [`openai/codex-plugin-cc`](https://github.com/openai/codex-plugin-cc) | [`keli-wen/cospan`](https://github.com/keli-wen/cospan) | [`aarondfrancis/counselors`](https://github.com/aarondfrancis/counselors) |
|---|---|---|---|---|
| **产品形态** | 纯跨宿主 Agent Skill + CLI（不改写宿主配置/Hook 文件，仅链接或复制 Skill 目录） | OpenAI 官方 Claude Code 插件（`/codex:*`） | CLI + 多宿主插件 + MCP + IDE 侧边栏 | 独立多 CLI 并行提问器 |
| **运行依赖与安装** | **Python 3.9+ 标准库**（0 第三方依赖；支持 `uvx`、`install.sh`/`install.ps1`、`git clone`） | Node.js 18.18+（Claude Code `/plugin marketplace`） | Node.js（`npm install -g`） | 独立二进制（Homebrew / 安装脚本）或 Node.js（`npm`） |
| **支持范围与方向** | **Codex、Claude Code、Antigravity（`agy`）** 三端双向互调 + 单包独立仓 | **Claude Code → Codex** | 多 Harness（Claude、Codex、Antigravity、DeepSeek、Grok 等） | 向本地已安装 CLI 并行扇出（Claude、Codex、Gemini、Amp、自定义） |
| **核心特色** | 编码/修测闭环、Schema 校验 + 行号落地审查、盲审、只读 `fanout`、受控 `--worktree`、零污染 `net-delta.patch` | 原生 `/codex:review`、`/codex:adversarial-review`、`/codex:rescue`、会话迁移 | 异步编排、`.mjs` 可编程流水线（`cospan-flow`）、跨 worktree 侧边栏面板 | 轻量快速的跨模型多视角并行意见汇总 |
| **更适合你，如果你…** | 想要一个零依赖、无守护进程、在三端宿主一致运行的克制型 Skill，看重安全沙箱与干净补丁产物 | 深度驻留在 Claude Code 中，偏好官方 `/codex:*` 斜杠命令体验 | 需要可编程多步流水线、MCP/侧边栏可视化面板或更多模型 Harness | 主要需求是一句话向多个本地 CLI 并行征集意见与对比 |

## 环境要求

- **Python 3.9+**（纯标准库，无需 `pip install`）
- 本地已安装并登录 **至少一个支持的 CLI**（`codex`、`claude` 或 `agy`）
- **Git**（可选，仅在使用 `--worktree` 或 `net-delta.patch` 时需要）

## 安装方式

### 1. 让你的 Agent 自动安装（最快）

直接把下面这句话发给 Antigravity、Claude Code 或 Codex CLI：

> 请阅读 `https://raw.githubusercontent.com/jinmuheyang/cli-pair/main/INSTALL_FOR_AGENTS.md`，按步骤为我本机的 Agent 宿主安装并验证 `cli-pair`。

（如果你已经克隆了本仓库，也可以直接让 Agent 读取本地的 [`INSTALL_FOR_AGENTS.md`](./INSTALL_FOR_AGENTS.md)。）

### 2. 一键命令行安装 + 自动 `doctor` 体检

使用 `uvx`（免克隆，自动安装 Skill 并执行只读 `doctor` 体检）：

```bash
uvx --from git+https://github.com/jinmuheyang/cli-pair.git cli-pair install
```

或运行独立安装脚本（Python 3.9+ 纯标准库，自动校验 GitHub Release SHA-256 校验和）：

```bash
# macOS / Linux
curl -fsSL https://raw.githubusercontent.com/jinmuheyang/cli-pair/main/install.sh | bash
```

```powershell
# Windows (PowerShell)
irm https://raw.githubusercontent.com/jinmuheyang/cli-pair/main/install.ps1 -OutFile $env:TEMP\cli-pair-install.ps1
& $env:TEMP\cli-pair-install.ps1
```

可通过 `--hosts antigravity,claude,codex` 指定目标宿主、`--dry-run` 仅预览变更，或 `--uninstall` 安全卸载 Skill 软链与安装目录（绝不会触碰 `~/.cli-pair/{runs,worktrees}` 中的历史日志与 worktree）。

<details>
<summary>3. 手动安装（git clone + 软链）</summary>

克隆仓库后，将 `dist/cli-pair` 软链或复制到对应宿主的 skills 目录（或在仓库根目录直接运行 `python3 install.py`）：

```bash
git clone https://github.com/jinmuheyang/cli-pair.git ~/cli-pair

# 按需链接到你使用的宿主目录：
ln -s ~/cli-pair/dist/cli-pair ~/.gemini/config/skills/cli-pair   # Antigravity
ln -s ~/cli-pair/dist/cli-pair ~/.claude/skills/cli-pair          # Claude Code
ln -s ~/cli-pair/dist/cli-pair ~/.codex/skills/cli-pair           # Codex CLI
```

</details>

> **从独立版 `codex-pair` / `claude-pair` / `agy-pair` 升级？** 建议移出或禁用同一 `skills/` 目录下的独立包，避免同一宿主同时触发两个同源 Skill。

### 验证安装

```bash
# 只读环境与配置体检（检查 Python、git、三端 CLI、配置文件与状态目录）
python3 ~/.cli-pair/skill/cli-pair/scripts/cli_pair.py doctor
# 可选：附加只读 HTTPS 连通性检测或输出 JSON
python3 ~/.cli-pair/skill/cli-pair/scripts/cli_pair.py doctor --network --json

# 查看能力矩阵，或对任意已安装 CLI 做零副作用 dry-run（不发网络请求、不落盘）
python3 ~/.cli-pair/skill/cli-pair/scripts/cli_pair.py providers
python3 ~/.cli-pair/skill/cli-pair/scripts/cli_pair.py codex start --cwd /tmp --dry-run
```

## 默认安全护栏

- **默认沙箱与无头隔离**：后台任务默认隔离桌面键鼠与浏览器工具，绝不抢占你的前台窗口（确需放开可显式授权 `--allow-desktop`）。
- **高影响参数必须显式确认**：`--mode full-access`、`--trust`、`--no-sandbox`、`--allow-desktop`、`--allow-nested`、`--watch-terminal` 等开关均需用户明确确认。
- **防自调用与无限递归**：内置宿主识别与 `PAIR_CALL_STACK` 调用深度护栏，阻止 CLI 意外递归调用自身。
- **日志脱敏与跨终端等宽对齐**：实时 `stderr` 进度流与 `watch` 自动剥离不可信控制字符、对 URL 凭据 / Token / API Key / 结构化工具入参做脱敏，并在旧版编码终端自动降级为纯 ASCII，同时保持 `stdout` 严格结构化。
- **统一干净的运行态目录**：所有日志与受控 worktree 默认存放在 `~/.cli-pair/{runs,worktrees}/<provider>`（支持 `--runs-root`、`--worktrees-root`、`CLI_PAIR_*` 或 `CLI_PAIR_HOME` 覆写），绝不动旧版目录（`~/.gemini/codex-pair-*`、`~/.claude-pair/*`）。

## 常用命令行速查

通常由你的主 Agent 自动调用，你也可以在终端里直接做体检、观察或清理：

```bash
# 全量只读体检（加 --network 可测 HTTPS 连通性）
python3 ~/.cli-pair/skill/cli-pair/scripts/cli_pair.py doctor

# 向 2-3 个对端 CLI 并行扇出只读审查（auto 自动排除当前宿主）
python3 ~/.cli-pair/skill/cli-pair/scripts/cli_pair.py fanout --providers auto --cwd /abs/project --receipt review --prompt-file /abs/prompt.md

# 零 Token 实时围观正在运行的任务（Ctrl+C 仅退出观察，不中断后台任务）
python3 ~/.cli-pair/skill/cli-pair/scripts/cli_pair.py codex watch   # 或 claude / agy

# 跨全部 CLI 查看运行记录、受控 worktree，或预览清理旧归档
python3 ~/.cli-pair/skill/cli-pair/scripts/cli_pair.py runs --all
python3 ~/.cli-pair/skill/cli-pair/scripts/cli_pair.py worktrees --all --existing-only
python3 ~/.cli-pair/skill/cli-pair/scripts/cli_pair.py prune --all --days 14 --keep 20 --dry-run
```

更详尽的配置项、环境变量优先级、退出码与排查手册请见：
- 统一包指南：[`dist/cli-pair/GUIDE.md`](./dist/cli-pair/GUIDE.md)
- 各 CLI 独立指南：[Codex](./dist/codex-pair/GUIDE.md) · [Claude Code](./dist/claude-pair/GUIDE.md) · [Antigravity CLI](./dist/agy-pair/GUIDE.md)
- 版本演进：[`CHANGELOG.md`](./CHANGELOG.md)

---

## 开发与贡献

本仓库是全部四个 `dist/` 分发包的单一数据源（SSOT）。请只修改 `core/`、`providers/`、`orchestrator/cli_pair/`、`cli_pair_pkg/`、`install.py`、`tools/` 与 `tests/`，**不要直接手改 `dist/` 中的生成文件**。

```mermaid
flowchart LR
    subgraph SSOT["SSOT 源码"]
        Core["core/<br/>pair_core · protocols · schemas"]
        Prov["providers/<br/>codex · claude · agy"]
        Orch["orchestrator/cli_pair/<br/>cli_pair.py · fanout.py"]
    end

    Build["tools/build_dist.py<br/>(确定性构建 · 0 漂移)"]

    SSOT --> Build
    Build --> D1["dist/cli-pair/<br/>(统一多端包)"]
    Build --> D2["dist/codex-pair/<br/>→ jinmuheyang/codex-pair"]
    Build --> D3["dist/claude-pair/<br/>→ jinmuheyang/claude-pair"]
    Build --> D4["dist/agy-pair/<br/>→ jinmuheyang/agy-pair"]
```

```bash
# 1. 重新构建 dist/ 下全部 4 个零依赖包
python3 tools/build_dist.py

# 2. 校验 SSOT 与 dist/ 零漂移
python3 tools/build_dist.py --check

# 3. 运行纯标准库测试套件（兼容 Python 3.9+）
python3 -m unittest discover -s tests -v

# 4. 代码检查（可选）
ruff check --select E,F,W,B --ignore E402,E501 core providers orchestrator tools tests cli_pair_pkg install.py
```

预览将构建产物镜像同步到本地独立仓（默认 dry-run；确认后再传 `--apply`）：

```bash
python3 tools/sync_public_repos.py --bundle codex-pair --dest /path/to/codex-pair
```

## 开源协议

本项目基于 [Apache License, Version 2.0](./LICENSE) 开源，归属说明见 [NOTICE](./NOTICE)。
