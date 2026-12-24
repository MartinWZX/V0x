# V0x

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB.svg)](pyproject.toml)
[![Skill-First](https://img.shields.io/badge/架构-Skill--First%20%2B%20原子工具箱-10B981.svg)](API_DOCS.md)
[![Zero LLM SDK](https://img.shields.io/badge/LLM%20SDK-零依赖-6366F1.svg)](pyproject.toml)

[English](README.md) | **简体中文**

*Skill-First 确定性原子工具箱：纯代码剥离、1-hop 接口契约切片、双模式测试沙箱、Schema 键级 Diff、AST 冻结锁与隐私防火墙。*

V0x v0.2.0 采用纯粹的 **Skill + 原子 CLI** 双层架构（**零 LLM SDK、零 MCP Server**）：将**思考、编排与子智能体冷启动调度**完全交给宿主 AI 智能体（原生复用认证、代理与子智能体能力），将**物理隔离、AST 校验、沙箱执行与隐私门禁**收敛为 7 个确定性原子 CLI 命令（内置 8 语言 Tree-sitter 引擎：Python / TypeScript / JavaScript / Go / Rust / Java / C / C++）。

> 想要查看**最完整的项目文件清单与全流程实战手册**？请阅读 [完整使用说明文档（docs/USER_GUIDE.md）](docs/USER_GUIDE.md)。

---

## 全景与双层架构

![V0x v0.2.0 Skill-First + 确定性原子 CLI 全景架构](docs/assets/V0x-Arch-Zh.svg)

- **上层：渐进式 Agent Skill（`v0x/skill/`）**
  - 原生支持 **Antigravity**、**Claude Code**、**Cursor**、**Codex** 全量技能包（`SKILL.md` + `references/*.md`），只需输入 **`/v0x`**（或 `/v0x <需求/改造提示词>`，Codex 中为 **`$v0x`**），无需手工记忆任何参数或阈值标志——调用后全流程完全交给 AI 自动驱动。
- **下层：7 个确定性原子 CLI 命令（默认支持 `--json`，失败严格返回退出码 `1`）**
  1. `v0x strip` — 双入口自动探测（`--detect-only`）、8 语言 Tree-sitter 纯代码剥离（含 Rust 内联 `#[cfg(test)]` 剥离）、独立 `pure-baseline` worktree 原地净化与提交（`--worktree`、`--sync-worktree`、`--commit-message`）、伪实现阻断（`--fail-on-stubs`）、存量测试归档与 Hook 1 语法校验。
  2. `v0x slice` — 模块级纯代码 + 1-hop 接口契约切片；`--since` 精准追踪新增/修改/删除模块并自动执行“小仓库全量 / 大仓库差异+1-hop 混合”分流。
  3. `v0x sandbox` — 外部临时目录双模式沙箱（`isolated` | `live-e2e`），内置 `--strict-tests` 防假测门禁（阻断 0 用例、skip/xfail、空打印与未引用目标符号）及 `--cleanup`。
  4. `v0x prd schema | validate | merge | diff | mindmap` — 统一 PRD Schema（`1.0`）、大仓库增量模块拼接与删减同步（`merge`）、键级双重 Diff + Agent 4 `--judgments` 语义等价裁决回写 + 伪实现拦截 + 只读 HTML 报告及全链路追溯脑图（`--vn`、`--diff-report`）。
  5. `v0x freeze check-modules | lock | verify` — Hook 3 冻结模块防篡改门禁（`--verify-only`）与两轮冻结追踪、阶段三 `lock --sync-to .` 三集合同步与 Hook 4 规范 AST 零逻辑改动校验。
  6. `v0x privacy` — Hook 5 凭证、PII 与本机绝对路径扫描（`tests/` 合成夹具默认降级为 `warning`，`--strict-all` 可切换全阻塞；存在 `error` 必返退出码 `1`）。
  7. `v0x setup` — 一键安装/卸载全宿主 `/v0x`（`$v0x`）Skill 包及可选 `--install-cli` 引导安装。

---

## 一、下载与安装

### 前置依赖

- Python `>= 3.11`（支持 3.11 / 3.12 / 3.13）
- Git（推荐 `>= 2.30`，用于 `pure-baseline` linked worktree）
- `uv`（推荐：`curl -LsSf https://astral.sh/uv/install.sh | sh`）或 `pipx` / `npx`
- 至少一个宿主 AI 智能体（Antigravity / Claude Code / Cursor / OpenAI Codex 等）

### 方式 1：`npx skills` 生态一键安装（推荐，无需 `git clone`）

本仓库内置标准 [skills.sh.json](skills.sh.json)，支持通过主流 `skills` CLI 直接拉取并自动部署至当前机器的 AI 智能体：

```bash
# 全局安装到所有已检测智能体（Claude Code / Cursor / Codex / Antigravity 等）
npx skills add MartinWZX/V0x -g

# 或指定特定宿主（如 -a cursor、-a claude-code、-a codex）或仅安装到当前项目（去掉 -g）
npx skills add MartinWZX/V0x
```

> 首次在对话中执行 `/v0x` 时，`SKILL.md` 内置自动引导逻辑：若本机尚未安装 `v0x` CLI，会自动通过 `uv tool install`（或 `uvx`）完成安装。

### 方式 2：`uvx` 零克隆一步到位（同时安装 `v0x` CLI + 全宿主 `/v0x` 技能）

```bash
uvx --from git+https://github.com/MartinWZX/V0x.git v0x setup --install-cli
```

### 方式 3：`curl | bash` 一键安装脚本

```bash
curl -fsSL https://raw.githubusercontent.com/MartinWZX/V0x/main/install.sh | bash
```

> 支持通过环境变量指定目标宿主或源地址，例如：`V0X_TARGET=claude curl -fsSL https://raw.githubusercontent.com/MartinWZX/V0x/main/install.sh | bash`。

### 方式 4：本地 Git 克隆源码安装（适合二次开发）

```bash
git clone https://github.com/MartinWZX/V0x.git && cd V0x
uv tool install --editable . --force
v0x setup --global --target all --json
```

### 安装验收

```bash
v0x --version
v0x --help
python -m v0x --version
```

<details>
<summary>单宿主安装 / 项目级团队共享 / 升级与无痕卸载</summary>

```bash
# 仅全局安装到单个智能体（antigravity | claude | cursor | codex | all）
v0x setup --global --target claude --json

# 项目级安装（写入目标仓库，便于随 Git 团队共享）
v0x setup --project --project-root <PROJECT_DIR> --target all --json

# 升级到远程最新 main（CLI + 全局 Skill）
uvx --from git+https://github.com/MartinWZX/V0x.git v0x setup --install-cli

# 无痕卸载 Skill（保留宿主其余配置）与 CLI
v0x setup --global --uninstall --target all --json
uv tool uninstall v0x
```
</details>

---

## 二、全流程使用指南（从启动到交付）

V0x 同时支持 **显式技能指令调用（`/v0x` 或 `$v0x`，推荐）** 与 **自然语言隐式触发（Progressive Disclosure）**。

### 第 1 步：进入目标项目并触发 `/v0x`（3 大场景零参数启动）

在目标项目目录启动 AI 智能体后直接输入 **`/v0x`**（Codex 中为 **`$v0x`**），**无需事先指定阈值或模式标志**：

```text
# 场景 1（空文件夹 0→1 新建，Entry A: greenfield）：直接附带需求提示词
/v0x 构建一个支持 Markdown 导出的命令行任务管理器

# 场景 2（已有项目纯接管/梳理，Entry B: brownfield 裸调用）
/v0x

# 场景 3（已有项目叠加新需求/重构，Entry B: 先逆向基线 PRD，再融合新需求）
/v0x 为当前服务新增 JWT 鉴权中间件并移除遗留的 BasicAuth 逻辑

# 可选轻量模式（仅做只读体检，不进入完整收敛）
/v0x audit
```

### 第 2 步：自动探测、Phase 0 基线与 Stage 1 `PRD V0x` 蓝图确认

- **Stage 0（自动探测）**：AI 自动运行 `v0x strip --project-root . --detect-only --json` 识别空目录或存量代码库。
- **Phase 0（仅存量项目）**：剥离纯代码并初始化隔离 `.v0x/worktrees/cli/pure-baseline`，归档存量测试到 `.v0x/tests-sandbox/legacy`，并在 `live-e2e` 沙箱跑通真环境基线检查。
- **Stage 1（逆向/融合 + CLI Grill-me）**：
  - 存量项目先由全新盲测 **Agent 3** 客观逆向推导 `.v0x/prd_baseline.json`（禁止传入新提示词、注释与文档）；若附带改造提示词，再将基线 PRD 与提示词融合识别增量与冲突。
  - 进入交互式 **CLI Grill-me**（每题给出选项 + 1 条推荐建议），将**对齐度阈值 $\theta$**（默认推荐 `95%–98%`）与正/负向边界一并确认。
  - 校验 `.v0x/prd_v0.json` 后渲染只读 HTML 蓝图 **`.v0x/v0_prd_mindmap.html`**，经你确认后进入编码阶段。

### 第 3 步：Stage 2 纯代码工作树收敛闭环（`V1 → V2 → ... → VN`）

每一轮均在独立 `.v0x/worktrees/cli/pure-baseline` 内完成：
1. **原地净化提交**：`v0x strip --sync-worktree --prune-dead --detect-stubs --fail-on-stubs --commit-message ...`（阻断占位/伪实现）。
2. **Hook 3 冻结检查 + 三窗口五层测试**：以 `--strict-tests` 在外部临时沙箱运行 `L1/L2`、`L3/L4`（`isolated`）与 `L5` 纯黑盒 E2E（`live-e2e`），测试脚本持久化在 `.v0x/tests-sandbox/five_tier/`；连续 2 轮未变且通过的模块自动冻结。
3. **盲测逆向 `PRD Vn`**：小仓库全量逆向，大仓库执行 `v0x slice --since HEAD~1 --with-1hop` 仅逆向变更模块再经 `v0x prd merge` 拼接并清理已删模块。
4. **键级 Dual-Diff + 语义裁决 + HTML 报告**：执行 `v0x prd diff`；需要时由全新 **Agent 4** 仅对 `--judge-slice-out` 输出语义等价裁决（不可豁免结构/依赖/Stub 差异），并输出 **`.v0x/dual_diff_r<N>.html`**。
5. **双向修补与退出**：未收敛由全新 **Agent 2** 在 `pure-baseline` 增删修补（冻结模块只读）；满足相邻稳态、`alignment_score >= theta` 且五层测试全过即退出闭环。

### 第 4 步：Stage 3 AST 冻结锁、文档回填与交付

1. `v0x freeze lock --pure-dir .v0x/pure --lock-file .v0x/freeze_lock.json --sync-to . --json` 锁定 AST 哈希并三集合同步回目标仓库（保留人工文档与测试）。
2. 全新 **Agent 6** 补齐文档与注释（入口 B 保护成熟人工文档，仅修正漂移章节）。
3. `v0x freeze verify`（Hook 4）验证零可执行逻辑漂移。
4. 交付五层测试并运行 `v0x sandbox --cleanup`，执行 `v0x privacy --project-root . --json`（Hook 5 必须退出 `0`）。
5. 渲染最终全链路代码追溯脑图 **`.v0x/mindmap.html`**。

### 各智能体落盘路径与调用速查表

| 智能体 | 全局安装路径 | 项目级安装路径 | 显式调用方式 |
| :--- | :--- | :--- | :--- |
| **Antigravity** | `~/.gemini/config/skills/v0x/` | `<PROJECT_DIR>/.agents/skills/v0x/` | 输入 **`/v0x`** 或 **`/v0x <需求/改造提示词>`**（呈现 skill pill 并托管全流程） |
| **Claude Code** | `~/.claude/skills/v0x/` | `<PROJECT_DIR>/.claude/skills/v0x/` | 输入 **`/v0x`** 或 **`/v0x <需求/改造提示词>`**（透传 `$ARGUMENTS`） |
| **Cursor** | `~/.cursor/skills/v0x/` | `<PROJECT_DIR>/.cursor/skills/v0x/` | 在 Agent 对话中输入 **`/v0x`** 或 **`/v0x <需求/改造提示词>`** |
| **OpenAI Codex** | `~/.codex/skills/v0x/` + `~/.codex/AGENTS.md` | `<PROJECT_DIR>/.agents/skills/v0x/` + `AGENTS.md` | 输入 **`$v0x`** 或 **`$v0x <需求/改造提示词>`**（可用 `/skills` 管理） |
| **其他智能体**<br>（Gemini CLI / OpenCode / Windsurf / Cline / Roo Code / Copilot / Aider） | 通过 `npx skills add MartinWZX/V0x -g` 自动识别 | `<PROJECT_DIR>/.agents/skills/v0x/` 或 `AGENTS.md` | 支持 `.agents/skills/` 的宿主用 `/v0x`；其余宿主引用 `SKILL.md` / `AGENTS.md` 并确保 `v0x` 在 `PATH` 中 |

> 不输入斜杠指令时，也可直接用自然语言触发（如 *"请用 V0x 工作流接管这个存量项目，阈值设为 98%"* 或 *"对该仓库做一次纯代码 1-hop 盲审与隐私扫描"*）。

### 核心 `.v0x/` 只读 HTML 可视化产物（用浏览器直接打开）

- `.v0x/v0_prd_mindmap.html` — Stage 1 `PRD V0x` 蓝图确认
- `.v0x/dual_diff_r<N>.html` — Stage 2 每轮键级双重比对（相邻 Diff + 基线 Diff + 冻结模块）
- `.v0x/mindmap.html` — Stage 3 全链路代码追溯脑图（`PRD V0x` ↔ `PRD VN` → 子模块 → 模块 → 类/类型 → 函数/方法 → 字段/全局/局部变量）

---

## 三、CLI 原子命令速查

```bash
# 0. 自动探测入口 A（greenfield）或入口 B（brownfield）
v0x strip --project-root . --detect-only --json

# 1. Phase 0 / 入口 B：纯代码剥离、初始化 pure-baseline worktree 并归档存量测试
v0x strip --project-root . --worktree --archive-tests-dir .v0x/tests-sandbox/legacy \
  --commit-message "chore(v0x): pure-baseline r0" --json

# 2. 在纯净依赖 venv + 宿主代理/CLI 环境下运行测试（阶段二加 --strict-tests 防假测）
v0x sandbox --project-root . --pure-dir .v0x/pure \
  --overlay-dir .v0x/tests-sandbox/legacy --profile live-e2e \
  --command "python -m pytest -q" --json

# 3. 提取带 1-hop 上下游接口契约的模块切片（支持 --since HEAD~1 追踪增删改）
v0x slice --pure-dir .v0x/pure --modules app.py --with-1hop --json

# 4. PRD 校验 / 合并 / 键级 Diff / 脑图渲染
v0x prd validate .v0x/prd_v0.json --json
v0x prd diff --v0 .v0x/prd_v0.json --curr .v0x/prd_v1.json --pure-dir .v0x/pure --html-out .v0x/dual_diff_r1.html --json

# 5. 冻结检查 / 锁定同步 / Hook 4 零逻辑漂移验证
v0x freeze check-modules --pure-dir .v0x/pure --state-file .v0x/freeze_state.json --verify-only --json
v0x freeze lock --pure-dir .v0x/pure --lock-file .v0x/freeze_lock.json --sync-to . --json
v0x freeze verify --target-dir . --lock-file .v0x/freeze_lock.json --json

# 6. 隐私与绝对路径门禁（存在 error 时退出码为 1）
v0x privacy --project-root . --json
```

---

## 四、项目文件结构总览

```text
V0x/
├── pyproject.toml / uv.lock      # 包配置（v0.2.0）、依赖清单、CLI 入口与工具配置
├── install.sh / skills.sh.json   # 一键安装脚本与 npx skills 生态清单
├── README.md / README.zh-CN.md   # 中英文项目说明与快速上手
├── API_DOCS.md / CHANGELOG.md    # CLI 参考手册与变更日志
├── LICENSE                       # MIT 协议
├── .github/workflows/            # ci.yml（3.11-3.13 矩阵+隐私+构建冒烟）与 release.yml
├── docs/
│   ├── USER_GUIDE.md             # 完整文件清单与下载/安装/全流程实战指南
│   ├── ARCHITECTURE.md           # 双层架构设计说明
│   ├── DEPLOYMENT.md             # 部署与运维指南
│   └── assets/                   # V0x-Arch-Zh.svg / V0x-Arch-En.svg
├── tests/                        # 9 个自动化测试文件（适配器/AST/CLI/沙箱/隐私/Skill/渲染）
└── v0x/
    ├── __init__.py / __main__.py / cli.py / py.typed
    ├── core/schemas.py           # 统一 PRD / Diff / Freeze / Privacy Schema 模型
    ├── adapters/                 # 8 语言 Tree-sitter 适配器与 .v0x-adapters.yaml 注册表
    ├── infra/                    # code_stripper / ast_indexer / worktree_manager / hooks / privacy_scanner
    ├── engines/                  # test_runner / diff_engine / visualizer
    ├── integrations/             # skill_installer.py 与 manifests/AGENTS.md
    ├── skill/                    # SKILL.md 与 references/（5 份阶段与隔离手册）
    └── templates/                # dual_diff_report.html / interactive_mindmap.html
```

> 旧版 v0.1.0（巨石状态机、自研驱动层、MCP Server、实时 SSE 仪表盘）已归档至本地 Git 标签 `v0.1.0-legacy`。

## 相关文档

- [完整下载、安装与全流程使用指南（docs/USER_GUIDE.md）](docs/USER_GUIDE.md)
- [API 与 CLI 参考手册](API_DOCS.md)
- [系统架构说明](docs/ARCHITECTURE.md)
- [部署与运维指南](docs/DEPLOYMENT.md)
- [变更日志（CHANGELOG）](CHANGELOG.md)
- [开源协议（MIT License）](LICENSE)
