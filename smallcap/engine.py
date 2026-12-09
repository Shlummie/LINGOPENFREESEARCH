from __future__ import annotations
import csv
import datetime as dt
import gzip
import json
from pathlib import Path
import re
import shutil
import time
from .core import Control, Database, Http, Settings, DataError, HttpFailure, Paused, ProviderBlocked, SetupRequired, atomic, digest, dump, load, now
from . import universe
from .secdata import SEC, DEFAULT_QUERIES, select_evidence, submissions_url, facts_url
from .fundamentals import normalize, numeric_sources
from .analyst import Ling


def age_days(timestamp):
    try:
        return (dt.datetime.now(dt.timezone.utc)-dt.datetime.fromisoformat(timestamp)).total_seconds()/86400
    except (ValueError,TypeError):
        return float('inf')


def needs_report(company, new_hash, settings):
    if company.get('input_hash') != new_hash or not company.get('last_report'):
        return True
    if age_days(company['last_report']) >= settings.report_max_age_days:
        return True
    old,cur = company.get('report_cap'),company.get('market_cap')
    if not old or not cur or abs(cur/old-1) >= settings.cap_change_trigger:
        return True
    if company.get('status') in ('error','paused','queued','working'):
        return True
    return False


def packet_write(path,packet):
    atomic(path,gzip.compress(json.dumps(packet,ensure_ascii=False,allow_nan=False).encode()))


def packet_read(path):
    try:
        return json.loads(gzip.decompress(path.read_bytes()))
    except (OSError,ValueError,EOFError):
        return None


def value_display(v):
    if v is None:
        return 'UNAVAILABLE'
    n = v['value']
    if v['unit']=='ratio':
        num = f'{n:,.4f}'
    else:
        num = f'{n:,.2f}' if isinstance(n,float) and n != int(n) else f'{n:,.0f}'
    return f'{num} {v["unit"]} | {v.get("start") or "instant"} to {v["end"]} | {v["method"]}'


def report_text(doc,sources,audit):
    company = doc['company']
    report = doc['analysis']
    lines = [f'# {company["symbol"]} | {company["name"]}', '',
             f'Research date: {doc["created_at"]} | Stage: {doc["kind"]} | CIK: {company["cik"]}',
             f'Market cap at research: ${company["market_cap_usd"]:,.0f} (vendor-reported)',
             f'Research priority: {report["research_priority"]}/100. NOT an investment score.',
             str(report.get('priority_reason','')), '',
             'REVIEW STATUS: machine-generated, machine-challenged research. A second call to the same model is not independent verification or proof. Do not treat this as a trading signal.', '',
             '## Canonical financial metrics']
    for key,v in doc['financials']['metrics'].items():
        lines += [f'{key}: {value_display(v)}']
    findings = {x['claim_id']:x for x in audit.get('findings',[])}
    sections = []
    for c in report['claims']:
        if c['section'] not in sections:
            sections.append(c['section'])
    for section in sections:
        lines += ['', '## '+section.replace('_',' ').title()]
        for c in report['claims']:
            if c['section']!=section:
                continue
            f = findings.get(c['id'],{})
            label = f.get('verdict','not reviewed')
            if c.get('evidence_checks'):
                label += '; CITATION CHECK FAILED'
            lines += ['', f'{c["id"]} [{c["kind"]}; auditor: {label}] {c["text"]}',
                      'Evidence: '+', '.join(c.get('source_ids',[]))]
            for q in c.get('quotes',[]):
                if isinstance(q,dict):
                    lines.append(f'  {q.get("source_id")}: "{q.get("quote","")}"')
            if f.get('reason'):
                lines.append('Audit: '+str(f['reason']))
            if c.get('evidence_checks'):
                lines.append('Structural checks: '+'; '.join(c['evidence_checks']))
    gaps = list(dict.fromkeys(doc.get('coverage_gaps',[])+report.get('data_gaps',[])+doc['financials'].get('warnings',[])))
    lines += ['', '## Coverage and limitations'] + ['- '+g for g in gaps]
    lines += ['', '## Next checks'] + ['- '+g for g in report.get('next_checks',[])]
    lines += ['', '## Source registry']
    for s in sources:
        lines += [f'{s["id"]} | {s.get("title","")} | {s.get("date","")} | {s["url"]}']
    return '\n'.join(lines)+'\n'


def persist_report(db,cik,packet,kind,report,sources,audit):
    created = now()
    document = {'created_at':created,'kind':kind,'company':packet['company'],'financials':packet['financials'],
                'analysis':report,'coverage_gaps':packet['gaps']}
    db.execute('INSERT INTO reports(cik,kind,created_at,input_hash,document,sources,audit) VALUES(?,?,?,?,?,?,?)',(
        cik,kind,created,packet['input_hash'],json.dumps(document,ensure_ascii=False),
        json.dumps(sources,ensure_ascii=False),json.dumps(audit,ensure_ascii=False)))
    flagged = bool(report.get('deterministic_evidence_issues')) or any(f['verdict']!='supported' for f in audit['findings'])
    status = ('deep' if kind=='deep' else 'screened') + ('_flags' if flagged else '')
    db.update(cik,status=status,priority=report['research_priority'],error='',last_report=created,
              input_hash=packet['input_hash'],report_cap=packet['company']['market_cap_usd'],stage=kind)
    folder = db.root / 'reports' / str(cik)
    stamp = created.replace(':','').replace('+','_')
    name = f'{stamp}_{kind}'
    dump(folder/(name+'.json'),{**document,'sources':sources,'audit':audit})
    atomic(folder/(name+'.md'),report_text(document,sources,audit).encode('utf-8'))
    return status


class Engine:
    def __init__(self,db,settings,control,callback=None):
        self.db,self.settings,self.control = db,settings,control
        self.callback = callback or (lambda kind,data:None)
        self.http = Http(db.root,settings,control,self.log)
        self.sec = SEC(self.http,db,settings,control,self.log)
        self.ling = Ling(self.http,db,settings,self.log)
        self.current = None

    def log(self,text):
        self.db.log(text)
        self.callback('log',text)

    def status(self,text):
        self.db.setmeta('engine_status',{'text':text,'at':now()})
        self.callback('status',text)

    def run(self,once=False):
        try:
            _ = self.settings.sec_agent
            self.status('Checking the exact free Ling endpoint and current pricing.')
            self.ling.guard(force=True)
            self.log('Free-only guard passed. Public access is used unless saved-key access is explicitly enabled and needed.')
            while True:
                self.cycle()
                if once or not self.settings.auto_daily:
                    self.status('Pass finished. Review Coverage for unresolved or failed records.')
                    return
                self.status(f'Pass finished. Monitoring will refresh in {self.settings.refresh_hours} hours while this app stays open.')
                self.control.wait(self.settings.refresh_hours*3600)
        except Paused:
            if self.current:
                self.db.update(self.current,status='paused')
            self.status('Paused. Completed model stages and downloaded data are saved.')
        except (SetupRequired,ProviderBlocked,HttpFailure,DataError) as e:
            if self.current:
                self.db.update(self.current,status='error',error=str(e))
            self.log(str(e))
            self.status('Needs attention: '+str(e))
            self.callback('attention',str(e))
        except Exception as e:
            # Deliberately do not dump request bodies or credentials into diagnostic logs.
            text = f'Unexpected {type(e).__name__}: {str(e)[:500]}'
            self.log(text)
            self.status('Stopped safely. '+text)
            self.callback('attention',text)
        finally:
            self.current=None
            self.sec.close()
            self.callback('finished',None)

    def cycle(self):
        self.status('Building the current exchange-listed universe.')
        coverage = universe.refresh(self.http,self.db,self.log)
        if not coverage['eligible_issuers']:
            raise DataError('No eligible issuers. Check coverage rather than accepting an empty scan.')
        self.callback('refresh',None)
        self.sec.prepare_bulk(coverage['eligible_issuers'])
        companies = self.db.rows("SELECT * FROM companies WHERE active=1 ORDER BY (last_report='') DESC, priority DESC, symbol")
        failed = 0
        for i,company in enumerate(companies,1):
            self.control.check()
            self.current=company['cik']
            if shutil.disk_usage(self.db.root).free<1_000_000_000:
                raise SetupRequired('Less than 1 GB free in the data drive. Free disk space before resuming.')
            self.status(f'Screening {i:,}/{len(companies):,}: {company["symbol"]}')
            try:
                self.screen(company)
                failed=0
            except HttpFailure as e:
                if e.status in (401,403,429):
                    raise
                failed += 1
                self.db.update(company['cik'],status='error',error=str(e))
                self.log(company['symbol']+': '+str(e))
            except DataError as e:
                failed += 1
                self.db.update(company['cik'],status='error',error=str(e))
                self.log(company['symbol']+': '+str(e))
            self.current=None
            self.callback('refresh',None)
            if failed>=3:
                raise DataError('Three consecutive companies failed. Stopping to avoid repeating a broken source/model workflow; see Activity.')
        self.db.setmeta('initial_bulk_imported',True)
        self.sec.close()
        self.current=None
        self.deep_queue()
        self.db.setmeta('last_completed_pass',now())
        self.callback('refresh',None)

    def screen(self,c):
        cik=c['cik']
        path=self.db.root/'packets'/f'{cik}.json.gz'
        old=packet_read(path)
        submissions,filings,notes=self.sec.filings(cik)
        has_annual=any(r.get('form','').removesuffix('/A') in ('10-K','20-F','40-F') for r in filings)
        if submissions.get('entityType','').lower() in ('investment','investment company') and not has_annual:
            self.db.update(cik,status='excluded_fund',error='SEC entity metadata indicates an investment fund without a corporate annual report.',last_checked=now())
            return
        filing_hash=digest([(r.get('accessionNumber'),r.get('form'),r.get('filingDate')) for r in filings])
        changed=bool(old and old.get('filing_hash')!=filing_hash)
        try:
            facts=self.sec.json(cik,'companyfacts',refresh=changed)
        except HttpFailure as e:
            if e.status!=404:
                raise
            facts={'cik':cik,'entityName':submissions.get('name',''),'facts':{}}
            notes.append('SEC companyfacts unavailable. Quantitative fields are left unknown; research relies on readable filings.')
        metrics=normalize(facts,cik,c['market_cap'])
        input_hash=digest({'version':1,'facts':facts,'filings':filing_hash})
        self.db.update(cik,metrics=json.dumps(metrics),last_checked=now())
        # A paused/failed deep pass can resume from its completed screen packet.
        if old and old.get('screen_report') and c.get('status') in ('paused','error','working') and c.get('stage','').startswith('deep') and old.get('input_hash')==input_hash:
            freshness=dict(c, status='screened')
            if not needs_report(freshness,input_hash,self.settings):
                self.db.update(cik,status='screened_flags' if old['screen_report'].get('deterministic_evidence_issues') else 'screened',error='')
                self.log(c['symbol']+': completed screen retained; resuming deep queue.')
                return
        if not needs_report(c,input_hash,self.settings) and old:
            self.log(c['symbol']+': filings/facts unchanged and report within freshness thresholds; model work skipped.')
            return
        self.db.update(cik,status='working',stage='evidence',error='')
        all_sources,docnotes=self.sec.documents(cik,filings,False)
        securities=self.db.rows("SELECT payload FROM securities WHERE cik=? AND scope='eligible'",(cik,))
        context={'cik':cik,'symbol':c['symbol'],'name':submissions.get('name') or c['name'],
                 'aliases':json.loads(c['aliases']),'market_cap_usd':c['market_cap'],'sector':c['sector'],
                 'market_cap_retrieved_at':self.db.getmeta('universe_refreshed'),
                 'sic':submissions.get('sic'),'sic_description':submissions.get('sicDescription'),
                 'entity_type':submissions.get('entityType')}
        scope_notes=[json.loads(r['payload']).get('reason','') for r in securities]
        market_source={'id':'U_market','url':'https://www.nasdaq.com/market-activity/stocks/screener',
                       'title':'Vendor market-cap and identity snapshot','date':context['market_cap_retrieved_at'],
                       'text':json.dumps(context,ensure_ascii=False),'type':'market_snapshot'}
        metric_sources=numeric_sources(metrics,cik)
        all_sources=[market_source]+metric_sources+all_sources
        gaps=list(dict.fromkeys(notes+docnotes+scope_notes+[
            'SEC-first research: no comprehensive external news search, paid earnings transcripts, or independent competitor database.',
            'No OTC universe. No claim that missing-cap or unresolved-identity listings were researched.',
            'Source retrieval is bounded, not an exhaustive reading of every historical filing or exhibit.',
            'Potential catalysts and valuation interpretations are hypotheses, not return forecasts.'
        ]))
        packet={'company':context,'financials':metrics,'filings':filings,'filing_hash':filing_hash,
                'input_hash':input_hash,'all_sources':all_sources,'gaps':gaps,'created_at':now()}
        packet_write(path,packet)
        self.db.update(cik,snapshot=str(path),stage='screen')
        chosen=select_evidence(all_sources,DEFAULT_QUERIES,self.settings.evidence_chars_screen)
        if not any(s['id'].startswith('D_') for s in chosen):
            packet['gaps'].append('NO READABLE FILING EXCERPTS: this memo is limited to structured metrics/identity.')
        report=self.ling.report(cik,context,metrics,chosen,packet['gaps'],'screen')
        self.db.update(cik,stage='screen verification')
        audit=self.ling.audit(cik,report,chosen)
        packet['screen_report']=report
        packet['screen_sources']=chosen
        packet_write(path,packet)
        status=persist_report(self.db,cik,packet,'screen',report,chosen,audit)
        self.log(f'{c["symbol"]}: {status}; research priority {report["research_priority"]}/100.')

    def deep_queue(self):
        query="SELECT * FROM companies WHERE active=1 AND status IN ('screened','screened_flags')"
        params=()
        if self.settings.deep_mode!='all':
            query+=' AND priority>=?'
            params=(self.settings.deep_threshold,)
        rows=self.db.rows(query+' ORDER BY priority DESC,symbol',params)
        self.log(f'Deep research queue: {len(rows):,} issuers. Mode: {self.settings.deep_mode}.')
        failed=0
        for i,c in enumerate(rows,1):
            self.control.check()
            self.current=c['cik']
            self.status(f'Deep research {i:,}/{len(rows):,}: {c["symbol"]}')
            try:
                self.deep(c)
                failed=0
            except HttpFailure as e:
                if e.status in (401,403,429):
                    raise
                failed+=1
                self.db.update(c['cik'],status='error',error=str(e))
                self.log(c['symbol']+': deep research failed: '+str(e))
            except DataError as e:
                failed+=1
                self.db.update(c['cik'],status='error',error=str(e))
                self.log(c['symbol']+': deep research failed: '+str(e))
            self.current=None
            self.callback('refresh',None)
            if failed>=3:
                raise DataError('Three consecutive deep-research jobs failed; stopping for inspection.')
        self.current=None

    def deep(self,c):
        cik=c['cik']
        path=self.db.root/'packets'/f'{cik}.json.gz'
        packet=packet_read(path)
        if not packet or not packet.get('screen_report'):
            raise DataError('Screen packet missing. Resume screening to rebuild evidence.')
        self.db.update(cik,status='working',stage='deep evidence')
        docs,notes=self.sec.documents(cik,packet['filings'],True)
        originals={s['id']:s for s in packet['all_sources']}
        originals.update({s['id']:s for s in docs})
        all_sources=list(originals.values())
        packet['gaps']=list(dict.fromkeys(packet['gaps']+notes))
        previous=packet['screen_report']
        queries=DEFAULT_QUERIES+previous.get('research_queries',[])[:8]
        chosen=select_evidence(all_sources,queries,self.settings.evidence_chars_deep)
        draft=self.ling.report(cik,packet['company'],packet['financials'],chosen,packet['gaps'],'deep_round_1',previous)
        # One bounded investigation/revision round. Only retrieve from the local SEC corpus.
        followups=draft.get('research_queries',[])[:8]
        more=select_evidence(all_sources,followups,40000,already={s['id'] for s in chosen}) if followups else []
        if more:
            cited={sid for claim in draft['claims'] for sid in claim.get('source_ids',[])}
            retain=[s for s in chosen if s['id'] in cited or s['id'].startswith(('M_','U_'))]
            room=self.settings.evidence_chars_deep-sum(len(s['text'])+250 for s in retain)
            added=[]
            for s in more:
                if len(s['text'])+250 <= room:
                    added.append(s)
                    room-=len(s['text'])+250
            chosen=retain+added
            draft=self.ling.report(cik,packet['company'],packet['financials'],chosen,packet['gaps'],'deep_round_2',draft)
        self.db.update(cik,stage='deep verification')
        audit=self.ling.audit(cik,draft,chosen)
        packet['all_sources']=all_sources
        packet['deep_report']=draft
        packet_write(path,packet)
        status=persist_report(self.db,cik,packet,'deep',draft,chosen,audit)
        self.log(f'{c["symbol"]}: {status}; sources and auditor findings saved.')


def safe_csv(value):
    if isinstance(value,str) and value.lstrip().startswith(('=','+','-','@','\t','\r')):
        return "'"+value
    return value


def export_database(db,directory):
    directory=Path(directory)
    directory.mkdir(parents=True,exist_ok=True)
    rows=db.rows('SELECT * FROM companies ORDER BY active DESC,priority DESC,symbol')
    fields=['symbol','name','cik','aliases','active','market_cap','sector','status','priority','last_report','last_checked','error',
            'cash','revenue_ttm','fcf_ttm','cash_to_market_cap','fcf_yield','revenue_growth_fy']
    with open(directory/'companies.csv','w',newline='',encoding='utf-8-sig') as f:
        w=csv.DictWriter(f,fieldnames=fields)
        w.writeheader()
        for r in rows:
            out={k:r.get(k) for k in fields}
            metrics=json.loads(r['metrics']).get('metrics',{})
            for key in fields[12:]:
                v=metrics.get(key)
                out[key]=v['value'] if v else None
            w.writerow({k:safe_csv(v) for k,v in out.items()})
    sec=db.rows('SELECT symbol,name,cik,exchange,market_cap,scope,reason,retrieved_at FROM securities ORDER BY scope,symbol')
    with open(directory/'universe_coverage.csv','w',newline='',encoding='utf-8-sig') as f:
        fields2=['symbol','name','cik','exchange','market_cap','scope','reason','retrieved_at']
        w=csv.DictWriter(f,fieldnames=fields2)
        w.writeheader()
        w.writerows({k:safe_csv(v) for k,v in r.items()} for r in sec)
    dump(directory/'coverage.json',db.getmeta('coverage',{}))
    with open(directory/'latest_reports.jsonl','w',encoding='utf-8') as f:
        for r in db.rows('SELECT r.* FROM reports r JOIN (SELECT cik,max(id) id FROM reports GROUP BY cik) x ON r.id=x.id'):
            f.write(json.dumps({'cik':r['cik'],'document':json.loads(r['document']),
                               'sources':json.loads(r['sources']),'audit':json.loads(r['audit'])},ensure_ascii=False)+'\n')
    return directory
