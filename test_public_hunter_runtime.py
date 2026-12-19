"""No-provider-call tests for standalone public production runtime."""
import json
import tempfile
import unittest
from datetime import datetime, timezone, timedelta
from pathlib import Path
from unittest.mock import patch
from urllib.error import URLError

import public_hunter_runtime as runtime
import public_apify_collector as apify


class StandaloneRuntimeTests(unittest.TestCase):
    def test_marktplaats_progress_reports_only_aggregates_and_no_network(self):
        from unittest.mock import patch
        messages=[]
        def scanner():
            messages.append("scanned")
            return "ok"
        self.assertEqual(runtime.run_scanner_with_progress(
            scanner, interval_seconds=120,
            emit=lambda text: messages.append(text)), "ok")
        self.assertEqual(messages[1], "scanned")
        self.assertEqual(len(messages), 2)
        self.assertTrue(messages[0].startswith("marktplaats: scan gestart"))
        self.assertNotIn("http", messages[0].lower())

    def test_progress_respects_the_offline_buffer_and_silent_scanner(self):
        import io, contextlib
        output, sink = io.StringIO(), io.StringIO()
        def silent_scan():
            with contextlib.redirect_stdout(sink):
                print("private")
                return "ok"
        with contextlib.redirect_stdout(output):
            self.assertEqual(runtime.run_scanner_with_progress(silent_scan), "ok")
        self.assertIn("marktplaats: scan gestart", output.getvalue())
        self.assertNotIn("private", output.getvalue())
        self.assertEqual(sink.getvalue(), "private\n")

    def test_marktplaats_progress_cleans_up_even_on_error(self):
        from unittest.mock import patch
        with self.assertRaisesRegex(ValueError,"scanner failed"):
            runtime.run_scanner_with_progress(
                lambda: (_ for _ in ()).throw(ValueError("scanner failed")),
                emit=lambda text: None)
        with self.assertRaises(ValueError):
            runtime.run_scanner_with_progress(
                lambda: None,interval_seconds=0,emit=lambda text: None)

    def test_scan_counters_do_not_expose_private_data(self):
        good={"search_pages_requested":28,"detail_pages_attempted":101,
              "requests_attempted_total":129,
              "seller_name":"private", "url":"https://example.test"}
        self.assertEqual(runtime.safe_scan_counters(good),(28,101,129))
        for invalid in ({**good,"detail_pages_attempted":True},
                        {**good,"search_pages_requested":146},
                        {**good,"requests_attempted_total":"129"},
                        {"seller_name":"private"}):
            self.assertIsNone(runtime.safe_scan_counters(invalid))


    def test_safe_price_confirmation_telemetry_is_aggregate_only(self):
        status = {"detail_pages_attempted":80, "detail_errors":3,
                  "fixed_price_candidates":5, "fixed_private_candidates":2,
                  "bidding_or_request_candidates":15,
                  "search_cards_considered":600,
                  "search_cards_with_visible_price":240,
                  "title": "private listing information",
                  "seller_name": "private"}
        self.assertEqual(
            runtime.safe_marktplaats_price_quality(status),
            {"details":80, "errors":3, "fixed":5, "private":2,
             "bid_or_request":15, "cards":600,
             "visible_price_cards":240})
        for changes in ({"detail_pages_attempted":True},
                        {"fixed_private_candidates":6},
                        {"fixed_price_candidates":81},
                        {"detail_errors":81},
                        {"bidding_or_request_candidates":77},
                        {"search_cards_with_visible_price":601},
                        {"search_cards_considered":"600"},
                        {"detail_pages_attempted":146}):
            self.assertIsNone(runtime.safe_marktplaats_price_quality(
                {**status, **changes}))
        self.assertIsNone(runtime.safe_marktplaats_price_quality({}))

    def test_research_funnel_counters_reject_untrusted_or_inconsistent_data(self):
        values={'source_records':9,'eligible':4,'stale':1,'dealer':1,
                'technical_risk':1,'price_ineligible':2,
                'previously_delivered':1,'duplicate':1,
                'unique_after_filter':2,'selected':2,
                'selected_unknown_seller':1,'selected_search_cards':0,
                'selected_fixed_prices':2,'selected_bid_prices':0}
        self.assertEqual(
            runtime.safe_marktplaats_research_counts({'research_diagnostics':values}),
            {**dict.fromkeys(('invalid_or_excluded','vehicle_warnings',
                              'unverified_seller_bid','outside_almere_area'),0),**values})
        for modified in ({**values,'source_records':8},
                         {**values,'dealer':True},
                         {**values,'selected_search_cards':2},
                         {**values,'stale':20001}):
            self.assertIsNone(runtime.safe_marktplaats_research_counts(
                {'research_diagnostics':modified}))
        self.assertIsNone(runtime.safe_marktplaats_research_counts({}))

    def test_regional_exclusions_preserve_live_funnel(self):
        values = {'source_records': 5, 'eligible': 2, 'outside_almere_area': 3,
                  'unique_after_filter': 2, 'selected': 2, 'selected_fixed_prices': 2}
        result = runtime.safe_marktplaats_research_counts({'research_diagnostics': values})
        self.assertIsNotNone(result)
        self.assertEqual(result['outside_almere_area'], 3)
        self.assertIsNone(runtime.safe_marktplaats_research_counts(
            {'research_diagnostics': {**values, 'outside_almere_area': 2}}))

    def test_price_funnel_counts_reject_inconsistent_or_excess_bids(self):
        valid={'source_records':3,'eligible':3,'unique_after_filter':3,
               'selected':3,'selected_fixed_prices':2,
               'selected_bid_prices':1,'selected_search_cards':0}
        self.assertEqual(
            runtime.safe_marktplaats_research_counts(
                {'research_diagnostics':valid})['selected_bid_prices'], 1)
        for change in ({'selected_bid_prices':3},
                       {'selected_bid_prices':True},
                       {'selected_fixed_prices':0},
                       {'selected_search_cards':3}):
            self.assertIsNone(runtime.safe_marktplaats_research_counts(
                {'research_diagnostics':{**valid,**change}}))

    def test_allowlisted_provider_preflight_reason_never_prints_untrusted_text(self):
        self.assertEqual(runtime.provider_preflight_label({
            'preflight_reason':'apify_remaining_included_credit_low'}),
            'apify_remaining_included_credit_low')
        self.assertEqual(runtime.provider_preflight_label({
            'preflight_reason':'provider_gate_unknown'}),
            'provider_gate_unknown')
        self.assertIsNone(runtime.provider_preflight_label({
            'preflight_reason':'token=private https://bad.example'}))
        self.assertIsNone(runtime.provider_preflight_label({}))

    def test_public_discovery_telemetry_is_bounded_and_only_numeric(self):
        counters={"new_detail_links_planned":44,
                  "recheck_detail_links_planned":26,
                  "new_delivery_detail_links_planned":61,
                  "already_delivered_detail_links_planned":9,
                  "seller_name":"PRIVATE NEVER LOG",
                  "url":"https://example.invalid"}
        self.assertEqual(runtime.safe_marktplaats_discovery_counts(counters),
                         (44,26,61,9))
        for bad in (
                {**counters,"new_delivery_detail_links_planned":True},
                {**counters,"already_delivered_detail_links_planned":-1},
                {**counters,"new_detail_links_planned":146},
                {**counters,"new_detail_links_planned":"44"},
                {**counters,"already_delivered_detail_links_planned":10},
                {}):
            self.assertIsNone(runtime.safe_marktplaats_discovery_counts(bad))

    def test_unhealthy_scan_logs_only_bounded_diagnostic_counts(self):
        status = {"scan_health": "partial_errors", "search_errors": 1,
                  "detail_errors": 0, "blocked_this_run": False,
                  "seller_name": "PRIVATE NEVER LOG",
                  "url": "https://example.invalid"}
        self.assertEqual(runtime.safe_marktplaats_failure_summary(status),
                         ("partial_errors", 1, 0, False))
        for bad in ({**status, "scan_health": "PRIVATE NEVER LOG"},
                    {**status, "search_errors": "1"},
                    {**status, "detail_errors": 146},
                    {**status, "blocked_this_run": "false"},
                    {**status, "search_errors": True},
                    {}):
            self.assertIsNone(runtime.safe_marktplaats_failure_summary(bad))
        self.assertEqual(runtime.safe_marktplaats_failure_summary(
            {**status, "scan_health": "blocked",
             "search_errors": 0, "blocked_this_run": True}),
            ("blocked", 0, 0, True))

    def test_delivery_checkpoint_continuity_reports_counts_only(self):
        existing = {"marktplaats": {
            "marktplaats:m123456": "0"*64,
            "marktplaats:m222222": "1"*64},
            "facebook": {"facebook:999999999": "a"*64}}
        self.assertEqual(runtime.checkpoint_history_count(existing, "marktplaats"), 2)
        self.assertEqual(runtime.checkpoint_history_count(existing, "facebook"), 1)
        self.assertEqual(runtime.checkpoint_history_count(
            {"marktplaats": {}, "facebook": {}}, "marktplaats"), 0)
        for broken, source in [
            ({}, "marktplaats"),
            ({"marktplaats": []}, "marktplaats"),
            (existing, "untrusted"),
            ({"marktplaats": {str(n): "0"*64 for n in range(3001)}},
             "marktplaats"),
        ]:
            with self.subTest(source=source), self.assertRaises(ValueError):
                runtime.checkpoint_history_count(broken, source)

    def test_explicit_live_gate_precedes_all_network_and_sync(self):
        self.assertEqual(runtime.run_platform("marktplaats", env={}), "disabled")
        self.assertEqual(runtime.run_platform("facebook", env={}), "disabled")

    def test_scan_ids_stable_within_github_run_and_private_status_sanitized(self):
        cfg={"GITHUB_RUN_ID":"456789123", "GITHUB_RUN_ATTEMPT":"2"}
        self.assertEqual(runtime.durable_scan_identity(cfg),("456789123","1"))
        self.assertEqual(runtime.durable_scan_identity(
            {**cfg,"GITHUB_RUN_ATTEMPT":"3"}),("456789123","1"))
        invalid={"GITHUB_RUN_ID":"123abc","GITHUB_RUN_ATTEMPT":"1"}
        ident=runtime.durable_scan_identity(invalid)
        self.assertTrue(ident[0].isdigit())
        self.assertEqual(ident[1],"1")
        self.assertEqual(runtime.provider_status_label({"status":"provider_pending"}),
                         "provider_pending")
        self.assertEqual(runtime.provider_status_label({
            "status":"https://untrusted.example/secrets"}),"unknown")

    def test_aet_pro_sync_receipt_is_bounded_and_requires_true(self):
        import hunter_sync
        endpoint=("https://aet-cars-pro.eltakech100.workers.dev"
                  "/api/integrations/hunter/sync")
        token="x"*26
        responses=[
            (b'{"received":true,"count":2}',True),
            (b'{"received":false}',False),
            (b'{"received":"true"}',False),
            (b'[]',False),
            (b'not-json',False),
            (b'{' + b'x'*70_000 + b'}',False)
        ]
        class Reply:
            status=200
            def __init__(self,raw):self.raw=raw
            def __enter__(self):return self
            def __exit__(self,*args):return False
            def read(self,n):return self.raw[:n]
        class Opener:
            def __init__(self,raw):self.raw=raw
            def open(self,request,timeout=0):
                self_outer.assertEqual(request.get_method(),"POST")
                self_outer.assertEqual(timeout,20)
                return Reply(self.raw)
        self_outer=self
        for raw,valid in responses:
            with self.subTest(valid=valid,size=len(raw)):
                with patch.object(hunter_sync,"build_opener",
                                  return_value=Opener(raw)):
                    if valid:
                        result=hunter_sync.send({"test":True},endpoint,token)
                        self.assertIs(result["received"],True)
                    else:
                        with self.assertRaises(ValueError):
                            hunter_sync.send({"test":True},endpoint,token)

    def test_hundred_car_receipt_must_match_scan_and_exact_count(self):
        """A 100-capable Worker may not silently retain only the old 30."""
        import hunter_sync
        import json
        endpoint = ("https://aet-cars-pro.eltakech100.workers.dev"
                    "/api/integrations/hunter/sync")
        token = "x" * 26
        scan_id = "marktplaats:12345:1"
        def packet(n):
            return {"scan": {"id": scan_id,
                             "candidate_ids": ["marktplaats:m"+str(i)
                                               for i in range(n)]}}
        class Reply:
            status = 200
            def __init__(self, body): self.body = json.dumps(body).encode()
            def __enter__(self): return self
            def __exit__(self, *args): return False
            def read(self, n): return self.body[:n]
        class Opener:
            def __init__(self, body): self.body = body
            def open(self, request, timeout=20):
                return Reply(self.body)
        success = {"received": True, "scan_id": scan_id,
                   "accepted_candidate_count": 100}
        with patch.object(hunter_sync, "build_opener",
                          return_value=Opener(success)):
            self.assertEqual(hunter_sync.send(packet(100), endpoint, token),
                             success)
        # Existing deployed Workers remain compatible with small batches.
        with patch.object(hunter_sync, "build_opener",
                          return_value=Opener({"received": True})):
            self.assertTrue(hunter_sync.send(packet(30), endpoint, token)
                            ["received"])
        rejected = [
            {"received": True},
            {"received": True, "count": 100},
            {"received": True, "scan_id": scan_id,
             "accepted_candidate_count": 30},
            {"received": True, "scan_id": scan_id,
             "accepted_candidate_count": "100"},
            {"received": True, "scan_id": "wrong",
             "accepted_candidate_count": 100},
            {"received": True, "accepted_candidate_count": 100},
        ]
        for body in rejected:
            with self.subTest(body=body):
                with patch.object(hunter_sync, "build_opener",
                                  return_value=Opener(body)):
                    with self.assertRaises(ValueError):
                        hunter_sync.send(packet(100), endpoint, token)
        # Never accept a response that lies about count, even under 30.
        with patch.object(hunter_sync, "build_opener",
                          return_value=Opener({"received": True,
                                               "accepted_candidate_count": 2})):
            with self.assertRaises(ValueError):
                hunter_sync.send(packet(1), endpoint, token)

    def test_small_and_empty_production_packets_need_exact_receipts(self):
        import hunter_sync
        import json
        from urllib.error import HTTPError
        from unittest.mock import MagicMock
        endpoint = "https://aet-cars-pro.eltakech100.workers.dev/api/integrations/hunter/sync"
        packet = {"scan":{"source":"marktplaats","platform":"marktplaats",
                          "id":"marktplaats:3123:1","candidate_ids":["marktplaats:m121"]}}
        token = "x"*26
        success = dict(received=True,scan_id=packet['scan']['id'],accepted_candidate_count=1,
                       observed=1,added=1,updated=0,unchanged=0)
        def reply(data):
            obj=MagicMock()
            obj.__enter__.return_value.status=200
            obj.__enter__.return_value.read.return_value=json.dumps(data).encode()
            return obj
        with patch.object(hunter_sync,"build_opener") as client, patch.object(hunter_sync.time,"sleep") as pause:
            call=client.return_value.open
            for data in ({"received":True},dict(success,observed=True),dict(success,updated=1),
                         dict(success,added=False),dict(success,unchanged=None)):
                call.return_value=reply(data)
                with self.assertRaises(ValueError):
                    hunter_sync.send(packet,endpoint,token)
            call.reset_mock()
            call.side_effect=[HTTPError(endpoint,500,"retry",{},None),
                              HTTPError(endpoint,429,"wait",{"Retry-After":"9"},None),reply(success)]
            self.assertEqual(hunter_sync.send(packet,endpoint,token),success)
            self.assertEqual([x.args[0] for x in pause.call_args_list],[2,9])
            self.assertEqual(len({x.args[0].data for x in call.call_args_list}),1)
            for code,headers in [(409,{}),(401,{}),(503,{"Retry-After":"120"})]:
                call.reset_mock()
                call.side_effect=HTTPError(endpoint,code,"stop",headers,None)
                with self.assertRaises(ValueError):
                    hunter_sync.send(packet,endpoint,token)
                self.assertEqual(call.call_count,1)
            packet["scan"]["candidate_ids"]=[]
            call.side_effect=None
            call.return_value=reply({"received":True})
            with self.assertRaises(ValueError):
                hunter_sync.send(packet,endpoint,token)
            call.return_value=reply(dict(received=True,scan_id=packet['scan']['id'],
                                         accepted_candidate_count=0,notification="replay"))
            self.assertTrue(hunter_sync.send(packet,endpoint,token)['received'])

    def test_pro_endpoint_rejects_other_origins_and_token_in_url(self):
        token = "x" * 26
        good = "https://aet-cars-pro.eltakech100.workers.dev/api/integrations/hunter/sync"
        self.assertEqual(runtime.require_sync({"AET_PRO_SYNC_URL":good,
                            "AET_HUNTER_SYNC_TOKEN":token})[0], good)
        for url in ("http://" + good.removeprefix("https://"),
                    "https://evil.example/api/integrations/hunter/sync",
                    good + "?token=leak",
                    "https://user:pass@aet-cars-pro.eltakech100.workers.dev/api/integrations/hunter/sync"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                runtime.require_sync({"AET_PRO_SYNC_URL":url, "AET_HUNTER_SYNC_TOKEN":token})

    def test_live_gate_requires_sync_even_before_scanning(self):
        for source in ("marktplaats", "facebook"):
            cfg = {"AET_MODAL_LIVE_ENABLED":"I_ACCEPT_LIVE_SCANS",
                   "AET_FACEBOOK_ENABLED":"true"}
            with self.subTest(source=source), self.assertRaises(ValueError):
                runtime.run_platform(source, env=cfg)



    def test_same_ids_with_updated_content_get_a_different_scan_identity(self):
        old=[{"id":"marktplaats:m55001","content_hash":"a"*64},
             {"id":"marktplaats:m55002","content_hash":"b"*64}]
        revised=[{**old[0],"content_hash":"c"*64},old[1]]
        from public_hunter_runtime import stable_marktplaats_batch_run_id as key
        self.assertEqual(key("12345",old),key("12345",list(reversed(old))))
        self.assertNotEqual(key("12345",old),key("12345",revised))
        with self.assertRaises(ValueError):
            key("12345",[{"id":"marktplaats:m55001","content_hash":"x"*64}])

    def test_batch_idempotency_is_bound_to_content_not_chunk_position(self):
        a={"id":"marktplaats:m10001"}
        b={"id":"marktplaats:m10002"}
        run="123456789"
        both=runtime.stable_marktplaats_batch_run_id(run,[a,b])
        self.assertEqual(both,runtime.stable_marktplaats_batch_run_id(run,[b,a]))
        self.assertNotEqual(both,runtime.stable_marktplaats_batch_run_id(run,[b]))
        self.assertNotEqual(both,runtime.stable_marktplaats_batch_run_id("123456790",[a,b]))
        self.assertTrue(both.isascii() and both.isdigit())
        self.assertLess(len(both),50)
        for invalid in ([a,a],[{"id":"facebook:10001"}],[{"url":"secret"}]):
            with self.assertRaises(ValueError):
                runtime.stable_marktplaats_batch_run_id(run,invalid)

    def test_provider_spending_fails_closed(self):
        for env in ({"AET_APIFY_MONTHLY_BUDGET_USD":"0"}, {"AET_APIFY_MONTHLY_BUDGET_USD":"NaN"},
                    {"AET_APIFY_MONTHLY_BUDGET_USD":"2","AET_APIFY_MAX_CHARGE_USD":"NaN"}):
            with self.subTest(env=env), self.assertRaises(ValueError):
                apify.bounded_budget(env)

    def test_provider_quota_is_reserved_and_committed_before_request(self):
        now = datetime.now(timezone.utc)
        env = {"AET_FACEBOOK_ENABLED":"true", "APIFY_TOKEN":"safe-token-value-1234567",
               "AET_APIFY_MONTHLY_BUDGET_USD":"0.20", "AET_APIFY_MAX_CHARGE_USD":"0.10"}
        with tempfile.TemporaryDirectory() as d:
            marks = []
            def provider(token, cap):
                data = json.loads((Path(d)/"apify_budget.json").read_text())
                marks.append(("provider_after_reservation", data["calls"], cap))
                return [
                    {"url":"https://www.facebook.com/marketplace/item/123456789/",
                     "title":"Opel Corsa 2012", "price":950,
                     "listedAt":now.isoformat(), "mileage_km":165000,
                     "seller_type":"particulier"},
                    {"url":"https://www.facebook.com/marketplace/item/987654321/",
                     "title":"Los stuurwiel Opel Corsa", "price":50,
                     "listedAt":now.isoformat()},
                ]
            def persist():marks.append(("persist",))
            status = apify.collect(d, env, persist, request_fn=provider, now=now,
                                   account_check=lambda token, cap: True)
            self.assertEqual(status["status"], "ok")
            self.assertEqual(status["accepted"], 1)
            # Reserve and pending-Actor marker are BOTH durably saved
            # before the first billable provider POST.
            self.assertEqual(marks[:2],[("persist",),("persist",)])
            self.assertEqual(marks[2][0], "provider_after_reservation")
            self.assertEqual(marks[2][1], 1)
            stored = json.loads((Path(d)/"apify_kandidaten.json").read_text())
            self.assertEqual(len(stored), 1)
            self.assertEqual(stored[0]["title"], "Opel Corsa 2012")
            budget = json.loads((Path(d)/"apify_budget.json").read_text())
            self.assertEqual(budget["calls"], 1)
            apify.reserve(d, env, persist, now=now)
            apify.reserve(d, env, persist, now=now)
            apify.reserve(d, env, persist, now=now)
            with self.assertRaises(ValueError):
                apify.reserve(d, env, persist, now=now)

    def test_provider_failed_request_is_still_counted(self):
        env = {"AET_FACEBOOK_ENABLED":"true", "APIFY_TOKEN":"safe-token-value-1234567",
               "AET_APIFY_MONTHLY_BUDGET_USD":"1.00", "AET_APIFY_MAX_CHARGE_USD":"0.10"}
        with tempfile.TemporaryDirectory() as d:
            counts = []
            status = apify.collect(d, env, lambda: counts.append(1),
                                   request_fn=lambda token, cap: (_ for _ in ()).throw(URLError("network")),
                                   account_check=lambda token, cap: True)
            self.assertEqual(status["status"], "request_failed")
            self.assertEqual(json.loads((Path(d)/"apify_budget.json").read_text())["calls"], 1)
            self.assertGreaterEqual(len(counts), 2)

    def test_apify_token_goes_in_header_not_url(self):
        seen = {}
        class Reply:
            status = 200
            def __enter__(self):return self
            def __exit__(self,*args):return False
            def read(self,n):return b"[]"
        class Opener:
            def open(self, request, timeout=0):
                seen["url"] = request.full_url
                seen["authorization"] = request.get_header("Authorization")
                return Reply()
        self.assertEqual(apify.fetch_actor("safe-token-value-1234567", 0.10, Opener()), [])
        self.assertTrue(seen["authorization"].startswith("Bearer "))
        self.assertNotIn("safe-token", seen["url"])
        self.assertIn("maxTotalChargeUsd=0.1", seen["url"])
        self.assertIn("maxItems=80", seen["url"])
        self.assertNotIn("maxPaidDatasetItems", seen["url"])

    def test_hunter_envelope_compatible_with_original_aet_pro(self):
        from hunter_sync import envelope
        now = datetime.now(timezone.utc)
        batch = {"schema": "aet-pro.hunter.v2", "candidates": [
            {"id": "marktplaats:m1234", "source":"marktplaats"}]}
        status = {"checked_at":now.isoformat(), "scan_health":"ok"}
        package = envelope("marktplaats", 1234, 1, now=now,
                           combined=batch, source_status=status)
        self.assertEqual(package["schema"], "aet-pro.hunter.sync.v1")
        self.assertEqual(package["scan"]["candidate_ids"], ["marktplaats:m1234"])
        self.assertEqual(package["batch"], batch)


    def test_real_public_export_pipeline_without_marketplace_network(self):
        import scanner
        import hunter_sync
        import hunter_feed
        import hunter_pro_combined
        import facebook_hunter
        now = datetime.now(timezone.utc)
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            env = {
                "AET_MODAL_LIVE_ENABLED": "I_ACCEPT_LIVE_SCANS",
                "AET_PRO_SYNC_URL":
                  "https://aet-cars-pro.eltakech100.workers.dev/api/integrations/hunter/sync",
                "AET_HUNTER_SYNC_TOKEN": "x" * 26,
                "AET_HUNTER_STATE_DIR": d,
            }
            previous_roots = (hunter_feed.ROOT, hunter_pro_combined.OUTPUT,
                              hunter_sync.ROOT, facebook_hunter.ROOT)
            stages, payloads = [], []
            def fake_scanner():
                (root / "marktplaats_status.json").write_text(json.dumps(
                    {"checked_at": now.isoformat(), "scan_health": "ok",
                     "candidate_count": 0}), encoding="utf-8")
                (root / "marktplaats_proefresultaten.json").write_text("[]",
                    encoding="utf-8")
                (root / "marktplaats_handmatig_controleren.json").write_text("[]",
                    encoding="utf-8")
                stages.append("scanner")
            def fake_sync(payload, endpoint, token):
                self.assertEqual(stages[:3], ["reload", "scanner", "persist"])
                self.assertEqual(endpoint, env["AET_PRO_SYNC_URL"])
                self.assertEqual(token, "x" * 26)
                payloads.append(payload)
                return {"received": True}
            try:
                with patch.object(scanner, "main", side_effect=fake_scanner):
                    with patch.object(hunter_sync, "send", side_effect=fake_sync):
                        outcome = runtime.run_platform(
                            "marktplaats", env=env,
                            persist=lambda: stages.append("persist"),
                            reload=lambda: stages.append("reload"))
                self.assertEqual(outcome, "synced")
                self.assertEqual((hunter_feed.ROOT, hunter_pro_combined.OUTPUT,
                                  hunter_sync.ROOT, facebook_hunter.ROOT),previous_roots)
                self.assertEqual(len(payloads), 1)
                for filename in ("hunter_feed.json", "hunter_pro_export.json",
                                 "hunter_pro_combined.json"):
                    self.assertTrue((root / filename).is_file(), filename)
                self.assertEqual(
                    json.loads((root / "hunter_feed.json").read_text())["version"], 1)
                self.assertEqual(
                    json.loads((root / "hunter_pro_export.json").read_text())["schema"],
                    "aet-pro.hunter.v1")
                self.assertEqual(
                    json.loads((root / "hunter_pro_combined.json").read_text())["schema"],
                    "aet-pro.hunter.v2")
                self.assertEqual(len(payloads), 1)
                self.assertEqual(payloads[0]["schema"], "aet-pro.hunter.sync.v1")
                self.assertEqual(payloads[0]["batch"]["schema"], "aet-pro.hunter.v2")
                self.assertEqual(payloads[0]["scan"]["platform"], "marktplaats")
                self.assertEqual(payloads[0]["scan"]["candidate_ids"], [])
                self.assertGreaterEqual(stages.count("persist"), 2)
            finally:
                (hunter_feed.ROOT, hunter_pro_combined.OUTPUT,
                 hunter_sync.ROOT, facebook_hunter.ROOT) = previous_roots



    def test_previous_green_marktplaats_status_cannot_be_reused_by_failed_scan(self):
        import scanner
        import hunter_sync
        now = datetime.now(timezone.utc)
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "marktplaats_status.json").write_text(json.dumps({
                "checked_at": now.isoformat(), "scan_health": "ok",
                "candidate_count": 5}), encoding="utf-8")
            env = {
                "AET_MODAL_LIVE_ENABLED": "I_ACCEPT_LIVE_SCANS",
                "AET_PRO_SYNC_URL":
                  "https://aet-cars-pro.eltakech100.workers.dev/api/integrations/hunter/sync",
                "AET_HUNTER_SYNC_TOKEN": "x" * 26,
                "AET_HUNTER_STATE_DIR": folder,
            }
            sent = []
            # Simulate a scanner that returns normally WITHOUT writing a
            # new status file. The old status is only seconds old and green.
            with (patch.object(scanner, "main", return_value=None),
                  patch.object(hunter_sync, "send",
                               side_effect=lambda *args: sent.append(args)),
                  patch.object(runtime, "receiver_marktplaats_limit",
                               return_value=30)):
                result = runtime.run_platform("marktplaats", env=env)
            self.assertEqual(result, "unhealthy")
            self.assertEqual(sent, [])
            self.assertFalse((root / "hunter_pro_combined.json").exists())

    def test_archived_marktplaats_research_does_not_reappear_as_new_pro_leads(self):
        """A healthy empty scan may preserve a historical snapshot, never a new lead."""
        import scanner
        import hunter_feed
        import hunter_pro_combined
        import hunter_sync
        now = datetime.now(timezone.utc)
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            env = {
                "AET_MODAL_LIVE_ENABLED": "I_ACCEPT_LIVE_SCANS",
                "AET_PRO_SYNC_URL":
                    "https://aet-cars-pro.eltakech100.workers.dev/api/integrations/hunter/sync",
                "AET_HUNTER_SYNC_TOKEN": "x" * 26,
                "AET_HUNTER_STATE_DIR": folder,
            }
            historical = {
                "version": 1, "generated_at": now.isoformat(),
                "scan_checked_at": now.isoformat(), "archived": True,
                "count": 1, "cars": [{
                    "url": "https://www.marktplaats.nl/v/auto-s/opel/m12345678-test",
                    "title": "TEST Opel Corsa 2008", "seller_type": "particulier",
                    "location":"Almere", "distance_almere_m":1200, "price_type": "FIXED", "price": 950,
                    "checked_at": now.isoformat(), "year": 2008,
                    "mileage_km": 195000,
                }],
            }
            sent = []
            def scan():
                (root / "marktplaats_status.json").write_text(json.dumps({
                    "checked_at": now.isoformat(), "scan_health": "ok"}))
            def send(batch, *_):
                sent.append(batch)
                return {"received": True}
            with (patch.object(scanner, "main", side_effect=scan),
                  patch.object(hunter_feed, "build", return_value=historical),
                  patch.object(runtime, "receiver_marktplaats_limit", return_value=30),
                  patch.object(hunter_sync, "send", side_effect=send)):
                self.assertEqual(runtime.run_platform("marktplaats", env=env), "synced")
            self.assertEqual(len(sent), 1)
            self.assertEqual(sent[0]["scan"]["candidate_ids"], [])
            self.assertEqual(sent[0]["batch"]["platform_counts"]["marktplaats"], 0)
            self.assertEqual(json.loads((root / "hunter_pro_export.json").read_text())
                             ["count"], 1, "Historical records remain inspectable")
            self.assertEqual(json.loads((root / "hunter_pro_combined.json").read_text())
                             ["platform_counts"]["marktplaats"], 0)
            self.assertEqual(json.loads((root / "hunter_feed.json").read_text())
                             ["count"], 1)



    def test_hundred_distinct_new_only_ads_split_at_legacy_receiver_limit(self):
        """100 genuinely unseen ads means 30+30+30+10, then 20, then zero; never updates."""
        import scanner
        import hunter_feed
        import hunter_sync
        now = datetime.now(timezone.utc)
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            env = {
                "AET_MODAL_LIVE_ENABLED": "I_ACCEPT_LIVE_SCANS",
                "AET_PRO_SYNC_URL":
                    "https://aet-cars-pro.eltakech100.workers.dev/api/integrations/hunter/sync",
                "AET_HUNTER_SYNC_TOKEN": "x" * 26,
                "AET_HUNTER_STATE_DIR": folder,
                "GITHUB_RUN_ID": "123456789",
                "GITHUB_RUN_ATTEMPT": "1",
            }
            records = [{
                "url": "https://www.marktplaats.nl/v/auto-s/opel/m"
                       + str(87654000 + n) + "-corsa-test",
                "title": "TEST Opel Corsa 2012 " + str(n),
                "seller_type": "particulier", "location":"Almere", "distance_almere_m":1200, "price_type": "FIXED",
                "price": 850 + n, "year": 2012, "mileage_km": 160000,
                "checked_at": now.isoformat(),
                "potential_category": "vaste_prijs",
            } for n in range(120)]
            feed = {"version": 1, "generated_at": now.isoformat(),
                    "scan_checked_at": now.isoformat(), "archived": False,
                    "count": len(records), "cars": records}
            sent = []
            def scan():
                (root / "marktplaats_status.json").write_text(json.dumps({
                    "checked_at": now.isoformat(), "scan_health": "ok"}))
            def send(packet, *_):
                sent.append(packet)
                return {"received": True}
            with (patch.object(scanner, "main", side_effect=scan),
                  patch.object(hunter_feed, "build", return_value=feed),
                  patch.object(runtime, "receiver_marktplaats_limit", return_value=30),
                  patch.object(hunter_sync, "send", side_effect=send)):
                self.assertEqual(runtime.run_platform("marktplaats", env=env), "synced")
                self.assertEqual([len(x["scan"]["candidate_ids"]) for x in sent],
                                 [30, 30, 30, 10])
                self.assertEqual(len({id_ for packet in sent
                    for id_ in packet["scan"]["candidate_ids"]}), 100)
                self.assertNotEqual(sent[0]["scan"]["id"], sent[1]["scan"]["id"])
                first = {id_ for packet in sent
                         for id_ in packet["scan"]["candidate_ids"]}
                sent.clear()
                records[0]["price"] = 450  # prior ad is UPDATED, not new
                self.assertEqual(runtime.run_platform("marktplaats", env=env), "synced")
                self.assertEqual([len(x["scan"]["candidate_ids"]) for x in sent], [20])
                second = set(sent[0]["scan"]["candidate_ids"])
                self.assertFalse(first & second)
                sent.clear()
                self.assertEqual(runtime.run_platform("marktplaats", env=env), "synced")
                self.assertEqual([len(x["scan"]["candidate_ids"]) for x in sent], [0])


    def test_delivery_history_filters_new_pool_before_selection(self):
        import hunter_feed
        import hunter_sync
        import scanner
        from hunter_delivery_delta import load, acknowledge, fingerprint
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            old={"marktplaats:m"+str(50000+i):
                 fingerprint({"id":"marktplaats:m"+str(50000+i),
                              "source":"marktplaats"})
                 for i in range(300)}
            acknowledge(root,"marktplaats",old)
            now=datetime.now(timezone.utc)
            captured=[]
            def scan():
                (root/"marktplaats_status.json").write_text(json.dumps({
                    "scan_health":"ok","checked_at":now.isoformat()}))
            def build(*args,**kwargs):
                captured.append(kwargs)
                return {"version":1,"generated_at":now.isoformat(),
                        "scan_checked_at":now.isoformat(),"cars":[]}
            cfg={"AET_MODAL_LIVE_ENABLED":"I_ACCEPT_LIVE_SCANS",
                 "AET_PRO_SYNC_URL":
                   "https://aet-cars-pro.eltakech100.workers.dev/api/integrations/hunter/sync",
                 "AET_HUNTER_SYNC_TOKEN":"x"*26,
                 "AET_HUNTER_STATE_DIR":folder}
            with (patch.object(scanner,"main",side_effect=scan),
                  patch.object(hunter_feed,"build",side_effect=build),
                  patch.object(runtime,"receiver_marktplaats_limit",return_value=30),
                  patch.object(hunter_sync,"send",return_value={"received":True})):
                self.assertEqual(runtime.run_platform("marktplaats",env=cfg),
                                 "synced")
            self.assertEqual(len(captured),2)
            self.assertNotIn("excluded_listing_ids",captured[0])
            self.assertEqual(captured[1]["limit"],300)
            self.assertIn("m50000",captured[1]["excluded_listing_ids"])
            self.assertEqual(len(captured[1]["excluded_listing_ids"]),300)

    def test_partial_batch_failure_retains_first_batch_without_duplicates(self):
        import scanner
        import hunter_feed
        import hunter_sync
        now = datetime.now(timezone.utc)
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            env = {"AET_MODAL_LIVE_ENABLED": "I_ACCEPT_LIVE_SCANS",
                   "AET_PRO_SYNC_URL":
                       "https://aet-cars-pro.eltakech100.workers.dev/api/integrations/hunter/sync",
                   "AET_HUNTER_SYNC_TOKEN": "x"*26,
                   "AET_HUNTER_STATE_DIR": folder,
                   "GITHUB_RUN_ID": "456789987",
                   "GITHUB_RUN_ATTEMPT": "1"}
            items = [{"url": "https://www.marktplaats.nl/v/auto-s/opel/m"
                      + str(65432000+n) + "-test",
                      "title": "TEST Opel Corsa", "seller_type": "particulier",
                      "location":"Almere", "distance_almere_m":1200, "price_type": "FIXED", "price": 700+n,
                      "year": 2010, "mileage_km": 180000,
                      "checked_at": now.isoformat()} for n in range(50)]
            feed = {"version": 1, "generated_at": now.isoformat(),
                    "scan_checked_at": now.isoformat(), "cars": items}
            attempts = []
            def scan():
                (root/"marktplaats_status.json").write_text(json.dumps({
                    "checked_at": now.isoformat(), "scan_health": "ok"}))
            def failing_send(packet, *_):
                attempts.append(packet)
                if len(attempts) == 2:
                    raise RuntimeError("Receiver temporarily failed")
                return {"received": True}
            with (patch.object(scanner, "main", side_effect=scan),
                  patch.object(hunter_feed, "build", return_value=feed),
                  patch.object(runtime, "receiver_marktplaats_limit", return_value=30),
                  patch.object(hunter_sync, "send", side_effect=failing_send)):
                with self.assertRaisesRegex(RuntimeError, "temporarily failed"):
                    runtime.run_platform("marktplaats", env=env)
                self.assertEqual(len(__import__('hunter_delivery_delta').load(root)["marktplaats"]), 30)
                accepted = set(attempts[0]["scan"]["candidate_ids"])
                first_batch_scan_id = attempts[0]["scan"]["id"]
                failed_tail_scan_id = attempts[1]["scan"]["id"]
                self.assertNotEqual(first_batch_scan_id,failed_tail_scan_id)
                attempts.clear()
                self.assertEqual(runtime.run_platform("marktplaats", env=env), "synced")
                self.assertFalse(accepted & set(attempts[0]["scan"]["candidate_ids"]))
                self.assertEqual(len(attempts[0]["scan"]["candidate_ids"]), 20)
                self.assertEqual(attempts[0]["scan"]["id"],failed_tail_scan_id,
                                 "Retry of the unsent tail must use its original id")

    def test_facebook_delivery_prioritizes_unsent_before_thirty_without_http(self):
        import hunter_sync
        import hunter_feed
        import hunter_pro_combined
        import facebook_hunter
        import public_apify_collector
        now=datetime.now(timezone.utc)
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            env={"AET_MODAL_LIVE_ENABLED":"I_ACCEPT_LIVE_SCANS",
                 "AET_FACEBOOK_ENABLED":"true",
                 "AET_PRO_SYNC_URL":
                  "https://aet-cars-pro.eltakech100.workers.dev/api/integrations/hunter/sync",
                 "AET_HUNTER_SYNC_TOKEN":"x"*26,
                 "AET_HUNTER_STATE_DIR":d}
            received=[]
            rows=[]
            for i in range(65):
                rows.append({
                    "url":f"https://www.facebook.com/marketplace/item/{980000+i}/",
                    "title":"Toyota Aygo 2012","price":750 if i<30 else 1500,
                    "mileage_km":110000 if i<30 else 250000,
                    "seller_type":"particulier",
                    "listedAt":now.isoformat(),"checked_at":now.isoformat()})
            def collect(_root, _env, persist):
                (root/"apify_status.json").write_text(
                    json.dumps({"status":"ok","checked_at":now.isoformat()}))
                (root/"apify_kandidaten.json").write_text(json.dumps(rows))
                persist()
                return {"status":"ok","checked_at":now.isoformat()}
            def send(packet,*_args):
                received.append(packet)
                return {"received":True}
            with patch.object(public_apify_collector,"collect",side_effect=collect):
                with patch.object(hunter_sync,"send",side_effect=send):
                    for _ in range(3):
                        self.assertEqual(runtime.run_platform("facebook",env=env),"synced")
            counts=[len(item["scan"]["candidate_ids"]) for item in received]
            self.assertEqual(counts,[30,30,5])
            first=set(received[0]["scan"]["candidate_ids"])
            second=set(received[1]["scan"]["candidate_ids"])
            third=set(received[2]["scan"]["candidate_ids"])
            self.assertFalse(first & second)
            self.assertFalse(first & third)
            self.assertFalse(second & third)
            self.assertEqual(len(first | second | third),65)

    def test_facebook_provider_snapshot_to_aet_pro_batch_without_network(self):
        import hunter_sync
        import hunter_feed
        import hunter_pro_combined
        import facebook_hunter
        import public_apify_collector
        now = datetime.now(timezone.utc)
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            env = {
                "AET_MODAL_LIVE_ENABLED": "I_ACCEPT_LIVE_SCANS",
                "AET_FACEBOOK_ENABLED": "true",
                "AET_PRO_SYNC_URL":
                  "https://aet-cars-pro.eltakech100.workers.dev/api/integrations/hunter/sync",
                "AET_HUNTER_SYNC_TOKEN": "x" * 26,
                "AET_HUNTER_STATE_DIR": d,
            }
            previous = (hunter_feed.ROOT, hunter_pro_combined.OUTPUT,
                        hunter_sync.ROOT, facebook_hunter.ROOT)
            outputs = []
            def fake_collect(folder, supplied_env, persist):
                self.assertEqual(Path(folder), root)
                record = {"url":"https://www.facebook.com/marketplace/item/123456789/",
                          "title":"Opel Corsa 2012", "price":950, "mileage_km":145000,
                          "listedAt":now.isoformat(), "first_seen_at":now.isoformat(),
                          "seller_type":"particulier"}
                (root / "apify_status.json").write_text(json.dumps(
                    {"checked_at":now.isoformat(),"status":"ok"}), encoding="utf-8")
                (root / "apify_kandidaten.json").write_text(json.dumps([record]),
                    encoding="utf-8")
                persist()
                return {"checked_at":now.isoformat(),"status":"ok"}
            def fake_sync(payload, *_args):
                outputs.append(payload)
                return {"received":True}
            try:
                with patch.object(public_apify_collector, "collect", side_effect=fake_collect):
                    with patch.object(hunter_sync, "send", side_effect=fake_sync):
                        result = runtime.run_platform("facebook", env=env)
                self.assertEqual(result, "synced")
                self.assertEqual((hunter_feed.ROOT, hunter_pro_combined.OUTPUT,
                                  hunter_sync.ROOT, facebook_hunter.ROOT),previous)
                self.assertEqual(outputs[0]["schema"], "aet-pro.hunter.sync.v1")
                self.assertEqual(outputs[0]["scan"]["platform"], "facebook")
                self.assertEqual(outputs[0]["scan"]["candidate_ids"], ["facebook:123456789"])
                self.assertEqual(outputs[0]["batch"]["platform_counts"]["facebook"], 1)
                self.assertTrue((root / "hunter_pro_combined.json").is_file())
                self.assertTrue(outputs[0]["batch"]["candidates"][0]["needs_inspection"])
            finally:
                (hunter_feed.ROOT, hunter_pro_combined.OUTPUT,
                 hunter_sync.ROOT, facebook_hunter.ROOT) = previous



    def test_targeted_facebook_queries_rotate_and_fetch_vehicle_specs(self):
        import urllib.parse
        from datetime import datetime,timezone
        self.assertEqual(len(apify.SEARCH_GROUPS), 4)
        self.assertEqual(len({x for g in apify.SEARCH_GROUPS for x in g}), 16)
        scheduled = [datetime(2026,10,23+slot//3,(2,10,18)[slot%3],
                              tzinfo=timezone.utc) for slot in range(12)]
        for at in scheduled:
            self.assertEqual(len(apify.query_group(at)),4)
        self.assertEqual(len(set(tuple(apify.query_group(at))
                                 for at in scheduled[:4])),4)
        caught={}
        class Response:
            status=200
            def __enter__(self):return self
            def __exit__(self,*a):return False
            def read(self,n):return b"[]"
        class Opener:
            def open(self, req,timeout=0):
                caught["payload"]=json.loads(req.data.decode())
                caught["url"]=req.full_url
                return Response()
        apify.fetch_actor("safe-token-value-1234567",.05,opener=Opener())
        payload=caught["payload"]
        self.assertTrue(payload["vehiclesOnly"])
        self.assertTrue(payload["strictKeywordMatch"])
        self.assertTrue(payload["includeDetails"])
        self.assertEqual(payload["daysSinceListed"],"30")
        self.assertEqual(payload["maxItemsPerSearch"],4)
        self.assertEqual(payload["maxPrice"],3000)
        self.assertEqual(payload["minPrice"],350)
        self.assertEqual(len(payload["searchQueries"]),4)
        self.assertIn("maxTotalChargeUsd=0.05",caught["url"])

    def test_nested_vehicle_details_km_conversion_and_seller(self):
        self.assertEqual(
            apify.provider_vehicle_fields({"vehicle":{
                "mileage":120000, "mileageUnit":"MILES",
                "year":2014, "sellerType":"PRIVATE_SELLER"}}),
            {"year":2014, "mileage_km":193121,
             "seller_type":"particulier"})
        self.assertEqual(
            apify.provider_vehicle_fields({"vehicle":{
                "mileage":210000, "mileageUnit":"KM",
                "sellerType":"DEALER"}}),
            {"mileage_km":210000, "seller_type":"handelaar"})
        self.assertNotIn("mileage_km", apify.provider_vehicle_fields(
            {"vehicle":{"mileage":300000,"mileageUnit":"UNKNOWN"}}))

    def test_free_budget_clamps_old_high_configuration(self):
        monthly, run = apify.bounded_budget({
            "AET_APIFY_MONTHLY_BUDGET_USD": "25.00",
            "AET_APIFY_MAX_CHARGE_USD": "0.40"})
        self.assertEqual((monthly, run), (4.65, 0.05))
        self.assertEqual(round(93 * run, 2), monthly)
        self.assertEqual(apify.bounded_budget({}), (4.65, 0.05))
        self.assertEqual(apify.bounded_budget({
            "AET_APIFY_MONTHLY_BUDGET_USD": "4.00",
            "AET_APIFY_MAX_CHARGE_USD": "0.04"}), (4.00,0.04))
        self.assertEqual(apify.MAX_ITEMS_PER_RUN, 80)
        self.assertEqual(apify.ONE_TIME_RETRY_FILE, "apify_retry_once.json")
        self.assertEqual(apify.MAX_MONTHLY_STARTS, 93)
        self.assertAlmostEqual(apify.FREE_MONTHLY_CREDIT_USD-monthly,0.35)

    def test_full_31_day_budget_cannot_exceed_4_65(self):
        now=datetime(2026,10,1,tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as folder:
            count=[]
            for attempt in range(93):
                self.assertEqual(apify.reserve(folder,{},lambda:count.append(1),now),0.05)
            record=json.loads((Path(folder)/"apify_budget.json").read_text())
            self.assertEqual(record,{"month":"2026-10","calls":93,"reserved_usd":4.65})
            self.assertEqual(len(count),93)
            with self.assertRaises(ValueError):
                apify.reserve(folder,{},lambda:None,now)

    def test_existing_six_cent_history_carries_forward(self):
        now=datetime(2026,10,23,tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as folder:
            p=Path(folder)/"apify_budget.json"
            p.write_text(json.dumps({"month":"2026-10",
                                     "calls":2,"reserved_usd":0.12}))
            apify.reserve(folder,{},lambda:None,now)
            data=json.loads(p.read_text())
            self.assertEqual((data["calls"],data["reserved_usd"]),(3,0.17))

    def test_free_account_credit_gate_is_read_only_and_fail_closed(self):
        def fake_open(maximum=5, spent=2, included=5, price=0):
            requests = []
            class Reply:
                status = 200
                def __init__(self, payload): self.payload = payload
                def __enter__(self): return self
                def __exit__(self, *_args): return False
                def read(self, _count):
                    return json.dumps({"data":self.payload}).encode()
            class Opener:
                def open(self, req, timeout):
                    requests.append((req.get_method(), req.full_url,
                                     req.get_header("Authorization"), timeout))
                    if req.full_url == apify.ACCOUNT_LIMITS:
                        return Reply({"limits":{"maxMonthlyUsageUsd":maximum},
                                      "current":{"monthlyUsageUsd":spent}})
                    if req.full_url == apify.ACCOUNT_PLAN:
                        return Reply({"plan":{"monthlyUsageCreditsUsd":included,
                                              "monthlyBasePriceUsd":price}})
                    raise RuntimeError("Unexpected API GET")
            return Opener(), requests
        opener, records = fake_open()
        self.assertTrue(apify.verify_free_headroom(
            "safe-token-value-1234567", 0.05, opener))
        self.assertEqual([r[:2] for r in records],
                         [("GET", apify.ACCOUNT_LIMITS),
                          ("GET", apify.ACCOUNT_PLAN)])
        for record in records:
            self.assertNotIn("safe-token", record[1])
        # A high spending ceiling is allowed only when separate prepaid
        # credits are verified. A low included balance must stop the call.
        opener, _ = fake_open(maximum=100, spent=1, included=5, price=0)
        self.assertTrue(apify.verify_free_headroom(
            "safe-token-value-1234567", 0.05, opener))
        # Paid plans are also held to the owner's $4.65 monthly ceiling.
        opener, _ = fake_open(maximum=100, spent=2, included=19, price=19)
        self.assertTrue(apify.verify_free_headroom(
            "safe-token-value-1234567", 0.05, opener))
        opener, _ = fake_open(maximum=5, spent=4.60, included=5, price=0)
        self.assertTrue(apify.verify_free_headroom(
            "safe-token-value-1234567",0.05,opener))
        for maximum, spent, included, price in (
                (5, 4.61, 5, 0), (5, 5.0, 5, 0),
                (100, 10, 5, 0), (5, -1, 5, 0),
                (100, 4.9, 5, 19), (100, 1, 0, 0),
                (100, 1, None, 0), (100, 1, 19, None)):
            with self.subTest(maximum=maximum, spent=spent,
                              included=included, price=price):
                opener, _ = fake_open(maximum, spent, included, price)
                with self.assertRaises(ValueError):
                    apify.verify_free_headroom(
                        "safe-token-value-1234567", 0.05, opener)

    def test_apify_preflight_classifies_failures_without_leaking_provider_data(self):
        from urllib.error import HTTPError, URLError

        token = "safe-token-value-1234567"

        class FailedOpener:
            def __init__(self, error):
                self.error = error
                self.calls = []
            def open(self, request, timeout):
                self.calls.append((request.get_method(), request.full_url))
                raise self.error

        cases = [
            (HTTPError(apify.ACCOUNT_LIMITS, 401, "sensitive", None, None),
             "apify_account_http_401"),
            (HTTPError(apify.ACCOUNT_LIMITS, 403, "sensitive", None, None),
             "apify_account_http_403"),
            (HTTPError(apify.ACCOUNT_LIMITS, 429, "sensitive", None, None),
             "apify_account_http_429"),
            (HTTPError(apify.ACCOUNT_LIMITS, 503, "sensitive", None, None),
             "apify_account_http_5xx"),
            (HTTPError(apify.ACCOUNT_LIMITS, 418, "sensitive", None, None),
             "apify_account_http_other"),
            (URLError("sensitive network details"),
             "apify_account_network_unavailable"),
        ]
        for error, expected in cases:
            with self.subTest(expected=expected):
                opener = FailedOpener(error)
                with self.assertRaises(ValueError) as caught:
                    apify.verify_free_headroom(token, 0.05, opener=opener)
                self.assertEqual(str(caught.exception), expected)
                self.assertEqual(opener.calls, [("GET", apify.ACCOUNT_LIMITS)])
                self.assertEqual(runtime.provider_preflight_label(
                    {"preflight_reason": expected}), expected)
                self.assertNotIn("sensitive", str(caught.exception))
        self.assertIsNone(runtime.provider_preflight_label(
            {"preflight_reason": "TOKEN: sensitive"}))

    def test_unverifiable_credits_never_start_paid_actor(self):
        env = {"AET_FACEBOOK_ENABLED":"true",
               "APIFY_TOKEN":"safe-token-value-1234567"}
        with tempfile.TemporaryDirectory() as d:
            with patch.object(apify, "fetch_actor") as provider:
                status = apify.collect(d, env, lambda: None,
                                       account_check=lambda *_: (_ for _ in ()).throw(
                                           ValueError("unknown free credits")))
            self.assertEqual(status["status"], "preflight_failed")
            self.assertEqual(status["preflight_reason"], "provider_gate_unknown")
            provider.assert_not_called()
            self.assertFalse((Path(d)/"apify_budget.json").exists())

    def test_duplicate_matching_actor_runs_fail_closed(self):
        from datetime import timedelta
        from urllib.parse import urlsplit
        started=datetime.now(timezone.utc)-timedelta(minutes=25)
        marker={"actor":apify.ACTOR,"started_at":started.isoformat()}
        def mock_get(url,token):
            if url==apify.ACTOR_INFO:
                return {"data":{"id":"testactorID123456"}}
            if urlsplit(url).path=="/v2/actor-runs":
                return {"data":{"items":[
                    {"id":"runAlpha12345","actId":"testactorID123456",
                     "startedAt":started.isoformat()},
                    {"id":"runBeta123456","actId":"testactorID123456",
                     "startedAt":started.isoformat()}]}}
            self.fail("Ambiguous runs must NOT be queried for dataset")
        state,rows=apify.recover_uncertain_run(
            "safe-token-value-1234567",marker,getter=mock_get)
        self.assertEqual((state,rows),("unresolved",None))

    def test_corrupt_pending_marker_stops_before_any_paid_request(self):
        env={"AET_FACEBOOK_ENABLED":"true",
             "APIFY_TOKEN":"safe-token-value-1234567"}
        with tempfile.TemporaryDirectory() as d:
            (Path(d)/apify.PENDING_ACTOR_FILE).write_text("not-json")
            def forbidden(*_):
                self.fail("Must not call Apify if pending state is corrupt")
            result=apify.collect(d,env,lambda:None,
                 request_fn=forbidden,account_check=forbidden,
                 recovery_fn=forbidden)
            self.assertEqual(result["status"],"provider_pending")
            self.assertEqual(result["preflight_reason"],"pending_state_corrupt")
            self.assertFalse((Path(d)/"apify_budget.json").exists())

    def test_provider_http_429_clears_nonstarted_actor_marker(self):
        from urllib.error import HTTPError
        env={"AET_FACEBOOK_ENABLED":"true",
             "APIFY_TOKEN":"safe-token-value-1234567"}
        with tempfile.TemporaryDirectory() as d:
            result=apify.collect(d,env,lambda:None,
                request_fn=lambda *_: (_ for _ in ()).throw(
                    HTTPError("https://api.apify.com",429,"rate limited",None,None)),
                account_check=lambda *_:True)
            self.assertEqual(result["status"],"http_error")
            self.assertFalse((Path(d)/apify.PENDING_ACTOR_FILE).exists())
            self.assertTrue((Path(d)/apify.COOLDOWN_FILE).exists())
            self.assertEqual(json.loads((Path(d)/"apify_budget.json").read_text())["calls"],1)

    def test_async_start_uses_same_filters_and_hard_charge_cap(self):
        from urllib.parse import parse_qs,urlsplit
        captured={}
        class Reply:
            status=201
            def __enter__(self):return self
            def __exit__(self,*args):return False
            def read(self,n):
                return json.dumps({"data":{
                    "id":"abcXYZ123456", "actId":"validactor12345",
                    "options":{"maxTotalChargeUsd":0.05}}}).encode("utf-8")
        class Opener:
            def open(self,request,timeout=0):
                captured["method"]=request.get_method()
                captured["url"]=request.full_url
                captured["payload"]=json.loads(request.data.decode("utf-8"))
                captured["token"]=request.get_header("Authorization")
                return Reply()
        result=apify.start_actor_async("safe-token-value-1234567",0.05,
                                       opener=Opener())
        self.assertEqual(result["id"],"abcXYZ123456")
        self.assertEqual(captured["method"],"POST")
        self.assertEqual(urlsplit(captured["url"]).path,
                         "/v2/acts/hydedata~facebook-marketplace-scraper/runs")
        self.assertEqual(parse_qs(urlsplit(captured["url"]).query)
                         ["maxTotalChargeUsd"],["0.05"])
        self.assertEqual(captured["token"],"Bearer safe-token-value-1234567")
        self.assertTrue(captured["payload"]["vehiclesOnly"])
        self.assertTrue(captured["payload"]["includeDetails"])
        self.assertEqual(captured["payload"]["maxPrice"],3000)
        self.assertEqual(len(captured["payload"]["searchQueries"]),4)
        self.assertNotIn("safe-token-value-1234567",captured["url"])

    def test_async_start_refuses_unconfirmed_charge_limit(self):
        class Reply:
            status=201
            def __enter__(self):return self
            def __exit__(self,*args):return False
            def read(self,n):
                return json.dumps({"data":{"id":"abcXYZ123456",
                    "actId":"validactor12345",
                    "options":{"maxTotalChargeUsd":0.50}}}).encode()
        class Opener:
            def open(self,*args,**kw):return Reply()
        with self.assertRaisesRegex(ValueError,"safe run charge limit"):
            apify.start_actor_async("safe-token-value-1234567",0.05,
                                    opener=Opener())

    def test_async_start_restores_previous_run_without_duplicate_post(self):
        now=datetime.now(timezone.utc)
        env={"AET_FACEBOOK_ENABLED":"true",
             "APIFY_TOKEN":"safe-token-value-1234567"}
        car={"url":"https://www.facebook.com/marketplace/item/123456789/",
             "title":"Opel Corsa 2012","price":950,"mileage_km":130000,
             "seller_type":"particulier","listedAt":now.isoformat()}
        with tempfile.TemporaryDirectory() as d:
            saved=[]
            def persist():
                saved.append(json.loads((Path(d)/apify.PENDING_ACTOR_FILE).read_text())
                             if (Path(d)/apify.PENDING_ACTOR_FILE).exists()
                             else {})
            def starter(token,cap,now):
                self.assertEqual(cap,0.05)
                self.assertEqual(len(saved),2)
                return {"id":"abcXYZ123456","actId":"validactor12345"}
            def waiter(token,marker):
                self.assertEqual(marker["run_id"],"abcXYZ123456")
                self.assertEqual(marker["actor_id"],"validactor12345")
                self.assertEqual(marker["charge_cap_usd"],0.05)
                return "recovered",[car]
            with patch.object(apify,"start_actor_async",side_effect=starter):
                with patch.object(apify,"await_started_actor",side_effect=waiter):
                    result=apify.collect(d,env,persist,now=now,
                        account_check=lambda *_:True)
            self.assertEqual(result["status"],"ok")
            self.assertEqual(result["accepted"],1)
            self.assertFalse((Path(d)/apify.PENDING_ACTOR_FILE).exists())
            self.assertEqual(len(saved),4)
            self.assertEqual(json.loads((Path(d)/"apify_budget.json").read_text())["calls"],1)

    def test_async_pending_preserves_id_and_never_starts_second_actor(self):
        now=datetime.now(timezone.utc)
        env={"AET_FACEBOOK_ENABLED":"true",
             "APIFY_TOKEN":"safe-token-value-1234567"}
        with tempfile.TemporaryDirectory() as d:
            with patch.object(apify,"start_actor_async",return_value={
                    "id":"abcXYZ123456","actId":"validactor12345"}) as start:
                with patch.object(apify,"await_started_actor",
                                  return_value=("pending",None)):
                    first=apify.collect(d,env,lambda:None,now=now,
                                        account_check=lambda *_:True)
            self.assertEqual(first["status"],"provider_pending")
            self.assertEqual(start.call_count,1)
            marker=json.loads((Path(d)/apify.PENDING_ACTOR_FILE).read_text())
            self.assertEqual(marker["run_id"],"abcXYZ123456")
            with patch.object(apify,"start_actor_async") as blocked:
                second=apify.collect(d,env,lambda:None,now=now,
                    recovery_fn=lambda *_:("pending",None),
                    account_check=lambda *_:self.fail("No extra preflight"))
                self.assertEqual(second["status"],"provider_pending")
                blocked.assert_not_called()
            self.assertEqual(json.loads((Path(d)/"apify_budget.json").read_text())["calls"],1)

    def test_direct_known_run_recovery_skips_actor_run_search(self):
        started=datetime.now(timezone.utc)
        expected="abcXYZ123456"
        requested=[]
        def getter(url,token):
            requested.append(url)
            if url==apify.ACTOR_INFO:
                return {"data":{"id":"validactor12345"}}
            if url==apify.ACTOR_RUNS+"/"+expected:
                return {"data":{"id":expected,"actId":"validactor12345",
                        "status":"SUCCEEDED","defaultDatasetId":"abCd12345678"}}
            if url.startswith("https://api.apify.com/v2/datasets/"):
                return [{"url":"https://www.facebook.com/marketplace/item/123/"}]
            self.fail("No run-list search for known Apify run")
        state,rows=apify.recover_uncertain_run(
            "safe-token-value-1234567",
            {"actor":apify.ACTOR,"started_at":started.isoformat(),
             "run_id":expected,"actor_id":"validactor12345"},getter=getter)
        self.assertEqual(state,"recovered")
        self.assertEqual(len(rows),1)
        self.assertEqual(len(requested),2)
        self.assertNotIn(apify.ACTOR_INFO,requested)
        self.assertFalse(any("/actor-runs?" in url for url in requested))

    def test_status_http_429_after_paid_start_keeps_run_and_enforces_cooldown(self):
        from urllib.error import HTTPError
        now=datetime.now(timezone.utc)
        env={"AET_FACEBOOK_ENABLED":"true",
             "APIFY_TOKEN":"safe-token-value-1234567"}
        with tempfile.TemporaryDirectory() as d:
            with patch.object(apify,"start_actor_async",return_value={
                    "id":"abcXYZ123456","actId":"validactor12345"}) as starter:
                with patch.object(apify,"await_started_actor",
                     side_effect=HTTPError("https://api.apify.com",429,
                                           "rate limited",None,None)):
                    first=apify.collect(d,env,lambda:None,now=now,
                                         account_check=lambda *_:True)
            self.assertEqual(first["status"],"provider_pending")
            self.assertEqual(starter.call_count,1)
            self.assertTrue((Path(d)/apify.PENDING_ACTOR_FILE).is_file())
            self.assertTrue(apify.active_backoff(d,now))
            budget=json.loads((Path(d)/"apify_budget.json").read_text())
            self.assertEqual(budget["calls"],1)
            with patch.object(apify,"start_actor_async") as no_post:
                with patch.object(apify,"read_only_provider_get") as no_get:
                    second=apify.collect(d,env,lambda:None,now=now,
                                         account_check=lambda *_:
                                         self.fail("No billable preflight"))
            self.assertEqual(second["status"],"provider_cooldown")
            self.assertTrue((Path(d)/apify.PENDING_ACTOR_FILE).is_file())
            no_post.assert_not_called()
            no_get.assert_not_called()

    def test_network_poll_failure_after_paid_start_preserves_marker(self):
        from urllib.error import URLError
        now=datetime.now(timezone.utc)
        with tempfile.TemporaryDirectory() as d:
            marker={"actor":apify.ACTOR,"started_at":now.isoformat()}
            apify.atomic_json(Path(d)/apify.PENDING_ACTOR_FILE,marker)
            def starter(token,cap,now):
                return {"id":"abcXYZ123456","actId":"validactor12345"}
            def fail_waiter(token,marker):
                raise URLError("disconnected")
            with self.assertRaises(apify.PendingActorError):
                apify.launch_and_collect("safe-token-value-1234567",0.05,d,
                                          lambda:None,now=now,
                                          starter=starter,
                                          wait_for_result=fail_waiter)
            saved=json.loads((Path(d)/apify.PENDING_ACTOR_FILE).read_text())
            self.assertEqual(saved["run_id"],"abcXYZ123456")
            self.assertTrue(apify.active_backoff(d,now))

    def test_known_run_identity_mismatch_never_accepts_dataset(self):
        now=datetime.now(timezone.utc)
        with self.assertRaises(ValueError):
            apify.recover_uncertain_run(
                "safe-token-value-1234567",
                {"actor":apify.ACTOR, "started_at":now.isoformat(),
                 "run_id":"abcXYZ123456","actor_id":"validactor12345"},
                getter=lambda url,token: {"data":{"id":"abcXYZ123456",
                           "actId":"differentactor98765","status":"SUCCEEDED",
                           "defaultDatasetId":"abCd12345678"}})

    def test_known_run_rejects_mismatched_charge_limit(self):
        now=datetime.now(timezone.utc)
        marker={"actor":apify.ACTOR,"started_at":now.isoformat(),
                "run_id":"abcXYZ123456","actor_id":"validactor12345",
                "charge_cap_usd":0.05}
        def getter(url,token):
            return {"data":{"id":"abcXYZ123456","actId":"validactor12345",
                "options":{"maxTotalChargeUsd":0.50},
                "status":"SUCCEEDED","defaultDatasetId":"abCd12345678"}}
        with self.assertRaisesRegex(ValueError,"charge limit"):
            apify.recover_uncertain_run("safe-token-value-1234567",marker,
                                         getter=getter)

    def test_successful_refetch_updates_checked_without_rewriting_first_seen(self):
        now=datetime.now(timezone.utc)
        first=(now-timedelta(days=10)).isoformat()
        url="https://www.facebook.com/marketplace/item/123456789/"
        env={"AET_FACEBOOK_ENABLED":"true","APIFY_TOKEN":"safe-token-value-1234567"}
        car={"url":url,"title":"Toyota Aygo 2012","price":950,
             "mileage_km":100000,"listedAt":now.isoformat()}
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            apify.atomic_json(root/"apify_seen.json",{url:first})
            result=apify.collect(folder,env,lambda:None,now=now,
                                 request_fn=lambda *_:[car],
                                 account_check=lambda *_:True)
            self.assertEqual(result["status"],"ok")
            saved=json.loads((root/"apify_kandidaten.json").read_text())
            self.assertEqual(saved[0]["first_seen_at"],first)
            self.assertEqual(saved[0]["checked_at"],now.isoformat())
            empty=apify.collect(folder,env,lambda:None,now=now,
                                request_fn=lambda *_:[],
                                account_check=lambda *_:True)
            self.assertEqual(empty["status"],"empty_response")
            self.assertEqual(json.loads((root/"apify_kandidaten.json").read_text()),saved)

    def test_apify_first_seen_is_stable_across_url_tracking_variants(self):
        env = {"AET_FACEBOOK_ENABLED": "true",
               "APIFY_TOKEN": "safe-token-value-1234567"}
        now = datetime.now(timezone.utc)
        earliest = (now-timedelta(days=18)).isoformat()
        later = (now-timedelta(days=3)).isoformat()
        base = "https://www.facebook.com/marketplace/item/98980011/"
        history = {
            base+"?ref=feed": later,
            "https://m.facebook.com/marketplace/item/98980011/?ref=share": earliest,
        }
        vehicle = {"url":base, "title":"Toyota Aygo 2012", "price":950,
                   "listedAt":now.isoformat()}
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            apify.atomic_json(root/"apify_seen.json", history)
            status = apify.collect(
                folder, env, lambda:None, now=now,
                request_fn=lambda *_:[vehicle],
                account_check=lambda *_:True)
            self.assertEqual(status["status"], "ok")
            self.assertEqual(status["new_candidates"], 0)
            saved = json.loads((root/"apify_kandidaten.json").read_text())
            self.assertEqual(saved[0]["first_seen_at"], earliest)
            self.assertEqual(saved[0]["checked_at"], now.isoformat())

    def test_new_facebook_tracking_url_is_saved_under_canonical_history_key(self):
        env = {"AET_FACEBOOK_ENABLED": "true",
               "APIFY_TOKEN": "safe-token-value-1234567"}
        now = datetime.now(timezone.utc)
        canonical = "https://www.facebook.com/marketplace/item/98980012/"
        row = {"url": canonical+"?ref=feed", "title":"Toyota Aygo 2012",
               "price":950, "listedAt": now.isoformat()}
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            status = apify.collect(
                folder, env, lambda:None, now=now,
                request_fn=lambda *_:[row],
                account_check=lambda *_:True)
            self.assertEqual(status["new_candidates"], 1)
            state = json.loads((root/"apify_seen.json").read_text())
            self.assertEqual(state[canonical], now.isoformat())
            self.assertNotIn(row["url"], state)

    def test_provider_http_429_creates_real_cooldown_without_second_request(self):
        from urllib.error import HTTPError
        env = {"AET_FACEBOOK_ENABLED":"true",
               "APIFY_TOKEN":"safe-token-value-1234567"}
        now = datetime.now(timezone.utc)
        requests = []
        with tempfile.TemporaryDirectory() as d:
            def restricted(token, cap):
                requests.append(True)
                raise HTTPError("https://api.apify.com", 429, "restricted", None, None)
            first = apify.collect(d, env, lambda: None,
                                  request_fn=restricted, now=now,
                                  account_check=lambda *_: True)
            self.assertEqual(first["status"], "http_error")
            self.assertEqual(first["http_status"], 429)
            self.assertTrue((Path(d)/apify.COOLDOWN_FILE).exists())
            second = apify.collect(d, env, lambda: None,
                                   request_fn=restricted, now=now,
                                   account_check=lambda *_: True)
            self.assertEqual(second["status"], "provider_cooldown")
            self.assertEqual(len(requests), 1)
            self.assertEqual(json.loads((Path(d)/"apify_budget.json").read_text())["calls"], 1)

    def test_empty_or_steering_wheel_only_response_never_erases_valid_cars(self):
        env = {"AET_FACEBOOK_ENABLED":"true",
               "APIFY_TOKEN":"safe-token-value-1234567"}
        now = datetime.now(timezone.utc)
        with tempfile.TemporaryDirectory() as d:
            old = [{"url":"https://www.facebook.com/marketplace/item/111/",
                    "title":"Opel Corsa 2012", "price":900}]
            (Path(d)/"apify_kandidaten.json").write_text(json.dumps(old))
            for rows, expected in (([], "empty_response"),
                                   ([{"url":"https://www.facebook.com/marketplace/item/222/",
                                      "title":"Stuurwiel Opel Corsa",
                                      "price":450}], "no_vehicle_candidates")):
                outcome = apify.collect(d, env, lambda: None,
                                        request_fn=lambda *_: rows,
                                        now=now, account_check=lambda *_: True)
                self.assertEqual(outcome["status"], expected)
                self.assertEqual(json.loads((Path(d)/"apify_kandidaten.json").read_text()),old)

    def test_all_sold_facebook_batch_prunes_only_explicit_ids(self):
        env = {"AET_FACEBOOK_ENABLED": "true",
               "APIFY_TOKEN": "safe-token-value-1234567"}
        now = datetime.now(timezone.utc)
        old = [
            {"url": "https://www.facebook.com/marketplace/item/8761001/",
             "title": "Toyota Aygo 2012", "price": 800},
            {"url": "https://www.facebook.com/marketplace/item/8761002/",
             "title": "Opel Corsa 2011", "price": 900},
            {"url": "https://www.facebook.com/marketplace/item/8761003/",
             "title": "Peugeot 107 2009", "price": 1000}
        ]
        gone = [
            {"url": "https://m.facebook.com/marketplace/item/8761001/?ref=feed",
             "isSold": True},
            {"url": "https://www.facebook.com/marketplace/item/8761003/",
             "isPending": True},
            {"url": "https://other.example/marketplace/item/8761002/",
             "isSold": True},
        ]
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "apify_kandidaten.json"
            path.write_text(json.dumps(old), encoding="utf-8")
            status = apify.collect(
                d, env, lambda: None, now=now,
                request_fn=lambda *_: gone,
                account_check=lambda *_: True)
            self.assertEqual(status["status"], "no_vehicle_candidates")
            self.assertEqual(status["explicit_unavailable"], 2)
            self.assertEqual(status["cached_sold_removed"], 2)
            saved = json.loads(path.read_text())
            self.assertEqual([r for r in saved if not r.get("isSold")], [old[1]])
            tombstones = [r for r in saved if r.get("isSold") is True]
            self.assertEqual(len(tombstones), 2)

    def test_sold_wins_over_available_same_facebook_id(self):
        env = {"AET_FACEBOOK_ENABLED": "true",
               "APIFY_TOKEN": "safe-token-value-1234567"}
        now = datetime.now(timezone.utc)
        live = {
            "url": "https://www.facebook.com/marketplace/item/8762001/",
            "title": "Toyota Aygo 2012", "price": 900,
            "listedAt": now.isoformat()
        }
        unaffected = {
            **live, "url": "https://www.facebook.com/marketplace/item/8762002/"
        }
        for rows in ([live, {**live, "isSold": True}, unaffected],
                     [{**live, "isSold": True}, live, unaffected]):
            with self.subTest(order=rows[0].get("isSold", False)):
                with tempfile.TemporaryDirectory() as d:
                    status = apify.collect(
                        d, env, lambda: None, now=now,
                        request_fn=lambda *_: rows,
                        account_check=lambda *_: True)
                    self.assertEqual(status["status"], "ok")
                    self.assertEqual(status["accepted"], 1)
                    saved = json.loads(
                        (Path(d) / "apify_kandidaten.json").read_text())
                    live_rows = [row for row in saved if not row.get("isSold")]
                    self.assertEqual(len(live_rows), 1)
                    self.assertEqual(live_rows[0]["url"], unaffected["url"])
                    self.assertEqual(sum(r.get("isSold") is True for r in saved), 1)

    def test_facebook_sold_tombstone_survives_and_suppresses_other_provider(self):
        import facebook_hunter as fb
        env = {"AET_FACEBOOK_ENABLED": "true",
               "APIFY_TOKEN": "safe-token-value-1234567"}
        now = datetime.now(timezone.utc)
        older = (now-timedelta(days=2)).isoformat()
        sold = "https://www.facebook.com/marketplace/item/88999001/"
        other = "https://www.facebook.com/marketplace/item/88999002/"
        original = {"url": sold, "title": "Toyota Aygo 2012",
                    "price": 950, "seller_type": "particulier",
                    "listedAt": older, "first_seen_at": older,
                    "checked_at": older}
        fresh = {"url": other, "title": "Opel Corsa 2012",
                 "price": 1250, "seller_type": "particulier",
                 "listedAt": now.isoformat()}
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root/"socialfetch_kandidaten.json").write_text(
                json.dumps([original]))
            (root/"socialfetch_status.json").write_text(
                json.dumps({"status":"ok", "checked_at":older}))
            first = apify.collect(
                d, env, lambda:None, now=now,
                request_fn=lambda *_:[{"url":sold,"isSold":True}],
                account_check=lambda *_:True)
            self.assertEqual(first["status"], "no_vehicle_candidates")
            with patch.object(fb, "ROOT", root):
                initial = fb.find_candidates(now=now)
            self.assertNotIn("facebook:88999001",
                             {r["id"] for r in initial["candidates"]})
            # A later healthy Apify scan with an unrelated car must retain
            # the SOLD evidence instead of resurrecting Social Fetch stock.
            second = apify.collect(
                d, env, lambda:None, now=now+timedelta(minutes=10),
                request_fn=lambda *_:[fresh],
                account_check=lambda *_:True)
            self.assertEqual(second["status"], "ok")
            with patch.object(fb, "ROOT", root):
                after = fb.find_candidates(now=now+timedelta(minutes=10))
            self.assertEqual(
                {r["id"] for r in after["candidates"]},
                {"facebook:88999002"})
            stored = json.loads((root/"apify_kandidaten.json").read_text())
            self.assertEqual(sum(r.get("isSold") is True for r in stored), 1)
            # A genuinely NEWER successful available observation may
            # supersede old sold evidence after the listing reopens.
            reopened = {**original, "listedAt":now.isoformat()}
            third = apify.collect(
                d, env, lambda:None, now=now+timedelta(hours=1),
                request_fn=lambda *_:[reopened],
                account_check=lambda *_:True)
            self.assertEqual(third["status"], "ok")
            with patch.object(fb, "ROOT", root):
                new_result = fb.find_candidates(now=now+timedelta(hours=1))
            self.assertIn("facebook:88999001",
                          {r["id"] for r in new_result["candidates"]})

    def test_same_dutch_price_parser_in_facebook_and_marktplaats(self):
        from facebook_hunter import money
        self.assertEqual(money("€ 1.250,00"), 1250)
        self.assertEqual(money("€ 1.250"), 1250)
        self.assertEqual(money({"amount":"€ 2.999"}), 2999)
        self.assertIsNone(money("€ 99"))
        self.assertIsNone(money("€ 20.000"))
        self.assertIsNone(money("Onbekend"))

    def test_provider_budget_is_persisted_before_chargeable_request(self):
        env={"AET_FACEBOOK_ENABLED":"true",
             "APIFY_TOKEN":"safe-token-value-1234567"}
        with tempfile.TemporaryDirectory() as d:
            order=[]
            def persist():
                order.append("persistent")
            def provider(token, cap):
                budget=json.loads((Path(d)/"apify_budget.json").read_text())
                self.assertEqual(budget["calls"], 1)
                self.assertEqual(budget["reserved_usd"], 0.05)
                self.assertEqual(order[0], "persistent")
                return []
            status=apify.collect(d, env, persist, request_fn=provider,
                                 account_check=lambda *_: True)
            self.assertEqual(status["status"], "empty_response")
            self.assertGreaterEqual(len(order), 2)

    def test_apify_collector_does_not_save_hidden_dealers_or_seller_names(self):
        env = {"AET_FACEBOOK_ENABLED": "true",
               "APIFY_TOKEN": "safe-token-value-1234567"}
        now = datetime.now(timezone.utc)
        def make(i, **fields):
            return {"id": str(i),
                    "url": f"https://www.facebook.com/marketplace/item/{i}/",
                    "title": "Opel Corsa 2012",
                    "listedAt": now.isoformat(), "price": 1250,
                    "sellerType": "PRIVATE_SELLER", **fields}
        rows = [
            make(8711001, sellerName="Autobedrijf West B.V."),
            make(8711002, seller_type="handelaar"),
            make(8711003, seller={"name": "Garage de Markt"}),
            make(8711004, sellerName="Jan de Vries"),
        ]
        with tempfile.TemporaryDirectory() as d:
            status = apify.collect(
                d, env, lambda: None, now=now,
                request_fn=lambda *_: rows, account_check=lambda *_: True)
            self.assertEqual(status["status"], "ok")
            self.assertEqual(status["accepted"], 1)
            saved = json.loads((Path(d) / "apify_kandidaten.json").read_text())
            self.assertEqual(len(saved), 1)
            self.assertTrue(saved[0]["url"].endswith("/8711004/"))
            self.assertEqual(saved[0]["seller_type"], "particulier")
            self.assertNotIn("sellerName", saved[0])
            self.assertNotIn("seller", saved[0])

    def test_real_hydedata_output_includes_photo_and_private_seller(self):
        env = {"AET_FACEBOOK_ENABLED": "true",
               "APIFY_TOKEN": "safe-token-value-1234567"}
        photo = "https://scontent-ams2-1.xx.fbcdn.net/v/t1/opel.jpg"
        now = datetime.now(timezone.utc)
        samples = [
            {"id": "1234567",
             "url": "https://www.facebook.com/marketplace/item/1234567/",
             "title": "Opel Corsa 2012", "price": 1250,
             "listedAt": now.isoformat(), "photoUrl": photo,
             "sellerType": "PRIVATE_SELLER"},
            {"id": "2222222",
             "url": "https://www.facebook.com/marketplace/item/2222222/",
             "title": "Fiat Punto 2009", "price": 600,
             "listedAt": now.isoformat(), "sellerType": "DEALER"},
            {"id": "3333333",
             "url": "https://www.facebook.com/marketplace/item/3333333/",
             "title": "Toyota Aygo 2013", "price": 1800,
             "listedAt": now.isoformat(), "isSold": True},
        ]
        with tempfile.TemporaryDirectory() as d:
            status = apify.collect(d, env, lambda: None,
                request_fn=lambda *_: samples, now=now,
                account_check=lambda *_: True)
            self.assertEqual(status["status"], "ok")
            self.assertEqual(status["accepted"], 1)
            cars = json.loads((Path(d) / "apify_kandidaten.json").read_text())
            live_cars = [r for r in cars if r.get("isSold") is not True]
            self.assertEqual(len(live_cars), 1)
            self.assertEqual(live_cars[0]["seller_type"], "particulier")
            self.assertEqual(live_cars[0]["photo_urls"], [photo])
            self.assertEqual(sum(r.get("isSold") is True for r in cars), 1)




class ReceiverCapacityTests(unittest.TestCase):
    def test_health_confirmed_100_and_older_versions_fall_back_30(self):
        endpoint="https://aet-cars-pro.eltakech100.workers.dev/api/integrations/hunter/sync"
        class Reply:
            status=200
            def __init__(self, body):self.body=body
            def __enter__(self):return self
            def __exit__(self,*args):return False
            def read(self,n):return self.body[:n]
        class Opener:
            def __init__(self, info):self.info=info;self.seen=[]
            def open(self, req, timeout=0):
                self.seen.append(req.full_url)
                return Reply(json.dumps(self.info).encode())
        recent={"status":"ok","database":"connected",
                "hunter_max_marktplaats_candidates":100}
        op=Opener(recent)
        self.assertEqual(runtime.receiver_marktplaats_limit(endpoint,op),100)
        self.assertEqual(op.seen,["https://aet-cars-pro.eltakech100.workers.dev/api/health"])
        for limit in (80, "80", None, True, 1000):
            known={}
            runtime.receiver_marktplaats_limit(endpoint,Opener({**recent,"hunter_max_withdrawals":limit}),capabilities=known)
            self.assertEqual(known,{"withdrawals":80} if limit==80 else {})
        self.assertEqual(runtime.receiver_marktplaats_limit(endpoint,Opener(
            {"status":"ok","database":"connected"})),30)
        self.assertEqual(runtime.receiver_marktplaats_limit(endpoint,Opener(
            {"status":"ok","database":"connected",
             "hunter_max_marktplaats_candidates":"100"})),30)
        self.assertEqual(runtime.receiver_marktplaats_limit("https://evil.invalid",op),30)
        class Broken:
            def open(self,*args,**kwargs):raise OSError("offline")
        self.assertEqual(runtime.receiver_marktplaats_limit(endpoint,Broken()),30)


if __name__ == "__main__":
    unittest.main()

class RecoveryTelemetryTests(unittest.TestCase):
    def test_partial_transfer_only_fresh_fixed_when_not_blocked(self):
        import hunter_sync
        now = datetime.now(timezone.utc)
        status = dict(scan_health="partial_errors", search_pages_requested=10,
            detail_pages_attempted=40, requests_attempted_total=50, detail_errors=1,
            search_errors=0, blocked_this_run=False, global_backoff_active=False,
            candidate_count=8, scan_started_at=(now-timedelta(minutes=10)).isoformat(),
            checked_at=now.isoformat())
        car = dict(id="marktplaats:m123",source="marktplaats",price_type="advertised_fixed",
                   availability="not_confirmed",checked_at=now.isoformat())
        def send(s=status, c=car):
            return hunter_sync.envelope("marktplaats","12","1",now=now,source_status=s,
                combined={"schema":"aet-pro.hunter.v2","candidates":[c]})
        self.assertEqual(send()['scan']['candidate_ids'],[car['id']])
        for change in (dict(blocked_this_run=True),dict(global_backoff_active=True),
                       dict(detail_errors=6),dict(search_errors=True),dict(scan_health='blocked'),
                       dict(candidate_count=0),dict(requests_attempted_total=51)):
            with self.assertRaises(ValueError):
                send({**status,**change})
        for change in (dict(price_type='minimum_bid'), dict(availability='historical_unverified'),
                       dict(checked_at=(now-timedelta(hours=2)).isoformat())):
            with self.assertRaises(ValueError):
                send(c={**car,**change})

    def test_alert_is_aggregate_and_no_phone_receipt_is_inferred(self):
        import io,contextlib
        output=io.StringIO()
        with patch.dict('os.environ',{'AET_HUNTER_PLATFORM':'marktplaats'}),contextlib.redirect_stdout(output):
            counts=runtime.delivery_report([{'id':'private','deal_class':'uitstekend'},
                {'deal_class':'mogelijk'},{}],{'scan_health':'ok'},[{'notification':'stored'}])
        self.assertEqual(counts,{'uitstekend':1,'mogelijk':1,'onderzoek':1})
        self.assertIn('::warning',output.getvalue())
        self.assertIn('push_ontvangst=onbekend',output.getvalue())
        self.assertNotIn('private',output.getvalue())

    def test_push_is_an_aggregate_of_valid_stored_receipts_only(self):
        import io, contextlib
        output = io.StringIO()
        receipts = [
            {"notification":"stored", "push":{"sent":2,"failed":1}},
            {"notification":"stored", "push":{"sent":0,"failed":0}},
            {"notification":"stored", "push":{"sent":True,"failed":0}},
            {"notification":"stored", "push":{"sent":8,"failed":8}},
            {"notification":"stored", "push":{"sent":"do-not-log","failed":0}},
            {"notification":"stored", "push":None},
            {"notification":"replay", "push":{"sent":2,"failed":1}},
            {"notification":"not_required"}, {"received":True}]
        with patch.dict('os.environ',{'AET_HUNTER_PLATFORM':'marktplaats'}),contextlib.redirect_stdout(output):
            runtime.delivery_report([], {"scan_health":"ok"}, receipts)
        line = output.getvalue()
        self.assertIn("pushprovider_geaccepteerd=2, push_mislukt=1, zonder_toestellen=1, pushbewijs_onbekend=5", line)
        self.assertIn("::warning title=Hunter push controleren", line)
        self.assertIn("push_ontvangst=onbekend", line)
        self.assertNotIn("do-not-log", line)

    def test_no_push_warning_when_no_notification_was_due(self):
        import io, contextlib
        output = io.StringIO()
        with patch.dict('os.environ',{'AET_HUNTER_PLATFORM':'marktplaats'}),contextlib.redirect_stdout(output):
            runtime.delivery_report([], {"scan_health":"ok"}, [{"notification":"not_required"}])
        self.assertNotIn("Hunter push controleren", output.getvalue())

class RouteEvidenceLogTests(unittest.TestCase):
    def test_comparison_progress_is_bounded_and_aggregate_only(self):
        import io, contextlib
        output=io.StringIO()
        with contextlib.redirect_stdout(output):
            runtime.delivery_report([],dict(scan_health='ok',fresh_reference_targets=5,
                fresh_reference_checks_planned=3,comparison_pending=18,comparable_candidates=17,
                rotated_model_year_searches=2,rotated_model_year_checked_with_km=1,
                comparison_archive_count='private data',seller_name='private data'),[])
        for metric in ('fresh_reference_targets=5','fresh_reference_checks_planned=3',
                       'comparison_pending=18','comparable_candidates=17',
                       'rotated_model_year_searches=2','rotated_model_year_checked_with_km=1'):
            self.assertIn(metric,output.getvalue())
        self.assertNotIn('private data',output.getvalue())

    def test_new_storage_counts_are_not_transport_counts(self):
        import io, contextlib
        for receipts, label in (([dict(added=1,updated=1,unchanged=0)],"1, bijgewerkt=1, ongewijzigd=0"),
                               ([dict(notification="replay")],"onbekend"),
                               ([dict(added=2,updated=1,unchanged=0)],"onbekend")):
            output=io.StringIO()
            with contextlib.redirect_stdout(output):
                runtime.delivery_report([{},{}],{'scan_health':'ok'},receipts)
            self.assertIn("database_nieuw="+label,output.getvalue())

    def test_receipt_summary_rejects_private_text_and_distinguishes_updates_from_new(self):
        import io, contextlib
        car = dict(price_type="advertised_fixed", seller_classification="particulier",
                   mileage_km=123000, trade_estimate={"net_eur":-150},
                   title="never-print-this", deal_class="never-print-this")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "summary"
            response = {"notification":"stored","added":0,"updated":50,"unchanged":0,
                        "push":{"sent":1,"failed":0,"secret":"never-print-this"}}
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                runtime.delivery_report([car]*50, {"scan_health":"ok", "search_pages_requested":36,
                    "detail_pages_attempted":65, "requests_attempted_total":101}, [response], path)
            self.assertIn("Nieuw in AET Pro: 0", output.getvalue())
            self.assertIn("| Nieuw in AET Pro | 0 |", path.read_text())
            self.assertIn("detailcontroles **65**", path.read_text())
            self.assertIn("Onder het doel", path.read_text())
            self.assertIn("| Pushdienst geaccepteerd | 1 |", path.read_text())
            self.assertNotIn("never-print-this", path.read_text())
            runtime.delivery_report([car], {"scan_health":"partial_errors"},
                                    [{"added":"never-print-this","notification":"replay"}], path)
            self.assertIn("| Nieuw in AET Pro | onbekend |", path.read_text())
            self.assertIn("Onvolledige scan", path.read_text())
            self.assertNotIn("never-print-this", path.read_text())
            # A missing summary must not change synchronization or trigger a retry.
            self.assertEqual(runtime.delivery_report([car], {}, [], tmp)["onderzoek"], 1)

    def test_pending_routes_logged_only_for_complete_priced_private_listings(self):
        import io, contextlib
        output=io.StringIO()
        car=dict(price_type='advertised_fixed',seller_classification='particulier',mileage_km=90000,
                 financial_tier='mogelijk',trade_estimate={'net_eur':700},title='never-log-this')
        with contextlib.redirect_stdout(output):
            runtime.delivery_report([car,dict(car,driving_minutes_from_almere=50),
                dict(car,financial_tier='onderzoek'),dict(car,mileage_km=None),
                dict(car,price_type='minimum_bid'),dict(car,seller_classification='onbekend'),
                dict(car,mileage_km=True),dict(car,trade_estimate=None)],{'scan_health':'ok'},[])
        self.assertIn('particulier_vast_met_km=4, met_kostenraming=3, marge_wacht_op_route=1',output.getvalue())
        self.assertNotIn('never-log-this',output.getvalue())

    def test_high_volume_cannot_hide_missing_mileage_or_missing_estimates(self):
        import io, contextlib
        car=dict(price_type='advertised_fixed',seller_classification='particulier',mileage_km=90000,
                 financial_tier='onderzoek',trade_estimate={'net_eur':-100})
        for row, warn in ((car,False),(dict(car,mileage_km=None),True),(dict(car,trade_estimate=None),True)):
            output=io.StringIO()
            with contextlib.redirect_stdout(output):
                runtime.delivery_report([row]*50,{'scan_health':'ok'},[{'notification':'not_required'}])
            self.assertEqual('Met kostenraming:' in output.getvalue(),warn)

class WithdrawalContractTests(unittest.TestCase):
    def test_only_acknowledged_inactive_records_for_supported_healthy_runs(self):
        known = {"marktplaats:m123","marktplaats:a124","facebook:5","marktplaats:m1-invalid"}
        status = {"scan_health":"ok","withdrawn_delivery_ids":list(known)+["marktplaats:m99",None,"marktplaats:m123"]}
        active = [{"id":"marktplaats:a124"}]
        def retire(capabilities=None, **changes):
            return runtime.delivery_withdrawals({**status,**changes},known,active,
                {"withdrawals":80} if capabilities is None else capabilities)
        self.assertEqual(retire(),["marktplaats:m123"])
        for patch_status in ({"blocked_this_run":True},{"global_backoff_active":True},
                             {"scan_health":"partial_errors"},{"withdrawn_delivery_ids":None},
                             {"withdrawn_delivery_ids":["marktplaats:m123"]*81}):
            self.assertEqual(retire(**patch_status),[])
        self.assertEqual(retire({}),[])
        self.assertEqual(retire({"withdrawals":"80"}),[])

    def test_status_only_delivery_is_bound_to_revision_but_never_counted_as_a_car(self):
        import io, contextlib, scanner, hunter_sync, hunter_feed, hunter_delivery_delta
        now = datetime.now(timezone.utc)
        endpoint = "https://aet-cars-pro.eltakech100.workers.dev/api/integrations/hunter/sync"
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            env = {"AET_MODAL_LIVE_ENABLED":"I_ACCEPT_LIVE_SCANS","AET_PRO_SYNC_URL":endpoint,
                   "AET_HUNTER_SYNC_TOKEN":"x"*26,"AET_HUNTER_STATE_DIR":folder,
                   "GITHUB_RUN_ID":"200001","GITHUB_RUN_ATTEMPT":"1"}
            key = "marktplaats:m94562954"
            hunter_delivery_delta.acknowledge(root,"marktplaats",{key:"a"*64})
            feed={"version":1,"generated_at":now.isoformat(),"scan_checked_at":now.isoformat(),
                  "archived":False,"count":0,"cars":[]}
            ids, requests = [key], []
            def scan():
                (root/"marktplaats_status.json").write_text(json.dumps({
                    "checked_at":now.isoformat(),"scan_health":"ok","withdrawn_delivery_ids":ids}))
            def limits(endpoint,capabilities):
                capabilities["withdrawals"]=80
                return 100
            def send(payload,*_):
                requests.append(payload)
                return {"received":True,"withdrawn":1,"notification":"not_required"}
            log=io.StringIO()
            with (patch.object(scanner,"main",side_effect=scan),
                  patch.object(hunter_feed,"build",return_value=feed),
                  patch.object(runtime,"receiver_marktplaats_limit",side_effect=limits),
                  patch.object(hunter_sync,"send",side_effect=send),contextlib.redirect_stdout(log)):
                for _ in range(2):
                    self.assertEqual(runtime.run_platform("marktplaats",env=env),"synced")
                    ids.clear()
            first, next_scan=requests
            self.assertEqual(first["withdrawn_ids"],[key])
            self.assertNotIn("withdrawn_ids",next_scan)
            self.assertEqual(first["scan"]["candidate_ids"],[])
            self.assertEqual(first["batch"]["count"],0)
            self.assertNotEqual(first["batch"]["revision"],next_scan["batch"]["revision"])
            self.assertNotEqual(first["scan"]["id"],next_scan["scan"]["id"])
            self.assertEqual(hunter_delivery_delta.delivered_ids(hunter_delivery_delta.load(root)),{key})
            self.assertNotIn(key,log.getvalue())
            self.assertIn("afmeldingen_verwerkt=1",log.getvalue())
