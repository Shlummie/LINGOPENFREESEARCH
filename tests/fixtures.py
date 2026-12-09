from __future__ import annotations
import copy
import json
from smallcap.core import MODEL, DataError, now
from smallcap.analyst import DISPLAY_NAME
from smallcap import universe


def fact(value,start,end,filed='2026-08-01',form='10-Q',accn='0000000042-26-000001'):
    r={'val':value,'end':end,'filed':filed,'form':form,'accn':accn}
    if start:
        r['start']=start
    return r


def facts():
    def duration(a,c,p):
        return [fact(a,'2025-01-01','2025-12-31','2026-02-20','10-K'),
                fact(p,'2025-01-01','2025-06-30'),fact(c,'2026-01-01','2026-06-30')]
    unit=lambda values:{'units':{'USD':values}}
    return {'cik':42,'entityName':'SYNTHETIC COMPANY','facts':{'us-gaap':{
        'RevenueFromContractWithCustomerExcludingAssessedTax':unit(duration(100_000_000,60_000_000,40_000_000)),
        'NetCashProvidedByUsedInOperatingActivities':unit(duration(30_000_000,20_000_000,15_000_000)),
        'PaymentsToAcquirePropertyPlantAndEquipment':unit(duration(12_000_000,9_000_000,6_000_000)),
        'NetIncomeLoss':unit(duration(10_000_000,7_000_000,4_000_000)),
        'CashAndCashEquivalentsAtCarryingValue':unit([fact(45_000_000,None,'2026-06-30')]),
        'DebtCurrent':unit([fact(10_000_000,None,'2026-06-30')]),
        'LongTermDebtNoncurrent':unit([fact(20_000_000,None,'2026-06-30')]),
        'AssetsCurrent':unit([fact(80_000_000,None,'2026-06-30')]),
        'LiabilitiesCurrent':unit([fact(40_000_000,None,'2026-06-30')]),
    }}}


def report(sources,priority=75):
    s=next((x for x in sources if x['id'].startswith('D_')),sources[0])
    return {'research_priority':priority,'priority_reason':'Synthetic fixture testing.',
            'claims':[{'id':'C1','section':'risk','kind':'fact','text':'The supplied fixture is synthetic, not a real filing.',
                       'source_ids':[s['id']],'quotes':[{'source_id':s['id'],'quote':s['text'][:90]}]}],
            'research_queries':['synthetic risk cash'],'data_gaps':['Synthetic test data.'],'next_checks':['Fixture only.']}


class FakeHttp:
    """Contract fixture, not a live endpoint test. Uses no network."""
    def __init__(self):
        self.calls=[]
        self.models_calls=0
        self.facts=facts()
        self.price_free=True
        self.catalog=[{'id':MODEL}]
        self.stamp=now()

    def fetch(self,url,**kwargs):
        self.calls.append(('GET',url))
        if url==universe.LISTED:
            lines=['Symbol|Security Name|Market Category|Test Issue|Financial Status|Round Lot Size|ETF|NextShares']
            lines += [f'SYN{i:03d}|SYNTHETIC {i} Common Stock|Q|N|N|100|N|N' for i in range(500)]
            return ('\n'.join(lines)+'\nFile Creation Time: 0930202615:00|||||||').encode()
        if url==universe.OTHER:
            return b'ACT Symbol|Security Name|Exchange|CQS Symbol|ETF|Round Lot Size|Test Issue|NASDAQ Symbol\nFile Creation Time: 0930202615:00|||||||'
        if url=='https://opencode.ai/docs/zen/':
            price='Free' if self.price_free else '$1.00'
            return f'<table><tr><td>{DISPLAY_NAME}</td><td>{price}</td><td>{price}</td></tr></table>'.encode()
        if '/Archives/edgar/data/42/' in url:
            return (b'<html><body><h1>SYNTHETIC FIXTURE, NOT A REAL FILING.</h1><p>This synthetic company reported '
                    b'revenue growth and cash flow, but its business risks and cash requirements remain hypothetical. '
                    b'This fixture is for software testing only. Do not use it to make investment decisions.</p></body></html>')
        raise DataError('Unexpected fixture fetch '+url)

    def json(self,url,**kwargs):
        self.calls.append(('JSON',url))
        if url.endswith('/models'):
            return {'data':copy.deepcopy(self.catalog)}
        if url.endswith('/chat/completions'):
            self.models_calls+=1
            payload=kwargs['payload']
            assert payload['model']==MODEL
            assert kwargs['extra']['Authorization']=='Bearer public'
            inp=json.loads(payload['messages'][1]['content'])
            if 'draft' in inp:
                obj={'findings':[{'claim_id':c['id'],'verdict':'supported','reason':'Synthetic fixture only.','source_ids':c['source_ids']}
                                 for c in inp['draft']['claims']],'overall_notes':['Fixture verification, not live.']}
            else:
                obj=report(inp['evidence'])
            return {'model':MODEL,'choices':[{'finish_reason':'stop','message':{'content':json.dumps(obj)}}],
                    'usage':{'prompt_tokens':100,'completion_tokens':50}}
        if url==universe.MAPPING:
            return {'fields':['cik','name','ticker','exchange'],
                    'data':[[42+i,f'SYNTHETIC {i}',f'SYN{i:03d}','Nasdaq'] for i in range(500)]}
        if url.startswith(universe.SCREENER):
            return {'data':{'totalrecords':'500','asOf':'Synthetic fixture, not a quote time',
                            'table':{'rows':[{'symbol':f'SYN{i:03d}','name':f'SYNTHETIC {i}',
                                             'marketCap':'200000000' if i==0 else '2000000000','lastsale':'$10','sector':'Synthetic'} for i in range(500)]}}}
        if url=='https://data.sec.gov/submissions/CIK0000000042.json':
            return {'cik':42,'name':'SYNTHETIC COMPANY','entityType':'operating','sic':'3570','sicDescription':'Synthetic fixture',
                    'filings':{'recent':{'accessionNumber':['0000000042-26-000001','0000000042-26-000002'],
                                         'form':['10-K','10-Q'],'filingDate':['2026-02-20','2026-08-01'],
                                         'primaryDocument':['annual.htm','quarter.htm']},'files':[]}}
        if url=='https://data.sec.gov/api/xbrl/companyfacts/CIK0000000042.json':
            return copy.deepcopy(self.facts)
        raise DataError('Unexpected fixture JSON '+url)

    def cache_meta(self,url):
        return {'retrieved_at':self.stamp}
