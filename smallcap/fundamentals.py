"""Conservative XBRL normalization. Missing != zero; periods and units travel with every value."""
from __future__ import annotations
import datetime as dt
import math
from .core import DataError

TAGS = {
    'revenue': [('us-gaap','RevenueFromContractWithCustomerExcludingAssessedTax'), ('us-gaap','RevenueFromContractWithCustomerIncludingAssessedTax'), ('us-gaap','Revenues'), ('us-gaap','SalesRevenueNet'), ('ifrs-full','Revenue')],
    'net_income': [('us-gaap','NetIncomeLoss'), ('us-gaap','ProfitLoss'), ('ifrs-full','ProfitLoss')],
    'operating_income': [('us-gaap','OperatingIncomeLoss'), ('ifrs-full','ProfitLossFromOperatingActivities')],
    'cfo': [('us-gaap','NetCashProvidedByUsedInOperatingActivities'), ('ifrs-full','CashFlowsFromUsedInOperatingActivities')],
    'capex': [('us-gaap','PaymentsToAcquirePropertyPlantAndEquipment'), ('ifrs-full','PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities')],
    'cash': [('us-gaap','CashAndCashEquivalentsAtCarryingValue'), ('ifrs-full','CashAndCashEquivalents')],
    'assets': [('us-gaap','Assets'), ('ifrs-full','Assets')],
    'liabilities': [('us-gaap','Liabilities'), ('ifrs-full','Liabilities')],
    'equity': [('us-gaap','StockholdersEquity'), ('ifrs-full','Equity')],
    'current_assets': [('us-gaap','AssetsCurrent'), ('ifrs-full','CurrentAssets')],
    'current_liabilities': [('us-gaap','LiabilitiesCurrent'), ('ifrs-full','CurrentLiabilities')],
    'shares': [('dei','EntityCommonStockSharesOutstanding'), ('us-gaap','CommonStockSharesOutstanding')],
    'debt_current': [('us-gaap','DebtCurrent')],
    'debt_noncurrent': [('us-gaap','LongTermDebtNoncurrent')],
    'borrowings': [('ifrs-full','Borrowings')],
}
DURATION = {'revenue','net_income','operating_income','cfo','capex'}


def date(s):
    try:
        return dt.date.fromisoformat(s)
    except (ValueError, TypeError):
        return None


def days(o):
    a, b = date(o.get('start')), date(o.get('end'))
    return (b - a).days + 1 if a and b else 0


def observations(facts, pairs, asof):
    cutoff = date(asof) if isinstance(asof, str) else asof
    groups = []
    for order, (taxonomy, tag) in enumerate(pairs):
        units = facts.get('facts', {}).get(taxonomy, {}).get(tag, {}).get('units', {})
        for unit, values in units.items():
            if '/' in unit:
                continue
            rows = []
            for v in values:
                value = v.get('val')
                end, filed = date(v.get('end')), date(v.get('filed'))
                if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
                    continue
                if not end or not filed or end > cutoff or filed > cutoff or v.get('form') not in ('10-K','10-K/A','10-Q','10-Q/A','20-F','20-F/A','40-F','40-F/A','6-K','6-K/A','8-K','8-K/A'):
                    continue
                row = {k:v[k] for k in ('start','end','filed','form','accn','fy','fp','frame') if k in v}
                row.update(value=value, unit=unit, tag=taxonomy + ':' + tag)
                rows.append(row)
            if rows:
                # Latest available series wins; tie uses preferred taxonomy/tag. Never splice tags to fill a TTM.
                groups.append((max(x['end'] for x in rows), int(unit == 'USD'), -order, len(rows), rows))
    if not groups:
        return []
    rows = max(groups, key=lambda x:x[:4])[4]
    unique = {}
    for row in sorted(rows, key=lambda x:(x['filed'], x.get('accn',''))):
        unique[(row.get('start'), row['end'], row['unit'])] = row
    return sorted(unique.values(), key=lambda x:(x['end'], x.get('start',''), x['filed']))


def period_value(row, method='reported'):
    if row is None:
        return None
    return {'value':row['value'], 'unit':row['unit'], 'start':row.get('start'), 'end':row['end'],
            'method':method, 'inputs':[row]}


def instant(rows):
    points = [r for r in rows if not r.get('start')]
    return period_value(max(points, key=lambda x:(x['end'],x['filed']))) if points else None


def ttm(rows):
    annual = [r for r in rows if 330 <= days(r) <= 380]
    year = max(annual, key=lambda x:(x['end'], x['filed'])) if annual else None
    if year:
        ye = date(year['end'])
        candidates = [r for r in rows if 45 <= days(r) <= 315 and date(r['end']) > ye
                      and r['unit'] == year['unit'] and 0 < (date(r['start']) - ye).days <= 8]
        for cur in sorted(candidates, key=lambda x:x['end'], reverse=True):
            prior = [r for r in rows if r['unit'] == cur['unit'] and r.get('start')
                     and 350 <= (date(cur['end']) - date(r['end'])).days <= 380
                     and abs(days(r) - days(cur)) <= 8
                     and abs((date(r['start']) - date(year['start'])).days) <= 8]
            if prior:
                old = max(prior, key=lambda x:x['filed'])
                start = (date(old['end']) + dt.timedelta(days=1)).isoformat()
                return {'value':year['value'] + cur['value'] - old['value'], 'unit':cur['unit'],
                        'start':start, 'end':cur['end'], 'method':'annual + current YTD - prior comparable YTD',
                        'inputs':[year,cur,old]}
    # A reported 10-Q cash-flow number is usually cumulative, so never just add four 10-Qs.
    quarters = sorted([r for r in rows if 65 <= days(r) <= 110], key=lambda x:x['end'], reverse=True)
    for first in quarters:
        chain = [first]
        for _ in range(3):
            prev = [r for r in quarters if r['unit'] == first['unit']
                    and 1 <= (date(chain[-1]['start']) - date(r['end'])).days <= 3]
            if not prev:
                break
            chain.append(max(prev, key=lambda x:(x['end'],x['filed'])))
        if len(chain) == 4 and 345 <= (date(chain[0]['end']) - date(chain[-1]['start'])).days + 1 <= 380:
            if not year or first['end'] > year['end']:
                return {'value':sum(r['value'] for r in chain), 'unit':first['unit'], 'start':chain[-1]['start'],
                        'end':first['end'], 'method':'four nonoverlapping reported quarters', 'inputs':chain}
    return period_value(year, 'latest reported fiscal year; no newer comparable TTM available') if year else None


def same_period(*values):
    return all(values) and len({(v['unit'], v.get('start'), v['end']) for v in values}) == 1


def derived(a, b, fn, method, unit=None):
    if not same_period(a, b):
        return None
    return {'value':fn(a['value'],b['value']), 'unit':unit or a['unit'], 'start':a.get('start'), 'end':a['end'],
            'method':method, 'inputs':a['inputs']+b['inputs']}


def normalize(facts, cik, market_cap, asof=None):
    asof = asof or dt.date.today().isoformat()
    if int(facts.get('cik', -1)) != int(cik):
        raise DataError('Companyfacts CIK does not match the issuer. Refusing mixed-entity data.')
    series = {name:observations(facts, tags, asof) for name,tags in TAGS.items()}
    metrics, history, warnings = {}, {}, []
    for name,rows in series.items():
        metrics[name + '_ttm' if name in DURATION else name] = ttm(rows) if name in DURATION else instant(rows)
        if name in DURATION:
            history[name] = [period_value(x) for x in rows if 330 <= days(x) <= 380][-5:]
    cfo, capex = metrics['cfo_ttm'], metrics['capex_ttm']
    metrics['fcf_ttm'] = derived(cfo, capex, lambda a,b:a-b, 'operating cash flow minus reported PP&E capex') if capex and capex['value'] >= 0 else None
    metrics['total_debt'] = metrics['borrowings'] or derived(metrics['debt_current'], metrics['debt_noncurrent'], lambda a,b:a+b,
        'reported DebtCurrent + LongTermDebtNoncurrent; classification review still required')
    if not metrics['total_debt']:
        warnings.append('Total debt unavailable: missing components are not treated as zero. EV is withheld.')
    metrics['net_cash'] = derived(metrics['cash'], metrics['total_debt'], lambda a,b:a-b, 'cash minus comparable reported debt')
    ca, cl = metrics['current_assets'], metrics['current_liabilities']
    metrics['current_ratio'] = derived(ca,cl,lambda a,b:a/b,'current assets / current liabilities','ratio') if cl and cl['value'] > 0 else None
    oi, rev = metrics['operating_income_ttm'], metrics['revenue_ttm']
    metrics['operating_margin'] = derived(oi,rev,lambda a,b:a/b,'operating income / revenue','ratio') if rev and rev['value'] > 0 else None
    metrics['cash_to_market_cap'] = None
    metrics['simple_ev'] = None
    metrics['simple_ev_to_sales'] = None
    metrics['fcf_yield'] = None
    cash, net = metrics['cash'], metrics['net_cash']
    if market_cap and market_cap > 0:
        for key, v, fn, unit, method in (
            ('cash_to_market_cap', cash, lambda x:x/market_cap, 'ratio', 'reported cash / vendor market cap; mixed as-of dates'),
            ('simple_ev', net, lambda x:market_cap-x, 'USD', 'vendor market cap + debt - cash; excludes preferred equity, noncontrolling interests and other EV adjustments'),
            ('fcf_yield', metrics['fcf_ttm'], lambda x:x/market_cap, 'ratio', 'TTM FCF / vendor market cap; not a return forecast')):
            if v and v['unit'] == 'USD':
                metrics[key] = {**v, 'value':fn(v['value']), 'unit':unit, 'method':method}
        ev = metrics['simple_ev']
        if ev and rev and rev['unit'] == 'USD' and rev['value'] > 0 and abs((date(ev['end'])-date(rev['end'])).days) <= 120:
            metrics['simple_ev_to_sales'] = {**ev, 'value':ev['value']/rev['value'], 'unit':'ratio',
                'method':'simplified EV / TTM revenue; not suitable across all sectors', 'inputs':ev['inputs']+rev['inputs']}
    annual_revenues = history['revenue']
    metrics['revenue_growth_fy'] = None
    if len(annual_revenues) >= 2:
        prev,cur = annual_revenues[-2:]
        if prev['unit'] == cur['unit'] and prev['value'] > 0 and 330 <= (date(cur['end'])-date(prev['end'])).days <= 400:
            metrics['revenue_growth_fy'] = {**cur,'value':cur['value']/prev['value']-1,'unit':'ratio','method':'latest fiscal year / prior fiscal year - 1','inputs':cur['inputs']+prev['inputs']}
    for key,v in metrics.items():
        if v and (date(asof)-date(v['end'])).days > 180:
            warnings.append(f'{key}: underlying reporting period is more than 180 days old.')
    missing = [k for k in ('cash','revenue_ttm','fcf_ttm','net_income_ttm','total_debt') if not metrics[k]]
    if missing:
        warnings.append('Unavailable comparable metrics: ' + ', '.join(missing))
    currencies = sorted({v['unit'] for k,v in metrics.items() if v and v['unit'] not in ('ratio','shares')})
    if any(c != 'USD' for c in currencies):
        warnings.append('Non-USD financial statements present. No FX conversion or USD valuation ratio is fabricated.')
    warnings += ['XBRL custom tags, segment facts and some sector-specific metrics are not normalized.',
                 'Share counts are unadjusted disclosures; changes alone do not prove dilution (splits/ADRs/classes).']
    return {'as_of':asof, 'cik':cik, 'entity_name':facts.get('entityName',''), 'market_cap_usd':market_cap,
            'metrics':metrics, 'annual_history':history, 'warnings':warnings}


def numeric_sources(normalized, cik):
    url = f'https://data.sec.gov/api/xbrl/companyfacts/CIK{int(cik):010d}.json'
    out = []
    for key,v in normalized['metrics'].items():
        if v is not None:
            out.append({'id':'M_' + key, 'url':url, 'title':key, 'date':v['end'],
                        'text':key + ': ' + __import__('json').dumps(v,ensure_ascii=False,sort_keys=True),
                        'type':'computed_metric', 'metric':v})
    return out
