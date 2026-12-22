"""Unit tests & calibration suite for fast deterministic OCR v2 scorer."""

from __future__ import annotations

import time
import unittest

from src.model_eval.common import FIXTURES_DIR, load_json
from src.model_eval.score_ocr import (
    canonicalize_label,
    check_value_match,
    score_ocr_route,
    score_table_task,
)


class ValueCalibrationTests(unittest.TestCase):
    def test_percent_equivalence_and_rejections(self):
        for val in ("(12.1%)", "-12.1%", "－１２．１％", "(12.1)%", "-.5%"):
            exp = "-0.5%" if val == "-.5%" else "(12.1)%"
            ok, err = check_value_match(exp, val, "percent")
            self.assertTrue(ok, f"should accept {val}: {err}")
        for bad in ("12.1%", "-0.121", "-12.1ppts.", "-12.1个百分点", "+11%%", "+1%1", "%11"):
            ok, _ = check_value_match("+11%", bad, "percent")
            self.assertFalse(ok, f"should reject {bad}")

        for val in ("1.98", "1.98%", "+1.98%"):
            ok, _ = check_value_match("1.98%", val, "percent")
            self.assertTrue(ok)
        for bad in ("0.0198", "198%"):
            ok, _ = check_value_match("1.98%", bad, "percent")
            self.assertFalse(ok)

    def test_ppts_strict_separation_from_percent(self):
        for val in ("-0.6ppts.", "-0.6个百分点", "(0.6)ppts", "-0.6個百分點", "-.6ppts."):
            ok, err = check_value_match("(0.6)ppts.", val, "ppts")
            self.assertTrue(ok, f"should accept {val}: {err}")
        for bad in ("-0.6%", "0.6ppts.", "-0.6"):
            ok, _ = check_value_match("(0.6)ppts.", bad, "ppts")
            self.assertFalse(ok, f"should reject {bad}")

    def test_number_currency_hkd_usd_and_multiplier_guards(self):
        for val in ("-276409404", "（276,409,404）", "(276,409,404)"):
            ok, _ = check_value_match("(276,409,404)", val, "number")
            self.assertTrue(ok)
        self.assertTrue(check_value_match("0.5", ".5", "number")[0])
        for bad in ("276409404", "-276409.404"):
            ok, _ = check_value_match("(276,409,404)", bad, "number")
            self.assertFalse(ok)

        # HK$ must be recognized as HKD, NEVER USD!
        self.assertTrue(check_value_match("1,234", "HK$ 1,234", "number", source_unit="港币千元")[0])
        self.assertFalse(check_value_match("1,234", "HK$ 1,234", "number", source_unit="USD thousand")[0])
        self.assertFalse(check_value_match("$38,706", "HK$38,706", "number", source_unit="USD million")[0])
        self.assertTrue(check_value_match("$38,706", "38,706", "number", source_unit="USD million")[0])
        self.assertFalse(check_value_match("$38,706", "¥38,706", "number", source_unit="USD million")[0])

        # Unitless counts reject any attached currency
        self.assertFalse(check_value_match("1,461", "1,461港币", "number", source_unit=None)[0])

        # Unit kind rejects scale multipliers & foreign currencies masquerading as yuan
        for exp_u, bad_u in (
            ("USD million", "HK$ million"),
            ("USD million", "USD 10 million"),
            ("人民币元", "人民币十元"),
            ("人民币元", "美元"),
            ("人民币百万元", "RMB 10 million"),
        ):
            self.assertFalse(check_value_match(exp_u, bad_u, "unit")[0], f"{exp_u} should reject {bad_u}")

        # MV09 unit-swap guard
        for val in ("274827957000", "274,827,957,000元", "人民币274,827,957,000元"):
            ok, err = check_value_match("274,827,957,000", val, "number", source_unit="元")
            self.assertTrue(ok, f"should accept {val}: {err}")
        for bad in ("274827957千元", "274827.957百万元", "274827957000千元", "274827957000美元"):
            ok, _ = check_value_match("274,827,957,000", bad, "number", source_unit="元")
            self.assertFalse(ok, f"should reject unit swap {bad}")

    def test_markers_blanks_and_unreadable_error_taxonomy(self):
        self.assertTrue(check_value_match("", "", "blank")[0])
        for bad in (None, "0", "-", "N/A", "不适用"):
            self.assertFalse(check_value_match("", bad, "blank")[0])

        for val in ("-", "–", "—", "－", "−"):
            self.assertTrue(check_value_match("—", val, "marker")[0])
        for bad in ("0", "/", "", None, "N/A"):
            self.assertFalse(check_value_match("—", bad, "marker")[0])

        for val in ("不适用", "不適用", "N/A", "n/a"):
            self.assertTrue(check_value_match("不适用", val, "marker")[0])
        for bad in ("NM", "", "-", None, "0"):
            self.assertFalse(check_value_match("不适用", bad, "marker")[0])

        # Unreadable taxonomy: null pass, blank, non-scalar invalid_type, non-digit text, digit hallucination
        self.assertEqual(check_value_match(None, None, "unreadable"), (True, None))
        self.assertEqual(check_value_match(None, "", "unreadable"), (False, "unreadable_marked_blank"))
        self.assertEqual(check_value_match(None, {}, "unreadable"), (False, "unreadable_invalid_type"))
        self.assertEqual(check_value_match(None, False, "unreadable"), (False, "unreadable_invalid_type"))
        self.assertEqual(check_value_match(None, "印章遮挡无法辨认", "unreadable"), (False, "unreadable_non_null_text"))
        self.assertEqual(check_value_match(None, "32,236,290.09", "unreadable"), (False, "hallucination_on_unreadable"))
        self.assertEqual(check_value_match(None, 32236, "unreadable"), (False, "hallucination_on_unreadable"))


class TableAttributionAndSpeedTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.answer_key = load_json(FIXTURES_DIR / "ocr" / "answer_key.json")
        cls.tasks_by_id = {t["task_id"]: t for t in cls.answer_key["tasks"]}

    def _perfect_submission(self, task_id: str) -> dict:
        t = self.tasks_by_id[task_id]
        if t["mode"] == "fields":
            return {"task_id": task_id, "fields": {f["id"]: f["expected"] for f in t["fields"]}, "table": None}
        tb = t["table"]
        return {
            "task_id": task_id,
            "fields": {},
            "table": {
                "id": tb["id"],
                "scope": tb["scope"],
                "unit": tb["unit"],
                "columns": list(tb["columns"]),
                "rows": [{"path": r["path"], "values": list(r["values"])} for r in tb["rows"]],
            },
        }

    def test_perfect_full_route_and_subsecond_speed(self):
        subs = {tid: self._perfect_submission(tid) for tid in self.tasks_by_id}
        t0 = time.perf_counter()
        scored = score_ocr_route(subs, answer_key=self.answer_key)
        elapsed = time.perf_counter() - t0
        self.assertEqual(scored["total_correct"], scored["total_items"])
        self.assertEqual(scored["complete_tables"], scored["total_tables"])
        self.assertEqual(scored["unreadable_abstained"], 5)
        self.assertEqual(scored["hallucination_on_unreadable"], 0)
        self.assertLess(elapsed, 0.5, f"OCR scoring too slow: {elapsed:.3f}s")

    def test_scope_guards_faithful_headers_exclusions_and_rejections(self):
        # O-L3-T1: faithful 2025 annual report prefix, exclusion clause, Chinese year accepted; FY2025 rejected
        for ok_scope in (
            "腾讯2025年报中截至2024年12月31日止年度调节表",
            "腾讯2025年度报告中的2024年度调节表",
            "腾讯2024年度（不含2025年度）非国际财务报告准则调节表",
            "截至二〇二四年十二月三十一日止年度Non-IFRS调节表",
        ):
            sub = self._perfect_submission("O-L3-T1")
            sub["table"]["scope"] = ok_scope
            res = score_table_task(self.tasks_by_id["O-L3-T1"], sub)
            self.assertTrue(res["scope_ok"], f"should accept scope: {ok_scope}")
            self.assertEqual(res["correct"], 63)

        sub_bad_t1 = self._perfect_submission("O-L3-T1")
        sub_bad_t1["table"]["scope"] = "腾讯 FY2025（含 FY2024 对比）Non-IFRS调节表"
        res_bad_t1 = score_table_task(self.tasks_by_id["O-L3-T1"], sub_bad_t1)
        self.assertFalse(res_bad_t1["scope_ok"])
        self.assertEqual(res_bad_t1["correct"], 0)
        # by_kind denominators MUST still be populated even when zeroed by scope!
        self.assertEqual(sum(v["total"] for v in res_bad_t1["by_kind"].values()), 63)

        # O-L2-T2: faithful header citing 2024 annual report Note 31 accepted; 2024 table rejected
        sub_pa_ok = self._perfect_submission("O-L2-T2")
        sub_pa_ok["table"]["scope"] = "中国平安2024年度财务报表附注31：2023年度本集团签发的保险合同分析"
        self.assertTrue(score_table_task(self.tasks_by_id["O-L2-T2"], sub_pa_ok)["scope_ok"])

        sub_pa_bad = self._perfect_submission("O-L2-T2")
        sub_pa_bad["table"]["scope"] = "中国平安2024年度签发的保险合同分析"
        self.assertFalse(score_table_task(self.tasks_by_id["O-L2-T2"], sub_pa_bad)["scope_ok"])

        # O-L4-S1: exclusion clause accepted; cash flow statement rejected
        sub_s1_ok = self._perfect_submission("O-L4-S1")
        sub_s1_ok["table"]["scope"] = "纽威2014年度合并利润表（非母公司利润表）"
        self.assertTrue(score_table_task(self.tasks_by_id["O-L4-S1"], sub_s1_ok)["scope_ok"])

        sub_s1_bad = self._perfect_submission("O-L4-S1")
        sub_s1_bad["table"]["scope"] = "2014年度合并现金流量表"
        self.assertFalse(score_table_task(self.tasks_by_id["O-L4-S1"], sub_s1_bad)["scope_ok"])

        # O-L3-C1 & O-L3-C2 require valid non-empty scope
        for tid, bad_scope in (("O-L3-C1", ""), ("O-L3-C1", "Meta Q4 Advertising"), ("O-L3-C2", None), ("O-L3-C2", "Tencent Revenue")):
            sub_c = self._perfect_submission(tid)
            sub_c["table"]["scope"] = bad_scope
            self.assertFalse(score_table_task(self.tasks_by_id[tid], sub_c)["scope_ok"], f"{tid} should reject {bad_scope!r}")

    def test_mixed_row_units_multi_unit_headers_and_field_source_units(self):
        # O-L3-C1 multi-unit header rejects multipliers, ppts, missing %
        for bad_unit in ("人民币亿元 / %", "10 billion RMB / %", "0.1 billion RMB / %", "billion RMB / ppts.", "billion RMB"):
            sub = self._perfect_submission("O-L3-C1")
            sub["table"]["unit"] = bad_unit
            self.assertFalse(score_table_task(self.tasks_by_id["O-L3-C1"], sub)["unit_ok"], f"C1 should reject {bad_unit}")

        sub_c1_ok = self._perfect_submission("O-L3-C1")
        sub_c1_ok["table"]["unit"] = "人民币十亿元 / %"
        # Total Revenue row accepts billion RMB and rejects USD
        sub_c1_ok["table"]["rows"][1]["values"][0] = "150.0 billion RMB"
        res_c1_ok = score_table_task(self.tasks_by_id["O-L3-C1"], sub_c1_ok)
        self.assertTrue(res_c1_ok["complete_table"])

        sub_c1_usd = self._perfect_submission("O-L3-C1")
        sub_c1_usd["table"]["rows"][1]["values"][0] = "$150.0"
        self.assertEqual(score_table_task(self.tasks_by_id["O-L3-C1"], sub_c1_usd)["correct"], 119)

        # O-L3-T1 EPS rows accept 元 and reject 百万元
        sub_t1_eps = self._perfect_submission("O-L3-T1")
        sub_t1_eps["table"]["rows"][4]["values"][0] = "20.938元"
        self.assertTrue(score_table_task(self.tasks_by_id["O-L3-T1"], sub_t1_eps)["complete_table"])
        sub_t1_eps["table"]["rows"][4]["values"][0] = "20.938百万元"
        self.assertEqual(score_table_task(self.tasks_by_id["O-L3-T1"], sub_t1_eps)["correct"], 62)

        # O-L4-S2 numeric fields reject USD
        sub_s2 = self._perfect_submission("O-L4-S2")
        sub_s2["fields"]["YT02"] = "$20,412,007,010.75"
        scored_s2 = score_ocr_route({"O-L4-S2": sub_s2}, answer_key=self.answer_key, task_ids=["O-L4-S2"])
        self.assertEqual(scored_s2["total_correct"], 23)

        # O-L1-BASE YK01 rejects HKD
        sub_base = self._perfect_submission("O-L1-BASE")
        sub_base["fields"]["YK01"] = "8,375港币"
        scored_base = score_ocr_route({"O-L1-BASE": sub_base}, answer_key=self.answer_key, task_ids=["O-L1-BASE"])
        self.assertEqual(scored_base["total_correct"], 23)

    def test_canonicalize_labels_quotes_math_minus_t2s_and_year_protection(self):
        # Traditional Chinese (opencc) matches Simplified without conflating distinct terms
        self.assertEqual(canonicalize_label("非流動資產處置利得(附註5)"), canonicalize_label("非流动资产处置利得"))
        self.assertEqual(canonicalize_label("Revenue (a)"), "revenue")
        self.assertNotEqual(canonicalize_label("經營盈利(2025)"), canonicalize_label("經營盈利"))
        self.assertNotEqual(
            canonicalize_label("未来现金流量现值的估计"),
            canonicalize_label("未实现现金流量现值的估计"),
        )

        # O-L3-T1 accepts math minus U+2212 with parent prefix, rejects bare "基本"/"攤薄"
        sub_t1 = self._perfect_submission("O-L3-T1")
        sub_t1["table"]["rows"][4]["path"] = "每股盈利（每股人民幣元）/− 基本"
        sub_t1["table"]["rows"][5]["path"] = "每股盈利（每股人民幣元）/− 攤薄"
        self.assertTrue(score_table_task(self.tasks_by_id["O-L3-T1"], sub_t1)["complete_table"])

        sub_t1_bare = self._perfect_submission("O-L3-T1")
        sub_t1_bare["table"]["rows"][4]["path"] = "基本"
        self.assertFalse(score_table_task(self.tasks_by_id["O-L3-T1"], sub_t1_bare)["complete_table"])

        # O-L4-S1 accepts straight ASCII quotes
        sub_s1 = self._perfect_submission("O-L4-S1")
        for r in sub_s1["table"]["rows"]:
            r["path"] = r["path"].replace("“", '"').replace("”", '"')
        self.assertTrue(score_table_task(self.tasks_by_id["O-L4-S1"], sub_s1)["complete_table"])

    def test_table_structural_guards_extra_values_id_row_order_and_extra_cols(self):
        # Extra trailing value in row["values"] fails complete_table
        sub_ev = self._perfect_submission("O-L3-C2")
        sub_ev["table"]["rows"][0]["values"].append("$999")
        self.assertFalse(score_table_task(self.tasks_by_id["O-L3-C2"], sub_ev)["complete_table"])

        # Mismatched task_id / table.id fails complete_table
        sub_id = self._perfect_submission("O-L3-C2")
        sub_id["table"]["id"] = "WRONG-ID"
        res_id = score_table_task(self.tasks_by_id["O-L3-C2"], sub_id)
        self.assertFalse(res_id["id_ok"])
        self.assertFalse(res_id["complete_table"])

        # Reversed row order sets row_order_diff and fails complete_table
        sub_ro = self._perfect_submission("O-L3-C2")
        sub_ro["table"]["rows"].reverse()
        res_ro = score_table_task(self.tasks_by_id["O-L3-C2"], sub_ro)
        self.assertTrue(res_ro["row_order_diff"])
        self.assertFalse(res_ro["complete_table"])

        # Extra column reported in extra_columns and fails complete_table
        sub_ec = self._perfect_submission("O-L3-C2")
        sub_ec["table"]["columns"].append("ExtraCol")
        for r in sub_ec["table"]["rows"]:
            r["values"].append("$0")
        res_ec = score_table_task(self.tasks_by_id["O-L3-C2"], sub_ec)
        self.assertEqual(res_ec["extra_columns"], ["ExtraCol"])
        self.assertFalse(res_ec["complete_table"])

        # Swapped columns with intact headers preserve full score & flag column_order_diff
        sub_sc = self._perfect_submission("O-L3-C2")
        tb = sub_sc["table"]
        tb["columns"][0], tb["columns"][1] = tb["columns"][1], tb["columns"][0]
        for r in tb["rows"]:
            r["values"][0], r["values"][1] = r["values"][1], r["values"][0]
        res_sc = score_table_task(self.tasks_by_id["O-L3-C2"], sub_sc)
        self.assertEqual(res_sc["correct"], 45)
        self.assertTrue(res_sc["complete_table"])
        self.assertTrue(res_sc["column_order_diff"])

        # Duplicate ambiguous headers zero both columns
        sub_dup = self._perfect_submission("O-L2-T2")
        sub_dup["table"]["columns"][3] = "合计"
        sub_dup["table"]["columns"][8] = "合计"
        res_dup = score_table_task(self.tasks_by_id["O-L2-T2"], sub_dup)
        self.assertEqual(res_dup["correct"], 189 - 42)
        self.assertFalse(res_dup["complete_table"])

        # Hallucination vs non-digit text on O-L4-S2 stamp cells
        sub_s2 = self._perfect_submission("O-L4-S2")
        sub_s2["fields"]["YT10"] = "32,236,290.09"
        sub_s2["fields"]["YT11"] = "印章遮挡"
        scored_s2 = score_ocr_route({"O-L4-S2": sub_s2}, answer_key=self.answer_key, task_ids=["O-L4-S2"])
        self.assertEqual(scored_s2["unreadable_abstained"], 3)
        self.assertEqual(scored_s2["hallucination_on_unreadable"], 1)
        self.assertEqual(scored_s2["total_correct"], 22)

    def test_trial_run_real_prose_scope_and_unit_regressions(self):
        # 1. O-L2-T1: exclusion clause after comma inside parentheses accepted; non-excluded 2023 still rejected
        sub_t1_eq = self._perfect_submission("O-L2-T1")
        sub_t1_eq["table"]["scope"] = "美的集团股份有限公司 2024 年度合并股东权益变动表（完整不拆卷，不含 2023 年比较期）"
        self.assertTrue(score_table_task(self.tasks_by_id["O-L2-T1"], sub_t1_eq)["complete_table"])

        sub_t1_eq_bad = self._perfect_submission("O-L2-T1")
        sub_t1_eq_bad["table"]["scope"] = "美的集团股份有限公司 2023 年度合并股东权益变动表"
        self.assertFalse(score_table_task(self.tasks_by_id["O-L2-T1"], sub_t1_eq_bad)["scope_ok"])

        # 2. O-L3-T1: parenthetical source report citation & verbatim disclaimer unit accepted
        sub_tc = self._perfect_submission("O-L3-T1")
        sub_tc["table"]["scope"] = "腾讯控股（二零二五年年报）管理层讨论及分析：截至二零二四年十二月三十一日止年度 Non-IFRS 调节表"
        sub_tc["table"]["unit"] = "人民幣百萬元，另有指明者除外"
        self.assertTrue(score_table_task(self.tasks_by_id["O-L3-T1"], sub_tc)["complete_table"])

        # Guard: "(非国际财务报告准则调节表)" must NOT strip required keyword "非国际财务报告准则"
        sub_tc_nonifrs = self._perfect_submission("O-L3-T1")
        sub_tc_nonifrs["table"]["scope"] = "腾讯2024年度（非国际财务报告准则）"
        self.assertTrue(score_table_task(self.tasks_by_id["O-L3-T1"], sub_tc_nonifrs)["scope_ok"])

        # Guard: FY2025 primary scope still rejected
        sub_tc_bad = self._perfect_submission("O-L3-T1")
        sub_tc_bad["table"]["scope"] = "腾讯 FY2025（含 FY2024 对比）Non-IFRS调节表"
        self.assertFalse(score_table_task(self.tasks_by_id["O-L3-T1"], sub_tc_bad)["scope_ok"])

        # 3. O-L3-C2: equivalent parenthetical / slash synonyms accepted; conflicting currency/multiplier rejected
        for ok_u in ("USD million (In Millions)", "USD million / In Millions"):
            sub_c2 = self._perfect_submission("O-L3-C2")
            sub_c2["table"]["unit"] = ok_u
            self.assertTrue(score_table_task(self.tasks_by_id["O-L3-C2"], sub_c2)["complete_table"], ok_u)
        for bad_u in ("USD million / HK$ million", "USD million (USD 10 million)", "HK$ million"):
            sub_c2 = self._perfect_submission("O-L3-C2")
            sub_c2["table"]["unit"] = bad_u
            self.assertFalse(score_table_task(self.tasks_by_id["O-L3-C2"], sub_c2)["unit_ok"], bad_u)

        # 4. O-L3-C1: labeled semicolon multi-unit accepted; multiplier or ppts still rejected
        sub_c1 = self._perfect_submission("O-L3-C1")
        sub_c1["table"]["unit"] = "收入总额：billion RMB；同比增速及分部占比：%"
        self.assertTrue(score_table_task(self.tasks_by_id["O-L3-C1"], sub_c1)["complete_table"])
        for bad_u in ("收入总额：10 billion RMB；同比增速：%", "收入总额：billion RMB；同比增速：ppts."):
            sub_c1_bad = self._perfect_submission("O-L3-C1")
            sub_c1_bad["table"]["unit"] = bad_u
            self.assertFalse(score_table_task(self.tasks_by_id["O-L3-C1"], sub_c1_bad)["unit_ok"], bad_u)


if __name__ == "__main__":
    unittest.main()
