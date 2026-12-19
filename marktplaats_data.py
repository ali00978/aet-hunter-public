"""Public Marktplaats page facts: no private endpoints or executable scripts."""
import json
import re
import math
from datetime import datetime, timezone
from urllib.parse import urlsplit, urljoin

BUSINESS_NAME = re.compile(r"(?i)(?:handels?onderneming|handelsbedrijf|trading|\bgarage\b|\.\s*(?:com|nl|be)\b|autobedrijf|autohandel|automotive|autoservice|garagebedrijf|occasion|\bcar[\s-]*(?:store|service|trading|sales|center|centre|shop|dealer)\b|(?:^|\W)auto(?:['’]?s)?(?:\W|$)|cars(?:\W|$)|carcenter|carcentre|(?:^|\W)b\.?v\.?(?:\W|$))")


# Almere Stad centre (GeoNames; WGS84). Keep only the distance, never
# the published coordinates. An MP searcher's distanceMeters can be -1000
# or relative to a different postcode and must not be used.
ALMERE_CENTER = (52.37025, 5.21413)
ALMERE_RADIUS_M = 60_000


def within_almere_radius(row):
    distance = row.get('distance_almere_m') if isinstance(row, dict) else None
    return type(distance) is int and 0 <= distance <= ALMERE_RADIUS_M


def unsuitable_location(loc):
    return isinstance(loc, dict) and (
        any(loc.get(k) is not False and loc.get(k) is not None for k in
            ('abroad', 'isAbroad', 'onCountryLevel', 'isOnCountryLevel', 'isBuyerLocation'))
        or loc.get('countryAbbreviation') not in (None, '', 'NL', 'nl')
        or loc.get('countryName') not in (None, '', 'Nederland', 'Netherlands'))


def distance_almere_m(loc):
    """WGS84 inverse distance in metres, rounded up before the 60 km check.

    Vincenty's inverse on the local ellipsoid. Restrict to NL bounds, reject
    partial coordinates, country-level positions, booleans and non-convergence.
    """
    if not isinstance(loc, dict) or unsuitable_location(loc):
        return None
    lat, lon = loc.get('latitude'), loc.get('longitude')
    if not (type(lat) in (float, int) and type(lon) in (float, int)
            and 50 <= lat <= 54 and 3 <= lon <= 8):
        return None
    a, f = 6378137.0, 1 / 298.257223563
    b = a * (1-f)
    u, v = (math.atan((1-f)*math.tan(math.radians(p))) for p in (ALMERE_CENTER[0],lat))
    su, cu, sv, cv = math.sin(u), math.cos(u), math.sin(v), math.cos(v)
    length = x = math.radians(lon-ALMERE_CENTER[1])
    for _ in range(12):
        sx, cx = math.sin(x), math.cos(x)
        s, c = math.hypot(cv*sx, cu*sv-su*cv*cx), su*sv+cu*cv*cx
        if not s:
            return 0
        sigma = math.atan2(s,c)
        alpha = cu*cv*sx/s
        k = 1-alpha*alpha
        mid = c-2*su*sv/k
        corr = f*k*(4+f*(4-3*k))/16
        updated = length+(1-corr)*f*alpha*(sigma+corr*s*(mid+corr*c*(2*mid*mid-1)))
        if abs(x-updated) < 1e-13:
            break
        x = updated
    else:
        return None
    t = k*(a*a-b*b)/(b*b)
    left = 1+t/16384*(4096+t*(-768+t*(320-175*t)))
    right = t/1024*(256+t*(-128+t*(74-47*t)))
    delta = right*s*(mid+right/4*(c*(2*mid*mid-1)-right/6*mid*(4*s*s-3)*(4*mid*mid-3)))
    return math.ceil(b*left*(sigma-delta))


def place_label(value):
    """A published locality, never a seller name, address, placeholder or postcode."""
    if isinstance(value, dict):
        for key in ('cityName', 'addressLocality', 'city'):
            name = place_label(value.get(key))
            if name:
                return name
        return None
    if not isinstance(value, str) or len(value) > 120:
        return None
    name = " ".join(value.split())
    name = re.sub(r"(?i)(?:,\s*(?:nederland|nl|netherlands)|\s*\((?:nh|zh|fl|ut|ge|gd|ov|nb|ze|fr|gr|dr|li|nl)\))+$", "", name).strip()
    if (len(name) < 2 or not any(c.isalpha() for c in name)
            or any(not c.isalpha() and c not in " .-'’()" for c in name)
            or name.casefold().strip(". ") in ("onbekend", "onbekende locatie", "locatie onbekend",
                "niet bekend", "niet opgegeven", "onbekende plaats", "op aanvraag", "n.v.t",
                "niet beschikbaar", "nederland", "nl", "netherlands", "buitenland", "unknown", "null")):
        return None
    return name


def place_key(value):
    return (place_label(value) or '').casefold().replace("’", "'")


def matched_almere_distance(detail, card):
    """Use only the fresh search record of this ID when the detail omits GPS."""
    if detail.get('location_excluded'):
        return None
    city, place = place_key(detail.get('location')), place_key(card.get('location'))
    if city and place and city != place:
        return None
    if detail.get('distance_almere_m') is not None:
        return detail['distance_almere_m']
    if city and city == place:
        return card.get('distance_almere_m')
    return None


def parse_mileage(value):
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        # Bound integers before any float conversion: corrupt persisted values
        # may contain thousands of digits and must not crash the scanner.
        return value if 0 <= value <= 1000000 else None
    if isinstance(value, float):
        return int(value) if math.isfinite(value) and 0 <= value <= 1000000 and value.is_integer() else None
    text = re.sub(r'(?i)\s*(?:kilometers?|km)\s*$', '', str(value).strip())
    if re.fullmatch(r'\d{1,3}(?:[.,]\d{1,2})?\s*[kK]', text):
        return parse_mileage(float(text[:-1].strip().replace(',', '.')) * 1000)
    if not re.fullmatch(r'\d{1,7}|\d{1,3}(?:[.,\s]\d{3})+', text):
        return None
    return parse_mileage(int(re.sub(r'\D', '', text)))


def vehicle_facts(item):
    stored_warnings = item.get('vehicle_data_conflicts')
    warnings = ([w for w in stored_warnings if isinstance(w, str) and w.strip()]
                if isinstance(stored_warnings, (list, tuple)) else
                [stored_warnings] if isinstance(stored_warnings, str) and stored_warnings.strip() else [])
    # A lower cached "mileage" value must not silently overrule another valid
    # odometer field. Allow minor display/rounding differences, but never
    # price or recommend a car against materially contradictory readings.
    first_km = parse_mileage(item.get('mileage'))
    second_km = parse_mileage(item.get('mileage_km'))
    if (first_km is not None and second_km is not None and
            abs(first_km - second_km) > max(1000, round(max(first_km, second_km) * 0.01))):
        warnings.append('Tegenstrijdige opgeslagen kilometerstanden; tellerstand controleren')
    raw = item.get('mileage') if item.get('mileage') is not None else item.get('mileage_km')
    km = parse_mileage(raw)
    if raw is not None and km is None:
        warnings.append('Ongeldige kilometerstand in advertentiegegevens')
    if raw is None:
        text = str(item.get('title') or '') + '\n' + str(item.get('description') or '')
        labeled = {parse_mileage(m.group(1)) for m in re.finditer(r'(?i)\b(?:kilometerstand|km[ -]?stand)\s*[:=]?\s*(\d{1,3}(?:[.,\s]\d{3})+|\d{4,7})', text)}
        labeled.discard(None)
        values = {parse_mileage(m.group(1)) for m in re.finditer(r'(?i)(?<![\d.,])(\d{1,3}(?:[.,\s]\d{3})+|\d{1,3}(?:[.,]\d{1,2})?k|\d{4,7})\s*(?:km|kilometers?)\b', text)}
        values.discard(None)
        if labeled:
            values = labeled
        if len(values) == 1:
            km = values.pop()
        elif len(values) > 1:
            warnings.append('Meerdere kilometerstanden in tekst; handmatig controleren')
    year = item.get('year')
    if year is None:
        years = set(re.findall(r'(?<!\d)(?:19\d{2}|20\d{2})(?!\d)', str(item.get('title') or '')))
        year = years.pop() if len(years) == 1 else None
    if isinstance(year, str) and year.isdigit():
        year = int(year)
    if isinstance(year, bool) or not isinstance(year, int) or not 1950 <= year <= datetime.now(timezone.utc).year + 1:
        if year is not None:
            warnings.append('Ongeldig bouwjaar')
        year = None
    if year is not None:
        # Only explicitly labelled conflicting model/build years count. Other
        # bare years in descriptions may be APK dates or maintenance history.
        text = str(item.get('title') or '') + '\n' + str(item.get('description') or '')
        labelled = {int(m.group(1)) for m in re.finditer(
            r'(?i)\b(?:bouwjaar|modeljaar)\s*[:=]?\s*((?:19|20)\d{2})\b', text)}
        if any(other != year for other in labelled):
            warnings.append('Tegenstrijdig expliciet bouwjaar in advertentietekst')
    if year is not None and datetime.now(timezone.utc).year-year >= 10 and km is not None and km < 5000:
        warnings.append('Onwaarschijnlijk lage kilometerstand voor deze leeftijd; tellerstand controleren')
    return {'mileage_km': km, 'year_detected': year, 'vehicle_data_warnings': warnings}


def price_currency_ok(info):
    # Marktplaats EUR is implicit unless an explicit currency contradicts it.
    return all(str(info.get(key) or 'EUR').strip().upper() in ('EUR', '€')
               for key in ('currency', 'currencyCode', 'priceCurrency'))


def price_from_cents(cents):
    """Only turn unambiguous public priceCents into euros, never a bid into an ask."""
    if isinstance(cents, str):
        raw = cents.strip()
        if not re.fullmatch(r'\d{1,11}', raw):
            return None
        cents = int(raw)
    if (isinstance(cents, bool) or not isinstance(cents, (int, float))
            or not 0 < cents <= 10_000_000_000):
        return None
    if isinstance(cents, float) and (not math.isfinite(cents) or not cents.is_integer()):
        return None
    return cents / 100


def seller_evidence(item):
    name = str(item.get('seller_name') or '').strip()
    # Read independent seller signals instead of letting a nonempty "unknown"
    # platform field hide the explicit advertiser attribute or business flag.
    business = ('trader', 'business', 'dealer', 'professional', 'company',
                'zakelijk', 'handelaar', 'bedrijf')
    private = ('consumer', 'private', 'individual', 'particulier')
    explicit = {str(item.get(key) or '').strip().lower()
                for key in ('seller_platform_type', 'seller_type', 'seller_advertiser_type',
                                       'seller_extended_advertiser_type')}
    reasons = []
    if explicit.intersection(business):
        reasons.append('Zakelijke verkoper volgens advertentiegegevens')
    if BUSINESS_NAME.search(name):
        reasons.append('Bedrijfsnaam: ' + name)
    description = str(item.get('description') or '')
    if re.search(r'(?im)^\s*(?:autobedrijf|autohandel|garagebedrijf)\s+\S', description):
        reasons.append('Bedrijfssignatuur in advertentie')
    if re.search(r'(?i)onze\s+(?:voorraad|occasions)|wij\s+(?:verkopen|leveren)\s+(?:alle\s+)?auto', description):
        reasons.append('Zakelijke verkooptekst')
    if re.search(r'(?i)(?:door|via|uit)\s+inruil\s+verkregen|inruilauto\s+voor\s+(?:de\s+)?handel', description):
        reasons.append('Inruilvoorraad volgens verkooptekst')
    # Consumer accounts occasionally advertise dealership inventory. Require
    # multiple independent signals so a private trade-in or service history
    # by itself does not exclude a seller.
    commercial = (
        r'\b(?:wij zijn|we zijn|onze showroom is)\s+(?:uitsluitend |alleen )?(?:op afspraak )?geopend\b',
        r'\b(?:onze showroom|onze openingstijden|onze vestiging|onze werkplaats)\b',
        r'\binruil (?:bij [\w .&-]{2,45} )?(?:is )?(?:altijd )?mogelijk\b',
        r'\b(?:typefouten|prijsafwijkingen|prijswijzigingen|zetfouten)\b[^\n]{0,80}\bvoorbehouden\b',
        r'\b(?:afleverpakketten|wij bieden financiering|onze afleverpakketten)\b',
    )
    if sum(bool(re.search(pattern, description, re.I)) for pattern in commercial) >= 2:
        reasons.append('Meerdere bedrijfssignalen in advertentietekst')
    kind = 'handelaar' if reasons else 'particulier' if explicit.intersection(private) else 'onbekend'
    return {'seller_type': kind, 'seller_classification_reasons': reasons or ['Particulier volgens advertentiegegevens' if kind == 'particulier' else 'Verkoperstype niet vastgesteld'],
            'seller_type_verified': False, 'seller_type_source': 'platform_en_verkopersnaam'}


def photo_urls(values, size='85'):
    photos, seen = [], set()
    for value in values if isinstance(values, list) else [values]:
        if isinstance(value, dict):
            value = value.get('contentUrl') or value.get('url')
        if not isinstance(value, str):
            continue
        try:
            value = urljoin('https://www.marktplaats.nl', value).replace('$_#', '$_'+size)
            parsed = urlsplit(value)
            valid_host = parsed.hostname in ('images.marktplaats.com', 'images.marktplaats.nl')
        except ValueError:
            continue
        if parsed.scheme != 'https' or not valid_host or not parsed.path.startswith('/api/v1/hz-mp-pro-listing/images/'):
            continue
        key = parsed.hostname + parsed.path
        if key not in seen:
            seen.add(key)
            photos.append(value)
    return photos[:50]


def public_listing_config(scripts, expected_id=None):
    for text in scripts:
        match = re.search(r'window\.__CONFIG__\s*=\s*', text)
        if not match:
            continue
        try:
            config, _ = json.JSONDecoder().raw_decode(text[match.end():])
            listing = config.get('listing', {})
            if isinstance(listing, dict) and listing.get('itemId') == expected_id:
                return listing
        except (ValueError, AttributeError):
            pass
    return {}


def search_vehicle_hints(row, attributes, extended):
    """Planning only. Neither ad copy nor a search hint verifies an odometer."""
    out = {}
    raw = attributes + (extended if isinstance(extended, list) else [])
    for key, field, allowed in (
        ('fuel', 'fuel_type', ('benzine','diesel','elektrisch','hybride','lpg')),
        ('body', 'body_type', ('hatchback','sedan','stationwagon','mpv','cabriolet',
                              'coupé','coupe','suv of terreinwagen')),
        ('transmission', 'transmission', ('handgeschakeld','automaat'))):
        values = {a['value'].strip().casefold() for a in raw
                  if isinstance(a, dict) and a.get('key') == key and isinstance(a.get('value'), str)}
        if len(values) == 1 and values.issubset(allowed):
            out[field] = values.pop()
    # Read a labelled odometer, never a service interval, range or unlabelled
    # distance. Don't persist the search description or a conflicting reading.
    if not any(isinstance(a, dict) and a.get('key') == 'mileage' for a in raw):
        readings = set()
        for source in ('categorySpecificDescription', 'description'):
            text = row.get(source)
            if not isinstance(text, str):
                continue
            for match in re.finditer(
                    r'(?i)\b(?:kilometerstand|km[ -]?stand|tellerstand)\s*[:=]\s*'
                    r'(\d{1,3}(?:[., ]\d{3})+|\d{4,7})\s*(?:km|kilometers?)\b', text[:2500]):
                readings.add(parse_mileage(match.group(1)))
        if len(readings) == 1:
            km = readings.pop()
            if km and 5000 <= km <= 700000:
                out['search_card_mileage_hint_km'] = km
    return out


def search_page_records(scripts):
    records = {}
    for text in scripts:
        try:
            data = json.loads(text)
            rows = data['props']['pageProps']['searchRequestAndResponse']['listings']
        except (ValueError, KeyError, TypeError):
            continue
        for row in rows if isinstance(rows, list) else []:
            if not isinstance(row, dict):
                continue
            # Search JSON may attach tracking/query parameters to vipUrl,
            # while HTML anchors are normalized to bare listing paths.
            # Canonicalize both to the same exact key before joining prices.
            try:
                raw_url = urljoin('https://www.marktplaats.nl', str(row.get('vipUrl') or ''))
                parsed_url = urlsplit(raw_url)
                valid_host = parsed_url.netloc in ('www.marktplaats.nl', 'marktplaats.nl')
            except ValueError:
                continue
            if (parsed_url.scheme != 'https' or not valid_host or
                    not re.fullmatch(r'/v/auto-s/[^/]+/[ma][0-9]+(?:-[^/]*)?', parsed_url.path.rstrip('/'))):
                continue
            url = 'https://www.marktplaats.nl' + parsed_url.path.rstrip('/')
            seller = row.get('sellerInformation')
            seller = seller if isinstance(seller, dict) else {}
            info = row.get('priceInfo')
            info = info if isinstance(info, dict) else {}
            cents = info.get('priceCents') if price_currency_ok(info) else None
            raw_attributes = row.get('attributes')
            raw_attributes = raw_attributes if isinstance(raw_attributes, list) else []
            # Optional public attributes are not always well formed. Ignore
            # invalid/unhashable keys instead of losing every listing on page.
            attrs = {a['key']: a.get('value') for a in raw_attributes
                     if isinstance(a, dict) and isinstance(a.get('key'), str)}
            extended = row.get('extendedAttributes')
            extended_advertiser = next((a.get('value') for a in extended
                                        if isinstance(a, dict) and a.get('key') == 'advertiser'),
                                       None) if isinstance(extended, list) else None
            pictures = row.get('pictures')
            pictures = pictures if isinstance(pictures, list) else []
            image_urls = row.get('imageUrls')
            image_urls = image_urls if isinstance(image_urls, list) else []
            euros = price_from_cents(cents)
            record = {'url': url, 'title': row.get('title'), 'seller_name': seller.get('sellerName'),
                      'seller_platform_type': seller.get('sellerType'),
                      'seller_advertiser_type': attrs.get('advertiser'),
                      'seller_extended_advertiser_type': extended_advertiser,
                      'distance_almere_m': distance_almere_m(row.get('location')),
                      'location': place_label(row.get('location')),
                      'price_type': info.get('priceType') if price_currency_ok(info) else 'UNSUPPORTED_CURRENCY',
                      'reserved': row.get('reserved') is True or row.get('isReserved') is True,
                      'unavailable': any(row.get(k) is True for k in ('isSold', 'isExpired', 'isDeleted')),
                      'price': euros if info.get('priceType') == 'FIXED' else None,
                      'minimum_bid_eur': euros if info.get('priceType') == 'MIN_BID' else None,
                      'year': attrs.get('constructionYear'), 'mileage_km': attrs.get('mileage'),
                      'image_urls': photo_urls([p.get('extraExtraLargeUrl') or p.get('largeUrl') for p in pictures if isinstance(p,dict)] or image_urls)}
            record.update(search_vehicle_hints(row, raw_attributes, extended))
            record.update(seller_evidence(record))
            previous = records.get(url, {})
            if previous.get('reserved') or previous.get('unavailable'):
                # A sponsored repeat cannot undo a withdrawal on the same page.
                continue
            records[url] = record
    return records
