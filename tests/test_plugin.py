#!/usr/bin/env python3
from __future__ import annotations

import argparse
import concurrent.futures
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "oc_log.py"
MCP = ROOT / "scripts" / "mcp_server.py"
SUBPROCESS_TIMEOUT = 90
spec = importlib.util.spec_from_file_location("oc_log", SCRIPT)
oc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(oc)


def args(**values):
    defaults = dict(
        location=None, deep=False, scan_root=None, max_depth=10, scan_timeout=10,
        auto_select=False, operator="UnitTestHarness", operator_version="1", session="s1",
        source="test", op_id=None, type="CONFIG", title="测试改动", detail="修改测试配置",
        files=["openclaw.json"], reason="测试状态机", target="openclaw.json", evidence=[],
        rollback="", verification="", confidence=None,
    )
    defaults.update(values)
    return argparse.Namespace(**defaults)


class BaseCase(unittest.TestCase):
    def setUp(self):
        self.temp_obj = tempfile.TemporaryDirectory(prefix="oc-log-test-")
        self.temp = Path(self.temp_obj.name)
        self.home = self.temp / "home" / ".openclaw"
        self.log = self.home / "harness-changelog"
        self.old_env = os.environ.copy()
        os.environ["OPENCLAW_HOME"] = str(self.home)
        os.environ["OPENCLAW_HARNESS_NAME"] = "UnitTestHarness"
        os.environ.pop("OPENCLAW_CHANGELOG_HOME", None)
        os.environ["OPENCLAW_CHANGELOG_CONFIG"] = str(self.temp / "no-config.json")

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self.old_env)
        self.temp_obj.cleanup()

    def init(self):
        return oc.init_archive(self.log, "UnitTestHarness", "单元测试")

    def begin(self, op_id="op-1", **kw):
        return oc.append_event(self.log, args(op_id=op_id, **kw), "begin", "planned", "UnitTestHarness")

    def commit(self, op_id="op-1", **kw):
        values = dict(op_id=op_id, type=None, title=None, detail=None, files=None, reason=None, target=None,
                      evidence=["tool event ok"], rollback="restore test backup", verification="test passed", confidence="A")
        values.update(kw)
        return oc.append_event(self.log, args(**values), "commit", "done", "UnitTestHarness")


class DiscoveryTests(BaseCase):
    def test_legacy_is_detected_but_never_reused(self):
        legacy = self.home / "changelog"
        legacy.mkdir(parents=True)
        row = {key: (["a"] if key in ("files", "ev") else "x") for key in oc.CORE_KEYS}
        (legacy / "ledger.jsonl").write_text(json.dumps(row) + "\n", encoding="utf-8")
        result = oc.discover_location(deep=False)
        self.assertEqual(result["status"], "selected")
        self.assertTrue(result["needs_init"])
        self.assertEqual(Path(result["location"]), self.log)
        self.assertEqual(result["source"], "separate-from-existing")
        conflict = oc.discover_location(explicit=str(legacy), deep=False)
        self.assertEqual(conflict["status"], "conflict")

    def test_deep_scan_finds_legacy_and_skips_node_modules(self):
        nested = self.temp / "scan" / "a" / "b" / "changelog"
        nested.mkdir(parents=True)
        row = {key: (["a"] if key in ("files", "ev") else "x") for key in oc.CORE_KEYS}
        (nested / "ledger.jsonl").write_text(json.dumps(row) + "\n", encoding="utf-8")
        ignored = self.temp / "scan" / "node_modules" / "other"
        ignored.mkdir(parents=True)
        (ignored / "ledger.jsonl").write_text(json.dumps(row) + "\n", encoding="utf-8")
        result = oc.scan_disk([self.temp / "scan"], max_depth=6, timeout=10)
        paths = {item["path"] for item in result["candidates"]}
        self.assertIn(str(nested), paths)
        self.assertNotIn(str(ignored), paths)
        self.assertGreater(result["visited_directories"], 1)

    def test_existing_plugin_is_reused_and_multiple_are_ambiguous(self):
        self.init()
        result = oc.discover_location(deep=False)
        self.assertEqual(result["status"], "selected")
        self.assertFalse(result["needs_init"])
        # Use a separate OpenClaw home with no standard plugin archive, then
        # expose two plugin-owned archives through the bounded deep scan.
        scan_home = self.temp / "multi" / ".openclaw"
        os.environ["OPENCLAW_HOME"] = str(scan_home)
        first = self.temp / "scan" / "one" / "harness-changelog"
        second = self.temp / "scan" / "two" / "harness-changelog"
        oc.init_archive(first, "UnitTestHarness", "第一点位")
        oc.init_archive(second, "UnitTestHarness", "第二点位")
        ambiguous = oc.discover_location(deep=True, scan_roots=[self.temp / "scan"], max_depth=8, timeout=10)
        self.assertEqual(ambiguous["status"], "ambiguous")
        self.assertEqual(len(ambiguous["candidates"]), 2)

    def test_empty_scan_requires_choice_and_auto_choice_is_explicit(self):
        empty = self.temp / "empty"
        empty.mkdir()
        result = oc.discover_location(deep=True, scan_roots=[empty], auto_select=False)
        self.assertEqual(result["status"], "decision_required")
        auto = oc.discover_location(deep=True, scan_roots=[empty], auto_select=True)
        self.assertEqual(auto["status"], "selected")
        self.assertEqual(auto["source"], "harness-judgment")

    def test_partial_scan_does_not_claim_absence(self):
        with mock.patch.object(oc, "scan_disk", return_value={"partial": True, "candidates": [], "errors": []}):
            result = oc.discover_location(deep=True, auto_select=True)
        self.assertEqual(result["status"], "partial")

    def test_invalid_scan_limits_are_rejected(self):
        with self.assertRaises(oc.LogError):
            oc.discover_location(deep=True, max_depth=-1)
        with self.assertRaises(oc.LogError):
            oc.discover_location(deep=True, timeout=0)

    def test_corrupt_owned_archive_is_conflict_not_selected(self):
        self.init()
        (self.log / "ledger.jsonl").write_text("not-json\n", encoding="utf-8")
        result = oc.discover_location(deep=False)
        self.assertEqual(result["status"], "conflict")

    def test_empty_legacy_ledger_is_not_an_existing_archive(self):
        legacy = self.home / "changelog"
        legacy.mkdir(parents=True)
        (legacy / "ledger.jsonl").write_text("", encoding="utf-8")
        result = oc.discover_location(deep=False)
        self.assertEqual(result["status"], "decision_required")

    def test_invalid_scan_root_is_an_error_not_empty_result(self):
        with self.assertRaises(oc.LogError) as caught:
            oc.scan_disk([self.temp / "does-not-exist"], timeout=1)
        self.assertEqual(caught.exception.code, "scan_root_invalid")

    def test_partial_scan_with_legacy_still_does_not_create_another_archive(self):
        legacy = self.home / "changelog"
        legacy.mkdir(parents=True)
        row = {key: (["a"] if key in ("files", "ev") else "x") for key in oc.CORE_KEYS}
        (legacy / "ledger.jsonl").write_text(json.dumps(row) + "\n", encoding="utf-8")
        with mock.patch.object(oc, "scan_disk", return_value={"partial": True, "candidates": [], "errors": []}):
            result = oc.discover_location(deep=True, auto_select=True)
        self.assertEqual(result["status"], "partial")
        self.assertFalse(self.log.exists())


class OperatorAndValidationTests(BaseCase):
    def test_operator_precedence(self):
        with mock.patch.object(oc, "read_config", return_value={"operator": "ConfigHarness"}):
            os.environ["OPENCLAW_HARNESS_NAME"] = "EnvHarness"
            self.assertEqual(oc.resolve_operator(None), "EnvHarness")
            self.assertEqual(oc.resolve_operator("CliHarness"), "CliHarness")
            os.environ.pop("OPENCLAW_HARNESS_NAME")
            self.assertEqual(oc.resolve_operator(None), "ConfigHarness")

    def test_missing_operator_blocks_before_initialization(self):
        os.environ.pop("OPENCLAW_HARNESS_NAME", None)
        with mock.patch.object(oc, "read_config", return_value={}):
            with self.assertRaises(oc.LogError):
                oc.resolve_operator(None)
        self.assertFalse(self.log.exists())

    def test_control_chars_secrets_and_empty_files_are_rejected(self):
        self.init()
        with self.assertRaises(oc.LogError):
            self.begin(detail="two\nlines")
        with self.assertRaises(oc.LogError):
            self.begin(detail="api_key=secret-value")
        with self.assertRaises(oc.LogError):
            self.begin(files=[])
        self.assertEqual(len(oc.load_ledger(self.log)), 0)

    def test_invalid_phase_status_and_dates_are_rejected(self):
        self.init()
        result = self.begin()
        event = dict(result["record"])
        event["status"] = "done"
        with self.assertRaises(oc.LogError):
            oc.validate_event(event)
        event = dict(result["record"])
        event["loggedAt"] = "2026-12-01 12:00"
        with self.assertRaises(oc.LogError):
            oc.validate_event(event)

    def test_event_size_limit_and_init_secret_guard(self):
        with self.assertRaises(oc.LogError) as caught:
            oc.init_archive(self.log, "UnitTestHarness", "api_key=do-not-write")
        self.assertEqual(caught.exception.code, "secret_rejected")
        self.assertFalse(self.log.exists())
        self.init()
        with self.assertRaises(oc.LogError) as too_large:
            self.begin(files=["x" * 4096 for _ in range(200)], evidence=["y" * 4096 for _ in range(200)])
        self.assertEqual(too_large.exception.code, "record_too_large")
        self.assertEqual(len(oc.load_ledger(self.log)), 0)

    def test_config_path_env_override_wins_over_package_config(self):
        config = self.temp / "override.json"
        config.write_text(json.dumps({"operator": "EnvConfigHarness"}, ensure_ascii=False), encoding="utf-8")
        os.environ["OPENCLAW_CHANGELOG_CONFIG"] = str(config)
        self.assertEqual(oc.read_config()["operator"], "EnvConfigHarness")

    def test_config_env_override_prevents_production_log_home_from_breaking_test_isolation(self):
        fake_package = self.temp / "fake-package"
        fake_package.mkdir()
        (fake_package / "config.json").write_text(
            json.dumps({"operator": "ProductionHarness", "log_home": str(self.temp / "production-ledger")}),
            encoding="utf-8",
        )
        with mock.patch.object(oc, "package_root", return_value=fake_package):
            self.assertEqual(oc.read_config(), {})
        self.assertFalse(Path(os.environ["OPENCLAW_CHANGELOG_CONFIG"]).exists())

    def test_explicit_operator_and_home_bypass_breaking_config(self):
        with mock.patch.object(oc, "read_config", side_effect=oc.LogError("坏配置", "config_invalid")):
            self.assertEqual(oc.resolve_operator("CliHarness"), "CliHarness")
            os.environ["OPENCLAW_HOME"] = str(self.home)
            self.assertEqual(oc.openclaw_home(), self.home.absolute())
            result = oc.discover_location(explicit=str(self.log), deep=False)
        self.assertEqual(result["status"], "selected")
        self.assertEqual(Path(result["location"]), self.log)


class StateMachineTests(BaseCase):
    def test_begin_commit_verify_and_exact_render(self):
        self.init()
        started = self.begin()
        committed = self.commit()
        self.assertNotEqual(started["record"]["id"], committed["record"]["id"])
        rows = oc.load_ledger(self.log)
        self.assertEqual([r["phase"] for r in rows], ["begin", "commit"])
        self.assertEqual(rows[0]["op_id"], rows[1]["op_id"])
        result = oc.verify_archive(self.log)
        self.assertTrue(result["ok"], result)
        daily = (self.log / "daily" / (rows[0]["d"] + ".md")).read_text(encoding="utf-8")
        self.assertIn("操作人", daily)
        self.assertIn("UnitTestHarness", daily)
        self.assertIn("commit / done", daily)

    def test_commit_without_begin_is_rejected(self):
        self.init()
        with self.assertRaises(oc.LogError) as caught:
            self.commit("missing")
        self.assertEqual(caught.exception.code, "begin_required")

    def test_duplicate_begin_and_commit_are_idempotent_not_duplicated(self):
        self.init()
        first = self.begin()
        again = self.begin()
        self.assertTrue(again["idempotent"])
        self.commit()
        second = self.commit()
        self.assertTrue(second["idempotent"])
        self.assertEqual(len(oc.load_ledger(self.log)), 2)
        self.assertEqual(first["record"]["op_id"], second["record"]["op_id"])

    def test_conflicting_replay_and_invalid_transitions_are_rejected(self):
        self.init()
        self.begin()
        with self.assertRaises(oc.LogError):
            self.begin(title="不同标题")
        self.commit()
        with self.assertRaises(oc.LogError):
            self.commit(verification="different")
        with self.assertRaises(oc.LogError):
            oc.append_event(self.log, args(op_id="op-1", type=None, title=None, detail=None, files=None,
                                                   reason="失败", target=None, evidence=[], rollback="", verification=""),
                            "abort", "failed", "UnitTestHarness")

    def test_abort_and_rolled_back_are_terminal(self):
        self.init()
        self.begin("abort-op")
        oc.append_event(self.log, args(op_id="abort-op", type=None, title=None, detail=None, files=None,
                                               reason="工具失败", target=None, evidence=["error"], rollback="", verification="failed"),
                        "abort", "failed", "UnitTestHarness")
        with self.assertRaises(oc.LogError):
            self.commit("abort-op")
        self.assertTrue(oc.verify_archive(self.log)["ok"])

    def test_more_than_99_events_do_not_collide(self):
        self.init()
        rows = []
        template = self.begin("seq-base")["record"]
        (self.log / "ledger.jsonl").write_text("", encoding="utf-8")
        for index in range(1, 102):
            row = dict(template)
            row["id"] = f"OC-{row['d'].replace('-', '')}-{index:02d}"
            row["op_id"] = f"seq-{index}"
            rows.append(row)
        with (self.log / "ledger.jsonl").open("w", encoding="utf-8") as handle:
            for row in rows:
                handle.write(oc.json_text(row) + "\n")
        self.assertEqual(oc.next_id(rows, rows[0]["d"]), f"OC-{rows[0]['d'].replace('-', '')}-102")

    def test_markdown_raw_html_is_escaped(self):
        self.init()
        result = self.begin(title="<script>alert(1)</script>", detail="<img src=x onerror=alert(1)>")
        daily = next((self.log / "daily").glob("*.md")).read_text(encoding="utf-8")
        self.assertNotIn("<script>", daily)
        self.assertIn("&lt;script&gt;", daily)
        self.assertNotIn("<img", daily)
        self.assertEqual(result["record"]["title"], "<script>alert(1)</script>")

    def test_rolled_back_requires_evidence_rollback_and_verification(self):
        self.init()
        self.begin("rollback-op")
        base = args(op_id="rollback-op", type=None, title=None, detail=None, files=None, reason="已回滚", target=None,
                    evidence=[], rollback="", verification="")
        with self.assertRaises(oc.LogError):
            oc.append_event(self.log, base, "abort", "rolled_back", "UnitTestHarness")
        complete = args(op_id="rollback-op", type=None, title=None, detail=None, files=None, reason="已回滚", target=None,
                        evidence=["after hash restored"], rollback="restore backup", verification="hash matches")
        oc.append_event(self.log, complete, "abort", "rolled_back", "UnitTestHarness")
        self.assertTrue(oc.verify_archive(self.log)["ok"])


class ConcurrencyAndRecoveryTests(BaseCase):
    def test_parallel_processes_do_not_lose_or_duplicate_events(self):
        self.init()
        env = os.environ.copy()
        def run(index):
            command = [sys.executable, str(SCRIPT), "begin", "--location", str(self.log), "--no-deep",
                       "--operator", "ConcurrentHarness", "--op-id", f"parallel-{index}", "--title", f"并发 {index}",
                       "--detail", "并发锁测试", "--files", f"file-{index}", "--reason", "验证并发"]
            return subprocess.run(command, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=SUBPROCESS_TIMEOUT)
        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
            results = list(pool.map(run, range(12)))
        failures = [(r.returncode, r.stdout, r.stderr) for r in results if r.returncode != 0]
        self.assertFalse(failures, failures)
        rows = oc.load_ledger(self.log)
        self.assertEqual(len(rows), 12)
        self.assertEqual(len({r["id"] for r in rows}), 12)
        self.assertTrue(oc.verify_archive(self.log)["ok"])

    def test_tampered_daily_is_detected_and_render_repairs(self):
        self.init()
        self.begin()
        daily = next((self.log / "daily").glob("*.md"))
        original = daily.read_text(encoding="utf-8")
        daily.write_text(original + "\n伪造记录\n", encoding="utf-8")
        result = oc.verify_archive(self.log)
        self.assertFalse(result["ok"])
        self.assertTrue(any("生成结果不一致" in issue for issue in result["issues"]))
        oc.render_archive(self.log)
        self.assertTrue(oc.verify_archive(self.log)["ok"])

    def test_missing_operator_key_and_unknown_daily_fail_verification(self):
        self.init()
        self.begin()
        path = self.log / "ledger.jsonl"
        row = json.loads(path.read_text(encoding="utf-8").strip())
        del row["operator"]
        path.write_text(json.dumps(row) + "\n", encoding="utf-8")
        self.assertFalse(oc.verify_archive(self.log)["ok"])
        # Restore through a fresh archive for the extra-daily check.
        shutil.rmtree(self.log)
        self.init()
        self.begin()
        day = oc.load_ledger(self.log)[0]["d"]
        (self.log / "daily" / "1999-01-01.md").write_text("orphan", encoding="utf-8")
        self.assertFalse(oc.verify_archive(self.log)["ok"])

    def test_render_failure_reports_persisted_and_can_recover(self):
        self.init()
        with mock.patch.object(oc, "render_archive", side_effect=OSError("injected")):
            with self.assertRaises(oc.LogError) as caught:
                self.begin()
        self.assertTrue(caught.exception.persisted)
        self.assertEqual(len(oc.load_ledger(self.log)), 1)
        oc.render_archive(self.log)
        self.assertTrue(oc.verify_archive(self.log)["ok"])

    def test_backup_is_verified_and_cannot_be_self_contained(self):
        self.init()
        self.begin()
        with self.assertRaises(oc.LogError):
            oc.backup_archive(self.log, self.log / "backups")
        self.assertFalse((self.log / "backups").exists())
        result = oc.backup_archive(self.log, self.temp / "backup")
        archive = Path(result["archive"])
        self.assertTrue(archive.exists())
        sidecar = Path(str(archive) + ".sha256").read_text(encoding="utf-8").split()[0]
        self.assertEqual(sidecar, hashlib.sha256(archive.read_bytes()).hexdigest().upper())
    def test_backup_failure_leaves_no_partial_zip(self):
        self.init()
        destination = self.temp / "failed-backup"
        with mock.patch.object(oc.zipfile, "ZipFile", side_effect=OSError("injected zip failure")):
            with self.assertRaises(OSError):
                oc.backup_archive(self.log, destination)
        self.assertFalse(list(destination.glob("*.zip")))


class InstallerAndHookTests(BaseCase):
    def test_install_print_has_no_side_effect_and_apply_preserves_existing(self):
        settings = self.temp / "settings with space.json"
        result = oc.install_plugin("claude-code", apply=False, settings=settings, operator="Claude Code")
        self.assertFalse(result["applied"])
        self.assertFalse(settings.exists())
        settings.write_text(json.dumps({"other": {"keep": True}, "hooks": {}}), encoding="utf-8")
        oc.install_plugin("claude-code", apply=True, settings=settings, operator="Claude Code")
        first = json.loads(settings.read_text(encoding="utf-8"))
        self.assertTrue(first["other"]["keep"])
        oc.install_plugin("claude-code", apply=True, settings=settings, operator="Claude Code")
        second = json.loads(settings.read_text(encoding="utf-8"))
        self.assertEqual(first, second)
        backups = list(self.temp.glob("settings with space.json.bak-*"))
        self.assertGreaterEqual(len(backups), 2)
        self.assertTrue(any(json.loads(path.read_text(encoding="utf-8")).get("hooks") == {} for path in backups))

    def test_invalid_existing_hook_shape_is_rejected_without_overwrite(self):
        settings = self.temp / "invalid-settings.json"
        original = '{"hooks": []}'
        settings.write_text(original, encoding="utf-8")
        with self.assertRaises(oc.LogError):
            oc.install_plugin("claude-code", apply=True, settings=settings, operator="Claude Code")
        self.assertEqual(settings.read_text(encoding="utf-8"), original)

    def hook(self, event, payload, expected=0):
        command = [sys.executable, str(SCRIPT), "hook", "--event", event, "--no-deep", "--operator", "HookHarness"]
        return subprocess.run(command, input=json.dumps(payload), text=True, encoding="utf-8", errors="replace", capture_output=True, env=os.environ.copy(), timeout=SUBPROCESS_TIMEOUT)

    def test_cli_print_flag_is_real_and_does_not_write(self):
        target = self.temp / "must-not-exist.json"
        command = [sys.executable, str(SCRIPT), "install", "--harness", "mcp", "--print", "--settings", str(target)]
        result = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=SUBPROCESS_TIMEOUT)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(target.exists())
        both = subprocess.run(command + ["--apply"], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=SUBPROCESS_TIMEOUT)
        self.assertNotEqual(both.returncode, 0)
        self.assertFalse(target.exists())

    def test_file_hook_pre_post_and_out_of_scope(self):
        self.init()
        target = self.home / "openclaw.json"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("{}", encoding="utf-8")
        payload = {"tool_name": "Edit", "tool_use_id": "tool-1", "session_id": "session-1",
                   "tool_input": {"file_path": str(target), "old_string": "a", "new_string": "b"}}
        pre = self.hook("pre", payload)
        self.assertEqual(pre.returncode, 0, pre.stderr + pre.stdout)
        post = self.hook("post", payload)
        self.assertEqual(post.returncode, 0, post.stderr + post.stdout)
        rows = oc.load_ledger(self.log)
        self.assertEqual([r["phase"] for r in rows], ["begin", "commit"])
        outside = dict(payload)
        outside["tool_input"] = {"file_path": str(self.temp / "outside.txt")}
        self.assertEqual(self.hook("pre", outside).returncode, 0)
        self.assertEqual(len(oc.load_ledger(self.log)), 2)

    def test_missing_identity_blocks_and_readonly_shell_chain_does_not_bypass(self):
        self.init()
        target = self.home / "openclaw.json"
        target.parent.mkdir(parents=True, exist_ok=True)
        payload = {"tool_name": "Edit", "tool_input": {"file_path": str(target)}}
        self.assertEqual(self.hook("pre", payload).returncode, 2)
        command = "openclaw status && openclaw config set foo bar"
        shell = {"tool_name": "Bash", "tool_use_id": "shell-1", "tool_input": {"command": command}}
        pre = self.hook("pre", shell)
        self.assertEqual(pre.returncode, 0, pre.stderr)
        self.assertIn("begin", pre.stdout)
        self.assertEqual(len(oc.load_ledger(self.log)), 1)

    def test_pure_readonly_shell_is_not_logged(self):
        self.init()
        payload = {"tool_name": "Bash", "tool_use_id": "readonly-1", "tool_input": {"command": "openclaw status"}}
        result = self.hook("pre", payload)
        self.assertEqual(result.returncode, 0)
        self.assertIn("只读", result.stdout)
        self.assertEqual(len(oc.load_ledger(self.log)), 0)

    def test_custom_archive_own_writes_do_not_recurse(self):
        self.init()
        os.environ["OPENCLAW_CHANGELOG_HOME"] = str(self.log)
        target = self.log / "evidence" / "note.txt"
        payload = {"tool_name": "Write", "tool_use_id": "self-log-1", "tool_input": {"file_path": str(target), "content": "x"}}
        result = self.hook("pre", payload)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertIn("不递归", result.stdout)
        self.assertEqual(len(oc.load_ledger(self.log)), 0)

    def test_same_tool_id_in_different_sessions_does_not_collide(self):
        self.init()
        target = self.home / "openclaw.json"
        target.parent.mkdir(parents=True, exist_ok=True)
        for session in ("session-A", "session-B"):
            payload = {"tool_name": "Edit", "tool_use_id": "reused-id", "session_id": session,
                       "tool_input": {"file_path": str(target)}}
            self.assertEqual(self.hook("pre", payload).returncode, 0)
            self.assertEqual(self.hook("post", payload).returncode, 0)
        rows = oc.load_ledger(self.log)
        self.assertEqual(len(rows), 4)
        self.assertEqual(len({row["op_id"] for row in rows}), 2)

    def test_shell_write_is_not_hidden_by_path_metadata(self):
        self.init()
        payload = {"tool_name": "Bash", "tool_use_id": "shell-metadata", "tool_input": {
            "file_path": str(self.temp / "outside.txt"), "command": "openclaw config set foo bar"
        }}
        result = self.hook("pre", payload)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        rows = oc.load_ledger(self.log)
        self.assertEqual(len(rows), 1)
        self.assertIn("<shell-command-target>", rows[0]["files"])

    def test_tool_error_in_post_becomes_abort_not_done(self):
        self.init()
        target = self.home / "openclaw.json"
        target.parent.mkdir(parents=True, exist_ok=True)
        payload = {"tool_name": "Edit", "tool_use_id": "tool-error", "tool_input": {"file_path": str(target)}}
        self.assertEqual(self.hook("pre", payload).returncode, 0)
        failed = dict(payload)
        failed["tool_response"] = {"is_error": True, "error": "write failed"}
        post = self.hook("post", failed)
        self.assertEqual(post.returncode, 0, post.stderr + post.stdout)
        rows = oc.load_ledger(self.log)
        self.assertEqual(rows[-1]["phase"], "abort")
        self.assertEqual(rows[-1]["status"], "failed")


class McpTests(BaseCase):
    def test_mcp_initialize_list_begin_commit(self):
        self.init()
        messages = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "openclaw_log_begin", "arguments": {
                "location": str(self.log), "deep": False, "op_id": "mcp-1", "title": "MCP 改动", "detail": "测试 MCP",
                "files": ["openclaw.json"], "reason": "端到端测试", "operator": "McpHarness"
            }}},
            {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "openclaw_log_commit", "arguments": {
                "location": str(self.log), "deep": False, "op_id": "mcp-1", "evidence": ["mcp result"],
                "rollback": "restore", "verification": "ok", "operator": "McpHarness"
            }}},
        ]
        raw = "".join(json.dumps(m, ensure_ascii=False) + "\n" for m in messages).encode("utf-8")
        result = subprocess.run([sys.executable, str(MCP)], input=raw, capture_output=True, timeout=SUBPROCESS_TIMEOUT)
        self.assertEqual(result.returncode, 0, result.stderr.decode("utf-8", "replace"))
        lines = result.stdout.decode("utf-8").splitlines()
        responses = [json.loads(line) for line in lines]
        self.assertEqual(len(responses), 4)
        self.assertGreaterEqual(len(responses[1]["result"]["tools"]), 8)
        self.assertFalse(responses[2]["result"]["isError"], responses[2])
        self.assertFalse(responses[3]["result"]["isError"], responses[3])
        rows = oc.load_ledger(self.log)
        self.assertEqual([r["phase"] for r in rows], ["begin", "commit"])
        self.assertTrue(all(r["operator"] == "McpHarness" for r in rows))

    def test_mcp_rejects_wrong_argument_type_server_side(self):
        message = {"jsonrpc": "2.0", "id": 9, "method": "tools/call", "params": {"name": "openclaw_log_begin", "arguments": {
            "location": str(self.log), "deep": "false", "op_id": "bad-type", "title": "错误类型", "detail": "不得写入",
            "files": ["openclaw.json"], "reason": "测试服务端校验", "operator": "McpHarness"
        }}}
        result = subprocess.run([sys.executable, str(MCP)], input=(json.dumps(message) + "\n").encode("utf-8"), capture_output=True, timeout=SUBPROCESS_TIMEOUT)
        self.assertEqual(result.returncode, 0)
        response = json.loads(result.stdout.decode("utf-8").strip())
        self.assertTrue(response["result"]["isError"])
        self.assertEqual(response["result"]["structuredContent"]["code"], "argument_type")
        self.assertFalse(self.log.exists())
    def test_mcp_verify_failure_sets_is_error(self):
        self.init()
        self.begin()
        daily = next((self.log / "daily").glob("*.md"))
        daily.write_text(daily.read_text(encoding="utf-8") + "tamper", encoding="utf-8")
        message = {"jsonrpc": "2.0", "id": 10, "method": "tools/call", "params": {"name": "openclaw_log_verify", "arguments": {"location": str(self.log)}}}
        result = subprocess.run([sys.executable, str(MCP)], input=(json.dumps(message) + "\n").encode("utf-8"), capture_output=True, timeout=SUBPROCESS_TIMEOUT)
        response = json.loads(result.stdout.decode("utf-8").strip())
        self.assertTrue(response["result"]["isError"])
        self.assertEqual(response["result"]["structuredContent"]["code"], "verify_failed")

    def test_mcp_list_show_and_migrate_tools(self):
        self.init()
        self.begin("mcp-list")
        self.commit("mcp-list")
        self.begin("mcp-open")
        messages = [
            {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "openclaw_log_list", "arguments": {
                "location": str(self.log), "open_only": True}}},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "openclaw_log_show", "arguments": {
                "location": str(self.log), "op_id": "mcp-list"}}},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/list", "params": {}},
            {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "openclaw_log_list", "arguments": {
                "location": str(self.log), "since": "not-a-date"}}},
        ]
        raw = "".join(json.dumps(m, ensure_ascii=False) + "\n" for m in messages).encode("utf-8")
        result = subprocess.run([sys.executable, str(MCP)], input=raw, capture_output=True, timeout=SUBPROCESS_TIMEOUT)
        self.assertEqual(result.returncode, 0, result.stderr.decode("utf-8", "replace"))
        responses = {json.loads(line)["id"]: json.loads(line) for line in result.stdout.decode("utf-8").splitlines()}
        listing = responses[1]["result"]["structuredContent"]
        self.assertEqual([item["op_id"] for item in listing["operations"]], ["mcp-open"])
        shown = responses[2]["result"]["structuredContent"]
        self.assertEqual(len(shown["events"]), 2)
        names = {tool["name"] for tool in responses[3]["result"]["tools"]}
        self.assertTrue({"openclaw_log_list", "openclaw_log_show", "openclaw_log_migrate"} <= names)
        self.assertTrue(responses[4]["result"]["isError"])
        self.assertEqual(responses[4]["result"]["structuredContent"]["code"], "argument_invalid")


class ChainAndMaintenanceTests(BaseCase):
    def ledger_rows(self):
        text = (self.log / "ledger.jsonl").read_text(encoding="utf-8")
        return [json.loads(line) for line in text.splitlines() if line.strip()]

    def write_rows(self, rows):
        (self.log / "ledger.jsonl").write_text(
            "".join(json.dumps(row, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n" for row in rows),
            encoding="utf-8",
        )

    def downgrade(self):
        rows = self.ledger_rows()
        for row in rows:
            row.pop("p", None)
            row.pop("h", None)
        self.write_rows(rows)
        marker_path = self.log / oc.MARKER
        marker = json.loads(marker_path.read_text(encoding="utf-8"))
        marker["schema_version"] = 1
        marker_path.write_text(json.dumps(marker, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return rows

    def test_chain_detects_content_tamper(self):
        self.init()
        self.begin("chain-op")
        self.commit("chain-op")
        rows = self.ledger_rows()
        rows[0]["detail"] = "被事后改写的内容"
        self.write_rows(rows)
        result = oc.verify_archive(self.log)
        self.assertFalse(result["ok"])
        self.assertTrue(any("摘要" in issue for issue in result["issues"]), result["issues"])

    def test_chain_detects_deleted_middle_event(self):
        self.init()
        self.begin("del-op")
        self.commit("del-op")
        self.begin("del-op-2")
        rows = self.ledger_rows()
        del rows[1]
        self.write_rows(rows)
        result = oc.verify_archive(self.log)
        self.assertFalse(result["ok"])
        self.assertTrue(any("链断裂" in issue for issue in result["issues"]), result["issues"])

    def test_chain_detects_reorder(self):
        self.init()
        self.begin("order-op")
        self.commit("order-op")
        rows = self.ledger_rows()
        rows[0], rows[1] = rows[1], rows[0]
        self.write_rows(rows)
        result = oc.verify_archive(self.log)
        self.assertFalse(result["ok"])
        self.assertTrue(any("链断裂" in issue for issue in result["issues"]), result["issues"])

    def test_migrate_upgrades_v1_archive_and_keeps_events(self):
        self.init()
        self.begin("mig-op")
        self.commit("mig-op")
        self.downgrade()
        self.assertFalse(oc.verify_archive(self.log)["ok"])
        result = oc.migrate_archive(self.log, "UnitTestHarness")
        self.assertTrue(result["migrated"])
        self.assertEqual(result["events"], 2)
        self.assertTrue(Path(result["backup"]).is_file())
        snapshots = sorted((self.log / "migrations").glob("pre-schema2-*.zip"))
        self.assertTrue(snapshots, "迁移前必须留下整包快照")
        self.assertTrue(Path(str(snapshots[0]) + ".sha256").is_file())
        self.assertEqual(oc.verify_archive(self.log)["ok"], True)
        marker = json.loads((self.log / oc.MARKER).read_text(encoding="utf-8"))
        self.assertEqual(marker["schema_version"], oc.SCHEMA_VERSION)
        rows = self.ledger_rows()
        self.assertTrue(all(row["h"] and row["p"] for row in rows))
        self.assertEqual(rows[0]["p"], oc.GENESIS)
        self.assertEqual(rows[1]["p"], rows[0]["h"])

    def test_migrate_is_idempotent_and_refuses_tampered_chain(self):
        self.init()
        self.begin("mig-idem")
        self.downgrade()
        oc.migrate_archive(self.log, "UnitTestHarness")
        again = oc.migrate_archive(self.log, "UnitTestHarness")
        self.assertFalse(again["migrated"])
        rows = self.ledger_rows()
        rows[0]["title"] = "事后改写标题"
        self.write_rows(rows)
        marker = json.loads((self.log / oc.MARKER).read_text(encoding="utf-8"))
        marker["schema_version"] = 1
        (self.log / oc.MARKER).write_text(json.dumps(marker, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        with self.assertRaises(oc.LogError) as caught:
            oc.migrate_archive(self.log, "UnitTestHarness")
        self.assertEqual(caught.exception.code, "chain_invalid")

    def test_verify_explains_schema1_archive_needs_migration(self):
        self.init()
        self.begin("v1-hint")
        self.downgrade()
        result = oc.verify_archive(self.log)
        self.assertFalse(result["ok"])
        self.assertTrue(any("请先运行" in issue and "migrate" in issue for issue in result["issues"]), result["issues"])

    def test_migrate_refuses_partially_chained_archive(self):
        self.init()
        self.begin("partial-a")
        self.commit("partial-a")
        self.begin("partial-b")
        rows = self.ledger_rows()
        rows[0]["p"] = oc.GENESIS
        rows[0]["h"] = "f" * 64
        for row in rows[1:]:
            row.pop("p", None)
            row.pop("h", None)
        self.write_rows(rows)
        marker_path = self.log / oc.MARKER
        marker = json.loads(marker_path.read_text(encoding="utf-8"))
        marker["schema_version"] = 1
        marker_path.write_text(json.dumps(marker, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        with self.assertRaises(oc.LogError) as caught:
            oc.migrate_archive(self.log, "UnitTestHarness")
        self.assertEqual(caught.exception.code, "chain_incomplete")

    def test_idempotent_replay_repairs_documents_after_render_failure(self):
        self.init()
        with mock.patch.object(oc, "render_archive", side_effect=OSError("injected")):
            with self.assertRaises(oc.LogError) as caught:
                self.begin("replay-render")
        self.assertTrue(caught.exception.persisted)
        self.assertFalse(oc.verify_archive(self.log)["ok"])
        replay = self.begin("replay-render")
        self.assertTrue(replay["idempotent"])
        self.assertGreaterEqual(replay["render"]["written"], 1)
        self.assertTrue(oc.verify_archive(self.log)["ok"])

    def test_doctor_does_not_claim_chain_ok_when_ledger_unreadable(self):
        self.init()
        self.begin("broken-ledger")
        (self.log / "ledger.jsonl").write_text("{not json}\n", encoding="utf-8")
        result = oc.doctor_archive(self.log)
        self.assertFalse(result["ok"])
        self.assertFalse(result["chain"]["ok"])
        self.assertEqual(sum(1 for issue in result["issues"] if "无法解析" in issue), 1)

    def test_doctor_reports_open_and_stale_operations(self):
        self.init()
        self.begin("doctor-open")
        result = oc.doctor_archive(self.log, stale_hours=0)
        self.assertTrue(result["ok"])
        self.assertEqual(len(result["open_operations"]), 1)
        self.assertEqual(len(result["stale_open_operations"]), 1)
        self.assertEqual(result["open_operations"][0]["op_id"], "doctor-open")
        fresh = oc.doctor_archive(self.log, stale_hours=24)
        self.assertTrue(any("未闭环操作" in item for item in fresh["advice"]), fresh["advice"])
        self.commit("doctor-open")
        result = oc.doctor_archive(self.log, stale_hours=24)
        self.assertEqual(result["open_operations"], [])
        self.assertEqual(result["stale_open_operations"], [])

    def test_doctor_reports_chain_and_health_problems(self):
        self.init()
        self.begin("doctor-broken")
        rows = self.ledger_rows()
        rows[0]["reason"] = "被改写的原因"
        self.write_rows(rows)
        result = oc.doctor_archive(self.log, stale_hours=24)
        self.assertFalse(result["ok"])
        self.assertFalse(result["chain"]["ok"])
        self.assertTrue(any("摘要" in issue for issue in result["issues"]))

    def test_replay_after_unrelated_append_is_idempotent(self):
        self.init()
        first = self.begin("replay-op")
        self.begin("replay-op-other")
        again = self.begin("replay-op")
        self.assertTrue(again["idempotent"])
        self.assertEqual(again["record"]["id"], first["record"]["id"])

    def test_render_is_idempotent_and_repairs_tampered_documents(self):
        self.init()
        self.begin("render-op")
        self.assertEqual(oc.render_archive(self.log, changed_only=True)["written"], 0)
        daily = next((self.log / "daily").glob("*.md"))
        daily.write_text(daily.read_text(encoding="utf-8") + "tamper\n", encoding="utf-8")
        repaired = oc.render_archive(self.log)
        self.assertGreaterEqual(repaired["written"], 1)
        self.assertTrue(oc.verify_archive(self.log)["ok"])

    def test_discovery_selects_v1_archive_for_migration(self):
        self.init()
        self.begin("discover-v1")
        self.downgrade()
        result = oc.discover_location(deep=False)
        self.assertEqual(result["status"], "selected")
        self.assertFalse(result["needs_init"])
        self.assertTrue(result["candidate"].get("needs_migration"))

    def test_resolve_for_write_auto_migrates_before_append(self):
        self.init()
        self.begin("auto-mig")
        self.downgrade()
        root, resolution = oc.resolve_for_write(args(location=str(self.log)), "UnitTestHarness")
        marker = json.loads((Path(root) / oc.MARKER).read_text(encoding="utf-8"))
        self.assertEqual(marker["schema_version"], oc.SCHEMA_VERSION)
        self.assertTrue(resolution["candidate"].get("needs_migration"))
        self.assertTrue(oc.verify_archive(root)["ok"])
        self.commit("auto-mig")

    def test_cli_strict_exits_three_on_stale_open_operation(self):
        self.init()
        self.begin("strict-op")
        base = [sys.executable, str(SCRIPT), "doctor", "--location", str(self.log), "--stale-hours", "0"]
        strict = subprocess.run(base + ["--strict"], capture_output=True, timeout=SUBPROCESS_TIMEOUT)
        self.assertEqual(strict.returncode, 3, strict.stdout)
        self.assertIn(b"stale_open_operations", strict.stdout)
        loose = subprocess.run(base, capture_output=True, timeout=SUBPROCESS_TIMEOUT)
        self.assertEqual(loose.returncode, 0, loose.stdout)


class HookRobustnessTests(BaseCase):
    def hook_bytes(self, event, payload, encoding="utf-8", expected=0):
        command = [sys.executable, str(SCRIPT), "hook", "--event", event, "--no-deep", "--operator", "HookHarness"]
        data = json.dumps(payload, ensure_ascii=False).encode(encoding)
        result = subprocess.run(command, input=data, capture_output=True, env=os.environ.copy(), timeout=SUBPROCESS_TIMEOUT)
        self.assertEqual(result.returncode, expected, result.stderr.decode("utf-8", "replace") + result.stdout.decode("utf-8", "replace"))
        return result

    def test_utf8_chinese_path_is_logged_without_mojibake(self):
        self.init()
        folder = self.home / "中文目录" / "配置"
        folder.mkdir(parents=True, exist_ok=True)
        target = folder / "openclaw.json"
        target.write_text("{}", encoding="utf-8")
        payload = {"tool_name": "Edit", "tool_use_id": "cn-1", "session_id": "s-cn",
                   "tool_input": {"file_path": str(target)}}
        self.hook_bytes("pre", payload)
        self.hook_bytes("post", payload)
        rows = oc.load_ledger(self.log)
        self.assertIn("中文目录", rows[0]["files"][0])
        self.assertTrue((self.log / "daily").exists())

    def test_gbk_encoded_hook_input_falls_back_instead_of_blocking(self):
        self.init()
        target = self.home / "openclaw.json"
        target.parent.mkdir(parents=True, exist_ok=True)
        payload = {"tool_name": "Edit", "tool_use_id": "gbk-1", "session_id": "s-gbk",
                   "tool_input": {"file_path": str(target)}}
        self.hook_bytes("pre", payload, encoding="gb18030")
        self.assertEqual(len(oc.load_ledger(self.log)), 1)

    def test_pre_retry_with_same_tool_id_is_idempotent(self):
        self.init()
        target = self.home / "openclaw.json"
        target.parent.mkdir(parents=True, exist_ok=True)
        payload = {"tool_name": "Edit", "tool_use_id": "retry-pre", "session_id": "s1",
                   "tool_input": {"file_path": str(target)}}
        self.hook_bytes("pre", payload)
        result = self.hook_bytes("pre", payload)
        self.assertIn(b"idempotent", result.stdout)
        self.assertEqual(len(oc.load_ledger(self.log)), 1)

    def test_post_retry_after_file_change_is_idempotent_not_conflict(self):
        self.init()
        target = self.home / "openclaw.json"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("{}", encoding="utf-8")
        payload = {"tool_name": "Edit", "tool_use_id": "retry-post", "session_id": "s1",
                   "tool_input": {"file_path": str(target)}}
        self.hook_bytes("pre", payload)
        target.write_text('{"changed": true}', encoding="utf-8")
        self.hook_bytes("post", payload)
        target.write_text('{"changed": "again"}', encoding="utf-8")
        retry = self.hook_bytes("post", payload)
        self.assertIn(b"idempotent", retry.stdout)
        rows = oc.load_ledger(self.log)
        self.assertEqual([row["phase"] for row in rows], ["begin", "commit"])
        self.assertTrue(oc.verify_archive(self.log)["ok"])

    def test_powershell_and_pwsh_tool_names_are_logged(self):
        self.init()
        for name in ("PowerShell", "pwsh"):
            payload = {"tool_name": name, "tool_use_id": f"ps-{name}", "session_id": "s-ps",
                       "tool_input": {"command": "openclaw config set foo bar"}}
            self.hook_bytes("pre", payload)
            self.hook_bytes("post", payload)
        rows = oc.load_ledger(self.log)
        self.assertEqual(len(rows), 4)
        self.assertEqual(len({row["op_id"] for row in rows}), 2)

    def test_failure_retry_is_idempotent(self):
        self.init()
        target = self.home / "openclaw.json"
        target.parent.mkdir(parents=True, exist_ok=True)
        payload = {"tool_name": "Edit", "tool_use_id": "retry-fail", "session_id": "s1",
                   "tool_input": {"file_path": str(target)}, "tool_response": {"is_error": True}}
        self.hook_bytes("pre", payload)
        self.hook_bytes("failure", payload)
        retry = self.hook_bytes("failure", payload)
        self.assertIn(b"idempotent", retry.stdout)
        self.assertEqual(len(oc.load_ledger(self.log)), 2)

    def test_pre_retry_after_commit_is_rejected(self):
        self.init()
        target = self.home / "openclaw.json"
        target.parent.mkdir(parents=True, exist_ok=True)
        payload = {"tool_name": "Edit", "tool_use_id": "replay-after-commit", "session_id": "s1",
                   "tool_input": {"file_path": str(target)}}
        self.hook_bytes("pre", payload)
        self.hook_bytes("post", payload)
        self.hook_bytes("pre", payload, expected=2)
        self.assertEqual(len(oc.load_ledger(self.log)), 2)

    def test_matcher_covers_windows_powershell(self):
        matcher = oc.hook_configuration("X")["hooks"]["PreToolUse"][0]["matcher"]
        self.assertIn("PowerShell", matcher)
        self.assertIn("pwsh", matcher)
        for event in ("PreToolUse", "PostToolUse", "PostToolUseFailure"):
            self.assertEqual(oc.hook_configuration("X")["hooks"][event][0]["matcher"], matcher)


class QueryAndReportTests(BaseCase):
    def test_list_aggregates_operations_and_filters(self):
        self.init()
        self.begin("op-a")
        self.commit("op-a")
        self.begin("op-b")
        result = oc.list_operations(self.log)
        self.assertEqual(result["matched"], 2)
        first = result["operations"][0]
        self.assertEqual(first["op_id"], "op-b")
        self.assertTrue(first["open"])
        self.assertEqual(first["events"], 1)
        done = oc.list_operations(self.log, status="done")
        self.assertEqual([item["op_id"] for item in done["operations"]], ["op-a"])
        opens = oc.list_operations(self.log, open_only=True)
        self.assertEqual([item["op_id"] for item in opens["operations"]], ["op-b"])
        limited = oc.list_operations(self.log, limit=1)
        self.assertEqual(limited["returned"], 1)
        self.assertEqual(limited["matched"], 2)
        by_operator = oc.list_operations(self.log, operator="UnitTestHarness")
        self.assertEqual(by_operator["matched"], 2)

    def test_show_by_op_id_and_event_id(self):
        self.init()
        self.begin("op-show")
        self.commit("op-show")
        by_op = oc.show_operation(self.log, op_id="op-show")
        self.assertEqual(len(by_op["events"]), 2)
        event_id = by_op["events"][0]["id"]
        by_event = oc.show_operation(self.log, event_id=event_id)
        self.assertEqual(by_event["op_id"], "op-show")
        with self.assertRaises(oc.LogError):
            oc.show_operation(self.log)
        with self.assertRaises(oc.LogError):
            oc.show_operation(self.log, op_id="missing")

    def test_list_rejects_bad_dates_and_inverted_range(self):
        self.init()
        self.begin("op-date")
        base = [sys.executable, str(SCRIPT), "list", "--location", str(self.log)]
        bad = subprocess.run(base + ["--since", "2026-13-40"], capture_output=True, timeout=SUBPROCESS_TIMEOUT)
        self.assertEqual(bad.returncode, 1)
        inverted = subprocess.run(base + ["--since", "2026-12-07", "--until", "2026-12-01"], capture_output=True, timeout=SUBPROCESS_TIMEOUT)
        self.assertEqual(inverted.returncode, 1)
        ok = subprocess.run(base + ["--json"], capture_output=True, timeout=SUBPROCESS_TIMEOUT)
        self.assertEqual(ok.returncode, 0, ok.stdout)
        self.assertIn(b"op-date", ok.stdout)

    def test_list_table_output_and_show_markdown(self):
        self.init()
        self.begin("op-table", title="表格输出验证")
        listing = subprocess.run([sys.executable, str(SCRIPT), "list", "--location", str(self.log)],
                                 capture_output=True, timeout=SUBPROCESS_TIMEOUT)
        self.assertEqual(listing.returncode, 0)
        text = listing.stdout.decode("utf-8")
        self.assertIn("op-table", text)
        self.assertIn("表格输出验证", text)
        show = subprocess.run([sys.executable, str(SCRIPT), "show", "--location", str(self.log), "--op-id", "op-table"],
                              capture_output=True, timeout=SUBPROCESS_TIMEOUT)
        self.assertEqual(show.returncode, 0)
        self.assertIn("# 操作 op-table", show.stdout.decode("utf-8"))

    def test_index_lists_open_operations(self):
        self.init()
        self.begin("op-open", title="未闭环标题")
        index = (self.log / "INDEX.md").read_text(encoding="utf-8")
        self.assertIn("## 未闭环操作", index)
        self.assertIn("op-open", index)
        self.assertIn("未闭环标题", index)
        self.commit("op-open")
        index = (self.log / "INDEX.md").read_text(encoding="utf-8")
        self.assertIn("- 无", index)

    def test_windows_path_is_not_double_escaped(self):
        self.init()
        path = "C:\\Users\\demo\\.openclaw\\openclaw.json"
        self.begin("op-path", files=[path])
        index = (self.log / "INDEX.md").read_text(encoding="utf-8")
        daily = (self.log / "daily" / f"{oc.now_parts()[0]}.md").read_text(encoding="utf-8")
        self.assertIn(path, daily)
        self.assertNotIn(path.replace("\\", "\\\\"), daily)
        self.assertNotIn(path.replace("\\", "\\\\"), index)

    def test_stale_boundary_uses_exact_hours(self):
        import datetime as _dt
        self.init()
        self.begin("op-boundary")
        rows = oc.load_ledger(self.log)
        moment = _dt.datetime.now().astimezone() - _dt.timedelta(hours=23, minutes=59, seconds=45)
        rows[0]["loggedAt"] = moment.isoformat(timespec="seconds")
        rows[0]["d"] = moment.strftime("%Y-%m-%d")
        rows[0]["t"] = moment.strftime("%H:%M")
        rows[0]["id"] = "OC-" + moment.strftime("%Y%m%d") + "-01"
        self.write_rows_with_chain(rows)
        shown = oc.open_operations(self.log)[0]
        self.assertEqual(shown["age_hours"], 24.0, "展示值应四舍五入到 24.0，用于复现旧逻辑的误判点")
        self.assertLess(shown["age_hours_exact"], 24)
        self.assertEqual(oc.doctor_archive(self.log, 24)["stale_open_operations"], [])
        rows = oc.load_ledger(self.log)
        moment = _dt.datetime.now().astimezone() - _dt.timedelta(hours=24, seconds=5)
        rows[0]["loggedAt"] = moment.isoformat(timespec="seconds")
        rows[0]["d"] = moment.strftime("%Y-%m-%d")
        rows[0]["t"] = moment.strftime("%H:%M")
        rows[0]["id"] = "OC-" + moment.strftime("%Y%m%d") + "-01"
        self.write_rows_with_chain(rows)
        self.assertEqual(len(oc.doctor_archive(self.log, 24)["stale_open_operations"]), 1)

    def write_rows_with_chain(self, rows):
        rows = oc.apply_chain(rows)
        text = "".join(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n" for row in rows)
        (self.log / "ledger.jsonl").write_text(text, encoding="utf-8")
        oc.render_archive(self.log)

    def test_verify_separates_doc_drift_from_ledger_damage(self):
        self.init()
        self.begin("op-drift")
        (self.log / "INDEX.md").write_text("tampered", encoding="utf-8")
        health = oc.verify_archive(self.log)
        self.assertFalse(health["ok"])
        self.assertTrue(health["ledger_ok"])
        self.assertFalse(health["doc_ok"])
        self.assertTrue(health["chain_ok"])
        (self.log / "ledger.jsonl").write_text("not json\n", encoding="utf-8")
        broken = oc.verify_archive(self.log)
        self.assertFalse(broken["ledger_ok"])

    def test_resolve_for_write_heals_doc_drift_before_append(self):
        self.init()
        self.begin("op-heal")
        (self.log / "INDEX.md").write_text("tampered", encoding="utf-8")
        (self.log / "daily" / f"{oc.now_parts()[0]}.md").write_text("tampered", encoding="utf-8")
        self.commit("op-heal")
        self.assertTrue(oc.verify_archive(self.log)["ok"])
        rows = oc.load_ledger(self.log)
        self.assertEqual([row["phase"] for row in rows], ["begin", "commit"])

    def test_doctor_warns_on_suspicious_test_operator(self):
        self.init()
        oc.append_event(self.log, args(op_id="suspicious"), "begin", "planned", "HookHarness")
        result = oc.doctor_archive(self.log, 24)
        self.assertTrue(result["warnings"])
        self.assertIn("HookHarness", result["warnings"][0])
        self.assertTrue(result["chain"]["ok"])


class HookSafetyTests(BaseCase):
    def hook(self, event, payload, expected=0, extra=None):
        command = [sys.executable, str(SCRIPT), "hook", "--event", event, "--no-deep", "--operator", "HookHarness"]
        command += extra or []
        result = subprocess.run(command, input=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                                capture_output=True, env=os.environ.copy(), timeout=SUBPROCESS_TIMEOUT)
        self.assertEqual(result.returncode, expected, result.stderr.decode("utf-8", "replace") + result.stdout.decode("utf-8", "replace"))
        return result

    def test_hook_never_creates_an_archive_at_unknown_location(self):
        missing = self.temp / "moved" / "harness-changelog"
        target = self.home / "openclaw.json"
        target.parent.mkdir(parents=True, exist_ok=True)
        payload = {"tool_name": "Edit", "tool_use_id": "no-init", "session_id": "s1",
                   "tool_input": {"file_path": str(target)}}
        result = self.hook("pre", payload, expected=2, extra=["--location", str(missing)])
        self.assertFalse(missing.exists())
        self.assertIn("archive_not_initialized", result.stderr.decode("utf-8", "replace"))

    def test_hook_parser_defaults_to_no_disk_scan(self):
        parsed = oc.build_parser().parse_args(["hook", "--event", "pre"])
        self.assertFalse(parsed.deep)
        self.assertTrue(oc.build_parser().parse_args(["begin", "--title", "t", "--detail", "d", "--files", "f", "--reason", "r"]).deep)

    def test_post_failure_never_turns_a_success_into_error(self):
        self.init()
        (self.log / "ledger.jsonl").write_text("not json\n", encoding="utf-8")
        target = self.home / "openclaw.json"
        target.parent.mkdir(parents=True, exist_ok=True)
        payload = {"tool_name": "Edit", "tool_use_id": "broken", "session_id": "s1",
                   "tool_input": {"file_path": str(target)}}
        self.hook("pre", payload, expected=2)
        post = self.hook("post", payload, expected=0)
        self.assertIn("openclaw-change-log", post.stderr.decode("utf-8", "replace"))
        self.hook("failure", payload, expected=0)

    def test_install_pins_location_and_disables_scan(self):
        config = oc.hook_configuration("HookHarness", self.log)
        command = config["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
        self.assertIn("--location", command)
        self.assertIn(str(self.log), command)
        self.assertIn("--no-deep", command)
        self.assertIn("PowerShell", config["hooks"]["PreToolUse"][0]["matcher"])

    def test_install_print_uses_existing_archive(self):
        self.init()
        result = subprocess.run([sys.executable, str(SCRIPT), "install", "--harness", "claude-code", "--print"],
                                capture_output=True, timeout=SUBPROCESS_TIMEOUT, env=os.environ.copy())
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout.decode("utf-8"))
        command = payload["configuration"]["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
        self.assertIn(str(self.log), command)

    def test_tilde_and_env_paths_are_expanded(self):
        target = str(Path.home() / ".openclaw" / "openclaw.json")
        self.assertEqual([str(Path(p)) for p in oc.hook_paths({"file_path": "~/.openclaw/openclaw.json"})], [target])
        expanded = oc.hook_paths({"notebook_path": "%TEMP%/x.ipynb"})
        self.assertTrue(expanded)
        self.assertNotIn("%TEMP%", expanded[0])

    def test_large_file_fingerprint_is_skipped(self):
        big = self.temp / "big.bin"
        big.write_bytes(b"0" * 1024)
        result = oc.file_fingerprints([str(big)], max_bytes=100)
        self.assertIn("skipped-large", result[0])
        self.assertNotIn("sha256=", result[0].replace("sha256=skipped-large", ""))

    def test_hook_command_shell_styles(self):
        cmd = oc.hook_configuration("h", self.log, "cmd")["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
        self.assertIn("--no-deep", cmd)
        self.assertNotIn("& '", cmd)
        pw = oc.hook_configuration("h", self.log, "pwsh")["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
        self.assertTrue(pw.startswith("& '"))
        self.assertIn("'--location'", pw)
        self.assertIn("'--no-deep'", pw)


class ReadOnlyAndStatsTests(BaseCase):
    def test_read_commands_do_not_create_lock_file(self):
        self.init()
        self.begin("read-lock")
        (self.log / ".oc-log.lock").unlink()
        listing = subprocess.run([sys.executable, str(SCRIPT), "list", "--location", str(self.log), "--json"],
                                 capture_output=True, timeout=SUBPROCESS_TIMEOUT)
        self.assertEqual(listing.returncode, 0, listing.stdout)
        self.assertFalse((self.log / ".oc-log.lock").exists())
        stats = subprocess.run([sys.executable, str(SCRIPT), "stats", "--location", str(self.log), "--json"],
                               capture_output=True, timeout=SUBPROCESS_TIMEOUT)
        self.assertEqual(stats.returncode, 0, stats.stdout)
        self.assertFalse((self.log / ".oc-log.lock").exists())

    def test_partial_tail_is_tolerated_by_reads_but_not_by_verify(self):
        self.init()
        self.begin("tail-op")
        with (self.log / "ledger.jsonl").open("a", encoding="utf-8") as handle:
            handle.write('{"id":"OC-20990101-99","d":"2099-01-01"')
        listing = subprocess.run([sys.executable, str(SCRIPT), "list", "--location", str(self.log), "--json"],
                                 capture_output=True, timeout=SUBPROCESS_TIMEOUT)
        self.assertEqual(listing.returncode, 0, listing.stdout)
        self.assertIn(b"tail-op", listing.stdout)
        verify = subprocess.run([sys.executable, str(SCRIPT), "verify", "--location", str(self.log)],
                                capture_output=True, timeout=SUBPROCESS_TIMEOUT)
        self.assertEqual(verify.returncode, 1)

    def test_stats_counts_types_operators_and_files(self):
        self.init()
        self.begin("stat-a", type="PLUGIN", files=["C:\\one.json"])
        self.commit("stat-a")
        self.begin("stat-b", type="CONFIG", files=["C:\\two.json"])
        result = oc.stats_archive(self.log)
        self.assertEqual(result["events"], 3)
        self.assertEqual(result["operations"], 2)
        self.assertEqual(result["open_operations"], 1)
        self.assertEqual(result["by_type"]["PLUGIN"], 2)
        self.assertEqual(result["by_type"]["CONFIG"], 1)
        self.assertEqual(result["by_operator"]["UnitTestHarness"], 3)
        self.assertIn("C:\\one.json", [item["path"] for item in result["top_files"]])
        text = oc.format_stats(result)
        self.assertIn("未闭环：1", text)

    def test_list_supports_type_and_grep(self):
        self.init()
        self.begin("grep-a", type="PLUGIN", title="网关修复", detail="调整 tailscale 模式")
        self.commit("grep-a")
        self.begin("grep-b", type="CONFIG", title="配置调整", detail="修改 theme")
        by_type = oc.list_operations(self.log, type_filter="PLUGIN")
        self.assertEqual([item["op_id"] for item in by_type["operations"]], ["grep-a"])
        by_grep = oc.list_operations(self.log, grep="TAILSCALE")
        self.assertEqual([item["op_id"] for item in by_grep["operations"]], ["grep-a"])
        by_file = oc.list_operations(self.log, grep="theme")
        self.assertEqual([item["op_id"] for item in by_file["operations"]], ["grep-b"])


class AmendTests(BaseCase):
    def test_amend_appends_two_events_without_touching_history(self):
        self.init()
        self.begin("orig-op", title="原始标题", files=["C:\\a.json"])
        self.commit("orig-op")
        before = oc.load_ledger(self.log)
        result = oc.amend_operation(self.log, "UnitTestHarness", "fix-1", "orig-op",
                                    "原始记录把目标写成了 a.json，实际是 b.json",
                                    "登记时复制了旧模板", files=["C:\\b.json"], evidence=["核对目录清单"])
        rows = oc.load_ledger(self.log)
        self.assertEqual(len(rows), 4)
        self.assertEqual(rows[:2], before)
        self.assertEqual(rows[2]["ty"], "DOC")
        self.assertEqual(rows[2]["phase"], "begin")
        self.assertEqual(rows[3]["phase"], "commit")
        self.assertEqual(rows[2]["op_id"], "fix-1")
        self.assertIn("orig-op", rows[3]["ev"][-1])
        self.assertTrue(oc.verify_archive(self.log)["ok"])
        self.assertEqual(result["ref"], before[0]["id"])

    def test_amend_accepts_event_id_and_rejects_open_or_missing(self):
        self.init()
        self.begin("done-op")
        self.commit("done-op")
        self.begin("open-op")
        event_id = oc.load_ledger(self.log)[0]["id"]
        oc.amend_operation(self.log, "UnitTestHarness", "fix-by-id", event_id, "补充说明", "复核")
        with self.assertRaises(oc.LogError) as open_err:
            oc.amend_operation(self.log, "UnitTestHarness", "fix-open", "open-op", "x", "y")
        self.assertEqual(open_err.exception.code, "amend_open_operation")
        with self.assertRaises(oc.LogError) as missing:
            oc.amend_operation(self.log, "UnitTestHarness", "fix-missing", "nope", "x", "y")
        self.assertEqual(missing.exception.code, "not_found")

    def test_amend_cli_output(self):
        self.init()
        self.begin("cli-op")
        self.commit("cli-op")
        result = subprocess.run(
            [sys.executable, str(SCRIPT), "amend", "--location", str(self.log), "--operator", "UnitTestHarness",
             "--op-id", "cli-fix", "--ref", "cli-op", "--detail", "更正说明", "--reason", "测试"],
            capture_output=True, timeout=SUBPROCESS_TIMEOUT)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("已追加更正", result.stdout.decode("utf-8"))
        self.assertTrue(oc.verify_archive(self.log)["ok"])


class Regression131Tests(BaseCase):
    def subprocess_env(self):
        env = os.environ.copy()
        for key in ("PYTHONIOENCODING", "PYTHONUTF8"):
            env.pop(key, None)
        return env

    def test_amend_rejects_damaged_ledger_and_heals_doc_drift(self):
        self.init()
        self.begin("op-1")
        self.commit("op-1")
        daily = next((self.log / "daily").glob("*.md"))
        daily.write_text(daily.read_text(encoding="utf-8") + "\n漂移\n", encoding="utf-8")
        result = oc.amend_operation(self.log, "UnitTestHarness", "fix-doc", "op-1", "更正", "复核")
        self.assertTrue(result["ok"])
        self.assertTrue(oc.verify_archive(self.log)["ok"])
        ledger = self.log / "ledger.jsonl"
        lines = ledger.read_text(encoding="utf-8").splitlines()
        row = json.loads(lines[0])
        row["title"] = "篡改"
        lines[0] = json.dumps(row, ensure_ascii=False, separators=(",", ":"))
        ledger.write_text("\n".join(lines) + "\n", encoding="utf-8")
        before = ledger.read_text(encoding="utf-8")
        with self.assertRaises(oc.LogError) as caught:
            oc.amend_operation(self.log, "UnitTestHarness", "fix-bad", "op-1", "更正", "复核")
        self.assertEqual(caught.exception.code, "archive_invalid")
        self.assertEqual(ledger.read_text(encoding="utf-8"), before)

    def test_amend_prevalidates_commit_fields_without_partial_write(self):
        self.init()
        self.begin("op-1")
        self.commit("op-1")
        before = oc.load_ledger(self.log)
        with self.assertRaises(oc.LogError) as secret:
            oc.amend_operation(self.log, "UnitTestHarness", "fix-1", "op-1", "更正", "原因",
                               evidence=["api_key=abcdef1234567890"])
        self.assertEqual(secret.exception.code, "secret_rejected")
        self.assertEqual(oc.load_ledger(self.log), before)
        with self.assertRaises(oc.LogError) as control:
            oc.amend_operation(self.log, "UnitTestHarness", "fix-2", "op-1", "更正", "原因", verification="多行\n验证")
        self.assertEqual(control.exception.code, "control_character")
        self.assertEqual(oc.load_ledger(self.log), before)

    def test_read_commands_never_create_lock_and_text_output_is_utf8(self):
        self.init()
        self.begin("emoji-op", title="修复 🎉 问题")
        self.commit("emoji-op")
        (self.log / ".oc-log.lock").unlink()
        env = self.subprocess_env()
        for command, marker in (
            (["list", "--location", str(self.log)], "emoji-op"),
            (["show", "--op-id", "emoji-op", "--location", str(self.log)], "# 操作 emoji-op"),
            (["stats", "--location", str(self.log)], "事件：2"),
            (["verify", "--location", str(self.log)], "\"ok\": true"),
        ):
            result = subprocess.run([sys.executable, str(SCRIPT)] + command, capture_output=True,
                                    env=env, timeout=SUBPROCESS_TIMEOUT)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn(marker, result.stdout.decode("utf-8"))
            self.assertFalse((self.log / ".oc-log.lock").exists(), command[0])
        foreign = self.temp / "foreign-empty"
        foreign.mkdir()
        result = subprocess.run([sys.executable, str(SCRIPT), "verify", "--location", str(foreign)],
                                capture_output=True, env=env, timeout=SUBPROCESS_TIMEOUT)
        self.assertEqual(result.returncode, 1)
        self.assertFalse((foreign / ".oc-log.lock").exists())

    def test_complete_trailing_line_without_newline_is_not_dropped(self):
        self.init()
        self.begin("tail-op")
        ledger = self.log / "ledger.jsonl"
        tail = ledger.read_text(encoding="utf-8").rstrip("\n")
        with ledger.open("w", encoding="utf-8", newline="") as handle:
            handle.write(tail)
        listing = oc.list_operations(self.log)
        self.assertEqual(listing["matched"], 1)
        self.assertEqual(listing["operations"][0]["op_id"], "tail-op")
        self.assertEqual(oc.doctor_archive(self.log)["events"], 1)
        self.assertEqual(oc.stats_archive(self.log)["events"], 1)
        self.assertTrue(oc.verify_archive(self.log)["ok"])
        tail = ledger.read_text(encoding="utf-8") + "\n"
        with ledger.open("w", encoding="utf-8", newline="") as handle:
            handle.write(tail)
        with ledger.open("a", encoding="utf-8") as handle:
            handle.write('{"id":"OC-20990101-99"')
        self.assertEqual(oc.list_operations(self.log)["matched"], 1)
        self.assertFalse(oc.verify_archive(self.log)["ok"])

    def test_backup_keeps_preexisting_destination_file(self):
        self.init()
        existing = self.temp / "existing-backup.zip"
        existing.write_bytes(b"USER DATA")
        with self.assertRaises(FileExistsError):
            oc.backup_archive(self.log, existing)
        self.assertEqual(existing.read_bytes(), b"USER DATA")

    def test_merge_hooks_tolerates_non_object_hook_entries(self):
        settings = self.temp / "settings.json"
        settings.write_text(json.dumps({"hooks": {"PreToolUse": [{"matcher": "x", "hooks": ["legacy-string"]}]}}), encoding="utf-8")
        result = oc.install_plugin("claude-code", apply=True, settings=settings, operator="Claude Code")
        self.assertTrue(result["applied"])
        merged = json.loads(settings.read_text(encoding="utf-8"))
        self.assertIn("legacy-string", merged["hooks"]["PreToolUse"][0]["hooks"])
        commands = [hook.get("command", "") for group in merged["hooks"]["PreToolUse"] for hook in group["hooks"]
                    if isinstance(hook, dict)]
        self.assertTrue(any("oc_log.py" in command for command in commands))

    def test_verify_failure_payload_keeps_stable_shape(self):
        self.init()
        (self.log / "ledger.jsonl").write_text("not json\n", encoding="utf-8")
        result = oc.verify_archive(self.log)
        self.assertFalse(result["ok"])
        for key in ("events", "operations", "open_operations", "chain_events", "documents_checked"):
            self.assertEqual(result.get(key), 0, key)

    def test_mcp_tool_internal_error_returns_is_error_instead_of_crashing(self):
        scripts_dir = str(ROOT / "scripts")
        if scripts_dir not in sys.path:
            sys.path.insert(0, scripts_dir)
        spec2 = importlib.util.spec_from_file_location("mcp_server_under_test", MCP)
        module = importlib.util.module_from_spec(spec2)
        spec2.loader.exec_module(module)
        with mock.patch.object(module, "call_tool", side_effect=RuntimeError("boom")):
            output = module.handle({"jsonrpc": "2.0", "id": 7, "method": "tools/call",
                                    "params": {"name": "openclaw_log_stats", "arguments": {"location": str(self.log)}}})
        self.assertEqual(output["id"], 7)
        self.assertTrue(output["result"]["isError"])
        self.assertEqual(output["result"]["structuredContent"]["code"], "internal_error")


class Regression132Tests(BaseCase):
    def mcp_module(self):
        scripts_dir = str(ROOT / "scripts")
        if scripts_dir not in sys.path:
            sys.path.insert(0, scripts_dir)
        spec2 = importlib.util.spec_from_file_location("mcp_server_under_test_132", MCP)
        module = importlib.util.module_from_spec(spec2)
        spec2.loader.exec_module(module)
        return module

    def test_invisible_line_separators_and_surrogates_rejected_without_corrupting_ledger(self):
        self.init()
        self.begin("op-1")
        self.commit("op-1")
        before = oc.load_ledger(self.log)
        ledger_before = (self.log / "ledger.jsonl").read_text(encoding="utf-8")
        for char in ("\u2028", "\u2029", "\x85", "\ud800"):
            with self.assertRaises(oc.LogError) as caught:
                self.begin("bad-" + format(ord(char), "x"), title="标题" + char + "后半")
            self.assertEqual(caught.exception.code, "control_character")
        self.assertEqual(oc.load_ledger(self.log), before)
        self.assertEqual((self.log / "ledger.jsonl").read_text(encoding="utf-8"), ledger_before)
        self.assertTrue(oc.verify_archive(self.log)["ok"])
        # 普通 Unicode（表情符号）仍然允许写入。
        self.begin("emoji-ok", title="修复 🎉 问题")
        self.assertTrue(oc.verify_archive(self.log)["ok"])

    def test_ledger_and_marker_tolerate_utf8_bom_and_crlf(self):
        self.init()
        self.begin("bom-op")
        self.commit("bom-op")
        ledger = self.log / "ledger.jsonl"
        text = ledger.read_text(encoding="utf-8")
        crlf = text.replace("\n", "\r\n")
        ledger.write_bytes(b"\xef\xbb\xbf" + crlf.encode("utf-8"))
        result = oc.verify_archive(self.log)
        self.assertTrue(result["ok"], result["issues"])
        self.assertEqual(oc.list_operations(self.log)["matched"], 1)
        self.begin("bom-op-2")
        self.assertEqual(len(oc.load_ledger(self.log)), 3)
        self.assertTrue(oc.verify_archive(self.log)["ok"])
        for name in (".openclaw-changelog.json", "schema.json", "location-decision.json"):
            path = self.log / name
            path.write_bytes(b"\xef\xbb\xbf" + path.read_bytes())
        self.assertTrue(oc.verify_archive(self.log)["ok"])
        self.assertEqual(oc.discover_location(str(self.log))["status"], "selected")

    def test_verify_render_and_mcp_expand_tilde_location(self):
        fake_home = self.temp / "fake-home"
        archive = fake_home / "oclog"
        oc.init_archive(archive, "UnitTestHarness", "波浪号路径测试")
        oc.append_event(archive, args(location=str(archive), op_id="tilde-1"), "begin", "planned", "UnitTestHarness")
        env = self.subprocess_env()
        env["USERPROFILE"] = str(fake_home)
        env["HOME"] = str(fake_home)
        for command in (["verify", "--location", "~/oclog"], ["render", "--location", "~/oclog"]):
            result = subprocess.run([sys.executable, str(SCRIPT)] + command, capture_output=True, env=env, timeout=SUBPROCESS_TIMEOUT)
            self.assertEqual(result.returncode, 0, result.stdout.decode("utf-8", "replace") + result.stderr.decode("utf-8", "replace"))
        self.assertEqual(oc.list_operations(archive)["matched"], 1)
        module = self.mcp_module()
        with mock.patch.dict(os.environ, {"USERPROFILE": str(fake_home), "HOME": str(fake_home)}):
            verified = module.call_tool("openclaw_log_verify", {"location": "~/oclog"})
            rendered = module.call_tool("openclaw_log_render", {"location": "~/oclog"})
        self.assertTrue(verified["ok"])
        self.assertEqual(rendered["events"], 1)

    def subprocess_env(self):
        env = os.environ.copy()
        for key in ("PYTHONIOENCODING", "PYTHONUTF8"):
            env.pop(key, None)
        return env

    def test_merge_hooks_preserves_groups_without_hooks_and_empty_hooks(self):
        plugin_command = oc.hook_configuration("Claude Code", self.log)["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
        existing = {"hooks": {"PreToolUse": [
            {"matcher": "NoHooksKey"},
            {"matcher": "EmptyHooks", "hooks": []},
            {"matcher": "Mixed", "hooks": [{"type": "command", "command": "keep me"},
                                           {"type": "command", "command": plugin_command}]},
        ]}}
        merged = oc.merge_hooks(existing, oc.hook_configuration("Claude Code", self.log))
        groups = merged["hooks"]["PreToolUse"]
        matchers = [group.get("matcher") for group in groups]
        self.assertIn("NoHooksKey", matchers)
        no_hooks = next(group for group in groups if group.get("matcher") == "NoHooksKey")
        self.assertEqual(no_hooks, {"matcher": "NoHooksKey"})
        self.assertIn("EmptyHooks", matchers)
        self.assertEqual(next(group for group in groups if group.get("matcher") == "EmptyHooks")["hooks"], [])
        mixed = next(group for group in groups if group.get("matcher") == "Mixed")
        self.assertEqual(mixed["hooks"], [{"type": "command", "command": "keep me"}])
        commands = [hook.get("command") for group in groups for hook in group.get("hooks", []) if isinstance(hook, dict)]
        self.assertEqual(commands.count(plugin_command), 1)
        again = oc.merge_hooks(merged, oc.hook_configuration("Claude Code", self.log))
        self.assertEqual(again, merged)

    def test_failed_install_apply_leaves_no_backup_or_change(self):
        settings = self.temp / "settings.json"
        original = json.dumps({"hooks": {"PreToolUse": "not-a-list"}})
        settings.write_text(original, encoding="utf-8")
        with self.assertRaises(oc.LogError) as caught:
            oc.install_plugin("claude-code", apply=True, settings=settings, operator="Claude Code")
        self.assertEqual(caught.exception.code, "settings_invalid")
        self.assertEqual(settings.read_text(encoding="utf-8"), original)
        self.assertEqual([path.name for path in self.temp.glob("settings.json.bak-*")], [])
        mcp_settings = self.temp / "mcp.json"
        mcp_settings.write_text(json.dumps({"mcpServers": []}), encoding="utf-8")
        with self.assertRaises(oc.LogError):
            oc.install_plugin("mcp", apply=True, settings=mcp_settings, operator="Claude Code")
        self.assertEqual([path.name for path in self.temp.glob("mcp.json.bak-*")], [])


class Regression133Tests(BaseCase):
    def mcp_module(self):
        scripts_dir = str(ROOT / "scripts")
        if scripts_dir not in sys.path:
            sys.path.insert(0, scripts_dir)
        spec2 = importlib.util.spec_from_file_location("mcp_server_under_test_133", MCP)
        module = importlib.util.module_from_spec(spec2)
        spec2.loader.exec_module(module)
        return module

    def run_cli(self, *argv):
        proc = subprocess.run([sys.executable, str(SCRIPT)] + list(argv), capture_output=True,
                              env=os.environ.copy(), timeout=SUBPROCESS_TIMEOUT)
        payload = {}
        try:
            payload = json.loads(proc.stdout.decode("utf-8"))
        except ValueError:
            pass
        return proc, payload

    def test_config_with_utf8_bom_is_tolerated(self):
        config = self.temp / "cfg-bom.json"
        config.write_text('{"operator":"CfgOp","log_home":"","openclaw_home":""}', encoding="utf-8-sig")
        with mock.patch.dict(os.environ, {"OPENCLAW_CHANGELOG_CONFIG": str(config)}):
            os.environ.pop("OPENCLAW_HARNESS_NAME", None)
            self.assertEqual(oc.read_config()["operator"], "CfgOp")
            self.assertEqual(oc.resolve_operator(), "CfgOp")
            self.assertEqual(oc.discover_location(deep=False, auto_select=True)["status"], "selected")
            proc, payload = self.run_cli("init", "--location", str(self.log), "--reason", "BOM 配置测试")
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertTrue(payload.get("initialized"))
            decision = json.loads((self.log / "location-decision.json").read_text(encoding="utf-8"))
            self.assertEqual(decision["operator"], "CfgOp")

    def test_commit_and_abort_never_initialize_a_new_location(self):
        for command in ("commit", "abort"):
            fresh = self.temp / f"fresh-{command}" / "harness-changelog"
            proc, payload = self.run_cli(
                command, "--location", str(fresh), "--op-id", "no-such-begin",
                "--evidence", "e", "--rollback", "r", "--verification", "v",
            )
            self.assertEqual(proc.returncode, 1, proc.stdout)
            self.assertEqual(payload["code"], "archive_not_initialized")
            self.assertFalse(fresh.exists())

    def test_invalid_begin_does_not_leave_empty_archive(self):
        fresh = self.temp / "bad-fresh" / "harness-changelog"
        proc, payload = self.run_cli(
            "begin", "--location", str(fresh), "--op-id", "bad-1",
            "--title", "   ", "--detail", "详情", "--files", "a.txt", "--reason", "原因",
        )
        self.assertEqual(proc.returncode, 1, proc.stdout)
        self.assertEqual(payload["code"], "field_required")
        self.assertFalse(fresh.exists())
        fresh2 = self.temp / "bad-opid" / "harness-changelog"
        proc, payload = self.run_cli(
            "begin", "--location", str(fresh2), "--op-id", "非法 空格",
            "--title", "标题", "--detail", "详情", "--files", "a.txt", "--reason", "原因",
        )
        self.assertEqual(proc.returncode, 1, proc.stdout)
        self.assertEqual(payload["code"], "op_id_invalid")
        self.assertFalse(fresh2.exists())

    def test_commit_inherits_session_and_operator_version_from_begin(self):
        self.init()
        self.begin("inh-op", session="sess-42", operator_version="9.9.9")
        values = dict(op_id="inh-op", type=None, title=None, detail=None, files=None, reason=None, target=None,
                      evidence=["ev"], rollback="rb", verification="vf", confidence="A",
                      session="", operator_version=None)
        oc.append_event(self.log, args(**values), "commit", "done", "UnitTestHarness")
        rows = oc.load_ledger(self.log)
        self.assertEqual(rows[1]["phase"], "commit")
        self.assertEqual(rows[1]["session"], "sess-42")
        self.assertEqual(rows[1]["operator_version"], "9.9.9")
        self.assertTrue(oc.verify_archive(self.log)["ok"])

    def test_amend_retry_is_idempotent_and_resumes_half_written_amend(self):
        self.init()
        self.begin("orig-op")
        self.commit("orig-op")
        first = oc.amend_operation(self.log, "UnitTestHarness", "fix-1", "orig-op", "正确值", "原记录写错")
        self.assertFalse(first["idempotent"])
        count = len(oc.load_ledger(self.log))
        retry = oc.amend_operation(self.log, "UnitTestHarness", "fix-1", "orig-op", "正确值", "原记录写错")
        self.assertTrue(retry["idempotent"])
        self.assertEqual(retry["events"], first["events"])
        self.assertEqual(len(oc.load_ledger(self.log)), count)
        with self.assertRaises(oc.LogError) as conflict:
            oc.amend_operation(self.log, "UnitTestHarness", "fix-1", "orig-op", "另一个值", "原记录写错")
        self.assertEqual(conflict.exception.code, "duplicate_operation")
        real_append = oc.append_event
        interrupted = {"done": False}

        def flaky(root, args_obj, phase, status, operator):
            if phase == "commit" and args_obj.op_id == "fix-2" and not interrupted["done"]:
                interrupted["done"] = True
                raise oc.LogError("模拟中断", "internal_error")
            return real_append(root, args_obj, phase, status, operator)

        with mock.patch.object(oc, "append_event", side_effect=flaky):
            with self.assertRaises(oc.LogError):
                oc.amend_operation(self.log, "UnitTestHarness", "fix-2", "orig-op", "第二次更正", "补充")
        rows = oc.load_ledger(self.log)
        self.assertEqual([row["phase"] for row in rows if row["op_id"] == "fix-2"], ["begin"])
        resumed = oc.amend_operation(self.log, "UnitTestHarness", "fix-2", "orig-op", "第二次更正", "补充")
        self.assertTrue(resumed["resumed"])
        rows = oc.load_ledger(self.log)
        self.assertEqual([row["phase"] for row in rows if row["op_id"] == "fix-2"], ["begin", "commit"])
        self.assertTrue(oc.verify_archive(self.log)["ok"])

    def test_mcp_amend_source_and_commit_rejects_missing_archive(self):
        self.init()
        self.begin("m-op")
        self.commit("m-op")
        module = self.mcp_module()
        self.assertIn("openclaw_log_repair", [tool["name"] for tool in module.TOOLS])
        result = module.call_tool("openclaw_log_amend", {
            "op_id": "m-fix", "ref": "m-op", "detail": "更正", "reason": "复核",
            "location": str(self.log), "operator": "UnitTestHarness",
        })
        self.assertTrue(result["ok"])
        rows = oc.load_ledger(self.log)
        self.assertEqual(rows[-2]["source"], "mcp-amend")
        self.assertEqual(rows[-1]["source"], "mcp-amend")
        fresh = self.temp / "mcp-fresh" / "harness-changelog"
        with self.assertRaises(Exception) as caught:
            module.call_tool("openclaw_log_commit", {
                "op_id": "x", "evidence": ["e"], "rollback": "r", "verification": "v", "location": str(fresh),
            })
        self.assertEqual(getattr(caught.exception, "code", None), "archive_not_initialized")
        self.assertFalse(fresh.exists())
        bad = self.temp / "mcp-bad" / "harness-changelog"
        with self.assertRaises(Exception) as bad_err:
            module.call_tool("openclaw_log_begin", {
                "op_id": "b", "title": "坏\n标题", "detail": "d", "files": ["a"], "reason": "r", "location": str(bad),
            })
        self.assertEqual(getattr(bad_err.exception, "code", None), "control_character")
        self.assertFalse(bad.exists())
        ledger = self.log / "ledger.jsonl"
        ledger.write_bytes(ledger.read_bytes() + b'{"partial":')
        fixed = module.call_tool("openclaw_log_repair", {"location": str(self.log)})
        self.assertTrue(fixed["repaired"])
        self.assertTrue(oc.verify_archive(self.log)["ok"])

    def test_partial_tail_reports_archive_invalid_and_repair_recovers(self):
        self.init()
        self.begin("p-op")
        self.commit("p-op")
        ledger = self.log / "ledger.jsonl"
        good = ledger.read_bytes()
        partial = '{"id":"OC-20990101-99","partial":'.encode("utf-8")
        ledger.write_bytes(good + partial)
        proc, payload = self.run_cli(
            "begin", "--location", str(self.log), "--op-id", "after-tail",
            "--title", "尾行恢复", "--detail", "详情", "--files", "a.txt", "--reason", "原因",
        )
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(payload["code"], "archive_invalid")
        self.assertIn("无法解析", payload["error"])
        before = ledger.read_bytes()
        dry = oc.repair_archive(self.log, dry_run=True)
        self.assertTrue(dry["can_repair"])
        self.assertFalse(dry["repaired"])
        self.assertEqual(dry["removed_bytes"], len(partial))
        self.assertEqual(ledger.read_bytes(), before)
        proc, repaired = self.run_cli("repair", "--location", str(self.log), "--json")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertTrue(repaired["repaired"])
        self.assertEqual(ledger.read_bytes(), good)
        backup = Path(repaired["backup"])
        self.assertTrue(backup.is_file())
        self.assertEqual(backup.read_bytes(), before)
        health = oc.verify_archive(self.log)
        self.assertTrue(health["ok"], health["issues"])
        self.assertEqual(health["events"], 2)
        self.assertFalse(oc.repair_archive(self.log)["repaired"])
        proc, _ = self.run_cli(
            "begin", "--location", str(self.log), "--op-id", "after-tail",
            "--title", "尾行恢复", "--detail", "详情", "--files", "a.txt", "--reason", "原因",
        )
        self.assertEqual(proc.returncode, 0, proc.stdout)
        self.assertTrue(oc.verify_archive(self.log)["ok"])

    def test_repair_refuses_non_tail_damage_and_broken_prefix(self):
        self.init()
        self.begin("r-op")
        self.commit("r-op")
        ledger = self.log / "ledger.jsonl"
        good = ledger.read_bytes()
        bad_line = good + b'{"broken":true}\n'
        ledger.write_bytes(bad_line)
        with self.assertRaises(oc.LogError) as caught:
            oc.repair_archive(self.log)
        self.assertEqual(caught.exception.code, "repair_refused")
        self.assertEqual(ledger.read_bytes(), bad_line)
        lines = good.decode("utf-8").split("\n")
        row = json.loads(lines[0])
        row["title"] = "被篡改"
        lines[0] = json.dumps(row, ensure_ascii=False, separators=(",", ":"))
        tampered = "\n".join(lines).encode("utf-8") + b'{"partial":'
        ledger.write_bytes(tampered)
        with self.assertRaises(oc.LogError) as caught:
            oc.repair_archive(self.log)
        self.assertEqual(caught.exception.code, "repair_refused")
        self.assertEqual(ledger.read_bytes(), tampered)

    def test_repair_rolls_back_ledger_when_verify_fails(self):
        self.init()
        self.begin("rb-op")
        self.commit("rb-op")
        ledger = self.log / "ledger.jsonl"
        broken = ledger.read_bytes() + b'{"partial":'
        ledger.write_bytes(broken)
        (self.log / "schema.json").write_text("{}\n", encoding="utf-8")
        with self.assertRaises(oc.LogError) as caught:
            oc.repair_archive(self.log)
        self.assertEqual(caught.exception.code, "repair_verify_failed")
        self.assertEqual(ledger.read_bytes(), broken)


class Compatibility134Tests(BaseCase):
    def test_config_utf16_and_relative_env_paths(self):
        cfg_dir = self.temp / "cfgdir"
        cfg_dir.mkdir()
        config = cfg_dir / "config.json"
        payload = {
            "operator": "CompatOp",
            "log_home": "relative-logs",
            "openclaw_home": "$OC_TEST_OPENCLAW",
        }
        config.write_bytes(json.dumps(payload, ensure_ascii=False).encode("utf-16"))
        env = {
            "OPENCLAW_CHANGELOG_CONFIG": str(config),
            "OC_TEST_OPENCLAW": str(self.temp / "oc-home"),
            "OPENCLAW_HOME": "",
            "OPENCLAW_CHANGELOG_HOME": "",
            "OPENCLAW_HARNESS_NAME": "",
        }
        with mock.patch.dict(os.environ, env):
            self.assertEqual(oc.read_config()["operator"], "CompatOp")
            self.assertEqual(oc.openclaw_home().resolve(), (self.temp / "oc-home").resolve())
            args = argparse.Namespace(location=None)
            self.assertEqual(oc.resolve_for_read(args).resolve(), (cfg_dir / "relative-logs").resolve())
            decision = oc.discover_location(deep=False)
            self.assertEqual(decision["status"], "selected")
            self.assertEqual(Path(decision["location"]).resolve(), (cfg_dir / "relative-logs").resolve())
            (cfg_dir / "relative-logs").mkdir(exist_ok=True)
            (cfg_dir / "relative-logs" / ".openclaw-changelog.json").write_text("{}", encoding="utf-8")
            self.assertEqual(oc.find_existing_archive().resolve(), (cfg_dir / "relative-logs").resolve())

    def test_cli_location_expands_env_vars(self):
        target = self.temp / "cli-expanded" / "harness-changelog"
        with mock.patch.dict(os.environ, {"OC_TEST_CLI_LOG": str(target)}):
            proc = subprocess.run(
                [sys.executable, str(SCRIPT), "init", "--location", "$OC_TEST_CLI_LOG",
                 "--operator", "CompatOp", "--reason", "跨平台路径测试"],
                capture_output=True, env=os.environ.copy(), timeout=SUBPROCESS_TIMEOUT,
            )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertTrue((target / ".openclaw-changelog.json").is_file())
        self.assertTrue((target / "ledger.jsonl").is_file())

    def test_hook_paths_expand_dollar_and_percent_vars(self):
        with mock.patch.dict(os.environ, {"OC_TEST_PATH_DIR": str(self.temp)}):
            paths = oc.hook_paths({"file_path": "$OC_TEST_PATH_DIR/a.txt", "path": "${OC_TEST_PATH_DIR}/b.txt"})
        self.assertEqual([Path(p) for p in paths], [self.temp / "a.txt", self.temp / "b.txt"])
        expanded = oc.hook_paths({"notebook_path": "%TEMP%/x.ipynb"})
        self.assertTrue(expanded)
        self.assertNotIn("%TEMP%", expanded[0])
        self.assertEqual(oc.expand_path_value("~/oc-log-test"), Path.home() / "oc-log-test")


if __name__ == "__main__":
    unittest.main(verbosity=2)
