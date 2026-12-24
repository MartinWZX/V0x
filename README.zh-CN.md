# V0x

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB.svg)](pyproject.toml)
[![Skill-First](https://img.shields.io/badge/架构-Skill--First%20%2B%20原子工具箱-10B981.svg)](API_DOCS.md)
[![Zero LLM SDK](https://img.shields.io/badge/LLM%20SDK-零依赖-6366F1.svg)](pyproject.toml)

[English](README.md) | **简体中文**

*Skill-First 确定性原子工具箱：纯代码剥离、1-hop 接口契约切片、双模式测试沙箱、Schema 键级 Diff、AST 冻结锁与隐私防火墙。*

V0x v0.2.0 将**思考、编排与子智能体冷启动调度**交给宿主 Agent（通过渐进式 Agent Skill 原生复用认证、代理与子智能体能力），将**物理隔离与确定性校验**收敛为 7 个零 LLM、零 MCP 的原子 CLI 命令（内置 8 语言 Tree-sitter 引擎）。

---

## 全景与双层架构

![V0x v0.2.0 Skill-First + 确定性原子 CLI 全景架构](docs/assets/V0x-Arch-Zh.svg)

- **上层：渐进式 Agent Skill（`v0x/skill/`）**
  - 原生支持 **Antigravity**（`.agents/skills/v0x/` / `~/.gemini/config/skills/v0x/`）、**Claude Code**、**Cursor**、**Codex**。
  - 内置 3 档实战模式：
    - **`audit`（轻量模式，推荐用于成熟存量项目）**：Phase 0 真环境基线体检 → 变更/核心模块纯代码盲审（携带 1-hop 契约）→ `v0x privacy` 门禁。
    - **`brownfield`（存量接管与深度收敛）**：Phase 0 → 入口 B 逆向 `PRD baseline` → 反问澄清锁定 `PRD v0` → 阶段二收敛 → 阶段三冻结与增量文档校对。
    - **`greenfield`（0→1 构建闭环）**：入口 A 澄清锁定 `PRD v0` → 阶段二模块级 3 窗口 5 级测试收敛 → 阶段三冻结与完整工程文档补齐。
- **下层：7 个确定性原子 CLI 命令（默认支持 `--json`，失败严格返回退出码 `1`）**
  1. `v0x strip` — Tree-sitter 无损纯代码剥离（保留 `config.yaml`、`pytest.ini`、`.env.example`、启动脚本）、可选归档存量测试（`--archive-tests-dir`）、死代码/空桩检测与 Hook 1 语法校验。
  2. `v0x slice` — 提取紧凑模块级纯代码 + 1-hop 上下游公开接口契约（支持 `--modules`、`--since`、`--all`、`--output-file`）。
  3. `v0x sandbox` — 外部临时目录沙箱执行器，同时支持 `pyproject.toml` 与 `requirements*.txt`；提供 `--profile isolated`（离线防造假）与 `--profile live-e2e`（纯净新 venv + 保留宿主代理/CLI）。
  4. `v0x prd schema | validate | diff | mindmap` — 统一 PRD Schema（`1.0`）、校验、键级双重 Diff + 只读 HTML 报告及追溯脑图渲染。
  5. `v0x freeze check-modules | lock | verify` — 模块连续两轮无修改冻结追踪与阶段三 Hook 4 规范 AST 零逻辑改动校验。
  6. `v0x privacy` — Hook 3/5 凭证、PII 与本机绝对路径扫描（`tests/` 合成夹具默认降级为 `warning`，`--strict-all` 可切换全阻塞；存在 `error` 必返退出码 `1`）。
  7. `v0x setup` — 一键安装/卸载 Skill 包（支持 `antigravity`、`claude`、`cursor`、`codex`、`all`）。

---

## 快速上手

```bash
# 全局安装（editable）
uv tool install --editable . --force

# 安装 V0x Skill 至 Antigravity 全局目录（或使用 --target all）
v0x setup --global --target antigravity --json

# Phase 0：剥离纯代码、保留运行时契约配置并归档存量测试
v0x strip --project-root . --archive-tests-dir .v0x/tests-sandbox/legacy --json

# 在纯净依赖 venv + 宿主代理/CLI 环境下运行归档的存量测试
v0x sandbox --project-root . --pure-dir .v0x/pure \
  --overlay-dir .v0x/tests-sandbox/legacy --profile live-e2e \
  --command "python -m pytest -q" --json

# 提取带 1-hop 上下游接口契约的紧凑模块切片
v0x slice --pure-dir .v0x/pure --modules app.py --with-1hop --json

# 隐私与绝对路径门禁（存在 error 时退出码为 1）
v0x privacy --project-root . --json
```

> 旧版 v0.1.0（巨石状态机、自研驱动层、MCP Server、实时 SSE 仪表盘）已归档至本地 Git 标签 `v0.1.0-legacy`。

## 相关文档

- [API 与 CLI 参考手册](API_DOCS.md)
- [系统架构说明](docs/ARCHITECTURE.md)
- [部署与运维指南](docs/DEPLOYMENT.md)
- [变更日志（CHANGELOG）](CHANGELOG.md)
- [开源协议（MIT License）](LICENSE)
