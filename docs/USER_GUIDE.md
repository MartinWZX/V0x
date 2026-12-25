# V0x 完整使用说明文档（下载 · 安装 · 多智能体配置 · 全流程实战）

> 适用版本：**V0x v0.2.0**（Skill-First + 7 个确定性原子 CLI 双层架构）  
> 仓库地址：`https://github.com/MartinWZX/V0x`  
> 相关文档：[简体中文 README](../README.zh-CN.md) · [English README](../README.md) · [API 与 CLI 手册](../API_DOCS.md) · [架构说明](ARCHITECTURE.md) · [部署与运维指南](DEPLOYMENT.md)

---

## 目录

1. [项目简介与核心架构](#1-项目简介与核心架构)
2. [项目所有文件整理与目录全景](#2-项目所有文件整理与目录全景)
3. [环境准备（前置依赖）](#3-环境准备前置依赖)
4. [下载与安装全方式（含校验、升级与卸载）](#4-下载与安装全方式含校验升级与卸载)
5. [各 AI 智能体落盘路径与调用速查](#5-各-ai-智能体落盘路径与调用速查)
6. [端到端全流程实战使用指南（Stage 0 → Stage 3）](#6-端到端全流程实战使用指南stage-0--stage-3)
7. [7 个原子 CLI 命令速查与手动示例](#7-7-个原子-cli-命令速查与手动示例)
8. [`.v0x/` 运行产物与可视化 HTML 审阅说明](#8-v0x-运行产物与可视化-html-审阅说明)
9. [自定义语言扩展与常见问题排查（FAQ）](#9-自定义语言扩展与常见问题排查faq)

---

## 1. 项目简介与核心架构

**V0x** 是一套面向 AI 编程的 **Skill-First 确定性工程工作流工具箱**，采用彻底解耦的双层架构（**零 LLM SDK、零 MCP Server**）：

- **上层（`v0x/skill/`）**：渐进式披露 Agent Skill（`SKILL.md` + `references/*.md`），将**思考、需求澄清（Grill-me）、编排与冷启动子智能体调度**完全交给宿主 AI 智能体（原生复用认证、代理与子智能体能力）。
- **下层（`v0x` CLI）**：7 个确定性原子命令（`strip`、`slice`、`sandbox`、`prd`、`freeze`、`privacy`、`setup`），默认支持 `--json` 输出并在失败时严格返回非零退出码（`1`），负责**物理隔离、Tree-sitter AST 解析、双模式测试沙箱、Schema 键级 Diff、AST 冻结锁与隐私防火墙**。

![V0x v0.2.0 Skill-First + 确定性原子 CLI 全景架构](assets/V0x-Arch-Zh.svg)

### 原生支持的 8 种编程语言

内置 Tree-sitter 解析器，开箱支持以下 8 种语言（并支持通过仓库根目录 `.v0x-adapters.yaml` 自定义扩展名映射与测试命令）：

| 语言 | 对应适配器模块 | 备注 |
| :--- | :--- | :--- |
| Python | `v0x/adapters/languages/python.py` | 完整 AST/CST 剥离与索引 |
| TypeScript | `v0x/adapters/languages/typescript.py` | 与 JavaScript 共用适配器模块 |
| JavaScript | `v0x/adapters/languages/typescript.py` | 与 TypeScript 共用适配器模块 |
| Go | `v0x/adapters/languages/go.py` | 完整 AST/CST 剥离与索引 |
| Rust | `v0x/adapters/languages/rust.py` | 支持剥离内联 `#[cfg(test)]` / `#[test]` 块 |
| Java | `v0x/adapters/languages/java.py` | 完整 AST/CST 剥离与索引 |
| C | `v0x/adapters/languages/c_cpp.py` | 支持头文件 C/C++ 自动判别（`is_cpp_header`） |
| C++ | `v0x/adapters/languages/c_cpp.py` | 与 C 共用适配器模块 |

---

## 2. 项目所有文件整理与目录全景

以下为仓库全部有效文件与职责整理（排除 `.git/`、`.pytest_cache/`、`.ruff_cache/`、`__pycache__/` 等本地缓存目录）：

### 2.1 根目录文件

| 文件 | 职责说明 |
| :--- | :--- |
| [pyproject.toml](../pyproject.toml) | Python 包元数据（`v0x 0.2.0`）、依赖清单、CLI 入口（`v0x = "v0x.cli:main"`）、Hatchling 构建配置、Ruff 与 Pytest 配置 |
| `uv.lock` | `uv` 锁定依赖版本文件，保证可复现构建与 CI 一致性 |
| [install.sh](../install.sh) | `curl \| bash` 一键安装脚本（支持 `V0X_GIT_URL` 与 `V0X_TARGET` 环境变量，自动检测 `uv`/`pipx`） |
| [skills.sh.json](../skills.sh.json) | 通用 `npx skills` 生态清单，声明 `./v0x` 与 `./v0x/skill` 技能路径 |
| [README.md](../README.md) | 英文项目主页（含下载、安装、全流程使用与文件结构总览） |
| [README.zh-CN.md](../README.zh-CN.md) | 简体中文项目主页（含下载、安装、全流程使用与文件结构总览） |
| [API_DOCS.md](../API_DOCS.md) | 7 个原子 CLI 命令与参数完整参考手册 |
| [CHANGELOG.md](../CHANGELOG.md) | 语义化版本变更日志（旧版 v0.1.0 已归档至 Git 标签 `v0.1.0-legacy`） |
| [LICENSE](../LICENSE) | MIT 开源协议 |
| `.gitignore` | Git 忽略规则（缓存、构建产物、临时目录等） |

### 2.2 核心源码包 `v0x/`

| 层级 / 路径 | 文件 | 职责说明 |
| :--- | :--- | :--- |
| **包入口** | `v0x/__init__.py` | 暴露 `__version__`（优先读取包元数据，回退解析 `pyproject.toml`） |
| | `v0x/__main__.py` | 支持 `python -m v0x` 模块化启动 |
| | `v0x/cli.py` | Typer CLI 主入口，实现 `strip`、`slice`、`sandbox`、`prd`、`freeze`、`privacy`、`setup` 7 个顶级命令 |
| | `v0x/py.typed` | PEP 561 类型标记文件 |
| **Schema 核心** | `v0x/core/__init__.py` | 核心模块导出 |
| | `v0x/core/schemas.py` | 统一 PRD Schema（`PRDSpec` v1.0）、`DualDiffReport`、`SemanticJudgmentBatch`、`FreezeLockRecord`、`ModuleFreezeRecord`、`MindmapNodeMeta`、`PrivacyScanReport` 等 Pydantic 模型 |
| **8 语言适配层** | `v0x/adapters/__init__.py` | 适配层包导出 |
| | `v0x/adapters/base.py` | `LanguageAdapter` 抽象基类与公共接口定义 |
| | `v0x/adapters/treesitter_adapter.py` | Tree-sitter 通用解析、注释/文档剥离与节点遍历封装 |
| | `v0x/adapters/registry.py` | 8 语言适配器注册表及 `.v0x-adapters.yaml` 自定义配置加载 |
| | `v0x/adapters/languages/__init__.py` | 语言实现包导出 |
| | `v0x/adapters/languages/python.py` | Python 适配器 |
| | `v0x/adapters/languages/typescript.py` | TypeScript / JavaScript 适配器 |
| | `v0x/adapters/languages/go.py` | Go 适配器 |
| | `v0x/adapters/languages/rust.py` | Rust 适配器（含内联 `#[cfg(test)]` / `#[test]` 剥离） |
| | `v0x/adapters/languages/java.py` | Java 适配器 |
| | `v0x/adapters/languages/c_cpp.py` | C / C++ 适配器（含 `.h` 头文件自动区分） |
| **确定性基础设施** | `v0x/infra/__init__.py` | 基础设施包导出 |
| | `v0x/infra/code_stripper.py` | 双入口自动探测、纯代码剥离、运行时契约白名单保留、伪实现（Stub）与死代码检测、存量测试归档 |
| | `v0x/infra/ast_indexer.py` | 仓库 AST/CST 双树哈希索引、Tarjan SCC、1-hop 上下游接口契约切片、`--since` Git 变更集追踪 |
| | `v0x/infra/worktree_manager.py` | 独立 `pure-baseline` Git worktree 创建、净化同步、快照提交、`.git/info/exclude` 维护与阶段三三集合回写 |
| | `v0x/infra/hooks.py` | 确定性物理门禁：Hook 1（剥离后语法校验）、Hook 3（冻结模块防篡改）、Hook 4（AST 零逻辑漂移校验） |
| | `v0x/infra/privacy_scanner.py` | Hook 5 隐私、凭证、PII、本机绝对路径与不安全符号链接扫描器（支持 `error`/`warning` 分级） |
| **引擎层** | `v0x/engines/__init__.py` | 引擎层包导出 |
| | `v0x/engines/test_runner.py` | 外部临时目录双模式沙箱执行器（`isolated` \| `live-e2e`）、回执防假测校验与临时目录清理 |
| | `v0x/engines/diff_engine.py` | Schema 键级 Dual-Diff 计算、结构/Stub Diff 合成、Agent 4 `--judgments` 语义等价裁决回写与 `merge_prd_specs` |
| | `v0x/engines/visualizer.py` | XSS 安全的只读 HTML 渲染引擎（`PRD V0x` 蓝图、Dual-Diff 报告、全链路追溯脑图） |
| **宿主集成层** | `v0x/integrations/__init__.py` | 集成层包导出 |
| | `v0x/integrations/skill_installer.py` | 面向 Antigravity、Claude Code、Cursor、Codex 的无损 Skill 包安装/卸载与 `--install-cli` 引导安装 |
| | `v0x/integrations/manifests/AGENTS.md` | 写入 Codex `AGENTS.md` 标记区块（`<!-- V0X:BEGIN/END -->`）的指令清单 |
| **渐进式 Skill 包** | `v0x/skill/SKILL.md` | Skill 主入口文档（含 `/v0x` / `$v0x` 接管规则、CLI 自动引导与双入口自动路由） |
| | `v0x/skill/references/phase0_runtime_check.md` | Phase 0 真环境运行基线与 `pure-baseline` worktree 初始化手册 |
| | `v0x/skill/references/stage1_v0_clarify.md` | Stage 1 双入口逆向/提示词融合、集成 Grill-me 澄清与 `PRD V0x` 锁定手册 |
| | `v0x/skill/references/stage2_converge_loop.md` | Stage 2 原地净化、Hook 3、三窗口五层测试、盲测逆向、Dual-Diff 与收敛闭环手册 |
| | `v0x/skill/references/stage3_freeze_hydrate.md` | Stage 3 冻结锁与三集合同步、文档回填、Hook 4/5 门禁与追溯脑图交付手册 |
| | `v0x/skill/references/subagent_contracts.md` | Agent 1–6 六角色隔离矩阵、允许输入白名单与严格盲区定义 |
| **HTML 模板** | `v0x/templates/dual_diff_report.html` | 只读键级 Dual-Diff 报告 Jinja2 模板 |
| | `v0x/templates/interactive_mindmap.html` | 只读交互式 PRD 蓝图与全链路代码追溯脑图 Jinja2 模板 |

### 2.3 文档与架构图 `docs/`

| 文件 | 职责说明 |
| :--- | :--- |
| `docs/USER_GUIDE.md` | 本文档：项目文件总览及从下载、安装到使用的完整中文全流程说明 |
| [docs/ARCHITECTURE.md](ARCHITECTURE.md) | 系统双层架构与关键设计亮点说明 |
| [docs/DEPLOYMENT.md](DEPLOYMENT.md) | 部署、多宿主 Skill 安装与 7 命令运维操作指南 |
| [docs/assets/V0x-Arch-Zh.svg](assets/V0x-Arch-Zh.svg) | 中文全景架构 SVG 图 |
| `docs/assets/V0x-Arch-En.svg` | 英文全景架构 SVG 图 |

### 2.4 自动化测试套件 `tests/`（9 个测试文件）

| 测试文件 | 覆盖范围 |
| :--- | :--- |
| `tests/test_adapters_8lang.py` | 8 语言 Tree-sitter 适配器、注释/文档剥离与 Rust 内联测试剥离 |
| `tests/test_ast_indexer_and_hooks.py` | AST/CST 哈希索引、1-hop 切片、Git 变更集追踪及 Hook 3/4 校验 |
| `tests/test_cli_atomic_toolkit.py` | 7 个原子 CLI 命令端到端行为、退出码与 `--json` 契约 |
| `tests/test_diff_and_sandbox.py` | 键级 Dual-Diff、`prd merge`、Agent 4 裁决守卫与双模式沙箱防假测 |
| `tests/test_privacy_scanner.py` | Hook 5 隐私/凭证/路径扫描、`error`/`warning` 分级与 `--strict-all` |
| `tests/test_schemas.py` | `PRDSpec`、JSON Schema 导出、冻结记录与报告模型校验 |
| `tests/test_skill_installer.py` | Antigravity / Claude Code / Cursor / Codex 全局与项目级安装/无痕卸载 |
| `tests/test_stripper_worktree_hook1.py` | 双入口探测、纯代码剥离、存量测试归档、worktree 生命周期与 Hook 1 |
| `tests/test_visualizer.py` | 只读 Dual-Diff HTML、PRD 蓝图与全链路代码追溯脑图渲染安全与内容校验 |

### 2.5 CI/CD 工作流 `.github/workflows/`

| 文件 | 职责说明 |
| :--- | :--- |
| `.github/workflows/ci.yml` | Push/PR 到 `main` 时在 Python `3.11 / 3.12 / 3.13` 矩阵执行 `ruff`、`pytest -W error`、`v0x privacy --json`，并构建 wheel 做隔离冒烟测试 |
| `.github/workflows/release.yml` | 推送 `v*` 标签时执行完整校验、构建、发布 GitHub Release，并在 `PYPI_PUBLISH == 'true'` 时发布 PyPI |

---

## 3. 环境准备（前置依赖）

在下载和安装 V0x 前，请确认本机满足以下条件：

| 依赖 | 最低 / 推荐版本 | 说明与安装方式 |
| :--- | :--- | :--- |
| **Python** | `>= 3.11`（支持 3.11 / 3.12 / 3.13） | CLI 运行与依赖环境 |
| **Git** | 推荐 `>= 2.30` | 用于隔离的 `pure-baseline` linked worktree 与 `--since` diff |
| **`uv`**（推荐） | 最新版 | 隔离安装 CLI 与依赖同步：`curl -LsSf https://astral.sh/uv/install.sh \| sh` |
| **`pipx` / `npx`**（可选） | 最新版 | 若不使用 `uv`，可使用 `pipx` 安装 CLI 或 `npx` 通过 `skills` CLI 安装技能包 |
| **宿主 AI 智能体** | 任一 | 推荐 **Antigravity**、**Claude Code**、**Cursor** 或 **OpenAI Codex**（亦支持其他兼容 `.agents/skills/` 或 `AGENTS.md` 的智能体） |

---

## 4. 下载与安装全方式（含校验、升级与卸载）

V0x 提供 **4 种安装方式**，前 3 种**无需手动 `git clone`**。

### 方式 1：`npx skills` 通用 Skill 管理器（推荐）

仓库内置标准 [skills.sh.json](../skills.sh.json)，可直接被主流 `skills` CLI 识别并安装到已检测的 AI 智能体：

```bash
# 全局安装到所有已检测智能体（Claude Code / Cursor / Codex / Antigravity 等）
npx skills add MartinWZX/V0x -g

# 仅安装到当前项目（去掉 -g，便于随仓库团队共享）
npx skills add MartinWZX/V0x

# 可选：指定单个宿主，例如 -a cursor、-a claude-code、-a codex
npx skills add MartinWZX/V0x -g -a claude-code
```

> **提示**：首次在对话中执行 `/v0x` 时，`SKILL.md` 内置自动引导检查——若本机 `PATH` 中尚未安装 `v0x` CLI，智能体会自动执行 `uv tool install --force git+https://github.com/MartinWZX/V0x.git`（或通过 `uvx` 临时调用）。

### 方式 2：`uvx` 零克隆一步到位（推荐，同时安装 CLI + 全宿主 Skill）

```bash
uvx --from git+https://github.com/MartinWZX/V0x.git v0x setup --install-cli
```

该命令会自动通过 `uv tool install --force`（若无 `uv` 则回退 `pipx`）安装全局持久化 `v0x` 二进制，并将完整 `/v0x`（`$v0x`）Skill 包安装到 Antigravity、Claude Code、Cursor 和 Codex 的全局配置目录。

### 方式 3：`curl | bash` 一键安装脚本

```bash
curl -fsSL https://raw.githubusercontent.com/MartinWZX/V0x/main/install.sh | bash
```

可通过环境变量自定义目标宿主或安装源：

```bash
# 例如仅注册到 Claude Code 全局目录
V0X_TARGET=claude curl -fsSL https://raw.githubusercontent.com/MartinWZX/V0x/main/install.sh | bash

# 或指定自定义仓库地址
V0X_GIT_URL=git+https://github.com/MartinWZX/V0x.git V0X_TARGET=all \
  curl -fsSL https://raw.githubusercontent.com/MartinWZX/V0x/main/install.sh | bash
```

### 方式 4：本地 Git 克隆源码安装（适合二开与贡献）

```bash
# 1. 下载仓库
git clone https://github.com/MartinWZX/V0x.git
cd V0x

# 2. 全局可编辑安装 CLI + 注册全宿主 Skill
uv tool install --editable . --force
v0x setup --global --target all --json

# 3. （可选）本地开发依赖同步与自检
uv sync
uv run ruff check v0x tests
uv run pytest -W error -v
uv run v0x privacy --project-root . --json
```

### 进阶：指定单宿主或项目级安装

```bash
# 仅全局安装到指定宿主（可选值：antigravity | claude | cursor | codex | all）
v0x setup --global --target cursor --json

# 项目级安装（写入目标项目目录，可随 Git 提交供团队共享）
v0x setup --project --project-root <PROJECT_DIR> --target all --json
```

### 安装验收

```bash
v0x --version
v0x --help
python -m v0x --version
```

预期输出中 `v0x --version` 显示 `v0x 0.2.0`，`v0x --help` 列出 7 个子命令：`strip`、`slice`、`sandbox`、`prd`、`freeze`、`privacy`、`setup`。

### 升级与无痕卸载

```bash
# 升级到远程最新 main（CLI + 全局 Skill 一并更新）
uvx --from git+https://github.com/MartinWZX/V0x.git v0x setup --install-cli

# 无痕卸载全局 Skill 注册（不破坏宿主其余配置与规则）
v0x setup --global --uninstall --target all --json

# 无痕卸载项目级 Skill 注册
v0x setup --project --project-root <PROJECT_DIR> --uninstall --target all --json

# 卸载全局 CLI 二进制
uv tool uninstall v0x
```

---

## 5. 各 AI 智能体落盘路径与调用速查

V0x 同时支持 **显式指令调用（`/v0x` / `$v0x`，推荐）** 与 **自然语言隐式触发（Progressive Disclosure）**。

| 智能体 | 全局安装路径 | 项目级安装路径 | 显式调用方式 |
| :--- | :--- | :--- | :--- |
| **Antigravity** | `~/.gemini/config/skills/v0x/` | `<PROJECT_DIR>/.agents/skills/v0x/` | 输入 **`/v0x`** 或 **`/v0x <需求/改造提示词>`**（呈现 skill pill 并托管全流程） |
| **Claude Code** | `~/.claude/skills/v0x/` | `<PROJECT_DIR>/.claude/skills/v0x/` | 输入 **`/v0x`** 或 **`/v0x <需求/改造提示词>`**（透传 `$ARGUMENTS` 自动路由） |
| **Cursor** | `~/.cursor/skills/v0x/` | `<PROJECT_DIR>/.cursor/skills/v0x/` | 在 Agent 对话中输入 **`/v0x`** 或 **`/v0x <需求/改造提示词>`**（原生 Skill 菜单触发） |
| **OpenAI Codex** | `~/.codex/skills/v0x/` + `~/.codex/AGENTS.md` | `<PROJECT_DIR>/.agents/skills/v0x/` + `AGENTS.md` | 输入 **`$v0x`** 或 **`$v0x <需求/改造提示词>`**（可用 `/skills` 查看已加载技能） |
| **其他智能体**<br>（Gemini CLI / OpenCode / Windsurf / Cline / Roo Code / Copilot / Aider） | 通过 `npx skills add MartinWZX/V0x -g` 自动识别 | `<PROJECT_DIR>/.agents/skills/v0x/` 或 `AGENTS.md` | 支持 `.agents/skills/` 的宿主使用 `/v0x`；其余宿主引用 `SKILL.md` / `AGENTS.md` 并确保 `v0x` 在 `PATH` 中 |

> **自然语言隐式触发示例**：不输入 `/v0x` 时，也可以直接说 *"用 V0x 工作流接管这个仓库，对齐阈值设为 98%"* 或 *"做一次纯代码 1-hop 盲审并执行隐私扫描"*，宿主会根据 `SKILL.md` 的 `description` 自动按需加载。

---

## 6. 端到端全流程实战使用指南（Stage 0 → Stage 3）

### 6.1 三大典型入口场景（零参数心智负担）

进入你的目标项目目录并打开 AI 编程智能体对话后，直接输入 `/v0x`（Codex 中为 `$v0x`），**无需记忆 `--theta` 或模式参数**：

```text
# 场景 1：空文件夹 0→1 新建（Entry A: greenfield）
/v0x 构建一个支持 Markdown 导出的命令行任务管理器
# （若目录下已有需求草案如 PRD.md，也可直接输入裸 /v0x）

# 场景 2：已有存量项目纯接管 / 重构梳理（Entry B: brownfield 裸调用）
/v0x

# 场景 3：已有存量项目叠加新需求 / 改造（Entry B: 先客观逆向基线，再融合新提示词）
/v0x 为当前服务新增 JWT 鉴权中间件并移除遗留的 BasicAuth 逻辑

# 附加轻量模式：仅做只读体检、不进入完整收敛闭环
/v0x audit
```

### 6.2 全流程四阶段生命周期详解

1. **Stage 0 — CLI 自动引导与入口探测**
   - 检查 `v0x` 是否在 `PATH`（缺失则自动引导安装）。
   - 执行 `v0x strip --project-root . --detect-only --json`，根据 `source_files_count` 与 `doc_files` 自动判断 **入口 A（空文件夹）** 还是 **入口 B（存量项目）**。

2. **Phase 0（仅入口 B 必做）— 真环境运行基线与 worktree 初始化**
   - 执行 `v0x strip --project-root . --output-dir .v0x/pure --worktree --archive-tests-dir .v0x/tests-sandbox/legacy --commit-message "chore(v0x): pure-baseline r0" --json`。
   - 自动初始化 Git（如尚非 Git 仓库）、创建隔离 `.v0x/worktrees/cli/pure-baseline`、记录 `.v0x/initial_pure_files.json`，并归档遗留测试到 `.v0x/tests-sandbox/legacy`。
   - 在 `live-e2e` 沙箱中跑通存量测试和真实外部依赖探测（缺失依赖/API 异常会立刻暴露，先修复基线再进入逆向）。

3. **Stage 1 — 逆向/融合、交互式 Grill-me 与 `PRD V0x` 蓝图锁定**
   - **入口 A**：基于提示词（或草案文档）进入 **Agent 1 交互式 CLI Grill-me**。
   - **入口 B**：**先**拉起全新盲测 **Agent 3**（严格隔离，禁止注入用户的新改造提示词、注释、文档与测试），客观逆向生成 `.v0x/prd_baseline.json`；若附带了 `<改造提示词>`，**再**将基线 PRD 与新提示词融合，标出新增、变更、删减与冲突点，进入 **CLI Grill-me**。
   - **对齐度阈值 $\theta$ 已融入 Grill-me 选项**（每题给出明确选项 + 1 条推荐建议）：
     - 推荐：`95%–98%`（默认 `98.0%`）
     - 严格：`97%–99%`（默认 `99.0%`）
     - 零差异绝对对齐：`100%`
     - 默认辅助参数：`max_rounds = 6`，`freeze_consecutive_rounds = 2`。
   - 产出并校验 `.v0x/prd_v0.json`（`v0x prd validate`），渲染只读 HTML 蓝图 **`.v0x/v0_prd_mindmap.html`**，经你**明确确认**后进入 Stage 2 编码（入口 A 先用 `--allow-empty` 初始化空 `pure-baseline` worktree）。

4. **Stage 2 — 纯代码基线收敛闭环（`V1 → V2 → ... → VN`）**
   每轮均在独立 `.v0x/worktrees/cli/pure-baseline` 中进行：
   1. **原地净化与快照提交**：`v0x strip --sync-worktree --prune-dead --detect-stubs --fail-on-stubs --commit-message "chore(v0x): pure-baseline round-<N>"`。存在 Stub/占位实现立即退出 `1` 并阻断。
   2. **Hook 3 冻结模块防篡改检查**：`v0x freeze check-modules --verify-only`，已冻结模块被修改/删除立刻阻断。
   3. **三窗口五层测试（`--strict-tests` 防假测）**：测试持久化在 `.v0x/tests-sandbox/five_tier/`（不混入纯代码 worktree）：
      - **Window 5A**：L1 函数级 → L2 类型/类级（`isolated` 沙箱）
      - **Window 5B**：L3 模块级 → L4 跨模块数据流（`isolated` 沙箱）
      - **Window 5C**：L5 全项目纯黑盒 E2E（隐藏全部源码，仅基于 `PRD V0x` 验收契约与外部接口，`live-e2e` 沙箱）
   4. **更新模块冻结追踪**：连续 2 轮代码未变且测试全过的模块自动锁定进 `frozen_module_ids`。
   5. **盲测逆向 `PRD Vn`**：第 1 轮全量切片；第 `N ≥ 2` 轮执行 `v0x slice --since HEAD~1 --with-1hop`，小仓库全量逆向（`full_small_repo`），大仓库仅逆向变更模块并由 `v0x prd merge` 确定性拼接且同步清理已删模块。
   6. **键级 Dual-Diff + 语义等价裁决 + 只读 HTML**：执行 `v0x prd diff`；若 `needs_semantic_judge == true`，拉起全新 **Agent 4** 仅审阅 `--judge-slice-out` 输出语义裁决 JSON（结构缺失/冗余、依赖/调用差异和 Stub 违规永远不可被豁免），并生成 **`.v0x/dual_diff_r<N>.html`**。
   7. **双向修补与退出条件**：未收敛则由全新 **Agent 2** 在 `pure-baseline` 中做加法实现或减法删冗余（冻结模块只读）。同时满足以下 3 项即收敛进入 Stage 3：
      - `adjacent_steady_state == true`（相邻轮零未决键级差异；若第 1 轮对齐度 `< 100%`，必须跑第 2 轮确认稳态）
      - `alignment_score >= theta`
      - 五层测试全部通过且零防假测告警、零 Stub

5. **Stage 3 — AST 冻结锁、文档回填与最终交付**
   1. **锁定并三集合同步**：`v0x freeze lock --pure-dir .v0x/pure --lock-file .v0x/freeze_lock.json --sync-to . --json`，将收敛纯代码回写目标仓库并删除 Stage 2 裁剪掉的旧文件，同时保留人工文档与现有测试。
   2. **工程文档回填（Agent 6）**：入口 A 生成完整 README / API / 架构 / 部署文档与注释；入口 B **保护成熟人工文档**，仅按锁定代码增量修正漂移章节。
   3. **Hook 4 零逻辑漂移验收**：`v0x freeze verify --target-dir . --lock-file .v0x/freeze_lock.json --json`，确认文档回填未篡改任何可执行 AST 或静态资源哈希。
   4. **交付独立五层测试与清理沙箱**：将 `.v0x/tests-sandbox/five_tier/` 交付至仓库测试目录，执行最终回归并运行 `v0x sandbox --cleanup --project-root . --json`。
   5. **Hook 5 隐私门禁**：`v0x privacy --project-root . --json` 必须退出 `0`（零 `error`）。
   6. **渲染全链路代码追溯脑图**：`v0x prd mindmap --v0 ... --vn ... --diff-report ... --source-dir . --html-out .v0x/mindmap.html --json`。

### 6.3 6 角色子智能体隔离矩阵

| 角色 | 所在阶段 | 允许输入白名单 | 严格盲区（禁止泄露） | 主要产出 |
| :--- | :--- | :--- | :--- | :--- |
| **Agent 1: Clarifier** | Stage 1 | 需求提示词/草案（A）或 `prd_baseline.json` + 提示词（B） | 实现细节与测试对话 | `PRD V0x` + 确认阈值 $\theta$ |
| **Agent 2: Builder / Pruner** | V1 构建 & Stage 2 | `pure-baseline` worktree + 字段级差异工单 + 冻结模块列表 | 历史调试对话、过期注释文档 | 更新后的纯代码 |
| **Agent 3: Blind Reverse Analyst** | Entry B & Stage 2 | 仅 `v0x slice --with-1hop` 纯代码 + `v0x prd schema` | **`PRD V0x`、`PRD V(n-1)`**、新改造提示词、注释、文档、测试 | `PRD baseline` / `PRD Vn` / patch |
| **Agent 4: Dual-PRD Judge** | Stage 2（按需） | 仅 `v0x prd diff --judge-slice-out` 切片 | 源码实现与开发对话 | `SemanticJudgmentBatch` JSON |
| **Agent 5: 3-Window Testers** | Stage 2 | 5A 单模块 / 5B 子图+1-hop / 5C 仅 `PRD V0x`+外部契约 | Builder 思路（5C 同时隐藏全部源码） | 五层测试与 `--strict-tests` 回执 |
| **Agent 6: Doc Hydrator** | Stage 3 | 锁定纯代码 + 对齐的 `PRD V0x`/`VN`（B 含现有文档） | 迭代草稿噪音与历史日志 | 通过 Hook 4 验收的完整文档 |

---

## 7. 7 个原子 CLI 命令速查与手动示例

除在智能体中通过 `/v0x` 自动编排外，也可在终端或 CI 中直接调用全部 7 个原子命令（完整参数表见 [API_DOCS.md](../API_DOCS.md)）：

```bash
# 1. 自动探测入口 A (greenfield) vs 入口 B (brownfield)
v0x strip --project-root . --detect-only --json

# 1b. 纯代码剥离 + 初始化 pure-baseline worktree + 归档遗留测试
v0x strip --project-root . --worktree \
  --archive-tests-dir .v0x/tests-sandbox/legacy \
  --commit-message "chore(v0x): pure-baseline r0" --json

# 2. 提取带 1-hop 上下游接口契约的纯代码切片（--since 追踪增删改）
v0x slice --pure-dir .v0x/pure \
  --project-root .v0x/worktrees/cli/pure-baseline \
  --since HEAD~1 --with-1hop --output-file .v0x/slice_r2.json --json

# 3. 外部临时沙箱运行测试（live-e2e 建全新 venv + 透传宿主代理；Stage 2 用 --strict-tests）
v0x sandbox --project-root . --pure-dir .v0x/pure \
  --overlay-dir .v0x/tests-sandbox/legacy --profile live-e2e \
  --command "python -m pytest -q" --json

# 3b. 清理会话对应的临时沙箱目录
v0x sandbox --cleanup --project-root . --json

# 4. PRD Schema 导出、校验、增量合并、键级 Dual-Diff 与 HTML 脑图
v0x prd schema --output .v0x/prd_schema.json --json
v0x prd validate .v0x/prd_v0.json --json
v0x prd merge --base .v0x/prd_v1.json --patch .v0x/prd_patch_r2.json \
  --slice-file .v0x/slice_r2.json --version-tag v2 --output .v0x/prd_v2.json --json
v0x prd diff --v0 .v0x/prd_v0.json --prev .v0x/prd_v1.json --curr .v0x/prd_v2.json \
  --pure-dir .v0x/pure --freeze-state .v0x/freeze_state.json \
  --judge-slice-out .v0x/judge_slice_r2.json --html-out .v0x/dual_diff_r2.html --json
v0x prd mindmap --v0 .v0x/prd_v0.json --vn .v0x/prd_v2.json \
  --diff-report .v0x/dual_diff_r2.json --source-dir . --html-out .v0x/mindmap.html --json

# 5. 模块冻结检查、Stage 3 锁定回写与 Hook 4 零逻辑漂移验收
v0x freeze check-modules --pure-dir .v0x/pure --state-file .v0x/freeze_state.json --verify-only --json
v0x freeze lock --pure-dir .v0x/pure --lock-file .v0x/freeze_lock.json --sync-to . --json
v0x freeze verify --target-dir . --lock-file .v0x/freeze_lock.json --json

# 6. Hook 5 隐私、凭证与绝对路径门禁（存在 error 必返退出码 1）
v0x privacy --project-root . --json

# 7. 多宿主 Skill 包安装 / 卸载
v0x setup --global --target all --json
```

---

## 8. `.v0x/` 运行产物与可视化 HTML 审阅说明

工作流执行时会在目标项目 `.v0x/` 下维护中间产物（已自动写入 `.git/info/exclude`，不会污染目标仓库 Git 历史）：

| 产物路径 | 说明 |
| :--- | :--- |
| `.v0x/pure/` | 最新剥离后的纯代码镜像（无注释、无文档、无内联/捆绑测试，保留运行时契约文件） |
| `.v0x/worktrees/cli/pure-baseline/` | Stage 2 独立 Git worktree，所有增删改与每轮快照提交都在此进行 |
| `.v0x/initial_pure_files.json` | 初始纯文件集合清单，供 Stage 3 `--sync-to` 精确删除已裁剪遗留文件 |
| `.v0x/tests-sandbox/legacy/` | Phase 0 归档的存量测试 |
| `.v0x/tests-sandbox/five_tier/` | Stage 2 持久化的五层测试（`L1_L2/`、`L3_L4/`、`L5_e2e/`） |
| `.v0x/prd_schema.json` / `prd_baseline.json` / `prd_v0.json` / `prd_v<N>.json` | 统一 Schema 与各阶段 PRD JSON |
| `.v0x/freeze_state.json` / `freeze_lock.json` | 模块两轮稳定冻结记录与阶段三 canonical AST 锁文件 |
| **`.v0x/v0_prd_mindmap.html`** | **Stage 1 只读 `PRD V0x` 蓝图**（浏览器直接打开审阅确认） |
| **`.v0x/dual_diff_r<N>.html`** | **Stage 2 每轮键级双重比对报告**（相邻轮 Diff + 基线 Diff + 冻结模块状态） |
| **`.v0x/mindmap.html`** | **Stage 3 全链路代码追溯脑图**（`PRD V0x` ↔ `PRD VN` → 子模块 → 模块 → 类/类型 → 函数/方法 → 字段/全局/局部变量） |

---

## 9. 自定义语言扩展与常见问题排查（FAQ）

### 9.1 通过 `.v0x-adapters.yaml` 扩展文件后缀或测试命令

在目标仓库根目录放置 `.v0x-adapters.yaml` 即可扩展映射（无需修改 V0x 源码）：

```yaml
extensions:
  .pyi: python
  .mjs: javascript
test_commands:
  python: ["python", "-m", "pytest", "-q"]
```

### 9.2 常见问题（FAQ）

- **Q1：运行 `install.sh` 或 `v0x setup --install-cli` 提示找不到 `uv` 或 `pipx`？**  
  先安装 `uv`：`curl -LsSf https://astral.sh/uv/install.sh | sh`，重启终端或刷新 `PATH` 后重试。
- **Q2：安装完成后终端提示 `v0x: command not found`？**  
  检查 `~/.local/bin` 是否已加入 `PATH`（`uv tool install` 默认将可执行文件安装到此目录），或临时用 `uvx --from git+https://github.com/MartinWZX/V0x.git v0x --help` 验证。
- **Q3：沙箱 `--profile isolated` 与 `--profile live-e2e` 有什么区别？**  
  - `isolated`（默认）：离线运行（`UV_OFFLINE=1`、`PIP_NO_INDEX=1`），剥离敏感环境变量，隔离 `HOME`，优先回退目标仓库 `.venv`/`venv`。适合 L1–L4 确定性单测与集成测试。
  - `live-e2e`：根据 `pyproject.toml` 或 `requirements*.txt` 创建全新虚拟环境（立刻暴露遗漏的依赖声明），同时透传宿主代理（`ALL_PROXY`、`HTTP_PROXY`、`HTTPS_PROXY`）、`PATH` 与 `HOME`，适合 Phase 0 基线检查与 L5 真实外部 CLI/API E2E 测试。
- **Q4：`v0x sandbox --strict-tests` 报反作弊错误怎么办？**  
  检查测试是否实际执行了用例（非 0 用例）、是否包含 `@pytest.mark.skip`/`xfail`/`it.skip`/`#[ignore]`/`@Disabled`、是否空输出或仅打印 `"ok"` 而未真实导入/调用目标符号。
- **Q5：`v0x privacy` 对测试文件里的合成数据报错吗？**  
  在 `tests/`、`test/`、`__tests__/`、`fixtures/`、`test_*`、`*_test.*`、`conftest.py` 路径下，合成 `pii_data` 与裸 PEM header 默认降级为非阻塞 `warning`；真实厂商凭证、本机绝对路径与不安全符号链接在所有路径均判定为阻塞 `error`（退出码 `1`）。如需全量阻塞可加 `--strict-all`。
- **Q6：`v0x freeze verify` 失败（Hook 4）怎么办？**  
  说明 Stage 3 文档回填阶段意外改动了可执行逻辑或静态资源。请回退 `drift_items` 列出的逻辑修改，只保留纯注释/文档字符串/文档变更，然后重新执行 `v0x freeze verify`。
