"""Minimal concurrent runner for Decomp v2 & OCR v2 using code-is-cheap schema v2 runners.

Design principles (aligned with AGENTS.md & code-is-cheap):
- Manual target selection only (e.g. `--target codex:mimo --target claude:mimo`).
- Direct invocation of `codex-agent-run`, `claude-agent-run`, `agy-agent-run`
  without `sub-agent-preflight`, `canary`, or `agent-sandbox` ceremony.
- Clean per-item temporary input directory (`--cwd <input_dir>`), fail-closed
  MCP/plugin/tool isolation per runtime, subprocess timeouts & process-group
  cleanup, schema v2 JSON parsed directly from runner stdout.
- Automatically scores outputs upon completion (< 0.1s deterministic grading).
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
import json
import os
from pathlib import Path
import secrets
import shutil
import signal
import subprocess
import tomllib
from typing import Any

from src.research_tools.artifacts import strict_json_loads

from .common import (
    FIXTURES_DIR,
    REPO_ROOT,
    TargetSpec,
    list_runner_providers,
    load_json,
    save_json,
    verify_fixture_suite,
    within_directory,
)
from .score_decomp import score_decomp_run_dir
from .score_ocr import score_ocr_run_dir

_CODEX_DISABLED_FEATURES = (
    "apps",
    "plugins",
    "hooks",
    "browser_use",
    "computer_use",
    "multi_agent",
)


def resolve_codex_home(provider: str | None = None) -> Path:
    """Resolve the exact CODEX_HOME matching code-is-cheap's `_codex_agent_home`."""
    sandbox_home = os.environ.get("AGENT_SANDBOX_CODEX_HOME", "").strip()
    if sandbox_home:
        return Path(sandbox_home).expanduser().resolve()
    if provider == "business":
        return (Path.home() / ".codex-agent" / "business").resolve()
    env_home = os.environ.get("CODEX_HOME", "").strip()
    if env_home:
        return Path(env_home).expanduser().resolve()
    return (Path.home() / ".codex").resolve()


def discover_codex_mcp_servers(
    codex_config_path: Path | None = None,
    provider: str | None = None,
) -> list[str]:
    """Read enabled `[mcp_servers.<name>]` keys from the target's CODEX_HOME/config.toml (fail-closed)."""
    cfg_path = codex_config_path if codex_config_path is not None else (resolve_codex_home(provider) / "config.toml")
    try:
        if not cfg_path.exists():
            return []
        if not cfg_path.is_file():
            raise RuntimeError(f"Codex 配置路径不是普通文件: {cfg_path}")
        raw = cfg_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise RuntimeError(f"无法读取 Codex MCP 配置 {cfg_path}（fail-closed 拒绝运行）: {exc}") from exc
    except UnicodeDecodeError as exc:
        raise RuntimeError(f"Codex MCP 配置 {cfg_path} 非合法 UTF-8（fail-closed 拒绝运行）: {exc}") from exc

    try:
        data = tomllib.loads(raw)
    except tomllib.TOMLDecodeError as exc:
        raise RuntimeError(f"Codex MCP 配置 {cfg_path} TOML 解析失败（fail-closed 拒绝运行）: {exc}") from exc

    servers = data.get("mcp_servers")
    if servers is None:
        return []
    if not isinstance(servers, dict):
        raise RuntimeError(f"Codex 配置 {cfg_path} 中的 mcp_servers 字段不是表结构")

    enabled_servers: list[str] = []
    for k, val in servers.items():
        if not isinstance(k, str) or not k.strip():
            continue
        if isinstance(val, dict) and val.get("enabled") is False:
            continue
        if "." in k or any(ch.isspace() for ch in k) or '"' in k or "'" in k:
            raise RuntimeError(
                f"Codex 配置 {cfg_path} 中的 MCP 服务器 {k!r} 含点号或特殊字符，"
                f"无法通过 `codex -c` 安全禁用；请先在该 config.toml 中为其设置 `enabled = false`"
            )
        enabled_servers.append(k)
    return sorted(enabled_servers)


def check_agy_mcp_clean() -> None:
    """Verify via `agy mcp list` that no MCP servers are configured (fail-closed)."""
    try:
        proc = subprocess.run(
            ["agy", "mcp", "list"],
            capture_output=True,
            stdin=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
            check=False,
        )
    except FileNotFoundError as exc:
        raise RuntimeError("未找到 `agy` CLI，无法校验 agy MCP 隔离状态") from exc
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError("`agy mcp list` 执行超时，无法确认 agy MCP 隔离状态") from exc

    if proc.returncode != 0:
        raise RuntimeError(
            f"`agy mcp list` 校验失败（exit={proc.returncode}，fail-closed 拒绝运行）: {proc.stderr.strip() or proc.stdout.strip()}"
        )
    out = proc.stdout.strip()
    if out and "no mcp servers configured" not in out.lower():
        raise RuntimeError(
            f"检测到 agy 已配置 MCP 服务器（agy 无单次运行 MCP 覆盖参数，fail-closed 拒绝运行），"
            f"请先通过 `agy mcp disable <name>` 关闭后再评测:\n{out}"
        )


def _require_absolute(path: Path, label: str) -> str:
    if not path.is_absolute():
        raise ValueError(f"{label} 必须为绝对路径，实际得到: {path}")
    return str(path)


def build_runner_command(
    target: TargetSpec,
    input_dir: Path,
    prompt_file: Path,
    output_log: Path,
    stderr_log: Path,
    empty_mcp_config: Path,
    suite: str = "decomp",
    image_paths: list[Path] | None = None,
    codex_mcp_servers: list[str] | None = None,
    last_message_path: Path | None = None,
    timeout_seconds: int = 900,
) -> list[str]:
    """Build the exact code-is-cheap runner invocation for one eval item."""
    cmd: list[str] = [
        target.runner,
        "--provider",
        target.provider,
        "--cwd",
        _require_absolute(input_dir, "input_dir"),
        "--no-persist",
        "--output",
        _require_absolute(output_log, "output_log"),
        "--stderr",
        _require_absolute(stderr_log, "stderr_log"),
        "--prompt-file",
        _require_absolute(prompt_file, "prompt_file"),
    ]

    if target.runtime == "codex":
        cmd.extend(["--sandbox", "read-only"])
        if last_message_path is not None:
            cmd.extend(["--last-message", _require_absolute(last_message_path, "last_message_path")])
        passthrough: list[str] = []
        for feat in _CODEX_DISABLED_FEATURES:
            passthrough.extend(["-c", f"features.{feat}=false"])
        for srv in codex_mcp_servers or []:
            if "." in srv or any(ch.isspace() for ch in srv):
                raise ValueError(f"非法 Codex MCP 服务器名 {srv!r}（含点号或空白）")
            passthrough.extend(["-c", f"mcp_servers.{srv}.enabled=false"])
        for img in image_paths or []:
            passthrough.extend(["-i", _require_absolute(img, "image_path")])
        cmd.append("--")
        cmd.extend(passthrough)
    elif target.runtime == "claude":
        tools = "Read,Glob,Grep,Bash" if suite == "decomp" else "Read"
        cmd.extend([
            "--",
            "--setting-sources",
            "",
            "--strict-mcp-config",
            f"--mcp-config={_require_absolute(empty_mcp_config, 'empty_mcp_config')}",
            "--tools",
            tools,
            "--allowedTools",
            tools,
        ])
    elif target.runtime == "agy":
        cmd.extend([
            "--sandbox",
            "--print-timeout",
            f"{timeout_seconds}s",
            "--",
            "--disable-slash-commands",
        ])
    else:
        raise ValueError(f"不支持的 runtime: {target.runtime}")

    return cmd


def _prepare_decomp_item(
    case: dict[str, Any],
    item_dir: Path,
) -> tuple[Path, Path]:
    src_dir = FIXTURES_DIR / "decomp"
    input_dir = item_dir / "input"
    input_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src_dir / "task.md", input_dir / "task.md")
    shutil.copy2(src_dir / "checklist.md", input_dir / "checklist.md")
    shutil.copy2(src_dir / "sources" / case["source_file"], input_dir / case["source_file"])

    prompt_file = item_dir / "prompt.md"
    prompt_file.write_text(
        f"请阅读当前工作目录中的 `task.md`、`checklist.md` 和 `{case['source_file']}`，"
        f"严格按照 `task.md` 要求，仅完成 `case_id={case['case_id']}`（{case['title']}）。\n"
        f"禁止访问目录外文件、禁止调用 MCP、禁止联网、禁止修改输入文件。\n"
        f"完成后仅输出一个符合 `task.md` 结构的 JSON 对象。\n",
        encoding="utf-8",
    )
    return input_dir, prompt_file


def _prepare_ocr_item(
    task: dict[str, Any],
    item_dir: Path,
    runtime: str,
) -> tuple[Path, Path, list[Path]]:
    src_dir = FIXTURES_DIR / "ocr"
    input_dir = item_dir / "input"
    input_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src_dir / "task.md", input_dir / "task.md")
    shutil.copy2(src_dir / "checklist.md", input_dir / "checklist.md")

    copied_images: list[Path] = []
    for img_name in task["images"]:
        dst = input_dir / img_name
        shutil.copy2(src_dir / "images" / img_name, dst)
        copied_images.append(dst)

    img_list = "、".join(f"`{name}`" for name in task["images"])
    delivery_note = (
        "图片已通过初始附件传入，并保留在当前目录中。"
        if runtime == "codex"
        else f"请使用原生读图工具直接逐张读取当前目录中的图片：{img_list}。"
    )
    prompt_file = item_dir / "prompt.md"
    prompt_file.write_text(
        f"请阅读当前工作目录中的 `task.md`、`checklist.md`，并仅完成 `task_id={task['task_id']}`（{task['title']}）。\n"
        f"{delivery_note}\n"
        f"严禁调用 MCP、OCR 软件或任何程序化图片解析脚本；严禁通过计算或加减倒推补全被公章遮挡的数字。\n"
        f"完成后仅输出一个符合 `task.md` 结构的 JSON 对象。\n",
        encoding="utf-8",
    )
    return input_dir, prompt_file, copied_images


def _exec_runner_subprocess(cmd: list[str], timeout_seconds: int) -> subprocess.CompletedProcess[str]:
    """Run one runner subprocess in its own process group with hard timeout & cleanup."""
    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        start_new_session=True,
    )
    try:
        stdout, stderr = proc.communicate(timeout=timeout_seconds)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            try:
                proc.kill()
            except OSError:
                pass
        stdout, stderr = proc.communicate()
        raise subprocess.TimeoutExpired(cmd=cmd, timeout=timeout_seconds, output=stdout, stderr=stderr)
    return subprocess.CompletedProcess(cmd, proc.returncode, stdout=stdout, stderr=stderr)


def _fallback_summary(
    job: dict[str, Any],
    *,
    runtime_exit_code: int,
    diag_message: str,
    stdout_head: str = "",
    stderr_head: str = "",
    terminal: str | None = None,
) -> dict[str, Any]:
    return {
        "schema_version": 2,
        "source": "subagent_report",
        "runtime": job["target"].runtime,
        "provider": job["target"].provider,
        "runtime_exit_code": runtime_exit_code,
        "final_answer": None,
        "terminal": terminal,
        "diagnostics": [{"message": diag_message, "path": None, "line": None}],
        "logs": {
            "output": str(job["output_log"]),
            "stderr": str(job["stderr_log"]),
            "last_message": str(job["last_message"]) if job.get("last_message") else None,
        },
        "raw_stdout_head": stdout_head[:1000],
        "raw_runner_stderr_head": stderr_head[:1000],
    }


def _run_one_job(job: dict[str, Any], timeout_seconds: int = 900) -> dict[str, Any]:
    cmd: list[str] = job["command"]
    item_dir: Path = job["item_dir"]
    summary_path = item_dir / "summary.json"
    summary: dict[str, Any]
    parse_error: str | None = None
    timed_out = False
    runner_returncode: int = -1

    try:
        proc = _exec_runner_subprocess(cmd, timeout_seconds=timeout_seconds)
        runner_returncode = proc.returncode
        try:
            parsed = strict_json_loads(proc.stdout)
            if (
                not isinstance(parsed, dict)
                or parsed.get("schema_version") != 2
                or not isinstance(parsed.get("runtime_exit_code"), int)
                or isinstance(parsed.get("runtime_exit_code"), bool)
            ):
                raise ValueError("runner stdout 不是合法 schema v2 JSON 对象（缺少 schema_version=2 或整数 runtime_exit_code）")
            summary = parsed
        except Exception as exc:
            parse_error = f"runner_stdout_parse_error: {exc}"
            summary = _fallback_summary(
                job,
                runtime_exit_code=proc.returncode if proc.returncode != 0 else 1,
                diag_message=parse_error,
                stdout_head=proc.stdout or "",
                stderr_head=proc.stderr or "",
            )
    except subprocess.TimeoutExpired as exc:
        timed_out = True
        runner_returncode = 124
        parse_error = f"runner_timeout: exceeded {timeout_seconds}s"
        summary = _fallback_summary(
            job,
            runtime_exit_code=124,
            diag_message=parse_error,
            stdout_head=(exc.output or "") if isinstance(exc.output, str) else "",
            stderr_head=(exc.stderr or "") if isinstance(exc.stderr, str) else "",
            terminal="timeout",
        )
    except Exception as exc:
        runner_returncode = -1
        parse_error = f"runner_execution_error: {type(exc).__name__}: {exc}"
        summary = _fallback_summary(
            job,
            runtime_exit_code=-1,
            diag_message=parse_error,
            terminal="error",
        )

    save_json(summary_path, summary)
    meta = {
        "suite": job["suite"],
        "item_id": job["item_id"],
        "level": job["level"],
        "target": job["target"].display,
        "target_slug": job["target"].slug,
        "command": cmd,
        "runner_returncode": runner_returncode,
        "runtime_exit_code": summary.get("runtime_exit_code"),
        "timed_out": timed_out,
        "wall_clock_seconds": summary.get("wall_clock_seconds"),
        "usage": summary.get("usage"),
        "parse_error": parse_error,
    }
    save_json(item_dir / "meta.json", meta)
    return meta


def validate_targets(targets: list[TargetSpec]) -> None:
    """Ensure every manually specified runtime:provider exists in code-is-cheap."""
    by_runtime: dict[str, list[str]] = {}
    for target in targets:
        if target.runtime not in by_runtime:
            by_runtime[target.runtime] = list_runner_providers(target.runtime)
        if target.provider not in by_runtime[target.runtime]:
            raise ValueError(
                f"{target.display} 不在 `{target.runner} --list-providers` 中。"
                f"可用列表：{', '.join(by_runtime[target.runtime])}"
            )


def run_benchmark(
    targets: list[TargetSpec],
    suites: list[str],
    levels: list[str] | None = None,
    case_filter: list[str] | None = None,
    concurrency: int = 4,
    timeout_seconds: int = 900,
    out_dir: Path | None = None,
    skip_provider_check: bool = False,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Run selected suites for manually specified targets, then score automatically."""
    if not targets:
        raise ValueError("必须手工指定至少一个测试模型（--target <runtime>:<provider>）")
    if concurrency < 1:
        raise ValueError(f"--concurrency 必须 >= 1，实际收到: {concurrency}")
    if timeout_seconds < 1:
        raise ValueError(f"--timeout 必须 >= 1 秒，实际收到: {timeout_seconds}")

    seen_targets: set[tuple[str, str]] = set()
    for target in targets:
        key = (target.runtime, target.provider)
        if key in seen_targets:
            raise ValueError(f"重复的测试目标 {target.display}（归一化后相同，禁止并发写同一目录）")
        seen_targets.add(key)

    for suite in suites:
        errs = verify_fixture_suite(suite)
        if errs:
            raise RuntimeError("Fixture 完整性校验失败:\n" + "\n".join(errs))

    # Validate levels and case_filter against selected manifests before creating any directories
    manifests: dict[str, dict[str, Any]] = {}
    all_valid_levels: set[str] = set()
    all_valid_ids: set[str] = set()
    for suite in suites:
        manifest = load_json(FIXTURES_DIR / suite / "manifest.json")
        manifests[suite] = manifest
        all_valid_levels.update(lv.upper() for lv in manifest.get("levels", []))
        entries = manifest["cases"] if suite == "decomp" else manifest["tasks"]
        id_key = "case_id" if suite == "decomp" else "task_id"
        all_valid_ids.update(e[id_key] for e in entries)

    wanted_levels = {lv.upper() for lv in levels} if levels else None
    if wanted_levels is not None:
        bad_levels = sorted(wanted_levels - all_valid_levels)
        if bad_levels:
            raise ValueError(
                f"无效 --levels {bad_levels}（可用：{', '.join(sorted(all_valid_levels))}）"
            )

    wanted_items = set(case_filter) if case_filter else None
    if wanted_items is not None:
        bad_items = sorted(wanted_items - all_valid_ids)
        if bad_items:
            raise ValueError(f"未找到指定的 --cases ID: {bad_items}")

    selected_by_suite: dict[str, list[dict[str, Any]]] = {}
    total_selected = 0
    for suite in suites:
        manifest = manifests[suite]
        entries = manifest["cases"] if suite == "decomp" else manifest["tasks"]
        id_key = "case_id" if suite == "decomp" else "task_id"
        selected = [
            e for e in entries
            if (wanted_levels is None or e["level"].upper() in wanted_levels)
            and (wanted_items is None or e[id_key] in wanted_items)
        ]
        selected_by_suite[suite] = selected
        total_selected += len(selected)

    if total_selected == 0:
        raise ValueError("过滤条件（--levels / --cases）未匹配任何题目或任务")

    if not skip_provider_check:
        validate_targets(targets)

    # Pre-run fail-closed MCP checks per runtime & provider
    codex_mcp_by_provider: dict[str, list[str]] = {}
    for target in targets:
        if target.runtime == "codex" and target.provider not in codex_mcp_by_provider:
            if skip_provider_check and dry_run:
                codex_mcp_by_provider[target.provider] = []
            else:
                codex_mcp_by_provider[target.provider] = discover_codex_mcp_servers(provider=target.provider)
        elif target.runtime == "agy" and not dry_run and not skip_provider_check:
            check_agy_mcp_clean()

    run_id = f"{datetime.now().strftime('eval-%Y%m%d-%H%M%S-%f')}-{secrets.token_hex(2)}"
    run_dir = out_dir.resolve() if out_dir is not None else (REPO_ROOT / "orch" / "model_eval" / run_id).resolve()
    if run_dir.exists():
        if not run_dir.is_dir():
            raise FileExistsError(f"输出路径已存在且不是目录: {run_dir}")
        if any(run_dir.iterdir()):
            raise FileExistsError(
                f"输出目录非空，为避免覆盖旧结果或触发 runner require_new_output 冲突，请指定新目录: {run_dir}"
            )
    run_dir.mkdir(parents=True, exist_ok=True)

    empty_mcp = (run_dir / "empty_mcp.json").resolve()
    save_json(empty_mcp, {"mcpServers": {}})

    jobs: list[dict[str, Any]] = []
    for suite in suites:
        id_key = "case_id" if suite == "decomp" else "task_id"
        for target in targets:
            for entry in selected_by_suite[suite]:
                item_id = entry[id_key]
                item_dir = (run_dir / suite / target.slug / item_id).resolve()
                if not within_directory(item_dir, run_dir):
                    raise ValueError(f"安全拦截：任务目录 {item_dir} 超出运行根目录 {run_dir}")
                item_dir.mkdir(parents=True, exist_ok=True)
                output_log = (item_dir / "raw_output.jsonl").resolve()
                stderr_log = (item_dir / "raw.stderr").resolve()
                last_msg = (item_dir / "last_message.md").resolve() if target.runtime == "codex" else None

                if suite == "decomp":
                    input_dir, prompt_file = _prepare_decomp_item(entry, item_dir)
                    img_paths = None
                else:
                    input_dir, prompt_file, copied_imgs = _prepare_ocr_item(entry, item_dir, target.runtime)
                    img_paths = [p.resolve() for p in copied_imgs] if target.runtime == "codex" else None

                cmd = build_runner_command(
                    target=target,
                    input_dir=input_dir.resolve(),
                    prompt_file=prompt_file.resolve(),
                    output_log=output_log,
                    stderr_log=stderr_log,
                    empty_mcp_config=empty_mcp,
                    suite=suite,
                    image_paths=img_paths,
                    codex_mcp_servers=codex_mcp_by_provider.get(target.provider, []),
                    last_message_path=last_msg,
                    timeout_seconds=timeout_seconds,
                )
                jobs.append({
                    "suite": suite,
                    "item_id": item_id,
                    "level": entry["level"],
                    "target": target,
                    "item_dir": item_dir,
                    "output_log": output_log,
                    "stderr_log": stderr_log,
                    "last_message": last_msg,
                    "command": cmd,
                })

    plan_payload = {
        "run_dir": str(run_dir),
        "dry_run": dry_run,
        "targets": [t.display for t in targets],
        "suites": suites,
        "levels": sorted(wanted_levels) if wanted_levels else "ALL",
        "concurrency": concurrency,
        "timeout_seconds": timeout_seconds,
        "total_jobs": len(jobs),
        "jobs": [
            {
                "suite": j["suite"],
                "target": j["target"].display,
                "target_slug": j["target"].slug,
                "item_id": j["item_id"],
                "level": j["level"],
                "command": j["command"],
            }
            for j in jobs
        ],
    }
    save_json(run_dir / "run_plan.json", plan_payload)

    if dry_run:
        return {"run_dir": str(run_dir), "dry_run": True, "plan": plan_payload}

    results_by_idx: dict[int, dict[str, Any]] = {}
    pool = ThreadPoolExecutor(max_workers=concurrency)
    try:
        future_to_idx = {
            pool.submit(_run_one_job, job, timeout_seconds): idx
            for idx, job in enumerate(jobs)
        }
        for fut in as_completed(future_to_idx):
            idx = future_to_idx[fut]
            results_by_idx[idx] = fut.result()
    except KeyboardInterrupt:
        pool.shutdown(wait=True, cancel_futures=True)
        raise
    else:
        pool.shutdown(wait=True)

    results = [results_by_idx[i] for i in range(len(jobs)) if i in results_by_idx]
    save_json(run_dir / "run_results.json", results)

    succeeded_jobs = sum(
        1 for r in results if r.get("runtime_exit_code") == 0 and r.get("parse_error") is None
    )
    failed_jobs = len(results) - succeeded_jobs
    setup_failed_jobs = sum(1 for r in results if r.get("runner_returncode") == 2)

    scores: dict[str, Any] = {}
    if "decomp" in suites and selected_by_suite.get("decomp"):
        scores["decomp"] = score_decomp_run_dir(run_dir)
    if "ocr" in suites and selected_by_suite.get("ocr"):
        scores["ocr"] = score_ocr_run_dir(run_dir)

    return {
        "run_dir": str(run_dir),
        "dry_run": False,
        "completed_jobs": len(results),
        "succeeded_jobs": succeeded_jobs,
        "failed_jobs": failed_jobs,
        "setup_failed_jobs": setup_failed_jobs,
        "scores": scores,
    }
