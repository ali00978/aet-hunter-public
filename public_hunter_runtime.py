"""Stand-alone Hunter production pipeline.

It imports ONLY source in this PUBLIC repository. Data and snapshots remain in
an external private volume; GitHub Actions is only used to deploy the software.
"""
from __future__ import annotations

import contextlib
import json
import os
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

EXPECTED_HOST = "aet-cars-pro.eltakech100.workers.dev"
EXPECTED_PATH = "/api/integrations/hunter/sync"
STATE_ENV = "AET_HUNTER_STATE_DIR"


def require_sync(env):
    endpoint = env.get("AET_PRO_SYNC_URL", "")
    token = env.get("AET_HUNTER_SYNC_TOKEN", "")
    try:
        p = urlsplit(endpoint)
        valid = (p.scheme == "https" and p.hostname == EXPECTED_HOST and
                 p.path == EXPECTED_PATH and p.port in (None, 443) and
                 not (p.username or p.password or p.query or p.fragment))
    except ValueError:
        valid = False
    if not valid or len(token) < 24:
        raise ValueError("Missing or invalid AET Pro sync configuration")
    return endpoint, token


def receiver_marktplaats_limit(endpoint, opener=None, *, capabilities=None):
    """Negotiate capacity with *our own* AET Pro Worker, never the marketplaces.

    Earlier deployed Workers reject >30. Fail closed to 30 if the harmless
    public health response is missing, offline, redirected or malformed.
    """
    from urllib.request import Request, build_opener, HTTPRedirectHandler

    class NoRedirects(HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            return None

    if not isinstance(endpoint, str) or not endpoint.endswith(EXPECTED_PATH):
        return 30
    health = "https://" + EXPECTED_HOST + "/api/health"
    opener = opener or build_opener(NoRedirects())
    try:
        request = Request(health, headers={"Accept": "application/json", "User-Agent":"AET-Hunter/1"},
                          method="GET")
        with opener.open(request, timeout=7) as response:
            raw = response.read(4097)
            if response.status != 200 or len(raw) > 4096:
                return 30
        data = json.loads(raw.decode("utf-8"))
        if (isinstance(data, dict) and data.get("status") == "ok"
                and data.get("database") == "connected"
                and type(data.get("hunter_max_marktplaats_candidates")) is int
                and data["hunter_max_marktplaats_candidates"] >= 100):
            if (isinstance(capabilities, dict) and
                    type(data.get("hunter_max_withdrawals")) is int and
                    data["hunter_max_withdrawals"] == 80):
                capabilities["withdrawals"] = 80
            return 100
    except (OSError, ValueError, TypeError, UnicodeError, RuntimeError):
        return 30
    return 30


def load_object(path):
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("Unexpected status format")
    return payload


def run_scanner_with_progress(scan, interval_seconds=120, emit=None):
    """Keep a GitHub Actions log responsive without revealing any listings.

    Marketplace logs are intentionally redirected to /dev/null so URLs and
    seller data never leave the runner. Progress uses an independent, fixed
    aggregate message and does not make requests, shorten pacing or change
    the scanner's selection/retry logic.
    """
    if emit is None:
        stream = sys.stdout
        def emit(message):
            print(message, file=stream, flush=True)
    if not isinstance(interval_seconds, (int, float)) or interval_seconds <= 0:
        raise ValueError("Invalid heartbeat interval")
    stop = threading.Event()
    started = time.monotonic()
    def heartbeat():
        while not stop.wait(interval_seconds):
            minutes = max(0, int((time.monotonic()-started)//60))
            emit(f"marktplaats: scan is actief na {minutes} minuten; "
                 "geen versnelling of extra verzoeken")
    worker = threading.Thread(target=heartbeat, name="aet-scan-progress",
                              daemon=True)
    emit("marktplaats: scan gestart; resultaten worden privé verwerkt")
    worker.start()
    try:
        return scan()
    finally:
        stop.set()
        worker.join(timeout=1)


def safe_scan_counters(status):
    """Only fixed numeric telemetry; never publish candidate/seller fields."""
    if not isinstance(status,dict):
        return None
    fields=("search_pages_requested","detail_pages_attempted",
            "requests_attempted_total")
    values=[]
    for field in fields:
        value=status.get(field)
        if type(value) is not int or not 0<=value<=145:
            return None
        values.append(value)
    return tuple(values)




def safe_marktplaats_research_counts(feed):
    """Only bounded aggregate funnel counters may enter public Actions logs."""
    if not isinstance(feed, dict):
        return None
    values = feed.get("research_diagnostics")
    if not isinstance(values, dict):
        return None
    fields = ("source_records", "eligible", "invalid_or_excluded",
              "stale", "technical_risk", "vehicle_warnings", "dealer",
              "unverified_seller_bid", "price_ineligible", "outside_almere_area",
              "previously_delivered", "duplicate", "unique_after_filter",
              "selected", "selected_unknown_seller", "selected_search_cards",
              "selected_fixed_prices", "selected_bid_prices")
    if any(type(values.get(k,0)) is not int or not 0 <= values.get(k,0) <= 20000
           for k in fields):
        return None
    numbers = {k:values.get(k,0) for k in fields}
    rejected = sum(numbers[k] for k in fields[2:10])
    if (numbers["source_records"] != numbers["eligible"]+rejected or
            numbers["eligible"] != numbers["previously_delivered"]+
            numbers["duplicate"]+numbers["unique_after_filter"] or
            numbers["selected"] > numbers["unique_after_filter"] or
            numbers["selected_unknown_seller"]+numbers["selected_search_cards"] >
            numbers["selected"] or
            (numbers["selected_fixed_prices"] + numbers["selected_bid_prices"] +
             numbers["selected_search_cards"] != numbers["selected"]) or
            numbers["selected_bid_prices"] > 2):

        return None
    return numbers


def safe_marktplaats_price_quality(status):
    """Show verified-price acquisition health without exposing a single advert.

    This distinguishes search-card price visibility from detail pages that
    actually returned fixed prices. These cannot be conflated into deals.
    """
    if not isinstance(status, dict):
        return None
    fields = ("detail_pages_attempted", "detail_errors",
              "fixed_price_candidates", "fixed_private_candidates",
              "bidding_or_request_candidates", "search_cards_considered",
              "search_cards_with_visible_price")
    values = []
    for name in fields:
        value = status.get(name)
        if type(value) is not int or not 0 <= value <= 20000:
            return None
        values.append(value)
    details, errors, fixed, private, bids, cards, visible = values
    if (details > 145 or errors > details or fixed > details or
            private > fixed or bids > details or fixed+bids > details or
            visible > cards):
        return None
    return {"details": details, "errors": errors, "fixed": fixed,
            "private": private, "bid_or_request": bids,
            "cards": cards, "visible_price_cards": visible}


def safe_marktplaats_discovery_counts(status):
    """Public Actions logs contain bounded COUNTS, never private listings."""
    if not isinstance(status, dict):
        return None
    fields = ("new_detail_links_planned", "recheck_detail_links_planned",
              "new_delivery_detail_links_planned",
              "already_delivered_detail_links_planned")
    values = []
    for name in fields:
        value = status.get(name)
        if type(value) is not int or not 0 <= value <= 145:
            return None
        values.append(value)
    if (values[0] + values[1] !=
            values[2] + values[3]):
        return None
    return tuple(values)



def safe_marktplaats_failure_summary(status):
    """Bounded diagnostic counts only; never log listing data or raw errors."""
    if not isinstance(status, dict):
        return None
    health = status.get("scan_health")
    if health not in ("blocked", "partial_errors", "idle_no_requests"):
        return None
    search_errors = status.get("search_errors")
    detail_errors = status.get("detail_errors")
    blocked = status.get("blocked_this_run")
    if (type(search_errors) is not int or not 0 <= search_errors <= 145
            or type(detail_errors) is not int or not 0 <= detail_errors <= 145
            or type(blocked) is not bool):
        return None
    return health, search_errors, detail_errors, blocked


def checkpoint_history_count(checkpoint, platform):
    """Only return a validated count, never an encrypted-state car identifier."""
    if platform not in ("marktplaats", "facebook") or not isinstance(checkpoint, dict):
        raise ValueError("Invalid checkpoint platform")
    remembered = checkpoint.get(platform)
    if not isinstance(remembered, dict) or len(remembered) > 3000:
        raise ValueError("Invalid delivery checkpoint telemetry")
    return len(remembered)


def durable_scan_identity(env):
    """Use GitHub's stable job identity instead of a fresh nanosecond ID.

    A repeated GitHub attempt belongs to the SAME logical scan, so keep
    its ID stable across retries for AET Pro idempotency. Standalone
    non-GitHub tests use the timestamp fallback.
    """
    run_id = str(env.get("GITHUB_RUN_ID") or "")
    attempt = str(env.get("GITHUB_RUN_ATTEMPT") or "1")
    if (run_id.isascii() and run_id.isdigit()
            and 1 <= len(run_id) <= 20
            and attempt.isascii() and attempt.isdigit()
            and 1 <= len(attempt) <= 5):
        return run_id, "1"
    return str(time.time_ns()), "1"



def delivery_withdrawals(status, known, active, capabilities):
    """No absence inference from weak results, redirects or a partial scan."""
    import re
    rows = status.get("withdrawn_delivery_ids")
    if (capabilities.get("withdrawals") != 80 or status.get("scan_health") != "ok"
            or status.get("blocked_this_run") or status.get("global_backoff_active")
            or not isinstance(rows, list) or not 1 <= len(rows) <= 80):
        return []
    protected = {row["id"] for row in active}
    return sorted({key for key in rows if isinstance(key, str)
                   and re.fullmatch(r"marktplaats:[ma][0-9]{1,20}", key)
                   and key in known and key not in protected})


def stable_marktplaats_batch_run_id(run_id, candidates):
    """Bind an idempotent GitHub scan identity to the exact candidate content.

    If batch 1 was acknowledged but batch 2 failed, a same-run retry may now
    have batch 2 as its first (and only) outbound request. Never reuse the
    original batch-1 scan ID for that different payload. Identical retries
    keep the same ID even when a batch moves to a different index.
    Only digits are used to preserve the current sync envelope contract.
    """
    if not isinstance(run_id, str) or not run_id.isascii() or not run_id.isdigit():
        raise ValueError("Invalid Hunter run identity")
    if not isinstance(candidates, list):
        raise ValueError("Invalid Hunter batch")
    items = [(item.get("id"), item.get("content_hash"))
             for item in candidates if isinstance(item, dict)]
    ids = [key for key, _ in items]
    if (len(items) != len(candidates) or any(
            not isinstance(key, str) or
            not key.startswith("marktplaats:") or
            (digest is not None and (
                not isinstance(digest, str) or len(digest) != 64 or
                any(ch not in "0123456789abcdef" for ch in digest)))
            for key, digest in items)
            or len(set(ids)) != len(ids)):
        raise ValueError("Invalid or duplicated Marktplaats batch identity")
    import hashlib
    # Same IDs but different seller content must NOT reuse an earlier scan ID.
    # Existing Worker idempotency requires identical scan IDs to mean the
    # exact same payload. Missing digests are supported for older test data.
    digest = hashlib.sha256(json.dumps(
        sorted((key, digest or "") for key, digest in items),
        separators=(",", ":")).encode("utf-8")).digest()
    # 64-bit domain-specific numerical fingerprint, preserving leading zeroes.
    suffix = str(int.from_bytes(digest[:8], "big")).zfill(20)
    return run_id + suffix


def provider_preflight_label(status):
    """Expose only known diagnostic codes, never provider replies or tokens."""
    if not isinstance(status,dict):
        return None
    allowed = {
        "pending_state_corrupt", "awaiting_existing_actor",
        "apify_balance_format_unknown", "apify_account_data_unknown",
        "apify_account_http_401", "apify_account_http_403",
        "apify_account_http_429", "apify_account_http_5xx",
        "apify_account_http_other", "apify_account_network_unavailable",
        "apify_account_invalid_response", "apify_included_credit_unknown",
        "apify_free_monthly_reserve_exhausted",
        "apify_remaining_included_credit_low", "provider_gate_unknown"
    }
    value=status.get("preflight_reason")
    return value if isinstance(value,str) and value in allowed else None


def provider_status_label(status):
    """Safe aggregate information only, never attacker-supplied strings."""
    if not isinstance(status,dict):
        return "invalid_status"
    allowed = {
        "ok", "empty_response", "no_vehicle_candidates", "request_failed",
        "preflight_failed", "budget_cap_reached", "provider_cooldown",
        "http_error", "provider_pending", "provider_run_failed", "disabled"
    }
    value = status.get("status")
    return value if isinstance(value,str) and value in allowed else "unknown"


def delivery_report(candidates, status, receipts, summary_file=None):
    """Bounded public metrics only. A Worker receipt is not a phone receipt."""
    classes = ("uitstekend", "mogelijk", "onderzoek")
    counts = {k:0 for k in classes}
    for car in candidates:
        label = car.get("deal_class")
        counts[label if label in classes else "onderzoek"] += 1
    delivery = "voldoende" if len(candidates) >= 50 else "laag" if candidates else "leeg"
    print("marktplaats: opbrengst=" + delivery + ", " +
          ", ".join(k+"="+str(v) for k,v in counts.items()) +
          ", route_onbekend=" + str(sum(c.get("driving_minutes_from_almere") is None
                                         for c in candidates)), flush=True)
    fixed = [c for c in candidates if c.get("price_type") == "advertised_fixed"]
    complete = [c for c in fixed if type(c.get("mileage_km")) in (int,float)
                and 0 < c["mileage_km"] <= 330000 and c.get("seller_classification") == "particulier"]
    estimated = [c for c in complete if isinstance(c.get("trade_estimate"), dict)]
    needs_route = sum(c.get("financial_tier") in ("uitstekend", "mogelijk")
                      and c.get("driving_minutes_from_almere") is None for c in estimated)
    print("marktplaats: particulier_vast_met_km=" + str(len(complete)) +
          ", met_kostenraming=" + str(len(estimated)) +
          ", marge_wacht_op_route=" + str(needs_route), flush=True)
    for field in ("local_unique_cards", "local_bidding_cards", "local_budget_fixed_cards",
                  "local_new_budget_fixed_cards", "local_new_budget_parsed",
                  "local_bid_research_checked", "local_bid_research_fixed_private",
                  "local_model_pages", "local_model_new_private_with_km",
                  "locality_missing", "engine_searches", "engine_new_private_with_km", "radius_km", "radius_outside", "radius_detail_unknown", "radius_detail_inside",
                  "affordable_fixed_backlog_ready_at_start", "detail_request_budget",
                  "fresh_reference_targets", "fresh_reference_checks_planned",
                  "verified_reference_targets", "verified_reference_replacements",
                  "comparable_candidates", "comparison_pending", "comparison_archive_count",
                  "references_pending_price_check",
                  "cost_supported_cards", "extra_private_planned", "extra_private_searches",
                  "extra_private_fresh", "extra_private_checked_with_km",
                  "rotated_model_year_searches", "rotated_model_year_checked_with_km",
                  "extra_model_year_searches", "extra_model_year_checked_with_km",
                  "budget_searches", "budget_unseen_affordable",
                  "withdrawn_on_search", "deeper_pages", "private_model_pages",
                  "recycled_followup_requests", "followup_new_details",
                  "followup_new_budget_private_with_km",
                  "private_new_affordable", "generic_new_affordable",
                  "unseen_affordable_private_search_cards"):
        n = status.get(field)
        if type(n) is int and 0 <= n <= 20000:
            print("marktplaats: " + field + "=" + str(n), flush=True)
    # A transport acknowledgment is distinct from new database rows.
    # An idempotent retry may have no import totals. Never fill gaps with zero.
    new_rows = None
    keys = ("added", "updated", "unchanged")
    if (receipts and all(type(r.get(k)) is int and 0 <= r[k] <= 100
                         for r in receipts for k in keys)
            and sum(r[k] for r in receipts for k in keys) == len(candidates)):
        new_rows = sum(r["added"] for r in receipts)
        print("marktplaats: database_nieuw=" + str(new_rows)
              + ", bijgewerkt=" + str(sum(r["updated"] for r in receipts))
              + ", ongewijzigd=" + str(sum(r["unchanged"] for r in receipts)), flush=True)
    else:
        print("marktplaats: database_nieuw=onbekend", flush=True)
    notices = [r.get("notification") for r in receipts]
    confirmed = sum(n == "stored" for n in notices)
    failed = sum(n == "failed" for n in notices)
    print("marktplaats: appmeldingen_opgeslagen=" + str(confirmed) +
          ", melding_mislukt=" + str(failed) + ", push_ontvangst=onbekend", flush=True)
    missing = sum(n not in ("stored", "failed", "not_required", "replay") for n in notices)
    print("marktplaats: ontvangstbewijzen=" + str(len(receipts)) +
          ", melding_onbekend=" + str(missing), flush=True)
    # AET Pro sends to at most ten registered devices per stored notice.
    # Do not log endpoints, errors or untrusted receipt fields in public CI.
    accepted = rejected = no_devices = unverified = 0
    for receipt in receipts:
        if receipt.get("notification") != "stored":
            continue
        push = receipt.get("push")
        if (not isinstance(push, dict)
                or not all(type(push.get(k)) is int and 0 <= push[k] <= 10
                           for k in ("sent", "failed"))
                or push["sent"] + push["failed"] > 10):
            unverified += 1
            continue
        accepted += push["sent"]
        rejected += push["failed"]
        no_devices += int(push["sent"] + push["failed"] == 0)
    print("marktplaats: pushprovider_geaccepteerd=" + str(accepted)
          + ", push_mislukt=" + str(rejected)
          + ", zonder_toestellen=" + str(no_devices)
          + ", pushbewijs_onbekend=" + str(unverified + missing), flush=True)
    if rejected or no_devices or unverified:
        summary = ("Pushberichten controleren. Mislukt=" + str(rejected)
                   + ", zonder geregistreerd toestel=" + str(no_devices)
                   + ", geen geldig providerbewijs=" + str(unverified))
        if os.getenv("AET_HUNTER_PLATFORM") == "marktplaats":
            print("::warning title=Hunter push controleren::" + summary, flush=True)
        else:
            print(summary, flush=True)
    priced = sum(c.get("price_type") == "advertised_fixed" for c in candidates)
    if summary_file:
        # Only bounded counters may reach this public page. No titles, identifiers,
        # external messages or addresses, even if a provider returns malformed data.
        totals = safe_scan_counters(status)
        volume = ("Zoekpagina’s **%d** · detailcontroles **%d** · aanvragen **%d**.\n\n" % tuple(totals)
                  if totals else "")
        rows = (("Overgedragen", len(candidates)), ("Nieuw in AET Pro", new_rows),
                ("Vaste prijs", priced), ("Particulier met vaste prijs en km", len(complete)),
                ("Met kostenraming", len(estimated)), ("Marge gehaald, rit onbekend", needs_route),
                ("Uitstekend", counts["uitstekend"]), ("Mogelijk", counts["mogelijk"]),
                ("Overig onderzoek", counts["onderzoek"]), ("Appmeldingen opgeslagen", confirmed),
                ("Appmeldingen mislukt", failed), ("Pushdienst geaccepteerd", accepted),
                ("Pushdienst geweigerd", rejected), ("Geen toestel", no_devices),
                ("Pushbewijs ontbreekt", unverified + missing))
        try:
            with Path(summary_file).open("a", encoding="utf-8") as summary:
                summary.write("#### AET Pro · ontvangst bevestigd\n\n" + volume)
                summary.write("| Onderdeel | Aantal |\n|---|---:|\n")
                for name, value in rows:
                    summary.write("| " + name + " | " +
                                  ("onbekend" if value is None else str(value)) + " |\n")
                summary.write("\nWeergave op het toestel is onbekend.\n\n")
                if status.get("scan_health") != "ok":
                    summary.write("**Onvolledige scan.**\n\n")
                if len(complete) < 50 or (new_rows is not None and new_rows < 50):
                    summary.write("**Onder het doel van 50 relevante nieuwe advertenties.**\n\n")
        except OSError:
            print("marktplaats: workflowoverzicht_niet_beschikbaar", flush=True)
    if (len(complete) < 50 or (new_rows is not None and new_rows < 50)
            or not estimated or failed or (missing and candidates)
            or status.get("scan_health") != "ok"):

        # GitHub annotation only in the live job, never in offline test output.
        message = ("Marktplaats: " + str(len(candidates)) +
                   " bevestigde overdrachten, doel 50-100. Nieuw in AET Pro: "
                   + (str(new_rows) if new_rows is not None else "onbekend") +
                   ". Meldingsfouten: " + str(failed)
                   + ". Vaste prijzen: " + str(priced)
                   + ". Particulier met vaste prijs en km: " + str(len(complete))
                   + ". Met kostenraming: " + str(len(estimated))
                   + ". Melding onbekend: " + str(missing)
                   + ". Deelscan: " + str(status.get("scan_health") == "partial_errors"))
        if os.getenv("AET_HUNTER_PLATFORM") == "marktplaats":
            print("::warning title=Hunter opbrengst controleren::" + message, flush=True)
        else:
            print(message, flush=True)
    return counts


def run_platform(platform, persist=lambda: None, reload=lambda: None, env=None):
    env = env if env is not None else os.environ
    if platform not in ("marktplaats", "facebook"):
        raise ValueError("Unsupported Hunter platform")
    if env.get("AET_MODAL_LIVE_ENABLED") != "I_ACCEPT_LIVE_SCANS":
        print("Production Hunter intentionally disabled; no scan")
        return "disabled"
    if platform == "facebook" and env.get("AET_FACEBOOK_ENABLED") != "true":
        print("Facebook disabled by explicit spend control; no paid call")
        return "disabled"
    endpoint, token = require_sync(env)  # Do not spend requests on a broken target.
    root = Path(env.get(STATE_ENV, "/mnt/aet-hunter-state"))
    if not root.is_absolute():
        raise ValueError("Hunter state directory must be absolute")
    root.mkdir(parents=True, exist_ok=True)
    reload()
    import hunter_feed
    import hunter_pro_combined
    import hunter_sync
    import facebook_hunter
    # Restore module paths even on a failed run. This avoids a later scan
    # or offline test accidentally reading an earlier temporary directory.
    previous_paths = (hunter_feed.ROOT, hunter_pro_combined.OUTPUT,
                      hunter_sync.ROOT, facebook_hunter.ROOT)
    # Inject persistent storage without writing any records to the code tree.
    hunter_feed.ROOT = root
    hunter_pro_combined.OUTPUT = root / "hunter_pro_combined.json"
    hunter_sync.ROOT = root
    facebook_hunter.ROOT = root
    cwd = Path.cwd()
    source = "marktplaats" if platform == "marktplaats" else "facebook-apify"
    try:
        os.chdir(root)
        if platform == "marktplaats":
            import scanner
            # An earlier healthy encrypted checkpoint is not proof that THIS
            # invocation completed. The scanner must write a new status file
            # before any old candidates can be synchronized as fresh.
            status_path = root / "marktplaats_status.json"
            try:
                previous_status = status_path.stat()
                previous_marker = (previous_status.st_ino,
                                   previous_status.st_mtime_ns,
                                   previous_status.st_size)
            except FileNotFoundError:
                previous_marker = None
            try:
                def quiet_scan():
                    with open(os.devnull, "w", encoding="utf-8") as sink:
                        with contextlib.redirect_stdout(sink), contextlib.redirect_stderr(sink):
                            return scanner.main()
                run_scanner_with_progress(quiet_scan)
            finally:
                # Keep restriction cooldown and history even if scanner fails.
                persist()
            status = load_object(status_path)
            new_stat = status_path.stat()
            new_marker = (new_stat.st_ino, new_stat.st_mtime_ns,
                          new_stat.st_size)
            if previous_marker is not None and new_marker == previous_marker:
                # Fail closed if scanner.main() silently returned early and
                # left yesterday's successful health flag untouched.
                print("marktplaats: scan_health=ongewijzigde_status_vorige_scan",
                      flush=True)
                return "unhealthy"
            totals = safe_scan_counters(status)
            if totals:
                print("marktplaats: pagina's=" + str(totals[0]) +
                      ", advertenties=" + str(totals[1]) +
                      ", verzoeken=" + str(totals[2]), flush=True)
            private_pages = status.get("private_brand_searches_completed")
            if type(private_pages) is int and 0 <= private_pages <= 5:
                print("marktplaats: particuliere_merkzoekpagina's=" + str(private_pages),
                      flush=True)
            year_pages = status.get("private_year_searches_completed")
            if type(year_pages) is int and 0 <= year_pages <= 10:
                print("marktplaats: particuliere_bouwjaarzoekpaginas=" + str(year_pages),
                      flush=True)
            supply = status.get("detail_supply_at_selection")
            names = ("affordable_fixed_non_dealer", "affordable_unverified_search_hint",
                     "affordable_bid_or_request", "dealer_or_expensive_reference",
                     "clear_nonrunning_risk", "unknown_or_other")
            if (isinstance(supply, dict)
                    and all(type(supply.get(k)) is int and 0 <= supply[k] <= 20000 for k in names)
                    and sum(supply[k] for k in names) == supply.get("total_request_eligible")):
                print("marktplaats: beschikbare_detailwachtrij " +
                      ", ".join(k + "=" + str(supply[k]) for k in names), flush=True)
            superseded = status.get("pending_superseded_by_live_search")
            if type(superseded) is int and 0 <= superseded <= 1000:
                print("marktplaats: verouderde_wachtrijregels_verwijderd=" + str(superseded),
                      flush=True)
            quality = safe_marktplaats_price_quality(status)
            if quality is not None:
                print("marktplaats: detailprijzen bevestigd_vast=" +
                      str(quality["fixed"]) +
                      ", particulier_vast=" + str(quality["private"]) +
                      ", bied_of_aanvraag=" + str(quality["bid_or_request"]) +
                      ", detailfouten=" + str(quality["errors"]) +
                      ", zichtbare_zoekkaartprijzen=" +
                      str(quality["visible_price_cards"]) + "/" +
                      str(quality["cards"]), flush=True)
            diagnostics = safe_marktplaats_discovery_counts(status)
            if diagnostics:
                print("marktplaats: nooit_eerder_geopend=" + str(diagnostics[0]) +
                      ", hercontrole=" + str(diagnostics[1]) +
                      ", nog_niet_doorgestuurd=" + str(diagnostics[2]) +
                      ", al_eerder_doorgestuurd=" + str(diagnostics[3]),
                      flush=True)
            healthy = status.get("scan_health") == "ok"
            partial = hunter_sync.usable_partial_scan(status)
            if partial:
                print("marktplaats: scan_health=partial_errors, alleen verse detailcontroles", flush=True)
        else:
            from public_apify_collector import collect
            status = collect(root, env, persist)
            healthy = status.get("status") == "ok"
        if platform == "facebook":
            print("facebook: provider_status=" + provider_status_label(status),
                  flush=True)
            reason=provider_preflight_label(status)
            if reason is not None:
                print("facebook: veilige_preflight_reden=" + reason,flush=True)
            # Only a fixed Python exception type, never provider URLs,
            # response bodies, listing data or token values.
            kind=status.get("error_type")
            if kind in ("TimeoutError","URLError","HTTPError","ValueError",
                        "TypeError","JSONDecodeError","OSError"):
                print("facebook: provider_exception="+kind,flush=True)
            if status.get("recovered_existing") is True:
                print("facebook: eerdere Apify-run hersteld zonder nieuwe start",
                      flush=True)
        print(platform + ": healthy=" + str(healthy))
        if not healthy and not (platform == "marktplaats" and partial):
            if platform == "marktplaats":
                failure = safe_marktplaats_failure_summary(status)
                if failure is not None:
                    label, search_errors, detail_errors, blocked = failure
                    print("marktplaats: scan_health=" + label +
                          ", zoekfouten=" + str(search_errors) +
                          ", detailfouten=" + str(detail_errors) +
                          ", geblokkeerd=" + str(blocked), flush=True)
            return "unhealthy"
        now = datetime.now(timezone.utc)
        # Load only acknowledged deliveries, BEFORE choosing the next 30
        # records. Already acknowledged top-100 ads must not conceal new cars
        # in positions 101-300 of the existing offline research archive.
        from hunter_delivery_delta import (
            load as load_delivered, plan, acknowledge,
            delivered_ids, known_delivery_keys)
        checkpoint = load_delivered(root)
        # Count only: the public Actions log must never disclose actual IDs,
        # prices, URLs or seller information. This shows whether encrypted
        # delivery history survived between the scheduled scans.
        print(platform + ": eerder_bevestigd_in_historie=" +
              str(checkpoint_history_count(checkpoint, platform)), flush=True)
        rechecks = []
        capabilities = {}
        broader_mp_feed = None
        previous_mp_signatures = None
        mp_limit = 30
        if platform == "marktplaats":
            # Preserve the original 30-card snapshot/export for existing
            # consumers. The sync selection can inspect 100 already collected
            # candidates without requesting any more marketplace pages.
            import hunter_pro_export
            mp_feed = hunter_feed.snapshot()
            hunter_pro_export.write_payload(
                target=root / "hunter_pro_export.json", feed=mp_feed)
            mp_limit = receiver_marktplaats_limit(endpoint, capabilities=capabilities)
            print("marktplaats: ontvangercapaciteit_per_batch=" + str(mp_limit),
                  ", doel_nieuwe_autos=50-100", flush=True)
            previously_sent = delivered_ids(checkpoint)
            if mp_limit == 100 and not partial:
                rechecks = hunter_feed.previously_seen_rechecks(previously_sent, status, now)
            print("marktplaats: historisch_ontvangen_ids=" +
                  str(len(previously_sent)), flush=True)
            broader_mp_feed = hunter_feed.build(
                now=now, limit=300,
                excluded_listing_ids={
                    key[len("marktplaats:"):] for key in previously_sent
                    if key.startswith("marktplaats:")
                })
            stats = safe_marktplaats_research_counts(broader_mp_feed)
            if stats is not None:
                print("marktplaats: onderzoeksfilter bronregels=" +
                      str(stats["source_records"]) +
                      ", afgekeurd_verlopen=" + str(stats["stale"]) +
                      ", technisch_risico=" + str(stats["technical_risk"]) +
                      ", handelaren=" + str(stats["dealer"]) +
                      ", buiten_regio=" + str(stats["outside_almere_area"]) +
                      ", ongeldig_of_uitgesloten=" + str(stats["invalid_or_excluded"]) +
                      ", voertuigwaarschuwingen=" + str(stats["vehicle_warnings"]) +
                      ", biedingen_onbekende_verkoper=" + str(stats["unverified_seller_bid"]) +
                      ", ongeldige_prijs=" + str(stats["price_ineligible"]) +
                      ", eerder_doorgestuurd=" +
                      str(stats["previously_delivered"]) +
                      ", dubbele_bronregels=" + str(stats["duplicate"]) +
                      ", uniek_na_filter=" + str(stats["unique_after_filter"]) +
                      ", na_filter=" + str(stats["selected"]) +
                      ", verkoper_onbekend=" +
                      str(stats["selected_unknown_seller"]) +
                      ", zoekkaarten=" +
                      str(stats["selected_search_cards"]),flush=True)
            if stats is not None:
                print("marktplaats: prijsverdeling vaste=" +
                      str(stats["selected_fixed_prices"]) +
                      ", bieden=" + str(stats["selected_bid_prices"]) +
                      ", onbevestigde_zoekkaarten=" +
                      str(stats["selected_search_cards"]),flush=True)
            if (stats is not None and
                    stats["selected_fixed_prices"] < 5 and
                    stats["selected_search_cards"] > stats["selected_fixed_prices"] * 4):
                print("marktplaats: waarschuwing=te_weinig_bevestigde_vaste_prijzen",
                      flush=True)
            if broader_mp_feed.get("archived"):
                # An empty healthy scan can fall back to previously saved
                # research. Retain that private archive for inspection, but
                # never deliver old unverified offers as NEW AET Pro leads.
                # This changes no marketplace requests or delivery history.
                broader_mp_feed = {**broader_mp_feed, "cars": [], "count": 0}
                print("marktplaats: alleen_historisch_onderzoek; geen_nieuwe_leads",
                      flush=True)
            if partial:
                start = hunter_sync._date(status.get("scan_started_at"))
                end = hunter_sync._date(status.get("checked_at"))
                fresh = [c for c in broader_mp_feed.get("cars", []) if
                         c.get("price_type") == "FIXED" and not c.get("not_rechecked_this_run")
                         and start and end and hunter_sync._date(c.get("checked_at"))
                         and start <= hunter_sync._date(c.get("checked_at")) <= end]
                broader_mp_feed = {**broader_mp_feed, "cars":fresh, "count":len(fresh)}
            previous_mp_signatures = known_delivery_keys(checkpoint)
        # Always write inside the PRIVATE temp state directory. Calling
        # write(now=now) would use the module's import-time default OUTPUT,
        # which can point into the public checkout on a GitHub runner.
        combined = hunter_pro_combined.write(
            path=root / "hunter_pro_combined.json", now=now,
            mp_feed=broader_mp_feed,
            known_mp_fingerprints=previous_mp_signatures,
            mp_limit=100 if platform == "marktplaats" else mp_limit,
            # Preserve Facebook's update semantics, but avoid starving new
            # cars when more than thirty eligible saved provider records exist.
            known_fb_ids=checkpoint["facebook"])
        persist()
        # Full research archive is not the same as newly discovered ads.
        # Compare against ONLY confirmed prior deliveries; failed syncs must
        # be retried instead of quietly losing potential opportunities.
        scoped, signatures, changes = plan(
            combined, platform, checkpoint,
            new_only=(platform == "marktplaats"))
        print(platform + ": bekeken_in_export=" + str(changes["observed"]) +
              ", nieuw=" + str(changes["new_to_delivery"]) +
              ", inhoudelijk_gewijzigd=" + str(changes["changed"]) +
              ", herhaald_overgeslagen=" + str(changes["repeated"]), flush=True)
        run_id, attempt = durable_scan_identity(env)
        # A currently deployed Worker may accept only 30 per request. Deliver
        # up to 100 ACTUALLY unseen Marktplaats ads in independent, bounded
        # batches (e.g. 30+30+30+10) without silently truncating.
        # Each batch gets a stable id and its own durable acknowledgement.
        # On partial failure already accepted cars remain remembered; the
        # unsent tail is retried on the next scan, never marked as delivered.
        import hashlib
        candidates = scoped["candidates"]
        per_batch = mp_limit if platform == "marktplaats" else 30
        chunks = [candidates[i:i + per_batch]
                  for i in range(0, len(candidates), per_batch)] or [[]]
        if platform == "marktplaats" and partial and not candidates:
            return "unhealthy"
        receipts = []
        total_sent = 0
        withdrawn = (delivery_withdrawals(status, previously_sent, candidates + rechecks, capabilities)
                     if platform == "marktplaats" and not partial else [])
        for index, chunk in enumerate(chunks):
            observations = rechecks if index == 0 else []
            # Fit secondary evidence into the same authenticated request.
            # Never let it displace new vehicles or exceed the receiver limit.
            if observations:
                projected = json.dumps([chunk, observations], ensure_ascii=False).encode("utf-8")
                if len(projected) > 1650000:
                    observations = []
            batch = dict(scoped)
            batch["candidates"] = chunk
            batch["count"] = len(chunk)
            batch["platform_counts"] = {
                "marktplaats": len(chunk) if platform == "marktplaats" else 0,
                "facebook": len(chunk) if platform == "facebook" else 0,
            }
            # Bind retirements into the idempotency key and revision. They
            # never become candidate rows, notifications or new discoveries.
            retiring = withdrawn if index == 0 else []
            identity = chunk + observations
            if retiring:
                digest = hashlib.sha256(b"aet-marktplaats-withdrawn-v1").hexdigest()
                identity = identity + [{"id": key, "content_hash": digest} for key in retiring]
            batch["revision"] = hashlib.sha256(json.dumps(
                sorted((car["id"], car["content_hash"]) for car in identity),
                separators=(",", ":")).encode("utf-8")).hexdigest()
            # Associate the scan ID with the actual candidate set, NOT its
            # ordinal slot. After partial success a tail batch may become
            # chunk zero on retry. Reusing the old chunk-zero ID could make
            # the receiver silently treat those unsent cars as duplicates.
            chunk_id = (stable_marktplaats_batch_run_id(run_id, identity)
                        if platform == "marktplaats" else run_id)
            package = hunter_sync.envelope(
                source, chunk_id, attempt, now=now,
                combined=batch, source_status=status)
            if observations:
                package["rechecks"] = observations
            if retiring:
                package["withdrawn_ids"] = retiring
            # Never log raw URLs, offers, credentials or Worker responses.
            answer = hunter_sync.send(package, endpoint, token)
            if answer.get("received") is not True:
                raise RuntimeError("AET Pro did not confirm receipt")
            acknowledge(root, platform,
                        {car["id"]: signatures[car["id"]] for car in chunk},
                        persist)
            if observations:
                count = answer.get("refreshed")
                refreshed = str(count) if type(count) is int and 0 <= count <= len(observations) else "onbekend"
                print("marktplaats: hercontroles_aangeboden=" + str(len(observations))
                      + ", hercontroles_verwerkt=" + refreshed, flush=True)
            if retiring:
                count = answer.get("withdrawn")
                retired = str(count) if type(count) is int and 0 <= count <= len(retiring) else "onbekend"
                print("marktplaats: afmeldingen_aangeboden=" + str(len(retiring))
                      + ", afmeldingen_verwerkt=" + retired, flush=True)
            receipts.append(answer)
            total_sent += len(chunk)
        if platform == "marktplaats":
            status["delivery_classes"] = delivery_report(
                candidates, status, receipts, summary_file=env.get("GITHUB_STEP_SUMMARY"))
            status["new_deliveries_acknowledged"] = total_sent
            scanner.write_json_state(status_path, status)
            persist()
        print(platform + ": synced; nieuwe_kandidaten=" + str(total_sent) +
              ", batches=" + str(len(chunks)), flush=True)
        return "synced"
    finally:
        os.chdir(cwd)
        (hunter_feed.ROOT, hunter_pro_combined.OUTPUT,
         hunter_sync.ROOT, facebook_hunter.ROOT) = previous_paths
