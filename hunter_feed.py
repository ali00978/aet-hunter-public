"""App-ready Hunter snapshot from the already saved Marktplaats scans.

No web traffic, no background scraper, no unauthenticated data publication.
"""
import json
import os
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from marktplaats_potential import select_potential_candidates
from marktplaats_data import within_almere_radius, place_label


def named_local(row):
    return within_almere_radius(row) and not row.get("location_excluded") and bool(place_label(row.get("location")))


ROOT = Path(os.environ.get("AET_HUNTER_STATE_DIR", Path(__file__).resolve().parent))
RESEARCH = 'marktplaats_proefresultaten.json'
SEARCH = 'marktplaats_handmatig_controleren.json'
STATUS = 'marktplaats_status.json'
SNAPSHOT = 'hunter_feed.json'

def _json(name):
    try:
        return json.loads((ROOT / name).read_text(encoding='utf-8'))
    except (ValueError, OSError, TypeError):
        return None

def _time(value):
    try:
        stamp = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
        return stamp if stamp.tzinfo is not None else None
    except (TypeError, ValueError, OverflowError):
        return None

def build(now=None, max_price=3000, limit=30, excluded_listing_ids=None):
    now = now or datetime.now(timezone.utc)
    one, two, state = _json(RESEARCH), _json(SEARCH), _json(STATUS)
    research = one if isinstance(one, list) else []
    search = two if isinstance(two, list) else []
    state = state if isinstance(state, dict) else {}
    sources = {}
    for name, data in ((RESEARCH, one), (SEARCH, two)):
        sources[name] = {'exists': (ROOT / name).exists(),
                         'count': len(data) if isinstance(data, list) else 0,
                         'valid': isinstance(data, list)}
    # Apply before ranking, including previously cached and historical rows.
    research = [r for r in research if named_local(r)]
    search = [r for r in search if named_local(r)]
    diagnostics = {}
    current = select_potential_candidates(research, search, max_price=max_price,
                                          limit=limit, now=now,
                                          excluded_listing_ids=excluded_listing_ids,
                                          diagnostics=diagnostics)
    archived = False
    checked = _time(state.get('checked_at'))
    if not current:
        # Last-known history remains inspectable, clearly labelled OLD.
        stamps = [checked]
        stamps.extend(_time(r.get('checked_at') or r.get('discovered_at'))
                      for r in research + search if isinstance(r, dict))
        latest = max((s for s in stamps if s is not None), default=None)
        if latest is not None:
            current = select_potential_candidates(
                research, search, max_price=max_price, limit=limit,
                now=latest + timedelta(minutes=1),
                excluded_listing_ids=excluded_listing_ids,
                diagnostics=diagnostics)
            archived = bool(current)
    # No values are recomputed: the scanner's margins and strict shortlist
    # remain separate; the UI must not treat this broad list as purchase advice.
    allowed = ('url','title','description','source','price','asking_price_eur',
               'image_url','image_urls',
               'minimum_bid_eur','price_type','seller_type','seller_name',
               'location','year','year_detected','mileage','mileage_km',
               'checked_at','discovered_at','apk_status','risk_category',
               'repair_review_required','description_source',
               'market_comparison','comparison_sample_size',
               'indicative_resale_eur','estimated_costs_allowance_eur',
               'potential_rank','potential_category','potential_category_label',
               'potential_display_price','potential_notes',
               'potential_seller_review_required','potential_trade_tier',
               'potential_checked_at','deal_class','financial_tier','trade_estimate','price_history',
               'not_rechecked_this_run','driving_minutes_from_almere','distance_almere_m',
               'search_card_mileage_hint_km','seller_platform_type','seller_advertiser_type',
               'seller_extended_advertiser_type')
    return {'version':1,'generated_at':now.isoformat(),
            'scan_checked_at':state.get('checked_at'),
            'scan_health':state.get('scan_health','onbekend'),
            'source_info':sources,'archived':archived,
            'research_diagnostics': diagnostics,
            'count':len(current),
            'cars':[{k:r[k] for k in allowed if k in r} for r in current]}

def snapshot():
    result = build()
    target = ROOT / SNAPSHOT
    tmp = None
    try:
        with tempfile.NamedTemporaryFile('w',dir=ROOT,delete=False,
                                         prefix='hunter_',suffix='.tmp',
                                         encoding='utf-8') as handle:
            tmp = Path(handle.name)
            json.dump(result,handle,ensure_ascii=False,indent=2,allow_nan=False)
        os.replace(tmp,target)
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)
    return result

def read(now=None,max_price=3000):
    now = now or datetime.now(timezone.utc)
    state = _json(STATUS)
    saved = _json(SNAPSHOT) if max_price == 3000 else None
    if isinstance(saved,dict) and saved.get('version')==1 and isinstance(saved.get('cars'),list):
        generated = _time(saved.get('generated_at'))
        scan_at = state.get('checked_at') if isinstance(state,dict) else None
        if (generated is not None and timedelta(0) <= now-generated <= timedelta(minutes=15)
                and all(named_local(c) for c in saved['cars'])
                and saved.get('scan_checked_at') == scan_at):
            return saved
    return build(now=now,max_price=max_price)

if __name__ == '__main__':
    info=snapshot()
    print(f"App Hunter feed: {info['count']} / 30 cars; archived={info['archived']}; scan={info['scan_checked_at']}")

def previously_seen_rechecks(known, status, now):
    """Update confirmed detail observations without generating new-car alerts."""
    from hunter_pro_export import candidate, canonical
    start, end = _time(status.get("scan_started_at")), _time(status.get("checked_at"))
    if (not known or not start or not end or start > end
            or end-start > timedelta(minutes=30) or status.get("scan_health") != "ok"):
        return []
    research = _json(RESEARCH)
    if not isinstance(research, list):
        return []
    eligible = []
    for row in research:
        if (not named_local(row) or row.get("price_type") != "FIXED"
                or row.get("not_rechecked_this_run") or row.get("source") != "marktplaats"):
            continue
        checked = _time(row.get("checked_at"))
        key = canonical(row.get("url"))
        if checked and start <= checked <= end and key and "marktplaats:"+key[0] in known:
            eligible.append(row)
    if not eligible:
        return []
    ranked = select_potential_candidates(eligible, [], limit=100, now=now)
    updates = []
    for row in ranked:
        car = candidate(row)
        if car and car["price_type"] == "advertised_fixed":
            updates.append(car)
    # Price drops and newly supported estimates take precedence. No personal
    # description or seller name is part of the normalized export.
    def priority(car):
        history = car["price_history"]
        previous = history[-1]["price_eur"] if history else car["asking_price_eur"]
        return (min(0,car["asking_price_eur"] - previous), not history, not car.get("trade_estimate"))
    return sorted(updates, key=priority)[:8]
