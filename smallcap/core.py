from __future__ import annotations
import contextlib
import dataclasses
import datetime as dt
import gzip
import hashlib
import json
import os
from pathlib import Path
import random
import re
import sqlite3
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from email.utils import parsedate_to_datetime
from typing import Any

MODEL = 'ling-3.0-flash-fin-free'
BASE = 'https://opencode.ai/zen/v1'
VERSION = '1.0.0'


def now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec='seconds')


def digest(value: Any) -> str:
    b = value if isinstance(value, bytes) else json.dumps(value, sort_keys=True, ensure_ascii=False).encode()
    return hashlib.sha256(b).hexdigest()


def atomic(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + '.tmp')
    temp.write_bytes(data)
    os.replace(temp, path)


def dump(path: Path, value: Any) -> None:
    atomic(path, json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False).encode('utf-8'))


def load(path: Path, default=None):
    try:
        return json.loads(path.read_text('utf-8'))
    except (OSError, ValueError):
        return default


def default_data_dir() -> Path:
    if os.name == 'nt':
        return Path(os.environ.get('LOCALAPPDATA', str(Path.home()))) / 'SmallCapResearch'
    return Path.home() / '.local/share/smallcap-research'


@dataclasses.dataclass
class Settings:
    sec_contact: str = ''
    auto_daily: bool = True
    bulk_initial: bool = True
    deep_mode: str = 'priority'  # priority or all
    deep_threshold: int = 65
    refresh_hours: int = 24
    report_max_age_days: int = 7
    cap_change_trigger: float = 0.20
    event_days: int = 180
    max_events_screen: int = 6
    max_events_deep: int = 24
    evidence_chars_screen: int = 65000
    evidence_chars_deep: int = 145000
    llm_max_output: int = 9000
    # Only public unauthenticated access by default. Account-key use is opt-in.
    allow_existing_opencode_key: bool = False

    @classmethod
    def read(cls, root: Path) -> 'Settings':
        d = load(root / 'settings.json', {})
        keys = {x.name for x in dataclasses.fields(cls)}
        obj = cls(**{k: v for k, v in d.items() if k in keys})
        if not obj.sec_contact:
            obj.sec_contact = os.environ.get('SEC_USER_AGENT', os.environ.get('SEC_CONTACT', ''))
        return obj

    def save(self, root: Path):
        dump(root / 'settings.json', dataclasses.asdict(self))

    @property
    def sec_agent(self):
        text = self.sec_contact.strip()
        if not re.search(r'[^\s@]+@[^\s@]+\.[^\s@]+', text) or '\r' in text or '\n' in text:
            raise SetupRequired('Enter a contact email once in Settings for the SEC request header. It is sent only to SEC, not to Ling.')
        return f'SmallCapResearch/{VERSION} {text}'


class Paused(Exception):
    pass


class SetupRequired(Exception):
    pass


class ProviderBlocked(Exception):
    pass


class DataError(Exception):
    pass


class HttpFailure(DataError):
    def __init__(self, status: int, host: str):
        self.status, self.host = status, host
        super().__init__(f'{host}: HTTP {status}. No access-control bypass or alternate account attempted.')


class Control:
    def __init__(self):
        self.stop = threading.Event()

    def check(self):
        if self.stop.is_set():
            raise Paused()

    def wait(self, seconds: float):
        if self.stop.wait(max(0, seconds)):
            raise Paused()


class SafeRedirect(urllib.request.HTTPRedirectHandler):
    """Never forward credentials across origins; never follow a model-controlled URL."""
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        before, after = urllib.parse.urlparse(req.full_url), urllib.parse.urlparse(newurl)
        if after.scheme != 'https' or before.hostname != after.hostname:
            raise DataError('Cross-origin or non-HTTPS redirect refused: ' + str(before.hostname))
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class Http:
    ALLOWED = {'opencode.ai', 'www.sec.gov', 'data.sec.gov', 'www.nasdaqtrader.com', 'api.nasdaq.com'}

    def __init__(self, root: Path, settings: Settings, control: Control, log=lambda text: None):
        self.root, self.settings, self.control, self.log = root, settings, control, log
        self.cache = root / 'cache/http'
        self.cache.mkdir(parents=True, exist_ok=True)
        self.last = {}
        self.opener = urllib.request.build_opener(SafeRedirect())

    def headers(self, url, extra=None):
        host = urllib.parse.urlparse(url).hostname
        if host not in self.ALLOWED or not url.startswith('https://'):
            raise DataError('Network destination is not allowlisted.')
        ua = self.settings.sec_agent if host.endswith('sec.gov') else f'SmallCapResearch/{VERSION}'
        h = {'User-Agent': ua, 'Accept': 'application/json,text/html,text/plain,*/*', 'Accept-Encoding': 'gzip'}
        if host == 'api.nasdaq.com':
            h['Referer'] = 'https://www.nasdaq.com/'
        h.update(extra or {})
        return h

    def pace(self, url):
        self.control.check()
        host = urllib.parse.urlparse(url).hostname
        group = 'SEC' if host.endswith('sec.gov') else host
        interval = 0.55 if group == 'SEC' else (3.0 if group == 'opencode.ai' else 1.0)
        self.control.wait(interval - (time.monotonic() - self.last.get(group, 0)))
        self.last[group] = time.monotonic()

    def paths(self, url):
        key = digest(url)
        return self.cache / (key + '.gz'), self.cache / (key + '.json')

    def cache_put(self, url, content, retrieved=None, source='direct'):
        p, meta = self.paths(url)
        atomic(p, gzip.compress(content))
        dump(meta, {'url': url, 'retrieved_at': retrieved or now(), 'source': source, 'sha256': digest(content), 'saved': time.time()})

    def cache_meta(self, url):
        return load(self.paths(url)[1], {})

    def fetch(self, url: str, ttl: float = 0, payload=None, extra=None, max_bytes=45_000_000, timeout=75) -> bytes:
        p, m = self.paths(url)
        if payload is None and ttl > 0 and p.exists():
            meta = load(m, {})
            if time.time() - meta.get('saved', 0) < ttl:
                try:
                    return gzip.decompress(p.read_bytes())
                except (OSError, EOFError):
                    pass
        headers = self.headers(url, extra)
        data = None if payload is None else json.dumps(payload, allow_nan=False).encode()
        if data is not None:
            headers['Content-Type'] = 'application/json'
        host = urllib.parse.urlparse(url).hostname
        for attempt in range(7):
            self.pace(url)
            req = urllib.request.Request(url, data=data, headers=headers)
            try:
                with self.opener.open(req, timeout=timeout) as r:
                    raw = r.read(max_bytes + 1)
                    if len(raw) > max_bytes:
                        raise DataError(f'{host}: response exceeds the size cap; not silently truncated.')
                    if r.headers.get('Content-Encoding') == 'gzip':
                        with gzip.GzipFile(fileobj=__import__('io').BytesIO(raw)) as z:
                            raw = z.read(max_bytes + 1)
                        if len(raw) > max_bytes:
                            raise DataError(f'{host}: decompressed response exceeds size cap.')
                self.control.check()
                if payload is None:
                    self.cache_put(url, raw)
                return raw
            except urllib.error.HTTPError as e:
                if e.code not in (408, 425, 429, 500, 502, 503, 504) or attempt == 6:
                    raise HttpFailure(e.code, host) from None
                retry = e.headers.get('Retry-After', '')
                delay = 5 * 2 ** attempt + random.random()
                try:
                    delay = max(delay, float(retry))
                except ValueError:
                    try:
                        delay = max(delay, (parsedate_to_datetime(retry) - dt.datetime.now(dt.timezone.utc)).total_seconds())
                    except (ValueError, TypeError):
                        pass
                # Respect long Retry-After by stopping instead of retrying too early.
                if delay > 1800:
                    raise ProviderBlocked(f'{host} requested a wait of {round(delay / 60)} minutes. Resume later.')
                self.log(f'{host}: HTTP {e.code}; waiting {int(delay)}s (retry {attempt + 1}/6).')
                self.control.wait(delay)
            except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as e:
                if attempt == 6:
                    raise DataError(f'{host}: connection failed after retries ({type(e).__name__}).') from None
                delay = 3 * 2 ** attempt
                self.log(f'{host}: connection interrupted; retry in {delay}s.')
                self.control.wait(delay)
        raise DataError('Request failed.')

    def json(self, url, **kw):
        try:
            return json.loads(self.fetch(url, **kw))
        except (ValueError, UnicodeError):
            raise DataError(urllib.parse.urlparse(url).hostname + ': invalid JSON; a block page may have been returned.') from None

    def download(self, url: str, path: Path, max_bytes=12_000_000_000):
        """Streaming, resumable archive download with entity validators."""
        path.parent.mkdir(parents=True, exist_ok=True)
        part, info = Path(str(path) + '.part'), Path(str(path) + '.part.json')
        for attempt in range(5):
            self.control.check()
            saved = load(info, {})
            offset = part.stat().st_size if part.exists() and saved.get('validator') else 0
            headers = self.headers(url, {'Accept-Encoding': 'identity'})
            if offset:
                headers.update({'Range': f'bytes={offset}-', 'If-Range': saved['validator']})
            self.pace(url)
            try:
                with self.opener.open(urllib.request.Request(url, headers=headers), timeout=90) as r:
                    if r.status != 206:
                        offset = 0
                    elif not r.headers.get('Content-Range', '').startswith(f'bytes {offset}-'):
                        raise DataError('Archive resume range mismatch.')
                    total = int(r.headers.get('Content-Length', 0)) + offset
                    if total > max_bytes:
                        raise DataError('Bulk archive exceeds the download safety limit.')
                    validator = r.headers.get('ETag') or r.headers.get('Last-Modified')
                    dump(info, {'validator': validator, 'url': url})
                    last_note = time.monotonic()
                    count = offset
                    with open(part, 'ab' if offset else 'wb') as f:
                        while True:
                            self.control.check()
                            block = r.read(1024 * 1024)
                            if not block:
                                break
                            count += len(block)
                            if count > max_bytes:
                                raise DataError('Bulk archive exceeds the safety limit.')
                            f.write(block)
                            if time.monotonic() - last_note > 3:
                                self.log(f'{path.name}: {count / 1e9:.2f} GB downloaded' + (f' / {total / 1e9:.2f} GB' if total else ''))
                                last_note = time.monotonic()
                    if total and count != total:
                        raise OSError('Incomplete archive')
                os.replace(part, path)
                info.unlink(missing_ok=True)
                return
            except urllib.error.HTTPError as e:
                if e.code in (403, 401, 404, 429):
                    # No rapid archive retry on a fair-access block.
                    raise HttpFailure(e.code, urllib.parse.urlparse(url).hostname) from None
                if e.code == 416:
                    part.unlink(missing_ok=True)
                    info.unlink(missing_ok=True)
                if attempt == 4:
                    raise DataError('Bulk archive download failed.') from None
            except (urllib.error.URLError, TimeoutError, OSError):
                if attempt == 4:
                    raise DataError('Bulk archive connection failed; partial file retained.') from None
            self.control.wait(5 * 2 ** attempt)


class Database:
    def __init__(self, root: Path):
        root.mkdir(parents=True, exist_ok=True)
        self.root, self.lock = root, threading.RLock()
        self.conn = sqlite3.connect(root / 'research.sqlite3', check_same_thread=False, timeout=30)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript('''
        PRAGMA journal_mode=WAL;
        PRAGMA foreign_keys=ON;
        CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS securities(symbol TEXT PRIMARY KEY, name TEXT, cik INTEGER, exchange TEXT,
          market_cap REAL, price REAL, sector TEXT, scope TEXT, reason TEXT, retrieved_at TEXT, payload TEXT);
        CREATE TABLE IF NOT EXISTS companies(cik INTEGER PRIMARY KEY, symbol TEXT, name TEXT, aliases TEXT,
          market_cap REAL, sector TEXT, status TEXT DEFAULT 'queued', priority INTEGER DEFAULT 0,
          error TEXT DEFAULT '', metrics TEXT DEFAULT '{}', input_hash TEXT DEFAULT '', report_cap REAL,
          last_report TEXT DEFAULT '', last_checked TEXT DEFAULT '', stage TEXT DEFAULT '', snapshot TEXT DEFAULT '',
          active INTEGER DEFAULT 1);
        CREATE TABLE IF NOT EXISTS reports(id INTEGER PRIMARY KEY, cik INTEGER NOT NULL, kind TEXT NOT NULL,
          created_at TEXT NOT NULL, input_hash TEXT, document TEXT NOT NULL, sources TEXT NOT NULL, audit TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS reports_cik ON reports(cik, id DESC);
        CREATE TABLE IF NOT EXISTS stages(cache_key TEXT PRIMARY KEY, result TEXT NOT NULL, created_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY, ts TEXT, message TEXT);
        CREATE TABLE IF NOT EXISTS usage(id INTEGER PRIMARY KEY, ts TEXT, cik INTEGER, stage TEXT,
          input_tokens INTEGER, output_tokens INTEGER, model TEXT);
        ''')
        self.conn.commit()

    def execute(self, sql, params=()):
        with self.lock:
            c = self.conn.execute(sql, params)
            self.conn.commit()
            return c

    def rows(self, sql, params=()):
        with self.lock:
            return [dict(x) for x in self.conn.execute(sql, params).fetchall()]

    def getmeta(self, key, default=None):
        r = self.rows('SELECT value FROM meta WHERE key=?', (key,))
        return json.loads(r[0]['value']) if r else default

    def setmeta(self, key, value):
        self.execute('INSERT OR REPLACE INTO meta VALUES(?,?)', (key, json.dumps(value)))

    def log(self, text):
        # Callers never include request bodies, API keys or user-agent contact data.
        self.execute('INSERT INTO events(ts,message) VALUES(?,?)', (now(), str(text)[:2000]))

    def update(self, cik, **values):
        allowed = {'symbol','name','aliases','market_cap','sector','status','priority','error','metrics','input_hash',
                   'report_cap','last_report','last_checked','stage','snapshot','active'}
        if not values or not set(values).issubset(allowed):
            raise ValueError('Invalid company fields.')
        self.execute('UPDATE companies SET ' + ','.join(k + '=?' for k in values) + ' WHERE cik=?', (*values.values(), cik))

    def stage_get(self, key):
        r = self.rows('SELECT result FROM stages WHERE cache_key=?', (key,))
        return json.loads(r[0]['result']) if r else None

    def stage_set(self, key, value):
        self.execute('INSERT OR REPLACE INTO stages VALUES(?,?,?)', (key, json.dumps(value, allow_nan=False), now()))

    def close(self):
        with self.lock:
            self.conn.close()


class InstanceLock:
    """OS-released lock: crashing does not leave a stale PID blocking the app."""
    def __init__(self, root):
        root.mkdir(parents=True, exist_ok=True)
        self.f = open(root / '.instance.lock', 'a+b')
        self.f.seek(0)
        self.f.write(b'0')
        self.f.flush()
        self.f.seek(0)
        try:
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(self.f.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.f.close()
            raise SetupRequired('SmallCap Research is already open for this data folder.') from None

    def close(self):
        self.f.close()
