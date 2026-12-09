"""Synthetic UI fixtures. Never loaded by the live research path."""
import json
from .core import now
from .engine import persist_report


def seed_demo(db):
    if db.getmeta('demo_seeded'):
        return
    examples=[('DEMO-A','SYNTHETIC: Desert Sensor Works',285_000_000,84,92_000_000,18_000_000),
              ('DEMO-B','SYNTHETIC: Mesa Lab Instruments',610_000_000,72,48_000_000,-12_000_000),
              ('DEMO-C','SYNTHETIC: Canyon Components',170_000_000,41,71_000_000,9_000_000)]
    for i,(symbol,name,cap,priority,cash,fcf) in enumerate(examples,1):
        cik=9000000000+i
        def v(n,unit='USD',method='SYNTHETIC DEMO VALUE'):
            return {'value':n,'unit':unit,'start':None,'end':'2026-06-30','method':method,'inputs':[]}
        metrics={'cash':v(cash),'revenue_ttm':v(cap*0.65),'fcf_ttm':v(fcf),
                 'cash_to_market_cap':v(cash/cap,'ratio'),'fcf_yield':v(fcf/cap,'ratio'),
                 'total_debt':None,'simple_ev':None}
        financials={'cik':cik,'metrics':metrics,'annual_history':{},'warnings':['ALL VALUES ARE SYNTHETIC TEST DATA.'],'as_of':'2026-09-30'}
        company={'symbol':symbol,'name':name,'cik':cik,'market_cap_usd':cap,'sector':'Synthetic fixtures'}
        db.execute('INSERT INTO companies(cik,symbol,name,aliases,market_cap,sector,metrics,active) VALUES(?,?,?,?,?,?,?,1)',(
            cik,symbol,name,json.dumps([symbol]),cap,'Synthetic fixtures',json.dumps(financials)))
        text=(f'SYNTHETIC FIXTURE, NOT A REAL FILING. {name} is an invented example for interface testing. '
              f'Its fictional cash balance is {cash} USD. Its fictional trailing free cash flow is {fcf} USD. '
              'No total debt figure has been supplied. No real investment conclusion can be drawn from this fixture.')
        source={'id':'D_DEMO_0001','url':'https://www.sec.gov/','title':'SYNTHETIC TEST FIXTURE, NOT SEC DATA',
                'date':'2026-06-30','text':text,'type':'synthetic'}
        report={'research_priority':priority,'priority_reason':'Synthetic research-priority example, not a real stock ranking.',
                'claims':[{'id':'C1','section':'business','kind':'fact','text':'This is an invented company for testing the desktop research workflow.',
                           'source_ids':[source['id']],'quotes':[{'source_id':source['id'],'quote':'SYNTHETIC FIXTURE, NOT A REAL FILING.'}],'evidence_checks':[]},
                          {'id':'C2','section':'risk','kind':'inference','text':'A clean net-cash claim cannot be established because total debt is unknown.',
                           'source_ids':[source['id']],'quotes':[{'source_id':source['id'],'quote':'No total debt figure has been supplied.'}],'evidence_checks':[]}],
                'research_queries':['debt maturity covenants'],'data_gaps':['Demo only. No live source or model call occurred.'],
                'next_checks':['Run the live app to begin real, sourced research.'],'deterministic_evidence_issues':[]}
        audit={'findings':[{'claim_id':c['id'],'verdict':'supported','reason':'Synthetic fixture check only, not real-world verification.',
                            'source_ids':[source['id']]} for c in report['claims']], 'overall_notes':['DEMO']}
        packet={'company':company,'financials':financials,'input_hash':'demo','gaps':['ALL DISPLAYED RESEARCH IS SYNTHETIC.']}
        persist_report(db,cik,packet,'deep' if i<3 else 'screen',report,[source],audit)
    db.setmeta('coverage',{'retrieved_at':now(),'eligible_issuers':3,'security_counts':{'eligible':3,'unresolved':1},
                           'limits':['SYNTHETIC OFFLINE FIXTURE. No real-market coverage is represented.']})
    db.setmeta('universe_refreshed',now())
    db.setmeta('demo_seeded',True)
    db.log('Offline demo loaded. All companies, amounts, sources and findings are synthetic.')
