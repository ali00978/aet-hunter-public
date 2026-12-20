"""Marktplaats isolation and full scan regressions; no network calls."""
import contextlib
import io
import json
import os
from datetime import datetime, timezone
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
import scanner

URL = 'https://www.marktplaats.nl/v/auto-s/opel/m123-corsa'
OTHER = 'https://www.marktplaats.nl/v/auto-s/ford/m456-fiesta'

def page(objects):
    return '<script type="application/ld+json">' + json.dumps(objects) + '</script>'

def vehicle(url=URL, price=1250, **fields):
    return {'@type': 'Car', 'url': url, 'name': 'Opel Corsa 2011',
            'offers': {'price': price, 'priceCurrency': 'EUR'}, **fields}

class AlmereRadiusTests(unittest.TestCase):
    def test_only_real_towns_in_local_exports(self):
        from hunter_pro_export import candidate
        car = dict(url=URL, title='Opel Corsa', price_type='FIXED', price=1400,
                   checked_at=datetime.now(timezone.utc).isoformat(),
                   seller_type='particulier', mileage_km=150000, distance_almere_m=1500)
        for label in ('onbekend', 'Locatie onbekend', 'NL', 'Nederland', ' - ', None,
                      '1234 AB', 'Op aanvraag', 'https://example.test', 'Adres 12'):
            self.assertIsNone(candidate(dict(car, location=label)))
        self.assertEqual(candidate(dict(car,location=' Almere  (FL) '))['location_label'], 'Almere')
        self.assertEqual(scanner.place_label("'s-Graveland"), "'s-Graveland")
        self.assertEqual(scanner.matched_almere_distance(dict(location='Almere (FL)'),
                         dict(location='Almere', distance_almere_m=501)), 501)
        self.assertIsNone(scanner.matched_almere_distance(dict(location='Almere'),
                          dict(location='Weesp',distance_almere_m=501)))

    def test_locality_from_listing_offer_or_rendered_seller_block(self):
        item=vehicle()
        item['offers']['availableAtOrFrom']={'address':{'addressLocality':'Almere'}}
        html=page([item])
        self.assertEqual(scanner.extract_fields(scanner.parse(html),URL)['location'],'Almere')
        markup='<div class="SellerLocationSection-module-locationName_9ds"><span>Weesp</span></div>'
        one=scanner.extract_fields(scanner.parse(page([vehicle()])+markup),URL)
        self.assertEqual(one['location'],'Weesp')
        self.assertTrue(scanner.extract_fields(scanner.parse(html+markup),URL)['location_excluded'])

    def test_measured_loss_stays_out_of_new_delivery(self):
        from hunter_pro_export import build_payload
        stamp=datetime.now(timezone.utc).isoformat()
        car=dict(location="Almere",distance_almere_m=300, url=URL, title='Opel Corsa',
                 seller_type='particulier',mileage_km=136000,year=2010,price=1900,
                 price_type='FIXED',checked_at=stamp,market_comparison=dict(sample_size=4,
                 median_asking_price_eur=2600,status='indicatieve_vraagprijzen'),
                 trade_estimate=dict(resale_eur=2100,costs_eur=500,target_eur=500))
        out=build_payload(dict(version=1,cars=[car,dict(car,url=OTHER,price=850)]))
        self.assertEqual([x['url'] for x in out['candidates']],[OTHER])

    def test_radius_uses_advertised_position_not_browser_postcode(self):
        # Independent PROJ WGS84 reference at 59,999.8 m and 60,000.2 m.
        def point(lat,lon,**extra):
            return scanner.distance_almere_m(dict(latitude=lat,longitude=lon,distanceMeters=0,**extra))
        self.assertEqual(point(52.37025,5.21413),0)
        self.assertEqual(point(52.47920583148999,6.077951930406318),60000)
        self.assertEqual(point(52.479206536793505,6.077957703319662),60001)
        for val in (None,False,'52.37',float('nan'),float('inf'),0,10**500):
            self.assertIsNone(point(val,5.21413))
        for flag in ('isBuyerLocation','onCountryLevel','isOnCountryLevel','abroad','isAbroad'):
            self.assertIsNone(point(52.37,5.21,**{flag:True}))

    def test_no_old_undated_or_outside_position_enters_export(self):
        from hunter_pro_export import candidate
        row=dict(url=URL,title='Opel Corsa',location='Almere',mileage_km=130000,
                 checked_at=datetime.now(timezone.utc).isoformat(),price_type='FIXED',
                 price=1200,seller_type='particulier',driving_minutes_from_almere=25)
        self.assertIsNone(candidate(row))
        for distance in (None,False,-1,60001,60000.1,'1'):
            self.assertIsNone(candidate(dict(row,distance_almere_m=distance)))
        for distance in (0,1,59999,60000):
            self.assertEqual(candidate(dict(row,distance_almere_m=distance))['distance_almere_m'],distance)
        self.assertIsNone(candidate(dict(row,distance_almere_m=5000,driving_minutes_from_almere=91)))

    def test_current_card_can_supply_missing_point_only_for_matching_town(self):
        card=dict(location='Almere',distance_almere_m=1800)
        self.assertEqual(scanner.matched_almere_distance(dict(location=' ALMERE '),card),1800)
        for row in ({},{'location':'Assen'},{'location':'Almere','location_excluded':True}):
            self.assertIsNone(scanner.matched_almere_distance(row,card))
        self.assertEqual(scanner.matched_almere_distance(dict(location='Almere',distance_almere_m=61000),card),61000)

    def test_saturated_years_explore_only_same_make_within_existing_quota(self):
        pool=list(scanner.PRIVATE_BUDGET_YEARS)
        plan=[q for q in pool if q.endswith('2004')]
        dry=dict(http_status=200,unique_cards_seen=25,affordable_private_cards=3,
                 unseen_affordable_private_cards=0)
        batch={q:dry for q in pool}
        rotate=scanner.rotate_exhausted_budget_years
        self.assertEqual(rotate(plan,[],[],0),plan)
        rotated=rotate(plan,[plan[-1]],[batch],0)
        self.assertEqual(rotated[-1],plan[-1])
        self.assertEqual(sum(q in scanner.PRIVATE_MODEL_YEARS for q in rotated),3)
        self.assertEqual([q.split()[1] for q in rotated],[q.split()[1] for q in plan])
        for option in (dict(http_status=429),dict(fresh_priced_private_with_km=1),
                       dict(unseen_affordable_private_cards=2),dict(new_details_assessed=True)):
            self.assertEqual(rotate(plan,[],[batch,{plan[0]:dict(dry,**option)}],0)[0],plan[0])


class MarktplaatsTests(unittest.TestCase):
    def test_only_structured_contradictions_pause_price_evidence(self):
        old = dict(url=URL,price_type='FIXED',price=2800)
        signals = {}
        for price in (None,True,0,-1,'1500',[],10**500,float('nan'),float('inf'),2800):
            scanner.record_search_price(signals,URL,dict(price_type='FIXED',price=price))
        scanner.record_search_price(signals,URL,dict(price=1600))
        scanner.record_search_price(signals,URL.replace('www.marktplaats.nl','example.org'),
                                    dict(price_type='FIXED',price=1600))
        records = {'m123': old}
        scanner.pause_conflicting_references(records,signals)
        self.assertEqual(records,{'m123':old})
        for change in (dict(price_type='FIXED',price=2799.99),dict(price_type='FIXED',price=4300),
                       dict(price_type='ON_REQUEST'),dict(price_type='MIN_BID',price=2800),
                       dict(price_type='FAST_BID'),dict(price_type='SEE_DESCRIPTION')):
            signals = {}
            scanner.record_search_price(signals,URL+'-new',change)
            scanner.record_search_price(signals,URL,old)
            records = {'m123':old}
            scanner.pause_conflicting_references(records,signals)
            self.assertTrue(records['m123']['price_recheck_required'])
            self.assertEqual(records['m123']['price'],2800)
            self.assertNotIn('price_recheck_required',old)

    def test_conflicting_card_cannot_keep_old_reference_or_restore_it_on_next_scan(self):
        def url(i):
            return f'https://www.marktplaats.nl/v/auto-s/opel/m{345640+i}-corsa'
        now = datetime.now(timezone.utc)
        def record(i):
            return dict(location="Almere",distance_almere_m=1200,url=url(i), title="Opel Corsa 1.2 benzine", price_type='FIXED',
                        price=1250 if not i else 3700, mileage_km=130000,
                        seller_type='particulier', checked_at=now.isoformat(),
                        year=2011, description='Nette auto. '*25, description_source='pagina_tekst')
        cards = {url(0):record(0),url(3):dict(record(3),price=3200)}
        calls = []
        def fetch(link):
            calls.append(link)
            return "<html></html>",link,200
        with tempfile.TemporaryDirectory() as tmp, contextlib.chdir(tmp), \
                contextlib.redirect_stdout(io.StringIO()), patch.object(scanner,'fetch',side_effect=fetch), \
                patch.object(scanner.time,'sleep'), patch.object(scanner,'search_page_records',return_value=cards), \
                patch.object(scanner,'extract_fields',side_effect=lambda _,listing_url:dict(cards[listing_url])):
            scanner.ARCHIVE.write_text(json.dumps([record(i) for i in range(1,4)]))
            scanner.COOLDOWN.write_text(json.dumps({url(3):now.timestamp()+3600}))
            self.assertEqual(scanner.market_comparison(record(0))['sample_size'],3)
            scanner.main()
            self.assertNotIn(url(3),calls)
            comparison=next(r for r in json.loads(scanner.OUTPUT.read_text())
                            if r['url']==url(0))['market_comparison']
            self.assertEqual(comparison['sample_size'],2)
            self.assertEqual(len(comparison['comparable_observations']),2)
            self.assertNotIn(scanner.listing_id(url(3)),[r['listing_id'] for r in comparison['comparable_observations']])
            self.assertNotIn('median_asking_price_eur',comparison)
            self.assertEqual(json.loads(scanner.STATUS.read_text())['references_pending_price_check'],1)
            cards.clear()
            scanner.main()
            self.assertEqual(scanner.market_comparison(record(0))['sample_size'],2)
            old=next(r for r in json.loads(scanner.ARCHIVE.read_text()) if r['url']==url(3))
            self.assertEqual(old['price'],3700)
            scanner.COOLDOWN.write_text('{}')
            cards[url(3)]=dict(record(3),price=3200)
            scanner.main()
            self.assertEqual(calls.count(url(3)),1)
            new=next(r for r in json.loads(scanner.ARCHIVE.read_text()) if r['url']==url(3))
            self.assertEqual(new['previous_price_eur'],3700)
            self.assertEqual(new['price'],3200)
            restored=scanner.market_comparison(record(0))
            self.assertEqual(restored['sample_size'],3)
            self.assertEqual(restored['lowest_asking_price_eur'],3200)
            self.assertEqual(json.loads(scanner.STATUS.read_text())['references_pending_price_check'],0)

    def test_scan_replans_after_seller_confirmation_within_original_limits(self):
        def url(i):
            return f'https://www.marktplaats.nl/v/auto-s/opel/m{345620+i}-corsa'
        def record(i):
            return dict(location="Almere",distance_almere_m=1200,url=url(i), title="Opel Corsa 1.2 benzine", price_type='FIXED',
                        price=1250 if not i else 3700, mileage_km=130000,
                        seller_type='onbekend' if not i else 'handelaar',
                        year=2011 if not i or i>=38 else 2017, description='Nette auto. '*25,
                        description_source='pagina_tekst')
        cards = {url(i):record(i) for i in range(41)}
        for seller in ('particulier','onbekend'):
            with self.subTest(seller=seller), tempfile.TemporaryDirectory() as tmp:
                calls = []
                def fetch(link):
                    calls.append(link)
                    return "<html></html>",link,200
                def extract(_,listing_url):
                    row = dict(cards[listing_url])
                    if listing_url==url(0):
                        row['seller_type']=seller
                    return row
                with contextlib.chdir(tmp), contextlib.redirect_stdout(io.StringIO()), \
                        patch.object(scanner,'fetch',side_effect=fetch), patch.object(scanner.time,'sleep') as delay, \
                        patch.object(scanner,'search_page_records',return_value=cards), \
                        patch.object(scanner,'extract_fields',side_effect=extract), \
                        patch.object(scanner,'fixed_reference_discovery_links',return_value=[url(i) for i in range(1,13)]):
                    scanner.main()
                    stats=json.loads(Path('marktplaats_status.json').read_text())
                    detail=[u for u in calls if '/v/' in u]
                    self.assertLessEqual(len(calls),scanner.MAX_TOTAL_REQUESTS)
                    self.assertEqual(len(detail),len(set(detail)))
                    self.assertEqual(detail[0],url(0))
                    self.assertLessEqual(len(detail),scanner.REFERENCE_DETAIL_CAP+1)
                    self.assertGreaterEqual(delay.call_count,len(detail))
                    self.assertEqual(stats['fresh_reference_targets'],0)
                    if seller=='particulier':
                        self.assertGreater(stats['verified_reference_replacements'],0)
                        self.assertEqual(stats['verified_reference_targets'],1)
                        self.assertEqual(len(set(detail)&{url(i) for i in range(38,41)}),3)
                        rows=json.loads(Path('marktplaats_proefresultaten.json').read_text())
                        comparison=next(r for r in rows if r['url']==url(0))['market_comparison']
                        self.assertEqual(comparison['sample_size'],3)
                        self.assertEqual(comparison['status'],'indicatieve_vraagprijzen')
                        self.assertFalse(comparison['verified_sale_prices'])
                        observations = comparison['comparable_observations']
                        self.assertEqual(len(observations), 3)
                        self.assertEqual({r['listing_id'] for r in observations},
                                         {scanner.listing_id(u) for u in comparison['comparable_urls']})
                        self.assertTrue(all(r['price_eur']==3700 and r['mileage_km']==130000
                                            for r in observations))
                    else:
                        self.assertEqual(stats['verified_reference_replacements'],0)

    def test_public_variant_attributes_are_planning_hints_without_private_text(self):
        def read(**updates):
            row=dict(vipUrl=URL, title='Opel Corsa 1.2',
                categorySpecificDescription='Tellerstand: 176.345 km. Niet doorgeven.',
                attributes=[dict(key='fuel', value='Benzine'),dict(key='body',value='MPV')],
                extendedAttributes=[dict(key='transmission',value='Handgeschakeld')])
            row.update(updates)
            payload={'props':{'pageProps':{'searchRequestAndResponse':{'listings':[row]}}}}
            return scanner.search_page_records([json.dumps(payload)])[URL]
        row=read()
        self.assertIsNone(row['mileage_km'])
        self.assertEqual(scanner.search_card_vehicle_hints(row)[1],176345)
        self.assertNotIn('Niet doorgeven',str(row))
        ident=scanner.market_identity(row)
        self.assertEqual((ident['body'],ident['fuel'],ident['transmission']),
                         ('mpv','benzine','handgeschakeld'))
        self.assertNotIn('fuel_type',read(extendedAttributes=[dict(key='fuel',value='Diesel')]))
        self.assertNotIn('search_card_mileage_hint_km',read(description='KM-stand: 251000 km'))
        self.assertNotIn('search_card_mileage_hint_km',read(categorySpecificDescription='Distributie bij 135.000 km'))
        self.assertNotIn('search_card_mileage_hint_km',read(attributes=[dict(key='mileage',value=145000)]))
        self.assertNotIn('transmission',read(extendedAttributes=[{},None,dict(key='transmission',value=[]) ]))
        self.assertTrue(scanner.over_purchase_mileage_limit(read(description='',categorySpecificDescription='Kilometerstand: 330.001 km')))
        self.assertEqual(scanner.market_identity(dict(title='Opel Astra Benzine', body_type='Coupé'))['body'],'coupe')
        self.assertEqual(scanner.market_identity(dict(title='Opel Astra Benzine'))['fuel'],'benzine')


    def test_first_run_prioritizes_affordable_cars_without_delivery_history(self):
        # A newly installed Hunter has no delivered IDs yet. The priority
        # queue must still use its existing budget for real buy candidates.
        reference = "https://www.marktplaats.nl/v/auto-s/opel/m8111-reference"
        affordable = "https://www.marktplaats.nl/v/auto-s/opel/m8222-affordable"
        facts = {
            reference: {"price_type": "FIXED", "price": 9000},
            affordable: {"price_type": "FIXED", "price": 1200},
        }
        with (patch.object(scanner, "select_diverse_detail_links",
                           return_value=[affordable]),
              patch.object(scanner, "detail_research_category",
                           side_effect=lambda url, _: (
                               "affordable_fixed" if url == affordable else "reference")),
              patch.object(scanner, "unsafe_for_purchase_shortlist",
                           return_value=False)):
            chosen, added = scanner.prioritize_undelivered_purchase_details(
                [reference], [[affordable]], {}, {}, 1000, facts,
                set(), 1)
        self.assertEqual(chosen, [affordable])
        self.assertEqual(added, 1)

    def test_verified_fixed_price_gets_detail_slots_before_unverified_hints(self):
        # Existing hint-only selections once consumed the 80% purchase
        # allowance before fresh fixed-price alternatives could enter it.
        hint1 = URL.replace("m123", "m81001")
        hint2 = URL.replace("m123", "m81002")
        reference = URL.replace("m123", "m81003")
        fixed1 = URL.replace("m123", "m81004")
        fixed2 = URL.replace("m123", "m81005")
        facts = {url: {"price_type": "FIXED", "price": 1200}
                 for url in (fixed1, fixed2)}
        facts.update({url: {"price_type": None, "price": None,
                            "search_card_price_hint_eur": 1300}
                      for url in (hint1, hint2)})
        facts[reference] = {"price_type": "FIXED", "price": 9000}
        with (patch.object(scanner, "select_diverse_detail_links",
                           return_value=[fixed1, fixed2]),
              patch.object(scanner, "unsafe_for_purchase_shortlist",
                           return_value=False)):
            chosen, added = scanner.prioritize_undelivered_purchase_details(
                [hint1, hint2, reference], [[fixed1, fixed2]],
                {}, {}, 1000, facts, set(), 3)
        self.assertEqual(chosen, [fixed1, fixed2, hint1])
        self.assertEqual(added, 2)
        self.assertEqual(len(chosen), 3)

    def test_private_fresh_fixed_cards_win_over_preselected_rechecks(self):
        now = datetime.now(timezone.utc)
        old, unknown, fresh, delayed, ref = [
            URL.replace("m123", f"m{n}") for n in range(81100, 81105)]
        facts = {
            old: {"price_type": "FIXED", "price": 1200, "seller_type": "particulier"},
            unknown: {"price_type": "FIXED", "price": 1000},
            fresh: {"price_type": "FIXED", "price": 1600, "seller_type": "particulier"},
            delayed: {"price_type": "FIXED", "price": 900, "seller_type": "particulier"},
            ref: {"price_type": "FIXED", "price": 9000},
        }
        from datetime import timedelta
        chosen, added = scanner.prioritize_undelivered_purchase_details(
            [old, unknown, ref], [[fresh, delayed]], {old: (now - timedelta(days=3)).isoformat()},
            {delayed: now.timestamp() + 60}, now.timestamp(), facts, set(), 3)
        self.assertEqual(chosen, [fresh, old, unknown])
        self.assertEqual(added, 1)
        self.assertNotIn(delayed, chosen)

    def test_delivered_stock_cannot_hide_new_purchase_cards(self):
        old = [URL.replace("m123", f"m{n}") for n in range(83000, 83020)]
        new = [URL.replace("m123", f"m{n}") for n in range(83100, 83104)]
        facts = {u: {"price_type": "FIXED", "price": 1200,
                     "seller_type": "particulier"} for u in old + new}
        # Delivered cards have stronger generic discovery ranks, enough to
        # fill the former 4x local selection window.
        priorities = {u: (-5, 0) for u in old}
        priorities.update({u: (-1, 0) for u in new})
        delivered = {"marktplaats:" + scanner.listing_id(u) for u in old}
        chosen, added = scanner.prioritize_undelivered_purchase_details(
            old[:3], [old + new], {}, {}, 1000, facts, delivered, 3,
            priorities=priorities)
        self.assertEqual(chosen[:2], new[:2])
        self.assertEqual(added, 2)
        self.assertEqual(len(chosen), 3)

    def test_unused_purchase_slots_refill_without_overriding_cooldown(self):
        urls = [URL.replace("m123", f"m{n}") for n in range(83200, 83207)]
        facts = {u: {"price_type": "FIXED", "price": 1200,
                     "seller_type": "particulier"} for u in urls}
        facts[urls[-1]]["unavailable"] = True
        chosen, added = scanner.prioritize_undelivered_purchase_details(
            [], [urls], {}, {urls[-2]: 2000}, 1000, facts, set(), 5)
        self.assertEqual(chosen, urls[:5])
        self.assertEqual(added, 5)
        self.assertNotIn(urls[-2], chosen)
        self.assertNotIn(urls[-1], chosen)

    def test_irrelevant_backlog_records_never_block_discovery(self):
        urls=[URL.replace('m123','m'+str(i)) for i in range(99101,99107)]
        pending={url:{'facts':dict({'price_type':'FIXED','price':1500,'seller_type':'particulier'},**attrs)}
                 for url,attrs in zip(urls,[{},dict(unavailable=True),dict(location='Groningen (GR)'),
                     dict(seller_platform_type='TRADER'),dict(mileage_km=345000),dict(reserved=True)])}
        self.assertEqual(scanner.ready_purchase_backlog(pending,{}, {},datetime.now(timezone.utc)),urls[:1])

    def test_delivered_backlog_does_not_reduce_model_searches(self):
        now = datetime.now(timezone.utc)
        urls = [URL.replace("m123", f"m{n}") for n in range(84000, 84045)]
        pending = {u: {"facts": {"price_type": "FIXED", "price": 1200,
                                "seller_type": "particulier"}} for u in urls}
        delivered = {"marktplaats:" + scanner.listing_id(u) for u in urls}
        queries = list(range(28))
        previous = {"checked_at": now.isoformat(), "scan_health": "ok"}
        from datetime import timedelta
        previous["checked_at"] = (now - timedelta(hours=2)).isoformat()
        self.assertEqual(scanner.ready_purchase_backlog(
            pending, {}, {}, now, delivered_ids=delivered), [])
        self.assertEqual(scanner.backlog_search_plan(
            queries, pending, {}, {}, now, previous, delivered_ids=delivered), queries)

    def test_delayed_scan_preserves_full_discovery_even_with_backlog(self):
        from datetime import timedelta
        now = datetime.now(timezone.utc)
        urls = [URL.replace("m123", f"m{n}") for n in range(84100, 84145)]
        pending = {u: {"facts": {"price_type": "FIXED", "price": 1200,
                                "seller_type": "particulier"}} for u in urls}
        queries = list(range(28))
        recent = {"checked_at": (now - timedelta(hours=2)).isoformat(),
                  "scan_health": "ok"}
        delayed = {**recent, "checked_at": (now - timedelta(hours=5)).isoformat()}
        self.assertEqual(scanner.backlog_search_plan(
            queries, pending, {}, {}, now, recent), queries[::2])
        self.assertEqual(scanner.backlog_search_plan(
            queries, pending, {}, {}, now, delayed), queries)

    def test_outside_region_cards_do_not_use_purchase_priority(self):
        far, local, unknown = [URL.replace("m123", f"m{n}") for n in range(83400, 83403)]
        facts = {u: {"price_type": "FIXED", "price": 1200,
                     "seller_type": "particulier"} for u in (far, local, unknown)}
        facts[far]["location"] = "Maastricht (LB)"
        facts[local]["location"] = "Almere"
        self.assertEqual(scanner.detail_research_category(far, facts), "reference")
        self.assertEqual(scanner.detail_research_category(local, facts), "affordable_fixed")
        self.assertEqual(scanner.detail_research_category(unknown, facts), "affordable_fixed")
        chosen, added = scanner.prioritize_undelivered_purchase_details(
            [far], [[far, local, unknown]], {}, {}, 1000, facts, set(), 2)
        self.assertEqual(chosen[0], local)
        self.assertEqual(added, 1)

    def test_large_research_pool_preserves_hundred_unsent_ads(self):
        now = datetime.now(timezone.utc)
        old = [URL.replace("m123", f"m{n}") for n in range(84000, 84200)]
        fresh = [URL.replace("m123", f"m{n}") for n in range(84300, 84400)]
        rows = [{"url": u, "seller_type": "particulier", "price_type": "FIXED",
                 "price": 1200, "score": 100 if u in old else 30,
                 "checked_at": now.isoformat()} for u in old + fresh]
        delivered = {"marktplaats:" + scanner.listing_id(u) for u in old}
        with patch("marktplaats_potential._candidate", side_effect=lambda row, *_: {
                **row, "potential_fixed_asking_price": True,
                "potential_sort": (3, 1, 0, 0, 1, -row["score"])}):
            chosen, reserved = scanner.comparison_research_shortlist(
                rows, now, limit=200, reserve=20, delivered_ids=delivered,
                new_reserve=100)
        self.assertEqual(len(chosen), 200)
        self.assertTrue(set(fresh).issubset({r["url"] for r in chosen}))

    def test_per_query_cutoff_keeps_new_cars_ahead_of_delivered_stock(self):
        old = {"title": "Opel Corsa 2014", "year": 2014, "mileage_km": 120000,
               "price_type": "FIXED", "price": 1100, "seller_type": "particulier"}
        fresh = {**old, "title": "Opel Corsa 2009", "year": 2009,
                 "mileage_km": 180000, "price": 950}
        rows = [(old, True, True)] * 70 + [(fresh, False, False)]
        ranked = sorted(rows, key=lambda x: scanner.ranked_search_card(
            x[0], "", already_checked=x[1], already_delivered=x[2]))
        self.assertIs(ranked[0][0], fresh)
        self.assertLess(scanner.ranked_search_card(fresh, ""),
                        scanner.ranked_search_card(old, "", already_checked=True))
        self.assertLess(scanner.ranked_search_card(fresh, ""),
                        scanner.ranked_search_card(old, "", already_delivered=True))

    def test_outside_region_and_untyped_bids_do_not_win_page_purchase_slots(self):
        fixed = {"price_type": "FIXED", "price": 1400, "seller_type": "particulier"}
        far = {**fixed, "location": "Maastricht (LB)"}
        bid = {"seller_type": "particulier"}
        self.assertLess(scanner.ranked_search_card(fixed, ""),
                        scanner.ranked_search_card(far, "", market_gap_rank=-5))
        self.assertLess(scanner.ranked_search_card(fixed, ""),
                        scanner.ranked_search_card(bid, "Bieden vanaf € 500"))

    def test_low_private_yield_reallocates_existing_public_search_slots(self):
        queries = ["opel corsa", "toyota aygo"] + ["model " + str(i) for i in range(26)]
        status = {"scan_health": "ok", "detail_pages_attempted": 73,
                  "fixed_private_candidates": 10}
        selected = scanner.private_discovery_search_plan(
            queries, status, protected=["opel corsa", queries[-1]])
        self.assertEqual(len(selected), len(queries))
        self.assertEqual(selected[0], "opel corsa")
        self.assertEqual(selected[-1], queries[-1])
        self.assertEqual(set(selected) & set(scanner.PRIVATE_BRAND_SEARCHES),
                         set(scanner.PRIVATE_BRAND_SEARCHES))
        self.assertEqual(scanner.public_search_url("particulier opel"),
            "https://www.marktplaats.nl/l/auto-s/opel/f/particulier/10898/")
        self.assertEqual(scanner.public_search_url("opel corsa"),
            "https://www.marktplaats.nl/q/opel%20corsa/")
        for change in ({"fixed_private_candidates": 50}, {"scan_health": "partial_errors"},
                       {"detail_errors": 1}, {"fixed_private_candidates": True},
                       {"blocked_this_run": True}):
            self.assertEqual(scanner.private_discovery_search_plan(
                queries, {**status, **change}), queries)
        self.assertEqual(scanner.private_discovery_search_plan(queries[:8], status), queries[:8])

    def test_low_receiver_count_rotates_targeted_private_year_searches(self):
        queries = ["model " + str(i) for i in range(28)]
        previous = {"scan_health": "ok", "detail_pages_attempted": 74,
                    "fixed_private_candidates": 52, "new_deliveries_acknowledged": 10}
        def planned(slot, status):
            return scanner.private_discovery_search_plan(
                queries, status, protected=[queries[-1]], scan_slot=slot)
        first = planned(0, previous)
        targets = set(first) & scanner.PRIVATE_YEAR_SEARCHES.keys()
        self.assertEqual(len(targets), 10)
        self.assertEqual(len(set(first)), len(queries))
        self.assertEqual(first[-1], queries[-1])
        self.assertTrue(targets.isdisjoint(planned(1, previous)))
        self.assertEqual(scanner.public_search_url("particulier opel 2008"),
            "https://www.marktplaats.nl/l/auto-s/opel/f/particulier/10898/q/2008/")
        for changes in ({"new_deliveries_acknowledged": 50}, {"blocked_this_run": True}):
            self.assertEqual(planned(0, {**previous, **changes}), queries)

    def test_private_category_pagination_uses_the_rendered_control(self):
        button = '<a class="hz-PaginationLink hz-Button" aria-label="Pagina 2">2</a>'
        term = "particulier opel 2008"
        self.assertEqual(scanner.second_search_page_url(term, scanner.parse(button)),
                         scanner.public_search_url(term) + "p/2/")
        for html in ('', '<a href="/q/andere-zoekterm/p/2/">Pagina 2</a>',
                     button.replace('aria-label', 'aria-disabled="true" aria-label')):
            self.assertIsNone(scanner.second_search_page_url(term, scanner.parse(html)))
        self.assertIsNone(scanner.second_search_page_url("opel corsa", scanner.parse(button)))

    def test_missing_extra_page_keeps_first_page_and_blocks_still_propagate(self):
        url = scanner.public_search_url("particulier opel 2008") + "p/2/"
        for code in (404, 410, 429):
            with patch.object(scanner, "fetch", side_effect=HTTPError(url, code, "", {}, None)):
                if code == 429:
                    with self.assertRaises(HTTPError):
                        scanner.fetch_optional_search_page(url, True)
                else:
                    self.assertIsNone(scanner.fetch_optional_search_page(url, True))
        with patch.object(scanner, "fetch", return_value=("other page", scanner.BASE, 200)):
            self.assertIsNone(scanner.fetch_optional_search_page(url, True))

    def test_discovery_does_not_stop_at_twenty_private_ads(self):
        queries = ["opel corsa", "toyota aygo"] + ["model " + str(i) for i in range(26)]
        status = {"scan_health": "ok", "detail_pages_attempted": 81,
                  "fixed_private_candidates": 20}
        for count in (20, 35, 49):
            plan = scanner.private_discovery_search_plan(
                queries, {**status, "fixed_private_candidates": count})
            self.assertEqual(len(plan), len(queries))
            self.assertEqual(set(plan) & set(scanner.PRIVATE_BRAND_SEARCHES),
                             set(scanner.PRIVATE_BRAND_SEARCHES))
        self.assertEqual(scanner.private_discovery_search_plan(
            queries, {**status, "fixed_private_candidates": 50}), queries)

    def test_discovery_expands_before_fresh_stock_is_exhausted(self):
        status = {"scan_health": "ok", "search_cards_considered": 816,
                  "unseen_affordable_private_search_cards": 10}
        for count in (0, 2, 10, 24):
            metrics = {**status, "unseen_affordable_private_search_cards": count}
            self.assertEqual(scanner.affordable_search_pool_split(metrics), (20, 8))
            self.assertEqual(scanner.adaptive_discovery_variant_count(metrics, False),
                             scanner.VALUE_SEARCHES_PER_RUN)
        for changes in ({"unseen_affordable_private_search_cards": 25},
                        {"unseen_affordable_private_search_cards": 817},
                        {"unseen_affordable_private_search_cards": True},
                        {"blocked_this_run": True}, {"detail_errors": 1}):
            metrics = {**status, **changes}
            self.assertEqual(scanner.affordable_search_pool_split(metrics), (18, 10))
            self.assertEqual(scanner.adaptive_discovery_variant_count(metrics, False), 3)
        self.assertEqual(scanner.adaptive_discovery_variant_count(status, True), 3)
        self.assertEqual(scanner.adaptive_discovery_variant_count(status, False, ceiling=4), 4)

    def test_private_price_hint_can_win_detail_slot_over_unknown_seller(self):
        unknown = URL.replace("m123", "m85201")
        private = URL.replace("m123", "m85202")
        facts = {
            unknown: {"price_type": "FIXED", "price": 1100},
            private: {"seller_type": "particulier", "price_type": "FIXED",
                      "price": None, "search_card_price_hint_eur": 1300},
        }
        chosen, added = scanner.prioritize_undelivered_purchase_details(
            [unknown], [[unknown, private]], {}, {}, 1000, facts, set(), 1)
        self.assertEqual(chosen, [private])
        self.assertEqual(added, 1)

    def test_search_advertiser_attribute_and_location_survive_seller_detection(self):
        from marktplaats_data import search_page_records, seller_evidence
        row = {"vipUrl": URL, "sellerInformation": {"sellerType": "UNKNOWN"},
               "attributes": [{"key": "advertiser", "value": "Particulier"}],
               "location": {"cityName": "Almere"},
               "priceInfo": {"priceType": "FIXED", "priceCents": 120000}}
        def extract(r):
            payload = {"props": {"pageProps": {"searchRequestAndResponse": {"listings": [r]}}}}
            return search_page_records([json.dumps(payload)])[URL]
        only_extended = {**row, "attributes": [], "extendedAttributes": row["attributes"]}
        self.assertEqual(extract(only_extended)["seller_type"], "particulier")
        dealer = [{"key": "advertiser", "value": "Bedrijf"}]
        for conflict in ({**only_extended, "attributes": dealer},
                         {**row, "extendedAttributes": dealer}):
            self.assertEqual(extract(conflict)["seller_type"], "handelaar")
        self.assertEqual(extract({**only_extended, "extendedAttributes": False})["seller_type"],
                         "onbekend")
        record = extract(row)
        self.assertEqual(record["seller_type"], "particulier")
        self.assertEqual(record["location"], "Almere")
        self.assertEqual(seller_evidence(record)["seller_type"], "particulier")
        self.assertEqual(extract({**row, "sellerInformation": {"sellerType": "TRADER"}})["seller_type"],
                         "handelaar")
        self.assertEqual(seller_evidence({"seller_platform_type": "UNKNOWN",
                         "seller_type": "business"})["seller_type"], "handelaar")
        self.assertEqual(seller_evidence({"seller_platform_type": "CONSUMER",
                         "seller_type": "business"})["seller_type"], "handelaar")
        self.assertEqual(seller_evidence({"seller_platform_type": "UNKNOWN"})["seller_type"],
                         "onbekend")

    def test_low_yield_can_reallocate_without_increasing_detail_limit(self):
        private = [URL.replace("m123", f"m{n}") for n in range(87000, 87010)]
        refs = [URL.replace("m123", f"m{n}") for n in range(87100, 87110)]
        facts = {u: {"price_type": "FIXED", "price": 1200,
                     "seller_type": "particulier"} for u in private}
        facts.update({u: {"price_type": "FIXED", "price": 6000,
                          "seller_type": "handelaar"} for u in refs})
        normal, _ = scanner.prioritize_undelivered_purchase_details(
            refs, [private], {}, {}, 1000, facts, set(), 10)
        recovery, _ = scanner.prioritize_undelivered_purchase_details(
            refs, [private], {}, {}, 1000, facts, set(), 10, purchase_share=90)
        self.assertEqual(len(recovery), 10)
        self.assertEqual(len(set(recovery) & set(private)), 9)
        self.assertEqual(len(set(normal) & set(private)), 8)
        invalid, _ = scanner.prioritize_undelivered_purchase_details(
            refs, [private], {}, {}, 1000, facts, set(), 10, purchase_share=100)
        self.assertEqual(invalid, normal)

    def test_live_exclusions_cannot_reenter_through_pending_queue(self):
        old = URL.replace("m123", "m88001")
        reserved = URL.replace("m123", "m88002")
        fresh = URL.replace("m123", "m88003")
        renamed = old + "-nieuw"
        pending = {u: {"facts": {"price_type": "FIXED", "price": 1000}}
                   for u in (old, reserved, fresh)}
        live = {renamed: {"price_type": "FIXED", "price": 1200},
                reserved: {"reserved": True}}
        result = scanner.prune_stale_pending(pending, live, {renamed})
        self.assertEqual(set(result), {fresh})
        self.assertEqual(set(scanner.prune_stale_pending(
            pending, {}, {})), set(pending))

    def test_pending_queue_retains_unsent_private_cars_before_delivered_stock(self):
        now = datetime.now(timezone.utc)
        old = [URL.replace("m123", f"m{n}") for n in range(88100, 88120)]
        fresh = [URL.replace("m123", f"m{n}") for n in range(88200, 88203)]
        facts = {u: {"price_type": "FIXED", "price": 1000 if u in old else 2200,
                     "seller_type": "particulier"} for u in old + fresh}
        scores = {u: (-4, facts[u]["price"]) for u in facts}
        result = scanner.prepare_pending_rows(old + fresh, {}, facts, scores,
            {}, set(), {scanner.listing_id(u) for u in facts}, now, limit=3,
            delivered_ids={"marktplaats:" + scanner.listing_id(u) for u in old})
        self.assertEqual({r["url"] for r in result}, set(fresh))

    def test_recent_recheck_survives_history_cap_and_changed_slug(self):
        from datetime import timedelta
        now = datetime.now(timezone.utc)
        checked = URL.replace("m123", "m98901")
        renamed = checked + "-nieuw"
        old1 = URL.replace("m123", "m98902")
        old2 = URL.replace("m123", "m98903")
        history = {checked: now.isoformat(),
                   old1: (now - timedelta(days=5)).isoformat(),
                   old2: (now - timedelta(days=3)).isoformat(),
                   renamed: (now - timedelta(days=2)).isoformat()}
        saved = scanner.retain_latest_detail_checks(history, limit=2)
        self.assertIn(checked, saved)
        self.assertNotIn(renamed, saved)
        self.assertIn(old2, saved)
        self.assertNotIn(old1, saved)
        self.assertEqual(scanner.choose_detail_links(
            [renamed], saved, {}, now.timestamp(), limit=1), [])

    def test_state_json_is_compact_and_preserves_comparables(self):
        # Production retains large private archives behind a 4 MB file cap.
        # Whitespace must not consume that cap or discard comparison records.
        rows = [{'url': f'https://www.marktplaats.nl/v/auto-s/opel/m{i}',
                 'title': 'Opel Corsa €', 'description': 'goed onderhouden ' * 60,
                 'mileage_km': 180000 + i, 'price': 1250 + i}
                for i in range(1200)]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'marktplaats_vergelijkingen.json'
            scanner.write_json_state(path, rows)
            saved = path.read_bytes()
            self.assertEqual(json.loads(saved.decode('utf-8')), rows)
            self.assertLess(len(saved), len(json.dumps(
                rows, ensure_ascii=False, indent=2).encode('utf-8')))
            self.assertIn('€'.encode('utf-8'), saved)
            self.assertNotIn(b'\\n  {', saved)

    def test_recommendation_cannot_overwrite_vehicle(self):
        data = scanner.extract_fields(scanner.parse(page([
            vehicle(description='Motor defect, loopt niet.', vehicleModelDate=2011),
            vehicle(OTHER, 8995, description='Perfect onderhouden auto', vehicleModelDate=2020)
        ])), URL)
        self.assertEqual(data['price'], 1250)
        self.assertEqual(data['year'], 2011)
        self.assertIn('defect', data['description'])

    def test_preserve_detailed_listing_title(self):
        html = '<meta property="og:title" content="Opel Corsa 1.2 Automaat 2011">' + page(vehicle())
        self.assertEqual(scanner.extract_fields(scanner.parse(html), URL)['title'], 'Opel Corsa 1.2 Automaat 2011')

    def test_ambiguous_vehicles_do_not_mix(self):
        data = scanner.extract_fields(scanner.parse(page([vehicle(), vehicle(OTHER)])))
        self.assertIsNone(data['price'])

    def test_monthly_price_with_dutch_suffix_and_decimals(self):
        for text in ['€ 199,- per maand', '€ 199,00 /mnd', '€ 199 p/m']:
            self.assertIsNone(scanner.search_card_signals(text)['price'])
            self.assertTrue(scanner.is_financing_offer({'price': 199, 'description': text}))
        self.assertFalse(scanner.is_financing_offer({'price': 199, 'description': '1199 per maand'}))

    def test_offer_list_and_conflict(self):
        obj = vehicle()
        obj['offers'] = [obj['offers']]
        self.assertEqual(scanner.extract_fields(scanner.parse(page(obj)), URL)['price'], 1250)
        obj['offers'].append({'price': 2500, 'priceCurrency': 'EUR'})
        self.assertIsNone(scanner.extract_fields(scanner.parse(page(obj)), URL)['price'])

    def test_foreign_currency_and_nonfinite_values(self):
        obj = vehicle()
        obj['offers']['priceCurrency'] = 'USD'
        self.assertIsNone(scanner.extract_fields(scanner.parse(page(obj)), URL)['price'])
        for price in [float('nan'), float('inf'), -1, True]:
            self.assertIsNone(scanner.parse_price_eur(price))

    def test_miles_are_not_kilometers(self):
        obj = vehicle(mileageFromOdometer={'value': 100000, 'unitCode': 'SMI'})
        self.assertIsNone(scanner.extract_fields(scanner.parse(page(obj)), URL)['mileage'])

    def test_full_scan_assesses_one_vehicle_without_inventing_profit(self):
        with tempfile.TemporaryDirectory() as tmp:
            old_cwd = os.getcwd()
            try:
                os.chdir(tmp)
                def fetch(url):
                    if '/q/' in url:
                        return '<article><a href="' + URL + '">Opel Corsa € 1250</a></article>', url, 200
                    obj = vehicle(vehicleModelDate=2011,
                                  mileageFromOdometer={'value': 160000, 'unitCode': 'KMT'},
                                  description='Goed onderhouden auto. ' * 12)
                    listing = dict(itemId='m123', priceInfo=dict(priceType='FIXED',priceCents=125000),
                        seller=dict(location=dict(cityName='Almere', latitude=52.37025, longitude=5.21413)))
                    return page(obj)+'<script>window.__CONFIG__ = '+json.dumps(dict(listing=listing))+'</script>', url, 200
                with patch.object(scanner, 'fetch', side_effect=fetch), patch.object(scanner.time, 'sleep'), contextlib.redirect_stdout(io.StringIO()):
                    scanner.main()
                rows = json.loads(Path('marktplaats_proefresultaten.json').read_text())
                self.assertEqual(len(rows), 1)
                self.assertEqual(rows[0]['price'], 1250)
                self.assertEqual(rows[0]['year'], 2011)
                self.assertEqual(rows[0]['mileage_km'], 160000)
                self.assertEqual(rows[0]['distance_almere_m'], 0)
                self.assertIsNone(rows[0]['estimated_profit'])
                self.assertFalse(rows[0]['not_rechecked_this_run'])
                self.assertEqual(json.loads(Path('marktplaats_koopkansen.json').read_text()), [])
            finally:
                os.chdir(old_cwd)

    def test_price_on_request_and_empty_bid_do_not_enter_research_as_zero(self):
        for kind, floor in (('ON_REQUEST', None), ('SEE_DESCRIPTION', None),
                            ('MIN_BID', None), ('MIN_BID', 0),
                            ('FAST_BID', 200)):
            with self.subTest(kind=kind, floor=floor), tempfile.TemporaryDirectory() as tmp:
                old_cwd=os.getcwd()
                try:
                    os.chdir(tmp)
                    def fetch(url):
                        if '/q/' in url:
                            return ('<article><a href="'+URL+
                                    '">Opel Corsa € 1250</a></article>',url,200)
                        return page(vehicle()),url,200
                    data={'title':'Opel Corsa 2011', 'price_type':kind,
                          'price':None,'minimum_bid_eur':floor}
                    with patch.object(scanner,'fetch',side_effect=fetch), \
                         patch.object(scanner,'extract_fields',return_value=data), \
                         patch.object(scanner.time,'sleep'), \
                         contextlib.redirect_stdout(io.StringIO()):
                        scanner.main()
                    output=json.loads(Path('marktplaats_proefresultaten.json').read_text())
                    status=json.loads(Path('marktplaats_status.json').read_text())
                    self.assertEqual(output,[])
                    self.assertEqual(status['candidate_count'],0)
                    self.assertGreaterEqual(status['rejected_count'],1)
                finally:
                    os.chdir(old_cwd)

    def test_restriction_stops_requests(self):
        with tempfile.TemporaryDirectory() as tmp:
            old_cwd = os.getcwd()
            try:
                os.chdir(tmp)
                with patch.object(scanner, 'fetch', side_effect=HTTPError(URL, 429, 'Limited', {}, None)) as fetch, patch.object(scanner.time, 'sleep'), contextlib.redirect_stdout(io.StringIO()):
                    scanner.main()
                self.assertEqual(fetch.call_count, 1)
                status = json.loads(Path('marktplaats_status.json').read_text())
                self.assertEqual(status['scan_health'], 'blocked')
                self.assertEqual(status['blocked_http_status'], 429)
            finally:
                os.chdir(old_cwd)

    def test_rejected_or_removed_ad_is_evicted_from_cache(self):
        for response in ['expensive', 'removed', 'redirect']:
            with self.subTest(response=response), tempfile.TemporaryDirectory() as tmp:
                old_cwd = os.getcwd()
                try:
                    os.chdir(tmp)
                    old = {'url': URL, 'title': 'Opel Corsa 2011', 'price': 1250}
                    for name in ['marktplaats_proefresultaten.json', 'marktplaats_vergelijkingen.json']:
                        Path(name).write_text(json.dumps([old]))
                    def fetch(url):
                        if '/q/' in url:
                            return '<article><a href="' + URL + '">Opel Corsa € 1250</a></article>', url, 200
                        if response == 'removed':
                            raise HTTPError(url, 404, 'Gone', {}, None)
                        return page(vehicle(price=15000)), OTHER if response == 'redirect' else url, 200
                    with patch.object(scanner, 'fetch', side_effect=fetch), patch.object(scanner.time, 'sleep') as sleep, contextlib.redirect_stdout(io.StringIO()):
                        scanner.main()
                    for name in ['marktplaats_proefresultaten.json', 'marktplaats_vergelijkingen.json']:
                        self.assertEqual(json.loads(Path(name).read_text()), [])
                    # Rejections must also respect the detail request interval.
                    self.assertGreaterEqual(sleep.call_count, 19)
                finally:
                    os.chdir(old_cwd)


class PublicSearchPriceRegressions(unittest.TestCase):
    def _scan_with_structured_card(self, price_type, cents, card):
        with tempfile.TemporaryDirectory() as tmp:
            previous = os.getcwd()
            try:
                os.chdir(tmp)
                structured = {'props': {'pageProps': {'searchRequestAndResponse': {
                    'listings': [{'vipUrl': URL, 'priceInfo': {
                        'priceType': price_type, 'priceCents': cents},
                        'sellerInformation': {'sellerName': 'Jan', 'sellerType': 'CONSUMER'},
                        'attributes': [{'key': 'constructionYear', 'value': '2011'},
                                       {'key': 'mileage', 'value': '160000'}]}]
                }}}}
                search = ('<script type="application/json">'+json.dumps(structured)+'</script>'
                          '<article><a href="'+URL+'">Opel Corsa</a>'+card+'</article>')
                listing = page(vehicle(vehicleModelDate=2011,
                    mileageFromOdometer={'value':160000,'unitCode':'KMT'},
                    description='Goed onderhouden auto. '*12))
                def fetch(url):
                    return (search if '/q/' in url else listing), url, 200
                with patch.object(scanner, 'fetch', side_effect=fetch), patch.object(scanner.time, 'sleep'), contextlib.redirect_stdout(io.StringIO()):
                    scanner.main()
                return (json.loads(Path('marktplaats_status.json').read_text()),
                        json.loads(Path('marktplaats_handmatig_controleren.json').read_text()))
            finally:
                os.chdir(previous)

    def test_partial_detail_response_keeps_candidate_in_retry_queue(self):
        with tempfile.TemporaryDirectory() as tmp:
            previous = os.getcwd()
            try:
                os.chdir(tmp)
                search = '<article><a href="'+URL+'">Opel Corsa € 1.250</a></article>'
                def fetch(url):
                    return (search if '/q/' in url else '<html>Incomplete</html>'), url, 200
                with patch.object(scanner, 'fetch', side_effect=fetch), \
                        patch.object(scanner.time, 'sleep'), \
                        contextlib.redirect_stdout(io.StringIO()):
                    scanner.main()
                checked = json.loads(Path('marktplaats_last_checked.json').read_text())
                pending = json.loads(Path('marktplaats_wachtrij.json').read_text())
                cooldown = json.loads(Path('marktplaats_cooldown.json').read_text())
                self.assertNotIn(URL, checked)
                self.assertIn(URL, cooldown)
                self.assertTrue(any(r['url'] == URL for r in pending))
            finally:
                os.chdir(previous)

    def test_ambiguous_card_uses_clean_anchor_only_for_fixed_asking_prices(self):
        for kind in ('FIXED', 'MIN_BID'):
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as tmp:
                previous = os.getcwd()
                try:
                    os.chdir(tmp)
                    structured = {'props': {'pageProps': {'searchRequestAndResponse': {
                        'listings': [{'vipUrl': URL,
                                      'priceInfo': {'priceType': kind, 'priceCents': None},
                                      'sellerInformation': {'sellerType': 'CONSUMER',
                                                            'sellerName': 'Jan'},
                                      'attributes': []}]}}}}
                    search = ('<script type="application/json">'
                              +json.dumps(structured)+'</script>'
                              +'<article><a href="'+URL+'">Opel Corsa € 1.250</a>'
                              +'<span>Extra velgen € 200</span></article>')
                    listing = page(vehicle(vehicleModelDate=2011,
                        mileageFromOdometer={'value':160000,'unitCode':'KMT'},
                        description='Goed onderhouden auto. '*12))
                    def fetch(url):
                        return (search if '/q/' in url else listing), url, 200
                    with patch.object(scanner,'fetch',side_effect=fetch), \
                            patch.object(scanner.time,'sleep'), \
                            contextlib.redirect_stdout(io.StringIO()):
                        scanner.main()
                    status = json.loads(Path('marktplaats_status.json').read_text())
                    review = json.loads(Path('marktplaats_handmatig_controleren.json').read_text())
                    if kind == 'FIXED':
                        self.assertEqual(status['price_diagnostics']['price_from_anchor_fallback'], 1)
                        self.assertEqual(review[0]['price'], 1250)
                    else:
                        self.assertEqual(status['price_diagnostics']['price_from_anchor_fallback'], 0)
                        self.assertFalse(review)
                finally:
                    os.chdir(previous)

    def test_visible_bid_labels_cannot_become_fixed_search_prices(self):
        for label in ('Bieden vanaf € 1.250', 'Plaats een bod € 1.250',
                      'Prijs op aanvraag € 1.250', 'N.O.T.K. € 1.250'):
            with self.subTest(label=label):
                self.assertIsNone(scanner.search_card_signals(label)['price'])
                status, review = self._scan_with_structured_card(None, None, label)
                self.assertEqual(status['search_cards_budget_eligible'], 0)
                self.assertEqual(review, [])
        self.assertEqual(scanner.search_card_signals(
            'Opel Corsa € 1.250 vaste prijs')['price'], 1250)

    def test_partial_fixed_price_record_preserves_unambiguous_card_price(self):
        status, review = self._scan_with_structured_card('FIXED', None, '€ 1.250,-')
        self.assertGreater(status['search_cards_budget_eligible'], 0)
        self.assertEqual(status['search_cards_missing_fixed_price'], 0)
        self.assertEqual(review[0]['price'], 1250)

    def test_bid_amount_never_becomes_fixed_asking_price(self):
        status, review = self._scan_with_structured_card('MIN_BID', 125000, '€ 1.250,-')
        self.assertEqual(status['search_cards_budget_eligible'], 0)
        self.assertEqual(status['search_cards_missing_bid_or_request'], 1)
        self.assertEqual(review, [])

    def test_financing_mentioned_as_option_does_not_hide_fixed_sale(self):
        status, review = self._scan_with_structured_card('FIXED', 125000,
                                                        '€ 1.250,- Ook lease mogelijk.')
        self.assertEqual(status['search_cards_budget_eligible'], 1)
        self.assertEqual(len(review), 1)


class DeepMarktplaatsTests(unittest.TestCase):
    def test_full_description_scope_and_location(self):
        obj = vehicle(description='Korte samenvatting van de auto')
        html = (page(obj) + '<div class="Description-module-description"><div>'
                'Goed onderhouden.<br />LET OP: versnellingsbak maakt een tikkend geluid.'
                '<ul><li>Airco</li></ul></div></div>'
                '<aside>Een andere auto is perfect</aside>'
                '<div class="SellerLocationSection-module-locationName">Almere</div>'
                '<p class="QualityMark-module-title">APK tot 8 november 2026</p>')
        data = scanner.extract_fields(scanner.parse(html), URL)
        self.assertEqual(data['description_source'], 'pagina_tekst')
        self.assertIn('tikkend geluid', data['description'])
        self.assertNotIn('andere auto', data['description'])
        self.assertEqual(data['location'], 'Almere')
        self.assertEqual(data['apk_text'], 'APK tot 8 november 2026')
        from marktplaats_market import technical_risk_signals
        self.assertIn('versnellingsbakgeluid', technical_risk_signals(data))

    def test_offer_url_binds_full_description(self):
        obj = vehicle()
        obj.pop('url')
        obj['offers']['url'] = OTHER
        html = page(obj) + '<div class="Description-module-description">Perfecte auto, lange beschrijving</div>'
        self.assertIsNone(scanner.extract_fields(scanner.parse(html), URL)['price'])
        self.assertNotEqual(scanner.extract_fields(scanner.parse(html), URL)['description_source'], 'pagina_tekst')

    def test_business_signature_overrides_schema_person(self):
        obj = vehicle(seller={'@type': 'Person', 'name': 'Jan'})
        html = page(obj) + '<div class="Description-module-description">Mooie auto.<br>Autobedrijf Voorbeeld<br>Inkoop en verkoop</div>'
        self.assertEqual(scanner.extract_fields(scanner.parse(html), URL)['seller_type'], 'business')

    def test_repaired_clutch_not_active_fault(self):
        from marktplaats_market import technical_risk_signals
        self.assertFalse(technical_risk_signals({'description': 'Koppeling vervangen in 2025, werkt goed.'}))
        self.assertIn('koppeling_defect', technical_risk_signals({'description': 'Koppeling matig'}))

    def test_active_mechanical_fault_clears_every_displayed_margin(self):
        from marktplaats_market import quality_gate
        details = {'apk_status': 'gunstig', 'mileage_km': 150000}
        comparison = {'status': 'indicatieve_vraagprijzen'}
        def assessed():
            return {'score': 85, 'reasons': [], 'missing_information': [],
                    'actionable_lead': True, 'target_profit_eur': 500,
                    'indicative_resale_eur': 3000,
                    'estimated_costs_allowance_eur': 250}
        safe = {'title': 'Opel Corsa 2011', 'price': 1000,
                'description': 'Goed onderhouden en schakelt prima'}
        with patch('car_triage.quality_gate', return_value=assessed()):
            normal = quality_gate(safe, {}, details, comparison)
        self.assertEqual(normal['gross_margin_eur'], 2000)
        self.assertEqual(normal['net_margin_before_tax_eur'], 1750)

        faulty = {**safe, 'description': 'Versnellingsbak maakt tikkend geluid'}
        with patch('car_triage.quality_gate', return_value=assessed()):
            risk = quality_gate(faulty, {}, details, comparison)
        self.assertTrue(risk['severe_technical_risk'])
        self.assertFalse(risk['actionable_lead'])
        for field in ('gross_margin_eur', 'net_margin_before_tax_eur',
                      'indicative_margin_eur', 'max_purchase_price_eur',
                      'required_negotiation_eur'):
            self.assertIsNone(risk[field], field)

    def test_market_references_are_auditable_and_deduplicated(self):
        from marktplaats_market import market_comparison
        from datetime import datetime, timezone
        candidate = {'url': URL, 'title': 'Opel Corsa 1.2 2011', 'year': 2011, 'mileage': 150000, 'price': 1200}
        rows = [{**candidate, 'url': f'https://www.marktplaats.nl/v/auto-s/opel/m{n}-corsa', 'price': 2500+n,
                 'checked_at': datetime.now(timezone.utc).isoformat(), 'price_type': 'FIXED', 'description_source': 'pagina_tekst',
                 'description': 'Goed onderhouden en correct werkende auto.'} for n in (456, 457, 458)]
        rows.append({**rows[0], 'url': rows[0]['url']+'-andere-titel'})
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/'references.json'
            path.write_text(json.dumps(rows))
            comp = market_comparison(candidate, path)
            self.assertEqual(comp['sample_size'], 3)
            self.assertEqual(len(comp['comparable_urls']), 3)
            self.assertEqual(comp['full_description_samples'], 3)
            rows[1]['description'] = 'Versnellingsbak maakt een tikkend geluid'
            path.write_text(json.dumps(rows))
            self.assertEqual(market_comparison(candidate, path)['sample_size'], 2)

    def test_expired_apk_not_positive_claim(self):
        details = scanner.marktplaats_checks({'title': 'Opel Corsa', 'apk_text': 'APK tot 7 juni 2000'})
        self.assertEqual(details['apk_status'], 'ongunstig')
        self.assertEqual(details['apk_expiry_date'], '2000-06-07')

    def test_archive_upgrade_never_bypasses_cooldown(self):
        from datetime import datetime, timezone
        old = {'url': URL, 'price': 1000, 'title': 'Opel Corsa 2011', 'year': 2011, 'mileage': 150000,
               'checked_at': datetime.now(timezone.utc).isoformat()}
        rating = {'indicative_margin_eur': 900, 'severe_technical_risk': False}
        with patch.object(scanner, 'market_comparison', return_value={}), patch.object(scanner, 'quality_gate', return_value=rating):
            now = datetime.now(timezone.utc).timestamp()
            self.assertEqual(scanner.archive_research_links([old], {}, {URL: now+3600}, now), [])
            self.assertEqual(scanner.archive_research_links([old], {}, {}, now), [URL])
            old['extraction_version'] = 3
            self.assertEqual(scanner.archive_research_links([old], {}, {}, now), [])


    def test_dealer_status_survives_rescoring(self):
        row = {'seller_type': 'business', 'seller_name': 'Example Cars'}
        row.update(scanner.seller_priority(row, row))
        self.assertEqual(row['seller_type'], 'handelaar')
        row.update(scanner.seller_priority(row, row))
        self.assertEqual(row['seller_type'], 'handelaar')
        self.assertFalse(row['seller_type_verified'])

class VariantRegressionTests(unittest.TestCase):
    def test_previously_unidentified_stock_and_similar_variants(self):
        def identify(brand,title):
            return scanner.market_identity(dict(url=URL.replace('/opel/','/'+brand+'/'),title=title))
        for brand,title,model in [
            ('peugeot','Peugeot 308 1.6 VTi','308'),('peugeot','Peugeot 3008','3008'),
            ('peugeot','Peugeot 206cc 1.6','206'),('peugeot','Peugeot 308 SW','308'),
            ('opel','Opel Zafira B 1.8','zafira'),('opel','Opel Zafira Tourer','zafira tourer'),
            ('volkswagen','Volkswagen up! 1.0','up'),('volkswagen','VW Move Up!','up'),
            ('volkswagen','Volkswagen e-up!','e-up'),('volkswagen','Up! 1.0','up'),
            ('volkswagen','Volkswagen Golf onderhoud up-to-date','golf'),
            ('volkswagen','Volkswagen up to date',None),('opel','Opel 308 pk',None),
            ('peugeot','Peugeot bouwjaar 2008',None)]:
            with self.subTest(title=title):
                self.assertEqual(identify(brand,title)['model'],model)
        self.assertEqual(identify('peugeot','Peugeot 206cc')['body'],'cabrio')
        self.assertEqual(identify('peugeot','Peugeot 307sw')['body'],'wagon')
        self.assertNotEqual(identify('peugeot','Peugeot 206 CC')['performance_variant'],
                            identify('peugeot','Peugeot 206')['performance_variant'])

    def test_coupe_cabrio_does_not_borrow_prices_from_generic_peugeot(self):
        from marktplaats_market import market_comparison
        base=dict(title='Peugeot 206 1.6',price=2100,price_type='FIXED',
                  mileage_km=130000,year=2006,checked_at=datetime.now(timezone.utc).isoformat())
        url=URL.replace('/opel/', '/peugeot/')
        rows=[dict(base,url=url.replace('m123','m'+str(i))) for i in range(33001,33004)]
        with tempfile.TemporaryDirectory() as tmp:
            archive=Path(tmp)/'archive.json'
            archive.write_text(json.dumps(rows))
            ordinary=market_comparison(dict(base,url=url),archive)
            cabrio=market_comparison(dict(base,url=url,title='Peugeot 206cc 1.6'),archive)
        self.assertEqual(ordinary['sample_size'],3)
        self.assertEqual(cabrio['sample_size'],0)
        self.assertEqual(cabrio['excluded_variant_conflicts'],3)
        self.assertNotIn('median_asking_price_eur',cabrio)


    def test_each_preferred_model_has_its_own_comparison_identity(self):
        from marktplaats_market import identity
        for brand,models in scanner.PRIVATE_MODELS.items():
            for model in models:
                with self.subTest(brand=brand,model=model):
                    row={'title':brand+' '+model+' 2010','url':URL.replace('/opel/','/'+brand+'/')}
                    self.assertEqual(identity(row)['model'],model)
        for title, model in [('Renault Mégane','megane'),('Renault Scénic','scenic'),
                             ('Renault Grand Scénic','grand scenic'),('Toyota Corolla Verso','corolla verso'),
                             ('Toyota Verso-S','verso s'),('Toyota Yaris Verso','yaris verso')]:
            self.assertEqual(identity({'title':title})['model'],model)
        self.assertNotEqual(identity({'title':'Opel Corsa 1200 cc'})['body'],'cabrio')
        self.assertEqual(identity({'title':'Peugeot 206 CC'})['body'],'cabrio')

    def test_distance_proxy_never_overrides_an_almere_journey(self):
        from marktplaats_market import quality_gate
        details={'distance_from_dronten':'waarschijnlijk_binnen_100km_controleren'}
        for minutes,valid in [(None,False),(True,False),(91,False),(90,True)]:
            with patch('car_triage.quality_gate',return_value={'actionable_lead':True,
                    'missing_information':['afstand'],'reasons':[]}) as source:
                out=quality_gate({'title':'Opel Corsa','price':1500,'driving_minutes_from_almere':minutes},
                                 {},details,{})
            self.assertEqual(out['actionable_lead'],valid)
            self.assertEqual(source.call_args.args[2]['distance_from_dronten']=='onbekend',not valid)
        self.assertEqual(details['distance_from_dronten'],'waarschijnlijk_binnen_100km_controleren')

    def test_hidden_engine_and_robot_transmission(self):
        from marktplaats_market import identity
        self.assertEqual(identity({'title': 'Suzuki Swift 2005', 'description': 'Swift 1.3 benzine'})['engine_l'], '1.3')
        self.assertEqual(identity({'title': 'Toyota Aygo 1.0 MMT'})['transmission'], 'automaat')
        self.assertEqual(identity({'title': 'Fiat 500 Abarth'})['performance_variant'], 'abarth')

    def test_golf_r_line_is_not_a_golf_r(self):
        from marktplaats_market import identity
        base = {'url': URL.replace('/opel/', '/volkswagen/')}
        self.assertEqual(identity({**base, 'title': 'Golf VII R-Line 2.0'})[
            'performance_variant'], 'standard')
        self.assertEqual(identity({**base, 'title': 'Golf 7 R 2.0'})[
            'performance_variant'], 'golf_r')

    def test_market_ignores_unavailable_ads_and_expensive_golf_trims(self):
        from marktplaats_market import market_comparison
        item = {'url': URL.replace('/opel/', '/volkswagen/'),
                'title': 'Volkswagen Golf 2.0', 'year': 2011,
                'mileage': 150000, 'price': 1800}
        now = datetime.now(timezone.utc).isoformat()
        rows = []
        for n, (trim, price, unavailable) in enumerate((
                ('', 2400, False), ('', 2600, False), ('R-Line', 2800, False),
                ('GTI', 7300, False), ('GTD', 5200, False), ('', 4800, True)), 1200):
            rows.append({**item, 'url': item['url'].replace('m123-', f'm{n}-'),
                         'title': f'Volkswagen Golf 2.0 {trim}',
                         'price': price, 'price_type': 'FIXED',
                         'checked_at': now, 'unavailable': unavailable})
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'refs.json'
            path.write_text(json.dumps(rows))
            comparison = market_comparison(item, path)
        self.assertEqual(comparison['status'], 'indicatieve_vraagprijzen')
        self.assertEqual(comparison['sample_size'], 3)
        self.assertEqual(comparison['median_asking_price_eur'], 2600)
        self.assertEqual(comparison['excluded_variant_conflicts'], 2)

    def test_unknown_engine_must_not_mix_different_variants(self):
        from marktplaats_market import market_comparison
        from datetime import datetime, timezone
        item = {'url': 'https://www.marktplaats.nl/v/auto-s/fiat/m123-500', 'title': 'Fiat 500', 'price': 2000, 'year': 2010, 'mileage': 150000}
        rows = [{**item, 'url': f'https://www.marktplaats.nl/v/auto-s/fiat/m{n}-500',
                 'title': title, 'price': 4000, 'price_type': 'FIXED', 'checked_at': datetime.now(timezone.utc).isoformat()}
                for n, title in [(456, 'Fiat 500 1.2'), (457, 'Fiat 500 0.9 Twinair'), (458, 'Fiat 500 1.2')]]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/'refs.json'
            path.write_text(json.dumps(rows))
            self.assertEqual(market_comparison(item, path)['status'], 'onvoldoende_variantgegevens')
            rows[1]['title'] = 'Fiat 500 1.4 Abarth'
            path.write_text(json.dumps(rows))
            self.assertEqual(market_comparison(item, path)['sample_size'], 2)

if __name__ == '__main__':
    unittest.main()



class FreshDiscoveryRegressionTests(unittest.TestCase):
    """Offline: prefer genuinely new purchase prospects over repeated old ads."""

    def test_second_page_old_affordable_stock_never_outscores_new_leads(self):
        urls = ['toyota aygo', 'opel corsa', 'renault clio',
                'peugeot 107', 'volkswagen polo', 'ford fiesta']
        history = [{
            urls[0]: {'http_status': 200, 'unique_cards_seen': 50,
                      'affordable_private_cards': 50,
                      'unseen_affordable_private_cards': 0},
            urls[1]: {'http_status': 200, 'unique_cards_seen': 20,
                      'affordable_private_cards': 5,
                      'unseen_affordable_private_cards': 4},
        }]
        chosen = scanner.select_second_page_queries(urls, history, page_limit=2)
        self.assertIn(1, chosen)
        self.assertEqual(len(chosen), 2)

    def test_real_page_two_yield_matters_more_than_stale_page_one(self):
        queries = ['opel corsa', 'renault clio', 'peugeot 107',
                   'fiat panda', 'seat ibiza', 'toyota aygo']
        history = [{
            queries[0]: {'http_status': 200, 'unique_cards_seen': 70,
                         'affordable_private_cards': 65,
                         'unseen_affordable_private_cards': 0,
                         'second_page_unique_listing_cards': 25,
                         'second_page_unseen_affordable_cards': 0},
            queries[1]: {'http_status': 200, 'unique_cards_seen': 20,
                         'affordable_private_cards': 6,
                         'unseen_affordable_private_cards': 2,
                         'second_page_unique_listing_cards': 12,
                         'second_page_unseen_affordable_cards': 4},
        }]
        self.assertIn(1, scanner.select_second_page_queries(
            queries, history, page_limit=2))

    def test_bad_query_metrics_cannot_win_page_two_slots(self):
        queries = ['opel corsa', 'renault clio', 'peugeot 107',
                   'fiat panda', 'seat ibiza', 'toyota aygo']
        history = [{
            queries[0]: {'http_status': 200, 'unique_cards_seen': 4,
                         'affordable_private_cards': 4000,
                         'unseen_affordable_private_cards': 100,
                         'second_page_unique_listing_cards': True,
                         'second_page_unseen_affordable_cards': 99},
            queries[1]: {'http_status': 200, 'unique_cards_seen': 10,
                         'affordable_private_cards': 5,
                         'unseen_affordable_private_cards': 2},
        }]
        result = scanner.select_second_page_queries(
            queries, history, page_limit=2)
        self.assertEqual(len(result), 2)
        self.assertIn(1, result)

    def test_all_saturated_keyword_variants_rotate_instead_of_stale_base(self):
        base = 'opel corsa'
        def saturated():
            return {'http_status': 200, 'unique_cards_seen': 20,
                    'affordable_private_cards': 20,
                    'unseen_affordable_private_cards': 0}
        history = [
            {q: saturated() for q in [base] + [
                base + ' ' + term for term in scanner.DISCOVERY_TERMS]}
            for _ in range(2)]
        first = scanner.choose_motivated_query(base, history, rotation=1)
        second = scanner.choose_motivated_query(base, history, rotation=2)
        self.assertNotEqual(first, base)
        self.assertNotEqual(second, base)
        self.assertNotEqual(first, second)
        self.assertEqual(
            scanner.choose_motivated_query(base, history, rotation=4), base)

    def test_untyped_visible_fixed_price_can_get_comparable_based_detail_priority(self):
        from unittest.mock import patch
        fact = {'price_type': None, 'price': None,
                'title': 'Opel Corsa 1.2 2014',
                'seller_type': 'particulier',
                'year': 2014, 'mileage_km': 135000}
        comparison = {'status': 'indicatieve_vraagprijzen',
                      'sample_size': 5, 'high_price_dispersion': False,
                      'median_asking_price_eur': 2800}
        with patch.object(scanner, 'market_comparison',
                          return_value=comparison) as lookup:
            rank = scanner.search_card_market_gap_rank(
                URL, fact, 'Opel Corsa 2014 135.000 km € 1.000')
            self.assertEqual(rank, -5)
            self.assertEqual(lookup.call_count, 1)
            self.assertEqual(lookup.call_args.args[0]['price'], 1000)
            for label, changed in (
                ('Bieden vanaf € 1.000', {}),
                ('€ 1.000 per maand', {}),
                ('Opel Corsa € 1.000 of € 2.000', {}),
                ('Opel Corsa € 1.000', {'price': 1700}),
                ('Opel Corsa € 1.000', {'price_type': 'MIN_BID'}),
                ('Opel Corsa € 1.000', {'year': 2007}),
                ('Opel Corsa € 1.000', {'mileage_km': 340000}),
                ('Opel Corsa € 1.000', {'seller_type': 'handelaar'}),
            ):
                with self.subTest(label=label, changed=changed):
                    self.assertIsNone(scanner.search_card_market_gap_rank(
                        URL, {**fact, **changed}, label))
            self.assertEqual(lookup.call_count, 1)
        # The score controls request order only: untyped hints cannot be
        # exported as confirmed FIXED asking prices.
        from hunter_pro_export import candidate
        self.assertIsNone(candidate({
            'url':URL, 'price_type':None, 'price':1000,
            'seller_type':'particulier',
            'checked_at':datetime.now(timezone.utc).isoformat()}))

    def test_missing_structured_fixed_price_can_rank_by_observed_card_hint(self):
        from unittest.mock import patch
        fact = {'price_type': 'FIXED', 'price': None,
                'title': 'Opel Corsa 1.2 2011', 'seller_type': 'particulier',
                'year': 2011, 'mileage_km': 150000}
        comparison = {'status': 'indicatieve_vraagprijzen',
                      'sample_size': 5, 'high_price_dispersion': False,
                      'median_asking_price_eur': 2800}
        with patch.object(scanner, 'market_comparison', return_value=comparison) as compare:
            rank = scanner.search_card_market_gap_rank(
                URL, fact, 'Opel Corsa 2011 150.000 km € 1.000')
            self.assertEqual(rank, -5)
            self.assertEqual(compare.call_count, 1)
            self.assertEqual(compare.call_args.args[0]['price'], 1000)
            # Bid floors must never be interpreted as fixed asking prices.
            self.assertIsNone(scanner.search_card_market_gap_rank(
                URL, {**fact, 'price_type': 'MIN_BID'},
                'Opel Corsa 2011 150.000 km € 1.000'))
            self.assertEqual(compare.call_count, 1)



class FreshYieldAndPendingQueueTests(unittest.TestCase):
    """Guard new-to-Hunter lead discovery without any marketplace requests."""

    def test_historical_old_affordable_stock_no_longer_looks_like_new_deals(self):
        old = {'http_status': 200, 'unique_cards_seen': 80,
               'affordable_private_cards': 70,
               'unseen_affordable_private_cards': 0,
               'details_assessed': 60, 'quality_leads': 50}
        fresh = {'http_status': 200, 'unique_cards_seen': 20,
                 'affordable_private_cards': 7,
                 'unseen_affordable_private_cards': 5,
                 'details_assessed': 3, 'quality_leads': 0}
        history = [{'opel corsa': old, 'toyota aygo': fresh}]
        self.assertEqual(scanner.historical_affordable_query_yield(
            'opel corsa', history), 0)
        self.assertGreater(scanner.historical_affordable_query_yield(
            'toyota aygo', history), 0)
        self.assertEqual(scanner.historical_exact_query_yield(
            'opel corsa', history), 0)
        self.assertGreater(scanner.historical_exact_query_yield(
            'toyota aygo', history), 0)

    def test_invalid_fresh_yield_counters_do_not_steer_search_planning(self):
        invalid = [
            {'http_status': 200, 'unique_cards_seen': True,
             'affordable_private_cards': 1, 'unseen_affordable_private_cards': 1},
            {'http_status': 200, 'unique_cards_seen': 4,
             'affordable_private_cards': 400, 'unseen_affordable_private_cards': 300},
            {'http_status': 200, 'unique_cards_seen': 20,
             'affordable_private_cards': -1, 'unseen_affordable_private_cards': 0},
            {'http_status': 200, 'unique_cards_seen': 20,
             'affordable_private_cards': 4, 'unseen_affordable_private_cards': 5},
            {'http_status': 503, 'unique_cards_seen': 20,
             'affordable_private_cards': 4, 'unseen_affordable_private_cards': 4},
            {'http_status': 200, 'unique_cards_seen': 20,
             'affordable_private_cards': 4,
             'unseen_affordable_private_cards': '10000'},
        ]
        for record in invalid:
            with self.subTest(record=record):
                history = [{'opel corsa': record}]
                self.assertIsNone(scanner.historical_affordable_query_yield(
                    'opel corsa', history))
                self.assertIsNone(scanner.historical_exact_query_yield(
                    'opel corsa', history))
                self.assertFalse(scanner.recently_saturated_search(
                    'opel corsa', history))
                self.assertIsNone(scanner.recent_fresh_search_yield(
                    'opel corsa', history))

    def test_recent_fresh_signals_beat_old_stale_popularity(self):
        old = {'http_status': 200, 'unique_cards_seen': 70,
               'affordable_private_cards': 60,
               'unseen_affordable_private_cards': 0}
        fresh = {'http_status': 200, 'unique_cards_seen': 20,
                 'affordable_private_cards': 5,
                 'unseen_affordable_private_cards': 4}
        history = [{'opel corsa': fresh}, {'opel corsa': old},
                   {'opel corsa': old}, {'opel corsa': old},
                   {'opel corsa': old}]
        self.assertEqual(scanner.historical_exact_query_yield(
            'opel corsa', history), 0)
        self.assertTrue(scanner.recently_saturated_search(
            'opel corsa', history))
        self.assertEqual(scanner.recent_fresh_search_yield(
            'opel corsa', history), 0)

    def test_full_pending_queue_retains_new_cars_before_old_same_priority(self):
        from datetime import datetime, timedelta, timezone
        now = datetime(2026, 11, 6, 9, 0, tzinfo=timezone.utc)
        old_at = (now - timedelta(hours=20)).isoformat()
        old = [f'https://www.marktplaats.nl/v/auto-s/opel/m{900000+i}-corsa'
               for i in range(1050)]
        new = [f'https://www.marktplaats.nl/v/auto-s/opel/m{920000+i}-corsa'
               for i in range(30)]
        previous = {
            url: {'discovered_at': old_at, 'first_discovered_at': old_at,
                  'facts': {'price_type': 'FIXED', 'price': 1200,
                            'seller_type': 'particulier'}}
            for url in old}
        facts = {url: {'price_type': 'FIXED', 'price': 1200,
                       'seller_type': 'particulier'} for url in old + new}
        priorities = {url: (0, 1200) for url in old + new}
        output = scanner.prepare_pending_rows(
            old + new, previous, facts, priorities, {}, set(),
            {scanner.listing_id(u) for u in new}, now, limit=1000)
        kept = {item['url'] for item in output}
        self.assertEqual(len(kept), 1000)
        self.assertTrue(set(new).issubset(kept))
        self.assertEqual(len(kept & set(old)), 970)

    def test_refresh_of_old_slug_does_not_erase_new_car_under_queue_cap(self):
        from datetime import datetime, timedelta, timezone
        now = datetime(2026, 11, 6, 9, 0, tzinfo=timezone.utc)
        old_at = (now - timedelta(hours=20)).isoformat()
        old_url = 'https://www.marktplaats.nl/v/auto-s/opel/m901000-oude-slug'
        new_slug = 'https://www.marktplaats.nl/v/auto-s/opel/m901000-nieuwe-slug'
        fresh_url = 'https://www.marktplaats.nl/v/auto-s/opel/m901001-nieuwe-auto'
        pending = {old_url: {'discovered_at': old_at,
                             'first_discovered_at': old_at,
                             'facts': {'price_type': 'FIXED', 'price': 900}}}
        fact = {'price_type': 'FIXED', 'price': 900}
        result = scanner.prepare_pending_rows(
            [old_url, new_slug, fresh_url], pending,
            {new_slug: fact, fresh_url: fact},
            {new_slug: (0, 900), fresh_url: (0, 900)},
            {}, set(), {scanner.listing_id(new_slug),
                         scanner.listing_id(fresh_url)}, now, limit=1)
        self.assertEqual([row['url'] for row in result], [fresh_url])
        self.assertNotIn(old_url, [row['url'] for row in result])

    def test_invalid_future_first_seen_does_not_win_queue_priority(self):
        from datetime import datetime, timezone
        now = datetime(2026, 11, 6, 9, 0, tzinfo=timezone.utc)
        future = 'https://www.marktplaats.nl/v/auto-s/opel/m990001-corsa'
        valid = 'https://www.marktplaats.nl/v/auto-s/opel/m990002-corsa'
        pending = {future: {'discovered_at': now.isoformat(),
                            'first_discovered_at': '2999-01-01T00:00:00+00:00'}}
        result = scanner.prepare_pending_rows(
            [future, valid], pending, {},
            {future: (0, 1000), valid: (0, 1000)},
            {}, set(), {scanner.listing_id(valid)}, now, limit=1)
        self.assertEqual(result[0]['url'], valid)

class AcquisitionRecoveryTests(unittest.TestCase):
    def test_rotate_private_models_even_when_scheduler_skips_four_windows(self):
        queries = ['protected'] + ['query'+str(i) for i in range(27)]
        previous = dict(scan_health='ok', detail_pages_attempted=57,
                        fixed_private_candidates=18, new_deliveries_acknowledged=4)
        def plan(slot):
            result = scanner.private_discovery_search_plan(queries,previous,['protected'],slot)
            self.assertEqual(len(set(result)),28)
            self.assertIn('protected',result)
            return set(result) & set(scanner.PRIVATE_MODEL_SEARCHES)
        first = plan(0)
        self.assertEqual(len(first),5)
        previous['query_metrics_history'] = [{k:dict(http_status=200,unique_cards_seen=20,
            affordable_private_cards=3,unseen_affordable_private_cards=0) for k in first}]
        self.assertTrue(first.isdisjoint(plan(4)))
        previous['new_deliveries_acknowledged'] = 50
        self.assertFalse(plan(8))

    def test_more_depth_only_when_rendered_and_previous_page_dry(self):
        term = 'particulier opel corsa'
        html = ''.join(f'<a class="hz-PaginationLink" aria-label="Pagina {p}">{p}</a>' for p in (2,3,4))
        previous = dict(http_status=200, second_page_unique_listing_cards=20,
                        second_page_unseen_affordable_cards=1)
        def depth(p, **changes):
            return scanner.private_followup_page(term,scanner.parse(html),
                [{term:{**previous,'followup_page':p,**changes}}])
        self.assertEqual(depth(2), (3,scanner.public_search_url(term)+'p/3/'))
        self.assertEqual(depth(3)[0],4)
        self.assertEqual(depth(4)[0],2)
        self.assertEqual(depth(2,second_page_unseen_affordable_cards=5)[0],2)
        self.assertEqual(depth(2,second_page_unseen_affordable_cards=True)[0],2)
        html = html.replace('aria-label="Pagina 3"','aria-label="Pagina 3" aria-disabled="true"')
        self.assertEqual(depth(2)[0],2)
        self.assertIsNone(scanner.private_followup_page(term,scanner.parse(''),[]))

    def test_first_page_only_does_not_erase_the_latest_measured_followup(self):
        term = 'particulier opel corsa'
        html = ''.join(f'<a class="hz-PaginationLink" aria-label="Pagina {p}">{p}</a>' for p in (2, 3, 4))
        page = scanner.parse(html)
        def record(depth, fresh):
            return {term: dict(http_status=200, followup_page=depth,
                         second_page_unique_listing_cards=20, second_page_unseen_affordable_cards=fresh)}
        first = {term: dict(http_status=200, unique_cards_seen=18,
                            affordable_private_cards=3, unseen_affordable_private_cards=1)}
        def selected(*history):
            return scanner.private_followup_page(term, page, list(history))
        self.assertEqual(selected(record(2, 1), first, first),
                         (3, scanner.public_search_url(term)+'p/3/'))
        self.assertEqual(selected(record(3, 0), first)[0], 4)
        self.assertEqual(selected(record(2, 0), record(2, 6), first)[0], 2)
        self.assertEqual(selected(record(2, 1), record(3, True), first)[0], 2)
        self.assertEqual(selected(record(2, 1), *([first] * 7))[0], 2)
        self.assertEqual(selected(record(4, 0), first)[0], 2)
        self.assertEqual(selected(first)[0], 2)
        disabled = scanner.parse(html.replace('aria-label="Pagina 3"',
                                              'aria-label="Pagina 3" aria-disabled="true"'))
        self.assertEqual(scanner.private_followup_page(term, disabled, [record(2, 1), first])[0], 2)
        self.assertIsNone(scanner.private_followup_page(term, scanner.parse(''), [record(2, 1), first]))
        self.assertIsNone(scanner.private_followup_page("opel corsa", page, [record(2, 1), first]))

    def test_only_explicit_detail_reservation_is_withdrawal_evidence(self):
        for flag in (True, False, None, 'false', 'true', 1, [], {}):
            with self.subTest(flag=flag), patch.object(scanner, 'public_listing_config',
                    return_value={'isReserved':flag, 'priceInfo':{'priceType':'FIXED','priceCents':145000}}):
                row = scanner.extract_fields(scanner.parse(page(vehicle())), URL)
                self.assertIs(row['reserved'], flag is True)
                self.assertIs(row.get('reservation_uncertain',False),
                              flag is not None and type(flag) is not bool)

    def test_sold_card_invalidates_cache_even_after_slug_change(self):
        for flag in ('isSold','isExpired','isDeleted'):
            listing = {'vipUrl':URL,flag:True,'priceInfo':{'priceType':'FIXED','priceCents':145000}}
            source = {'props':{'pageProps':{'searchRequestAndResponse':{'listings':[listing]}}}}
            facts = scanner.search_page_records([json.dumps(source)])
            self.assertEqual(scanner.detail_research_category(URL,facts),'clear_risk')
            self.assertEqual(scanner.prune_superseded_cached_reviews(
                [{'url':URL+'-old','price':1450}],facts),([],1))

    def test_budget_and_profit_cannot_be_weakened_by_stale_settings(self):
        from marktplaats_market import minimum_profit
        self.assertEqual(scanner.configured_max_buy_price('11999'),3000)
        with patch.dict(os.environ, {'MARKTPLAATS_MIN_PROFIT_EUR':'250'}):
            self.assertEqual(minimum_profit(),500)

class FocusedAcquisitionTests(unittest.TestCase):
    def test_cold_and_partial_scans_keep_bounded_private_coverage(self):
        queries = ['q'+str(i) for i in range(28)]
        for previous in ({}, dict(scan_health='partial_errors', blocked_this_run=False,
                global_backoff_active=False, search_pages_requested=20, detail_pages_attempted=50,
                requests_attempted_total=70, search_errors=0, detail_errors=1, candidate_count=5)):
            plan = scanner.acquisition_plan(queries, previous, queries[-2:], 4)
            self.assertEqual(len(set(plan)), 28)
            self.assertEqual(plan[-2:], queries[-2:])
            self.assertTrue(scanner.PRIVATE_BRAND_SEARCHES.keys() <= set(plan))
            self.assertEqual(len(scanner.PRIVATE_MODEL_SEARCHES.keys() & set(plan)), 5)
            followups = scanner.select_second_page_queries(plan, [])
            self.assertEqual(len(followups),10)
            self.assertGreaterEqual(sum(plan[i] in scanner.PRIVATE_SEARCH_URLS for i in followups),9)
        self.assertEqual(scanner.acquisition_plan(queries, {'blocked_this_run':True}, [], 1),queries)

    def test_intermittent_starts_do_not_repeat_dry_years(self):
        queries = ['q'+str(i) for i in range(28)]
        status = dict(scan_health='ok', detail_pages_attempted=57, fixed_private_candidates=18,
                      new_deliveries_acknowledged=4)
        years = set(scanner.acquisition_plan(queries,status,[],0)) & scanner.PRIVATE_YEAR_SEARCHES.keys()
        status['query_metrics'] = {k:dict(http_status=200,unique_cards_seen=30,
              affordable_private_cards=3,unseen_affordable_private_cards=0) for k in years}
        self.assertTrue(years.isdisjoint(scanner.acquisition_plan(queries,status,[],4)))

    def test_foreign_currency_and_withdrawals_survive_page_join(self):
        row = dict(vipUrl=URL, priceInfo=dict(priceType='FIXED',priceCents=120000,currencyCode='USD'))
        def data(rows):
            return json.dumps({'props':{'pageProps':{'searchRequestAndResponse':{'listings':rows}}}})
        self.assertIsNone(scanner.search_page_records([data([row])])[URL]['price'])
        self.assertTrue(scanner.search_page_records([data([{**row,'isSold':True}]),data([row])])[URL]['unavailable'])
        cfg = {'listing':{'itemId':'m123','priceInfo':row['priceInfo']}}
        html = page(vehicle())+'<script>window.__CONFIG__ = '+json.dumps(cfg)+'</script>'
        self.assertIsNone(scanner.extract_fields(scanner.parse(html),URL)['price'])

    def test_only_marketplace_listing_redirects(self):
        from urllib.request import Request
        redirect = scanner.MarketplaceRedirects().redirect_request
        for dest in ['https://example.org/',scanner.BASE+'/account/login.html','http://www.marktplaats.nl/q/test/']:
            with self.assertRaises(HTTPError):
                redirect(Request(URL),None,302,'',{},dest)
        self.assertEqual(redirect(Request(URL),None,301,'',{},OTHER).full_url,OTHER)

class PublicSellerEvidenceTests(unittest.TestCase):
    def test_consumer_account_with_independent_dealer_signals(self):
        from marktplaats_data import seller_evidence
        for fields in ({"seller_name":"Car Store Voorbeeld"},
                       {"seller_name":"CarSales Test"},
                       {"description":"Wij zijn uitsluitend op afspraak geopend. Inruil bij Voorbeeld is mogelijk."},
                       {"description":"Inruil mogelijk. Typefouten en eventuele wijzigingen voorbehouden."}):
            self.assertEqual(seller_evidence({"seller_platform_type":"CONSUMER",**fields})["seller_type"],"handelaar")

    def test_trade_in_or_reference_to_seller_garage_alone_is_insufficient(self):
        from marktplaats_data import seller_evidence
        for description in ("Inruil mogelijk voor een andere auto.", "Onderhouden bij Car Store. Bonnen aanwezig.",
                            "Wij zijn de tweede eigenaar. Auto is goed onderhouden."):
            self.assertEqual(seller_evidence({"seller_platform_type":"CONSUMER","description":description})["seller_type"],"particulier")

class PrivateEvidenceOrderTests(unittest.TestCase):
    def test_cold_year_searches_rotate_and_preserve_every_valuation_slot(self):
        queries=["q"+str(n) for n in range(28)]
        protected=queries[:4]
        active=scanner.acquisition_plan(queries,{},protected,3)
        following=scanner.acquisition_plan(queries,{},protected,4)
        self.assertEqual(active[:4],protected)
        self.assertEqual(len(set(active)),28)
        self.assertEqual(len(set(active)-scanner.PRIVATE_SEARCH_URLS.keys()),8)
        years=scanner.PRIVATE_YEAR_SEARCHES.keys() & set(active)
        self.assertEqual(len(years),10)
        self.assertTrue(years.isdisjoint(following))
        self.assertEqual(scanner.acquisition_plan(queries,{},queries,0),queries)
        self.assertEqual(scanner.acquisition_plan(queries[:8],{},[],0),queries[:8])

    def test_complete_detail_evidence_precedes_unknown_odometer_without_inventing_km(self):
        missing, known, incomplete = [URL.replace("m123","m"+str(i)) for i in range(4001,4004)]
        facts={url:dict(price=1600,price_type="FIXED",seller_type="particulier",year="2011")
               for url in (missing, known, incomplete)}
        facts[known]["mileage_km"]="179000"
        facts[incomplete].update(year=None,mileage_km="120000")
        with patch.object(scanner,"select_diverse_detail_links",return_value=[known,incomplete]):
            selected,_=scanner.prioritize_undelivered_purchase_details(
                 [missing],[[missing,known,incomplete]],{},{},1000,facts,set(),3)
        self.assertEqual(selected,[known,incomplete,missing])
        self.assertNotIn("mileage_km",facts[missing])

class BudgetRotationTests(unittest.TestCase):
    def test_thin_local_scan_reuses_only_idle_requests_for_other_models(self):
        # Aggregate shape of a 46-page, 50-detail production scan.
        plan=list(scanner.PRIVATE_YEAR_SEARCHES)[:20]+['ordinary '+str(i) for i in range(8)]
        prior={q:dict(http_status=200,unique_cards_seen=30,affordable_private_cards=3,
                     unseen_affordable_private_cards=int(i<3)) for i,q in enumerate(plan)}
        state=dict(scan_health='ok', radius_km=60, new_deliveries_acknowledged=2,
                   search_pages_requested=46, detail_pages_attempted=50,
                   requests_attempted_total=96,query_metrics=prior)
        def pick(**changes):
            return scanner.spare_private_searches(plan,{**state,**changes},[prior],0,0)
        extra=pick()
        self.assertEqual(len(set(extra)),16)
        self.assertEqual(len({t.split()[1] for t in extra if t in scanner.PRIVATE_ENGINE_SEARCHES}),5)
        self.assertTrue(set(extra).isdisjoint(plan))
        self.assertTrue(all(scanner.public_search_url(t).startswith(scanner.BASE+'/l/auto-s/') for t in extra))
        self.assertEqual(len(pick(radius_km=None)),8)
        self.assertFalse(pick(blocked_this_run=True))
        self.assertFalse(pick(new_deliveries_acknowledged=50))
        self.assertFalse(pick(search_errors=1))
        self.assertFalse(scanner.continue_spare_searches(prior,0,55,previous_details=50,extra_done=15))
        self.assertTrue(scanner.continue_spare_searches(prior,0,54,previous_details=50,extra_done=15))
        self.assertTrue(pick(search_pages_requested=54,requests_attempted_total=104))
        self.assertFalse(pick(search_pages_requested=56,requests_attempted_total=106))

    def test_saturated_primary_queries_use_spare_model_year_slots_without_retries(self):
        def row(n):
            return dict(http_status=200,unique_cards_seen=30,affordable_private_cards=8,
                        unseen_affordable_private_cards=n)
        # Reproduce 36+65 requests with only two eligible unused base terms.
        primary = list(scanner.BUDGET_SEARCHES)+list(scanner.PRIVATE_MODEL_SEARCHES)+list(scanner.PRIVATE_YEAR_SEARCHES)
        plan=primary[:20]+['ordinary '+str(i) for i in range(8)]
        prior={q:row(int(i<17)) for i,q in enumerate(plan)}
        status=dict(scan_health='ok',detail_pages_attempted=65,new_deliveries_acknowledged=11,
                    requests_attempted_total=101,search_pages_requested=36,query_metrics=prior)
        dry=[{q:row(0) for q in primary[i:min(i+20,len(primary)-2)]}
             for i in range(20,len(primary)-2,20)]
        def pick(slot=0,history=(),**changes):
            return scanner.spare_private_searches(plan,{**status,**changes},dry+list(history)+[prior],slot,0)
        terms=pick()
        self.assertEqual(len(set(terms)),8)
        self.assertEqual(set(terms[:2]),set(primary[-2:]))
        self.assertTrue(set(terms[2:]) <= set(scanner.PRIVATE_MODEL_YEARS))
        self.assertEqual(len({t.split()[1] for t in terms[2:]}),5)
        for term in terms[2:]:
            _,brand,model,year=term.split()
            self.assertIn(brand,scanner.PRIVATE_MODELS)
            self.assertEqual(scanner.public_search_url(term),
                             scanner.PRIVATE_BRAND_SEARCHES['particulier '+brand]+'q/'+model+'+'+year+'/')
        self.assertEqual(pick(),terms)
        self.assertNotEqual(pick(slot=10),terms)
        proven = {t:dict(row(3),fresh_priced_private_with_km=1) for t in terms[2:]}
        self.assertEqual(pick(history=[proven])[:2],terms[:2])
        self.assertTrue(set(pick(history=[{t:row(0) for t in terms[2:]}])).isdisjoint(terms[2:]))
        self.assertEqual(pick(blocked_this_run=True),[])
        self.assertEqual(pick(global_backoff_active=True),[])
        self.assertEqual(pick(detail_errors=1),[])
        self.assertEqual(pick(new_deliveries_acknowledged=50),[])
        self.assertEqual(len(pick(requests_attempted_total=139,detail_pages_attempted=103)),2)
        self.assertFalse(scanner.continue_spare_searches(prior,1,37,previous_details=65))
        self.assertFalse(scanner.continue_spare_searches(prior,0,55,previous_details=65))

    def test_idle_capacity_after_two_thin_night_rounds_explores_other_private_models(self):
        def row(n):
            return dict(http_status=200,unique_cards_seen=30,affordable_private_cards=8,
                        unseen_affordable_private_cards=n)
        # Reproduce the aggregate yield of the two night runs. Fixtures only.
        budget=list(scanner.BUDGET_SEARCHES)[:8]
        others=list(scanner.PRIVATE_YEAR_SEARCHES)[:12]+['model'+str(n) for n in range(8)]
        for details,new,rest in ((64,8,6),(65,11,11)):
            metrics={q:row(int(i<6)) for i,q in enumerate(budget)}
            metrics.update({q:row(int(i<rest)) for i,q in enumerate(others)})
            status=dict(scan_health='ok',detail_pages_attempted=details,new_deliveries_acknowledged=new,
                        requests_attempted_total=36+details,search_pages_requested=36,query_metrics=metrics)
            plan=list(metrics)
            def pick(**changes):
                return scanner.spare_private_searches(plan,{**status,**changes},[metrics],3,0)
            self.assertFalse(scanner.measured_budget_yield(status))
            extra=pick()
            self.assertEqual(len(set(extra)),8)
            self.assertEqual(len({q.split()[1] for q in extra}),5)
            self.assertFalse(set(extra)&set(plan))
            self.assertFalse(set(extra)&set(scanner.BUDGET_SEARCHES))
            self.assertTrue(all(q in scanner.PRIVATE_SEARCH_URLS for q in extra))
            self.assertTrue(scanner.continue_spare_searches(metrics,0,43,previous_details=details,extra_done=7))
            for changes in [dict(new_deliveries_acknowledged=25),dict(global_backoff_active=True),
                    dict(detail_errors=1),dict(search_errors=1),dict(run_time_limit_reached=True),
                    dict(query_metrics={q:row(0) for q in plan}),
                    dict(query_metrics={**metrics,budget[0]:row(-1)}),
                    dict(query_metrics={**metrics,budget[1]:dict(http_status=429)})]:
                self.assertEqual(pick(**changes),[])
            helpful,empty,malformed=extra[-1],extra[0],extra[1]
            history=[{helpful:dict(row(1),fresh_priced_private_with_km=1),empty:row(0),
                      malformed:dict(http_status=403)},metrics]
            chosen=scanner.spare_private_searches(plan,status,history,3,0)
            self.assertEqual(chosen[0],helpful)
            self.assertNotIn(empty,chosen)
            self.assertNotIn(malformed,chosen)


    def test_idle_119_of_145_request_round_funds_eight_searches_and_preserves_detail_space(self):
        def row(n):
            return dict(http_status=200,unique_cards_seen=30,affordable_private_cards=8,
                        unseen_affordable_private_cards=n)
        previous={q:row(2+i%2) for i,q in enumerate(list(scanner.BUDGET_SEARCHES)[:8])}
        previous.update({'query'+str(i):row(1 if i<7 else 0) for i in range(20)})
        status=dict(scan_health='ok',detail_pages_attempted=82,new_deliveries_acknowledged=25,
                    requests_attempted_total=119,search_pages_requested=37,query_metrics=previous)
        plan=list(previous)
        def pick(backlog=0, **changes):
            return scanner.spare_private_searches(plan,{**status,**changes},[previous],4,backlog)
        extra=pick()
        self.assertEqual(len(set(extra)),8)
        self.assertFalse(set(extra)&set(plan))
        self.assertTrue(set(extra).issubset(scanner.BUDGET_SEARCHES))
        self.assertEqual(len({x.split()[1] for x in extra}),8)
        self.assertGreaterEqual(145-37-len(extra),82+2*len(extra))
        for changes in (dict(blocked_this_run=True),dict(global_backoff_active=True),
                        dict(run_time_limit_reached=True),dict(new_deliveries_acknowledged=50),
                        dict(search_errors=1),dict(detail_errors=1),dict(detail_pages_attempted=True),
                        dict(requests_attempted_total=118),dict(backlog=24),dict(backlog=True),dict(backlog=-1),
                        dict(requests_attempted_total=145,detail_pages_attempted=108)):
            self.assertEqual(pick(**changes),[])
        for backlog in range(61):
            self.assertEqual(len(pick(backlog=backlog)),max(0,min(8,(26-backlog)//3)))
        self.assertEqual(len(pick(requests_attempted_total=139,detail_pages_attempted=102)),2)
        self.assertTrue(scanner.continue_spare_searches(previous,0,44,previous_details=82,backlog=2,extra_done=7))
        self.assertFalse(scanner.continue_spare_searches(previous,0,45,previous_details=82,backlog=2,extra_done=7))
        self.assertFalse(scanner.continue_spare_searches(previous,0,37,backlog=23))
        self.assertFalse(scanner.continue_spare_searches(previous,0,37,previous_details=True))
        self.assertTrue(scanner.continue_spare_searches(previous,0,37))
        self.assertFalse(scanner.continue_spare_searches(previous,1,37))
        self.assertFalse(scanner.continue_spare_searches({q:row(3) for q in plan},0,37))
        self.assertFalse(scanner.continue_spare_searches(previous,0,55))
        self.assertFalse(scanner.continue_spare_searches({'bad':row(False)},0,1))

    def test_sustain_measured_budget_yield_without_extra_requests(self):
        def metric(n):
            return dict(http_status=200,unique_cards_seen=30,affordable_private_cards=8,
                        unseen_affordable_private_cards=n)
        queries = ['q'+str(i) for i in range(28)]
        regular = {q:metric(0) for q in list(scanner.PRIVATE_BRAND_SEARCHES)+queries[:8]}
        metrics = {**regular,**dict(zip(scanner.PRIVATE_BUDGET_YEARS,map(metric,[5,4,3,3])))}
        status = dict(scan_health='ok',detail_pages_attempted=88,
                      fixed_private_candidates=55,new_deliveries_acknowledged=31,
                      query_metrics=metrics,query_metrics_history=[metrics])
        for n in (25,31,49):
            plan=scanner.acquisition_plan(queries,{**status,'new_deliveries_acknowledged':n},queries[:4],2)
            self.assertEqual(len(set(plan)),28)
            self.assertEqual(plan[:8],queries[:8])
            self.assertEqual(len(set(plan)&set(scanner.PRIVATE_BUDGET_YEARS)),5)
            self.assertEqual(len(set(plan)&set(scanner.PRIVATE_MODEL_SEARCHES)),5)
        for changes in (dict(new_deliveries_acknowledged=50),dict(blocked_this_run=True),
                dict(search_errors=1),dict(detail_errors=1),dict(global_backoff_active=True),
                dict(query_metrics={**metrics,'q0':metric(True)}),dict(query_metrics=regular),
                dict(query_metrics={q:metric(5) for q in metrics}),
                dict(query_metrics={q:metric(1) for q in metrics})):
            self.assertFalse(scanner.expand_private_queries({**status,**changes}))
        page_plan=queries[:8]+list(scanner.PRIVATE_BRAND_SEARCHES)+list(scanner.PRIVATE_BUDGET_YEARS)
        pages=scanner.select_second_page_queries(page_plan,[],page_limit=4)
        self.assertEqual(sum(page_plan[i] in scanner.PRIVATE_BUDGET_YEARS for i in pages),3)
        self.assertEqual(len(pages),4)

    def test_replace_at_most_three_twice_dry_years_without_losing_any_make(self):
        years=[q for q in scanner.PRIVATE_YEAR_SEARCHES if q.endswith(('2008','2010'))]
        recent={q:dict(http_status=200,unique_cards_seen=30,affordable_private_cards=8,
                       unseen_affordable_private_cards=0) for q in years}
        self.assertEqual(scanner.rotate_stale_years(years,[],[recent],1),years)
        plan=scanner.rotate_stale_years(years,years[:2],[recent,recent],0)
        self.assertEqual(plan[:2],years[:2])
        self.assertEqual(len(set(plan)&set(scanner.PRIVATE_BUDGET_YEARS)),3)
        self.assertEqual(len(set(plan)),10)
        for make in scanner.PRIVATE_BRAND_SEARCHES:
            self.assertEqual(sum(q.startswith(make+' ') for q in plan),2)
            self.assertTrue(any(q in scanner.PRIVATE_YEAR_SEARCHES and q.startswith(make+' ') for q in plan))

    def test_only_dry_private_pages_move_and_targets_survive(self):
        queries = ['q'+str(i) for i in range(28)]
        status = dict(scan_health='ok',detail_pages_attempted=94,
                      fixed_private_candidates=53,new_deliveries_acknowledged=14)
        old = scanner.acquisition_plan(queries,status,queries[:4],2)
        make = list(scanner.PRIVATE_BRAND_SEARCHES)
        healthy = {make[0],make[2]}
        def metric(n):
            return dict(http_status=200,unique_cards_seen=30,affordable_private_cards=8,
                        unseen_affordable_private_cards=n)
        history = [{q:metric(5 if q in healthy else 0) for q in scanner.PRIVATE_SEARCH_URLS
                    if q not in scanner.BUDGET_SEARCHES}]
        status['query_metrics_history']=history
        updated=scanner.acquisition_plan(queries,status,queries[:4],2)
        self.assertEqual(len(set(updated)),28)
        self.assertEqual(updated[:8],old[:8])
        self.assertTrue(healthy.issubset(updated))
        self.assertEqual(len(set(updated)&set(scanner.PRIVATE_BUDGET_YEARS)),3)
        self.assertEqual(len(set(updated)&set(scanner.PRIVATE_BUDGET_MODELS)),3)
        self.assertTrue(all(scanner.public_search_url(q).startswith('https://www.marktplaats.nl/l/auto-s/')
                            for q in set(updated)&set(scanner.BUDGET_SEARCHES)))
        for key,value in [('new_deliveries_acknowledged',25),('blocked_this_run',True),
                          ('global_backoff_active',True),('new_deliveries_acknowledged',False)]:
            plan=scanner.acquisition_plan(queries,{**status,key:value},queries[:4],2)
            self.assertFalse(set(plan)&set(scanner.BUDGET_SEARCHES))
    def test_repeat_skip_and_invalid_history_never_drive_rotation(self):
        terms=['particulier opel','particulier toyota','particulier fiat panda']
        metric=dict(http_status=200,unique_cards_seen=30,affordable_private_cards=2,
                    unseen_affordable_private_cards=0)
        history=[{q:metric for q in terms}]
        first=scanner.rotate_budget_searches(terms,terms[1:],history,2)
        second=scanner.rotate_budget_searches(terms,terms[1:],history+[{first[0]:metric}],2)
        self.assertNotEqual(first[0],second[0])
        self.assertEqual(first[1:],terms[1:])
        self.assertEqual(second[1:],terms[1:])
        for changes in (dict(http_status=403),dict(unique_cards_seen=0),
                        dict(unseen_affordable_private_cards=True),dict(affordable_private_cards=31)):
            self.assertEqual(scanner.rotate_budget_searches(terms,[],[{
                terms[0]:{**metric,**changes}}],2),terms)

    def test_select_priced_gaps_before_unpriced_cards_without_making_an_offer(self):
        car = dict(title='Opel Corsa 2006',price=1100,price_type='FIXED',
                   seller_type='onbekend',year=2006,mileage_km=130000)
        comparison = dict(status='indicatieve_vraagprijzen',sample_size=5,
                          median_asking_price_eur=2400, high_price_dispersion=False)
        with patch.object(scanner,'market_comparison',return_value=comparison):
            self.assertEqual(scanner.search_card_market_gap_rank(URL,car),-6)
            self.assertNotEqual(scanner.search_card_market_gap_rank(URL,dict(car,mileage_km=255000)),-6)
            self.assertIsNone(scanner.search_card_market_gap_rank(URL,dict(car,price_type='MIN_BID')))
            comparison['high_price_dispersion']=True
            self.assertIsNone(scanner.search_card_market_gap_rank(URL,car))
        other = URL.replace('m123','m991111')
        facts = {URL:car,other:dict(car,seller_type='particulier')}
        with patch.object(scanner,'select_diverse_detail_links',return_value=[URL]):
            result,_=scanner.prioritize_undelivered_purchase_details(
                [other],[[other,URL]],{},{},1000,facts,set(),1,priorities={URL:(-6,1100)})
        self.assertEqual(result,[URL])
        self.assertNotIn('trade_estimate',car)


class ControlledPaginationTests(unittest.TestCase):
    def record(self, hits, checked=6):
        return dict(http_status=200, unique_cards_seen=35, affordable_private_cards=8,
                    unseen_affordable_private_cards=6, followup_page=2,
                    second_page_unique_listing_cards=16, second_page_unseen_affordable_cards=5,
                    parsed_details=checked, new_details_assessed=checked, new_budget_private_with_km=hits,
                    second_page_new_details=checked, second_page_new_budget_private_with_km=hits)

    def test_confirmed_private_pages_win_over_unconverted_cheap_cards(self):
        queries = ['particulier opel', 'particulier renault', 'particulier toyota', 'fiat panda']
        failed, real = self.record(0), self.record(4)
        failed['second_page_unseen_affordable_cards'] = 6
        history = [{queries[0]:failed, queries[1]:real}]
        self.assertEqual(scanner.select_second_page_queries(queries, history, 1), {1})
        self.assertEqual(len(scanner.select_second_page_queries(queries, history, 3)), 3)
        self.assertEqual(scanner.checked_query_yield(self.record(0, 0), True), None)
        self.assertEqual(scanner.checked_query_yield(self.record(0)), (6, 0))
        for key, value in (('new_details_assessed', True), ('new_budget_private_with_km', 10),
                           ('second_page_new_details', 5000), ('second_page_new_budget_private_with_km', 5),
                           ('second_page_unique_listing_cards', 1), ('http_status', 429),
                           ('unique_cards_seen', 300), ('parsed_details', None)):
            self.assertIsNone(scanner.checked_query_yield({**real,key:value}, True))

    def test_only_real_unspent_followup_is_reused_once(self):
        empty = scanner.parse('')
        page = scanner.parse('<a class="hz-PaginationLink" aria-label="Pagina 2">2</a>')
        budget = 0
        for term, controls, planned, expected in (
                ('particulier toyota', empty, True, False),
                ('opel corsa', page, False, False),
                ('particulier opel', empty, False, False),
                ('particulier opel', page, True, True),
                ('particulier renault', page, False, True),
                ('particulier peugeot', page, False, False)):
            route, budget = scanner.followup_request(term, controls, [], planned, budget)
            self.assertEqual(bool(route), expected)
            if route:
                self.assertEqual(route, (2, scanner.public_search_url(term)+'p/2/'))
            self.assertGreaterEqual(budget, 0)
        self.assertEqual(budget, 0)

    def test_followup_counts_exclude_known_unconfirmed_and_rejected_ads(self):
        row = dict(url='https://www.marktplaats.nl/v/auto-s/opel/m1234567890-corsa',
                   title='Opel Corsa', price_type='FIXED', price=3000, mileage_km=330000,
                   seller_type='particulier', location='Almere')
        self.assertTrue(scanner.verified_purchase_observation(row))
        for patch in (dict(price=3001), dict(price=float('nan')), dict(price_type='MIN_BID'),
                      dict(seller_type='handelaar'), dict(mileage_km=330001),
                      dict(mileage_km=True), dict(location='Groningen'), dict(reserved=True),
                      dict(driving_minutes_from_almere=91),dict(unavailable=True),
                      dict(description='motor kapot')):
            self.assertFalse(scanner.verified_purchase_observation({**row, **patch}), patch)
        metrics = {'term':self.record(0, 0)}
        keys = set('abcdef')
        scanner.record_query_checks(metrics, dict.fromkeys(keys,'term'), keys,
                                    dict.fromkeys('abcd', row), set('abcef'),
                                    {'b'}, {'marktplaats:c'})
        self.assertEqual(scanner.checked_query_yield(metrics['term']), (4, 2))
        self.assertEqual(scanner.checked_query_yield(metrics['term'], True), (3, 1))
        self.assertEqual(metrics['term']['fresh_priced_private_with_km'], 2)


class LocalBidResearchTests(unittest.TestCase):
    def bid(self, n, **changes):
        url = URL.replace('m123', 'm' + str(9000+n))
        card = dict(url=url, title='Opel Corsa', price_type='MIN_BID', price=None,
                    minimum_bid_eur=1450, location='Almere', distance_almere_m=1050,
                    year=2013, mileage_km=130000, seller_type='particulier')
        return url, dict(card, **changes)

    def test_stronger_card_uses_only_a_weak_bid_slot(self):
        fixed, weak, reference, strong, preferred, unknown = [
            self.bid(0, price_type='FIXED', price=1200), self.bid(1, year=None),
            self.bid(2, price_type='FIXED', price=3700), self.bid(3),
            self.bid(4, distance_almere_m=60000, mileage_km=330000),
            self.bid(5, seller_type='onbekend')]
        facts = dict([fixed, weak, reference, strong, preferred, unknown])
        selected = [fixed[0], weak[0], reference[0], strong[0]]
        plan, promoted = scanner.prioritize_local_bid_checks(
            selected, facts, facts, {}, {}, 1000, set(), set())
        self.assertEqual(plan, [fixed[0], preferred[0], reference[0], strong[0]])
        self.assertEqual(promoted, {'m9004'})
        self.assertEqual(selected[1], weak[0])
        self.assertIsNone(facts[plan[1]]['price'])
        self.assertFalse(scanner.verified_purchase_observation(facts[plan[1]]))
        self.assertEqual(scanner.detail_research_category(plan[1], facts),'bid_or_request')

    def test_no_promotions_for_stale_unusable_or_already_known_adverts(self):
        weak, good = self.bid(0, mileage_km=None), self.bid(1)
        candidate = good[0]
        stale = candidate.replace('-corsa','-oude-titel')
        for changes in (dict(distance_almere_m=60001), dict(distance_almere_m=None),
                        dict(location='Onbekend'),dict(price_type='ON_REQUEST'),
                        dict(minimum_bid_eur=349),dict(minimum_bid_eur=True),
                        dict(minimum_bid_eur=3001),dict(minimum_bid_eur=float('nan')),
                        dict(seller_platform_type='business'),dict(reserved=True),
                        dict(mileage_km=330001),dict(year=None),dict(unavailable=True),
                        dict(price=450),dict(title='Opel Corsa motor defect')):
            facts = dict([weak, self.bid(1, **changes)])
            self.assertEqual(scanner.prioritize_local_bid_checks(
                [weak[0]], facts, facts, {}, {}, 1000, set(), set()), ([weak[0]], set()), changes)
        facts = dict([weak,good])
        for opts in (dict(live_facts={}),dict(history={stale:'2025-01-01T00:00:00Z'}),
                     dict(delivered_ids={'marktplaats:m9001'}),dict(cached_urls={stale}),
                     dict(cached_urls={weak[0]}),dict(cooldown={stale:2000}),dict(limit=0)):
            args = dict(live_facts=facts,history={},cooldown={},now_ts=1000,
                        delivered_ids=set(),cached_urls=set())
            args.update(opts)
            self.assertEqual(scanner.prioritize_local_bid_checks(
                [weak[0]], facts, **args), ([weak[0]], set()), opts)

    def test_never_expands_a_plan_or_repeats_a_listing_id(self):
        weak = dict(self.bid(n, mileage_km=None) for n in range(8))
        good = dict(self.bid(n) for n in range(10,17))
        first = next(iter(good))
        facts = {**weak, **good, first.replace('-corsa','-nieuw'):good[first]}
        plan, promoted = scanner.prioritize_local_bid_checks(
            list(weak), facts, facts, {}, {}, 1000, set(), set(), limit=100)
        self.assertEqual((len(plan),len(promoted),len({scanner.listing_id(u) for u in plan})),(8,4,8))
        self.assertEqual(scanner.prioritize_local_bid_checks(
            [], facts, facts, {}, {}, 1000, set(), set()), ([], set()))

    def test_scan_counts_only_fixed_prices_confirmed_on_detail(self):
        cards = dict(self.bid(n, mileage_km=None, minimum_bid_eur=400+n) for n in range(8))
        target, good = self.bid(20, minimum_bid_eur=1700)
        cards[target] = good
        for fixed in (False, True):
            fetched = []
            def read(url):
                if '/v/' in url:
                    fetched.append(url)
                return '<html></html>',url,200
            def detail(_, listing_url):
                row = dict(cards[listing_url],description='Nette auto. '*25,
                           description_source='pagina_tekst')
                if fixed and listing_url == target:
                    row.update(price=2250,price_type='FIXED',minimum_bid_eur=None)
                return row
            with tempfile.TemporaryDirectory() as tmp, contextlib.chdir(tmp), \
                    contextlib.redirect_stdout(io.StringIO()), patch.object(scanner,'fetch',side_effect=read), \
                    patch.object(scanner.time,'sleep'), patch.object(scanner,'search_page_records',return_value=cards), \
                    patch.object(scanner,'extract_fields',side_effect=detail):
                scanner.main()
                stats = json.loads(scanner.STATUS.read_text())
                self.assertEqual(len(fetched),scanner.BID_RESEARCH_DETAIL_CAP)
                self.assertEqual(fetched.count(target),1)
                self.assertEqual(stats['local_bid_research_checked'],1)
                self.assertEqual(stats['local_bid_research_fixed_private'],int(fixed))
                rows = json.loads(scanner.OUTPUT.read_text())
                prices = [v['price'] for v in rows if v['url']==target and v['price_type']=='FIXED']
                self.assertEqual(prices, [2250] if fixed else [])


class LocalSearchMixTests(unittest.TestCase):
    @staticmethod
    def measurement(n, followup=False):
        result = dict(http_status=200, unique_cards_seen=30, affordable_private_cards=7,
                      unseen_affordable_private_cards=n, parsed_details=7,
                      new_details_assessed=6, new_budget_private_with_km=n)
        if followup:
            result['followup_page'] = 2
        return result

    def test_idle_rotation_promotes_real_details_per_page_not_cards(self):
        hit, dilute = 'particulier opel corsa', 'particulier peugeot 107'
        dry, broken = 'particulier fiat punto', 'particulier toyota aygo'
        history = [{dry:self.measurement(6)}, {
            hit:self.measurement(3), dilute:self.measurement(4, True),
            broken:self.measurement(True), dry:self.measurement(0),
            'unreviewed term':self.measurement(6)}]
        chosen = scanner.local_model_rotation(set(), history, 12, 8)
        self.assertEqual(chosen[:2],[hit,dilute])
        self.assertTrue(set(chosen) <= scanner.PRIVATE_SEARCH_URLS.keys())
        self.assertNotIn(dry, chosen)
        self.assertNotIn(broken, chosen)
        self.assertNotIn(hit, scanner.local_model_rotation({hit},history,12,8))
        self.assertEqual(len(set(q.split()[1] for q in chosen)),8)

    def test_rotate_through_all_approved_families_even_without_new_results(self):
        prior = {q:self.measurement(0) for q in list(scanner.PRIVATE_YEAR_SEARCHES)[:28]}
        status = dict(scan_health='ok', radius_km=60, radius_detail_inside=26,
                      new_deliveries_acknowledged=0, search_pages_requested=46,
                      detail_pages_attempted=50, requests_attempted_total=96,query_metrics=prior)
        picked=set()
        for slot in range(5):
            terms = scanner.spare_private_searches(list(prior), status, [prior],slot,0)
            self.assertEqual(len(set(terms)),16)
            self.assertLessEqual(46+50+3*len(terms),scanner.MAX_TOTAL_REQUESTS)
            self.assertTrue(all(term.split()[1] in scanner.ALLOWED_BRANDS for term in terms))
            picked.update(set(terms) & scanner.LOCAL_MODEL_SEARCHES.keys())
        self.assertEqual(picked, set(scanner.LOCAL_MODEL_SEARCHES))
        for delta in [dict(radius_detail_inside=0),dict(detail_errors=1),dict(blocked_this_run=True),
                      dict(global_backoff_active=True),dict(run_time_limit_reached=True),
                      dict(new_deliveries_acknowledged=50)]:
            self.assertEqual(scanner.spare_private_searches(list(prior), {**status,**delta},[prior],0,0),[])

    def test_carried_loss_does_not_become_a_new_lead_without_an_estimate(self):
        from hunter_pro_export import build_payload
        stamp=datetime.now(timezone.utc).isoformat()
        row=dict(url=URL, title='Opel Corsa', location='Weesp', distance_almere_m=12000,
                 price_type='FIXED', price=1800, mileage_km=120000, year=2012, checked_at=stamp,
                 seller_type='particulier', not_rechecked_this_run=True,
                 market_comparison=dict(sample_size=4, median_asking_price_eur=3000,
                                        status='indicatieve_vraagprijzen'),
                 trade_estimate=dict(resale_eur=2200,costs_eur=400,target_eur=500,net_eur=900))
        def offer(**changes):
            return build_payload(dict(version=1,cars=[dict(row,**changes)]),known_fingerprints={})['candidates']
        self.assertEqual(offer(),[])
        self.assertEqual(offer(price=1900),[])
        self.assertEqual(offer(price=900,seller_type='onbekend'),[])
        positive=offer(price=900)
        self.assertEqual(positive[0]['deal_class'],'onderzoek')
        self.assertNotIn('trade_estimate', positive[0])
