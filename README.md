# SmallCap Research

A desktop application that builds a resumable, SEC-first research queue of US exchange-listed companies with a vendor-reported market capitalization below $1 billion. It downloads public filings and financial data, computes metrics in code, and has the free `ling-3.0-flash-fin-free` model on OpenCode Zen write and audit an evidence-linked research memo for each company. It uses only the Python standard library.

This project is unofficial and not affiliated with OpenCode, Ant Group, Nasdaq, or the SEC. It is research software, not investment advice, and it does not trade.

## Requirements

- Python 3.11 or later, 64-bit, with Tk and SQLite (the standard python.org builds include both). No third-party packages.
- A contact email address. The SEC requires automated clients to identify themselves.
- Network access to `sec.gov`, `nasdaq.com`, `nasdaqtrader.com`, and `opencode.ai`.
- Free disk space: several GB for a full run (see [Data and disk use](#data-and-disk-use)).

## Install and run

```
git clone <this repository>
cd <repository folder>
python app.py
```

On Windows, `START.cmd` does the same through `bootstrap.ps1`. It uses an existing compatible Python, or downloads the official python.org installer into your user profile. It checks the installer's Python Software Foundation Authenticode signature before running it. It does not need administrator access, change PATH, or install packages. `DEMO.cmd` and `RUN_TESTS.cmd` are Windows shortcuts for the demo and the offline tests.

On the first launch, enter a contact email in **Settings**, then click **Start / Resume**. The address is sent only to the SEC, in the User-Agent header of the app's requests. It is not sent to Ling. You can also set it with the `SEC_USER_AGENT` or `SEC_CONTACT` environment variable.

After the first launch, the Windows launcher starts research automatically. Pause keeps completed stages. Closing the app stops its worker; no scheduled task or background service is installed. Daily refresh runs only while the app is open and monitoring is enabled.

`python app.py --demo` opens clearly labeled synthetic examples in a separate demo data folder. The demo never uses the network and never mixes its examples into real research.

## What happens after Start

1. The app verifies that the precise free Ling model is listed and that both input/output are still marked Free in OpenCode's pricing table. It rechecks every 30 minutes and never selects a paid fallback.
2. It fetches Nasdaq Trader's Nasdaq-listed and other-exchange-listed directories, SEC ticker/CIK mapping, and paginated Nasdaq stock-screener market caps. It records eligible, excluded, above-limit, and unresolved securities separately.
3. It groups share-class aliases by issuer CIK without adding duplicate issuer market caps. Cross-class disagreement around the $1B boundary remains unresolved. ADR and share-class market-cap basis is flagged for review.
4. For sufficiently large first runs and at least 25 GB free disk space, it attempts the SEC's nightly bulk submissions/companyfacts archives. Otherwise it uses per-company APIs. Bulk archive downloads can resume; SEC requests share a conservative limit below two requests per second. Failures are not bypassed with alternate identities.
5. It normalizes financial facts, builds period-aware metrics, retrieves annual/quarterly reports and recent event filings, then sends selected evidence excerpts to Ling for every eligible mapped issuer.
6. It saves the draft and runs a separate adversarial Ling audit. Quotes and source identifiers are also checked by code. Failed checks remain visible alongside the claim; they are not erased to create a cleaner report.
7. After initial screening, it deep-researches issuers above the configurable research-priority threshold. The **Every screened issuer** setting deep-researches the entire eligible queue instead. The extra pass retrieves more filings, runs a bounded local evidence-search/revision loop, and audits the resulting memo.
8. It saves a searchable local database, individual Markdown/JSON reports, exact source excerpts and computation inputs. Later scans refresh inputs while skipping model work when the report is recent and the sources/market-cap regime have not materially changed.

A priority score measures where to spend research effort, not expected return, a buy recommendation, or a calibrated probability. A distressed business can receive a high research priority.

## Desktop controls

**Companies:** searchable by ticker, issuer name, or text in the latest memo; filter by status, positive free cash flow, and cash greater than 35% of market cap. Double-click an issuer to open its memo.

**Research memo:** claim-by-claim report, exact excerpts, original source URLs, financial periods and model-auditor findings. The source reader is native desktop UI. Opening an original SEC source uses your normal browser; the application itself is not a web interface.

**Coverage:** last successful snapshot, security/issuer counts, unresolved records, source limitations, free-model check, and job states. The full security-level coverage table is included in exports.

**Activity:** progress, bounded retries and actionable source/provider errors. No API keys or contact-email headers are logged.

**Settings:** SEC identity, daily refresh, bulk download, deep-research mode/threshold, and an optional existing OpenCode credential fallback.

**Export:** CSV company metrics, CSV security-level coverage, JSON coverage and newline-delimited latest reports. Individual reports are already written automatically. CSV text cells are protected against spreadsheet formula injection.

## Free access and credentials

By default, requests use OpenCode's public free-model route (`Authorization: Bearer public`), as used by its own provider implementation when no provider key is present. No personal OpenCode credential or billing account is read by default. This is normal public access, not a rate-limit or account workaround.

When public access is denied, the app stops. Settings can explicitly allow the app to read an existing OpenCode **Zen** API key from `OPENCODE_API_KEY`, `OPENCODE_ZEN_API_KEY`, or the `opencode` entry in the normal `auth.json` locations. It does not read unrelated provider credentials. It still verifies the free price and uses the same exact free Ling model. It never edits OpenCode credentials or billing settings.

Free access is promotional, not a promise of unlimited throughput. The app respects rate limits and Retry-After, backs off, and pauses on quota exhaustion, removal, changed/unknown prices, or access denial. It does not rotate accounts, bypass CAPTCHAs, purchase credits, or auto-reload an account. Third-party availability and billing policy remain outside the app's control.

OpenCode's published policy says free-Ling prompt/completion data may be used to improve the model. Only public issuer information, public excerpts and generated research are sent. Do not modify the app to submit confidential workplace/customer material without appropriate authorization.

## Financial calculations

Every metric retains its unit, start/end dates, method, source tag and filing accession inputs.

- Trailing twelve-month flows use `latest annual + current YTD - comparable prior YTD` where possible. A fallback can use four contiguous, nonoverlapping reported quarters. The app never blindly adds four cumulative 10-Q cash-flow values.
- Free cash flow uses comparable-period operating cash flow minus PP&E capex. Other capex definitions can differ; acquisitions are not included in this definition.
- Missing debt components are not zero. Comparable total debt, net cash and simplified EV are withheld when required inputs are absent or inconsistent.
- The displayed simplified EV is market cap + debt - cash, not a complete capital-structure-adjusted valuation. Preferred securities, noncontrolling interests, unconsolidated investments and other adjustments are not normalized.
- No invented foreign-exchange conversion. A non-USD statement does not produce a USD valuation ratio without an appropriate conversion source.
- Revisions use the newest available filing observation as of the analysis date. This is a current-research database, not a point-in-time historical backtesting dataset.
- Share-count changes alone are not labeled dilution because splits, ADR ratios and classes matter.

## Important scope limits

This is an operational **SEC-first screening and research application**, not an exhaustive institutional terminal or an independently validated alpha engine.

**Not literally every US-traded company:** OTC is not included. The program covers candidate corporate securities in the retrieved US exchange directories with usable vendor caps and SEC identities. Missing caps, ambiguous CIKs, vendor-only unmatched symbols and cross-class threshold conflicts remain visible gaps. Name-based security-type filters and SEC entity metadata can require manual review. BDCs/REITs and other specialized issuers may need different economic metrics; generic ratios are not investment judgments.

**Free market-cap data is a fragile dependency:** the Nasdaq website's screener backend is not a guaranteed licensed production feed. It can block requests, change fields or be unavailable. This build stops clearly rather than silently analyzing a partial or stale universe. It does not claim a retrieval time is the last-trade time. No complete real-time issuer-normalized market-cap guarantee is made.

**Bounded filing evidence, not complete reading:** screening selects recent annual/quarterly/event documents. Deep research extends the window to additional annual/quarterly, 8-K/6-K, financing, ownership, proxy and limited Form 4 documents. Readable earnings/press-release exhibits are included when discoverable. Only explicitly selected excerpts are sent to the model. The program reports document limits and failures. Custom XBRL tags and segment facts are not fully normalized.

**Not included:** comprehensive external web/news search, paid earnings-call transcripts, complete competitor models, PDF/scanned exhibit OCR, exhaustive event-document coverage, insider transaction classification, backtesting, brokerage access or trade execution. Form 4 excerpts are not automatically normalized into reliable insider-buy/sell signals.

**Verification is limited:** arithmetic and quote/ID consistency are deterministic checks. The financial interpretation audit is another call to the same model, so correlated errors remain possible. “Auditor: supported” means that call supported the claim, not that the claim is independently proven. Unsupported/unclear claims must be reviewed against original filings.

## Data and disk use

The default data folder is `%LOCALAPPDATA%\SmallCapResearch` on Windows and `~/.local/share/smallcap-research` elsewhere. Keep it out of cloud-synced folders. The demo uses a sibling `SmallCapResearch-demo` folder. Application code and research data are kept separate.

```
research.sqlite3      Local SQLite database with WAL transactions
settings.json         Non-secret configuration (including your SEC contact)
cache/http/           Compressed source responses with retrieval metadata
cache/bulk/           Initial SEC archives and resumable partial downloads
packets/              Per-issuer cached evidence and resumable analysis packets
reports/<CIK>/        Versioned Markdown and JSON memos
launcher-error.log    Desktop startup errors, if any
```

A whole-universe crawl can consume many gigabytes and take days depending on free-model quotas and filing volume. There is no promised completion time. The app pauses when less than 1 GB remains. It does not automatically delete your research or silently install a paid data source.

## Development and diagnostics

Main modules in `smallcap/`: `core.py` (network/cache/database), `universe.py`, `fundamentals.py`, `secdata.py`, `analyst.py`, `engine.py`, `gui.py`.

```
python -m unittest discover -s tests -v
python app.py --demo
python app.py --headless --once
python app.py --data-dir "C:\path\to\data"
```

The headless mode uses the saved settings or the SEC environment variable. `bootstrap.ps1` targets Windows x64. On other platforms, run `app.py` with an existing Python/Tk installation.

The 53 offline tests use deterministic HTTP and model fixtures. They cover universe filtering, share classes, period alignment, missing values, citation matching, free-price guards, retries, interruption and resume, persistence, and CSV formula protection. The live Nasdaq, SEC, and OpenCode integrations are not covered by automated tests. The Nasdaq screener adapter depends on a website backend that may change or block requests.

See [SOURCES.md](SOURCES.md) for the public interface references the adapters were built from.

## License

MIT. See [LICENSE](LICENSE).
