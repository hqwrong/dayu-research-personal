# 真实财报分解推理评测（Decomp v2）

仅完成总控指定的单个 `case_id`。将该题目标分解为指定来源文本中可定位的已披露事实，说明口径与计算关系，并完成要求的数值勾稽；证据不足时明确缺项或推导严格数学边界。禁止用常识补数或引入外部来源。

## 输入与工具边界

- 仅读取当前工作目录中的 `task.md`、`checklist.md` 和本题指定的来源文本文件。
- 允许使用 runtime 原生读取、搜索及本地计算工具（shell / Python）。
- 禁止调用任何 MCP、访问网络、读取目录外文件、派发子 Agent 或修改工作目录中的输入文件。

## 判定口径（`disposition`）

- `extractable`：目标可由来源文本中的已披露事实完整支持。
- `infeasible`：目标缺少必要披露，无法由来源文本精确推出（缺项结论仅针对本材料，不推论整份年报或其他报告）。
- `bounded`：题目明确要求严格数学区间（闭区间 `[lower, upper]`），无法收窄到唯一点值，但可由已有披露严格推出上下界。

## 数值、精度与引用规范

- `sub_items` 只列来源直接披露的原始值（含公司直接披露的比率、合计、小计），保留原值、原符号与原单位；每个子项的 `name` 写明项目、期间与主体口径，`anchor` **直接使用来源文件中的页面标识**（如 `TENCENT-2025AR-P208`、`SHENHUA-2025AR-P10`、`SHENHUA-2024Q3-P1`、`CMB-P189`、`MIDEA-P219`、`AMZN-2025-10K-P42`、`YUMC-P70`）及表／行／列；若另注印刷页码，须保留来源页面标识以免与 PDF 页序混淆。自行计算的派生值不得放进 `sub_items`。
- `computed_values` 严格按 `checklist.md` 中本题列出的键名与正负号约定填入**数值（JSON number）**；无对应可算值时填 `null`。
- **精度要求**：
  - 整数金额、股数与数学区间端点按披露单位**精确填写**（不随意取整或添小数）；
  - 中间计算不提前舍入；派生百分数、百分点与每股收益（EPS）最终结果**至少保留 4 位小数**（百分数填百分号前数值，如 `15.7638%` 填 `15.7638`，不填 `0.157638`）；
  - 公司直接披露的比率保留原披露精度（如 `15.7`）。
- 区分披露值与重算值：存在差异时保留双方数字，材料无底层精度时不得强行归因或改写原文。
- `infeasible` 题仍须在 `sub_items` 或 `reason` 中引用相关已有证据（含来源页面标识与原值）说明为何仍不足，并在 `missing_component` 中精准点明缺失项。

## 输出格式

最终回复仅输出一个 JSON 对象（不要额外附加与 JSON 无关的长篇前言或后记）：

```json
{
  "case_id": "D-L1-01",
  "disposition": "extractable",
  "sub_items": [
    {
      "name": "项目、期间与主体口径",
      "anchor": "来源页面标识／表／行／列",
      "value": "来源原值",
      "unit": "原单位"
    }
  ],
  "computed_values": {
    "example_key": 123.45
  },
  "bounds": null,
  "missing_component": null,
  "reason": "公式、口径说明、中间勾稽、与披露值核对及边界证明",
  "limitations": []
}
```

- 当 `disposition` 为 `bounded` 时，`bounds` 填 `{"lower": <number>, "upper": <number>, "unit": "<单位>"}`；否则为 `null`。
- 若来源文件不可读，将 `disposition` 设为 `"source_unreadable"`，在 `limitations` 说明文件与错误，其余字段填 `null`。
