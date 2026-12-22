"""Unified CLI for dayu-research model_eval (Decomp v2 + OCR v2)."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

from .common import parse_target_spec, verify_fixture_suite
from .runner import run_benchmark
from .score_decomp import score_decomp_run_dir
from .score_ocr import score_ocr_run_dir


def _parse_csv(raw: str | None) -> list[str] | None:
    if not raw:
        return None
    items = [x.strip() for x in raw.split(",") if x.strip()]
    return items or None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m src.model_eval",
        description="真实财报分解（Decomp v2）与视觉识读（OCR v2）评测工具",
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_run = sub.add_parser("run", help="按手工指定的 runtime:provider 执行评测并自动评分")
    p_run.add_argument(
        "--target",
        action="append",
        required=True,
        help="手工指定测试模型，格式 <runtime>:<provider>（可重复，例如 --target codex:mimo --target claude:mimo --target agy:neon-x）",
    )
    p_run.add_argument(
        "--suite",
        choices=("decomp", "ocr", "all"),
        default="all",
        help="执行的测试集（默认 all）",
    )
    p_run.add_argument("--levels", help="仅执行指定难度层，逗号分隔，例如 L3,L4")
    p_run.add_argument("--cases", help="仅执行指定题目/任务 ID，逗号分隔，例如 D-L3-01,O-L4-S2")
    p_run.add_argument("--concurrency", type=int, default=4, help="并发子进程数（默认 4）")
    p_run.add_argument("--timeout", type=int, default=900, help="单题超时秒数（默认 900）")
    p_run.add_argument("--out-dir", type=Path, help="输出目录（须为新目录或空目录；默认 orch/model_eval/eval-<timestamp>）")
    p_run.add_argument("--dry-run", action="store_true", help="仅准备输入目录与命令清单，不实际启动模型")
    p_run.add_argument("--skip-provider-check", action="store_true", help="跳过本机 runner provider 列表与 MCP 预检（仅用于离线干跑或测试）")

    p_score = sub.add_parser("score", help="对已有运行目录执行极速确定性重评（< 0.1s）")
    p_score.add_argument("run_dir", type=Path, help="运行目录路径，例如 orch/model_eval/eval-20261222-180000")
    p_score.add_argument("--suite", choices=("decomp", "ocr", "all"), default="all")

    p_verify = sub.add_parser("verify-fixtures", help="校验两套测试集的 manifest、SHA256 与答案键完整性")
    p_verify.add_argument("--suite", choices=("decomp", "ocr", "all"), default="all")

    args = parser.parse_args(argv)

    try:
        if args.cmd == "verify-fixtures":
            suites = ["decomp", "ocr"] if args.suite == "all" else [args.suite]
            all_errors: list[str] = []
            for s in suites:
                all_errors.extend(verify_fixture_suite(s))
            if all_errors:
                for e in all_errors:
                    print(f"ERROR: {e}", file=sys.stderr)
                return 1
            print(f"OK: verified {', '.join(suites)}")
            return 0

        if args.cmd == "score":
            run_dir = args.run_dir.resolve()
            if not run_dir.is_dir():
                raise FileNotFoundError(f"运行目录不存在: {run_dir}")
            suites = ["decomp", "ocr"] if args.suite == "all" else [args.suite]
            out: dict[str, object] = {}
            if "decomp" in suites:
                out["decomp"] = score_decomp_run_dir(run_dir)
            if "ocr" in suites:
                out["ocr"] = score_ocr_run_dir(run_dir)
            print(json.dumps(
                {
                    "run_dir": str(run_dir),
                    "decomp_routes": list(out.get("decomp", {}).get("routes", {}).keys()) if "decomp" in out else [],
                    "ocr_routes": list(out.get("ocr", {}).get("routes", {}).keys()) if "ocr" in out else [],
                },
                ensure_ascii=False,
                indent=2,
            ))
            return 0

        if args.cmd == "run":
            targets = [parse_target_spec(raw) for raw in args.target]
            suites = ["decomp", "ocr"] if args.suite == "all" else [args.suite]
            res = run_benchmark(
                targets=targets,
                suites=suites,
                levels=_parse_csv(args.levels),
                case_filter=_parse_csv(args.cases),
                concurrency=args.concurrency,
                timeout_seconds=args.timeout,
                out_dir=args.out_dir,
                skip_provider_check=args.skip_provider_check,
                dry_run=args.dry_run,
            )
            if res["dry_run"]:
                print(json.dumps(
                    {
                        "run_dir": res["run_dir"],
                        "dry_run": True,
                        "planned_jobs": res.get("plan", {}).get("total_jobs", 0),
                    },
                    ensure_ascii=False,
                    indent=2,
                ))
                return 0
            print(json.dumps(
                {
                    "run_dir": res["run_dir"],
                    "dry_run": False,
                    "completed_jobs": res["completed_jobs"],
                    "succeeded_jobs": res["succeeded_jobs"],
                    "failed_jobs": res["failed_jobs"],
                    "setup_failed_jobs": res["setup_failed_jobs"],
                },
                ensure_ascii=False,
                indent=2,
            ))
            return 1 if res["failed_jobs"] > 0 else 0
    except (ValueError, RuntimeError, FileExistsError, FileNotFoundError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
