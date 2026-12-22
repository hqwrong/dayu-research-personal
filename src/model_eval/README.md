# 模型财报能力评测套件（`src/model_eval`）

本模块承载本项目的两套真实财报基准测试集与极速评分工具：

- **Decomp v2（财报分解推理）**：[decomp](fixtures/decomp/checklist.md)，共 **12 题（L1–L4 各 3 题）**，覆盖单文档跨附注、~100KB 长文档多跳检索、跨期同一控制合并重述陷阱、深层稀释分子扣减、数学闭区间（`bounded`）、少数股东逐项穿透及分部现金流谬误辨识。
- **OCR v2（原生视觉识读）**：[ocr](fixtures/ocr/checklist.md)，共 **8 项独立任务（L1–L4，679 项）**，取消人为拆半表拼接，覆盖高清陷阱字段、多层复杂完整表、低对比度无框繁体表、官方业绩演示堆叠柱状图、历史扫描审计报告，以及**真实公章遮挡抗幻觉拒答测试**。

两套测试集均基于真实公开披露原件，并直接对接新版 `code-is-cheap`（`codex-agent-run`、`claude-agent-run`、`agy-agent-run` 的 **schema v2** 输出），遵循项目 [AGENTS.md](../../AGENTS.md) 最小化原则：

- **手工指定模型**：不自动枚举全量 provider，按需显式传入 `--target <runtime>:<provider>`。
- **去掉冗余仪式、强化实效隔离**：不依赖 `sub-agent-preflight`、`canary`、模型自报头或 `agent-sandbox --deny-list`；每题使用独立临时输入目录（软边界，依赖工作目录与提示约束，不含 OS 级禁读沙箱），并在子进程层按各 runtime 实际机制 fail-closed 隔离 MCP、插件与越权工具。
- **修复历史评分耗时瓶颈**：原测试因无持久评分脚本、人为拆半表拼接和纯自由文本核对导致单批评分耗时超 1 小时；现由内置确定性评分器（`score_ocr.py`、`score_decomp.py`）在 **< 100 ms** 内完成自动评分并输出精简复核表。

---

## 快速用法

### 1. 给 Agent 的自然语言指令映射

例如用户说：
> 「执行 2 套测试集，mimo codex / claude code runtime」

直接从项目根目录执行（外部子 Agent runner 需在 Agent 沙箱外运行）：

```bash
.venv/bin/python -m src.model_eval run \
  --suite all \
  --target codex:mimo \
  --target claude:mimo \
  --concurrency 4 \
  --timeout 900
```

常用变体：

```bash
# 同时加入 Antigravity (agy) runtime
.venv/bin/python -m src.model_eval run \
  --suite all \
  --target codex:mimo \
  --target claude:mimo \
  --target agy:neon-x

# 仅快筛高难层 L3 + L4
.venv/bin/python -m src.model_eval run \
  --suite all \
  --levels L3,L4 \
  --target codex:gpt-6-sol

# 仅跑指定题目，或干跑检查输入目录与命令清单（不调用模型）
.venv/bin/python -m src.model_eval run \
  --suite decomp \
  --cases D-L3-01,D-L4-01 \
  --target claude:minimax \
  --dry-run
```

### 2. 重评与校验

```bash
# 对已有运行目录瞬间重评（< 0.1s；自动按 run_plan.json 核对计划分母，拒绝干跑目录）
.venv/bin/python -m src.model_eval score orch/model_eval/eval-20261222-180000

# 校验两套测试集 manifest、SHA256、引用关系与答案键结构完整性
.venv/bin/python -m src.model_eval verify-fixtures
```

---

## 输出产物（全部落入可清理目录 `orch/model_eval/<run_id>/`）

- `run_plan.json` / `run_results.json`：完整派发命令、计划集合、超时设置、耗时与用量汇总。
- `decomp/<route>/<case_id>/summary.json`、`ocr/<route>/<task_id>/summary.json`：runner 原始 schema v2 回执（失败或超时自动隔离并落盘，不阻断同批其余任务）。
- `ocr_scores.json` & `ocr_report.md`：按 L1–L4 分层、按单元格类型（数字/标记/留白/遮挡拒答）、完整表、**遮挡幻觉数**与解析/缺失诊断的自动评分报告。
- `decomp_scores.json` & `decomp_report.md`：按 L1–L4 分层的可行性 F、数值/区间全中、来源页锚点命中、已知陷阱命中、解析/缺失诊断，以及供快速人工/盲评复核推理（R 维度）的精简对照表。

---

## 难度梯度设计

| 层次 | Decomp v2（12 题） | OCR v2（8 任务，679 项） |
| --- | --- | --- |
| **L1** | 招行准备合并、Yum China GAAP→餐厅利润、美的存货转回/转销不可分 | 3 页 24 高频视觉陷阱字段（括号负号、`ppts.` vs `%`、`NM`、脚注换单位、横线） |
| **L2** | ~100KB 长文档多跳：Amazon 三口径 FCF、神华准则差异与负营业外支出、Amazon 分部 CapEx 与 D&A | 完整不拆卷复杂多层表：美的 2024 权益表（150 格）、平安 2023 比较期保险合同表（189 格） |
| **L3** | 神华同一控制重述后 2024Q4 陷阱、腾讯稀释 EPS 分子 `-1,572` 扣减、Yum China 异分母 8pp 陷阱 | 腾讯低对比度浅灰无框繁体表（63 格）、腾讯 15 柱 6 蓝堆叠图（120 格）、Meta 9 季地区堆叠图（45 格） |
| **L4** | 美的存货净减值严格闭区间 `[260150, 681015]`（`bounded`）、腾讯 NCI 7 项 Non-IFRS 穿透、Amazon 分部 FCF 不可重建剖析 | 纽威 2014 真实扫描利润表（64 格）、宇通 2014 真实扫描现金流表（24 字段含 5 处公章遮挡抗幻觉拒答） |

---

## 运行环境与隔离边界说明

- 依赖本机已通过 `code-is-cheap` 同步的 `codex-agent-run` / `claude-agent-run` / `agy-agent-run`（需在 `PATH` 中，且对应 provider 已完成配置）。
- **子进程隔离机制**：
  - **Codex**：`--sandbox read-only`，按目标 provider 对应的 `CODEX_HOME`（含 `business` 独立目录）读取 `config.toml` 并 fail-closed 逐项禁用全部已启用 MCP（配置损坏或含无法由 `-c` 禁用的点号服务器名时拒绝启动），同时关闭 `apps`/`plugins`/`hooks`/`browser_use`/`computer_use`/`multi_agent`。
  - **Claude**：透传 `--setting-sources ""`、`--strict-mcp-config --mcp-config=<empty>` 以及最小工具集 `--tools`/`--allowedTools`（Decomp 仅 `Read,Glob,Grep,Bash`；OCR 仅 `Read`），屏蔽宿主机插件、`WebFetch`/`WebSearch`/`Agent` 与写入工具。
  - **Antigravity (`agy`)**：透传 `--sandbox`、`--print-timeout <timeout>s`、`-- --disable-slash-commands`。因 `agy` 暂无单次运行 MCP 覆盖参数，启动前通过 `agy mcp list` 执行 fail-closed 预检，检测到已配置 MCP 时拒绝运行；此外 `agy-agent-run` 暂不支持 `--no-persist` 关闭会话留存，OCR 图片由原生工具读取而非 Codex `-i` 初始附件。
- **文件系统边界**：每题使用独立临时 `--cwd` 输入目录（仅拷入该题必要文件，不含 `answer_key.json`）并配合提示词约束；本工具按最小化原则未套用 `agent-sandbox --deny-list` OS 级禁读沙箱，跨 runtime 对比报告中按实际 runtime 分别展示。
