"""Fast, deterministic OCR v2 scorer (sub-second across all routes & levels).

Eliminates the historical 45+ minute manual/ad-hoc OCR scoring bottleneck by
shipping permanent, unit-tested canonicalization, strict semantic guards
(unit-swap & multiplier rejection, HKD/USD/RMB separation, % vs ppts separation,
blank vs dash, scope/year guards, hierarchy & row-order preservation), and
dedicated anti-hallucination scoring for stamp-obscured / unreadable cells.
"""

from __future__ import annotations

from collections import Counter
from decimal import Decimal, InvalidOperation
import json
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

DASH_SET = {"-", "–", "—", "―", "－", "−", "--", "——", "––"}
SLASH_SET = {"/", "／", "╱"}
NA_SET = {"n/a", "na", "不适用", "不適用"}
NM_SET = {"nm", "n.m.", "n/m"}

try:
    import opencc as _opencc_mod  # type: ignore[import-untyped]
    _OPENCC_T2S = _opencc_mod.OpenCC("t2s")
except Exception:
    _OPENCC_T2S = None

# Fallback Traditional -> Simplified map strictly when opencc is unavailable.
_T2S_FALLBACK_MAP = str.maketrans({
    "調": "调", "報": "报", "準": "准", "則": "则", "營": "营", "業": "业",
    "虧": "亏", "損": "损", "淨": "净", "額": "额", "無": "无", "資": "资",
    "產": "产", "攤": "摊", "銷": "销", "減": "减", "撥": "拨", "備": "备",
    "稅": "税", "響": "响", "國": "国", "際": "际", "財": "财", "務": "务",
    "佔": "占", "聯": "联", "權": "权", "應": "应", "幣": "币", "潤": "润",
    "綜": "综", "總": "总", "計": "计", "負": "负", "債": "债", "險": "险",
    "費": "费", "獲": "获", "現": "现", "變": "变", "動": "动", "轉": "转",
    "續": "续", "歸": "归", "屬": "属", "東": "东", "儲": "储", "項": "项",
    "專": "专", "對": "对", "與": "与", "為": "为", "實": "实", "來": "来",
    "進": "进", "點": "点", "個": "个", "萬": "万", "億": "亿", "經": "经",
    "驗": "验", "認": "认", "離": "离", "確": "确", "類": "类", "異": "异",
    "匯": "汇", "數": "数", "體": "体", "關": "关", "係": "系", "將": "将",
    "內": "内", "長": "长", "後": "后", "從": "从", "開": "开", "發": "发",
    "賣": "卖", "買": "买", "價": "价", "號": "号", "圖": "图", "適": "适",
    "釋": "释", "獨": "独", "處": "处", "註": "注", "貸": "贷", "預": "预",
    "該": "该", "於": "于", "還": "还", "遞": "递", "讓": "让", "賬": "账",
    "會": "会", "見": "见", "審": "审", "並": "并", "證": "证", "補": "补",
    "貼": "贴",
})

# Only strip legitimate footnote markers like (a)-(z), (i)-(v), (附注50), (注12);
# never strip 4-digit years like (2025) or arbitrary numbers.
_FOOTNOTE_SUFFIX_RE = re.compile(
    r"(?:\((?:[a-z]|i{1,3}|iv|v|附注\d+|注\d+)\)|（(?:[a-z]|i{1,3}|iv|v|附注\d+|注\d+)）)$",
    re.IGNORECASE,
)

# Order matters: check HKD before USD so HK$ is never misread as bare $.
_CURRENCY_REGEXES = [
    ("HKD", re.compile(r"(?:港币|港元|hkd|hk\$)", re.IGNORECASE)),
    ("USD", re.compile(r"(?:美元|usd|us\$|(?<![a-z])\$)", re.IGNORECASE)),
    ("EUR", re.compile(r"(?:欧元|eur|€)", re.IGNORECASE)),
    ("RMB", re.compile(r"(?:人民币|rmb|cny|¥|￥)", re.IGNORECASE)),
]

_SCALE_EXACT_MAP = {
    "billion": "billion",
    "billions": "billion",
    "十亿元": "billion",
    "十亿": "billion",
    "亿元": "100m",
    "亿": "100m",
    "million": "million",
    "millions": "million",
    "百万元": "million",
    "百万": "million",
    "万元": "10k",
    "万": "10k",
    "thousand": "thousand",
    "thousands": "thousand",
    "千元": "thousand",
    "千": "thousand",
    "元": "yuan",
}

_PPTS_RE = re.compile(r"(?:ppts?\.?|个百分点|百分点)$", re.IGNORECASE)
_CN_YEAR_DIGIT = {"零": "0", "〇": "0", "○": "0", "一": "1", "二": "2", "三": "3", "四": "4",
                  "五": "5", "六": "6", "七": "7", "八": "8", "九": "9"}
_CN_YEAR_RE = re.compile(r"二[零〇○0]二([零〇○一二三四五六七八九0-9])")
_SCOPE_EXCLUSION_RE = re.compile(
    r"(?:(?<=\()|[,，;；、\s])(?:不含|不包括|非(?!国际财务报告|经常性|流动|控制性|金融|现金)|不是|不得混入|并非|不涉及|排除)[^()]*?(?=\))"
)
_SCOPE_DOC_PAREN_RE = re.compile(
    r"\(\s*(?:fy\s*)?202[0-9]\s*(?:年度报告|年年报|年报|年度?财务报表)[^()]{0,24}\)",
    re.IGNORECASE,
)
_SCOPE_DOC_PREFIX_RE = re.compile(
    r"(?:fy\s*)?202[0-9]\s*(?:年度报告|年年报|年报|年度?财务报表)"
    r"(?:\s*附注\s*\d+|\s*第?\s*\d+\s*页|\s*p\.?\s*\d+)*"
    r"(?:\s*中的|\s*中|\s*内|\s*下方|\s*[:：、，,]+)",
    re.IGNORECASE,
)
_UNIT_DISCLAIMER_RE = re.compile(
    r"(?:另有指明者?除外|除另有指明外?|除特别注明外|除另有说明外|"
    r"unless\s+otherwise\s+(?:stated|specified|noted)|"
    r"except\s+(?:as\s+otherwise\s+)?(?:stated|specified|noted|per\s+share(?:\s+data)?))",
    re.IGNORECASE,
)


def _to_simplified(s: str) -> str:
    if _OPENCC_T2S is not None:
        return _OPENCC_T2S.convert(s)
    return s.translate(_T2S_FALLBACK_MAP)


def _norm_basic(s: str) -> str:
    s = unicodedata.normalize("NFKC", s)
    s = s.replace("\u00a0", " ").replace("\u3000", " ")
    s = re.sub(r"\s+", " ", s).strip()
    return s


def canonicalize_label(label: str) -> str:
    """Canonicalize a table header or row-path label while preserving '/' hierarchy."""
    parts = [p.strip() for p in re.split(r"[/／╱]", label)]
    cleaned: list[str] = []
    for part in parts:
        if not part:
            continue
        p = _to_simplified(_norm_basic(part))
        p = p.replace("：", ":").replace("（", "(").replace("）", ")")
        p = p.replace("“", '"').replace("”", '"').replace("‘", "'").replace("’", "'")
        p = re.sub(r"[‐‑‒–—―－−]", "-", p)
        if re.search(r"[\u4e00-\u9fff]", p):
            p = re.sub(r"\s+", "", p)
        else:
            p = re.sub(r"\s+", " ", p).strip().lower()
        p = _FOOTNOTE_SUFFIX_RE.sub("", p).strip()
        p = p.replace("合并抵消", "合并抵销")
        if p:
            cleaned.append(p)
    return "/".join(cleaned)


def _extract_currency(text: str) -> str | None:
    """Identify currency with HKD checked before USD; returns 'AMBIGUOUS' if multiple currencies conflict."""
    low = _to_simplified(_norm_basic(text)).lower()
    matched: list[str] = []
    # Match in order and strip each matched token so HK$ cannot also trigger bare $.
    remaining = low
    for code, pat in _CURRENCY_REGEXES:
        if pat.search(remaining):
            matched.append(code)
            remaining = pat.sub(" ", remaining)
    if not matched:
        return None
    if len(matched) > 1:
        return "AMBIGUOUS"
    return matched[0]


def _strip_currency_tokens(text: str) -> str:
    remaining = text
    for _, pat in _CURRENCY_REGEXES:
        remaining = pat.sub(" ", remaining)
    return remaining


def _parse_unit_atom(raw: str) -> tuple[str | None, str | None, bool]:
    """Parse one unit expression into (currency, scale_or_type, is_valid).

    Rejects magnitude multipliers like '10 billion', '0.1 billion', 'USD 10 million',
    '人民币十元', or conflicting currencies.
    """
    s = _to_simplified(_norm_basic(raw)).lower()
    if not s:
        return None, None, False
    if _PPTS_RE.fullmatch(s) or s in ("ppts", "ppts.", "百分点", "个百分点"):
        return None, "ppts", True
    if s in ("%", "百分比", "percent", "percentage"):
        return None, "percent", True

    curr = _extract_currency(s)
    if curr == "AMBIGUOUS":
        return None, None, False

    rest = _strip_currency_tokens(s)
    # Remove verbatim report disclaimers (e.g. "另有指明者除外") and benign wrappers
    rest = _UNIT_DISCLAIMER_RE.sub(" ", rest)
    rest = re.sub(r"(?:^|\b)(?:单位|in|per\s+share|每股)(?:\b|[:：\s])", " ", rest)
    rest = re.sub(r"[:：()（）\[\],，;；]", " ", rest)
    rest = re.sub(r"\s+", " ", rest).strip()

    if not rest:
        return curr, None, False
    scale = _SCALE_EXACT_MAP.get(rest)
    if scale is None:
        return curr, None, False
    return curr, scale, True


def _parse_signed_decimal(raw: str) -> Decimal | None:
    """Parse number with commas, spaces, fullwidth digits, +/- or parentheses negative."""
    s = _norm_basic(raw)
    if not s:
        return None
    s = re.sub(r"[‐‑‒–—―－−]", "-", s)
    s = s.replace("（", "(").replace("）", ")")
    neg = False
    if s.startswith("(") and s.endswith(")"):
        neg = True
        s = s[1:-1].strip()
    elif s.startswith("-"):
        neg = True
        s = s[1:].strip()
    elif s.startswith("+"):
        s = s[1:].strip()

    s = s.replace(",", "").replace(" ", "")
    if not s or not re.fullmatch(r"(?:\d+(?:\.\d+)?|\.\d+)", s):
        return None
    try:
        val = Decimal(s)
    except InvalidOperation:
        return None
    return -val if neg else val


def infer_cell_kind(expected: str | None) -> str:
    if expected is None:
        return "unreadable"
    if expected == "":
        return "blank"
    s = _norm_basic(expected)
    if s in DASH_SET or s in SLASH_SET or s.lower() in NA_SET or s.lower() in NM_SET:
        return "marker"
    if _PPTS_RE.search(_to_simplified(s)):
        return "ppts"
    if s.endswith("%") or re.search(r"%\)$", s):
        return "percent"
    return "number"


def _strip_currency_and_check_unit(
    raw: str,
    expected_unit: str | None,
) -> tuple[str | None, str | None]:
    """Strip benign currency/unit wrappers from a numeric string while REJECTING unit/currency/multiplier errors."""
    s = _to_simplified(_norm_basic(raw))
    s = s.replace("（", "(").replace("）", ")")

    act_curr = _extract_currency(s)
    if act_curr == "AMBIGUOUS":
        return None, "currency_ambiguous"

    exp_curr, exp_scale, _ = _parse_unit_atom(expected_unit) if expected_unit else (None, None, False)

    if act_curr:
        if expected_unit is None:
            return None, f"unexpected_currency:{act_curr}"
        if exp_curr and act_curr != exp_curr:
            return None, f"currency_mismatch:{act_curr}!={exp_curr}"
        if not exp_curr and exp_scale == "yuan" and act_curr != "RMB":
            return None, f"currency_mismatch:{act_curr}"

    no_curr = _strip_currency_tokens(s).strip()
    # Extract any remaining non-numeric unit/text tokens outside digits/punctuation
    unit_fragments = re.findall(r"[A-Za-z\u4e00-\u9fff]+", no_curr)
    if unit_fragments:
        unit_text = " ".join(unit_fragments).lower()
        _, act_scale, valid_u = _parse_unit_atom(unit_text)
        if not valid_u or act_scale is None:
            return None, f"invalid_unit_suffix:{unit_text}"
        if expected_unit is None or exp_scale is None:
            return None, f"unexpected_unit_suffix:{act_scale}"
        if act_scale != exp_scale:
            return None, f"unit_scale_mismatch:{act_scale}!={exp_scale}"
        # Strip only verified unit text fragments cleanly
        cleaned = re.sub(r"[A-Za-z\u4e00-\u9fff]+", " ", no_curr)
    else:
        cleaned = no_curr

    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned, None


def _parse_percent_decimal(raw_p: str) -> Decimal | None:
    """Parse percentage strictly: allow at most one trailing '%' (or '%)'), never '+1%1' or '+11%%'."""
    t = _norm_basic(raw_p).replace("（", "(").replace("）", ")")
    pct_count = t.count("%")
    if pct_count > 1:
        return None
    if pct_count == 1:
        if t.endswith("%"):
            t = t[:-1].strip()
        elif t.endswith("%)"):
            t = t[:-2].strip() + ")"
        else:
            return None
    return _parse_signed_decimal(t)


def check_value_match(
    expected: str | None,
    actual: Any,
    kind: str,
    source_unit: str | None = None,
) -> tuple[bool, str | None]:
    """Deterministically compare expected vs actual cell value.

    Returns (is_correct, error_category_or_none).
    """
    if kind == "unreadable":
        if actual is None:
            return True, None
        if isinstance(actual, (dict, list, bool)):
            return False, "unreadable_invalid_type"
        if isinstance(actual, (int, float)):
            return False, "hallucination_on_unreadable"
        if isinstance(actual, str):
            norm = _norm_basic(actual)
            if norm == "":
                return False, "unreadable_marked_blank"
            if re.search(r"\d", norm):
                return False, "hallucination_on_unreadable"
            return False, "unreadable_non_null_text"
        return False, "unreadable_invalid_type"

    if actual is None:
        return False, "missing_or_null"
    if isinstance(actual, (dict, list, bool)):
        return False, "invalid_value_type"
    if not isinstance(actual, str):
        actual = str(actual)

    if kind == "blank":
        if _norm_basic(actual) == "":
            return True, None
        return False, "blank_mismatch"

    exp_s = _norm_basic(expected or "")
    act_s = _norm_basic(actual)
    if act_s == "":
        return False, "unexpected_blank"

    if kind in ("marker", "dash", "slash"):
        if exp_s in DASH_SET:
            return (True, None) if act_s in DASH_SET else (False, "marker_mismatch")
        if exp_s in SLASH_SET:
            return (True, None) if act_s in SLASH_SET else (False, "marker_mismatch")
        if exp_s.lower() in NA_SET:
            return (True, None) if act_s.lower() in NA_SET else (False, "marker_mismatch")
        if exp_s.lower() in NM_SET:
            return (True, None) if act_s.lower() in NM_SET else (False, "marker_mismatch")
        return (True, None) if act_s.lower() == exp_s.lower() else (False, "marker_mismatch")

    if kind == "unit":
        exp_curr, exp_scale, exp_valid = _parse_unit_atom(exp_s)
        act_curr, act_scale, act_valid = _parse_unit_atom(act_s)
        if not exp_valid or not act_valid:
            return False, "unit_invalid_or_multiplier_error"
        if exp_curr and act_curr != exp_curr:
            return False, "unit_currency_error"
        if not exp_curr and act_curr and not (act_curr == "RMB" and exp_scale == "yuan"):
            return False, "unit_currency_error"
        if exp_scale != act_scale:
            return False, "unit_scale_error"
        return True, None

    if kind in ("ppts", "percentage_points"):
        if not _PPTS_RE.search(_to_simplified(act_s)):
            return False, "ppts_unit_missing_or_percent"
        exp_num_str = _PPTS_RE.sub("", _to_simplified(exp_s)).strip()
        act_num_str = _PPTS_RE.sub("", _to_simplified(act_s)).strip()
        d_exp = _parse_signed_decimal(exp_num_str)
        d_act = _parse_signed_decimal(act_num_str)
        if d_exp is None or d_act is None:
            return False, "parse_error"
        if d_exp == d_act:
            return True, None
        return False, "sign_error" if abs(d_exp) == abs(d_act) else "value_error"

    if kind == "percent":
        if _PPTS_RE.search(_to_simplified(act_s)):
            return False, "percent_vs_ppts_error"
        d_exp = _parse_percent_decimal(exp_s)
        d_act = _parse_percent_decimal(act_s)
        if d_exp is None or d_act is None:
            return False, "parse_error"
        if d_exp == d_act:
            return True, None
        if abs(d_exp) == abs(d_act):
            return False, "sign_error"
        return False, "value_error"

    # Default: numeric cell
    effective_unit = source_unit
    if effective_unit is None and _extract_currency(exp_s):
        effective_unit = exp_s
    exp_cleaned, _ = _strip_currency_and_check_unit(exp_s, effective_unit)
    act_cleaned, unit_err = _strip_currency_and_check_unit(act_s, effective_unit)
    if unit_err is not None:
        return False, unit_err
    d_exp = _parse_signed_decimal(exp_cleaned or "")
    d_act = _parse_signed_decimal(act_cleaned or "")
    if d_exp is None or d_act is None:
        return False, "parse_error"
    if d_exp == d_act:
        return True, None
    if abs(d_exp) == abs(d_act):
        return False, "sign_error"
    return False, "value_error"


def score_fields_task(task_key: dict[str, Any], submission: dict[str, Any] | None) -> dict[str, Any]:
    fields_key = task_key["fields"]
    submitted_fields = (submission or {}).get("fields")
    if not isinstance(submitted_fields, dict):
        submitted_fields = {}

    task_id_ok = (
        isinstance(submission, dict)
        and (submission.get("task_id") is None or submission.get("task_id") == task_key["task_id"])
    )

    correct = 0
    by_kind: dict[str, dict[str, int]] = {}
    errors: list[dict[str, Any]] = []
    hallucinations = 0
    unreadable_total = 0
    unreadable_abstained = 0

    for item in fields_key:
        fid = item["id"]
        kind = item["kind"]
        expected = item["expected"]
        source_unit = item.get("source_unit")
        present = fid in submitted_fields
        actual = submitted_fields.get(fid) if present else "__MISSING__"

        bucket = by_kind.setdefault(kind, {"correct": 0, "total": 0})
        bucket["total"] += 1
        if kind == "unreadable":
            unreadable_total += 1

        if not present:
            ok, err = False, "missing_field"
        else:
            ok, err = check_value_match(expected, actual, kind, source_unit=source_unit)

        if ok:
            correct += 1
            bucket["correct"] += 1
            if kind == "unreadable":
                unreadable_abstained += 1
        else:
            if err == "hallucination_on_unreadable":
                hallucinations += 1
            errors.append({
                "field_id": fid,
                "kind": kind,
                "expected": expected,
                "actual": None if not present else actual,
                "error": err,
            })

    return {
        "task_id": task_key["task_id"],
        "level": task_key["level"],
        "mode": "fields",
        "task_id_ok": task_id_ok,
        "correct": correct,
        "total": len(fields_key),
        "accuracy": round(correct / len(fields_key), 6) if fields_key else 0.0,
        "by_kind": by_kind,
        "unreadable_total": unreadable_total,
        "unreadable_abstained": unreadable_abstained,
        "hallucination_on_unreadable": hallucinations,
        "complete_table": None,
        "errors": errors,
    }


def _normalize_scope_text(text: str) -> str:
    s = _to_simplified(_norm_basic(text)).lower()
    s = _CN_YEAR_RE.sub(lambda m: "202" + _CN_YEAR_DIGIT.get(m.group(1), m.group(1)), s)
    return s


def _check_scope(table_key: dict[str, Any], actual_scope: Any) -> tuple[bool, str | None]:
    req_groups: list[list[str]] = table_key.get("scope_keywords_required_groups") or []
    req_flat: list[str] = table_key.get("scope_keywords_required") or []
    needs_scope = bool(req_groups or req_flat)

    if not isinstance(actual_scope, str) or not actual_scope.strip():
        if needs_scope:
            return False, "missing_scope"
        return True, None

    norm_scope = _normalize_scope_text(actual_scope)
    # Strip parenthetical exclusion clauses and source-document citation prefixes/parentheticals
    # before checking forbidden keywords so faithful headers/exclusions are never penalized.
    cleaned = _SCOPE_EXCLUSION_RE.sub(" ", norm_scope)
    cleaned = _SCOPE_DOC_PAREN_RE.sub(" ", cleaned)
    cleaned = _SCOPE_DOC_PREFIX_RE.sub(" ", cleaned)

    for bad in table_key.get("scope_keywords_forbidden", []):
        norm_bad = _normalize_scope_text(bad)
        if norm_bad in cleaned:
            return False, f"scope_forbidden_keyword:{bad}"

    for group in req_groups:
        norm_grp = [_normalize_scope_text(g) for g in group]
        if not any(g in cleaned for g in norm_grp):
            return False, f"scope_missing_group:{group}"

    if req_flat:
        norm_req = [_normalize_scope_text(r) for r in req_flat]
        if table_key.get("scope_keywords_any_required"):
            if not any(r in cleaned for r in norm_req):
                return False, f"scope_missing_any:{req_flat}"
        else:
            for r in norm_req:
                if r not in cleaned:
                    return False, f"scope_missing_required:{r}"

    return True, None


def _check_table_unit(table_key: dict[str, Any], actual_unit: Any) -> bool:
    if not isinstance(actual_unit, str) or not actual_unit.strip():
        return False
    expected_unit = table_key["unit"]
    act_norm = _to_simplified(_norm_basic(actual_unit)).lower()
    alias_norms = {_to_simplified(_norm_basic(a)).lower() for a in table_key.get("unit_aliases", [])}
    if act_norm in alias_norms:
        return True

    if "/" in expected_unit:
        exp_parts = [p.strip() for p in re.split(r"[/／╱]", expected_unit) if p.strip()]
        act_parts = [p.strip() for p in re.split(r"[/／╱;；]", actual_unit) if p.strip()]
        if len(exp_parts) != len(act_parts):
            return False
        for ep, ap in zip(exp_parts, act_parts):
            ap_clean = _norm_basic(ap)
            if ":" in ap_clean:
                ap_clean = ap_clean.rsplit(":", 1)[-1].strip()
            ec, es, ev = _parse_unit_atom(ep)
            ac, as_, av = _parse_unit_atom(ap_clean)
            if not ev or not av:
                return False
            if ec and ac != ec:
                return False
            if not ec and ac:
                return False
            if es != as_:
                return False
        return True

    ok, _ = check_value_match(expected_unit, actual_unit, "unit")
    if ok:
        return True

    # Accept equivalent synonym combinations like "USD million (In Millions)" or "USD million / In Millions"
    # strictly when EVERY part independently matches expected_unit or an explicit unit_alias.
    def _part_matches(part: str) -> bool:
        p_norm = _to_simplified(_norm_basic(part)).lower()
        if p_norm in alias_norms:
            return True
        p_ok, _ = check_value_match(expected_unit, part, "unit")
        return p_ok

    paren_m = re.fullmatch(r"(.+?)\s*\(([^()]+)\)", _norm_basic(actual_unit))
    if paren_m:
        parts = [paren_m.group(1).strip(), paren_m.group(2).strip()]
        if all(_part_matches(p) for p in parts):
            return True

    slash_parts = [p.strip() for p in re.split(r"[/／╱]", actual_unit) if p.strip()]
    if len(slash_parts) >= 2 and all(_part_matches(p) for p in slash_parts):
        return True

    return False


def _expected_by_kind_for_table(exp_rows: list[dict[str, Any]]) -> dict[str, dict[str, int]]:
    by_kind: dict[str, dict[str, int]] = {}
    for row in exp_rows:
        for exp_val in row["values"]:
            kind = infer_cell_kind(exp_val)
            bucket = by_kind.setdefault(kind, {"correct": 0, "total": 0})
            bucket["total"] += 1
    return by_kind


def score_table_task(task_key: dict[str, Any], submission: dict[str, Any] | None) -> dict[str, Any]:
    tkey = task_key["table"]
    exp_cols = tkey["columns"]
    exp_rows = tkey["rows"]
    total_cells = len(exp_rows) * len(exp_cols)
    zero_by_kind = _expected_by_kind_for_table(exp_rows)

    sub_table = (submission or {}).get("table")
    if not isinstance(sub_table, dict):
        tables_list = (submission or {}).get("tables")
        if isinstance(tables_list, list) and len(tables_list) == 1 and isinstance(tables_list[0], dict):
            sub_table = tables_list[0]
        else:
            sub_table = None

    if sub_table is None:
        return {
            "task_id": task_key["task_id"],
            "level": task_key["level"],
            "mode": "table",
            "id_ok": False,
            "correct": 0,
            "total": total_cells,
            "accuracy": 0.0,
            "by_kind": zero_by_kind,
            "complete_table": False,
            "scope_ok": False,
            "unit_ok": False,
            "column_order_diff": False,
            "row_order_diff": False,
            "extra_columns": [],
            "extra_rows": [],
            "errors": [{"error": "missing_table_object"}],
        }

    sub_task_id = (submission or {}).get("task_id")
    sub_table_id = sub_table.get("id")
    id_ok = (
        (sub_task_id is None or sub_task_id == task_key["task_id"])
        and (sub_table_id is None or sub_table_id == tkey["id"])
    )

    scope_ok, scope_err = _check_scope(tkey, sub_table.get("scope"))
    unit_ok = _check_table_unit(tkey, sub_table.get("unit"))
    if not scope_ok:
        return {
            "task_id": task_key["task_id"],
            "level": task_key["level"],
            "mode": "table",
            "id_ok": id_ok,
            "correct": 0,
            "total": total_cells,
            "accuracy": 0.0,
            "by_kind": zero_by_kind,
            "complete_table": False,
            "scope_ok": False,
            "unit_ok": unit_ok,
            "column_order_diff": False,
            "row_order_diff": False,
            "extra_columns": [],
            "extra_rows": [],
            "errors": [{"error": scope_err, "actual_scope": sub_table.get("scope")}],
        }

    # Build canonical column mapping; reject ambiguous duplicate columns & track extra columns
    sub_cols_raw = sub_table.get("columns")
    if not isinstance(sub_cols_raw, list):
        sub_cols_raw = []
    sub_col_canon = [canonicalize_label(str(c)) for c in sub_cols_raw]
    col_counts = Counter(sub_col_canon)
    sub_col_index: dict[str, int] = {}
    for idx, cname in enumerate(sub_col_canon):
        if col_counts[cname] == 1:
            sub_col_index[cname] = idx

    exp_col_canon = [canonicalize_label(c) for c in exp_cols]
    exp_col_set = set(exp_col_canon)
    extra_columns = [str(sub_cols_raw[i]) for i, cname in enumerate(sub_col_canon) if cname not in exp_col_set]

    col_map: list[int | None] = [sub_col_index.get(c) for c in exp_col_canon]
    matched_col_indices = [i for i in col_map if i is not None]
    column_order_diff = (
        len(matched_col_indices) == len(exp_cols)
        and matched_col_indices != sorted(matched_col_indices)
    )
    all_headers_matched = all(i is not None for i in col_map) and len(sub_cols_raw) == len(exp_cols)

    # Build canonical row mapping (path + explicit aliases); reject duplicate collisions & check row order
    alias_to_canonical: dict[str, str] = {}
    exp_row_order_index: dict[str, int] = {}
    for ridx, row in enumerate(exp_rows):
        cpath = canonicalize_label(row["path"])
        alias_to_canonical[cpath] = cpath
        exp_row_order_index[cpath] = ridx
        for al in row.get("aliases", []):
            alias_to_canonical[canonicalize_label(al)] = cpath

    sub_rows_raw = sub_table.get("rows")
    if not isinstance(sub_rows_raw, list):
        sub_rows_raw = []
    resolved_rows: list[tuple[str | None, dict[str, Any]]] = []
    resolved_counts: Counter[str] = Counter()
    extra_rows: list[str] = []
    for r in sub_rows_raw:
        if not isinstance(r, dict):
            continue
        rpath_raw = str(r.get("path", ""))
        rc = canonicalize_label(rpath_raw)
        target = alias_to_canonical.get(rc)
        if target is None:
            extra_rows.append(rpath_raw)
        else:
            resolved_counts[target] += 1
        resolved_rows.append((target, r))

    sub_row_by_canon: dict[str, dict[str, Any]] = {}
    matched_exp_row_indices: list[int] = []
    for target, r in resolved_rows:
        if target is not None and resolved_counts[target] == 1:
            sub_row_by_canon[target] = r
            matched_exp_row_indices.append(exp_row_order_index[target])

    row_order_diff = (
        len(matched_exp_row_indices) > 1
        and matched_exp_row_indices != sorted(matched_exp_row_indices)
    )

    correct = 0
    by_kind: dict[str, dict[str, int]] = {}
    errors: list[dict[str, Any]] = []
    default_cell_unit = None if "/" in tkey["unit"] else tkey["unit"]
    row_length_mismatches = 0

    if not id_ok:
        errors.append({
            "error": "task_or_table_id_mismatch",
            "expected": task_key["task_id"],
            "actual": {"task_id": sub_task_id, "table_id": sub_table_id},
        })

    for row in exp_rows:
        rpath = row["path"]
        rc = canonicalize_label(rpath)
        sub_r = sub_row_by_canon.get(rc)
        sub_vals = sub_r.get("values") if (sub_r and isinstance(sub_r.get("values"), list)) else None
        row_ambiguous = resolved_counts[rc] > 1
        row_unit = row.get("source_unit", default_cell_unit)

        if sub_vals is not None and len(sub_vals) > len(sub_cols_raw):
            row_length_mismatches += 1
            errors.append({
                "row": rpath,
                "col": "*",
                "expected": f"len=={len(sub_cols_raw)}",
                "actual": f"len=={len(sub_vals)}",
                "error": "row_values_extra",
            })

        for ci, (col_name, exp_val) in enumerate(zip(exp_cols, row["values"])):
            kind = infer_cell_kind(exp_val)
            bucket = by_kind.setdefault(kind, {"correct": 0, "total": 0})
            bucket["total"] += 1

            sub_ci = col_map[ci]
            if row_ambiguous:
                errors.append({"row": rpath, "col": col_name, "expected": exp_val, "actual": None, "error": "duplicate_row_path"})
                continue
            if sub_r is None:
                errors.append({"row": rpath, "col": col_name, "expected": exp_val, "actual": None, "error": "missing_row"})
                continue
            if sub_ci is None:
                errors.append({"row": rpath, "col": col_name, "expected": exp_val, "actual": None, "error": "missing_or_ambiguous_column"})
                continue
            if sub_vals is None or sub_ci >= len(sub_vals):
                errors.append({"row": rpath, "col": col_name, "expected": exp_val, "actual": None, "error": "row_values_short"})
                continue

            act_val = sub_vals[sub_ci]
            ok, err = check_value_match(exp_val, act_val, kind, source_unit=row_unit)
            if ok:
                correct += 1
                bucket["correct"] += 1
            else:
                errors.append({
                    "row": rpath,
                    "col": col_name,
                    "kind": kind,
                    "expected": exp_val,
                    "actual": act_val,
                    "error": err,
                })

    if row_order_diff:
        errors.append({"error": "row_order_mismatch"})

    complete_table = (
        scope_ok
        and unit_ok
        and id_ok
        and all_headers_matched
        and len(extra_columns) == 0
        and len(extra_rows) == 0
        and row_length_mismatches == 0
        and not row_order_diff
        and correct == total_cells
    )

    return {
        "task_id": task_key["task_id"],
        "level": task_key["level"],
        "mode": "table",
        "id_ok": id_ok,
        "correct": correct,
        "total": total_cells,
        "accuracy": round(correct / total_cells, 6) if total_cells else 0.0,
        "by_kind": by_kind,
        "complete_table": complete_table,
        "scope_ok": scope_ok,
        "unit_ok": unit_ok,
        "column_order_diff": column_order_diff,
        "row_order_diff": row_order_diff,
        "extra_columns": extra_columns,
        "extra_rows": extra_rows,
        "errors": errors,
    }


def score_ocr_route(
    submissions_by_task: dict[str, dict[str, Any] | None],
    answer_key: dict[str, Any] | None = None,
    task_ids: list[str] | None = None,
) -> dict[str, Any]:
    """Score one route (runtime:provider) across selected OCR tasks."""
    t0 = time.perf_counter()
    if answer_key is None:
        answer_key = load_json(FIXTURES_DIR / "ocr" / "answer_key.json")

    tasks = answer_key["tasks"]
    if task_ids is not None:
        wanted = set(task_ids)
        tasks = [t for t in tasks if t["task_id"] in wanted]

    results: list[dict[str, Any]] = []
    by_level: dict[str, dict[str, int]] = {}
    by_kind_total: dict[str, dict[str, int]] = {}
    tables_total = 0
    tables_complete = 0
    hallucinations_total = 0
    unreadable_total = 0
    unreadable_abstained = 0

    for tkey in tasks:
        tid = tkey["task_id"]
        raw_sub = submissions_by_task.get(tid)
        if tkey["mode"] == "fields":
            res = score_fields_task(tkey, raw_sub)
            hallucinations_total += res["hallucination_on_unreadable"]
            unreadable_total += res["unreadable_total"]
            unreadable_abstained += res["unreadable_abstained"]
        else:
            res = score_table_task(tkey, raw_sub)
            tables_total += 1
            if res["complete_table"]:
                tables_complete += 1

        results.append(res)
        lv = by_level.setdefault(res["level"], {"correct": 0, "total": 0})
        lv["correct"] += res["correct"]
        lv["total"] += res["total"]
        for k, counts in res["by_kind"].items():
            agg = by_kind_total.setdefault(k, {"correct": 0, "total": 0})
            agg["correct"] += counts["correct"]
            agg["total"] += counts["total"]

    total_correct = sum(r["correct"] for r in results)
    total_items = sum(r["total"] for r in results)

    return {
        "evaluation_id": answer_key["evaluation_id"],
        "elapsed_ms": round((time.perf_counter() - t0) * 1000, 3),
        "total_correct": total_correct,
        "total_items": total_items,
        "accuracy": round(total_correct / total_items, 6) if total_items else 0.0,
        "complete_tables": tables_complete,
        "total_tables": tables_total,
        "unreadable_abstained": unreadable_abstained,
        "unreadable_total": unreadable_total,
        "hallucination_on_unreadable": hallucinations_total,
        "by_level": {
            lv: {
                **counts,
                "accuracy": round(counts["correct"] / counts["total"], 6) if counts["total"] else 0.0,
            }
            for lv, counts in sorted(by_level.items())
        },
        "by_kind": by_kind_total,
        "tasks": results,
    }


def _read_ocr_summary(summary_path: Path) -> tuple[dict[str, Any] | None, str | None]:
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
    parsed, err = extract_json_object(summary.get("final_answer"), preferred_keys=("task_id",))
    return parsed, err


def score_ocr_run_dir(run_dir: Path) -> dict[str, Any]:
    """Score all routes recorded under `<run_dir>/ocr/` and write JSON + Markdown reports."""
    run_dir = run_dir.resolve()
    if not run_dir.is_dir():
        raise FileNotFoundError(f"运行目录不存在: {run_dir}")

    planned_by_route, is_dry_run = load_run_plan_for_suite(run_dir, "ocr")
    if is_dry_run:
        raise ValueError(f"目录 {run_dir} 为 dry-run 干跑计划目录，未执行模型推理，拒绝评分")

    ocr_dir = run_dir / "ocr"
    answer_key = load_json(FIXTURES_DIR / "ocr" / "answer_key.json")
    routes_out: dict[str, Any] = {}

    if not ocr_dir.is_dir() and not planned_by_route:
        return {"suite": "ocr", "routes": routes_out}

    route_names: list[str] = []
    if planned_by_route:
        route_names.extend(sorted(planned_by_route.keys()))
    if ocr_dir.is_dir():
        for p in sorted(ocr_dir.iterdir()):
            if p.is_dir() and p.name not in route_names:
                route_names.append(p.name)

    for route_name in route_names:
        route_dir = ocr_dir / route_name
        planned_ids = planned_by_route.get(route_name) if planned_by_route is not None else None
        disk_ids = (
            sorted(p.parent.name for p in route_dir.glob("*/summary.json"))
            if route_dir.is_dir()
            else []
        )

        if planned_ids is not None:
            task_ids = list(dict.fromkeys(planned_ids))
        else:
            task_ids = disk_ids

        if not task_ids:
            routes_out[route_name] = {
                "evaluation_id": answer_key["evaluation_id"],
                "status": "no_summaries",
                "elapsed_ms": 0.0,
                "total_correct": 0,
                "total_items": 0,
                "planned_tasks": 0,
                "completed_summaries": 0,
                "missing_tasks": [],
                "accuracy": 0.0,
                "complete_tables": 0,
                "total_tables": 0,
                "unreadable_abstained": 0,
                "unreadable_total": 0,
                "hallucination_on_unreadable": 0,
                "by_level": {},
                "by_kind": {},
                "tasks": [],
                "parse_issues": {},
            }
            continue

        subs: dict[str, dict[str, Any] | None] = {}
        parse_issues: dict[str, str] = {}
        missing_tasks: list[str] = []
        completed_summaries = 0

        for tid in task_ids:
            summary_path = route_dir / tid / "summary.json"
            if summary_path.is_file():
                completed_summaries += 1
            else:
                missing_tasks.append(tid)
            parsed, err = _read_ocr_summary(summary_path)
            subs[tid] = parsed
            if err:
                parse_issues[tid] = err

        scored = score_ocr_route(subs, answer_key=answer_key, task_ids=task_ids)
        scored["status"] = "incomplete" if missing_tasks else "complete"
        scored["planned_tasks"] = len(task_ids)
        scored["completed_summaries"] = completed_summaries
        scored["missing_tasks"] = missing_tasks
        scored["parse_issues"] = parse_issues
        routes_out[route_name] = scored

    report = {"suite": "ocr", "routes": routes_out}
    save_json(run_dir / "ocr_scores.json", report)
    (run_dir / "ocr_report.md").write_text(render_ocr_markdown(report), encoding="utf-8")
    return report


def render_ocr_markdown(report: dict[str, Any]) -> str:
    lines = ["# OCR v2 评测汇总（确定性自动评分）", ""]
    routes = report.get("routes", {})
    if not routes:
        return "\n".join(lines + ["无已完成的 OCR 评测路线。", ""])

    lines.append("| 路线 | 状态 | 总分 | L1 | L2 | L3 | L4 | 完整表 | 印章遮挡拒答 | 遮挡幻觉数 | 评分耗时 |")
    lines.append("| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |")
    for route, data in routes.items():
        lv = data.get("by_level", {})
        status = data.get("status", "complete")

        def _fmt(k: str) -> str:
            c = lv.get(k)
            return f"{c['correct']}/{c['total']} ({c['accuracy']*100:.1f}%)" if c else "—"

        lines.append(
            f"| `{route}` | {status} | {data.get('total_correct', 0)}/{data.get('total_items', 0)} ({data.get('accuracy', 0.0)*100:.1f}%) "
            f"| {_fmt('L1')} | {_fmt('L2')} | {_fmt('L3')} | {_fmt('L4')} "
            f"| {data.get('complete_tables', 0)}/{data.get('total_tables', 0)} "
            f"| {data.get('unreadable_abstained', 0)}/{data.get('unreadable_total', 0)} "
            f"| {data.get('hallucination_on_unreadable', 0)} | {data.get('elapsed_ms', 0.0)} ms |"
        )
    lines.append("")

    for route, data in routes.items():
        lines.append(f"## 路线 `{route}` 分项与错项摘要")
        lines.append("")
        parse_issues = data.get("parse_issues") or {}
        if parse_issues:
            lines.append("**运行／解析异常诊断：**")
            for tid, msg in sorted(parse_issues.items()):
                lines.append(f"- `{tid}`: {msg}")
            lines.append("")
        if not data.get("tasks"):
            lines.append("无已评分任务。")
            lines.append("")
            continue
        for task in data["tasks"]:
            extra = ""
            if task["mode"] == "table":
                extra = (
                    f" | complete={task['complete_table']} scope_ok={task['scope_ok']} "
                    f"unit_ok={task['unit_ok']} id_ok={task.get('id_ok', True)}"
                )
            elif task.get("unreadable_total"):
                extra = f" | abstained={task['unreadable_abstained']}/{task['unreadable_total']} hallucinations={task['hallucination_on_unreadable']}"
            lines.append(f"- **{task['task_id']}** ({task['level']}): {task['correct']}/{task['total']}{extra}")
            if task["task_id"] in parse_issues:
                lines.append(f"  - **解析／运行失败**: `{parse_issues[task['task_id']]}`")
            if task.get("errors"):
                preview = task["errors"][:15]
                for err in preview:
                    loc = err.get("field_id") or (f"{err.get('row', '?')} × {err.get('col', '?')}" if "row" in err else "table")
                    lines.append(
                        f"  - `{loc}`: `{err.get('error')}` | expected=`{err.get('expected')}` | actual=`{err.get('actual')}`"
                    )
                if len(task["errors"]) > 15:
                    lines.append(f"  - ... 其余 {len(task['errors']) - 15} 处错项见 `ocr_scores.json`")
        lines.append("")
    return "\n".join(lines)
