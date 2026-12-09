from __future__ import annotations
import datetime as dt
from html.parser import HTMLParser
import json
from pathlib import Path
import re
import shutil
import time
import urllib.parse
import zipfile
from .core import DataError, HttpFailure, digest, dump, load, now

BULK = {
    'companyfacts':'https://www.sec.gov/Archives/edgar/daily-index/xbrl/companyfacts.zip',
    'submissions':'https://www.sec.gov/Archives/edgar/daily-index/bulkdata/submissions.zip',
}


def submissions_url(cik):
    return f'https://data.sec.gov/submissions/CIK{int(cik):010d}.json'


def facts_url(cik):
    return f'https://data.sec.gov/api/xbrl/companyfacts/CIK{int(cik):010d}.json'


class TextExtractor(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts, self.stack, self.hidden = [], [], 0

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        style = re.sub(r'\s+', '', attrs.get('style','')).lower()
        hide = tag in ('script','style','head','ix:hidden','ix:header','noscript') or 'display:none' in style or 'visibility:hidden' in style or 'hidden' in attrs
        # HTML void tags have no closing tags and must not corrupt hidden nesting.
        if tag not in ('br','hr','img','input','meta','link','wbr','source','area','base','embed','param','col'):
            self.stack.append((tag,hide))
            if hide:
                self.hidden += 1
        if not self.hidden:
            if tag in ('p','div','tr','h1','h2','h3','h4','li','br','section'):
                self.parts.append('\n')
            elif tag in ('td','th'):
                self.parts.append(' | ')

    def handle_startendtag(self, tag, attrs):
        if tag == 'br' and not self.hidden:
            self.parts.append('\n')

    def handle_endtag(self, tag):
        for i in range(len(self.stack)-1,-1,-1):
            if self.stack[i][0] == tag:
                self.hidden -= sum(int(h) for _,h in self.stack[i:])
                del self.stack[i:]
                break
        if not self.hidden and tag in ('p','div','tr','h1','h2','h3','h4','li','section'):
            self.parts.append('\n')
        elif not self.hidden and tag in ('td','th'):
            self.parts.append(' | ')

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)

    def text(self):
        lines = [re.sub(r'[ \t\r\f\v\xa0]+',' ',x).strip() for x in ''.join(self.parts).split('\n')]
        return '\n'.join(x for x in lines if x)


def extract_text(raw):
    if raw[:4] == b'%PDF':
        raise DataError('PDF/scanned exhibit is not parsed in this version; recorded as an evidence gap.')
    try:
        text = raw.decode('utf-8-sig')
    except UnicodeDecodeError:
        text = raw.decode('cp1252',errors='replace')
    p = TextExtractor()
    p.feed(text)
    return p.text()


def chunks(text, docid, metadata, size=4200, overlap=250):
    out, start, index = [], 0, 0
    while start < len(text):
        end = min(len(text),start+size)
        if end < len(text):
            cut = text.rfind('\n',start+size//2,end)
            if cut > start:
                end = cut
        block = text[start:end].strip()
        if block:
            out.append({**metadata, 'id':f'D_{docid}_{index:04d}', 'text':block, 'char_start':start,
                        'char_end':end, 'type':'filing_excerpt'})
            index += 1
        if end >= len(text):
            break
        start = max(start+1,end-overlap)
    return out


def select_evidence(sources, queries, budget, already=None):
    """Local lexical retrieval, no arbitrary remote URLs or model tool execution."""
    already = already or set()
    terms = [set(re.findall(r'[a-z0-9]{3,}', q.lower())) for q in queries if isinstance(q,str)]
    metric = [s for s in sources if s['id'].startswith(('M_', 'U_')) and s['id'] not in already]
    docs = [s for s in sources if s['id'] not in already and s not in metric]
    scored = []
    for s in docs:
        words = set(re.findall(r'[a-z0-9]{3,}',s['text'].lower()))
        score = sum(len(t & words)/max(1,len(t)) for t in terms)
        score += 0.03 if s.get('char_start') == 0 else 0
        scored.append((score,s.get('date',''),s))
    ranked = sorted(scored,key=lambda x:(x[0],x[1]),reverse=True)
    # Round-robin by document so one repetitive annual report does not crowd out all events.
    buckets = {}
    for _,_,s in ranked:
        buckets.setdefault(s.get('url'),[]).append(s)
    order = list(metric)
    while buckets:
        for key in list(buckets):
            order.append(buckets[key].pop(0))
            if not buckets[key]:
                del buckets[key]
    chosen, used = [], 0
    for s in order:
        length = len(s['text']) + 250
        if used + length <= budget:
            chosen.append(s)
            used += length
    return chosen


DEFAULT_QUERIES = [
    'business products customers revenue operating results gross margin guidance',
    'liquidity cash operating cash flows debt covenant maturity going concern substantial doubt',
    'dilution convertible securities warrants stock offering at the market financing reverse stock split',
    'material weakness internal controls related party transactions litigation risk factors',
    'merger acquisition strategic alternatives contract backlog approval clinical trial catalyst outlook',
]


class SEC:
    def __init__(self,http,db,settings,control,log):
        self.http,self.db,self.settings,self.control,self.log = http,db,settings,control,log
        self.archives = {}

    def prepare_bulk(self, count):
        if count < 250 or not self.settings.bulk_initial or self.db.getmeta('initial_bulk_imported',False):
            return
        root = self.db.root / 'cache/bulk'
        root.mkdir(parents=True,exist_ok=True)
        if shutil.disk_usage(root).free < 25_000_000_000:
            self.log('Less than 25 GB free: using throttled per-company SEC APIs instead of bulk archives.')
            return
        for kind,url in BULK.items():
            p = root / (kind + '.zip')
            meta = load(root/(kind+'.json'),{})
            valid = p.exists() and time.time()-meta.get('downloaded',0)<26*3600
            if not valid:
                self.log('Initial bulk import: downloading ' + kind + '.zip. This may take substantial time and disk space.')
                try:
                    self.http.download(url,p)
                    dump(root/(kind+'.json'),{'downloaded':time.time(),'retrieved_at':now(),'url':url})
                except HttpFailure as e:
                    if e.status in (401,403,429):
                        raise
                    self.log('Bulk archive unavailable; using individual SEC APIs.')
                    continue
                except DataError:
                    self.log('Bulk archive unavailable or interrupted; using individual SEC APIs.')
                    continue
            try:
                z = zipfile.ZipFile(p)
                self.archives[kind] = z
            except zipfile.BadZipFile:
                self.log('Invalid bulk ZIP; falling back to per-company SEC data.')
                p.unlink(missing_ok=True)
        # Mark only after processing; a pause/restart can resume the same initial import.

    def json(self,cik,kind,refresh=False):
        url = facts_url(cik) if kind == 'companyfacts' else submissions_url(cik)
        z = self.archives.get(kind)
        if z is not None and not refresh:
            filename = f'CIK{int(cik):010d}.json'
            try:
                item = z.getinfo(filename)
                if item.file_size > 70_000_000:
                    raise DataError('Oversized single-company archive record.')
                b = z.read(filename)
                self.http.cache_put(url,b,source='SEC nightly bulk archive (not live intraday)')
                return json.loads(b)
            except KeyError:
                pass
        return self.http.json(url,ttl=0 if refresh else 8*3600,max_bytes=70_000_000)

    def filings(self,cik):
        obj = self.json(cik,'submissions')
        if int(obj.get('cik',-1)) != int(cik):
            raise DataError('SEC submissions identity mismatch.')
        recent = obj.get('filings',{}).get('recent',{})
        rows = self._unpack(recent)
        notes = []
        cutoff = (dt.date.today()-dt.timedelta(days=800)).isoformat()
        recent_dates = [r.get('filingDate','') for r in rows]
        # API recent arrays can be dominated by Form 4. Pull older shards when needed.
        if not recent_dates or min(recent_dates) > cutoff:
            shards = [f for f in obj.get('filings',{}).get('files',[]) if f.get('filingTo','') >= cutoff]
            if len(shards)>12:
                notes.append('Historical filing shard limit reached; older filing metadata may be incomplete.')
            for f in shards[:12]:
                name = f.get('name','')
                if not re.fullmatch(r'CIK\d+-submissions-\d+\.json',name):
                    notes.append('Unexpected SEC history filename skipped.')
                    continue
                old = self.http.json('https://data.sec.gov/submissions/'+name,ttl=24*3600)
                rows.extend(self._unpack(old))
        unique = {r.get('accessionNumber'):r for r in rows if r.get('accessionNumber')}
        rows = sorted(unique.values(),key=lambda r:(r.get('filingDate',''),r.get('accessionNumber','')),reverse=True)
        return obj, rows, notes

    @staticmethod
    def _unpack(data):
        if not isinstance(data,dict):
            return []
        return [{k:v[i] for k,v in data.items() if isinstance(v,list) and i<len(v)}
                for i in range(len(data.get('accessionNumber',[])))]

    def chosen_filings(self,rows,deep=False):
        annual,quarter,event,capital,insider,proxy = [],[],[],[],[],[]
        cutoff = (dt.date.today()-dt.timedelta(days=self.settings.event_days)).isoformat()
        for row in rows:
            form = row.get('form','')
            base = form.removesuffix('/A')
            if base in ('10-K','20-F','40-F'):
                annual.append(row)
            elif base == '10-Q':
                quarter.append(row)
            elif row.get('filingDate','') >= cutoff:
                if base in ('8-K','6-K'):
                    event.append(row)
                elif base in ('S-1','S-3','F-1','F-3','424B5','424B3','SC 13D','SC 13G'):
                    capital.append(row)
                elif base == '4':
                    insider.append(row)
                elif base == 'DEF 14A':
                    proxy.append(row)
        chosen = annual[:(3 if deep else 2)] + quarter[:(4 if deep else 1)]
        chosen += event[:self.settings.max_events_deep if deep else self.settings.max_events_screen]
        if deep:
            chosen += capital[:4] + insider[:4] + proxy[:1]
        notes = []
        if len(event) > (self.settings.max_events_deep if deep else self.settings.max_events_screen):
            notes.append(f'Event documents bounded: {len(event)} recent 8-K/6-K filings, newest {self.settings.max_events_deep if deep else self.settings.max_events_screen} selected.')
        if not annual:
            notes.append('No annual report in the retrieved metadata window.')
        notes.append('Filings are retrieved as documents but only explicitly listed excerpts are sent to Ling; not a full-document audit.')
        return chosen,notes

    def documents(self,cik,rows,deep=False):
        chosen, notes = self.chosen_filings(rows,deep)
        sources = []
        for filing in chosen:
            self.control.check()
            accn = filing.get('accessionNumber','')
            filename = filing.get('primaryDocument','')
            if not re.fullmatch(r'\d{10}-\d{2}-\d{6}',accn) or not filename or '..' in filename:
                notes.append('Malformed filing document reference skipped.')
                continue
            # Form 4 primaryDocument can contain an xslF345X05/ prefix; use raw XML path.
            if filename.lower().endswith('.xml'):
                filename = filename.split('/')[-1]
            directory = f'https://www.sec.gov/Archives/edgar/data/{int(cik)}/{accn.replace("-", "")}/'
            urls = [directory+urllib.parse.quote(filename,safe='/')]
            if filing.get('form') in ('8-K','8-K/A','6-K','6-K/A'):
                try:
                    idx = self.http.json(directory+'index.json',ttl=365*86400)
                    names = [x.get('name','') for x in idx.get('directory',{}).get('item',[])]
                    # Earnings/press-release exhibits, not arbitrary issuer websites.
                    exhibits = [n for n in names if re.search(r'(ex(h(ibit)?)?[-_\.]?99|99[-_\.]?[12]|earnings|pressrelease)',n,re.I)
                                and n.lower().endswith(('.htm','.html','.txt')) and '/' not in n and '..' not in n]
                    urls += [directory+urllib.parse.quote(n) for n in exhibits[:(3 if deep else 1)]]
                except HttpFailure as e:
                    if e.status in (403,429):
                        raise
                    notes.append(f'{accn}: exhibit index unavailable.')
                except DataError:
                    notes.append(f'{accn}: exhibit index unavailable.')
            for url in dict.fromkeys(urls):
                self.control.check()
                try:
                    text = extract_text(self.http.fetch(url,ttl=365*86400))
                    if len(text)<80:
                        raise DataError('Document yielded too little readable text.')
                    meta = {'url':url,'title':f'{filing.get("form")} {filing.get("filingDate")}',
                            'date':filing.get('filingDate'), 'accession':accn, 'form':filing.get('form'),
                            'retrieved_at':self.http.cache_meta(url).get('retrieved_at'), 'document_sha256':digest(text)}
                    sources += chunks(text,digest(url)[:12],meta)
                except HttpFailure as e:
                    if e.status in (403,429):
                        raise
                    notes.append(f'{accn}: {url.split("/")[-1]} unavailable (HTTP {e.status}).')
                except DataError as e:
                    notes.append(f'{accn}: {str(e)}')
        return sources,notes

    def close(self):
        for z in self.archives.values():
            z.close()
        self.archives.clear()
