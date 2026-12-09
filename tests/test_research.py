from __future__ import annotations
import copy
import csv
import datetime as dt
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import urllib.request
from smallcap.core import Control, Database, Settings, DataError, ProviderBlocked, Paused, SetupRequired, SafeRedirect, MODEL, atomic
from smallcap.universe import number, parse_directory, exclusion, parse_mapping, combine, screener_rows
from smallcap.fundamentals import normalize, observations, ttm, TAGS
from smallcap.secdata import extract_text, chunks, select_evidence
from smallcap.analyst import json_object, free_price_present, validate_report, Ling, DISPLAY_NAME
from smallcap.engine import Engine, needs_report, safe_csv, export_database
from tests.fixtures import facts, fact, report, FakeHttp


class NumberTests(unittest.TestCase):
    def test_missing_is_not_zero(self):
        for value in (None,'','N/A','--','null',True,'NaN','Infinity'):
            with self.subTest(value=value):
                self.assertIsNone(number(value))
    def test_dollar_units(self):
        for text,value in [('$999,000,000',999e6),('$1.2B',1.2e9),('42M',42e6),('5K',5000),('0',0),('-10',-10)]:
            with self.subTest(text=text):
                self.assertEqual(number(text),value)


class UniverseTests(unittest.TestCase):
    def security(self,symbol='AAA',name='Example Common Stock'):
        return {'symbol':symbol,'name':name,'aliases':[symbol],'etf':False,'test':False,'exchange':'Nasdaq'}
    def test_incomplete_directory_rejected(self):
        with self.assertRaises(DataError):
            parse_directory('Symbol|Security Name\nAAA|Common Stock')
    def test_directory_footer_and_fields(self):
        a,t=parse_directory('Symbol|Security Name|ETF|Test Issue\nAAA|Common Stock|N|N\nFile Creation Time: test|||')
        self.assertEqual(a[0]['symbol'],'AAA')
        self.assertTrue(t.startswith('File Creation Time'))
    def test_common_lp_units_not_excluded(self):
        self.assertEqual(exclusion(self.security(name='Example Common Units Limited Partnership')),'')
    def test_non_common_instruments_excluded(self):
        for text in ('Example Warrants','Example Preferred Stock','Example Rights','Example Units each consisting of shares and warrants'):
            with self.subTest(text=text):
                self.assertTrue(exclusion(self.security(name=text)))
    def test_etf_and_test_excluded(self):
        s=self.security();s['etf']=True
        self.assertTrue(exclusion(s))
        s['etf']=False;s['test']=True
        self.assertTrue(exclusion(s))
    def test_missing_cap_remains_unresolved(self):
        r=combine([self.security()],[],{'AAA':[{'cik':1}]},'today')[0]
        self.assertEqual(r['scope'],'unresolved')
        self.assertIsNone(r['market_cap'])
    def test_exact_billion_is_outside(self):
        r=combine([self.security()],[{'symbol':'AAA','marketCap':'1000000000'}],{'AAA':[{'cik':1}]},'today')[0]
        self.assertEqual(r['scope'],'above_limit')
    def test_ambiguous_identity_not_guessed(self):
        r=combine([self.security()],[{'symbol':'AAA','marketCap':'100M'}],{'AAA':[{'cik':1},{'cik':2}]},'today')[0]
        self.assertEqual(r['scope'],'unresolved')
        self.assertIsNone(r['cik'])
    def test_share_class_boundary_conflict(self):
        sec=[self.security('AAA.A'),self.security('AAA.B')]
        q=[{'symbol':'AAA-A','marketCap':'900M'},{'symbol':'AAA-B','marketCap':'1.1B'}]
        mapping={'AAAA':[{'cik':1}],'AAAB':[{'cik':1}]}
        r=combine(sec,q,mapping,'today')
        self.assertTrue(all(x['scope']=='unresolved' for x in r))
    def test_duplicate_cap_not_added(self):
        sec=[self.security('AAA.A'),self.security('AAA.B')]
        q=[{'symbol':'AAA-A','marketCap':'600M'},{'symbol':'AAA-B','marketCap':'600M'}]
        r=combine(sec,q,{'AAAA':[{'cik':1}],'AAAB':[{'cik':1}]},'today')
        self.assertTrue(all(x['scope']=='eligible' for x in r))
        self.assertEqual(max(x['market_cap'] for x in r),600e6)
    def test_mapping_schema_fails_closed(self):
        with self.assertRaises(DataError):
            parse_mapping({'unexpected':[]})
    def test_market_data_contract_fixture(self):
        rows,times,total=screener_rows(FakeHttp(),lambda _:None)
        self.assertEqual(len(rows),500)
        self.assertEqual(total,500)


class FinancialTests(unittest.TestCase):
    def calc(self,f=None):
        return normalize(f or facts(),42,200_000_000,'2026-09-30')
    def test_ttm_uses_ytd_bridge_not_four_cumulative_quarters(self):
        m=self.calc()['metrics']
        self.assertEqual(m['revenue_ttm']['value'],120_000_000)
        self.assertEqual(m['revenue_ttm']['method'],'annual + current YTD - prior comparable YTD')
    def test_fcf_computed_in_code(self):
        m=self.calc()['metrics']
        self.assertEqual(m['cfo_ttm']['value'],35_000_000)
        self.assertEqual(m['capex_ttm']['value'],15_000_000)
        self.assertEqual(m['fcf_ttm']['value'],20_000_000)
    def test_complete_debt_components_and_ratios(self):
        m=self.calc()['metrics']
        self.assertEqual(m['total_debt']['value'],30_000_000)
        self.assertEqual(m['net_cash']['value'],15_000_000)
        self.assertAlmostEqual(m['cash_to_market_cap']['value'],0.225)
        self.assertEqual(m['current_ratio']['value'],2)
    def test_missing_debt_not_zero_or_clean_balance_sheet(self):
        f=facts();del f['facts']['us-gaap']['DebtCurrent']
        m=self.calc(f)['metrics']
        self.assertIsNone(m['total_debt'])
        self.assertIsNone(m['net_cash'])
        self.assertIsNone(m['simple_ev'])
    def test_mismatched_cash_debt_date_withholds_net_cash(self):
        f=facts()
        f['facts']['us-gaap']['CashAndCashEquivalentsAtCarryingValue']['units']['USD'][0]['end']='2026-03-31'
        self.assertIsNone(self.calc(f)['metrics']['net_cash'])
    def test_mixed_currency_no_fcf(self):
        f=facts()
        u=f['facts']['us-gaap']['PaymentsToAcquirePropertyPlantAndEquipment']['units']
        u['EUR']=u.pop('USD')
        self.assertIsNone(self.calc(f)['metrics']['fcf_ttm'])
    def test_negative_capex_not_abs_converted(self):
        f=facts()
        for o in f['facts']['us-gaap']['PaymentsToAcquirePropertyPlantAndEquipment']['units']['USD']:
            o['val']=-o['val']
        self.assertIsNone(self.calc(f)['metrics']['fcf_ttm'])
    def test_wrong_entity_rejected(self):
        f=facts();f['cik']=43
        with self.assertRaises(DataError):
            self.calc(f)
    def test_future_information_excluded(self):
        f=facts()
        o=fact(999e9,None,'2026-06-30','2027-01-01')
        f['facts']['us-gaap']['CashAndCashEquivalentsAtCarryingValue']['units']['USD'].append(o)
        self.assertEqual(self.calc(f)['metrics']['cash']['value'],45_000_000)
    def test_restated_fact_wins_without_duplicate_summing(self):
        f=facts()
        o=fact(46e6,None,'2026-06-30','2026-09-01','10-Q/A')
        f['facts']['us-gaap']['CashAndCashEquivalentsAtCarryingValue']['units']['USD'].append(o)
        self.assertEqual(self.calc(f)['metrics']['cash']['value'],46_000_000)
    def test_no_currency_conversion_invented(self):
        f=facts()
        for tag in f['facts']['us-gaap'].values():
            tag['units']['EUR']=tag['units'].pop('USD')
        m=self.calc(f)['metrics']
        self.assertIsNotNone(m['fcf_ttm'])
        self.assertIsNone(m['cash_to_market_cap'])
        self.assertIsNone(m['simple_ev'])
    def test_missing_annual_no_ytd_mislabel(self):
        f=facts()
        r=f['facts']['us-gaap']['RevenueFromContractWithCustomerExcludingAssessedTax']['units']['USD']
        r[:]=[x for x in r if x['form']!='10-K']
        self.assertIsNone(self.calc(f)['metrics']['revenue_ttm'])
    def test_comparable_fcf_period_required(self):
        f=facts()
        vals=f['facts']['us-gaap']['PaymentsToAcquirePropertyPlantAndEquipment']['units']['USD']
        vals[:]=[x for x in vals if x['form']=='10-K']
        self.assertIsNone(self.calc(f)['metrics']['fcf_ttm'])
    def test_reported_quarters_contiguous(self):
        r=[]
        for a,b,n in [('2025-07-01','2025-09-30',1),('2025-10-01','2025-12-31',2),('2026-01-01','2026-03-31',3),('2026-04-01','2026-06-30',4)]:
            x=fact(n,a,b);x['value']=x.pop('val');x['unit']='USD';x['tag']='example'
            r.append(x)
        self.assertEqual(ttm(r)['value'],10)
        r.pop(1)
        self.assertIsNone(ttm(r))
    def test_zero_revenue_no_infinite_ratio(self):
        f=facts()
        for x in f['facts']['us-gaap']['RevenueFromContractWithCustomerExcludingAssessedTax']['units']['USD']:
            x['val']=0
        m=self.calc(f)['metrics']
        self.assertIsNone(m['simple_ev_to_sales'])
        self.assertIsNone(m['operating_margin'])


class EvidenceTests(unittest.TestCase):
    def test_hidden_instructions_and_scripts_not_text(self):
        raw=b'<html><head><script>secret</script></head><body><p>Visible facts.</p><div style="display: none">hidden</div><ix:hidden>xbrl</ix:hidden></body></html>'
        text=extract_text(raw)
        self.assertIn('Visible facts.',text)
        self.assertNotIn('secret',text)
        self.assertNotIn('hidden',text)
        self.assertNotIn('xbrl',text)
    def test_table_cells_have_separators(self):
        text=extract_text(b'<table><tr><td>Cash</td><td>123</td><td>USD</td></tr></table>')
        self.assertIn('|',text)
        self.assertNotIn('Cash123USD',text)
    def test_pdf_not_silently_misparsed(self):
        with self.assertRaises(DataError):
            extract_text(b'%PDF-1.7 fake')
    def test_chunk_offsets_and_budget(self):
        text='Synthetic financial statement with cash and debt. '*1000
        docs=chunks(text,'abc',{'url':'https://www.sec.gov/fake','date':'2026-09-01'})
        self.assertTrue(len(docs)>2)
        for d in docs:
            self.assertEqual(d['text'],text[d['char_start']:d['char_end']].strip())
        selected=select_evidence(docs,['cash debt'],9000)
        self.assertLessEqual(sum(len(x['text'])+250 for x in selected),9000)
    def test_valid_quotes_accepted(self):
        s=[{'id':'D_1','text':'This is a synthetic source. Revenue is not a real value.'}]
        r=validate_report(report(s),s)
        self.assertEqual(r['deterministic_evidence_issues'],[])
    def test_invented_quotes_flagged_not_deleted(self):
        s=[{'id':'D_1','text':'This is a synthetic source with no profit figure.'}]
        r=report(s)
        r['claims'][0]['quotes'][0]['quote']='The company earned a billion dollars.'
        out=validate_report(r,s)
        self.assertTrue(out['deterministic_evidence_issues'])
        self.assertEqual(len(out['claims']),1)
    def test_unknown_source_not_accepted(self):
        s=[{'id':'D_1','text':'Synthetic source. No guaranteed returns are established.'}]
        r=report(s)
        r['claims'][0]['source_ids']=['INVENTED']
        self.assertTrue(validate_report(r,s)['deterministic_evidence_issues'])
    def test_duplicate_claims_rejected(self):
        s=[{'id':'D_1','text':'Synthetic source text long enough for a citation.'}]
        r=report(s);r['claims'].append(copy.deepcopy(r['claims'][0]))
        with self.assertRaises(DataError):
            validate_report(r,s)
    def test_json_fences_and_thinking(self):
        self.assertEqual(json_object('<think>private scratch</think>```json\n{"a":1}\n```'),{'a':1})
    def test_nonfinite_json_rejected(self):
        with self.assertRaises(DataError):
            json_object('{"a":NaN}')


class SafetyAndStateTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.root=Path(self.tmp.name)
        self.db=Database(self.root)
    def tearDown(self):
        self.db.close();self.tmp.cleanup()
    def test_paid_model_price_not_accepted(self):
        self.assertFalse(free_price_present(f'<table><tr><td>{DISPLAY_NAME}</td><td>$1</td><td>Free</td></tr></table>'))
    def test_free_price_requires_matching_row(self):
        self.assertTrue(free_price_present(f'<table><tr><td>{DISPLAY_NAME}</td><td>Free</td><td>Free</td></tr></table>'))
        self.assertFalse(free_price_present('Ling is probably free'))
    def test_removed_model_stops(self):
        http=FakeHttp();http.catalog=[]
        with self.assertRaises(ProviderBlocked):
            Ling(http,self.db,Settings(),lambda _:None).guard(True)
        self.assertEqual(http.models_calls,0)
    def test_price_change_stops_before_generation(self):
        http=FakeHttp();http.price_free=False
        with self.assertRaises(ProviderBlocked):
            Ling(http,self.db,Settings(),lambda _:None).guard(True)
        self.assertEqual(http.models_calls,0)
    def test_pause_interrupts_wait(self):
        c=Control();c.stop.set()
        with self.assertRaises(Paused):
            c.wait(1000)
    def test_contact_header_injection_rejected(self):
        with self.assertRaises(SetupRequired):
            _=Settings(sec_contact='a@example.com\r\nHeader: bad').sec_agent
    def test_contact_missing_rejected(self):
        with self.assertRaises(SetupRequired):
            _=Settings().sec_agent
    def test_redirect_does_not_forward_credentials_cross_origin(self):
        r=urllib.request.Request('https://opencode.ai/zen/v1/chat/completions',headers={'Authorization':'Bearer private-test'})
        with self.assertRaises(DataError):
            SafeRedirect().redirect_request(r,None,302,'Found',{},'https://attacker.example/capture')
    def test_stage_cache_survives_db_reopen(self):
        self.db.stage_set('abc',{'done':True})
        self.db.close();self.db=Database(self.root)
        self.assertEqual(self.db.stage_get('abc'),{'done':True})
    def test_unchanged_recent_report_skipped(self):
        from smallcap.core import now
        c={'input_hash':'same','last_report':now(),'report_cap':100,'market_cap':105,'status':'deep'}
        self.assertFalse(needs_report(c,'same',Settings()))
        self.assertTrue(needs_report(c,'new',Settings()))
        c['market_cap']=130
        self.assertTrue(needs_report(c,'same',Settings()))
    def test_csv_formula_injection_neutralized(self):
        self.assertTrue(safe_csv('=HYPERLINK("bad")').startswith("'"))
        self.assertTrue(safe_csv('@SUM(1)').startswith("'"))
        self.assertEqual(safe_csv(-12),-12)
    def test_default_does_not_read_account_keys(self):
        http=FakeHttp()
        ling=Ling(http,self.db,Settings(),lambda _:None)
        with patch('smallcap.analyst.opencode_key',side_effect=AssertionError('must not read credentials')):
            result=ling.report(42,{}, {},[{'id':'D_1','text':'This is synthetic evidence used only in software testing.'}],[],'screen')
        self.assertTrue(result['claims'])
    def test_end_to_end_fixture_screen_deep_export_and_incremental_skip(self):
        s=Settings(sec_contact='fixture@example.com',bulk_initial=False,auto_daily=False)
        http=FakeHttp()
        engine=Engine(self.db,s,Control())
        engine.http=http;engine.sec.http=http;engine.ling.http=http
        engine.run(once=True)
        c=self.db.rows('SELECT * FROM companies WHERE active=1')
        self.assertEqual(len(c),1)
        self.assertEqual(c[0]['status'],'deep')
        self.assertEqual(self.db.getmeta('coverage')['security_counts']['above_limit'],499)
        self.assertGreaterEqual(http.models_calls,3)
        before=http.models_calls
        e2=Engine(self.db,s,Control())
        e2.http=http;e2.sec.http=http;e2.ling.http=http
        e2.run(once=True)
        self.assertEqual(http.models_calls,before,'Unchanged issuer should not trigger model work')
        out=export_database(self.db,self.root/'export')
        self.assertTrue((out/'latest_reports.jsonl').exists())
        with open(out/'companies.csv',encoding='utf-8-sig',newline='') as f:
            r=next(csv.DictReader(f))
        self.assertEqual(float(r['cash']),45e6)
        self.assertEqual(float(r['fcf_ttm']),20e6)
        self.assertEqual(len(self.db.rows('SELECT * FROM reports')),2)
    def test_resume_interrupted_deep_reuses_screen(self):
        s=Settings(sec_contact='fixture@example.com',bulk_initial=False,auto_daily=False)
        http=FakeHttp()
        e=Engine(self.db,s,Control());e.http=http;e.sec.http=http;e.ling.http=http
        e.run(once=True)
        before=http.models_calls
        self.db.update(42,status='paused',stage='deep verification')
        e2=Engine(self.db,s,Control());e2.http=http;e2.sec.http=http;e2.ling.http=http
        e2.run(once=True)
        self.assertEqual(http.models_calls,before)
        self.assertEqual(self.db.rows('SELECT status FROM companies WHERE cik=42')[0]['status'],'deep')


if __name__=='__main__':
    unittest.main()
