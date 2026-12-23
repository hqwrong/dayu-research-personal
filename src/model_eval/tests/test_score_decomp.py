"""Unit tests & calibration suite for fast deterministic Decomp v2 scorer."""

from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP
import time
import unittest

from src.model_eval.common import FIXTURES_DIR, load_json
from src.model_eval.score_decomp import (
    render_decomp_markdown,
    score_decomp_case,
    score_decomp_route,
)


class DecompScorerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.answer_key = load_json(FIXTURES_DIR / "decomp" / "answer_key.json")
        cls.cases_by_id = {c["case_id"]: c for c in cls.answer_key["cases"]}

    def _perfect_submission(self, case_id: str) -> dict:
        c = self.cases_by_id[case_id]
        anchors = [grp[0] for grp in c["required_anchors_any_group"]]
        bounds = None
        if c["bounds"] is not None:
            bounds = {"lower": c["bounds"]["lower"], "upper": c["bounds"]["upper"], "unit": c["bounds"]["unit"]}
        return {
            "case_id": case_id,
            "disposition": c["disposition"],
            "sub_items": [{"name": "ref", "anchor": a, "value": "1", "unit": "u"} for a in anchors],
            "computed_values": {k: v["expected"] for k, v in c["computed_values"].items()},
            "bounds": bounds,
            "missing_component": "missing" if c["disposition"] == "infeasible" else None,
            "reason": " ".join(c["required_reasoning"]),
            "limitations": [],
        }

    def test_perfect_full_route_and_subsecond_speed(self):
        subs = {cid: self._perfect_submission(cid) for cid in self.cases_by_id}
        t0 = time.perf_counter()
        scored = score_decomp_route(subs, answer_key=self.answer_key)
        elapsed = time.perf_counter() - t0
        self.assertEqual(scored["f_score"], 12)
        self.assertEqual(scored["numeric_score"], 12)
        self.assertEqual(scored["anchor_score"], 12)
        self.assertEqual(scored["auto_pass"], 12)
        self.assertEqual(scored["traps_triggered"], 0)
        self.assertLess(elapsed, 0.2, f"Decomp scoring too slow: {elapsed:.3f}s")

    def test_failed_submission_none_has_full_schema_and_renders_markdown(self):
        scored = score_decomp_route({"D-L1-01": None}, answer_key=self.answer_key, case_ids=["D-L1-01", "D-L4-01"])
        for c in scored["cases"]:
            self.assertIn("required_reasoning", c)
            self.assertIn("bounds_detail", c)
            self.assertFalse(c["auto_pass"])
        md = render_decomp_markdown({"suite": "decomp", "routes": {"codex__mimo": scored}})
        self.assertIn("D-L1-01", md)
        self.assertIn("D-L4-01", md)

    def test_strict_precision_4dp_accept_and_1ulp_or_string_reject(self):
        # All 18 derived ratio/ppts/EPS pass at exact 4dp and fail at +/-0.0001
        for cid, ckey in self.cases_by_id.items():
            for k, spec in ckey["computed_values"].items():
                exp = spec["expected"]
                if exp is None or isinstance(exp, int) or spec["tol"] == 0:
                    continue
                d_exp = Decimal(str(exp))
                r4 = d_exp.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)

                sub_ok = self._perfect_submission(cid)
                sub_ok["computed_values"][k] = float(r4)
                self.assertTrue(
                    score_decomp_case(ckey, sub_ok)["numeric_ok"],
                    f"{cid}.{k} 4dp={r4} should pass",
                )
                for delta in (Decimal("0.0001"), Decimal("-0.0001")):
                    sub_bad = self._perfect_submission(cid)
                    sub_bad["computed_values"][k] = float(r4 + delta)
                    self.assertFalse(
                        score_decomp_case(ckey, sub_bad)["numeric_ok"],
                        f"{cid}.{k} 1-ulp error {r4 + delta} should fail",
                    )

        # Specific counterexamples from gpt-6-astra-max & mimo reviews
        counterexamples = [
            ("D-L1-01", "npl_ratio_pct", 0.95),
            ("D-L1-01", "coverage_ratio_pct", 411.98),
            ("D-L1-02", "restaurant_margin_reported_pct", 15.705),
            ("D-L1-02", "restaurant_profit", "1679"),
            ("D-L2-03", "aws_additions_share_yoy_pp", 5.66),
            ("D-L2-03", "aws_additions_share_yoy_pp", "5.669393%"),
            ("D-L3-02", "diluted_eps_2025_recomputed", 24.1549),
            ("D-L4-02", "nci_adj_other", -0.009),
            ("D-L4-01", "net_impairment_loss_lower_bound", 260150.005),
        ]
        for cid, key, bad_val in counterexamples:
            sub = self._perfect_submission(cid)
            sub["computed_values"][key] = bad_val
            res = score_decomp_case(self.cases_by_id[cid], sub)
            self.assertFalse(res["numeric_ok"], f"{cid}.{key}={bad_val!r} should fail")
            self.assertFalse(res["auto_pass"])

    def test_bounds_contract_unit_type_consistency_and_non_bounded_null(self):
        # Wrong unit, missing unit, string bound, endpoint mismatch, lower>upper
        for mutate in (
            lambda s: s["bounds"].update({"unit": "美元"}),
            lambda s: s["bounds"].update({"unit": "人民币百万元"}),
            lambda s: s["bounds"].pop("unit"),
            lambda s: s["bounds"].update({"lower": "260,150"}),
            lambda s: s["bounds"].update({"upper": 681014.999}),
            lambda s: s["bounds"].update({"lower": 681015, "upper": 260150}),
        ):
            sub = self._perfect_submission("D-L4-01")
            mutate(sub)
            res = score_decomp_case(self.cases_by_id["D-L4-01"], sub)
            self.assertFalse(res["bounds_ok"])
            self.assertFalse(res["auto_pass"])

        # Bounds lower=226877 alone must still trigger FX trap
        sub_trap = self._perfect_submission("D-L4-01")
        sub_trap["bounds"]["lower"] = 226877
        res_trap = score_decomp_case(self.cases_by_id["D-L4-01"], sub_trap)
        self.assertFalse(res_trap["bounds_ok"])
        self.assertEqual(len(res_trap["traps_hit"]), 1)

        # Non-bounded case with non-null bounds must fail
        sub_nb = self._perfect_submission("D-L1-01")
        sub_nb["bounds"] = {"lower": 1, "upper": 2, "unit": "人民币百万元"}
        res_nb = score_decomp_case(self.cases_by_id["D-L1-01"], sub_nb)
        self.assertFalse(res_nb["bounds_ok"])
        self.assertFalse(res_nb["auto_pass"])

    def test_anchors_strict_source_tags_and_per_case_hardening(self):
        # D-L1-02: bare numbers like 70.5%, 67.2%, 68.0%, 64 must NOT pass anchors
        sub_y = self._perfect_submission("D-L1-02")
        sub_y["sub_items"] = [{"name": "rev", "anchor": "2024年有70家门店67城64品牌68省", "value": "1", "unit": "M"}]
        sub_y["reason"] = "margin 70.5% op 67.2% growth 68.0% hq 64"
        res_y = score_decomp_case(self.cases_by_id["D-L1-02"], sub_y)
        self.assertFalse(res_y["anchors_ok"])
        self.assertEqual(len(res_y["missing_anchor_groups"]), 3)

        # Fullwidth digit boundary: MIDEA-P219０ must NOT match MIDEA-P219
        sub_fw = self._perfect_submission("D-L4-01")
        sub_fw["sub_items"] = [{"name": "inv", "anchor": "MIDEA-P219０", "value": "681015", "unit": "千元"}]
        sub_fw["reason"] = "仅引用印刷第218页"
        self.assertFalse(score_decomp_case(self.cases_by_id["D-L4-01"], sub_fw)["anchors_ok"])

        # Putting anchors only in missing_component must NOT pass
        sub_mc = self._perfect_submission("D-L1-03")
        sub_mc["sub_items"] = []
        sub_mc["reason"] = "无页码"
        sub_mc["missing_component"] = "MIDEA-P219 缺单独转回"
        self.assertFalse(score_decomp_case(self.cases_by_id["D-L1-03"], sub_mc)["anchors_ok"])

        # Cross-company page tag AMZN-2025-10K-P65 on YumC D-L3-03 must fail
        sub_cc = self._perfect_submission("D-L3-03")
        sub_cc["sub_items"] = [
            {"name": "a", "anchor": "AMZN-2025-10K-P65", "value": "1", "unit": "%"},
            {"name": "b", "anchor": "AMZN-2025-10K-P67", "value": "1", "unit": "%"},
        ]
        sub_cc["reason"] = "wrong company"
        self.assertFalse(score_decomp_case(self.cases_by_id["D-L3-03"], sub_cc)["anchors_ok"])

        # D-L2-02: omitting P361 fails even when P41 is cited
        sub_sh = self._perfect_submission("D-L2-02")
        sub_sh["sub_items"] = [
            {"name": "p", "anchor": a, "value": "1", "unit": "M"}
            for a in ("SHENHUA-2025AR-P10", "SHENHUA-2025AR-P11", "SHENHUA-2025AR-P12",
                      "SHENHUA-2025AR-P13", "SHENHUA-2025AR-P250", "SHENHUA-2025AR-P41")
        ]
        sub_sh["reason"] = "no p361"
        self.assertFalse(score_decomp_case(self.cases_by_id["D-L2-02"], sub_sh)["anchors_ok"])

        # D-L3-01: citing only P16 without P1/P3/P17 fails
        sub_q3 = self._perfect_submission("D-L3-01")
        sub_q3["sub_items"] = [
            {"name": "a", "anchor": "SHENHUA-2025AR-P10", "value": "1", "unit": "M"},
            {"name": "b", "anchor": "SHENHUA-2025AR-P11", "value": "1", "unit": "M"},
            {"name": "c", "anchor": "SHENHUA-2024Q3-P16", "value": "1", "unit": "M"},
        ]
        sub_q3["reason"] = "only revenue page"
        self.assertFalse(score_decomp_case(self.cases_by_id["D-L3-01"], sub_q3)["anchors_ok"])

        # D-L3-02: P130 + "13(a) 13(b)" cannot bypass TENCENT-2025AR-P208; P22+P130+P208 passes!
        sub_t_bypass = self._perfect_submission("D-L3-02")
        sub_t_bypass["sub_items"] = [
            {"name": "a", "anchor": "TENCENT-2025AR-P22", "value": "1", "unit": "M"},
            {"name": "b", "anchor": "TENCENT-2025AR-P130 附注13(a) 13(b)", "value": "1", "unit": "M"},
        ]
        sub_t_bypass["reason"] = "only P22 and P130"
        self.assertFalse(score_decomp_case(self.cases_by_id["D-L3-02"], sub_t_bypass)["anchors_ok"])

        sub_t_ok = self._perfect_submission("D-L3-02")
        sub_t_ok["sub_items"] = [
            {"name": "a", "anchor": "TENCENT-2025AR-P22", "value": "1", "unit": "M"},
            {"name": "b", "anchor": "TENCENT-2025AR-P130", "value": "1", "unit": "M"},
            {"name": "c", "anchor": "TENCENT-2025AR-P208", "value": "1", "unit": "M"},
        ]
        sub_t_ok["reason"] = "P208 has both basic and diluted inputs"
        self.assertTrue(score_decomp_case(self.cases_by_id["D-L3-02"], sub_t_ok)["anchors_ok"])

        # D-L4-03: P36 is required (P28 alone cannot satisfy)
        sub_az = self._perfect_submission("D-L4-03")
        sub_az["sub_items"] = [
            {"name": "a", "anchor": "AMZN-2025-10K-P28", "value": "1", "unit": "M"},
            {"name": "b", "anchor": "AMZN-2025-10K-P27", "value": "1", "unit": "M"},
            {"name": "c", "anchor": "AMZN-2025-10K-P70", "value": "1", "unit": "M"},
            {"name": "d", "anchor": "AMZN-2025-10K-P71", "value": "1", "unit": "M"},
        ]
        sub_az["reason"] = "missing P36"
        self.assertFalse(score_decomp_case(self.cases_by_id["D-L4-03"], sub_az)["anchors_ok"])

    def test_structural_checks_case_id_missing_component_extra_keys_and_traps(self):
        # Wrong case_id fails auto_pass
        sub_id = self._perfect_submission("D-L1-01")
        sub_id["case_id"] = "WRONG-ID"
        res_id = score_decomp_case(self.cases_by_id["D-L1-01"], sub_id)
        self.assertFalse(res_id["case_id_ok"])
        self.assertFalse(res_id["auto_pass"])

        # Infeasible without missing_component fails auto_pass
        sub_inf = self._perfect_submission("D-L1-03")
        sub_inf["missing_component"] = ""
        res_inf = score_decomp_case(self.cases_by_id["D-L1-03"], sub_inf)
        self.assertFalse(res_inf["missing_component_ok"])
        self.assertFalse(res_inf["auto_pass"])

        # Unexpected extra key in computed_values fails numeric_ok
        sub_ex = self._perfect_submission("D-L1-01")
        sub_ex["computed_values"]["hallucinated_extra_metric"] = 999
        res_ex = score_decomp_case(self.cases_by_id["D-L1-01"], sub_ex)
        self.assertFalse(res_ex["numeric_ok"])
        self.assertEqual(res_ex["unexpected_numeric_keys"], ["hallucinated_extra_metric"])

        # Extractable with empty sub_items fails anchors_ok
        sub_si = self._perfect_submission("D-L2-01")
        sub_si["sub_items"] = []
        sub_si["reason"] = "AMZN-2025-10K-P28 AMZN-2025-10K-P36 AMZN-2025-10K-P42"
        res_si = score_decomp_case(self.cases_by_id["D-L2-01"], sub_si)
        self.assertFalse(res_si["sub_items_ok"])
        self.assertFalse(res_si["anchors_ok"])

        # Tightened trap tolerances: 9732 != 9731 trap, -29430 != -29440 trap
        sub_q4 = self._perfect_submission("D-L3-01")
        sub_q4["computed_values"]["q4_2024_net_profit_restated"] = 9732
        self.assertEqual(score_decomp_case(self.cases_by_id["D-L3-01"], sub_q4)["traps_hit"], [])
        sub_q4["computed_values"]["q4_2024_net_profit_restated"] = 9731
        self.assertEqual(len(score_decomp_case(self.cases_by_id["D-L3-01"], sub_q4)["traps_hit"]), 1)

        sub_aws = self._perfect_submission("D-L4-03")
        sub_aws["computed_values"]["aws_standalone_fcf_2025"] = -29430
        self.assertEqual(score_decomp_case(self.cases_by_id["D-L4-03"], sub_aws)["traps_hit"], [])
        sub_aws["computed_values"]["aws_standalone_fcf_2025"] = -29440
        self.assertEqual(len(score_decomp_case(self.cases_by_id["D-L4-03"], sub_aws)["traps_hit"]), 1)


if __name__ == "__main__":
    unittest.main()
