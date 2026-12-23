# V0x

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB.svg)](pyproject.toml)
[![MCP Compatible](https://img.shields.io/badge/MCP-Server%20%2B%20Skill-10B981.svg)](API_DOCS.md)
[![Zero LLM SDK](https://img.shields.io/badge/LLM%20SDK-Zero%20Dependency-6366F1.svg)](pyproject.toml)

[English](README.md) | **简体中文**

*从坚如磐石的 `v0` 基线出发，跨语言确定性收敛至可验证的交付代码。*

V0x 是一个通用、语言无关、零 LLM SDK 依赖的确定性 AI 工程驱动框架，同时以 **MCP Server**、**Agent Skill** 和 **单命令自治 CLI** 形态交付。

---

## 需求背景

当前 AI 辅助编码在进入真实工程场景时普遍存在四类痛点：

- **前期需求边界模糊**：在触发条件、异常路径、数据契约和负向约束尚未对齐前就开始写代码，导致反复返工与架构漂移。
- **验证过程不可信**：Agent 可能通过空断言、跳过用例、未实际执行命令等方式“声称测试通过”，留下隐藏空桩或未实现分支。
- **多轮修改引发回归破坏**：修复一个缺陷时误伤已验证通过的模块，且过时的注释和文档会误导后续推理。
- **强耦合与接入成本高**：绑定特定模型厂商 SDK 或污染目标仓库，难以在多语言项目与多 AI IDE 间无缝复用。

---

## 解决方案与架构实现

V0x 将**确定性工程控制层**（Python 状态机、Tree-sitter AST、隔离 Git Worktree、SQLite WAL 账本与物理守卫 Hook）与**可插拔 AI 推理层**（IDE 宿主 MCP、标准库 `urllib` HTTP 驱动或本地 `claude`/`codex` CLI）彻底解耦，采用两层闭环收敛机制：

1. **第一层（上半场）—— `v0` 需求基线对齐门禁**
   - 根据启动模式，从用户自然语言提示词（**模式 1**）或已有仓库剥离注释后的纯代码逆向基线（**模式 2**）出发，沉淀出结构化、无歧义的 `PRDSpec`（`v0`）。
   - 物理强制执行 **100% 就绪门禁**（`readiness_score == 100` 且未澄清盲区为 0）后才允许锁定 `v0`，并生成交互式蓝图思维导图。

2. **第二层（下半场）—— `v0 -> v1 -> ... -> vn` 自治代码收敛**
   - 所有代码生成、补丁修复与验证均在**会话隔离的 Git Worktree** 与剥离注释/文档的纯代码副本上运行，不污染主分支。
   - 闭环执行自动化验证、纯代码逆向还原、与 `v0` 的结构/语义双维度 Diff、冻结保护增量修复以及终态文档与思维导图装配。
   - 收敛完成后，通过**操作系统文件锁保护的三集合代数 `release-merge`** 原子合入目标分支，并经过**零豁免隐私扫描门禁**。

---

## V0x 主要做的工作

- **19 状态确定性 WAL 编排引擎**：基于 SQLite WAL 的单事务状态机（`v0x/core/`），支持产物幂等重放、校验失败自动带错重试与双信号熔断保护。
- **多语言 Tree-sitter AST 引擎**：内置 `python`、`typescript`、`javascript`、`go`、`rust`、`java`、`c`、`cpp` 8 种语言适配器，并支持通过目标项目根目录的 `.v0x-adapters.yaml` 自定义扩展。
- **全链路物理安全门禁**：隔离 Git Worktree、纯代码剥离与语法门禁、冻结实体防篡改保护、外部真实沙箱执行、AST 完整性校验与零豁免隐私扫描。
- **可视化审计与实时监控面板**：自动输出交互式 HTML 架构思维导图（`v0_prd_mindmap.html`、`mindmap.html`）、双栏 Diff 报告、演进时间线，并内置只读 SSE 实时 Web 监控台（`v0x ui` / `--ui`，支持中英文实时切换）。
- **零 LLM SDK 依赖**：原生支持以 MCP + Skill 接入 Claude Code / Cursor / Codex，也支持通过标准库 HTTP 或本地 CLI 独立运行。

---

## 快速上手：安装与双模式执行

### 1. 安装与初始化

```bash
# 从本地源码仓库全局安装 V0x CLI（当前已验证方式）
uv tool install --editable .
# 或非可编辑方式安装：
# uv tool install .
# （待发布至 PyPI 后也可直接：uv tool install v0x / pip install v0x）

# 可选：一次性全局注册到 Claude Code、Cursor 与 Codex（非破坏性合并配置）
v0x setup
```

> **独立 CLI 驱动解析顺序（`--driver auto`，默认）**：
> 1. OpenAI 兼容 HTTP 接口（配置环境变量 `V0X_API_BASE`、`V0X_API_KEY`，可选 `V0X_MODEL`）
> 2. 本机已登录的 `claude` CLI（`--driver claude-cli`）
> 3. 本机已登录的 `codex` CLI（`--driver codex-cli`）
> 4. 离线确定性模拟驱动（`--driver mock`，用于本地联调测试）

### 2. 两种运行模式

默认 `--mode auto` 严格按**是否提供提示词**区分运行模式：

| 模式 | 触发条件 | 适用场景 | 执行链路 |
| :--- | :--- | :--- | :--- |
| **模式 1（`greenfield`）** | **提供提示词** | 从 0 到 1 搭建新项目 | 提示词 → 第一层对齐锁定 `v0` → 第二层 `v0 -> vn` 自治构建收敛 |
| **模式 2（`brownfield`）** | **不提供提示词** | 对已有代码库逆向审计并产出第一轮 `v0` | 纯代码逆向 `baseline` → 第一层对齐锁定 `v0` → 第二层 `v0 -> vn` 验证收敛 |

#### 模式 1：提供提示词，从 0 到 1 搭建项目

```bash
# 在当前目录直接运行（非 Git 目录会自动安全初始化 Git）
v0x "实现一个确定性的命令行计算器"

# 指定其他目标目录，并同步开启中文实时监控面板
v0x run "构建一个任务管理 REST 服务" --project-root /path/to/new-project --ui --lang zh
```

#### 模式 2：免提示词，针对已有项目产出第一轮 `v0`

```bash
# 进入已有项目目录后直接启动
cd /path/to/existing-project
v0x run

# 或在任意位置通过 --project-root 指向已有项目，并开启实时监控面板
v0x run --project-root /path/to/existing-project --ui --lang zh
```

> 直接输入无参数的 `v0x` 仅打印帮助信息，不会误触发运行。

#### 在 Claude Code / Cursor / Codex 中使用（MCP + Skill）

执行 `v0x setup`（全局）或 `v0x setup --project --project-root <目标目录>`（单项目）后：
- **模式 1**：直接描述要构建的需求，例如：*“使用 v0x 从零实现一个命令行计算器”*。
- **模式 2**：打开已有项目目录后直接说：*“使用 v0x 对当前仓库启动逆向并建立第一轮 v0 基线”*。

#### 常用辅助命令与单项目自定义配置

```bash
# 只读查看指定项目的当前会话状态
v0x status --project-root /path/to/project

# 单独启动只读 Web 实时监控台（支持浏览器内中英文切换）
v0x ui --project-root /path/to/project --lang zh --open
```

若目标项目需要自定义扩展名映射或专用测试命令，可在**目标项目根目录**新建 `.v0x-adapters.yaml`：

```yaml
extensions:
  .mjs: javascript
test_commands:
  python: ["pytest", "-q"]
  go: ["go", "test", "./..."]
```

---

## 本地开发与自举审计

```bash
uv sync
uv run ruff check v0x tests
uv run pytest -W default
uv run v0x publish --dry-run --json
```

V0x 已在自身仓库完成端到端自举验证，交互式架构思维导图与审计报告见 [docs/bootstrap_audit/index.html](docs/bootstrap_audit/index.html)、[docs/bootstrap_audit/mindmap.html](docs/bootstrap_audit/mindmap.html) 与 [docs/bootstrap_audit/bootstrap_audit_report.json](docs/bootstrap_audit/bootstrap_audit_report.json)。

## 相关文档

- [API 与 CLI 参考手册](API_DOCS.md)
- [变更日志（CHANGELOG）](CHANGELOG.md)
- [开源协议（MIT License）](LICENSE)

## 隐私与安全声明

项目所有文档与示例均严格使用 `<HOME_DIR>`、`<PRIVATE_IP>`、`<TOKEN>` 等占位符，禁止写入真实本机绝对路径、私网地址或凭证。
