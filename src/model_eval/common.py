"""Shared helpers for model_eval runner, fixture verification, and scorers."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
from typing import Any

from src.research_tools.artifacts import (
    _finite_float,
    _invalid_constant,
    _unique_object,
    strict_json_loads,
    within_directory,
)

SUPPORTED_RUNTIMES = ("codex", "claude", "agy")
RUNNER_BY_RUNTIME = {
    "codex": "codex-agent-run",
    "claude": "claude-agent-run",
    "agy": "agy-agent-run",
}
RUNTIME_ALIASES = {
    "codex": "codex",
    "claude": "claude",
    "claude-code": "claude",
    "claudecode": "claude",
    "agy": "agy",
    "antigravity": "agy",
}
_PROVIDER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")

PACKAGE_DIR = Path(__file__).resolve().parent
FIXTURES_DIR = PACKAGE_DIR / "fixtures"
REPO_ROOT = PACKAGE_DIR.parents[1]


@dataclass(frozen=True)
class TargetSpec:
    runtime: str
    provider: str

    @property
    def runner(self) -> str:
        return RUNNER_BY_RUNTIME[self.runtime]

    @property
    def slug(self) -> str:
        return f"{self.runtime}__{self.provider}"

    @property
    def display(self) -> str:
        return f"{self.runtime}:{self.provider}"


def parse_target_spec(raw: str) -> TargetSpec:
    """Parse manual model specification like 'codex:mimo' or 'claude/minimax'."""
    text = raw.strip()
    if not text:
        raise ValueError("target 不能为空，格式为 <runtime>:<provider>，例如 codex:mimo")
    sep = ":" if ":" in text else ("/" if "/" in text else None)
    if sep is None:
        raise ValueError(
            f"无效 target {raw!r}：请使用 <runtime>:<provider> 格式（支持 codex / claude / agy），例如 codex:mimo"
        )
    raw_rt, raw_prov = text.split(sep, 1)
    rt_key = raw_rt.strip().lower()
    runtime = RUNTIME_ALIASES.get(rt_key)
    provider = raw_prov.strip()
    if runtime is None:
        raise ValueError(
            f"不支持的 runtime {raw_rt!r}（支持：{', '.join(SUPPORTED_RUNTIMES)}）"
        )
    if not provider or ".." in provider or not _PROVIDER_RE.fullmatch(provider):
        raise ValueError(
            f"无效 provider {raw_prov!r}：仅允许字母、数字及 ._-（禁止路径分隔符、空白或 '..'）"
        )
    return TargetSpec(runtime=runtime, provider=provider)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def load_json(path: Path) -> Any:
    return strict_json_loads(path.read_text(encoding="utf-8"))


def save_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    rendered = json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(rendered)
        os.replace(tmp_path, path)
    except BaseException:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def list_runner_providers(runtime: str) -> list[str]:
    runner = RUNNER_BY_RUNTIME[runtime]
    try:
        proc = subprocess.run(
            [runner, "--list-providers"],
            capture_output=True,
            stdin=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
            check=False,
        )
    except FileNotFoundError as exc:
        raise RuntimeError(
            f"未找到 `{runner}`，请确认 code-is-cheap 脚本已安装并位于 PATH 中"
        ) from exc
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"{runner} --list-providers 执行超时") from exc
    if proc.returncode != 0:
        raise RuntimeError(
            f"{runner} --list-providers 失败（exit={proc.returncode}）: {proc.stderr.strip()}"
        )
    return [line.strip() for line in proc.stdout.splitlines() if line.strip()]


_FENCE_RE = re.compile(r"```(?:json)?\s*\n(.*?)\n```", re.DOTALL | re.IGNORECASE)


def _select_candidate(
    candidates: list[dict[str, Any]],
    preferred_keys: tuple[str, ...],
) -> dict[str, Any]:
    for cand in reversed(candidates):
        if any(k in cand for k in preferred_keys):
            return cand
    return candidates[-1]


def extract_json_object(
    text: str | None,
    preferred_keys: tuple[str, ...] = ("case_id", "task_id"),
) -> tuple[dict[str, Any] | None, str | None]:
    """Deterministically extract a strict JSON object from final_answer (raw or fenced).

    Rejects duplicate keys, NaN/Infinity, and deeply nested payloads without crashing.
    Strips benign markdown fences or brief chatter without mutating any JSON values.
    """
    if text is None:
        return None, "final_answer 为 null"
    if not isinstance(text, str):
        return None, f"final_answer 非字符串类型 ({type(text).__name__})"
    raw = text.strip()
    if not raw:
        return None, "final_answer 为空字符串"

    # 1. Direct strict JSON parse (fast path)
    try:
        obj = strict_json_loads(raw)
        if isinstance(obj, dict):
            return obj, None
    except (json.JSONDecodeError, ValueError, RecursionError):
        pass

    # 2. Markdown code fences
    candidates: list[dict[str, Any]] = []
    for match in _FENCE_RE.finditer(raw):
        block = match.group(1).strip()
        try:
            obj = strict_json_loads(block)
            if isinstance(obj, dict):
                candidates.append(obj)
        except (json.JSONDecodeError, ValueError, RecursionError):
            continue
    if candidates:
        return _select_candidate(candidates, preferred_keys), None

    # 3. Balanced top-level brace scan using strict JSONDecoder.raw_decode
    decoder = json.JSONDecoder(
        object_pairs_hook=_unique_object,
        parse_constant=_invalid_constant,
        parse_float=_finite_float,
    )
    idx = 0
    while idx < len(raw):
        start = raw.find("{", idx)
        if start == -1:
            break
        try:
            obj, end = decoder.raw_decode(raw, start)
            if isinstance(obj, dict):
                candidates.append(obj)
            idx = end
        except (json.JSONDecodeError, ValueError, RecursionError):
            idx = start + 1
    if candidates:
        return _select_candidate(candidates, preferred_keys), None

    return None, "无法从 final_answer 解析出合法严格 JSON 对象"


def load_run_plan_for_suite(run_dir: Path, suite: str) -> tuple[dict[str, list[str]] | None, bool]:
    """Read `<run_dir>/run_plan.json` if present.

    Returns (planned_items_by_route_slug_or_none, is_dry_run).
    """
    plan_path = run_dir / "run_plan.json"
    if not plan_path.is_file():
        return None, False
    plan = load_json(plan_path)
    if not isinstance(plan, dict):
        raise ValueError(f"run_plan.json 格式无效: {plan_path}")
    if plan.get("dry_run") is True:
        return {}, True
    by_route: dict[str, list[str]] = {}
    for job in plan.get("jobs", []):
        if not isinstance(job, dict) or job.get("suite") != suite:
            continue
        slug = job.get("target_slug")
        if not isinstance(slug, str) or not slug:
            target_display = str(job.get("target", ""))
            slug = target_display.replace(":", "__", 1) if ":" in target_display else target_display
        item_id = job.get("item_id")
        if slug and isinstance(item_id, str):
            by_route.setdefault(slug, []).append(item_id)
    return by_route, False


def verify_fixture_suite(suite: str) -> list[str]:
    """Verify manifest SHA256 hashes, cross-references, and structural integrity."""
    suite_dir = FIXTURES_DIR / suite
    errors: list[str] = []
    manifest_path = suite_dir / "manifest.json"
    key_path = suite_dir / "answer_key.json"
    if not manifest_path.is_file():
        return [f"缺少 manifest: {manifest_path}"]
    if not key_path.is_file():
        return [f"缺少 answer_key: {key_path}"]

    try:
        manifest = load_json(manifest_path)
    except (OSError, ValueError, json.JSONDecodeError, RecursionError) as exc:
        return [f"{suite}: manifest.json 读取或解析失败: {exc}"]
    try:
        answer_key = load_json(key_path)
    except (OSError, ValueError, json.JSONDecodeError, RecursionError) as exc:
        return [f"{suite}: answer_key.json 读取或解析失败: {exc}"]

    if manifest.get("evaluation_id") != answer_key.get("evaluation_id"):
        errors.append(
            f"{suite}: evaluation_id 不一致 ({manifest.get('evaluation_id')} != {answer_key.get('evaluation_id')})"
        )

    for field in ("task_contract", "checklist", "answer_key"):
        req_file = manifest.get(field)
        if not isinstance(req_file, str) or not req_file or not (suite_dir / req_file).is_file():
            errors.append(f"{suite}: 缺少文件 {field}={req_file!r}")

    valid_levels = set(manifest.get("levels", []))

    if suite == "decomp":
        sources_by_id: dict[str, str] = {}
        for src in manifest.get("sources", []):
            fp = suite_dir / src["path"]
            if not fp.is_file():
                errors.append(f"decomp: 缺少来源文件 {src['path']}")
                continue
            actual = sha256_file(fp)
            if actual != src["sha256"]:
                errors.append(f"decomp: SHA256 不匹配 {src['path']} ({actual} != {src['sha256']})")
            if "bytes" in src and fp.stat().st_size != src["bytes"]:
                errors.append(f"decomp: 字节数不匹配 {src['path']} ({fp.stat().st_size} != {src['bytes']})")
            sources_by_id[src["source_id"]] = fp.name

        m_cases = manifest.get("cases", [])
        k_cases = answer_key.get("cases", [])
        m_ids = [c["case_id"] for c in m_cases]
        k_ids = [c["case_id"] for c in k_cases]
        if len(m_ids) != len(set(m_ids)):
            errors.append("decomp: manifest.cases 存在重复 case_id")
        if m_ids != k_ids:
            errors.append(f"decomp: manifest 与 answer_key 题目列表不一致 ({m_ids} != {k_ids})")

        valid_disp = {"extractable", "infeasible", "bounded"}
        for mc, kc in zip(m_cases, k_cases):
            cid = mc["case_id"]
            if mc.get("level") not in valid_levels or kc.get("level") != mc.get("level"):
                errors.append(f"decomp:{cid}: level 不一致或非法")
            sid = mc.get("source_id")
            sfile = mc.get("source_file")
            if sid not in sources_by_id or sources_by_id[sid] != sfile:
                errors.append(f"decomp:{cid}: source_id/source_file 未登记在 manifest.sources ({sid}, {sfile})")
            if kc.get("source_id") != sid or kc.get("source_file") != sfile:
                errors.append(f"decomp:{cid}: answer_key 来源信息与 manifest 不一致")
            disp = kc.get("disposition")
            if disp not in valid_disp:
                errors.append(f"decomp:{cid}: 非法 disposition={disp!r}")
            if disp == "bounded" and not isinstance(kc.get("bounds"), dict):
                errors.append(f"decomp:{cid}: bounded 题目缺少 bounds 配置")
            if disp != "bounded" and kc.get("bounds") is not None:
                errors.append(f"decomp:{cid}: 非 bounded 题目不应设置 bounds")
            if not isinstance(kc.get("computed_values"), dict) or not kc["computed_values"]:
                errors.append(f"decomp:{cid}: computed_values 必须为非空对象")

    elif suite == "ocr":
        known_images: set[str] = set()
        for img in manifest.get("images", []):
            fp = suite_dir / img["path"]
            if not fp.is_file():
                errors.append(f"ocr: 缺少图片文件 {img['path']}")
                continue
            actual = sha256_file(fp)
            if actual != img["sha256"]:
                errors.append(f"ocr: SHA256 不匹配 {img['path']} ({actual} != {img['sha256']})")
            if "bytes" in img and fp.stat().st_size != img["bytes"]:
                errors.append(f"ocr: 字节数不匹配 {img['path']} ({fp.stat().st_size} != {img['bytes']})")
            known_images.add(img["file"])

        m_tasks = manifest.get("tasks", [])
        k_tasks = answer_key.get("tasks", [])
        m_ids = [t["task_id"] for t in m_tasks]
        k_ids = [t["task_id"] for t in k_tasks]
        if len(m_ids) != len(set(m_ids)):
            errors.append("ocr: manifest.tasks 存在重复 task_id")
        if m_ids != k_ids:
            errors.append(f"ocr: manifest 与 answer_key 任务列表不一致 ({m_ids} != {k_ids})")

        total_counted = 0
        for mt, kt in zip(m_tasks, k_tasks):
            tid = mt["task_id"]
            if mt.get("level") not in valid_levels or kt.get("level") != mt.get("level"):
                errors.append(f"ocr:{tid}: level 不一致或非法")
            for img_name in mt.get("images", []):
                if img_name not in known_images:
                    errors.append(f"ocr:{tid}: manifest 引用未登记图片 {img_name}")
            if kt.get("images") != mt.get("images"):
                errors.append(f"ocr:{tid}: answer_key 图片列表与 manifest 不一致")
            mode = kt.get("mode")
            if mode == "fields":
                fields = kt.get("fields", [])
                fids = [f["id"] for f in fields]
                if len(fids) != len(set(fids)):
                    errors.append(f"ocr:{tid}: fields 存在重复 field_id")
                for f in fields:
                    if f.get("image") not in mt.get("images", []):
                        errors.append(f"ocr:{tid}: 字段 {f.get('id')} 引用未绑定图片 {f.get('image')}")
                actual_count = len(fields)
            elif mode == "table":
                tb = kt.get("table", {})
                cols = tb.get("columns", [])
                rows = tb.get("rows", [])
                for r in rows:
                    if len(r.get("values", [])) != len(cols):
                        errors.append(
                            f"ocr:{tid}: 行 {r.get('path')!r} 列宽不匹配 ({len(r.get('values', []))} != {len(cols)})"
                        )
                actual_count = len(rows) * len(cols)
            else:
                errors.append(f"ocr:{tid}: 非法 mode={mode!r}")
                actual_count = 0

            if mt.get("item_count") != actual_count or kt.get("item_count") != actual_count:
                errors.append(
                    f"ocr:{tid}: item_count 不一致 (manifest={mt.get('item_count')}, key={kt.get('item_count')}, actual={actual_count})"
                )
            total_counted += actual_count

        if manifest.get("total_items") != total_counted:
            errors.append(f"ocr: manifest.total_items 不一致 ({manifest.get('total_items')} != {total_counted})")
    else:
        errors.append(f"未知 suite: {suite}")

    return errors


__all__ = [
    "FIXTURES_DIR",
    "PACKAGE_DIR",
    "REPO_ROOT",
    "RUNNER_BY_RUNTIME",
    "RUNTIME_ALIASES",
    "SUPPORTED_RUNTIMES",
    "TargetSpec",
    "extract_json_object",
    "list_runner_providers",
    "load_json",
    "load_run_plan_for_suite",
    "parse_target_spec",
    "save_json",
    "sha256_file",
    "verify_fixture_suite",
    "within_directory",
]
