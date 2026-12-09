# Public implementation references

Inspected September 30, 2026. Interfaces and free offerings can change. These are documentation/protocol references, not a claim that live end-to-end execution succeeded.

## OpenCode

- Zen catalog, model identifier, endpoint, pricing and free-model privacy: https://opencode.ai/docs/zen/
- Model discovery: https://opencode.ai/zen/v1/models
- Credentials locations: https://opencode.ai/docs/providers/
- Provider implementation, including the public key route: https://raw.githubusercontent.com/anomalyco/opencode/dev/packages/opencode/src/provider/provider.ts
- Authentication record schema: https://raw.githubusercontent.com/anomalyco/opencode/dev/packages/opencode/src/auth/index.ts

The code is fixed to `ling-3.0-flash-fin-free` at `https://opencode.ai/zen/v1/chat/completions`. It checks the catalog and current Free input/output row before submitting research.

## SEC

- Data API and nightly bulk archive documentation: https://www.sec.gov/search-filings/edgar-application-programming-interfaces
- Fair access: https://www.sec.gov/about/developer-resources
- Automated user-agent identification and filing access: https://www.sec.gov/about/webmaster-frequently-asked-questions
- Ticker/exchange/CIK mapping: https://www.sec.gov/files/company_tickers_exchange.json
- Submissions API: `https://data.sec.gov/submissions/CIK##########.json`
- Companyfacts API: `https://data.sec.gov/api/xbrl/companyfacts/CIK##########.json`
- Nightly submissions: https://www.sec.gov/Archives/edgar/daily-index/bulkdata/submissions.zip
- Nightly companyfacts: https://www.sec.gov/Archives/edgar/daily-index/xbrl/companyfacts.zip

## Nasdaq

- Symbol directory definitions: https://www.nasdaqtrader.com/trader.aspx?id=symboldirdefs
- Nasdaq-listed directory: https://www.nasdaqtrader.com/dynamic/SymDir/nasdaqlisted.txt
- Other exchange-listed directory: https://www.nasdaqtrader.com/dynamic/SymDir/otherlisted.txt
- Public stock screener: https://www.nasdaq.com/market-activity/stocks/screener
- Website backend adapter: `https://api.nasdaq.com/api/screener/stocks?tableonly=true&limit=4000&offset=0&download=true`

The screener webpage is documented; its website backend is not a guaranteed public production API. Its response contract is fixture-tested, not live-verified from the build environment. Blocking or schema changes stop the run with an explicit error. The build does not include a licensed replacement feed.

## Python runtime

- Windows release listings: https://www.python.org/downloads/windows/
- Pinned per-user installer fallback: https://www.python.org/ftp/python/3.13.15/python-3.13.15-amd64.exe

Existing compatible Python installations are preferred. Before the fallback installer executes, PowerShell requires a Valid Authenticode signature whose signer subject identifies the Python Software Foundation. No unverified installer is executed.
