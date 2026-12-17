"""Synthetic, offline tests of the self-contained public GitHub scanner."""
from __future__ import annotations
from datetime import datetime, timedelta, timezone
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ops.github import standalone_hunter_runner as gh

TOKEN = "strong-random-sync-placeholder-aaaaaaaaaaaaaaaaaaaaaaaaaaa"
ENV = {
    "AET_PUBLIC_HUNTER_ENABLED": "true",
    "AET_GITHUB_TERMS_APPROVED": "true",
    "GITHUB_REPOSITORY": gh.OWNER,
    "GITHUB_REF": gh.MAIN,
    "GITHUB_EVENT_NAME": "workflow_dispatch",
    "AET_HUNTER_PLATFORM": "marktplaats",
    "AET_PRO_SYNC_URL": "https://aet-cars-pro.eltakech100.workers.dev/api/integrations/hunter/sync",
    "AET_HUNTER_SYNC_TOKEN": TOKEN,
}


class GithubStandaloneTests(unittest.TestCase):
    def test_legacy_large_marktplaats_state_can_be_unsealed(self):
        # Older encrypted checkpoints may contain an uncompressed 5 MB JSON
        # object. Authenticated restore must accept it within the 12 MB cap.
        import base64
        payload={"schema":"aet.hunter.state.v1","files":{
            "marktplaats_proefresultaten.json":{"cars":[{"description":"x"*5_000_000}]}}}
        with patch.object(gh,"_key",return_value=b"x"*32):
            ciphertext=gh.seal(payload,TOKEN)
            restored=gh.unseal(ciphertext,TOKEN)
        self.assertEqual(len(restored["files"]["marktplaats_proefresultaten.json"]
                             ["cars"][0]["description"]),5_000_000)

    def test_owner_and_event_permissions(self):
        for name, value in (
            ("AET_PUBLIC_HUNTER_ENABLED", "false"),
            ("AET_GITHUB_TERMS_APPROVED", "false"),
            ("GITHUB_REPOSITORY", "random/fork"),
            ("GITHUB_REF", "refs/heads/feature"),
            ("GITHUB_EVENT_NAME", "pull_request"),
            ("GITHUB_EVENT_NAME", "push"),
        ):
            with self.subTest(name=name), self.assertRaises(PermissionError):
                gh.authorize({**ENV, name: value})

    def test_first_push_cannot_start_production_even_with_bootstrap(self):
        with self.assertRaises(PermissionError):
            gh.authorize({**ENV, "GITHUB_EVENT_NAME": "push",
                          "AET_STATE_BOOTSTRAP": "true"})

    def test_missing_approval_and_enabled_flags_are_fail_closed(self):
        for updates in ({ "AET_GITHUB_TERMS_APPROVED": "" },
                        { "AET_PUBLIC_HUNTER_ENABLED": "" },
                        { "AET_GITHUB_TERMS_APPROVED": "false" }):
            with self.subTest(updates=updates), self.assertRaises(PermissionError):
                gh.authorize({**ENV, **updates})

    def test_no_private_git_auth_needed(self):
        self.assertEqual(gh.authorize(dict(ENV)), "marktplaats")
        self.assertNotIn("AET_GITHUB_TOKEN", ENV)

    def test_round_trip_and_tamper_rejection(self):
        data = {"schema": "aet.hunter.state.v1", "files": {
            "marktplaats_seen.json": {"https://example.invalid/v/1234": 17300000},
            "apify_budget.json": {"month": "2026-10", "calls": 5, "reserved_usd": 0.5}
        }}
        blob = gh.seal(data, TOKEN)
        self.assertNotIn(b"example.invalid", blob)
        self.assertEqual(gh.unseal(blob, TOKEN), data)
        corrupted = bytearray(blob)
        corrupted[-2] ^= 1
        with self.assertRaises(ValueError):
            gh.unseal(bytes(corrupted), TOKEN)
        with self.assertRaises(ValueError):
            gh.unseal(blob, "rotated-" + TOKEN)
        with self.assertRaises(ValueError):
            gh.unseal(b"not encrypted", TOKEN)

    def test_private_app_exports_are_in_encrypted_state_allowlist(self):
        for name in ("hunter_feed.json", "hunter_pro_export.json",
                     "hunter_pro_combined.json"):
            self.assertIn(name, gh.STATE_FILES)

    def test_large_marktplaats_archive_round_trips_without_losing_comparables(self):
        # A full rolling archive can exceed the old 4 MB per-file cache cap.
        # Compression is internal to encrypted state, never to scanner JSON.
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch) / "original"
            root.mkdir()
            rows = [
                {"url": f"https://www.marktplaats.nl/v/auto-s/opel/m{i}",
                 "title": f"Opel Corsa {i}", "price": 1500 + i % 300,
                 "mileage_km": 180000 + i,
                 "description": ("onderhoudshistorie compleet " * 120) + str(i)}
                for i in range(1400)
            ]
            original = root / "marktplaats_vergelijkingen.json"
            original.write_text(json.dumps(rows, ensure_ascii=False,
                                           separators=(",", ":")), encoding="utf-8")
            self.assertGreater(original.stat().st_size, gh.FILE_LIMIT)
            facebook_budget = {"month": "2026-10", "calls": 2}
            (root / "apify_budget.json").write_text(json.dumps(facebook_budget),
                                                      encoding="utf-8")
            saved = gh.collect_state(root)
            packed = saved["files"]["marktplaats_vergelijkingen.json"]
            self.assertIn(gh.MP_COMPRESSION_TAG, packed)
            self.assertEqual(saved["files"]["apify_budget.json"], facebook_budget)
            restored = gh.unseal(gh.seal(saved, TOKEN), TOKEN)
            destination = Path(scratch) / "restored"
            gh.restore_state(destination, restored)
            self.assertEqual(json.loads(
                (destination / "marktplaats_vergelijkingen.json").read_text()), rows)
            self.assertEqual(json.loads(
                (destination / "apify_budget.json").read_text()), facebook_budget)

    def test_compressed_marktplaats_archive_corruption_fails_closed(self):
        with tempfile.TemporaryDirectory() as scratch:
            state = {"files": {"marktplaats_vergelijkingen.json": {
                gh.MP_COMPRESSION_TAG: "not-valid-base64!",
                "original_size": 100,
            }}}
            with self.assertRaises(ValueError):
                gh.restore_state(Path(scratch), state)

    def test_facebook_large_state_remains_subject_to_original_file_cap(self):
        with tempfile.TemporaryDirectory() as scratch:
            path = Path(scratch) / "apify_kandidaten.json"
            path.write_text(json.dumps([{"data": "x" * (gh.FILE_LIMIT + 10)}]),
                            encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "Unbounded/non-file"):
                gh.collect_state(scratch)

    def test_unapproved_state_names_rejected(self):
        with self.assertRaises(ValueError):
            gh.seal({"schema": "aet.hunter.state.v1",
                     "files": {"../../unsafe.json": {}}}, TOKEN)

    def test_primary_catchup_and_late_triggers_share_one_window(self):
        at = datetime(2026, 12, 8, 8, 17, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            self.assertTrue(gh.claim_marktplaats_window(root, at))
            self.assertFalse(gh.claim_marktplaats_window(root, at + timedelta(minutes=50)))
            # The next primary is missing. Its fallback takes the window.
            self.assertTrue(gh.claim_marktplaats_window(root, at + timedelta(minutes=170)))
            self.assertFalse(gh.claim_marktplaats_window(root, at + timedelta(minutes=180)))
            self.assertTrue(gh.claim_marktplaats_window(root, at + timedelta(minutes=240)))
            self.assertIn("marktplaats_schedule.json", gh.collect_state(root)["files"])

    def test_late_secondary_recovers_a_missed_primary_and_first_fallback_only_once(self):
        at = datetime(2026, 12, 16, 8, 17, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            with patch('builtins.print') as report:
                self.assertTrue(gh.claim_marktplaats_window(root, at))
                self.assertFalse(gh.claim_marktplaats_window(root, at + timedelta(minutes=84)))
                self.assertTrue(gh.claim_marktplaats_window(root, at + timedelta(minutes=204)))
                self.assertTrue(any("Marktplaats te laat" in str(c) for c in report.call_args_list))
                self.assertFalse(gh.claim_marktplaats_window(root, at + timedelta(minutes=240)))
                self.assertTrue(gh.claim_marktplaats_window(root, at + timedelta(minutes=290)))
                self.assertFalse(gh.claim_marktplaats_window(root, at + timedelta(minutes=324)))

    def test_live_window_summary_has_allowlisted_timing_and_no_test_data(self):
        at = datetime(2026, 12, 17, 0, 5, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as scratch:
            path = Path(scratch) / "summary"
            env = {"GITHUB_STEP_SUMMARY": str(path), "GITHUB_EVENT_NAME": "schedule"}
            gh.report_marktplaats_window({**env, "AET_MP_SCHEDULE": "41 1-23/2 * * *"}, at, False)
            self.assertIn("inhaal2", path.read_text())
            self.assertIn("24 min", path.read_text())
            self.assertIn("Geen scan, overdracht of melding", path.read_text())
            gh.report_marktplaats_window({**env, "AET_MP_SCHEDULE": "private-data"}, at, True)
            self.assertNotIn("private-data", path.read_text())
            self.assertIn("onbekend", path.read_text())
            gh.report_marktplaats_window({**env, "GITHUB_STEP_SUMMARY": scratch}, at, True)

    def test_scheduled_duplicate_never_calls_scanner_or_receiver(self):
        with tempfile.TemporaryDirectory() as scratch:
            path = Path(scratch) / "state.enc"
            env = {**ENV, "AET_STATE_BOOTSTRAP": "true", "AET_ENCRYPTED_STATE_PATH": str(path)}
            self.assertTrue(gh.execute(env=env, platform_runner=lambda *a, **k: "synced"))
            old = path.read_bytes()
            output = Path(scratch) / "output"
            self.assertTrue(gh.execute(env={**env, "GITHUB_EVENT_NAME": "schedule",
                                            "GITHUB_OUTPUT": str(output)},
                                       platform_runner=lambda *a, **k: self.fail("duplicate scan")))
            self.assertEqual(path.read_bytes(), old)
            self.assertEqual(output.read_text(), "duplicate_window=true\n")

    def test_manual_recovery_obeys_shared_slot_and_cannot_reset_existing_state(self):
        with tempfile.TemporaryDirectory() as scratch:
            path = Path(scratch) / "state.enc"
            env = {**ENV, "AET_STATE_BOOTSTRAP":"true", "AET_ENCRYPTED_STATE_PATH":str(path)}
            self.assertTrue(gh.execute(env=env,platform_runner=lambda *a, **k:"synced"))
            original = path.read_bytes()
            for bootstrap in ("true", "false"):
                out = Path(scratch) / bootstrap
                self.assertTrue(gh.execute(env={**env, "AET_STATE_BOOTSTRAP":bootstrap,
                      "GITHUB_OUTPUT":str(out)},platform_runner=lambda *a, **k:self.fail("duplicate")))
                self.assertEqual(out.read_text(),"duplicate_window=true\n")
                self.assertEqual(path.read_bytes(),original)

    def test_schedule_refuses_to_run_without_persistent_state(self):
        with tempfile.TemporaryDirectory() as scratch:
            env = {**ENV, "GITHUB_EVENT_NAME": "schedule",
                   "AET_STATE_BOOTSTRAP": "true",
                   "AET_ENCRYPTED_STATE_PATH": str(Path(scratch) / "sealed.bin")}
            with self.assertRaisesRegex(RuntimeError, "Encrypted state missing"):
                gh.execute(env=env, platform_runner=lambda *_a, **_k: "synced")

    def test_manual_bootstrap_marktplaats_creates_ciphertext_and_syncs(self):
        with tempfile.TemporaryDirectory() as scratch:
            cache = Path(scratch) / "sealed.bin"
            env = {**ENV, "AET_STATE_BOOTSTRAP": "true",
                   "AET_ENCRYPTED_STATE_PATH": str(cache)}
            observed = []
            def stub(platform, env, persist, reload):
                observed.append(platform)
                self.assertEqual(env["AET_MODAL_LIVE_ENABLED"], "I_ACCEPT_LIVE_SCANS")
                root = Path(env["AET_HUNTER_STATE_DIR"])
                (root / "marktplaats_status.json").write_text(
                    json.dumps({"scan_health": "ok"}), encoding="utf-8")
                persist()
                return "synced"
            self.assertTrue(gh.execute(env=env, platform_runner=stub))
            self.assertEqual(observed, ["marktplaats"])
            self.assertEqual(gh.unseal(cache.read_bytes(), TOKEN)["files"]
                             ["marktplaats_status.json"]["scan_health"], "ok")

    def test_normal_run_restores_existing_budget_and_history(self):
        with tempfile.TemporaryDirectory() as scratch:
            path = Path(scratch) / "sealed.bin"
            state = {"schema": "aet.hunter.state.v1", "files": {
                "apify_budget.json": {"month": "2026-10", "calls": 51, "reserved_usd": 5.10}}}
            path.write_bytes(gh.seal(state, TOKEN))
            def stub(platform, env, persist, reload):
                root = Path(env["AET_HUNTER_STATE_DIR"])
                self.assertEqual(json.loads((root / "apify_budget.json").read_text())["calls"], 51)
                return "synced"
            self.assertTrue(gh.execute(env={**ENV, "AET_ENCRYPTED_STATE_PATH": str(path)},
                                       platform_runner=stub))
            self.assertEqual(gh.unseal(path.read_bytes(), TOKEN)["files"]
                             ["apify_budget.json"]["calls"], 51)

    def test_unhealthy_run_still_encrypts_restriction(self):
        with tempfile.TemporaryDirectory() as scratch:
            path = Path(scratch) / "sealed.bin"
            env = {**ENV, "AET_STATE_BOOTSTRAP": "true",
                   "AET_ENCRYPTED_STATE_PATH": str(path)}
            def stub(platform, env, persist, reload):
                root = Path(env["AET_HUNTER_STATE_DIR"])
                (root / "marktplaats_cooldown.json").write_text(
                    json.dumps({"__global_backoff_until__": 2000000000}),
                    encoding="utf-8")
                raise RuntimeError("blocked")
            with self.assertRaisesRegex(RuntimeError, "blocked"):
                gh.execute(env=env, platform_runner=stub)
            self.assertEqual(gh.unseal(path.read_bytes(), TOKEN)["files"]
                             ["marktplaats_cooldown.json"]["__global_backoff_until__"], 2000000000)

    def test_encrypted_pending_actor_is_retained_across_runs(self):
        with tempfile.TemporaryDirectory() as scratch:
            path = Path(scratch) / "state.enc"
            env = {**ENV,"AET_STATE_BOOTSTRAP":"true",
                   "AET_ENCRYPTED_STATE_PATH":str(path)}
            def crashed(platform,env,persist,reload):
                root = Path(env["AET_HUNTER_STATE_DIR"])
                (root / "apify_pending.json").write_text(json.dumps({
                    "actor":"hydedata~facebook-marketplace-scraper",
                    "started_at":"2026-10-23T18:20:00+00:00"}))
                persist()
                raise TimeoutError("Simulated uncertain provider response")
            with self.assertRaises(TimeoutError):
                gh.execute(env=env,platform_runner=crashed)
            saved=gh.unseal(path.read_bytes(),TOKEN)["files"]
            self.assertIn("apify_pending.json",saved)
            self.assertEqual(saved["apify_pending.json"]["actor"],
                             "hydedata~facebook-marketplace-scraper")

    def test_facebook_cannot_bootstrap_missing_budget(self):
        with tempfile.TemporaryDirectory() as scratch:
            env = {**ENV, "AET_HUNTER_PLATFORM": "facebook",
                   "AET_FACEBOOK_ENABLED": "true",
                   "AET_APIFY_MONTHLY_BUDGET_USD": "1.00",
                   "AET_APIFY_MAX_CHARGE_USD": "0.10",
                   "APIFY_TOKEN": "safe-token-value-1234567",
                   "AET_STATE_BOOTSTRAP": "true",
                   "AET_ENCRYPTED_STATE_PATH": str(Path(scratch) / "sealed.bin")}
            with self.assertRaisesRegex(RuntimeError, "Encrypted state missing"):
                gh.execute(env=env, platform_runner=lambda *_a, **_k: "synced")


if __name__ == "__main__":
    unittest.main()
