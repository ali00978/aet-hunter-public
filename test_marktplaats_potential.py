"""Marktplaats potential shortlist regressions: entirely offline."""
import unittest
from datetime import datetime, timedelta, timezone
from marktplaats_potential import select_potential_candidates

URL='https://www.marktplaats.nl/v/auto-s/opel/m123-corsa'
class PotentialCandidateTests(unittest.TestCase):
    def setUp(self):
        self.now=datetime.now(timezone.utc)
        self.base={'url':URL,'title':'Opel Corsa 1.2 2011','year':2011,'mileage_km':150000,
                   'location':'Almere', 'distance_almere_m':1200, 'price_type':'FIXED','price':1200,'seller_type':'particulier',
                   'checked_at':self.now.isoformat(),'description_source':'pagina_tekst',
                   'description':'Goed onderhouden, auto rijdt normaal. '*9}
    def car(self,i,**kw):
        return {**self.base,'url':URL.replace('m123',f'm{i}'),**kw}
    def test_aggregate_rejection_reasons_are_consistent_without_extra_requests(self):
        old=self.car(77001,checked_at=(self.now-timedelta(days=5)).isoformat())
        dealer=self.car(77002,seller_type='handelaar')
        risk=self.car(77003,title='Opel Corsa motor kapot')
        pricey=self.car(77004,price=4500)
        delivered=self.car(77005)
        duplicate={**delivered,'title':'Opel Corsa andere slug',
                   'url':delivered['url'].replace('corsa','nieuw')}
        unknown=self.car(77006,seller_type='onbekend',price=750)
        badbid=self.car(77007,seller_type='onbekend',price_type='MIN_BID',
                        price=None,minimum_bid_eur=400)
        diagnostics={}
        rows=select_potential_candidates(
            [old,dealer,risk,pricey,delivered,duplicate,unknown,badbid],
            [],now=self.now,limit=300,excluded_listing_ids={'m77005'},
            diagnostics=diagnostics)
        self.assertEqual(len(rows),1)
        self.assertEqual(rows[0]['seller_type'],'onbekend')
        self.assertEqual(diagnostics['source_records'],8)
        self.assertEqual(diagnostics['eligible'],3)
        self.assertEqual(diagnostics['stale'],1)
        self.assertEqual(diagnostics['technical_risk'],1)
        self.assertEqual(diagnostics['dealer'],1)
        self.assertEqual(diagnostics['price_ineligible'],1)
        self.assertEqual(diagnostics['unverified_seller_bid'],1)
        self.assertEqual(diagnostics['previously_delivered'],2)
        self.assertEqual(diagnostics['unique_after_filter'],1)
        self.assertEqual(diagnostics['selected_unknown_seller'],1)

    def test_distant_ads_cannot_hide_local_cars_before_delivery_cap(self):
        # Export already rejects these cities; reject earlier as well so six
        # cheap remote listings cannot crowd out two viable local vehicles.
        remote = [self.car(93000+i, location="Groningen", price=350+i)
                  for i in range(6)]
        local = [self.car(94001, location="Almere", price=1000),
                 self.car(94002, location="Lelystad", price=1100)]
        diagnostics = {}
        found = select_potential_candidates(
            remote + local, [], limit=3, now=self.now,
            diagnostics=diagnostics)
        self.assertEqual(len(found), 2)
        self.assertEqual({r['location'] for r in found},
                         {"Almere", "Lelystad"})
        self.assertEqual(diagnostics['outside_almere_area'], 6)
        from hunter_pro_export import candidate
        self.assertTrue(all(candidate(r) is not None for r in found))

    def test_bounded_300_local_candidate_pool_without_affecting_default(self):
        rows=[self.car(15000+i,price=900) for i in range(320)]
        normal=select_potential_candidates(rows,[],now=self.now)
        broad=select_potential_candidates(rows,[],limit=300,now=self.now)
        capped=select_potential_candidates(rows,[],limit=10000,now=self.now)
        self.assertEqual(len(normal),30)
        self.assertEqual(len(broad),300)
        self.assertEqual(len(capped),300)
        self.assertEqual(len({r["url"] for r in broad}),300)
        self.assertEqual(broad[0]["potential_rank"],1)
        self.assertEqual(broad[-1]["potential_rank"],300)


    def test_delivery_filter_applied_before_300_research_limit(self):
        """An old top-300 cannot conceal 55 eligible cars ranked below it."""
        rows=[self.car(15000+i,price=900) for i in range(355)]
        old={"m"+str(15000+i) for i in range(300)}
        outgoing=select_potential_candidates(
            rows,[],limit=300,now=self.now,excluded_listing_ids=old)
        self.assertEqual(len(outgoing),55)
        self.assertEqual(len({r["url"] for r in outgoing}),55)
        self.assertFalse(old & {"m"+r["url"].split("/m")[-1].split("-")[0]
                                for r in outgoing})
        # Legacy inspection view MUST retain its independent ranking.
        normal=select_potential_candidates(rows,[],limit=30,now=self.now)
        self.assertEqual(len(normal),30)

    def test_delivery_filter_uses_stable_listing_id_after_slug_rename(self):
        first=self.car(90801,price=850)
        changed={**first,"url":first["url"].replace("-corsa","-new-slug"),
                 "price":700}
        result=select_potential_candidates(
            [changed],[],limit=50,now=self.now,
            excluded_listing_ids={"m90801"})
        self.assertEqual(result,[])

    def test_30_unique_even_when_forty_listings_exist(self):
        rows=[self.car(1000+i,price=900+i*20) for i in range(40)]
        results=select_potential_candidates(rows,[],now=self.now)
        self.assertEqual(len(results),30)
        self.assertEqual(len({r['url'] for r in results}),30)
        self.assertEqual([r['potential_rank'] for r in results],list(range(1,31)))
    def test_airco_and_cosmetic_issues_separate_from_fixed_price(self):
        rows=[self.car(500),self.car(501,description='Airco werkt niet, verder goede auto. '*12),
              self.car(502,title='Opel Corsa 2011 lakschade')]
        categories={r['url']:r['potential_category'] for r in select_potential_candidates(rows,[],now=self.now)}
        self.assertEqual(categories[rows[0]['url']],'vaste_prijs')
        self.assertEqual(categories[rows[1]['url']],'klein_herstel')
        self.assertEqual(categories[rows[2]['url']],'klein_herstel')
    def test_seller_review_is_not_mislabeled_as_car_repair(self):
        unknown=self.car(31601,seller_type='onbekend',price=995)
        private=self.car(31602,seller_type='particulier',price=1200)
        repair=self.car(31603,seller_type='onbekend',price=850,
                        description='Airco werkt niet, verder rijdt auto goed. '*12)
        candidates=select_potential_candidates(
            [unknown,private,repair],[],now=self.now)
        found={row['url']:row for row in candidates}
        self.assertEqual(found[unknown['url']]['potential_category'],'vaste_prijs')
        self.assertTrue(found[unknown['url']]['potential_seller_review_required'])
        self.assertFalse(found[private['url']]['potential_seller_review_required'])
        self.assertEqual(found[repair['url']]['potential_category'],'klein_herstel')
        self.assertTrue(found[repair['url']]['potential_seller_review_required'])
        self.assertTrue(any('Airco werkt mogelijk niet' in note
                            for note in found[repair['url']]['potential_notes']))

    def test_photo_fallback_preserves_valid_cover_without_extra_requests(self):
        from hunter_pro_export import candidate
        first=('https://images.marktplaats.com/'
               'api/v1/hz-mp-pro-listing/images/first.jpg')
        cover=('https://images.marktplaats.com/'
               'api/v1/hz-mp-pro-listing/images/cover.jpg')
        unknown=self.car(31605,seller_type='onbekend',price=800)
        base=select_potential_candidates([unknown],[],now=self.now)[0]
        result=candidate({**base,'image_urls':['https://evil.example/photo.jpg',
                                                   'https://images.marktplaats.com/nope'],
                          'image_url':cover})
        self.assertEqual(result['photo_urls'],[cover])
        result=candidate({**base,'image_urls':[first,cover,first],
                          'image_url':cover})
        self.assertEqual(result['photo_urls'],[first,cover])
        self.assertEqual(result['category'],'vaste_prijs')
        self.assertIsNone(result['confirmed_profit_eur'])

    def test_unknown_seller_fixed_price_is_manual_research_not_a_deal(self):
        comparison={'status':'indicatieve_vraagprijzen','sample_size':6,
                    'median_asking_price_eur':4200,'high_price_dispersion':False}
        unknown=self.car(31001,seller_type='onbekend',price=800,
                         market_comparison=comparison,
                         estimated_costs_allowance_eur=300)
        private=self.car(31002,seller_type='particulier',price=1400,
                         market_comparison=comparison,
                         estimated_costs_allowance_eur=300)
        rows=select_potential_candidates([unknown,private],[],now=self.now)
        self.assertEqual(len(rows),2)
        self.assertEqual(rows[0]['url'],private['url'])
        self.assertEqual(rows[1]['seller_type'],'onbekend')
        self.assertEqual(rows[1]['potential_trade_tier'],'nadere_controle')
        self.assertTrue(any('Verkoperstype niet vastgesteld' in note
                            for note in rows[1]['potential_notes']))
        from hunter_pro_export import candidate
        exported=candidate(rows[1])
        self.assertEqual(exported['seller_classification'],'onbekend')
        self.assertTrue(exported['needs_inspection'])
        self.assertIsNone(exported['confirmed_profit_eur'])

    def test_unknown_seller_bids_and_disguised_dealers_remain_excluded(self):
        unknown_bid=self.car(31101,seller_type='onbekend',price_type='MIN_BID',
                             minimum_bid_eur=500,price=None)
        disguised=self.car(31102,seller_type='onbekend',
                           seller_name='Garagebedrijf Jansen',
                           price_type='FIXED',price=800)
        high_risk=self.car(31103,seller_type='onbekend',
                           title='Opel Corsa motor kapot')
        over_budget=self.car(31104,seller_type='onbekend',price=4000)
        verified=self.car(31105,seller_type='onbekend',price=950)
        result=select_potential_candidates(
            [unknown_bid,disguised,high_risk,over_budget,verified],[],
            now=self.now)
        self.assertEqual([row['url'] for row in result],[verified['url']])

    def test_hard_risks_and_above_limit_are_not_recommended(self):
        rows=[self.car(601,title='Opel Corsa motor kapot'),
              self.car(602,title='Opel Corsa financial lease'),
              self.car(603,price=4000),self.car(604,mileage_km=330001),
              self.car(605,seller_type='handelaar'),
              self.car(606,reserved=True),self.car(607,mileage_km=330000),
              self.car(608,mileage=100000,mileage_km=200000)]
        found=select_potential_candidates(rows,[],now=self.now)
        self.assertEqual([r['url'] for r in found],[rows[6]['url']])
    def test_bidding_price_is_never_mislabeled_as_fixed(self):
        rows=[self.car(701,price_type='FAST_BID',price=None,minimum_bid_eur=500),
              self.car(702,price_type='MIN_BID',price=None,minimum_bid_eur=3300)]
        # No real asking prices means no deceptive all-bid research feed.
        self.assertEqual(select_potential_candidates(rows,[],now=self.now),[])
        priced=[self.car(20000+i,price=900+i) for i in range(19)]
        got=select_potential_candidates(priced+rows,[],now=self.now)
        bids=[r for r in got if r['price_type'] != 'FIXED']
        self.assertEqual(len(bids),1)
        self.assertEqual(bids[0]['potential_category'],'prijs_opvragen')
        self.assertIsNone(bids[0]['potential_asking_price_eur'])
        self.assertEqual(got[-1],bids[0])
    def test_bid_cap_counts_repairs_and_unpriced_records_are_not_padding(self):
        priced=[self.car(30000+i,price=900+i) for i in range(75)]
        bids=[self.car(31000+i,price_type='MIN_BID',price=None,
                       minimum_bid_eur=500,
                       description='Airco werkt niet, verder in orde. '*10)
              for i in range(80)]
        no_price=[self.car(32000+i,price_type='ON_REQUEST',price=None)
                  for i in range(70)]
        result=select_potential_candidates(
            bids+no_price+priced,[],now=self.now,limit=50)
        self.assertEqual(len(result),50)
        self.assertEqual(sum(r['price_type']=='FIXED' for r in result),48)
        self.assertEqual(sum(r['price_type']=='MIN_BID' for r in result),2)
        self.assertTrue(all(r['price_type']=='FIXED' for r in result[:48]))
        self.assertTrue(all(r['price_type']=='MIN_BID' for r in result[-2:]))
        few=select_potential_candidates(
            priced[:10]+bids+no_price,[],now=self.now,limit=50)
        self.assertEqual(len(few),10)
        self.assertTrue(all(r['price_type']=='FIXED' for r in few))
    def test_search_cards_unverified_and_duplicate_full_page_has_priority(self):
        hint={'url':URL,'source':'marktplaats_search_card','title':'Opel Corsa 2011',
              'price_type':'FIXED','price':900,'year':2011,'mileage_km':150000,
              'discovered_at':self.now.isoformat()}
        shown=select_potential_candidates([], [hint],now=self.now)
        self.assertEqual(shown[0]['potential_category'],'zoekkaart')
        self.assertIn('onbevestigd',shown[0]['potential_display_price'])
        full={**self.base,'url':URL+'-nieuwere-titel'}
        seen=select_potential_candidates([full],[hint],now=self.now)
        self.assertEqual(len(seen),1)
        self.assertEqual(seen[0]['potential_category'],'vaste_prijs')
    def test_unverified_search_cards_cannot_overwhelm_verified_prices(self):
        verified = [self.car(88001, price=900), self.car(88002, price=1100)]
        hints = [
            {'url': URL.replace('m123', f'm{89000+i}'),
             'source': 'marktplaats_search_card',
             'title': 'Opel Corsa 2011', 'price_type': 'FIXED',
             'price': 950, 'discovered_at': self.now.isoformat()}
            for i in range(80)
        ]
        diagnostics = {}
        selected = select_potential_candidates(
            verified, hints, now=self.now, limit=300,
            diagnostics=diagnostics)
        self.assertEqual(diagnostics['selected_fixed_prices'], 2)
        self.assertEqual(diagnostics['selected_search_cards'], 1)
        self.assertEqual(len(selected), 3)
        self.assertTrue(all(r['potential_category'] != 'zoekkaart'
                            for r in selected[:2]))
        # A lone search card remains explicitly unverified and reviewable.
        alone = select_potential_candidates(
            [], hints, now=self.now, limit=30)
        self.assertEqual(len(alone), 1)
        self.assertEqual(alone[0]['potential_category'], 'zoekkaart')
        self.assertIn('onbevestigd', alone[0]['potential_display_price'])

    def test_more_fixed_prices_still_allow_small_manual_review_sample(self):
        verified = [self.car(90000+i, price=900+i) for i in range(50)]
        hints = [
            {'url': URL.replace('m123', f'm{91000+i}'),
             'source': 'marktplaats_search_card',
             'title': 'Opel Corsa 2011', 'price_type': 'FIXED',
             'price': 950, 'discovered_at': self.now.isoformat()}
            for i in range(80)
        ]
        selected = select_potential_candidates(
            verified, hints, now=self.now, limit=100)
        self.assertEqual(len([r for r in selected
                              if r['potential_category'] == 'zoekkaart']), 6)
        self.assertEqual(len(selected), 56)

    def test_empty_and_stale_do_not_get_filled_with_fake_ads(self):
        self.assertEqual(select_potential_candidates([],[],now=self.now),[])
        too_old=self.car(801,checked_at=(self.now-timedelta(days=3)).isoformat())
        self.assertEqual(select_potential_candidates([too_old],[],now=self.now),[])
        self.assertEqual(select_potential_candidates([self.car(802)],[],max_price=200,now=self.now),[])
        self.assertEqual(len(select_potential_candidates([self.car(803)],[],now=self.now)),1)
    def test_mix_contains_repair_bid_search_and_fixed_if_available(self):
        normal=[self.car(2000+i,price=1200+i*7) for i in range(35)]
        defects=[self.car(2100+i,description='Airco werkt niet, auto rijdt goed. '*10) for i in range(7)]
        bids=[self.car(2200+i,price_type='MIN_BID',price=None,minimum_bid_eur=450) for i in range(7)]
        hints=[{'url':URL.replace('m123',f'm{2300+i}'),'source':'marktplaats_search_card',
                'title':'Opel Corsa 2011','price_type':'FIXED','price':1000,
                'discovered_at':self.now.isoformat()} for i in range(5)]
        output=select_potential_candidates(normal+defects+bids,hints,now=self.now)
        self.assertEqual(len(output),30)
        self.assertEqual({r['potential_category'] for r in output},
                         {'vaste_prijs','klein_herstel','prijs_opvragen','zoekkaart'})
    def test_trade_margin_overrides_fake_cheapness_and_is_not_guaranteed_profit(self):
        # Cheaper than comparable asking prices does not necessarily cover
        # transport, repairs and resale haircut. No actual marketplace calls.
        compar={'status':'indicatieve_vraagprijzen','sample_size':6,
                'confidence':'goed_onderbouwde_vraagprijzen',
                'median_asking_price_eur':4000,'high_price_dispersion':False}
        strong=self.car(9001,price=1200,market_comparison=compar,
                        estimated_costs_allowance_eur=450)
        weak=self.car(9002,price=2600,market_comparison=compar,
                      estimated_costs_allowance_eur=450)
        result=select_potential_candidates([weak,strong],[],now=self.now)
        self.assertEqual([x['url'] for x in result],[strong['url'],weak['url']])
        self.assertEqual(result[0]['potential_trade_tier'],'sterke_marge_na_controle')
        self.assertEqual(result[1]['potential_trade_tier'],'marge_onvoldoende')
        self.assertLess(result[1]['potential_net_margin_eur'],
                        result[1]['potential_target_margin_eur'])
        self.assertTrue(any('geen bevestigde verkoopprijs of winst' in x
                            for x in result[0]['potential_notes']))
        self.assertTrue(any('biedgrens' in x for x in result[1]['potential_notes']))

    def test_same_evidence_tier_prefers_higher_net_margin_over_cheaper_purchase(self):
        comparison = {'status':'indicatieve_vraagprijzen','sample_size':6,
                      'confidence':'goed_onderbouwde_vraagprijzen',
                      'median_asking_price_eur':4000,'high_price_dispersion':False}
        cheap = self.car(99001, price=1800, market_comparison=comparison,
                         estimated_costs_allowance_eur=450)
        better = self.car(99002, price=2400,
                          market_comparison={**comparison,'median_asking_price_eur':6000},
                          estimated_costs_allowance_eur=450)
        selected = select_potential_candidates([cheap, better], [], now=self.now)
        self.assertEqual([r['url'] for r in selected], [better['url'], cheap['url']])
        self.assertEqual(selected[0]['potential_trade_tier'], selected[1]['potential_trade_tier'])
        self.assertGreater(selected[0]['potential_net_margin_eur'], selected[1]['potential_net_margin_eur'])

    def test_new_delivery_reservation_prefers_real_margin_over_generic_score(self):
        from scanner import comparison_research_shortlist
        comparison = {'status':'indicatieve_vraagprijzen','sample_size':6,
                      'confidence':'goed_onderbouwde_vraagprijzen',
                      'median_asking_price_eur':4000,'high_price_dispersion':False}
        cheap = self.car(99003, price=1800, market_comparison=comparison,
                         estimated_costs_allowance_eur=450, score=99)
        better = self.car(99004, price=2400,
                          market_comparison={**comparison,'median_asking_price_eur':6000},
                          estimated_costs_allowance_eur=450, score=1)
        selected, _ = comparison_research_shortlist(
            [cheap, better], self.now, limit=1, reserve=0,
            delivered_ids=set(), new_reserve=1)
        self.assertEqual([r['url'] for r in selected], [better['url']])

    def test_sparse_or_single_seller_comparables_cannot_claim_strong_margin(self):
        # Even a very large theoretical price gap is not strong evidence when
        # the reference sample lacks independent sellers or known variants.
        for sample in (3, 6):
            comparison={'status':'indicatieve_vraagprijzen','sample_size':sample,
                        'confidence':'indicatief','reference_named_seller_count':1,
                        'median_asking_price_eur':5000,'high_price_dispersion':False}
            row=self.car(9150+sample,price=700,market_comparison=comparison)
            candidate=select_potential_candidates([row],[],now=self.now)[0]
            self.assertEqual(candidate['potential_trade_tier'],'nadere_controle')
            self.assertEqual(candidate['potential_sort'][0],2)
            self.assertGreater(candidate['potential_net_margin_eur'],
                               candidate['potential_target_margin_eur'])

    def test_owner_profit_target_applies_even_on_a_2500_euro_purchase(self):
        compar={'status':'indicatieve_vraagprijzen','sample_size':5,
                'median_asking_price_eur':4300,'high_price_dispersion':False}
        car=self.car(9003,price=2500,market_comparison=compar,
                     estimated_costs_allowance_eur=450)
        from unittest.mock import patch
        with patch.dict('os.environ', {'MARKTPLAATS_MIN_PROFIT_EUR':'500'}):
            result=select_potential_candidates([car],[],now=self.now)[0]
        self.assertEqual(result['potential_target_margin_eur'],500)
        self.assertEqual(result['potential_net_margin_eur'],705)
        self.assertEqual(result['potential_trade_tier'],'nadere_controle')
        with patch.dict('os.environ', {'MARKTPLAATS_MIN_PROFIT_EUR':'750'}):
            stricter=select_potential_candidates([car],[],now=self.now)[0]
        self.assertEqual(stricter['potential_trade_tier'],'marge_onvoldoende')

    def test_missing_or_bad_comparisons_never_fake_profit(self):
        cases=[
            self.car(9010),
            self.car(9011,market_comparison={'status':'indicatieve_vraagprijzen',
                'sample_size':2,'median_asking_price_eur':3000}),
            self.car(9012,market_comparison={'status':'indicatieve_vraagprijzen',
                'sample_size':5,'median_asking_price_eur':3000,
                'high_price_dispersion':True}),
        ]
        for item in select_potential_candidates(cases,[],now=self.now):
            self.assertIsNone(item['potential_net_margin_eur'])
            self.assertNotEqual(item['potential_trade_tier'],'sterke_marge_na_controle')

    def test_repair_or_unchecked_card_is_not_top_tier_despite_high_margin(self):
        compar={'status':'indicatieve_vraagprijzen','sample_size':5,
                'median_asking_price_eur':4000,'high_price_dispersion':False}
        repair=self.car(9030,price=600,market_comparison=compar,
                        description='Airco werkt niet, verder goed onderhouden. '*10)
        unchecked=self.car(9031,price=700,market_comparison=compar,
                           not_rechecked_this_run=True)
        output=select_potential_candidates([repair,unchecked],[],now=self.now)
        categories={x['url']:x for x in output}
        self.assertEqual(categories[repair['url']]['potential_category'],'klein_herstel')
        self.assertNotEqual(categories[repair['url']]['potential_trade_tier'],
                            'sterke_marge_na_controle')
        self.assertNotEqual(categories[unchecked['url']]['potential_trade_tier'],
                            'sterke_marge_na_controle')

    def test_strong_repair_research_is_sorted_before_weak_fixed_price(self):
        compar={'status':'indicatieve_vraagprijzen','sample_size':5,
                'median_asking_price_eur':3500,'high_price_dispersion':False}
        good=self.car(9041,price=850,market_comparison=compar,
                      estimated_costs_allowance_eur=400)
        poor=self.car(9042,price=2700,market_comparison=compar,
                      estimated_costs_allowance_eur=400)
        result=select_potential_candidates([poor,good],[],now=self.now)
        self.assertEqual(result[0]['url'],good['url'])
        self.assertEqual([r['potential_rank'] for r in result],[1,2])

    def test_research_bid_ceiling_never_exceeds_investment_budget(self):
        from marktplaats_potential import _profit_evidence
        reference={'status':'indicatieve_vraagprijzen',
                   'sample_size':4,'median_asking_price_eur':11000,
                   'high_price_dispersion':False}
        scenario=_profit_evidence(self.car(9101,price=800),reference,800)
        self.assertIsNotNone(scenario)
        self.assertEqual(scenario['max_buy_eur'],3000,
                         'Huge comparable asking prices never lift the EUR 3000 cap')
        self.assertGreater(scenario['net_eur'],scenario['target_eur'])

    def test_credible_but_unverified_profit_ranks_above_unknown_and_loss(self):
        # All ads remain in manual research, but not in a misleading order.
        cmp={'status':'indicatieve_vraagprijzen',
             'sample_size':5,'median_asking_price_eur':3000,
             'confidence':'goed_onderbouwde_vraagprijzen',
             'high_price_dispersion':False}
        best=self.car(9110,price=700,market_comparison=cmp)
        unchecked=self.car(9111,price=800,market_comparison=cmp,
                           description_source='meta_samenvatting')
        small=self.car(9112,price=1900,market_comparison=cmp)
        unknown=self.car(9113,price=1200)
        loss=self.car(9114,price=2700,market_comparison=cmp)
        result=select_potential_candidates([loss,unknown,small,unchecked,best],[],
                                           now=self.now)
        self.assertEqual([x['url'] for x in result],
                         [best['url'],unchecked['url'],small['url'],
                          unknown['url'],loss['url']])
        self.assertEqual([x['potential_sort'][0] for x in result],
                         [0,1,2,3,4])
        self.assertTrue(all(x.get('potential_rank')==i+1
                            for i,x in enumerate(result)))
if __name__=='__main__':
    unittest.main()


class UnsentResearchCapTests(unittest.TestCase):
    """Prevent acknowledged older ads from saturating the 100-row feed."""

    def test_delivery_reservation_exposes_fresh_eligible_cars_without_extra_requests(self):
        from scanner import comparison_research_shortlist
        now = datetime.now(timezone.utc)
        def car(i, score, **changes):
            return {
                'url': f'https://www.marktplaats.nl/v/auto-s/opel/m{i}-corsa',
                'title': 'Opel Corsa 1.2 2011',
                'description': 'Goed onderhouden, rijdt normaal. ' * 10,
                'description_source': 'pagina_tekst',
                'year': 2011, 'mileage_km': 150000, 'price': 1200,
                'price_type': 'FIXED', 'seller_type': 'particulier',
                'buyer_queue': 'verder_onderzoek', 'score': score,
                'checked_at': now.isoformat(), **changes}
        old = [car(81000 + i, 95) for i in range(120)]
        unseen = [car(82000 + i, 1) for i in range(25)]
        acknowledged = {'marktplaats:m' + str(81000 + i) for i in range(120)}
        baseline, _ = comparison_research_shortlist(
            old + unseen, now, limit=100, reserve=0)
        self.assertEqual(len(baseline), 100)
        self.assertFalse({r['url'] for r in baseline} & {r['url'] for r in unseen})
        selected, _ = comparison_research_shortlist(
            old + unseen, now, limit=100, reserve=0,
            delivered_ids=acknowledged, new_reserve=50)
        self.assertEqual(len(selected), 100)
        self.assertEqual(len({r['url'] for r in selected}), 100)
        self.assertTrue({r['url'] for r in unseen} <= {r['url'] for r in selected})

    def test_reservation_only_promotes_candidates_that_pass_real_export_checks(self):
        from scanner import comparison_research_shortlist
        now = datetime.now(timezone.utc)
        template = {
            'title': 'Opel Corsa 1.2 2011',
            'description': 'Goed onderhouden, rijdt normaal. ' * 10,
            'description_source': 'pagina_tekst',
            'year': 2011, 'mileage_km': 150000, 'price': 1200,
            'price_type': 'FIXED', 'seller_type': 'particulier',
            'buyer_queue': 'verder_onderzoek', 'score': 1,
            'checked_at': now.isoformat(),
        }
        def car(i, **changes):
            return {**template,
                    'url': f'https://www.marktplaats.nl/v/auto-s/opel/m{i}-corsa',
                    **changes}
        old = [car(83000 + i, score=95) for i in range(120)]
        valid = [car(84000 + i) for i in range(5)]
        invalid = [car(85000, seller_type='handelaar'),
                   car(85001, title='Opel Corsa motor kapot'),
                   car(85002, price=5000),
                   car(85003, checked_at=(now - timedelta(days=4)).isoformat()),
                   car(85004, mileage_km=350000)]
        acknowledged = {'marktplaats:m' + str(83000 + i) for i in range(120)}
        selected, _ = comparison_research_shortlist(
            old + valid + invalid, now, limit=100, reserve=0,
            delivered_ids=acknowledged, new_reserve=50)
        ids = {r['url'].split('/')[-1].split('-')[0] for r in selected}
        self.assertEqual(len(selected), 100)
        self.assertTrue({'m'+str(84000+i) for i in range(5)} <= ids)
        self.assertFalse({'m'+str(85000+i) for i in range(5)} & ids)

class PurchaseExportTests(unittest.TestCase):
    def test_early_prices_do_not_unlock_a_valuation_or_bid(self):
        from hunter_pro_export import candidate
        stamp = datetime.now(timezone.utc).isoformat()
        def export(n,**changes):
            prices=[dict(listing_id='m30'+str(i),year=2010,mileage_km=130000,
                         checked_at=stamp,price_eur=3250) for i in range(n)]
            data=dict(status='onvoldoende_vergelijkingen',sample_size=n,comparable_observations=prices,
                      comparable_urls=[URL.replace('m123',p['listing_id']) for p in prices])
            return candidate(dict(location="Almere",distance_almere_m=1200,url=URL,title='Opel Corsa',price_type='FIXED',price=1250,
                year=2011,mileage_km=130000,seller_type='particulier',checked_at=stamp,
                indicative_resale_eur=3000,trade_estimate=dict(resale_eur=3000,costs_eur=500,target_eur=500),
                financial_tier='uitstekend',driving_minutes_from_almere=25,
                market_comparison={**data,**changes}))
        for count in (1,2):
            c=export(count,median_asking_price_eur=3450)
            self.assertEqual(len(c['comparable_urls']),count)
            self.assertEqual(c['comparable_count'],count)
            self.assertEqual(len(c['comparable_observations']),count)
            self.assertIsNone(c['median_comparable_asking_price_eur'])
            self.assertIsNone(c['indicative_resale_eur'])
            self.assertNotIn('trade_estimate',c)
            self.assertEqual(c['financial_tier'],'onderzoek')
            self.assertEqual(c['deal_class'],'onderzoek')
        for c in (export(0),export(3),export(1,sample_size=True),export(2,comparable_observations=[]),
                  export(2,high_price_dispersion=True),export(2,ambiguous_variant_field='body'),
                  export(1,comparable_urls=[URL]),export(2,status='onvoldoende_variantgegevens')):
            self.assertEqual(c['comparable_count'],0)
            self.assertEqual(c['comparable_urls'],[])
            self.assertNotIn('comparable_observations',c)

    def test_comparables_export_only_linked_verified_numeric_observations(self):
        from hunter_pro_export import candidate
        now = datetime.now(timezone.utc)
        record = dict(listing_id='m301',price_eur=3250.50, year=2010, mileage_km=112345,
                      checked_at=now.isoformat(), seller_name='never send', description='never send')
        def export(rows):
            return candidate(dict(location="Almere",distance_almere_m=1200,url=URL,title='Opel Corsa 1.2',price_type='FIXED',price=1250,
                year=2011,mileage_km=130000,seller_type='particulier',checked_at=now.isoformat(),
                market_comparison=dict(sample_size=7,median_asking_price_eur=3500,
                    status='indicatieve_vraagprijzen',comparable_observations=rows,
                    comparable_urls=[URL.replace('m123','m'+str(i)) for i in range(301,308)])))
        valid = export([record,dict(record,listing_id='m303',checked_at=(now+timedelta(minutes=15)).isoformat())])
        self.assertEqual([x['listing_id'] for x in valid['comparable_observations']],['m301','m303'])
        self.assertNotIn('never send',str(valid))
        self.assertEqual(len(valid['comparable_urls']),6)
        self.assertNotIn('trade_estimate', valid)
        self.assertNotIn('comparable_observations',export([record,record]))
        for changes in (dict(listing_id='m123'),dict(listing_id='m307'),dict(listing_id=[]),
                        dict(price_eur=True),dict(price_eur=12001),dict(year=2014),dict(mileage_km=180001),
                        dict(checked_at=(now-timedelta(days=22)).isoformat()),dict(checked_at='bad'),
                        dict(checked_at=(now+timedelta(hours=1)).isoformat())):
            self.assertNotIn('comparable_observations',export([dict(record,**changes)]))

    def test_margin_reaches_worker_and_boundaries_remain_hard(self):
        from hunter_pro_export import candidate
        now = datetime.now(timezone.utc)
        car = dict(location="Almere",distance_almere_m=1200,url=URL,title='Opel Corsa 1.2',price_type='FIXED',price=1250,
            year=2011,mileage_km=130000,seller_type='particulier',description_source='pagina_tekst',
            description='Auto rijdt naar behoren. '*12,checked_at=now.isoformat(),
            driving_minutes_from_almere=90,
            price_history=[dict(price_eur=1450,checked_at=(now-timedelta(days=1)).isoformat())],
            market_comparison=dict(sample_size=6,median_asking_price_eur=4000,
                status='indicatieve_vraagprijzen',confidence='goed_onderbouwde_vraagprijzen',
                comparable_urls=[URL.replace('m123','m'+str(i)) for i in range(301,307)]))
        def pick(**patch):
            return select_potential_candidates([{**car,**patch}],[],now=now,max_price=9000)
        data = candidate(pick()[0])
        self.assertEqual(data['deal_class'],'uitstekend')
        self.assertEqual(data['price_history'][0]['price_eur'],1450)
        self.assertIsNone(data['confirmed_profit_eur'])
        self.assertEqual(data['trade_estimate']['net_eur'],3400-1250-data['trade_estimate']['costs_eur'])
        self.assertEqual(candidate(pick(price=2900)[0])['deal_class'],'onderzoek')
        self.assertEqual(candidate(pick(not_rechecked_this_run=True)[0])['deal_class'],'onderzoek')
        self.assertFalse(pick(price=3001))
        self.assertFalse(pick(driving_minutes_from_almere=91))
        self.assertFalse(pick(mileage_km=330001))
        self.assertIsNone(candidate({**car,'url':URL.replace('opel','volvo')}))

    def test_cost_reserves_add_up_and_never_publish_arbitrary_text(self):
        from marktplaats_potential import _profit_evidence
        from hunter_pro_export import candidate
        now = datetime.now(timezone.utc)
        record=dict(location="Almere",distance_almere_m=1200,url=URL,price_type='FIXED',price=1250,title='Opel Corsa 2011',
            year=2011,mileage_km=270000,seller_type='particulier',description_source='pagina_tekst',
            description='Airco werkt niet. Onderhoud onbekend. '+ 'Auto rijdt goed. '*13,
            apk_status='verloopt_binnen_30_dagen',checked_at=now.isoformat(),
            market_comparison=dict(sample_size=6,median_asking_price_eur=4000,
                status='indicatieve_vraagprijzen',confidence='goed_onderbouwde_vraagprijzen',
                comparable_urls=[URL.replace('m123','m'+str(i)) for i in range(301,307)]))
        evidence=_profit_evidence(record,record['market_comparison'],1250)
        parts=evidence['cost_breakdown_eur']
        self.assertEqual(sum(parts.values()),1250)
        self.assertEqual(parts['onderhoud_onzekerheid'],200)
        self.assertEqual(parts['slijtagebuffer'],150)
        self.assertEqual(parts['apk_binnen_30_dagen'],250)
        self.assertEqual(parts['airco_diagnose_en_herstelreserve'],400)
        extra=_profit_evidence(dict(record,estimated_costs_allowance_eur=1400),record['market_comparison'],1250)
        self.assertEqual(extra['cost_breakdown_eur']['aanvullende_reserve'],150)
        picked=select_potential_candidates([record],[],now=now)[0]
        self.assertEqual(candidate(picked)['trade_estimate']['cost_breakdown_eur'],parts)
        for fake in ({'transport':100},{'private':1250},{'transport':True,'slijtagebuffer':1249}):
            broken=candidate(dict(picked,trade_estimate=dict(evidence,cost_breakdown_eur=fake)))
            self.assertNotIn('cost_breakdown_eur',broken['trade_estimate'])

    def test_research_only_without_route_and_safe_comparable_links(self):
        from hunter_pro_export import candidate
        now = datetime.now(timezone.utc)
        record=dict(location="Almere",distance_almere_m=1200,url=URL,price_type='FIXED',price=1250,title='Opel Corsa 2011',
            year=2011,mileage_km=130000,seller_type='particulier',description_source='pagina_tekst',
            description='Auto rijdt naar behoren. '*12,checked_at=now.isoformat(),
            market_comparison=dict(sample_size=6,median_asking_price_eur=4000,
                status='indicatieve_vraagprijzen',confidence='goed_onderbouwde_vraagprijzen',
                comparable_urls=[URL, URL.replace('m123','m124'),URL.replace('m123','m124')+'?tracking',
                                 URL.replace('opel','toyota'),'https://example.com/']))
        picked=select_potential_candidates([record],[],now=now)[0]
        self.assertEqual(picked['deal_class'],'onderzoek')
        output=candidate({**picked,'deal_class':'uitstekend'})
        self.assertEqual(output['deal_class'],'onderzoek')
        self.assertEqual(output['comparable_urls'],[URL.replace('m123','m124')])
        self.assertGreater(output['trade_estimate']['net_eur'],500)

    def test_financial_strength_and_travel_approval_are_independent(self):
        from hunter_pro_export import candidate
        now = datetime.now(timezone.utc)
        record=dict(location="Almere",distance_almere_m=1200,url=URL,price_type='FIXED',price=1250,title='Opel Corsa 2011',
            year=2011,mileage_km=130000,seller_type='particulier',description_source='pagina_tekst',
            description='Auto rijdt naar behoren. '*12,checked_at=now.isoformat(),
            market_comparison=dict(sample_size=6,median_asking_price_eur=4000,
                status='indicatieve_vraagprijzen',confidence='goed_onderbouwde_vraagprijzen',
                comparable_urls=[URL.replace('m123','m'+str(i)) for i in range(201,207)]))
        def evaluate(**fields):
            return candidate(select_potential_candidates([{**record,**fields}],[],now=now)[0])
        self.assertEqual(evaluate()['financial_tier'],'uitstekend')
        comparison = record['market_comparison']
        for n, label in ((0,'onderzoek'),(2,'onderzoek'),(3,'mogelijk'),(4,'mogelijk'),(5,'uitstekend')):
            change = dict(comparison,comparable_urls=comparison['comparable_urls'][:n])
            car = evaluate(market_comparison=change,driving_minutes_from_almere=75)
            self.assertEqual(car['financial_tier'],label)
            self.assertEqual(car['deal_class'],label)
        self.assertEqual(evaluate()['deal_class'],'onderzoek')
        self.assertEqual(evaluate(driving_minutes_from_almere=90)['deal_class'],'uitstekend')
        self.assertEqual(evaluate(description='Kort.')['financial_tier'],'onderzoek')
        self.assertEqual(evaluate(not_rechecked_this_run=True)['financial_tier'],'onderzoek')

    def test_rechecks_are_fresh_unique_previously_acknowledged_fixed_details_only(self):
        import hunter_feed
        from unittest.mock import patch
        now = datetime.now(timezone.utc)
        start = (now-timedelta(minutes=17)).isoformat()
        earlier = (now-timedelta(hours=2)).isoformat()
        status=dict(scan_health='ok',scan_started_at=start,checked_at=now.isoformat())
        def car(i,**fields):
            return {**dict(location="Almere",distance_almere_m=1200,url=URL.replace('m123','m'+str(i)),source='marktplaats',price_type='FIXED',
              price=1250,title='Opel Corsa 2011',year=2011,mileage_km=130000,seller_type='particulier',
              seller_name='Test Persoon',description_source='pagina_tekst',
              description='Auto rijdt naar behoren. '*12,checked_at=now.isoformat()),**fields}
        rows=[car(301,price_history=[dict(checked_at=earlier,price_eur=1400)]),car(302),
              car(303,checked_at=earlier),car(304,seller_type="handelaar"),car(305,price_type="MIN_BID"),
              car(306,not_rechecked_this_run=True),car(307,reserved=True),car(308,price=3100),
              car(309,source="marktplaats_search_card"),car(310,mileage_km=330001)]
        known={'marktplaats:m'+str(i) for i in range(301,311) if i!=302}
        with patch.object(hunter_feed,"_json",return_value=rows):
            safe=hunter_feed.previously_seen_rechecks(known,status,now)
            self.assertEqual([x['id'] for x in safe],['marktplaats:m301'])
            self.assertEqual(safe[0]['price_history'][0]['price_eur'],1400)
            self.assertNotIn("seller_name",safe[0])
            self.assertNotIn("description",safe[0])
            self.assertEqual(hunter_feed.previously_seen_rechecks(known,{**status,"scan_health":"blocked"},now),[])
        with patch.object(hunter_feed,"_json",return_value=[car(i) for i in range(301,311)]):
            self.assertEqual(len(hunter_feed.previously_seen_rechecks(known,status,now)),8)
