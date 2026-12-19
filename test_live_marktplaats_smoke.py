"""Offline tests: smoke probe is bounded, one GET, and no private data."""
import contextlib
import io
import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from ops.github import live_marktplaats_smoke as smoke
from ops.github import public_marktplaats_integration as integration


class IntegrationQualityTests(unittest.TestCase):
    def exercise(self, cars, **changes):
        status = dict(search_pages_requested=2, detail_pages_attempted=4, scan_health="ok",
                      radius_km=60, radius_detail_inside=2, candidate_count=3)
        status.update(changes)
        def fake():
            Path("marktplaats_status.json").write_text(json.dumps(status))
        out = io.StringIO()
        with patch.dict(os.environ, {"GITHUB_REPOSITORY":integration.OWNER, "GITHUB_REF":integration.REF}), \
                patch("scanner.main", side_effect=fake), \
                patch("hunter_pro_export.build_payload", return_value={"candidates":cars}), \
                contextlib.redirect_stdout(out):
            code = integration.main()
        self.assertNotIn("PRIVATE-ID", out.getvalue())
        return code, out.getvalue()

    def test_quality_separates_raw_hits_and_export_and_warns_without_publishing(self):
        car = dict(id="PRIVATE-ID", location_label="Almere", distance_almere_m=60000, deal_class="onderzoek",
                   financial_tier="mogelijk", price_type="advertised_fixed",
                   seller_classification="particulier", mileage_km=110000)
        code, report = self.exercise([car])
        self.assertEqual(code, 0)
        for field in ("candidate_count: 3", "eligible_before_delivery_history: 1",
                      "possible: 0", "research: 1", "needs_route_check: 1",
                      "eligible_fixed_private_with_km: 1", "::warning::"):
            self.assertIn(field, report)
        self.assertNotIn("radius_outside:", report)  # missing counters are unknown

    def test_bad_radius_duplicates_and_unhealthy_scans_do_not_pass(self):
        car = dict(id="PRIVATE-ID", location_label="Almere", distance_almere_m=0)
        for cars in ([car, car], [dict(car, location_label="Onbekend")], [dict(car, distance_almere_m=60001)], [{"id":"PRIVATE-ID"}]):
            self.assertEqual(self.exercise(cars)[0], 1)
        for overrides in ({"scan_health":"partial_errors"}, {"radius_km":75},
                          {"blocked_this_run":True}, {"global_backoff_active":True}):
            self.assertEqual(self.exercise([], **overrides)[0], 1)

    def test_empty_selection_surfaces_shortage(self):
        code, report = self.exercise([])
        self.assertEqual(code, 0)
        self.assertIn("eligible_before_delivery_history: 0", report)
        self.assertIn("::warning::", report)


class LiveSmokeTests(unittest.TestCase):
    def test_one_fetch_and_no_detail_requests(self):
        calls = []
        def fake(url):
            calls.append(url)
            html = '<a href="/v/auto-s/opel/m123456789-opel-corsa-2012">auto</a>'
            return html, "https://www.marktplaats.nl/q/opel%20corsa/", 200
        ok, msg = smoke.smoke(fake)
        self.assertTrue(ok, msg)
        self.assertIn("1 unique car listing", msg)
        self.assertEqual(calls, ["https://www.marktplaats.nl/q/opel%20corsa/"])

    def test_403_stops_without_retry(self):
        calls = []
        def fake(url):
            calls.append(url)
            raise HTTPError(url, 403, "do-not-show-private-response", {}, None)
        ok, msg = smoke.smoke(fake)
        self.assertFalse(ok)
        self.assertIn("403", msg)
        self.assertEqual(len(calls), 1)
        self.assertNotIn("do-not-show-private-response", msg)

    def test_empty_or_login_page_not_proof_of_valid_scan(self):
        ok, msg = smoke.smoke(
            lambda url: ("<html>Sign in</html>", url, 200))
        self.assertFalse(ok)

    def test_external_redirect_is_rejected(self):
        ok, msg = smoke.smoke(
            lambda url: ('<a href="/v/auto-s/opel/m123456789-car">x</a>',
                         "https://untrusted.example/landing", 200))
        self.assertFalse(ok)

    def test_not_owner_main_never_fetches(self):
        with patch.dict(os.environ, {"GITHUB_REPOSITORY": "other/fork",
                                      "GITHUB_REF": smoke.REF}, clear=True), \
                patch.object(smoke.scanner, "fetch") as fetch, \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(smoke.main(), 1)
            fetch.assert_not_called()


if __name__ == "__main__":
    unittest.main()
