"""Fixture integrity, manual target parsing, runner isolation, CLI & failure-path E2E tests."""

from __future__ import annotations

import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from src.model_eval.cli import main as cli_main
from src.model_eval.common import (
    FIXTURES_DIR,
    extract_json_object,
    load_json,
    parse_target_spec,
    save_json,
    verify_fixture_suite,
)
from src.model_eval.runner import (
    build_runner_command,
    check_agy_mcp_clean,
    discover_codex_mcp_servers,
    resolve_codex_home,
    run_benchmark,
)
from src.model_eval.score_decomp import score_decomp_run_dir
from src.model_eval.score_ocr import score_ocr_run_dir


class FixtureAndCommonTests(unittest.TestCase):
    def test_decomp_and_ocr_fixtures_verify_cleanly(self):
        self.assertEqual(verify_fixture_suite("decomp"), [])
        self.assertEqual(verify_fixture_suite("ocr"), [])

    def test_parse_target_spec_manual_formats_and_path_traversal_rejection(self):
        t1 = parse_target_spec("codex:mimo")
        self.assertEqual((t1.runtime, t1.provider, t1.runner), ("codex", "mimo", "codex-agent-run"))

        t2 = parse_target_spec("claude-code/minimax")
        self.assertEqual((t2.runtime, t2.provider, t2.runner), ("claude", "minimax", "claude-agent-run"))

        t3 = parse_target_spec("agy:neon-x")
        self.assertEqual((t3.runtime, t3.provider, t3.runner), ("agy", "neon-x", "agy-agent-run"))

        for bad in (
            "",
            "mimo",
            "unknown:mimo",
            "codex:",
            "codex:mi mo",
            "codex:foo/../../../escaped",
            "codex:../escape",
            "codex:a..b",
            "codex:.hidden",
            "codex:-flag",
            "codex:a/b",
        ):
            with self.assertRaises(ValueError, msg=f"should reject {bad!r}"):
                parse_target_spec(bad)

    def test_extract_json_object_strictness_chatter_and_depth(self):
        obj, err = extract_json_object('{"a": 1}')
        self.assertEqual((obj, err), ({"a": 1}, None))

        obj2, err2 = extract_json_object('Here is the result:\n```json\n{"case_id": "D-L1-01"}\n```\nDone.')
        self.assertEqual((obj2, err2), ({"case_id": "D-L1-01"}, None))

        # Prefer candidate with case_id over trailing example dict
        obj3, err3 = extract_json_object('{"case_id": "D-L1-01", "x": 1}\n例如 {"note": "x"}')
        self.assertEqual(err3, None)
        self.assertEqual(obj3["case_id"], "D-L1-01")

        # Strict JSON rejects duplicate keys, NaN, and deep nesting without crashing
        for bad in ('{"a": 1, "a": 2}', '{"x": NaN}', '{"a":' * 2000, "no json here", "", None):
            parsed, perr = extract_json_object(bad)
            self.assertIsNone(parsed, msg=f"should reject {str(bad)[:40]}")
            self.assertIsNotNone(perr)


class RunnerIsolationAndE2ETests(unittest.TestCase):
    def test_discover_codex_mcp_servers_enabled_disabled_and_fail_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "config.toml"
            cfg.write_text(
                '[mcp_servers.alpha]\ncommand = "a"\n'
                '[mcp_servers.beta]\ncommand = "b"\nenabled = true\n'
                '[mcp_servers.gamma]\ncommand = "c"\nenabled = false\n',
                encoding="utf-8",
            )
            self.assertEqual(discover_codex_mcp_servers(cfg), ["alpha", "beta"])

            # Dotted server name fails closed (Codex -c cannot disable it)
            cfg_dot = Path(tmp) / "dot.toml"
            cfg_dot.write_text('[mcp_servers."my.dot"]\ncommand = "echo"\n', encoding="utf-8")
            with self.assertRaises(RuntimeError):
                discover_codex_mcp_servers(cfg_dot)

            # Corrupt TOML fails closed
            cfg_bad = Path(tmp) / "bad.toml"
            cfg_bad.write_text('[mcp_servers\nbroken', encoding="utf-8")
            with self.assertRaises(RuntimeError):
                discover_codex_mcp_servers(cfg_bad)

            # Missing config returns empty list cleanly
            self.assertEqual(discover_codex_mcp_servers(Path(tmp) / "nonexistent.toml"), [])

    def test_resolve_codex_home_separates_business_and_default(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("AGENT_SANDBOX_CODEX_HOME", None)
            os.environ.pop("CODEX_HOME", None)
            self.assertEqual(resolve_codex_home("mimo"), (Path.home() / ".codex").resolve())
            self.assertEqual(resolve_codex_home("business"), (Path.home() / ".codex-agent" / "business").resolve())

        with patch.dict(os.environ, {"AGENT_SANDBOX_CODEX_HOME": "/tmp/custom-sbx"}):
            self.assertEqual(resolve_codex_home("business"), Path("/tmp/custom-sbx").resolve())

    def test_check_agy_mcp_clean_passes_and_fails_closed(self):
        with patch("subprocess.run", return_value=subprocess.CompletedProcess(["agy"], 0, "No MCP servers configured.\n", "")):
            check_agy_mcp_clean()

        with patch("subprocess.run", return_value=subprocess.CompletedProcess(["agy"], 0, "github (enabled)\n", "")):
            with self.assertRaises(RuntimeError):
                check_agy_mcp_clean()

        with patch("subprocess.run", return_value=subprocess.CompletedProcess(["agy"], 1, "", "permission denied")):
            with self.assertRaises(RuntimeError):
                check_agy_mcp_clean()

    def test_build_runner_commands_all_three_runtimes_and_absolute_guard(self):
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp).resolve()
            img = tdir / "page.png"
            empty_mcp = tdir / "empty.json"

            # Reject relative path
            with self.assertRaises(ValueError):
                build_runner_command(
                    target=parse_target_spec("codex:mimo"),
                    input_dir=Path("relative/dir"),
                    prompt_file=tdir / "p.md",
                    output_log=tdir / "out.jsonl",
                    stderr_log=tdir / "err.log",
                    empty_mcp_config=empty_mcp,
                )

            cmd_codex = build_runner_command(
                target=parse_target_spec("codex:mimo"),
                input_dir=tdir,
                prompt_file=tdir / "p.md",
                output_log=tdir / "out.jsonl",
                stderr_log=tdir / "err.log",
                empty_mcp_config=empty_mcp,
                suite="ocr",
                image_paths=[img],
                codex_mcp_servers=["playwright"],
                last_message_path=tdir / "last.md",
            )
            self.assertEqual(cmd_codex[0], "codex-agent-run")
            self.assertIn("features.browser_use=false", cmd_codex)
            self.assertIn("features.multi_agent=false", cmd_codex)
            self.assertIn("mcp_servers.playwright.enabled=false", cmd_codex)
            self.assertIn("-i", cmd_codex)
            self.assertIn(str(img), cmd_codex)

            cmd_claude_decomp = build_runner_command(
                target=parse_target_spec("claude:mimo"),
                input_dir=tdir,
                prompt_file=tdir / "p.md",
                output_log=tdir / "out.jsonl",
                stderr_log=tdir / "err.log",
                empty_mcp_config=empty_mcp,
                suite="decomp",
            )
            self.assertIn("--setting-sources", cmd_claude_decomp)
            self.assertIn("--strict-mcp-config", cmd_claude_decomp)
            self.assertIn("Read,Glob,Grep,Bash", cmd_claude_decomp)

            cmd_claude_ocr = build_runner_command(
                target=parse_target_spec("claude:mimo"),
                input_dir=tdir,
                prompt_file=tdir / "p.md",
                output_log=tdir / "out.jsonl",
                stderr_log=tdir / "err.log",
                empty_mcp_config=empty_mcp,
                suite="ocr",
            )
            self.assertEqual(cmd_claude_ocr[cmd_claude_ocr.index("--tools") + 1], "Read")

            cmd_agy = build_runner_command(
                target=parse_target_spec("agy:neon-x"),
                input_dir=tdir,
                prompt_file=tdir / "p.md",
                output_log=tdir / "out.jsonl",
                stderr_log=tdir / "err.log",
                empty_mcp_config=empty_mcp,
                timeout_seconds=600,
            )
            self.assertEqual(cmd_agy[0], "agy-agent-run")
            self.assertIn("--sandbox", cmd_agy)
            self.assertIn("--print-timeout", cmd_agy)
            self.assertIn("600s", cmd_agy)
            self.assertIn("--disable-slash-commands", cmd_agy)

    def test_validation_guards_duplicate_target_invalid_filters_relative_and_reuse_outdir(self):
        with tempfile.TemporaryDirectory() as tmp:
            codex_home = Path(tmp) / "codex_home"
            codex_home.mkdir()
            out = Path(tmp) / "run_dry"

            # Duplicate normalized targets rejected
            with self.assertRaises(ValueError):
                run_benchmark(
                    targets=[parse_target_spec("claude:mimo"), parse_target_spec("claude-code/mimo")],
                    suites=["decomp"],
                    skip_provider_check=True,
                    dry_run=True,
                    out_dir=out,
                )

            # Invalid levels, cases, empty intersection, concurrency <= 0, timeout <= 0 rejected
            for kwargs in (
                {"levels": ["L9"]},
                {"case_filter": ["D-INVALID-99"]},
                {"levels": ["L1"], "case_filter": ["D-L4-01"]},
                {"concurrency": 0},
                {"timeout_seconds": 0},
            ):
                with self.assertRaises(ValueError, msg=f"should reject {kwargs}"):
                    run_benchmark(
                        targets=[parse_target_spec("claude:mimo")],
                        suites=["decomp"],
                        skip_provider_check=True,
                        dry_run=True,
                        out_dir=out,
                        **kwargs,
                    )

            # Relative --out-dir resolves every command path to absolute, and dry-run refuses scoring
            old_cwd = Path.cwd()
            try:
                os.chdir(tmp)
                with patch.dict(os.environ, {"CODEX_HOME": str(codex_home)}):
                    res = run_benchmark(
                        targets=[parse_target_spec("codex:mimo")],
                        suites=["decomp"],
                        case_filter=["D-L1-03"],
                        out_dir=Path("rel_out"),
                        skip_provider_check=True,
                        dry_run=True,
                    )
                for job in res["plan"]["jobs"]:
                    cmd = job["command"]
                    for flag in ("--cwd", "--output", "--stderr", "--prompt-file", "--last-message"):
                        val = cmd[cmd.index(flag) + 1]
                        self.assertTrue(Path(val).is_absolute(), f"{flag} not absolute: {val}")

                # Scoring a dry-run directory must raise ValueError (not forge 0% scores)
                with self.assertRaises(ValueError):
                    score_decomp_run_dir(Path(tmp) / "rel_out")

                # Reusing non-empty out_dir must fail cleanly
                with self.assertRaises(FileExistsError):
                    run_benchmark(
                        targets=[parse_target_spec("codex:mimo")],
                        suites=["decomp"],
                        case_filter=["D-L1-03"],
                        out_dir=Path("rel_out"),
                        skip_provider_check=True,
                        dry_run=True,
                    )
            finally:
                os.chdir(old_cwd)

    def test_mock_e2e_all_three_runtimes_and_failure_timeout_isolation(self):
        decomp_key = load_json(FIXTURES_DIR / "decomp" / "answer_key.json")
        c_l1 = next(c for c in decomp_key["cases"] if c["case_id"] == "D-L1-03")
        ocr_key = load_json(FIXTURES_DIR / "ocr" / "answer_key.json")
        t_l4 = next(t for t in ocr_key["tasks"] if t["task_id"] == "O-L4-S2")

        def fake_subprocess_run(cmd, **kwargs):
            if cmd[:2] == ["agy", "mcp"]:
                return subprocess.CompletedProcess(cmd, 0, stdout="No MCP servers configured.\n", stderr="")
            if cmd[1:] == ["--list-providers"]:
                return subprocess.CompletedProcess(cmd, 0, stdout="mimo\nneon-x\n", stderr="")
            raise AssertionError(f"Unexpected subprocess.run call: {cmd}")

        def fake_exec_runner(cmd, timeout_seconds):
            prompt_text = Path(cmd[cmd.index("--prompt-file") + 1]).read_text(encoding="utf-8")
            # Simulate timeout on agy Decomp and exit 2 setup failure on claude OCR
            if cmd[0] == "agy-agent-run" and "D-L1-03" in prompt_text:
                raise subprocess.TimeoutExpired(cmd=cmd, timeout=timeout_seconds, output="", stderr="hung")
            if cmd[0] == "claude-agent-run" and "O-L4-S2" in prompt_text:
                return subprocess.CompletedProcess(cmd, 2, stdout="", stderr="shim not running")

            if "D-L1-03" in prompt_text:
                answer = json.dumps({
                    "case_id": "D-L1-03",
                    "disposition": "infeasible",
                    "sub_items": [{"name": "inventory", "anchor": "MIDEA-P219", "value": "681015", "unit": "千元"}],
                    "computed_values": {"net_impairment_loss_provision_and_reversal_only": None},
                    "bounds": None,
                    "missing_component": "单独转回额",
                    "reason": "MIDEA-P219 混合转回或转销",
                }, ensure_ascii=False)
            else:
                answer = json.dumps({
                    "task_id": "O-L4-S2",
                    "fields": {f["id"]: f["expected"] for f in t_l4["fields"]},
                    "table": None,
                }, ensure_ascii=False)
            rt = "codex" if cmd[0] == "codex-agent-run" else ("claude" if cmd[0] == "claude-agent-run" else "agy")
            prov = "neon-x" if rt == "agy" else "mimo"
            report = {
                "schema_version": 2,
                "source": "subagent_report",
                "runtime": rt,
                "provider": prov,
                "runtime_exit_code": 0,
                "final_answer": f"```json\n{answer}\n```",
                "wall_clock_seconds": 1.2,
                "usage": {"input_tokens": 100, "output_tokens": 50},
                "runtime_metrics": {},
                "logs": {"output": "/tmp/a", "stderr": "/tmp/b", "last_message": None},
                "diagnostics": [],
                "checks": {"artifacts": [], "canary": None},
            }
            return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(report), stderr="")

        with tempfile.TemporaryDirectory() as tmp:
            codex_home = Path(tmp) / "codex_home"
            codex_home.mkdir()
            out = Path(tmp) / "run_e2e"
            with (
                patch.dict(os.environ, {"CODEX_HOME": str(codex_home)}),
                patch("subprocess.run", side_effect=fake_subprocess_run),
                patch("src.model_eval.runner._exec_runner_subprocess", side_effect=fake_exec_runner),
            ):
                # Run via CLI to verify exit code 1 on partial failure + report rendering!
                buf_out = io.StringIO()
                with patch("sys.stdout", buf_out):
                    rc = cli_main([
                        "run",
                        "--suite", "all",
                        "--target", "codex:mimo",
                        "--target", "claude:mimo",
                        "--target", "agy:neon-x",
                        "--cases", "D-L1-03,O-L4-S2",
                        "--concurrency", "2",
                        "--timeout", "30",
                        "--out-dir", str(out),
                    ])
                self.assertEqual(rc, 1)
                summary_out = json.loads(buf_out.getvalue())
                self.assertEqual(summary_out["completed_jobs"], 6)
                self.assertEqual(summary_out["succeeded_jobs"], 4)
                self.assertEqual(summary_out["failed_jobs"], 2)
                self.assertEqual(summary_out["setup_failed_jobs"], 1)

            # Both Markdown reports must exist and render parse_issues without KeyError!
            decomp_md = (out / "decomp_report.md").read_text(encoding="utf-8")
            ocr_md = (out / "ocr_report.md").read_text(encoding="utf-8")
            self.assertIn("runner_timeout", decomp_md)
            self.assertIn("runtime_exit_code=2", ocr_md)

            # Confirm input directory contains ONLY allowed inputs, never answer_key.json
            inp_files = {p.name for p in (out / "decomp/codex__mimo/D-L1-03/input").iterdir()}
            self.assertEqual(inp_files, {"task.md", "checklist.md", c_l1["source_file"]})

            # CLI score on missing dir returns exit 2 cleanly
            buf_err = io.StringIO()
            with patch("sys.stderr", buf_err):
                rc_missing = cli_main(["score", str(Path(tmp) / "does_not_exist")])
            self.assertEqual(rc_missing, 2)
            self.assertIn("ERROR:", buf_err.getvalue())

    def test_partial_run_dir_preserves_plan_denominator_and_corrupt_summary_does_not_crash(self):
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp) / "partial"
            save_json(run_dir / "run_plan.json", {
                "run_dir": str(run_dir),
                "dry_run": False,
                "jobs": [
                    {"suite": "decomp", "target": "codex:mimo", "target_slug": "codex__mimo", "item_id": "D-L1-01"},
                    {"suite": "decomp", "target": "codex:mimo", "target_slug": "codex__mimo", "item_id": "D-L1-03"},
                    {"suite": "ocr", "target": "codex:mimo", "target_slug": "codex__mimo", "item_id": "O-L1-BASE"},
                    {"suite": "ocr", "target": "codex:mimo", "target_slug": "codex__mimo", "item_id": "O-L4-S2"},
                ],
            })
            # Corrupt summary on D-L1-01, missing summary on D-L1-03
            d1 = run_dir / "decomp" / "codex__mimo" / "D-L1-01"
            d1.mkdir(parents=True)
            (d1 / "summary.json").write_text("{truncated json", encoding="utf-8")

            # Missing runtime_exit_code on O-L1-BASE, missing summary on O-L4-S2
            o1 = run_dir / "ocr" / "codex__mimo" / "O-L1-BASE"
            o1.mkdir(parents=True)
            save_json(o1 / "summary.json", {"schema_version": 2, "final_answer": "{}"})

            d_rep = score_decomp_run_dir(run_dir)
            d_route = d_rep["routes"]["codex__mimo"]
            self.assertEqual(d_route["total_cases"], 2)
            self.assertEqual(d_route["status"], "incomplete")
            self.assertEqual(d_route["missing_cases"], ["D-L1-03"])
            self.assertIn("corrupt_summary", d_route["parse_issues"]["D-L1-01"])
            self.assertEqual(d_route["parse_issues"]["D-L1-03"], "missing_summary")

            o_rep = score_ocr_run_dir(run_dir)
            o_route = o_rep["routes"]["codex__mimo"]
            self.assertEqual(o_route["total_items"], 48)
            self.assertEqual(o_route["status"], "incomplete")
            self.assertEqual(o_route["missing_tasks"], ["O-L4-S2"])
            self.assertIn("invalid_summary_schema", o_route["parse_issues"]["O-L1-BASE"])

            # Empty route dir without run_plan must NOT fake 0/12 or 0/679
            empty_dir = Path(tmp) / "empty_no_plan"
            (empty_dir / "decomp" / "codex__mimo").mkdir(parents=True)
            (empty_dir / "ocr" / "codex__mimo").mkdir(parents=True)
            self.assertEqual(score_decomp_run_dir(empty_dir)["routes"]["codex__mimo"]["status"], "no_summaries")
            self.assertEqual(score_decomp_run_dir(empty_dir)["routes"]["codex__mimo"]["total_cases"], 0)
            self.assertEqual(score_ocr_run_dir(empty_dir)["routes"]["codex__mimo"]["status"], "no_summaries")
            self.assertEqual(score_ocr_run_dir(empty_dir)["routes"]["codex__mimo"]["total_items"], 0)


if __name__ == "__main__":
    unittest.main()
