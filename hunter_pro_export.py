"""Private-repository, offline AET PRO import format; never sends credentials or HTTP."""
import hashlib
import json
import math
import os
import re
import tempfile
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit
from marktplaats_data import parse_mileage, photo_urls, seller_evidence, within_almere_radius, place_label

FORMAT="aet-pro.hunter.v1"
DEST=Path(os.environ.get("AET_HUNTER_STATE_DIR", Path(__file__).resolve().parent))/"hunter_pro_export.json"
ID=re.compile(r"/v/auto-s/[^/]+/([ma]\d+)(?:-[^/]*)?")
def amount(value):
    return isinstance(value,(int,float)) and not isinstance(value,bool) and 0<value<=1_000_000 and math.isfinite(value)
def date(value):
    try:
        moment=datetime.fromisoformat(value.replace("Z","+00:00"))
        return moment.isoformat() if moment.tzinfo else None
    except (ValueError,AttributeError,OverflowError):return None
def canonical(url):
    if not isinstance(url,str):return None
    try:
        parsed=urlsplit(url)
        if parsed.scheme!="https" or parsed.hostname not in ("www.marktplaats.nl","marktplaats.nl") or parsed.username or parsed.password or parsed.port not in (None,443):return None
    except ValueError:return None
    path=parsed.path.rstrip("/")
    found=ID.fullmatch(path)
    return (found.group(1),"https://www.marktplaats.nl"+path) if found else None
# Conservative guard until road-network travel times from Almere are verified.
# These cities are clearly beyond the requested 90-minute driving catchment.
# This is NOT a complete driving-time filter.
DEFINITELY_TOO_FAR = frozenset({
    "groningen", "maastricht", "heerlen", "kerkrade", "sittard",
    "emmen", "winschoten", "ter apel",
    "middelburg", "vlissingen", "terneuzen",
})
def clearly_outside_almere_area(location):
    if not isinstance(location, str):
        return False
    # Listings often append province abbreviations: "Groningen (GR)".
    # Strip only the bounded parenthetical suffix; do not infer a route
    # distance or accidentally reject nearby places sharing a substring.
    city = location.strip().casefold().split(",")[0].strip()
    city = re.sub(r"\s*\([^()]{1,24}\)\s*$", "", city).strip()
    return city in DEFINITELY_TOO_FAR

def reference_observations(comparison, links, year, km, checked):
    """Export only numeric facts for the actual linked, accepted references."""
    records = comparison.get("comparable_observations")
    if not links or not isinstance(records, list) or not year or not km:
        return []
    anchor = datetime.fromisoformat(checked)
    observations = {}
    seen = set()
    for row in records[:12]:
        if not isinstance(row, dict):
            continue
        key = row.get("listing_id")
        if not isinstance(key, str) or key not in links:
            continue
        if key in seen:
            observations.pop(key, None)
            continue
        seen.add(key)
        price, y, mileage = row.get("price_eur"), row.get("year"), row.get("mileage_km")
        stamp = date(row.get("checked_at"))
        if (not amount(price) or not 350 <= price <= 12000 or round(price, 2) != price
                or type(y) is not int or not 1950 <= y <= 2030 or abs(y-year) > 2
                or type(mileage) is not int or not 0 < mileage <= 1000000 or abs(mileage-km) > 50000
                or not stamp):
            continue
        # A reference may be checked after its target within this same run.
        age = (anchor - datetime.fromisoformat(stamp)).total_seconds()
        if -1200 <= age <= 21*86400:
            observations[key] = {"listing_id": key, "price_eur": price,
                                 "year": y, "mileage_km": mileage, "checked_at": stamp}
    return [observations[key] for key in links if key in observations]


def candidate(row,archive=False):
    if not within_almere_radius(row) or row.get("reserved") or row.get("unavailable") or row.get("severe_technical_risk"):return None
    city = place_label(row.get("location"))
    if not city or row.get("location_excluded"):return None
    minutes = row.get("driving_minutes_from_almere")
    if clearly_outside_almere_area(row.get("location")) or (amount(minutes) and minutes > 90):return None
    locator=canonical(row.get("url"))
    if not locator or locator[1].split("/")[5] in ("volvo","alfa-romeo","alfa"):return None
    # Never accept a falsely low primary odometer when another observed
    # field is >330k or materially contradictory. The old get(default)
    # also lost the valid 'mileage' fallback when 'mileage_km' existed as None.
    measurements = [
        parse_mileage(row.get(field))
        for field in ("mileage_km", "mileage", "search_card_mileage_hint_km")
    ]
    readings = [value for value in measurements if value is not None]
    if readings and (max(readings)>330000 or
                     max(readings)-min(readings)>max(1000,round(max(readings)*0.01))):
        return None
    # Search hints can veto over-limit/conflicting readings. Only the
    # detailed listing may supply an odometer for the car in AET Pro.
    detailed = [value for value in measurements[:2] if value is not None]
    km = max(detailed) if detailed else None
    # Recompute seller evidence at the final export boundary. A stale
    # 'particulier' field must never override a business platform flag or
    # a clearly recognizable dealer name.
    seller = seller_evidence(row)["seller_type"]
    if seller not in ("particulier", "onbekend"):return None
    kind=row.get("price_type")
    search=row.get("source")=="marktplaats_search_card" or row.get("potential_category")=="zoekkaart"
    # Only confirmed fixed prices or genuine bidding listings may reach AET Pro.
    # ON_REQUEST, SEE_DESCRIPTION and missing types cannot be labelled Bieden.
    if kind not in ("FIXED", "MIN_BID", "FAST_BID"):return None
    if search:return None  # Search-card hints are not verified seller prices.
    price=row.get("price")
    if kind=="FIXED" and not search and (not amount(price) or not 350<=price<=3000):return None
    if search and (not amount(price) or price>3000):return None
    floor=row.get("minimum_bid_eur")
    if kind in ("MIN_BID", "FAST_BID") and (not amount(floor) or not 350<=floor<=3000):return None
    fixed=round(float(price),2) if kind=="FIXED" and not search and amount(price) else None
    checked=date(row.get("checked_at") or row.get("discovered_at"))
    if not checked:return None
    compar=row.get("market_comparison")
    compar=compar if isinstance(compar,dict) else {}
    sample=compar.get("sample_size")
    median=compar.get("median_asking_price_eur")
    credible=(compar.get("status")=="indicatieve_vraagprijzen" and isinstance(sample,int) and not isinstance(sample,bool) and sample>=3 and amount(median) and not compar.get("high_price_dispersion"))
    resale=row.get("indicative_resale_eur")
    issues=row.get("potential_notes")
    issues=issues if isinstance(issues,list) else []
    def valid_year(raw):
        if isinstance(raw, str) and re.fullmatch(r"\d{4}", raw.strip()):
            raw = int(raw.strip())
        return raw if type(raw) is int and 1950 <= raw <= 2030 else None
    year_original = valid_year(row.get("year"))
    year_detected = valid_year(row.get("year_detected"))
    if (year_original is not None and year_detected is not None
            and year_original != year_detected):
        return None
    year = year_original if year_original is not None else year_detected
    # Search-card and detail pipelines can contain both an image list and
    # a separate cover. Preserve either safe image, even if the list contains
    # stale/invalid URLs. photo_urls() validates origin and removes duplicates.
    images=row.get("image_urls")
    if isinstance(images, (list,tuple)):
        photo_sources=list(images[:30])
    elif images is not None:
        photo_sources=[images]
    else:
        photo_sources=[]
    if row.get("image_url") is not None:
        photo_sources.append(row["image_url"])
    id_,url=locator
    result={
        "id":"marktplaats:"+id_,"source":"marktplaats","listing_id":id_,"url":url,
        "title":str(row.get("title") or "Auto")[:220],"year":year,"mileage_km":km,
        "seller_classification":seller,"location_label":city,
        "category":str(row.get("potential_category") or "onderzoek")[:70],
        "rank":row.get("potential_rank") if isinstance(row.get("potential_rank"),int) else None,
        "price_type":"search_card_unverified" if search else "advertised_fixed" if fixed is not None else "minimum_bid",
        "asking_price_eur":fixed,
        "minimum_bid_eur":round(float(floor),2) if kind in ("MIN_BID", "FAST_BID") and amount(floor) else None,
        "search_card_hint_eur":round(float(price),2) if search and amount(price) and price<=3000 else None,
        "median_comparable_asking_price_eur":round(float(median),2) if credible else None,
        "indicative_resale_eur":round(float(resale),2) if credible and amount(resale) else None,
        "comparable_count":sample if credible else 0,
        "confirmed_profit_eur":None,"needs_inspection":True,
        "issues":[s[:300] for s in issues if isinstance(s,str) and s.strip()][:12],
        "photo_urls":photo_urls(photo_sources)[:5],
        "checked_at":checked,"availability":"historical_unverified" if archive else "not_confirmed",
    }
    result["distance_almere_m"] = row["distance_almere_m"]
    result["deal_class"] = "onderzoek"
    result["financial_tier"] = "onderzoek"
    result["driving_minutes_from_almere"] = minutes if amount(minutes) and minutes <= 90 else None
    history = row.get("price_history")
    result["price_history"] = [
        {"price_eur": h["price_eur"], "checked_at": date(h.get("checked_at"))}
        for h in (history[-12:] if isinstance(history, list) else [])
        if isinstance(h, dict) and amount(h.get("price_eur")) and h["price_eur"] <= 12000
        and date(h.get("checked_at")) and datetime.fromisoformat(date(h["checked_at"])) < datetime.fromisoformat(checked)
    ]
    refs = compar.get("comparable_urls")
    links = {}
    early = (fixed is not None and type(sample) is int and sample in (1, 2)
             and compar.get('status') == 'onvoldoende_vergelijkingen'
             and not compar.get('high_price_dispersion') and not compar.get('ambiguous_variant_field'))
    if (credible or early) and isinstance(refs, list):
        for ref in refs[:12]:
            target = canonical(ref)
            if (target and target[0] != id_ and target[1].split("/")[5] == url.split("/")[5]
                    and len(links) < min(6, sample)):
                links[target[0]] = target[1]
    result["comparable_urls"] = list(links.values())
    observations = reference_observations(compar, links, year, km, checked)
    if early:
        # Count only measurements that survived the URL, vehicle, age and
        # price checks. An incomplete sample cannot carry a valuation.
        result["comparable_urls"] = [links[r["listing_id"]] for r in observations]
        result["comparable_count"] = len(observations)
    if observations:
        result["comparable_observations"] = observations
    evidence = row.get("trade_estimate")
    if (fixed and credible and isinstance(evidence, dict) and not archive
            and not row.get("not_rechecked_this_run")
            and all(amount(evidence.get(k)) for k in ("resale_eur","costs_eur","target_eur"))
            and evidence["target_eur"] >= 500 and evidence["resale_eur"] <= round(median * .85)):
        sale, costs, goal = (evidence[k] for k in ("resale_eur","costs_eur","target_eur"))
        net = round(sale - costs - fixed, 2)
        result["trade_estimate"] = {"resale_eur":sale, "costs_eur":costs,
            "target_eur":goal, "net_eur":net, "max_buy_eur":min(3000,max(0,sale-costs-goal))}
        from marktplaats_market import RESERVE_KEYS
        parts = evidence.get("cost_breakdown_eur")
        if (isinstance(parts,dict) and parts and parts.keys() <= RESERVE_KEYS
                and all(type(n) is int and 0 < n <= 12000 for n in parts.values())
                and sum(parts.values()) == costs):
            result["trade_estimate"]["cost_breakdown_eur"] = dict(parts)
        tier = row.get("financial_tier", row.get("deal_class"))
        # Match the receiver: a count alone cannot substantiate a purchase.
        if (net >= goal and seller == "particulier" and km and year
                and len(links) >= 3 and row.get("potential_category") == "vaste_prijs"
                and tier in ("mogelijk","uitstekend")):
            result["financial_tier"] = ("uitstekend" if tier == "uitstekend" and len(links) >= 5
                and compar.get("confidence") == "goed_onderbouwde_vraagprijzen" else "mogelijk")
            if (result["driving_minutes_from_almere"] is not None
                    and row.get("deal_class") in ("uitstekend","mogelijk")):
                result["deal_class"] = (result["financial_tier"] if row["deal_class"] == "uitstekend"
                                        else "mogelijk")
    # A seller may change the Marktplaats URL slug without changing the car.
    # Keep the latest clickable URL but don't create a false update event.
    stable={k:v for k,v in result.items() if k not in ("rank","url")}
    result["content_hash"]=hashlib.sha256(json.dumps(stable,sort_keys=True,ensure_ascii=False,separators=(",",":"),allow_nan=False).encode()).hexdigest()
    return result


def measured_loss(row, item):
    estimate = item.get("trade_estimate")
    if estimate:
        return estimate["net_eur"] <= 0
    evidence = row.get("trade_estimate")
    median = item.get("median_comparable_asking_price_eur")
    if (not row.get("not_rechecked_this_run") or not amount(median)
            or not isinstance(evidence, dict)):
        return False
    sale, costs = evidence.get("resale_eur"), evidence.get("costs_eur")
    return (amount(sale) and amount(costs) and sale <= round(median * .85)
            and round(sale - costs - item["asking_price_eur"], 2) <= 0)


def build_payload(feed, known_fingerprints=None, limit=30):
    """Choose up to 100 unique vehicles from at most 300 locally saved cars.
    Legacy standalone v1 exports stay capped at 30. No provider calls."""
    if not isinstance(feed,dict) or feed.get("version")!=1 or not isinstance(feed.get("cars"),list):
        raise ValueError("Onbekende of ongeldige Hunter-feed")
    if known_fingerprints is not None and not isinstance(known_fingerprints,dict):
        raise ValueError("Ongeldige privégeschiedenis voor selectie")
    if type(limit) is not int or not 1<=limit<=100:
        raise ValueError("Maximaal 100 onderzoeksadvertenties per bron")
    # Prioritize actual asking prices; bids must never crowd out priced cars.
    # At most 2 bid-only cars, always <=5% of the actual exported selection.
    # Never pad a thin fixed-price batch with bidding ads.
    fixed_entries=[];bid_entries=[];seen=set()
    for row in feed["cars"][:300]:
        item=candidate(row,bool(feed.get("archived")))
        if item is None or item["id"] in seen:
            continue
        seen.add(item["id"])
        if known_fingerprints is not None and item["id"] in known_fingerprints:
            continue  # Strict new-only delivery; never resend old IDs.
        # Keep uncertain sellers available to local research only. In the
        # new-only delivery path the checkpoint may legitimately be empty.
        if known_fingerprints is not None and item["seller_classification"] != "particulier":
            continue
        if item["price_type"]=="advertised_fixed":
            # A retained row intentionally loses its publishable estimate.
            # Do not let a known loss reappear as an unpriced lead next run.
            # Recompute from the inputs, never trust cached net_eur.
            if not feed.get("archived") and measured_loss(row, item):
                continue
            fixed_entries.append(item)
        elif item["price_type"]=="minimum_bid":
            bid_entries.append(item)
    # Stable within tiers: retain scanner ordering. Never let an unpriced
    # research card or a below-target estimate displace a supported margin.
    def buying_order(item):
        estimate = item.get("trade_estimate") or {}
        supported = item.get("financial_tier") in ("uitstekend", "mogelijk")
        return (not supported, item["deal_class"] == "onderzoek",
                -estimate.get("net_eur", 0) if supported else 0)
    fixed_entries.sort(key=buying_order)
    max_bids=min(2,limit//25,len(fixed_entries)//19)
    entries=(fixed_entries[:limit]+bid_entries[:min(max_bids,max(0,limit-len(fixed_entries)))])[:limit]
    revision=hashlib.sha256(json.dumps(sorted((x["id"],x["content_hash"]) for x in entries),separators=(",",":")).encode()).hexdigest()
    return {"schema":FORMAT,"source":"aet-cars-ai-hunter","integration_mode":"offline_export_no_upload",
            "scan_checked_at":date(feed.get("scan_checked_at")),
            "generated_at":date(feed.get("generated_at")),
            "archived":bool(feed.get("archived")),"count":len(entries),
            "revision":revision,"candidates":entries}
def write_payload(target=DEST,feed=None):
    if feed is None:
        from hunter_feed import build
        feed=build()
    content=build_payload(feed)
    path=Path(target);path.parent.mkdir(parents=True,exist_ok=True)
    temporary=None
    try:
        with tempfile.NamedTemporaryFile("w",dir=path.parent,delete=False,prefix="pro-hunter-",suffix=".tmp",encoding="utf-8") as f:
            temporary=Path(f.name);json.dump(content,f,ensure_ascii=False,indent=2,allow_nan=False)
        os.replace(temporary,path)
    finally:
        if temporary is not None:temporary.unlink(missing_ok=True)
    return content
if __name__=="__main__":
    p=write_payload()
    print("AET PRO ready",p["count"],"candidates",p["schema"])
