from __future__ import annotations
import collections
import csv
import io
import json
import math
import re
from urllib.parse import urlencode
from .core import DataError, HttpFailure, now

LISTED = 'https://www.nasdaqtrader.com/dynamic/SymDir/nasdaqlisted.txt'
OTHER = 'https://www.nasdaqtrader.com/dynamic/SymDir/otherlisted.txt'
MAPPING = 'https://www.sec.gov/files/company_tickers_exchange.json'
SCREENER = 'https://api.nasdaq.com/api/screener/stocks'
CAP_LIMIT = 1_000_000_000


def symbol_key(text):
    return re.sub(r'[.\-/]', '', str(text).strip().upper())


def number(value):
    if isinstance(value, bool) or value is None:
        return None
    s = str(value).strip().replace(',', '').replace('$', '')
    if s.lower() in ('', 'n/a', 'na', '--', '-', 'none', 'null'):
        return None
    mul = 1
    if s[-1:].upper() in ('K', 'M', 'B', 'T'):
        mul = {'K': 1e3, 'M': 1e6, 'B': 1e9, 'T': 1e12}[s[-1].upper()]
        s = s[:-1]
    try:
        n = float(s) * mul
        return n if math.isfinite(n) else None
    except ValueError:
        return None


def parse_directory(text, other=False):
    lines = text.splitlines()
    if not lines or 'Security Name' not in lines[0] or not any('File Creation Time' in x for x in lines[-3:]):
        raise DataError('Symbol directory is incomplete or its schema changed.')
    result = []
    for row in csv.DictReader(lines, delimiter='|'):
        symbol = row.get('ACT Symbol' if other else 'Symbol', '').strip()
        if not symbol or symbol.startswith('File Creation'):
            continue
        item = {
            'symbol': symbol, 'name': row.get('Security Name', ''),
            'exchange': {'A':'NYSE American','N':'NYSE','P':'NYSE Arca','Z':'Cboe BZX','V':'IEX'}.get(row.get('Exchange'), row.get('Exchange')) if other else 'Nasdaq',
            'etf': row.get('ETF') == 'Y', 'test': row.get('Test Issue') == 'Y',
            'nextshares': row.get('NextShares') == 'Y',
            'aliases': list({x.strip() for x in (symbol, row.get('CQS Symbol', ''), row.get('NASDAQ Symbol', ''), row.get('Nasdaq Symbol', '')) if x}),
            'listing_warning': row.get('Financial Status', ''),
        }
        result.append(item)
    footer = next(x for x in reversed(lines) if 'File Creation Time' in x).split('|')[0]
    return result, footer


def exclusion(s):
    name = s['name'].lower()
    if s.get('test'):
        return 'test security'
    if s.get('etf') or s.get('nextshares'):
        return 'ETF/NextShares'
    if re.search(r'\bwarrants?\b|\brights?\b|\bpreferred\b|\bpreference\b|\bnotes due\b|\bdebentures?\b', name):
        return 'warrant/right/preferred/debt instrument'
    if ('units' in name and not re.search(r'common units|limited partner|partnership units|beneficial interest', name)):
        return 'bundled security units'
    if re.search(r'closed.end fund|\bincome fund\b|\bmunicipal.*fund\b|\bexchange.traded\b', name):
        return 'fund/product (name classification)'
    return ''


def parse_mapping(obj):
    if not isinstance(obj, dict) or not {'fields', 'data'}.issubset(obj):
        raise DataError('SEC ticker mapping schema changed.')
    result = collections.defaultdict(list)
    for values in obj['data']:
        row = dict(zip(obj['fields'], values))
        if not row.get('ticker') or not row.get('cik'):
            continue
        result[symbol_key(row['ticker'])].append(row)
    return result


def screener_rows(http, log):
    allrows, seen, expected, quote_times = [], set(), None, []
    page_size = 4000
    for page in range(40):
        url = SCREENER + '?' + urlencode({'tableonly':'true','limit':page_size,'offset':page * page_size,'download':'true'})
        obj = http.json(url, ttl=3600)
        data = obj.get('data')
        if not isinstance(data, dict):
            raise DataError('Nasdaq screener returned no data. Market-cap coverage is unavailable.')
        table = data.get('table') or {}
        rows = table.get('rows')
        if rows is None:
            rows = data.get('rows')
        if not isinstance(rows, list):
            raise DataError('Nasdaq screener schema changed; refusing to invent a market-cap universe.')
        total = number(data.get('totalrecords', table.get('totalrecords')))
        if total is not None:
            if expected is None:
                expected = int(total)
            elif abs(expected - int(total)) > 10:
                raise DataError('Nasdaq screener total changed substantially during pagination; retry on next start.')
        for timestamp in (data.get('asOf'), table.get('asOf')):
            if timestamp and timestamp not in quote_times:
                quote_times.append(timestamp)
        added = 0
        for r in rows:
            symbol = r.get('symbol')
            if symbol and symbol not in seen:
                seen.add(symbol)
                allrows.append(r)
                added += 1
        log(f'Market-cap data: {len(allrows):,}' + (f' / {expected:,} screener rows.' if expected else ' screener rows.'))
        if expected is not None and len(allrows) >= expected:
            break
        if not rows or len(rows) < page_size:
            if expected is not None and len(allrows) < expected:
                raise DataError(f'Nasdaq screener truncated: got {len(allrows)} of {expected} rows.')
            break
        if not added:
            raise DataError('Nasdaq screener repeated a page instead of completing pagination.')
    else:
        raise DataError('Nasdaq screener pagination safety cap exceeded.')
    if len(allrows) < 500:
        raise DataError('Too few Nasdaq screener rows for a nationwide universe; refusing a misleading scan.')
    return allrows, quote_times, expected


def combine(directories, quotes, mapping, retrieved_at):
    qmap = collections.defaultdict(list)
    for q in quotes:
        qmap[symbol_key(q.get('symbol', ''))].append(q)
    records = []
    for s in directories:
        row = dict(s)
        row.update({'cik':None, 'market_cap':None, 'price':None, 'sector':'', 'scope':'unresolved', 'reason':'', 'retrieved_at':retrieved_at})
        why = exclusion(s)
        if why:
            row.update(scope='excluded', reason=why)
            records.append(row)
            continue
        candidates = {}
        for alias in s['aliases']:
            for c in mapping.get(symbol_key(alias), []):
                candidates[c['cik']] = c
        if len(candidates) == 1:
            row['cik'] = int(next(iter(candidates)))
        qrows = {}
        for alias in s['aliases']:
            for q in qmap.get(symbol_key(alias), []):
                qrows[q['symbol']] = q
        if len(qrows) == 1:
            q = next(iter(qrows.values()))
            row.update(market_cap=number(q.get('marketCap')), price=number(q.get('lastsale')), sector=q.get('sector') or '')
            row['quote_raw'] = q
        if row['market_cap'] is None or row['market_cap'] <= 0:
            row['reason'] = 'missing/ambiguous/nonpositive market cap'
        elif row['market_cap'] >= CAP_LIMIT:
            row.update(scope='above_limit', reason='vendor market cap >= $1B')
        elif row['cik'] is None:
            row['reason'] = 'missing or ambiguous SEC CIK mapping'
        else:
            row.update(scope='eligible', reason='vendor-reported market cap; issuer/share-class basis not independently confirmed')
        if re.search(r'american deposit|\bads\b|\badr\b', s['name'], re.I):
            row['reason'] += '; ADR: depositary ratio and global share scope require review'
        records.append(row)
    # Do not add multiple share-class market caps. Boundary disagreements are unresolved.
    bycik = collections.defaultdict(list)
    for row in records:
        if row['cik'] and row['scope'] != 'excluded':
            bycik[row['cik']].append(row)
    for cik, rows in bycik.items():
        known = [x['market_cap'] for x in rows if x['market_cap'] is not None and x['market_cap'] > 0]
        if len(known) > 1 and min(known) < CAP_LIMIT <= max(known):
            for r in rows:
                r.update(scope='unresolved', reason='share-class market-cap disagreement across the $1B boundary')
    return records


def refresh(http, db, log):
    log('Refreshing exchange listing directories, SEC identity mapping, and market caps.')
    a, ta = parse_directory(http.fetch(LISTED, ttl=3600).decode('utf-8-sig'))
    b, tb = parse_directory(http.fetch(OTHER, ttl=3600).decode('utf-8-sig'), True)
    mapping = parse_mapping(http.json(MAPPING, ttl=3600))
    # No fake or previous-day market caps silently substituted after a failed fetch.
    quotes, quote_times, advertised = screener_rows(http, log)
    captured = now()
    records = combine(a + b, quotes, mapping, captured)
    groups = collections.defaultdict(list)
    for r in records:
        if r['scope'] == 'eligible':
            groups[r['cik']].append(r)
    with db.lock:
        con = db.conn
        try:
            con.execute('BEGIN')
            con.execute('DELETE FROM securities')
            con.execute('UPDATE companies SET active=0')
            for r in records:
                con.execute('INSERT OR REPLACE INTO securities VALUES(?,?,?,?,?,?,?,?,?,?,?)', (
                    r['symbol'], r['name'], r['cik'], r['exchange'], r['market_cap'], r['price'],
                    r['sector'], r['scope'], r['reason'], captured, json.dumps(r)))
            for cik, rows in groups.items():
                representative = max(rows, key=lambda x: x['market_cap'])
                aliases = sorted(x['symbol'] for x in rows)
                con.execute('''INSERT INTO companies(cik,symbol,name,aliases,market_cap,sector,active)
                    VALUES(?,?,?,?,?,?,1) ON CONFLICT(cik) DO UPDATE SET symbol=excluded.symbol,
                    name=excluded.name,aliases=excluded.aliases,market_cap=excluded.market_cap,
                    sector=excluded.sector,active=1''', (
                    cik, representative['symbol'], representative['name'], json.dumps(aliases),
                    representative['market_cap'], representative['sector']))
            con.commit()
        except Exception:
            con.rollback()
            raise
    # Include unmatched vendor securities in a coverage file, not in an invented issuer list.
    directory_keys = {symbol_key(x) for r in a + b for x in r['aliases']}
    unmatched = [{'symbol':q.get('symbol'), 'name':q.get('name'), 'market_cap':number(q.get('marketCap'))}
                 for q in quotes if symbol_key(q.get('symbol', '')) not in directory_keys]
    coverage = {'retrieved_at':captured, 'directory_timestamps':[ta,tb], 'quote_as_of_reported':quote_times or None,
                'security_counts':dict(collections.Counter(x['scope'] for x in records)),
                'eligible_issuers':len(groups), 'screener_rows':len(quotes), 'screener_advertised_total':advertised,
                'unmatched_screener_rows':unmatched,
                'limits':['OTC securities are not covered.', 'Market caps are vendor-reported, not independently issuer-normalized.',
                          'Missing caps, identity conflicts and boundary disagreements remain unresolved.',
                          'Security-type name heuristics may need manual correction; exclusions are exported.',
                          'A retrieval timestamp is not proof of a current trade/quote timestamp.']}
    db.setmeta('coverage', coverage)
    db.setmeta('universe_refreshed', captured)
    log(f'Universe: {len(groups):,} eligible issuers; {coverage["security_counts"].get("unresolved",0):,} unresolved securities.')
    return coverage
