"""Shared helpers for the paper-* skills. Standard library only (PyYAML is the one extra).

Why these exist: every network source used here fails in a different way (Europe PMC returns
transient 503s, bioRxiv rate-limits a burst with 429/403, Semantic Scholar throttles anonymous
use), so all HTTP goes through one retrying getter and all callers treat "no data" as normal.
"""
import json
import os
import re
import subprocess
import time
import urllib.error
import urllib.request

UA = 'LitSkills/0.1 (personal literature skill; read-only API use)'
RETRY_STATUS = (429, 500, 502, 503, 504)
DOI_RE = re.compile(r'10\.\d{4,9}/[^\s"<>{}|^`\\\[\]]+', re.I)
ARXIV_RE = re.compile(r'arXiv[:\s]*(\d{4}\.\d{4,5})(v\d+)?', re.I)
PUNCT = str.maketrans({'，': ',', '。': '.', '；': ';', '：': ':', '（': '(', '）': ')', '？': '?',
                       '！': '!', '“': '"', '”': '"', '‘': "'", '’': "'", '－': '-', '—': '-',
                       '–': '-', '～': '~', '＜': '<', '＞': '>', '、': ',', '《': '"', '》': '"'})


def http_get(url, timeout=90, tries=3, headers=None):
    """Return (status, body, final_url, content_type). status 0 means a network error. Never raises.

    Retries only transient failures (429, 5xx, timeouts) with short backoff; a 404 or 403 is final.
    """
    hdr = {'User-Agent': UA}
    hdr.update(headers or {})
    last = (0, b'', url, '')
    for i in range(max(1, tries)):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=hdr), timeout=timeout) as r:
                return r.status, r.read(), r.geturl(), r.headers.get('Content-Type', '')
        except urllib.error.HTTPError as e:
            last = (e.code, e.read(2000), url, e.headers.get('Content-Type', ''))
            if e.code not in RETRY_STATUS:
                return last
        except Exception as e:  # noqa: BLE001 - any failure is reported through the status
            last = (0, type(e).__name__.encode(), url, '')
        if i < tries - 1:
            time.sleep(2 * (i + 1))
    return last


def http_json(url, **kw):
    status, body, *_ = http_get(url, **kw)
    if status != 200:
        return None
    try:
        return json.loads(body.decode('utf-8', 'replace'))
    except ValueError:
        return None


def norm_doi(s):
    s = (s or '').strip()
    s = re.sub(r'^(https?://(dx\.)?doi\.org/|doi:\s*)', '', s, flags=re.I)
    s = s.rstrip('.,;')
    return s.lower()


def slug(text, n=40):
    """ASCII folder-name fragment from a title, so paths stay shell-friendly."""
    t = re.sub(r'<[^>]+>', '', text or '').encode('ascii', 'ignore').decode().lower()
    t = re.sub(r'[^a-z0-9]+', '-', t).strip('-')
    return (t or 'paper')[:n].rstrip('-')


def norm_text(s):
    """Drop whitespace and unify punctuation, so a check is not defeated by formatting."""
    return re.sub(r'\s+', '', s or '').translate(PUNCT)


def out(obj):
    """One machine-readable line; the agent parses this instead of reading prose."""
    print(json.dumps(obj, ensure_ascii=False))


def repo_root():
    return os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(
        os.path.realpath(__file__)))))


def load_config(path=None):
    import yaml
    p = path or os.path.join(repo_root(), 'config.yaml')
    if not os.path.exists(p):
        return {}
    with open(p, encoding='utf-8') as f:
        return yaml.safe_load(f) or {}


def run(cmd, timeout=300):
    """Return (returncode, stdout_bytes, stderr_text); missing binaries become returncode 127."""
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=timeout)
        return r.returncode, r.stdout, r.stderr.decode('utf-8', 'replace')
    except FileNotFoundError:
        return 127, b'', 'command not found: %s' % cmd[0]
    except subprocess.TimeoutExpired:
        return 124, b'', 'timed out: %s' % cmd[0]


def read_frontmatter(path):
    """Return (dict, body_text) for a Markdown file with YAML frontmatter; missing → ({}, text)."""
    import yaml
    with open(path, encoding='utf-8') as f:
        text = f.read()
    if not text.startswith('---'):
        return {}, text
    end = text.find('\n---', 3)
    if end < 0:
        return {}, text
    try:
        meta = yaml.safe_load(text[3:end]) or {}
    except yaml.YAMLError:
        meta = {}
    return (meta if isinstance(meta, dict) else {}), text[end + 4:].lstrip('\n')


def write_if_absent(path, content):
    """Create a file only when it does not exist. Returns True when created."""
    if os.path.exists(path):
        return False
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, 'w', encoding='utf-8') as f:
        f.write(content)
    return True


def split_sections(body):
    """Split Markdown body into [(heading, text)] at '## ' headings. Text before the first
    heading gets heading ''. The table and the WeChat message are both built from these sections,
    which is what keeps the pushed text identical to the archived note."""
    secs, cur, buf = [], '', []
    for ln in (body or '').splitlines():
        if ln.startswith('## '):
            secs.append((cur, '\n'.join(buf).strip()))
            cur, buf = ln[3:].strip(), []
        else:
            buf.append(ln)
    secs.append((cur, '\n'.join(buf).strip()))
    return secs


def find_section(secs, *keys):
    for heading, text in secs:
        if all(k in heading for k in keys):
            return text
    return ''
