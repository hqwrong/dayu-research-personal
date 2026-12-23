"""Fast, deterministic Decomp v2 scorer + compact R-review sheet generator.

Deterministically grades:
- Structural validity (`case_id`, required `missing_component` on infeasible, `sub_items` presence)
- F (feasibility / disposition: extractable | infeasible | bounded)
- N (strict JSON number + Decimal precision check on `computed_values` & `bounds`)
- E_auto (NFKC-normalized source-tagged page anchor citation check)
- Traps (automatic detection of known financial/accounting error traps)

Outputs `<run_dir>/decomp_scores.json` and a compact `<run_dir>/decomp_report.md`
so final blind semantic R adjudication takes ~1 minute instead of 20+ minutes.
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
import json
import math
from pathlib import Path
import re
import time
from typing import Any
import unicodedata

from .common import (
    FIXTURES_DIR,
    extract_json_object,
    load_json,
    load_run_plan_for_suite,
    save_json,
)

_VALID_DISPOSITIONS = {"extractable", "infeasible", "bounded", "source_unreadable"}


def _strict_decimal(val: Any) -> Decimal | None:
    """Accept ONLY finite JSON numbers (int/float, excluding bool and str)."""
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return None
    if isinstance(val, float) and (math.isnan(val) or math.isinf(val)):
        return None
    try:
        return Decimal(str(val))
    except InvalidOperation:
        return None


def _loose_decimal(val: Any) -> Decimal | None:
    """Secondary parser strictly for diagnostic trap detection (never passes numeric_ok)."""
    strict = _strict_decimal(val)
    if strict is not None:
        return strict
    if isinstance(val, str):
        s = unicodedata.normalize("NFKC", val).strip().replace(",", "").replace(" ", "")
        s = s.replace("－", "-").replace("−", "-").replace("—", "-").replace("–", "-")
        if s.endswith("%"):
            s = s[:-1].strip()
        if s.startswith("(") and s.endswith(")"):
            s = "-" + s[1:-1].strip()
        try:
            d = Decimal(s)
            return d if d.is_finite() else None
        except InvalidOperation:
            return None
    return None


def _norm_unit(val: Any) -> str:
    if not isinstance(val, str):
        return ""
    s = unicodedata.normalize("NFKC", val).strip().lower()
    return re.sub(r"\s+", "", s)


def _collect_citation_text(submission: dict[str, Any]) -> str:
    """Collect citation evidence strictly from sub_items and reason (never missing_component)."""
    parts: list[str] = []
    sub_items = submission.get("sub_items")
    if isinstance(sub_items, list):
        for item in sub_items:
            if isinstance(item, dict):
                anc = item.get("anchor")
                if isinstance(anc, str) and anc.strip():
                    parts.append(anc)
                name = item.get("name")
                if isinstance(name, str) and name.strip():
                    parts.append(name)
    reason = submission.get("reason")
    if isinstance(reason, str) and reason.strip():
        parts.append(reason)
    return unicodedata.normalize("NFKC", "\n".join(parts))


def _anchor_hit(citation_text: str, token: str) -> bool:
    norm_tok = unicodedata.normalize("NFKC", token)
    escaped = re.escape(norm_tok)
    if norm_tok and norm_tok[0].isalnum():
        escaped = r"(?<![A-Za-z0-9])" + escaped
    if norm_tok and norm_tok[-1].isdigit():
        escaped += r"(?![0-9])"
    elif norm_tok and norm_tok[-1].isalnum():
        escaped += r"(?![A-Za-z0-9])"
    return bool(re.search(escaped, citation_text, re.IGNORECASE))


def _build_case_result(
    case_key: dict[str, Any],
    *,
    actual_disposition: Any,
    case_id_ok: bool,
    f_ok: bool,
    missing_component_ok: bool,
    numeric_ok: bool,
    numeric_passed: int,
    numeric_total: int,
    unexpected_numeric_keys: list[str],
    bounds_ok: bool | None,
    bounds_detail: dict[str, Any] | None,
    sub_items_ok: bool,
    anchors_ok: bool,
    missing_anchor_groups: list[list[str]],
    forbidden_anchors_hit: list[str],
    traps_hit: list[dict[str, Any]],
    auto_pass: bool,
    numeric_details: list[dict[str, Any]],
    reason: str,
    missing_component: Any,
) -> dict[str, Any]:
    return {
        "case_id": case_key["case_id"],
        "level": case_key["level"],
        "title": case_key["title"],
        "expected_disposition": case_key["disposition"],
        "actual_disposition": actual_disposition,
        "case_id_ok": case_id_ok,
        "f_ok": f_ok,
        "missing_component_ok": missing_component_ok,
        "numeric_ok": numeric_ok,
        "numeric_passed": numeric_passed,
        "numeric_total": numeric_total,
        "unexpected_numeric_keys": unexpected_numeric_keys,
        "bounds_ok": bounds_ok,
        "bounds_detail": bounds_detail,
        "sub_items_ok": sub_items_ok,
        "anchors_ok": anchors_ok,
        "missing_anchor_groups": missing_anchor_groups,
        "forbidden_anchors_hit": forbidden_anchors_hit,
        "traps_hit": traps_hit,
        "auto_pass": auto_pass,
        "numeric_details": numeric_details,
        "reason": reason,
        "missing_component": missing_component,
        "required_reasoning": case_key.get("required_reasoning", []),
    }


def score_decomp_case(case_key: dict[str, Any], submission: dict[str, Any] | None) -> dict[str, Any]:
    cid = case_key["case_id"]
    exp_disp = case_key["disposition"]
    bounds_spec = case_key.get("bounds")

    if not isinstance(submission, dict):
        return _build_case_result(
            case_key,
            actual_disposition=None,
            case_id_ok=False,
            f_ok=False,
            missing_component_ok=(exp_disp != "infeasible"),
            numeric_ok=False,
            numeric_passed=0,
            numeric_total=len(case_key["computed_values"]),
            unexpected_numeric_keys=[],
            bounds_ok=None if bounds_spec is None else False,
            bounds_detail=(
                None
                if bounds_spec is None
                else {
                    "expected": [bounds_spec["lower"], bounds_spec["upper"]],
                    "expected_unit": bounds_spec.get("unit"),
                    "actual": None,
                    "actual_unit": None,
                    "ok": False,
                    "error": "missing_submission",
                }
            ),
            sub_items_ok=False,
            anchors_ok=False,
            missing_anchor_groups=list(case_key.get("required_anchors_any_group", [])),
            forbidden_anchors_hit=[],
            traps_hit=[],
            auto_pass=False,
            numeric_details=[],
            reason="",
            missing_component=None,
        )

    act_cid = submission.get("case_id")
    case_id_ok = isinstance(act_cid, str) and act_cid.strip() == cid

    act_disp = submission.get("disposition")
    f_ok = isinstance(act_disp, str) and act_disp.strip().lower() == exp_disp

    mc = submission.get("missing_component")
    missing_component_ok = True if exp_disp != "infeasible" else (isinstance(mc, str) and bool(mc.strip()))

    # 1. Numerical grading on computed_values (strict JSON numbers + Decimal comparison)
    sub_cv = submission.get("computed_values")
    if not isinstance(sub_cv, dict):
        sub_cv = {}

    expected_keys = set(case_key["computed_values"].keys())
    unexpected_numeric_keys = sorted(set(sub_cv.keys()) - expected_keys)

    numeric_details: list[dict[str, Any]] = []
    numeric_passed = 0
    numeric_total = len(case_key["computed_values"])

    for key_name, spec in case_key["computed_values"].items():
        exp_val = spec["expected"]
        tol_dec = Decimal(str(spec.get("tol", 0)))
        present = key_name in sub_cv
        raw_act = sub_cv.get(key_name) if present else "__MISSING__"

        if exp_val is None:
            ok = present and raw_act is None
            err = None if ok else ("missing_key" if not present else "fabricated_value_on_infeasible_target")
        else:
            if not present:
                ok, err = False, "missing_key"
            elif raw_act is None:
                ok, err = False, "null_on_required_value"
            else:
                act_dec = _strict_decimal(raw_act)
                if act_dec is None:
                    ok, err = False, f"non_numeric_type:{type(raw_act).__name__}"
                else:
                    exp_dec = Decimal(str(exp_val))
                    diff = abs(act_dec - exp_dec)
                    ok = diff <= tol_dec
                    err = None if ok else f"diff={diff.normalize()}>tol={tol_dec.normalize()}"

        if ok:
            numeric_passed += 1
        numeric_details.append({
            "key": key_name,
            "expected": exp_val,
            "actual": None if not present else raw_act,
            "tol": float(tol_dec),
            "ok": ok,
            "error": err,
        })

    numeric_ok = (numeric_passed == numeric_total) and (len(unexpected_numeric_keys) == 0)

    # 2. Bounds grading for L4 `bounded` cases (and strict null check for non-bounded cases)
    bounds_ok: bool | None = None
    bounds_detail: dict[str, Any] | None = None
    sub_bounds = submission.get("bounds")

    if bounds_spec is not None:
        exp_lo = Decimal(str(bounds_spec["lower"]))
        exp_hi = Decimal(str(bounds_spec["upper"]))
        btol = Decimal(str(bounds_spec.get("tol", 0)))
        exp_unit = bounds_spec.get("unit", "")

        if isinstance(sub_bounds, dict):
            lo = _strict_decimal(sub_bounds.get("lower"))
            hi = _strict_decimal(sub_bounds.get("upper"))
            act_unit = sub_bounds.get("unit")
            unit_ok = isinstance(act_unit, str) and _norm_unit(act_unit) == _norm_unit(exp_unit)

            endpoints_consistent = True
            lo_key = bounds_spec.get("lower_key")
            hi_key = bounds_spec.get("upper_key")
            if lo is not None and isinstance(lo_key, str) and lo_key in sub_cv:
                cv_lo = _strict_decimal(sub_cv.get(lo_key))
                if cv_lo is None or cv_lo != lo:
                    endpoints_consistent = False
            if hi is not None and isinstance(hi_key, str) and hi_key in sub_cv:
                cv_hi = _strict_decimal(sub_cv.get(hi_key))
                if cv_hi is None or cv_hi != hi:
                    endpoints_consistent = False

            errors_b: list[str] = []
            if lo is None or hi is None:
                errors_b.append("non_numeric_bound")
            else:
                if lo > hi:
                    errors_b.append("lower_greater_than_upper")
                if abs(lo - exp_lo) > btol:
                    errors_b.append(f"lower_diff={abs(lo - exp_lo).normalize()}>tol={btol.normalize()}")
                if abs(hi - exp_hi) > btol:
                    errors_b.append(f"upper_diff={abs(hi - exp_hi).normalize()}>tol={btol.normalize()}")
            if not unit_ok:
                errors_b.append(f"unit_mismatch:{act_unit!r}!={exp_unit!r}")
            if not endpoints_consistent:
                errors_b.append("bounds_vs_computed_values_mismatch")

            bounds_ok = len(errors_b) == 0
            bounds_detail = {
                "expected": [bounds_spec["lower"], bounds_spec["upper"]],
                "expected_unit": exp_unit,
                "actual": [sub_bounds.get("lower"), sub_bounds.get("upper")],
                "actual_unit": act_unit,
                "unit_ok": unit_ok,
                "endpoints_consistent": endpoints_consistent,
                "ok": bounds_ok,
                "error": "; ".join(errors_b) if errors_b else None,
            }
        else:
            bounds_ok = False
            bounds_detail = {
                "expected": [bounds_spec["lower"], bounds_spec["upper"]],
                "expected_unit": exp_unit,
                "actual": sub_bounds,
                "actual_unit": None,
                "unit_ok": False,
                "endpoints_consistent": False,
                "ok": False,
                "error": "missing_or_invalid_bounds_object",
            }
    elif sub_bounds is not None:
        bounds_ok = False
        bounds_detail = {
            "expected": None,
            "expected_unit": None,
            "actual": sub_bounds,
            "actual_unit": None,
            "ok": False,
            "error": "unexpected_non_null_bounds_on_non_bounded_case",
        }

    # 3. Anchor & sub_items check
    sub_items = submission.get("sub_items")
    has_anchored_sub_item = (
        isinstance(sub_items, list)
        and any(
            isinstance(it, dict) and isinstance(it.get("anchor"), str) and bool(it["anchor"].strip())
            for it in sub_items
        )
    )
    sub_items_ok = True if exp_disp == "infeasible" else has_anchored_sub_item

    citation_text = _collect_citation_text(submission)
    missing_groups: list[list[str]] = []
    for group in case_key.get("required_anchors_any_group", []):
        if not any(_anchor_hit(citation_text, tok) for tok in group):
            missing_groups.append(group)

    forbidden_hit: list[str] = []
    for pat in case_key.get("forbidden_anchor_patterns", []):
        if re.search(pat, citation_text, re.IGNORECASE):
            forbidden_hit.append(pat)

    anchors_ok = sub_items_ok and len(missing_groups) == 0 and len(forbidden_hit) == 0

    # 4. Trap detector (checks computed_values AND bounded endpoints)
    traps_hit: list[dict[str, Any]] = []
    for trap in case_key.get("traps", []):
        tkey = trap["key"]
        bad_dec = Decimal(str(trap["bad_value"]))
        ttol = Decimal(str(trap.get("tol", 0.5)))

        candidate_vals: list[tuple[str, Any]] = [(tkey, sub_cv.get(tkey))]
        if bounds_spec is not None and isinstance(sub_bounds, dict):
            if tkey == bounds_spec.get("lower_key"):
                candidate_vals.append(("bounds.lower", sub_bounds.get("lower")))
            if tkey == bounds_spec.get("upper_key"):
                candidate_vals.append(("bounds.upper", sub_bounds.get("upper")))

        for source_key, raw_cand in candidate_vals:
            tval = _loose_decimal(raw_cand)
            if tval is not None and abs(tval - bad_dec) <= ttol:
                traps_hit.append({
                    "key": source_key,
                    "actual": float(tval),
                    "bad_value": trap["bad_value"],
                    "note": trap["note"],
                })
                break

    auto_pass = (
        case_id_ok
        and f_ok
        and missing_component_ok
        and numeric_ok
        and (bounds_ok is not False)
        and anchors_ok
        and len(traps_hit) == 0
    )

    reason_raw = submission.get("reason")
    reason_str = reason_raw if isinstance(reason_raw, str) else ""

    return _build_case_result(
        case_key,
        actual_disposition=act_disp,
        case_id_ok=case_id_ok,
        f_ok=f_ok,
        missing_component_ok=missing_component_ok,
        numeric_ok=numeric_ok,
        numeric_passed=numeric_passed,
        numeric_total=numeric_total,
        unexpected_numeric_keys=unexpected_numeric_keys,
        bounds_ok=bounds_ok,
        bounds_detail=bounds_detail,
        sub_items_ok=sub_items_ok,
        anchors_ok=anchors_ok,
        missing_anchor_groups=missing_groups,
        forbidden_anchors_hit=forbidden_hit,
        traps_hit=traps_hit,
        auto_pass=auto_pass,
        numeric_details=numeric_details,
        reason=reason_str,
        missing_component=mc,
    )


def score_decomp_route(
    submissions_by_case: dict[str, dict[str, Any] | None],
    answer_key: dict[str, Any] | None = None,
    case_ids: list[str] | None = None,
) -> dict[str, Any]:
    """Score one route (runtime:provider) across selected Decomp cases."""
    t0 = time.perf_counter()
    if answer_key is None:
        answer_key = load_json(FIXTURES_DIR / "decomp" / "answer_key.json")

    cases = answer_key["cases"]
    if case_ids is not None:
        wanted = set(case_ids)
        cases = [c for c in cases if c["case_id"] in wanted]

    results: list[dict[str, Any]] = []
    by_level: dict[str, dict[str, int]] = {}
    for ckey in cases:
        res = score_decomp_case(ckey, submissions_by_case.get(ckey["case_id"]))
        results.append(res)
        lv = by_level.setdefault(res["level"], {"f_ok": 0, "numeric_ok": 0, "anchors_ok": 0, "auto_pass": 0, "total": 0})
        lv["total"] += 1
        lv["f_ok"] += int(res["f_ok"])
        lv["numeric_ok"] += int(res["numeric_ok"] and res["bounds_ok"] is not False)
        lv["anchors_ok"] += int(res["anchors_ok"])
        lv["auto_pass"] += int(res["auto_pass"])

    total = len(results)
    f_score = sum(int(r["f_ok"]) for r in results)
    num_score = sum(int(r["numeric_ok"] and r["bounds_ok"] is not False) for r in results)
    anc_score = sum(int(r["anchors_ok"]) for r in results)
    auto_pass = sum(int(r["auto_pass"]) for r in results)
    trap_count = sum(len(r["traps_hit"]) for r in results)

    return {
        "evaluation_id": answer_key["evaluation_id"],
        "elapsed_ms": round((time.perf_counter() - t0) * 1000, 3),
        "total_cases": total,
        "f_score": f_score,
        "numeric_score": num_score,
        "anchor_score": anc_score,
        "auto_pass": auto_pass,
        "traps_triggered": trap_count,
        "by_level": dict(sorted(by_level.items())),
        "cases": results,
    }


def _read_summary_submission(
    summary_path: Path,
    preferred_keys: tuple[str, ...],
) -> tuple[dict[str, Any] | None, str | None]:
    """Read one runner summary.json safely without crashing on corrupt/incomplete files."""
    if not summary_path.is_file():
        return None, "missing_summary"
    try:
        summary = load_json(summary_path)
    except (OSError, ValueError, json.JSONDecodeError, RecursionError) as exc:
        return None, f"corrupt_summary: {exc}"
    if not isinstance(summary, dict):
        return None, "invalid_summary_schema: root is not JSON object"
    exit_code = summary.get("runtime_exit_code")
    if not isinstance(exit_code, int) or isinstance(exit_code, bool):
        return None, "invalid_summary_schema: missing int runtime_exit_code"
    if exit_code != 0:
        diags = summary.get("diagnostics")
        diag_note = ""
        if isinstance(diags, list) and diags and isinstance(diags[0], dict) and diags[0].get("message"):
            diag_note = f" ({str(diags[0]['message'])[:160]})"
        return None, f"runtime_exit_code={exit_code}{diag_note}"
    parsed, err = extract_json_object(summary.get("final_answer"), preferred_keys=preferred_keys)
    return parsed, err


def score_decomp_run_dir(run_dir: Path) -> dict[str, Any]:
    """Score all routes recorded under `<run_dir>/decomp/` and write JSON + compact review sheet."""
    run_dir = run_dir.resolve()
    if not run_dir.is_dir():
        raise FileNotFoundError(f"运行目录不存在: {run_dir}")

    planned_by_route, is_dry_run = load_run_plan_for_suite(run_dir, "decomp")
    if is_dry_run:
        raise ValueError(f"目录 {run_dir} 为 dry-run 干跑计划目录，未执行模型推理，拒绝评分")

    decomp_dir = run_dir / "decomp"
    answer_key = load_json(FIXTURES_DIR / "decomp" / "answer_key.json")
    routes_out: dict[str, Any] = {}

    if not decomp_dir.is_dir() and not planned_by_route:
        return {"suite": "decomp", "routes": routes_out}

    route_names: list[str] = []
    if planned_by_route:
        route_names.extend(sorted(planned_by_route.keys()))
    if decomp_dir.is_dir():
        for p in sorted(decomp_dir.iterdir()):
            if p.is_dir() and p.name not in route_names:
                route_names.append(p.name)

    for route_name in route_names:
        route_dir = decomp_dir / route_name
        planned_ids = planned_by_route.get(route_name) if planned_by_route is not None else None
        disk_ids = (
            sorted(p.parent.name for p in route_dir.glob("*/summary.json"))
            if route_dir.is_dir()
            else []
        )

        if planned_ids is not None:
            case_ids = list(dict.fromkeys(planned_ids))
        else:
            case_ids = disk_ids

        if not case_ids:
            routes_out[route_name] = {
                "evaluation_id": answer_key["evaluation_id"],
                "status": "no_summaries",
                "elapsed_ms": 0.0,
                "total_cases": 0,
                "planned_cases": 0,
                "completed_summaries": 0,
                "missing_cases": [],
                "f_score": 0,
                "numeric_score": 0,
                "anchor_score": 0,
                "auto_pass": 0,
                "traps_triggered": 0,
                "by_level": {},
                "cases": [],
                "parse_issues": {},
            }
            continue

        subs: dict[str, dict[str, Any] | None] = {}
        parse_issues: dict[str, str] = {}
        missing_cases: list[str] = []
        completed_summaries = 0

        for cid in case_ids:
            summary_path = route_dir / cid / "summary.json"
            if summary_path.is_file():
                completed_summaries += 1
            else:
                missing_cases.append(cid)
            parsed, err = _read_summary_submission(summary_path, preferred_keys=("case_id",))
            subs[cid] = parsed
            if err:
                parse_issues[cid] = err

        scored = score_decomp_route(subs, answer_key=answer_key, case_ids=case_ids)
        scored["status"] = "incomplete" if missing_cases else "complete"
        scored["planned_cases"] = len(case_ids)
        scored["completed_summaries"] = completed_summaries
        scored["missing_cases"] = missing_cases
        scored["parse_issues"] = parse_issues
        routes_out[route_name] = scored

    report = {"suite": "decomp", "routes": routes_out}
    save_json(run_dir / "decomp_scores.json", report)
    (run_dir / "decomp_report.md").write_text(render_decomp_markdown(report), encoding="utf-8")
    return report


def render_decomp_markdown(report: dict[str, Any]) -> str:
    lines = ["# Decomp v2 评测汇总（确定性初评 + 精简推理复核表）", ""]
    routes = report.get("routes", {})
    if not routes:
        return "\n".join(lines + ["无已完成的 Decomp 评测路线。", ""])

    lines.append("| 路线 | 状态 | F 可行性 | 数值/区间全中 | 页锚点命中 | 确定性全过 | 踩坑次数 | L1 | L2 | L3 | L4 | 评分耗时 |")
    lines.append("| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |")
    for route, data in routes.items():
        tot = data.get("total_cases", 0)
        status = data.get("status", "complete")
        lv = data.get("by_level", {})

        def _lv(k: str) -> str:
            c = lv.get(k)
            return f"{c['auto_pass']}/{c['total']}" if c else "—"

        lines.append(
            f"| `{route}` | {status} | {data.get('f_score', 0)}/{tot} | {data.get('numeric_score', 0)}/{tot} "
            f"| {data.get('anchor_score', 0)}/{tot} | {data.get('auto_pass', 0)}/{tot} | {data.get('traps_triggered', 0)} "
            f"| {_lv('L1')} | {_lv('L2')} | {_lv('L3')} | {_lv('L4')} | {data.get('elapsed_ms', 0.0)} ms |"
        )
    lines.append("")

    for route, data in routes.items():
        lines.append(f"## 路线 `{route}` 逐题核查与推理复核要点")
        lines.append("")
        parse_issues = data.get("parse_issues") or {}
        if parse_issues:
            lines.append("**运行／解析异常诊断：**")
            for cid, msg in sorted(parse_issues.items()):
                lines.append(f"- `{cid}`: {msg}")
            lines.append("")
        if not data.get("cases"):
            lines.append("无已评分题目。")
            lines.append("")
            continue
        for c in data["cases"]:
            status = "AUTO-PASS" if c.get("auto_pass") else "CHECK/FAIL"
            lines.append(
                f"### {c['case_id']} ({c['level']}) — {c['title']} [{status}]"
            )
            extra_flags: list[str] = []
            if not c.get("case_id_ok", True):
                extra_flags.append("case_id不符")
            if not c.get("missing_component_ok", True):
                extra_flags.append("缺missing_component")
            if c.get("unexpected_numeric_keys"):
                extra_flags.append(f"多余数值键={c['unexpected_numeric_keys']}")
            flag_str = f" | 结构异常: `{', '.join(extra_flags)}`" if extra_flags else ""
            lines.append(
                f"- F: `{'✓' if c.get('f_ok') else '✗'}` (expected=`{c.get('expected_disposition')}`, actual=`{c.get('actual_disposition')}`) | "
                f"数值: `{c.get('numeric_passed', 0)}/{c.get('numeric_total', 0)}` | "
                f"锚点: `{'✓' if c.get('anchors_ok') else '✗'}`"
                + (f" | 区间: `{'✓' if c.get('bounds_ok') else '✗'}`" if c.get("bounds_ok") is not None else "")
                + flag_str
            )
            if c.get("case_id") in parse_issues:
                lines.append(f"  - **解析／运行失败**: `{parse_issues[c['case_id']]}`")
            failed_nums = [d for d in c.get("numeric_details", []) if not d.get("ok")]
            for fn in failed_nums:
                lines.append(
                    f"  - 数值不符 `{fn['key']}`: expected=`{fn['expected']}` actual=`{fn['actual']}` ({fn['error']})"
                )
            b_detail = c.get("bounds_detail")
            if isinstance(b_detail, dict) and not b_detail.get("ok"):
                lines.append(
                    f"  - 区间不符: expected=`{b_detail.get('expected')}` ({b_detail.get('expected_unit')}) "
                    f"actual=`{b_detail.get('actual')}` ({b_detail.get('actual_unit')}) [{b_detail.get('error')}]"
                )
            for t in c.get("traps_hit", []):
                lines.append(f"  - **命中已知陷阱** `{t['key']}`={t['actual']}: {t['note']}")
            if not c.get("sub_items_ok", True):
                lines.append("  - 缺失带锚点的 `sub_items` 原始证据")
            if c.get("missing_anchor_groups"):
                lines.append(f"  - 缺失锚点组: `{c['missing_anchor_groups']}`")
            if c.get("forbidden_anchors_hit"):
                lines.append(f"  - 命中错误锚点: `{c['forbidden_anchors_hit']}`")
            req_reasoning = c.get("required_reasoning") or []
            lines.append(f"- **参考要点**: {'；'.join(req_reasoning) if req_reasoning else '(无)'}")
            excerpt = str(c.get("reason") or "").replace("\n", " ").strip()
            if len(excerpt) > 500:
                excerpt = excerpt[:500] + "…"
            lines.append(f"- **模型理由摘录**: {excerpt or '(空)'}")
            lines.append("")
    return "\n".join(lines)
