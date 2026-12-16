"""Push finished Hunter research snapshots to AET PRO with traceable scan history.

Uses ONLY saved source snapshots, not new Marktplaats or Facebook HTTP calls.
Credentials stay in GitHub Actions secrets. Dry-run exercises the same envelope.
"""
import argparse
import json
import os
import sys
import time
from datetime import datetime, timezone, timedelta
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import Request, build_opener, HTTPRedirectHandler
from urllib.error import HTTPError, URLError

from hunter_pro_combined import build as build_combined

ROOT = Path(os.environ.get("AET_HUNTER_STATE_DIR", Path(__file__).resolve().parent))
CONFIG = {
    "marktplaats": ("marktplaats_status.json", "marktplaats"),
    "facebook-apify": ("apify_status.json", "facebook"),
    "facebook-socialfetch": ("socialfetch_status.json", "facebook"),
}


def _date(value):
    try:
        result = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return result.astimezone(timezone.utc) if result.tzinfo else None
    except (TypeError, ValueError, OverflowError):
        return None


def usable_partial_scan(status):
    """Only isolated transient failures. No sync during provider restrictions."""
    if (not isinstance(status, dict) or status.get("scan_health") != "partial_errors"
            or status.get("blocked_this_run") is not False
            or status.get("global_backoff_active") is not False):
        return False
    counts = [status.get(k) for k in ("search_pages_requested", "detail_pages_attempted",
              "search_errors", "detail_errors", "requests_attempted_total", "candidate_count")]
    if not all(type(n) is int and 0 <= n <= 145 for n in counts):
        return False
    pages, details, se, de, total, found = counts
    return (pages + details == total and se < pages and de < details and
            0 < found <= details - de and 0 < (se + de) * 10 <= total)


def envelope(source, run_id, attempt, now=None, combined=None, source_status=None):
    if source not in CONFIG:
        raise ValueError("Unknown Hunter provider")
    if not str(run_id).isdigit() or not str(attempt).isdigit():
        raise ValueError("GitHub scan run ID or attempt not set")
    now = now or datetime.now(timezone.utc)
    filename, platform = CONFIG[source]
    status = source_status
    if status is None:
        status = json.loads((ROOT / filename).read_text(encoding="utf-8"))
    if not isinstance(status, dict):
        raise ValueError("Scan status is invalid")
    valid = status.get("scan_health") == "ok" if source == "marktplaats" else status.get("status") == "ok"
    if source == "marktplaats" and usable_partial_scan(status):
        start = _date(status.get("scan_started_at"))
        end = _date(status.get("checked_at"))
        rows = combined.get("candidates") if isinstance(combined, dict) else None
        valid = (start is not None and end is not None and start <= end and
                 isinstance(rows, list) and bool(rows) and all(
                    isinstance(r,dict) and r.get("source") == "marktplaats" and
                    r.get("availability") == "not_confirmed" and
                    r.get("price_type") == "advertised_fixed" and
                    _date(r.get("checked_at")) and start <= _date(r["checked_at"]) <= end
                    for r in rows))
    if not valid:
        raise ValueError("Only completed healthy provider scans may synchronize")
    scanned = _date(status.get("checked_at"))
    if scanned is None or scanned > now + timedelta(minutes=15) or now - scanned > timedelta(hours=4):
        raise ValueError("Scan date is missing, future, or outdated")
    combined = combined if combined is not None else build_combined(now=now)
    if combined.get("schema") != "aet-pro.hunter.v2" or not isinstance(combined.get("candidates"), list):
        raise ValueError("Invalid combined Hunter export")
    cars = [x["id"] for x in combined["candidates"] if x.get("source") == platform]
    if len(cars) > (100 if platform == "marktplaats" else 30):
        raise ValueError("Too many source candidates")
    if len(cars) != len(set(cars)):
        raise ValueError("Duplicate source IDs")
    # An observation is the *set displayed after a completed scan*, not a claim
    # that every car was discovered for the first time at this timestamp.
    scan = {
        "id": source + ":" + str(run_id) + ":" + str(attempt),
        "source": source,
        "platform": platform,
        "scanned_at": scanned.isoformat(),
        "synchronized_at": now.astimezone(timezone.utc).isoformat(),
        "candidate_ids": cars,
    }
    return {"schema": "aet-pro.hunter.sync.v1", "scan": scan, "batch": combined}


class NoRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def send(payload, endpoint, token):
    url = urlsplit(endpoint)
    if (url.scheme != "https" or url.hostname != "aet-cars-pro.eltakech100.workers.dev"
            or url.path != "/api/integrations/hunter/sync" or url.port not in (None, 443)
            or url.username or url.password or url.fragment or url.query):
        raise ValueError("Configure AET_PRO_SYNC_URL to the HTTPS Cloudflare sync endpoint")
    if not token or len(token) < 24:
        raise ValueError("AET_HUNTER_SYNC_TOKEN secret must be at least 24 characters")
    body = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
    if len(body) > 1800000:
        raise ValueError("Hunter sync payload is too large")
    meta = payload.get("scan") if isinstance(payload, dict) else None
    marktplaats = (isinstance(meta, dict) and meta.get("source") == "marktplaats"
                   and meta.get("platform") == "marktplaats")
    for attempt in range(3):
        wait = 2 * (attempt + 1)
        request = Request(endpoint, data=body, method="POST",
                          headers={"Content-Type": "application/json",
                                   "X-Hunter-Token": token,
                                   "User-Agent": "AET-Hunter-Modal/1"})
        try:
            with build_opener(NoRedirects()).open(request, timeout=20) as response:
                if response.status != 200:
                    raise ValueError("Unexpected sync HTTP " + str(response.status))
                # A public GitHub job must never stream an unbounded response
                # from AET Pro or mistake malformed JSON for confirmation.
                raw = response.read(64_001)
                if len(raw) > 64_000:
                    raise ValueError("AET Pro sync receipt exceeds safety limit")
                try:
                    answer = json.loads(raw.decode("utf-8"))
                except (UnicodeError, ValueError):
                    raise ValueError("AET Pro sync receipt is not valid JSON") from None
                if not isinstance(answer, dict) or answer.get("received") is not True:
                    raise ValueError("AET PRO did not confirm synchronization")
                # Current Marktplaats packets must be acknowledged explicitly,
                # including empty checks, rechecks and status-only updates.
                # Preserve compatibility for older unspecified small packets.
                scan = payload.get("scan") if isinstance(payload, dict) else None
                identifiers = scan.get("candidate_ids") if isinstance(scan, dict) else None
                expected = len(identifiers) if isinstance(identifiers, list) else 0
                acknowledged = answer.get("accepted_candidate_count")
                if acknowledged is not None and (type(acknowledged) is not int
                        or acknowledged != expected):
                    raise ValueError("AET Pro acknowledged a different candidate count")
                receipt_id = answer.get("scan_id")
                if receipt_id is not None and (not isinstance(scan, dict)
                        or receipt_id != scan.get("id")):
                    raise ValueError("AET Pro acknowledged a different scan")
                if (marktplaats or expected > 30) and (type(acknowledged) is not int
                        or not isinstance(receipt_id, str)
                        or receipt_id != scan.get("id")):
                    raise ValueError("AET Pro must confirm the complete scan explicitly")
                if marktplaats:
                    if "observed" in answer and (type(answer["observed"]) is not int
                                                 or answer["observed"] != expected):
                        raise ValueError("AET Pro did not observe the complete scan")
                    counts = ("added", "updated", "unchanged")
                    if any(k in answer for k in counts) and not (
                            all(type(answer.get(k)) is int and 0 <= answer[k] <= expected for k in counts)
                            and sum(answer[k] for k in counts) == expected):
                        raise ValueError("Inconsistent AET Pro import totals")
                return answer
        except HTTPError as error:
            retryable = error.code in (429, 502, 503, 504) or (marktplaats and error.code == 500)
            # Retrying the identical request is safe only with the same scan ID.
            # A long or absolute Retry-After belongs to a later scheduled window.
            if marktplaats and retryable and error.headers:
                after = error.headers.get("Retry-After")
                if after is not None:
                    after = after.strip()
                    if not after.isascii() or not after.isdigit() or len(after) > 2 or int(after) > 30:
                        raise ValueError("AET PRO requested a later sync attempt") from None
                    wait = max(wait, int(after))
            if not retryable or attempt == 2:
                raise ValueError("AET PRO refused sync (HTTP " + str(error.code) + ")") from error
        except (URLError, TimeoutError):
            if attempt == 2:
                raise
        time.sleep(wait)
    raise RuntimeError("Sync failed")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("source", choices=CONFIG)
    parser.add_argument("--send", action="store_true")
    args = parser.parse_args()
    payload = envelope(args.source, os.environ.get("GITHUB_RUN_ID", "1"),
                       os.environ.get("GITHUB_RUN_ATTEMPT", "1"))
    details = payload["scan"]
    print("Prepared completed scan", details["id"], details["scanned_at"],
          "candidate associations", len(details["candidate_ids"]))
    if not args.send:
        return 0
    endpoint = os.environ.get("AET_PRO_SYNC_URL", "")
    token = os.environ.get("AET_HUNTER_SYNC_TOKEN", "")
    if not endpoint or not token:
        # Previous behavior silently marked the scan successful without
        # delivering any results to AET Pro. Fail safely and visibly instead.
        raise RuntimeError("AET Pro sync missing required Actions secrets: "
                           "AET_PRO_SYNC_URL and/or AET_HUNTER_SYNC_TOKEN")
    outcome = send(payload, endpoint, token)
    # Never echo a potentially unexpected private Worker response into
    # public GitHub Actions logs. The receipt itself is sufficient.
    print("AET PRO confirmed receipt")
    return 0


if __name__ == "__main__":
    sys.exit(main())
