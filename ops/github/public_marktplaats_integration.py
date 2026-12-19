"""One-off, developer-initiated live integration of the public Marktplaats scanner.

No private repositories, third-party provider calls, cloud sync, secrets,
published candidate URLs, saved outputs, or scheduled runs.
This is not a production background Hunter or an AET Pro import.
"""
from __future__ import annotations

import contextlib
import json
import os
import sys
import tempfile
from pathlib import Path

OWNER = "ali00978/aet-hunter-public"
REF = "refs/heads/main"
SAFE_COUNTERS = (
    "candidate_count", "hotlist_count", "bid_opportunity_count",
    "search_pages_requested", "detail_pages_attempted",
    "requests_attempted_total", "search_errors", "detail_errors",
    "radius_km", "radius_outside", "radius_detail_unknown", "radius_detail_inside",
    "engine_searches", "engine_new_private_with_km", "locality_missing",
    "fixed_private_candidates", "fixed_private_candidates_with_market_comparisons",
)


def local_quality(root: Path, status: dict) -> dict:
    """Run the actual selection and export locally. No upload or sent-ID history."""
    import hunter_feed
    import hunter_pro_export
    from marktplaats_data import within_almere_radius, place_label

    if status.get("radius_km") != 60:
        raise ValueError("unexpected radius")
    previous = hunter_feed.ROOT
    try:
        hunter_feed.ROOT = root
        feed = hunter_feed.build(limit=300)
    finally:
        hunter_feed.ROOT = previous
    if feed.get("archived") or not all(within_almere_radius(r) for r in feed["cars"]):
        raise ValueError("invalid feed")
    cars = hunter_pro_export.build_payload(feed, limit=100)["candidates"]
    if not all(within_almere_radius(r) and place_label(r.get("location_label")) for r in cars) or len({r["id"] for r in cars}) != len(cars):
        raise ValueError("invalid selection")
    return {
        "eligible_before_delivery_history": len(cars),
        "eligible_fixed_private_with_km": sum(
            c.get("price_type") == "advertised_fixed" and c.get("seller_classification") == "particulier"
            and type(c.get("mileage_km")) is int and 0 < c["mileage_km"] <= 330000 for c in cars),
        "excellent": sum(c.get("deal_class") == "uitstekend" for c in cars),
        "possible": sum(c.get("deal_class") == "mogelijk" for c in cars),
        "research": sum(c.get("deal_class") == "onderzoek" for c in cars),
        "needs_route_check": sum(c.get("financial_tier") in ("uitstekend", "mogelijk")
                                 and c.get("driving_minutes_from_almere") is None for c in cars),
    }


def main() -> int:
    if os.environ.get("GITHUB_REPOSITORY") != OWNER or os.environ.get("GITHUB_REF") != REF:
        print("REFUSED: the integration test only runs on the owner's public main branch")
        return 1

    # Import after owner check; no repository tokens or private code are used.
    import scanner

    previous_directory = Path.cwd()
    with tempfile.TemporaryDirectory(prefix="aet-public-integration-") as workdir:
        try:
            os.chdir(workdir)
            # The scanner may print links or descriptions on unexpected errors.
            # Never expose that output in PUBLIC Actions logs.
            with open(os.devnull, "w", encoding="utf-8") as sink:
                with contextlib.redirect_stdout(sink), contextlib.redirect_stderr(sink):
                    scanner.main()
            status = json.loads(Path("marktplaats_status.json").read_text(encoding="utf-8"))
            if not isinstance(status, dict):
                raise ValueError("invalid aggregate scan status")
        except Exception as error:
            print("Live scanner integration FAILED (failure class: "
                  + type(error).__name__ + "). No raw records or URLs logged.")
            return 1
        finally:
            os.chdir(previous_directory)

        print("Public Marktplaats live integration finished (no private repository or AET Pro access).")
        for field in SAFE_COUNTERS:
            value = status.get(field)
            if type(value) is int and 0 <= value <= 1000000:
                print(field + ": " + str(value))
        print("scan_health: " + str(status.get("scan_health") in ("ok", "healthy")))
        print("blocked_this_run: " + str(status.get("blocked_this_run") is True))
        print("Candidate details and any temporary scan JSON are deleted after the test.")

        if status.get("blocked_this_run") or status.get("global_backoff_active"):
            print("Integration marked unsuccessful: marketplace imposed a restriction; no retries.")
            return 1
        if not isinstance(status.get("search_pages_requested"), int) or status["search_pages_requested"] < 1:
            print("Integration marked unsuccessful: no search pages requested.")
            return 1
        if not isinstance(status.get("detail_pages_attempted"), int) or status["detail_pages_attempted"] < 1:
            print("Integration marked incomplete: no advert detail page tested.")
            return 1
        if status.get("scan_health") not in ("ok", "healthy"):
            print("Integration marked incomplete: unhealthy scan.")
            return 1
        try:
            with open(os.devnull, "w", encoding="utf-8") as sink:
                with contextlib.redirect_stdout(sink), contextlib.redirect_stderr(sink):
                    quality = local_quality(Path(workdir), status)
        except Exception:
            print("Integration marked unsuccessful: check local selection and 60 km guard.")
            return 1
        for field, value in quality.items():
            print(field + ": " + str(value))
        if quality["eligible_before_delivery_history"] < 50:
            print("::warning::Minder dan 50 geschikte advertenties binnen 60 km vóór controle op eerder verzonden auto's.")
        return 0


if __name__ == "__main__":
    sys.exit(main())
