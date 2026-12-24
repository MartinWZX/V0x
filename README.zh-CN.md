# V0x

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB.svg)](pyproject.toml)
[![MCP Compatible](https://img.shields.io/badge/MCP-Server%20%2B%20Skill-10B981.svg)](API_DOCS.md)
[![Zero LLM SDK](https://img.shields.io/badge/LLM%20SDK-Zero%20Dependency-6366F1.svg)](pyproject.toml)

[English](README.md) | **简体中文**

*从坚如磐石的 `v0` 基线出发，跨语言确定性收敛至可验证的交付代码。*

V0x 是一个通用、语言无关、零 LLM SDK 依赖的确定性 AI 工程驱动框架，同时以 **MCP Server**、**Agent Skill** 和 **单命令自治 CLI** 形态交付。

---

## 全景架构

![V0x 三阶段纯代码逆向审计与需求收敛全景架构图](docs/assets/V0x-Arch-Zh.jpeg)

## 背景与核心能力

AI 辅助编码在真实工程中常面临需求模糊、陈旧注释/文档误导、伪实现（Mock/Stub）以及多轮迭代回归漂移等问题。V0x 将研发流程封装为**三阶段确定性闭环**，严格分离**外部确定性编排器**（`V0xStateMachine`、Tree-sitter AST、隔离 Git Worktree、SQLite WAL 账本、统一 PRD Schema 校验器与 5 道物理守卫 Hook）与**无状态冷启动子智能体**：

1. **第一阶段：双入口需求澄清与结构化 `PRD v0` 基线锚定**
   - **模式 1（`greenfield`，从 0 到 1）**：自然语言目标 → CLI 交互式选项反问澄清（含唯一 `recommended_option` 推荐项）→ 锁定 `PRD v0`。
   - **模式 2（`brownfield` / `self_bootstrap`，存量接管）**：剥离注释、文档、打包测试与不可达死代码（保留静态与运行时契约文件）→ 盲测逆向 `baseline` → CLI 选项反问澄清 → 锁定 `PRD v0`。
   - 物理强制执行 **100% 就绪门禁**（`readiness_score == 100` 且 `blind_spots` 为空），并在启动开发前生成只读 HTML 蓝图（`v0_prd_mindmap.html`）供用户确认。

2. **第二阶段：纯代码净化、五级独立测试与 Schema 键级收敛（`v1 -> ... -> vn`）**
   - **三层纯净上下文硬隔离**：进程/会话级冷启动（CLI 禁用 session resume 与全局记忆自动注入并锁死 `cwd`）、`pure-baseline` 独立 Git Worktree 物理隔离，以及 OS 临时目录 `tests-sandbox` 隔离执行。
   - **统一 PRD Schema（`1.0`）**：所有 `PRD v0` 与逆向 `PRD vn` 强制遵循同一套 JSON Schema（`prd_schema.json`），支持确定性键级双重比对（`vn vs vn-1` 与 `vn vs v0`）及字段对齐度统计。
   - **三类隔离窗口五级测试**：`5A_UNIT_TYPE`（L1 函数 + L2 类型）、`5B_MODULE_FLOW`（L3 模块 + L4 跨模块流）、`5C_BLACKBOX_E2E`（L5 纯黑盒 E2E，屏蔽内部源码），配合 6 层防造假回执校验。
   - **两轮无修改冻结与增量逆向**：连续 `freeze_consecutive_rounds`（默认 `2`）轮未修改且通过的模块自动冻结锁定，跳过 L1/L2 测试重新生成。中大型仓库支持基于 `git diff` + 1-hop 依赖切片的增量逆向，并在进入 T5 前强制执行全量盲测校准。
   - **可配置超参数**：支持通过 CLI 交互提示或参数配置对齐度阈值 `--theta` / `--alignment-threshold`（默认 `98%`）、`--max-rounds`（`6`）、`--stagnation-limit`（`2`）与 `--freeze-rounds`（`2`）。

3. **第三阶段：纯代码冻结、完整工程文档补齐与最终交付**
   - 锁定 `pure/round-final` 哈希（`frozen_pure_code_sha256`），持久化并发布 `prd_schema.json`、`prd_v0.json` 与 `prd_vn.json`。
   - 补齐规范化文档注释与完整工程文档（`README.md`、`API_DOCS.md`、`docs/ARCHITECTURE.md`、`docs/DEPLOYMENT.md`、`CHANGELOG.md`），经 **Hook 4** 规范 AST 哈希校验确保零逻辑改动。
   - 独立归档通过验证的五级测试记录至 `tests_v0x/`，并发布只读 HTML 全链路代码追溯树形图谱（根节点 `PRD v0` → 子模块 → 模块 → 类型 → 函数 → 全局变量 → 局部变量）。
   - 通过操作系统文件锁保护的三集合代数 `release-merge` 与 **Hook 5** 零豁免隐私扫描后合入目标分支。

---

## 快速上手

### 1. 安装

```bash
uv tool install --editable .
# 可选：一次性全局注册到 Claude Code、Cursor 与 Codex（非破坏性合并配置）
v0x setup
```

> **独立 CLI 驱动解析顺序（`--driver auto`，默认）**：
> 1. OpenAI 兼容 HTTP 接口（`V0X_API_BASE`、`V0X_API_KEY`，可选 `V0X_MODEL`）
> 2. 本机 `claude` CLI（`--driver claude-cli`）
> 3. 本机 `codex` CLI（`--driver codex-cli`）
> 4. 离线确定性模拟驱动（`--driver mock`）

### 2. 运行命令

```bash
# 模式 1：从 0 到 1 构建新项目（可指定阈值与熔断参数）
v0x run "实现一个确定性的命令行计算器" --theta 98 --max-rounds 6 --ui --lang zh

# 模式 1 简写
v0x "实现一个确定性的命令行计算器"

# 模式 2：存量仓库逆向生成并验证第一轮 v0 基线（免提示词）
v0x run --project-root <PROJECT_DIR> --ui --lang zh

# 只读查看会话状态与独立启动实时监控台
v0x status --project-root <PROJECT_DIR>
v0x ui --project-root <PROJECT_DIR> --lang zh --open
```

### 3. 单项目自定义适配器配置（`.v0x-adapters.yaml`）

```yaml
extensions:
  .mjs: javascript
test_commands:
  python: ["pytest", "-q"]
  go: ["go", "test", "./..."]
```

---

## 自举验证与可视化产物

V0x 已在自身仓库完成端到端自举验证（会话 `s-121f9458a5`，纯代码冻结 SHA-256 `285b73995005561625146f7aa0f5f3f21ff8c51257d803efe79a4012058e1fa6`）：

- [全生命周期演进总览](docs/bootstrap_audit/index.html)
- [交互式全链路追溯脑图（`PRD v0` → 代码与局部变量）](docs/bootstrap_audit/mindmap.html)
- [锁定 `PRD v0` 蓝图](docs/bootstrap_audit/v0_prd_mindmap.html)
- [自举审计报告 JSON](docs/bootstrap_audit/bootstrap_audit_report.json)
- [统一 PRD Schema (`prd_schema.json`)](docs/bootstrap_audit/prd_schema.json)
- [锁定基线 `prd_v0.json`](docs/bootstrap_audit/prd_v0.json) | [收敛终版 `prd_vn.json`](docs/bootstrap_audit/prd_vn.json)

## 相关文档

- [API 与 CLI 参考手册](API_DOCS.md)
- [系统架构说明](docs/ARCHITECTURE.md)
- [部署与运维指南](docs/DEPLOYMENT.md)
- [变更日志（CHANGELOG）](CHANGELOG.md)
- [开源协议（MIT License）](LICENSE)

## 隐私与安全声明

所有文档与示例严格使用 `<HOME_DIR>`、`<PRIVATE_IP>`、`<PROJECT_DIR>` 与 `<TOKEN>` 等占位符，禁止写入真实本机绝对路径、私网地址或凭证。
