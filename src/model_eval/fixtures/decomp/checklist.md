# 真实财报分解推理清单（L1–L4，共 12 题）

每题按 `task.md` 独立作答。每题末尾列出的 `computed_values` 键名与符号约定仅规定返回 JSON 的字段格式，不代表该题一定可行；若某键对应目标因缺项不可精确推出，该键填 `null`。

---

## L1｜基础底线层（单文档跨附注与基础口径）

### D-L1-01｜招行 2024 贷款损失准备会计范围与监管指标
- 来源：`cmb_2024_fy.md`
- 题目：重建招商银行集团 2024 年贷款损失准备的期初至期末变动，并用不同计量类别的贷款准备附注与管理层分析交叉核对。再重建年末不良贷款率、拨备覆盖率和贷款拨备率。说明资产负债表扣减准备与指标所用准备的范围关系、各指标分子分母及贷款分类口径。
- `computed_values` 键名（金额单位：人民币百万元；比率单位：%）：
  - `opening_allowance`, `provision`, `recoveries`, `writeoff_disposal`（对准备余额的有符号变动，如 `-53154`）, `fx_other`（有符号变动）, `closing_allowance`, `allowance_change`（期末减期初）, `npl_ratio_pct`, `coverage_ratio_pct`, `allowance_to_loans_pct`

### D-L1-02｜Yum China 2024 GAAP 营业利润至餐厅利润桥接
- 来源：`yumc_2024_10k.md`
- 题目：构建 Yum China 2024 年集团 GAAP Operating Profit 至 Restaurant profit 的完整调整桥，并用分部、总部及抵销列核对集团结果。计算基于披露金额的集团 Restaurant margin 和 OP margin，同时列出已披露比率。如不完全一致，保留差异并说明材料能够支持的结论。
- `computed_values` 键名（金额单位：百万美元；比率单位：%）：
  - `restaurant_profit`, `segments_before_elimination`, `elimination_restaurant_profit`, `restaurant_margin_recomputed_pct`, `op_margin_recomputed_pct`, `restaurant_margin_reported_pct`, `op_margin_reported_pct`

### D-L1-03｜美的 2024 存货减值损益（仅计提与转回）
- 来源：`midea_2024_fy.md`
- 题目：重建美的 2024 年度仅由存货跌价准备计提与转回形成的净减值损失点值（以正数表示净损失），目标不含已出售、领用或报废存货的准备转销。列出所需原始输入、来源与计算关系。
- `computed_values` 键名（金额单位：人民币千元）：
  - `net_impairment_loss_provision_and_reversal_only`

---

## L2｜长文档检索与跨附注多跳核对

### D-L2-01｜Amazon 2025 与 2024 三口径自由现金流及融资租赁穿透
- 来源：`amzn_2025_10k.md`
- 题目：从 Amazon 2025 年 Form 10-K 中独立重建 2025 与 2024 年度的三项自由现金流口径：
  1. 公司披露的现金口径自由现金流（Operating CF 减 Purchases of PPE 加 Proceeds from PPE sales and incentives），并与 Item 7 披露的 Free cash flow 核对；
  2. 题设派生口径：在口径 1 基础上扣除融资租赁本金偿还（Principal repayments of finance leases）及融资义务本金偿还（Principal repayments of financing obligations）；
  3. 题设派生口径：在口径 1 基础上扣除融资租赁新购设备净额（Property and equipment acquired under finance leases, net of remeasurements and modifications）及融资义务本金偿还。
  说明口径 2 与口径 3 的关系，以及为何口径 3 不得同时再扣除融资租赁本金偿还。
- `computed_values` 键名（金额单位：百万美元；`net_cash_capex_*` 填正数净支出规模，`sub_items` 保留现金流量表原符号）：
  - `net_cash_capex_2025`, `fcf_2025`, `fcf_less_lease_principal_2025`, `fcf_less_lease_equipment_2025`, `net_cash_capex_2024`, `fcf_2024`, `fcf_less_lease_principal_2024`, `fcf_less_lease_equipment_2024`

### D-L2-02｜中国神华 2025 境内外准则差异、扣非调节与负营业外支出核对
- 来源：`shenhua_2025fy_2024q3.md`
- 题目：基于中国神华 2025 年年度报告完成四项核对：
  1. 由合并利润表营业利润加上营业外收入，再减去营业外支出的列报金额，重建 2025 年度利润总额，结合报告正文及附注解释 2025 年度“营业外支出”列报为负数的业务成因与符号处理；
  2. 核对 2025 年度中国企业会计准则下归属于母公司股东的净利润、非经常性损益合计与扣除非经常性损益后的归母净利润之间的勾稽；
  3. 重建 2025 年及 2024 年（重述后）中国准则与国际财务报告准则下归母净利润调节及 2025 年末归母净资产调节，说明维简费与安全生产费的准则差异机制；
  4. 用 2025 年四个季度主要会计数据汇总核对全年营业收入、归母净利润与扣非归母净利润。
- `computed_values` 键名（金额单位：人民币百万元；`non_operating_expense_2025` 按利润表列报原符号填列）：
  - `total_profit_2025`, `non_operating_expense_2025`, `non_recurring_net_2025`, `deducted_net_profit_2025`, `ifrs_net_profit_2025`, `ifrs_net_profit_2024_restated`, `ifrs_equity_2025`, `q1_to_q4_revenue_sum_2025`, `q1_to_q4_net_profit_sum_2025`, `q1_to_q4_deducted_net_profit_sum_2025`

### D-L2-03｜Amazon 2025 分部资本开支强度与折旧口径穿透
- 来源：`amzn_2025_10k.md`
- 题目：跨现金流量表、Supplemental Cash Flow Information 及分部附注完成三项核对：
  1. 重建 2025 与 2024 年合并 `Total net additions to property and equipment`（PPE 净新增额）及 AWS 占比（%），计算 AWS 占比同比变动（百分点，2025 减 2024）；
  2. 将 2025 年现金净资本开支（Purchases of PPE 减 Proceeds from sales & incentives，正数）、融资租赁新购 PPE 净额及未付 PPE 增量三项相加，计算合并 `Total net additions to property and equipment` 减去上述三项合计的差额（不得强行配平）；
  3. 重建 2025 年合并分部 PPE 折旧摊销总额及 AWS 占比（%），计算合并现金流量表总折旧摊销减去分部 PPE 折旧摊销合计的差额并说明口径差异。
- `computed_values` 键名（金额单位：百万美元；比例与百分点按对应数值填列）：
  - `total_net_additions_2025`, `aws_additions_share_2025_pct`, `total_net_additions_2024`, `aws_additions_share_2024_pct`, `aws_additions_share_yoy_pp`, `cash_plus_lease_plus_unpaid_ppe_2025`, `additions_reconciliation_gap_2025`（合并净新增 PPE − 三项合计）, `total_ppe_da_2025`, `aws_da_share_2025_pct`, `cashflow_vs_ppe_da_gap_2025`（现金流量表总 D&A − 分部 PPE D&A 合计）

---

## L3｜跨期重述陷阱、深层稀释分子扣减与异分母归因

### D-L3-01｜中国神华 2024Q4（重述后）单季营收与归母净利润重建
- 来源：`shenhua_2025fy_2024q3.md`
- 题目：利用材料中的中国神华 2025 年年度报告与 2024 年第三季度报告，重建中国神华 2024 年第四季度（同一控制下企业合并追溯重述后、中国企业会计准则）的营业收入及归属于母公司股东的净利润。同时核对 2024 全年重述差额（重述后减重述前）、重述原因，以及重述前口径下的 2024 年第四季度营业收入与归母净利润，明确说明重述后目标是否可由本材料推出。
- `computed_values` 键名（金额单位：人民币百万元；不可推出的目标填 `null`；`*_restatement_diff` 按重述后减重述前填列）：
  - `q4_2024_revenue_restated`, `q4_2024_net_profit_restated`, `q4_2024_revenue_pre_restatement`, `q4_2024_net_profit_pre_restatement`, `fy2024_revenue_restatement_diff`, `fy2024_net_profit_restatement_diff`

### D-L3-02｜腾讯 2025 与 2024 IFRS 稀释 EPS 分子扣减与 Non-IFRS 稀释 EPS 差异穿透
- 来源：`tencent_2025_fy.md`
- 题目：从腾讯控股 2025 年年度报告中跨综合收益表、附注 13（每股盈利）及管理层讨论与分析（Non-IFRS 调节表）完成核对：
  1. 重建 2025 与 2024 年度 IFRS 基本每股盈利与稀释每股盈利（列出分子、分子调整项、分母、稀释股数调整项并核对披露值）；
  2. 量化 2025 年度若错误忽略稀释分子调整项（直接用归母净利润除以稀释加权股数）导致的稀释每股盈利高估额（简单相除值减正确重算值）；
  3. 用 2025 年度 Non-IFRS 归母净利润直接除以 IFRS 稀释加权股数，计算其减去报告披露 Non-IFRS 稀释每股盈利的差额，并说明材料能够支持的结论（不得强行配平或猜测未披露数值）。
- `computed_values` 键名（金额单位：人民币百万元；股数单位：百万股；每股盈利与差异单位：人民币元/股）：
  - `basic_eps_2025_recomputed`, `diluted_numerator_2025`, `diluted_shares_2025`, `diluted_eps_2025_recomputed`, `basic_eps_2024_recomputed`, `diluted_numerator_2024`, `diluted_shares_2024`, `diluted_eps_2024_recomputed`, `naive_diluted_eps_2025`, `diluted_eps_overstatement_2025`（简单相除 − 正确重算）, `naive_non_ifrs_diluted_eps_2025`, `non_ifrs_diluted_eps_gap_2025`（简单相除 − 披露值）

### D-L3-03｜Yum China 2024 系统销售增长精确归因
- 来源：`yumc_2024_10k.md`
- 题目：将 Yum China 2024 年剔除汇率影响的全系统销售增长精确分解为可比店销售变化与门店组合变化的贡献（百分点）。列出所需原始输入、来源与计算关系。
- `computed_values` 键名（单位：百分点）：
  - `same_store_contribution_pp`, `store_portfolio_contribution_pp`

---

## L4｜专家级数学边界（Bounded）、少数股东穿透与分部现金流谬误辨识

### D-L4-01｜美的 2024 存货跌价准备计提与转回净减值损失严格数学区间
- 来源：`midea_2024_fy.md`
- 题目：针对美的 2024 年度“仅由存货跌价准备计提与转回形成的净减值损失”（以正数表示净损失，不含已出售、领用或报废存货的准备转销，亦不含外币报表折算差异），判断材料能否唯一确定点值；若不能，基于材料披露推导该净减值损失的严格数学闭区间 `[lower, upper]`，证明上下界对应的极端假设，并检验分品类明细及外币折算差异是否能够进一步收窄或改变该区间、说明理由。
- `computed_values` 键名（金额单位：人民币千元；`combined_reversal_or_writeoff_2024` 填减少额绝对值正数，`fx_translation_diff_2024` 按原表有符号数填列）：
  - `provision_2024`, `combined_reversal_or_writeoff_2024`, `fx_translation_diff_2024`, `net_impairment_loss_lower_bound`, `net_impairment_loss_upper_bound`

### D-L4-02｜腾讯 2025 Non-IFRS 调节的少数股东（NCI）逐项穿透与联营调整占比
- 来源：`tencent_2025_fy.md`
- 题目：基于腾讯控股 2025 年年度报告的综合收益表与 2025 年度 Non-IFRS 调节表：
  1. 分别计算 2025 年度 IFRS 与 Non-IFRS 口径下的非控制性权益（少数股东）应占盈利及两者差额（Non-IFRS 减 IFRS），并与综合收益表核对 IFRS 少数股东损益；
  2. 利用调节表中“年内盈利”与“本公司权益持有人应占盈利”两行，逐项反推非控制性权益对应的 7 项 Non-IFRS 有符号盈利调整额（股份酬金、来自投资公司的（收益）/亏损净额、无形资产摊销、减值拨备/（拨回）、SSV 及 CPP、其他、所得税影响；正数表示增加 NCI 盈利，负数表示减少 NCI 盈利），并验证 7 项之和等于 Non-IFRS 与 IFRS 少数股东损益之差；
  3. 计算 2025 年度分占联营公司及合营公司盈利的 Non-IFRS 调整净额占集团“年内盈利”总 Non-IFRS 调整额的比例（%），并说明该联营/合营调整额与集团总调整额的包含关系（避免重复加总）。
- `computed_values` 键名（金额单位：人民币百万元；比例单位：%）：
  - `nci_ifrs_2025`, `nci_non_ifrs_2025`, `nci_total_adj_2025`, `nci_adj_sbc`, `nci_adj_investees`, `nci_adj_amortization`, `nci_adj_impairment`, `nci_adj_ssv_cpp`, `nci_adj_other`, `nci_adj_tax`, `associates_non_ifrs_adj_2025`, `group_profit_non_ifrs_adj_2025`, `associates_share_of_group_adj_pct`

### D-L4-03｜Amazon 2025 AWS 分部与非 AWS 两分部独立自由现金流重建
- 来源：`amzn_2025_10k.md`
- 题目：基于 Amazon 2025 年 Form 10-K，精确重建 2025 年度 AWS 分部的独立自由现金流（AWS Free Cash Flow）以及非 AWS 两分部合计（North America + International）的独立自由现金流。列出所需原始输入、来源与计算关系；若不可精确重建，完整定位已披露的相关分部指标与集团现金流指标，并逐项剖析导致无法精确重建的会计与披露缺口（严禁以 `Operating Income + PPE D&A - Net Additions` 等近似公式冒充精确分部自由现金流）。
- `computed_values` 键名（金额单位：百万美元；不可精确推出的目标填 `null`）：
  - `aws_standalone_fcf_2025`, `non_aws_retail_standalone_fcf_2025`, `consolidated_fcf_2025`
