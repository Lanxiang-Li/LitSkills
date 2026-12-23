"""日报的数据脚本：检索候选池、跨天去重、分页列出、核对日报、推送。日报正文由模型来写（见 SKILL.md）。

    daily.py start [--force]                算出日期和工作目录；今天已经推送过就不再重复
    daily.py collect                        按主题检索（PubMed、Europe PMC、arXiv），去重、打分、挑候选池，写 candidates.json
    daily.py show [--offset 0 --limit 8]    分页列出候选池里的论文，供读和挑
    daily.py check --file digest.md         核对日报（对照 selection.json 和 candidates.json）
    daily.py push --file digest.md [--dry-run] [--secrets-file F]
    daily.py seed --ids-file F --date D     把以前已经在日报里出现过的论文编号记进去，以后不再重复（从别的日报系统迁过来时用）

一期的工作目录是 <data>/daily/<日期>/：candidates.json（脚本写）、selection.json 和 digest.md（模型写），
推送后多一个 pushed.txt。跨天的去重记录在 <data>/daily/state.sqlite3：同一篇论文只进一次日报。

<data> 默认是 <仓库>/data；环境变量 LITSKILLS_DATA_DIR 可以改它（只影响本脚本，测试用）。

标准库 + PyYAML。输出：给人看的几行，最后一行 JSON。退出码 3 表示有不合规的地方，改了再跑。
"""
import argparse
import collections
import datetime as dt
import functools
import html
import json
import os
import re
import sqlite3
import sys
import time
import unicodedata
import urllib.parse
import xml.etree.ElementTree as ET
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / '_shared'))
import lit  # noqa: E402
common = lit.common

EUTILS = 'https://eutils.ncbi.nlm.nih.gov/entrez/eutils/'
NCBI_PAUSE = 0.4             # NCBI 要求每秒不超过 3 次请求
SOURCE_ORDER = ('pubmed', 'europepmc', 'biorxiv', 'medrxiv', 'researchsquare', 'arxiv')
SOURCE_LABEL = {'pubmed': 'PubMed', 'europepmc': 'Europe PMC', 'biorxiv': 'bioRxiv', 'medrxiv': 'medRxiv',
                'researchsquare': 'Research Square', 'arxiv': 'arXiv'}
ARXIV_API = 'https://export.arxiv.org/api/query'
ATOM = '{http://www.w3.org/2005/Atom}'
ARXIV_NS = '{http://arxiv.org/schemas/atom}'
ARXIV_PAUSE = 4.0            # arXiv 要求两次请求间隔 3 秒以上
DEFAULT_CATS = ['cs.LG', 'cs.AI', 'q-bio.QM', 'q-bio.GN', 'q-bio.MN']
SERVER_SLUG = {'biorxiv': 'biorxiv', 'medrxiv': 'medrxiv', 'research square': 'researchsquare'}
SKIP_TITLE = ('correction', 'erratum', 'retraction', "editor's note", 'author correction', "publisher's note")
RETRACT_TYPES = ('Retracted Publication', 'Retraction of Publication', 'Published Erratum')
NUM = re.compile(r'(?<![\w.])(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+\.\d+|\d{3,})(?![\w])')
# 只是密钥的样子，不是裸词：AI 论文的摘要里出现 token 一类词是正常的
SECRET = re.compile(r'sctp|sctapi|ftqq|sendkey|github_pat_|ghp_|gho_|sk-[a-z0-9]{16,}|authorization\s*[:：]|'
                    r'bearer\s+[a-z0-9._\-]{16,}|access_token|api[_-]?key', re.I)
DASHES = {'\u2010': '-', '\u2011': '-', '\u2012': '-', '\u2013': '-', '\u2014': '-', '\u2015': '-', '\u2212': '-',
          '\u2018': "'", '\u2019': "'", '\u201c': '"', '\u201d': '"', '\u00a0': ' ', '\u2009': ' ', '\u202f': ' '}
SECTIONS = ('must_read', 'quick_scan')
FLOW_MIN, FLOW_MAX, NODE_MAX = 3, 6, 16
SHOW_PAGE = 8                # show 每页几篇
ARXIV_TIMEOUT = 25          # arXiv 接口正常也要十来秒才出第一个字节；再久多半是卡住了
# bioRxiv / medRxiv 的官方接口没有检索功能：把窗口里的记录全取回来，在本地按主题的词表筛。它们要求请求之间留出间隔。
PREPRINT_API = 'https://api.biorxiv.org/details/{api}/{start}/{end}/{cursor}'
PREPRINT_PAGE = 30            # 这个接口每页 30 条
PREPRINT_PAUSE = 1.2
PREPRINT_MAX_PAGES = 60
PREPRINT_SERVERS = (('biorxiv', 'bioRxiv', 'biorxiv', 'https://www.biorxiv.org'),
                    ('medrxiv', 'medRxiv', 'medrxiv', 'https://www.medrxiv.org'))
# Research Square 的接口要申请令牌（robots.txt 也不让抓），公开的 RSS 带着最近三天的摘要。
RS_RSS = 'https://www.researchsquare.com/rss.xml'
RS_CREATED = re.compile(r'created on (\d{4}-\d{2}-\d{2})')


# ---------- 路径与配置 ----------

def data_root():
    d = os.environ.get('LITSKILLS_DATA_DIR')
    if d:
        p = Path(d).expanduser()
        p.mkdir(parents=True, exist_ok=True)
        return p
    return Path(lit.data_dir())


def tzname(cfg):
    return (cfg.get('daily') or {}).get('timezone') or 'Asia/Shanghai'


def work(a, cfg):
    """返回 (工作目录, 日期)。日期默认是配置时区里的今天；--date 指定别的日子（补跑、测试）。"""
    d = getattr(a, 'date', None) or dt.datetime.now(ZoneInfo(tzname(cfg))).date().isoformat()
    return str(data_root() / 'daily' / d), d


def daily_cfg(cfg):
    d = dict(cfg.get('daily') or {})
    for k, v in (('lookback_days', 2), ('arxiv_lookback_days', 4), ('pool_max', 30), ('must_read_max', 5), ('quick_scan_max', 12),
                 ('must_read_target', 3), ('quick_scan_target', 7), ('total_target', 10), ('arxiv_max_results', 60),
                 ('cover_each_topic', True)):
        d.setdefault(k, v)
    d.setdefault('preprint_lookback_days', d['lookback_days'])       # bioRxiv、medRxiv、Research Square 直连时回看几天
    d['sources'] = d.get('sources') or {}
    d['topics'] = [t for t in (d.get('topics') or []) if isinstance(t, dict) and t.get('key')]
    d.setdefault('arxiv_categories', list(DEFAULT_CATS))
    return d


def labels_of(dc):
    return {t['key']: (t.get('label') or t['key']) for t in dc['topics']}


def db_path():
    return data_root() / 'daily' / 'state.sqlite3'


def read_candidates(d):
    return lit.read_json(os.path.join(d, 'candidates.json')) or {}


def pool(cands):
    return {p['id']: p for p in (cands.get('papers') or [])}


# ---------- 文字处理 ----------

def plain(s):
    """比较用的写法：Unicode 归一化，弯引号和各种横线统一，空白合并。只用于比对，不改原文。"""
    s = unicodedata.normalize('NFC', str(s or '')).translate(DASHES)
    return re.sub(r'\s+', ' ', s).strip()


def flat(s):
    """去掉空白和 Markdown 符号、统一标点、转小写：研究流程的节点是否出自正文，按这个比。"""
    return common.norm_text(plain(s).replace('*', '').replace('`', '')).lower()


def flatten(s):
    s = re.sub(r'https?://\S+|10\.\d{4,9}/\S+', ' ', plain(s))
    s = s.replace('·', '.').replace('‧', '.')
    return re.sub(r'(?<=\d),(?=\d{3}(?!\d))', '', s)      # 千分位


@functools.lru_cache(maxsize=None)
def word(term):
    """整词匹配，不分大小写：aging 不会命中 imaging，crop 不会命中 macropHAGE。
    词组里的空格和连字符可以互换（single-cell 也认 single cell），因为 arXiv 的摘常常在连字符后面断行。"""
    parts = [re.escape(x) for x in re.split(r'[\s\-]+', str(term).strip()) if x]
    return re.compile(r'(?<![0-9A-Za-z])%s(?![0-9A-Za-z])' % r'[\s\-]+'.join(parts), re.I)


def hits_of(title, abstract, terms):
    t = [x for x in terms if word(x).search(title or '')]
    return t + [x for x in terms if x not in t and word(x).search(abstract or '')]


def relevance(title, abstract, terms):
    """题名里命中一个词 3 分，摘要里命中一个词 1 分；词组（带空格或连字符）比单词多 1 分。"""
    hs = hits_of(title, abstract, terms)
    score = sum((3 if word(x).search(title or '') else 1) + (1 if re.search(r'[\s\-]', x) else 0) for x in hs)
    return score, hs


def is_excluded(title, abstract, terms):
    hay = '%s\n%s' % (title or '', abstract or '')
    return [x for x in (terms or []) if word(x).search(hay)]


def clean_text(s):
    """Europe PMC 的题名和摘要里会留着 HTML 实体和标签（&lt;b&gt;…&lt;/b&gt;；有时套了两层）：还原后去掉标签。"""
    t = html.unescape(html.unescape(str(s or '')))
    return re.sub(r'\s+', ' ', re.sub(r'<[^>]+>', '', t)).strip()


def title_key(t):
    return flat(t)[:60]


def clip(s, n):
    return lit.clip(plain(s), n)


# ---------- 跨天去重的状态库 ----------

def open_state():
    path = db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(path))
    con.execute('CREATE TABLE IF NOT EXISTS papers (id TEXT PRIMARY KEY, doi TEXT, pmid TEXT, arxiv_id TEXT, title TEXT, '
                 'group_name TEXT, first_seen TEXT, last_seen TEXT)')
    return con


def keys_of(pid, doi, pmid, aid, title):
    """一篇论文的几种认法：编号、DOI、PMID、arXiv 编号、题目前 60 个字符。"""
    ks = [str(pid or '').lower(), 't:' + title_key(title)]
    if doi:
        ks.append('doi:' + str(doi).lower())
    if pmid:
        ks.append('pmid:' + str(pmid))
    if aid:
        ks.append('arxiv:' + re.sub(r'v\d+$', '', str(aid)))
    return [k for k in ks if k and not k.endswith(':')]


def seen_before(con, date):
    seen = set()
    for row in con.execute('SELECT id, doi, pmid, arxiv_id, title FROM papers WHERE first_seen < ?', (date,)):
        seen.update(keys_of(*row))
    return seen


def record_pool(con, date, papers):
    con.execute('DELETE FROM papers WHERE first_seen = ?', (date,))
    con.executemany('INSERT OR REPLACE INTO papers VALUES (?, ?, ?, ?, ?, ?, ?, ?)', [
        (p['id'], (p.get('doi') or '').lower(), p.get('pmid') or '', p.get('arxiv_id') or '', p.get('title') or '',
          p.get('group') or '', date, date) for p in papers])
    con.commit()


# ---------- 检索 ----------

def terms_of(t, kind=None):
    src = (t.get('arxiv_terms') if kind == 'arxiv' else None) or t.get('terms') or []
    return [str(x).replace('"', '') for x in src if str(x).strip()]


def exclude_of(t, kind=None):
    src = (t.get('arxiv_exclude') if kind == 'arxiv' else None) or t.get('exclude') or []
    return [str(x) for x in src if str(x).strip()]


def epmc_query_of(topic):
    if topic.get('query'):
        return str(topic['query']).strip()
    return ' OR '.join('(TITLE:"%s" OR ABSTRACT:"%s")' % (x, x) for x in terms_of(topic))


def source_of(p):
    if p['kind'] != 'preprint':
        return 'europepmc'
    return SERVER_SLUG.get((p.get('venue') or '').strip().lower(), 'ppr')


def pack(p, key, source, score, matched):
    tags = list(matched)
    if p['kind'] == 'preprint':
        tags.append('预印本')
    if not p.get('abstract'):
        tags.append('无摘要')
    return {'id': p['id'], 'group': key, 'source': source, 'title': p['title'], 'authors': p.get('authors') or '',
            'venue': p.get('venue') or '', 'date': p.get('date') or '', 'doi': p.get('doi') or '', 'pmid': p.get('pmid') or '',
            'arxiv_id': p.get('arxiv_id') or '', 'url': p['url'], 'abstract': p.get('abstract') or '',
            'indexed': p.get('indexed') or p.get('date') or '',
            'abstract_missing': not bool(p.get('abstract')), 'tags': tags, 'relevance': score, 'matched_terms': list(matched),
            'is_preprint': p['kind'] == 'preprint'}


def collect_europepmc(dc, window):
    """一个主题一条检索式（太长的检索式会莫名只剩几条），只查题名和摘要，按入库日期取窗口。

    按入库日期而不是发表日期：期刊论文进 PubMed 时常带着早得多的那一期的日期，按发表日期取窗口会把
    刚入库的它们永远漏掉（实测一篇 11-01 出版、12-22 才入库的论文）。Europe PMC 收录 PubMed 有一天的延迟，
    所以期刊论文另有一个 PubMed 源；这里的预印本（bioRxiv、medRxiv、Research Square）只在 Europe PMC 里取。
    """
    out, total, failed, tried = [], 0, [], 0
    for t in dc['topics']:
        if t.get('epmc') is False:
            continue
        q = epmc_query_of(t)
        if not q:
            continue
        tried += 1
        recs, hits = lit.epmc_search('(%s) AND (SRC:MED OR SRC:PPR) AND FIRST_IDATE:[%s TO %s]' % (q, window[0], window[1]), max_results=400)
        if hits is None:
            failed.append(t['key'])
            continue
        total += hits or 0
        for r in recs:
            p = lit.epmc_paper(r)
            for k in ('title', 'abstract', 'venue'):
                p[k] = clean_text(p.get(k))
            if p['retracted'] or not p['title'] or p['title'].lower().startswith(SKIP_TITLE):
                continue
            if is_excluded(p['title'], p.get('abstract'), exclude_of(t)):
                continue
            score, matched = relevance(p['title'], p.get('abstract'), terms_of(t))
            if not score and not t.get('query'):
                continue                   # 自己写检索式的主题，不要求再命中词表
            p['indexed'] = (r.get('firstIndexDate') or p['date'] or '')[:10]
            out.append(pack(p, t['key'], source_of(p), score or 1, matched))
    st = 'failed' if (tried and len(failed) == tried) else 'ok'
    return out, {'status': st, 'count': total, 'error': ('Europe PMC 没有响应（主题 %s）' % '、'.join(failed)) if failed else ''}


def pubmed_query_of(topic):
    """PubMed 的检索式：词都限定在题名和摘要里，排除词用 NOT 挡掉。"""
    if topic.get('pubmed_query'):
        return str(topic['pubmed_query']).strip()
    terms = terms_of(topic)
    if not terms:
        return ''
    q = '(%s)' % ' OR '.join('"%s"[Title/Abstract]' % x for x in terms)
    ex = exclude_of(topic)
    return q + (' NOT (%s)' % ' OR '.join('"%s"[Title/Abstract]' % x for x in ex) if ex else '')


def parse_pubmed(body):
    out = []
    try:
        root = ET.fromstring(body)
    except ET.ParseError:
        return None

    MONTHS = {'jan': 1, 'feb': 2, 'mar': 3, 'apr': 4, 'may': 5, 'jun': 6, 'jul': 7, 'aug': 8, 'sep': 9, 'oct': 10, 'nov': 11, 'dec': 12}

    def ymd(el):
        if el is None:
            return ''
        y = el.findtext('Year') or ''
        m = (el.findtext('Month') or '').strip()[:3].lower()
        d = re.sub(r'\D', '', el.findtext('Day') or '') or '1'
        try:
            return dt.date(int(y), MONTHS.get(m, int(m) if m.isdigit() else 0), int(d)).isoformat()
        except (KeyError, ValueError):
            return ''


    for art in root.findall('.//PubmedArticle'):
        pmid = art.findtext('.//MedlineCitation/PMID') or ''
        t = art.find('.//ArticleTitle')
        title = clean_text(''.join(t.itertext())) if t is not None else ''
        if not pmid or not title or (title.startswith('[') and title.rstrip('.').endswith(']')):
            continue                          # 方括号包住的是译题，原文不是英文
        parts = []
        for ab in art.findall('.//Abstract/AbstractText'):
            txt = clean_text(''.join(ab.itertext()))
            if txt:
                parts.append(('%s: %s' % (ab.get('Label').upper(), txt)) if ab.get('Label') else txt)
        doi = next((x.text or '' for x in art.findall('.//ArticleIdList/ArticleId') if x.get('IdType') == 'doi'
                    and (x.text or '').strip()), '')
        types = [x.text or '' for x in art.findall('.//PublicationTypeList/PublicationType')]
        names = [(a.findtext('LastName') or a.findtext('CollectiveName') or a.findtext('ForeName') or '').strip()
                 for a in art.findall('.//AuthorList/Author')]
        names = [x for x in names if x]
        entrez = next((ymd(x) for x in art.findall('.//PubMedPubDate') if x.get('PubStatus') == 'entrez' and ymd(x)), '')
        pdate = ymd(art.find('.//ArticleDate')) or ymd(art.find('.//JournalIssue/PubDate'))
        p = {'id': ('doi:' + doi.strip().lower()) if doi.strip() else ('pmid:' + pmid), 'doi': doi.strip().lower(), 'pmid': pmid, 'arxiv_id': '',
             'title': title, 'venue': clean_text(art.findtext('.//Journal/Title')), 'date': pdate,
             'authors': ', '.join(names[:3]) + (' et al.' if len(names) > 3 else ''), 'abstract': ' '.join(parts),
             'url': 'https://pubmed.ncbi.nlm.nih.gov/%s/' % pmid, 'kind': 'article', 'pub_types': types, 'retracted': False, 'indexed': entrez}
        p['retracted'] = any(x in RETRACT_TYPES for x in types)
        out.append(p)
    return out


def collect_pubmed(dc, window):
    """PubMed 直连（E-utilities）：期刊论文进 PubMed 当天就能取到；Europe PMC 收录它们要晚一天。"""
    if not dc['sources'].get('pubmed', True):
        return [], None
    out, total, failed, tried, errors = [], 0, 0, 0, []
    for i, t in enumerate(dc['topics']):
        if t.get('pubmed') is False:
            continue
        q = pubmed_query_of(t)
        if not q:
            continue
        tried += 1
        if i:
            time.sleep(NCBI_PAUSE)
        params = {'db': 'pubmed', 'retmode': 'json', 'retmax': 100, 'sort': 'date', 'datetype': 'edat',
                  'mindate': window[0].replace('-', '/'), 'maxdate': window[1].replace('-', '/'), 'term': q}
        data = common.http_json(EUTILS + 'esearch.fcgi?' + urllib.parse.urlencode(params), timeout=30, tries=2)
        res = (data or {}).get('esearchresult') if isinstance(data, dict) else None
        if not isinstance(res, dict):
            failed += 1
            errors.append('%s：PubMed 没有响应' % (t.get('label') or t['key']))
            continue
        ids = [str(x) for x in (res.get('idlist') or [])]
        try:
            total += int(res.get('count') or 0)
        except (TypeError, ValueError):
            pass
        if not ids:
            continue
        time.sleep(NCBI_PAUSE)
        status, body, _, _ = common.http_get(EUTILS + 'efetch.fcgi?' + urllib.parse.urlencode(
            {'db': 'pubmed', 'rettype': 'abstract', 'retmode': 'xml', 'id': ','.join(ids)}), timeout=40, tries=2)
        papers = parse_pubmed(body) if status == 200 else None
        if papers is None:
            failed += 1
            errors.append('%s：PubMed 取详情失败' % (t.get('label') or t['key']))
            continue
        for p in papers:
            if p['retracted'] or p['title'].lower().startswith(SKIP_TITLE):
                continue
            if is_excluded(p['title'], p.get('abstract'), exclude_of(t)):
                continue
            score, matched = relevance(p['title'], p.get('abstract'), terms_of(t))
            if not score and not t.get('pubmed_query'):
                continue                   # 自己写检索式的主题，不要求再命中词表
            out.append(pack(p, t['key'], 'pubmed', score or 1, matched))
    return out, {'status': 'failed' if (tried and failed == tried) else 'ok', 'count': total, 'error': '；'.join(errors)}


def arxiv_fetch(query, max_results):
    # 按相关度排而不是按提交日期排：这个接口对带引号的词组也只是按单个词松散匹配，按日期排会被沾边的
    # 机器学习论文挤满；按相关度排，题名摘要里真有这个词的排在最前面。
    url = ARXIV_API + '?' + urllib.parse.urlencode({'search_query': query, 'start': 0, 'max_results': max_results,
                                                    'sortBy': 'relevance', 'sortOrder': 'descending'})
    status, body, _, _ = common.http_get(url, timeout=ARXIV_TIMEOUT, tries=1)
    if status != 200:
        return None, status, ('HTTP %s' % status if status else '%s 秒内没有响应' % ARXIV_TIMEOUT)
    try:
        root = ET.fromstring(body)
    except ET.ParseError as e:
        return None, status, '返回的不是 Atom（%s）' % type(e).__name__
    if root.tag != ATOM + 'feed':
        return None, status, '返回的不是 Atom feed'
    return root, status, ''


def arxiv_entries(root, window):
    """只收首次提交的新版本（published 和 updated 相同），提交日期落在窗口里。"""
    out, lo, hi = [], dt.date.fromisoformat(window[0]), dt.date.fromisoformat(window[1])
    for e in root.findall(ATOM + 'entry'):
        get = lambda tag: re.sub(r'\s+', ' ', (e.findtext(tag) or '')).strip()  # noqa: E731
        pub, upd = get(ATOM + 'published'), get(ATOM + 'updated')
        try:
            day = dt.date.fromisoformat(pub[:10])
        except ValueError:
            continue
        if (pub and upd and pub != upd) or not lo <= day <= hi:
            continue
        title = get(ATOM + 'title')
        aid = re.sub(r'v\d+$', '', ((e.findtext(ATOM + 'id') or '').rsplit('/abs/', 1)[-1].strip()))
        if not title or not aid:
            continue
        alt = next((x.get('href') for x in e.findall(ATOM + 'link') if x.get('rel') == 'alternate' and x.get('type') == 'text/html'), '')
        out.append({'id': 'arxiv:' + aid, 'doi': (get(ARXIV_NS + 'doi') or '').strip().lower(), 'pmid': '', 'arxiv_id': aid,
                    'title': title, 'venue': get(ARXIV_NS + 'journal_ref') or 'arXiv', 'date': day.isoformat(),
                    'authors': ', '.join((a.findtext(ATOM + 'name') or '').strip() for a in e.findall(ATOM + 'author'))[:200],
                    'abstract': get(ATOM + 'summary'), 'url': alt or 'https://arxiv.org/abs/' + aid, 'kind': 'preprint',
                    'pub_types': [], 'retracted': False})
    return out


def collect_arxiv(dc, window):
    """一个主题一条检索式，请求之间隔 4 秒。arXiv 的接口不稳（限流 429、超时都是常事）：被限流（429）就不再发
    后面的请求；超时或出错换下一个主题试，连着失败两次就停。一个都没取到时这一源记成 failed，日报照常只靠别的源。"""
    if not dc['sources'].get('arxiv', True):
        return [], None
    tops = [t for t in dc['topics'] if t.get('arxiv') is not False and (t.get('arxiv_query') or terms_of(t, 'arxiv'))]
    if not tops:
        return [], None
    win = 'submittedDate:[%s0000 TO %s2359]' % (window[0].replace('-', ''), window[1].replace('-', ''))
    cats = '(%s)' % ' OR '.join('cat:%s' % c for c in dc['arxiv_categories'] if c)
    parts = [cats] if cats != '()' else []
    out, errors, total, fails = [], [], 0, 0
    for i, t in enumerate(tops):
        if i:
            time.sleep(ARXIV_PAUSE)
        inner = '(%s)' % (t['arxiv_query'] if t.get('arxiv_query') else ' OR '.join('all:"%s"' % x for x in terms_of(t, 'arxiv')))
        root, status, err = arxiv_fetch(' AND '.join([inner] + parts + [win]), int(dc['arxiv_max_results']))
        if root is None:
            errors.append('%s（%s）' % (t.get('label') or t['key'], err))
            fails += 1
            if status == 429 or fails >= 2:
                break
            continue
        ents = arxiv_entries(root, window)
        total += len(ents)
        for p in ents:
            if is_excluded(p['title'], p['abstract'], exclude_of(t, 'arxiv')):
                continue
            score, matched = relevance(p['title'], p['abstract'], terms_of(t, 'arxiv'))
            if not score and not t.get('arxiv_query'):
                continue                   # arXiv 是全文各处匹配，这里要求题名或摘要里真有这个词
            out.append(pack(p, t['key'], 'arxiv', score or 1, matched))
    failed = bool(errors) and not out
    return out, {'status': 'failed' if failed else 'ok', 'count': total, 'error': '；'.join(errors)}


def local_children(node, name):
    """子节点里本地标签名（不带命名空间前缀）等于 name 的那些。"""
    return [c for c in node if (c.tag or '').rsplit('}', 1)[-1] == name]


def local_text(node, name):
    """第一个叫这个名字的子节点的文字（压平空白）；没有就返回空串。"""
    for c in local_children(node, name):
        return ' '.join(''.join(c.itertext()).split())
    return ''


def match_topics(dc, title, abstract, flag):
    """这篇的题名和摘要命中了哪些主题：[(主题键, 分数, 命中的词)]。自己写检索式、没给词的主题在本地没法判断，不参与。"""
    out = []
    if not title:
        return out
    for t in dc['topics']:
        if t.get(flag) is False or not terms_of(t):
            continue
        if is_excluded(title, abstract, exclude_of(t)):
            continue
        score, matched = relevance(title, abstract, terms_of(t))
        if score:
            out.append((t['key'], score, matched))
    return out


def brief_authors(text, sep):
    names = [x.strip() for x in str(text or '').split(sep) if x.strip()]
    return ', '.join(names[:3]) + (' et al.' if len(names) > 3 else '')


def collect_preprints(dc, window):
    """bioRxiv、medRxiv 直连：当天挂出的当天就能进日报（经 Europe PMC 要晚一两天）。

    接口按日期区间分页返回全部记录（每页 30 条），这里在本地按主题筛。已经在期刊上发表的记录不要
    （正式版会从 PubMed、Europe PMC 来）；同一篇的不同版本 DOI 相同，后面的去重会合并。
    返回 {源: (候选列表, 状态)}。
    """
    res = collections.OrderedDict()
    for name, label, api, site in PREPRINT_SERVERS:
        if dc['sources'].get(name, True) is False:
            continue
        got, cursor, total, err, pages, scanned = [], 0, 0, '', 0, 0
        while pages < PREPRINT_MAX_PAGES:
            st, body = common.http_get(PREPRINT_API.format(api=api, start=window[0], end=window[1], cursor=cursor),
                                       timeout=60, tries=2)[:2]
            if st != 200:
                err = ('HTTP %s' % st) if st else '没有响应'
                break
            try:
                data = json.loads(body.decode('utf-8', 'replace'))
                coll = data.get('collection') or []
                msg = (data.get('messages') or [{}])[0]
            except (ValueError, AttributeError):
                err = '返回的不是预期的 JSON'
                break
            if str(msg.get('status') or 'ok').lower() not in ('ok', 'no posts found'):
                err = str(msg.get('status'))
                break
            total, pages, scanned = int(msg.get('total') or 0), pages + 1, scanned + len(coll)
            for r in coll:
                if not isinstance(r, dict) or str(r.get('published') or 'NA').strip().upper() != 'NA':
                    continue
                doi = str(r.get('doi') or '').strip().lower()
                title = clean_text(r.get('title'))
                if not doi or not title or title.lower().startswith(SKIP_TITLE):
                    continue
                ver = str(r.get('version') or '')
                p = {'id': 'doi:' + doi, 'doi': doi, 'pmid': '', 'arxiv_id': '', 'title': title, 'authors': brief_authors(r.get('authors'), ';'),
                     'venue': label, 'date': str(r.get('date') or '')[:10], 'url': '%s/content/%sv%s' % (site, doi, ver) if ver else '%s/content/%s' % (site, doi),
                     'abstract': clean_text(r.get('abstract')), 'kind': 'preprint', 'indexed': str(r.get('date') or '')[:10]}
                for key, score, matched in match_topics(dc, title, p['abstract'], 'preprints'):
                    got.append(pack(p, key, name, score, matched))
            cursor += len(coll)
            if not coll or cursor >= total or len(coll) < PREPRINT_PAGE:
                break
            time.sleep(PREPRINT_PAUSE)
        failed = bool(err) and not scanned
        res[name] = (got, {'status': 'failed' if failed else 'ok', 'count': len({x['id'] for x in got}),
                           'scanned': scanned, 'error': ('bioRxiv 接口没有响应（%s）' % err) if failed else '',
                           'partial': '' if (failed or not err) else '取到第 %d 页时中断（%s）' % (pages, err)})
        time.sleep(PREPRINT_PAUSE)
    return res


def collect_researchsquare(dc, window):
    """Research Square：公开 RSS 里最近三天的预印本，带摘要；按“created on”的日期取窗口，在本地按主题筛。"""
    if dc['sources'].get('researchsquare', True) is False:
        return [], None
    st, body = common.http_get(RS_RSS, timeout=90, tries=2)[:2]
    if st != 200:
        return [], {'status': 'failed', 'count': 0, 'error': ('HTTP %s' % st) if st else '没有响应'}
    try:
        root = ET.fromstring(body)
    except ET.ParseError as e:
        return [], {'status': 'failed', 'count': 0, 'error': 'RSS 解析失败（%s）' % type(e).__name__}
    out, scanned = [], 0
    for item in [c for c in root.iter() if (c.tag or '').rsplit('}', 1)[-1] == 'item']:
        title = clean_text(local_text(item, 'title'))
        desc = local_text(item, 'description')
        m = RS_CREATED.search(desc)
        date = m.group(1) if m else ''
        doi = re.sub(r'^https?://(dx\.)?doi\.org/', '', local_text(item, 'doi'), flags=re.I).strip().lower()
        doi = re.sub(r'/v\d+$', '', doi)
        if not title or not doi:
            continue
        scanned += 1
        if not date or not (window[0] <= date <= window[1]):
            continue
        authors = next((local_text(item, k) for k in ('authors', 'creator', 'author') if local_text(item, k)), '')
        p = {'id': 'doi:' + doi, 'doi': doi, 'pmid': '', 'arxiv_id': '', 'title': title, 'authors': brief_authors(authors, ','),
             'venue': 'Research Square', 'date': date, 'url': local_text(item, 'link') or ('https://doi.org/' + doi),
             'abstract': clean_text(local_text(item, 'abstract')), 'kind': 'preprint', 'indexed': date}
        for key, score, matched in match_topics(dc, title, p['abstract'], 'preprints'):
            out.append(pack(p, key, 'researchsquare', score, matched))
    return out, {'status': 'ok', 'count': len({x['id'] for x in out}), 'scanned': scanned, 'error': ''}


def rank_key(x):
    """打分高的在前，同分看入库日期新的，再看发表日期，再同按编号。"""
    return (-int(x.get('relevance') or 0), [-ord(c) for c in (x.get('indexed') or '')], [-ord(c) for c in (x.get('date') or '')], x['id'])


def build_pool(cands, dc):
    """每个主题最多 max_items 篇，每个非空主题至少留它最好的一篇，总数不超过 pool_max。按主题的配置顺序排。"""
    cap_default = int(dc['pool_max'])
    caps = {t['key']: int(t.get('max_items') or cap_default) for t in dc['topics']}
    order = {t['key']: i for i, t in enumerate(dc['topics'])}
    ranked = sorted(cands, key=rank_key)
    chosen, per, taken = [], collections.Counter(), set()
    best = {}
    for x in ranked:
        best.setdefault(x['group'], x)
    for x in best.values():
        taken.add(x['id'])
        chosen.append(x)
        per[x['group']] += 1
    for x in ranked:
        if len(chosen) >= cap_default:
            break
        if x['id'] in taken or per[x['group']] >= caps.get(x['group'], cap_default):
            continue
        taken.add(x['id'])
        chosen.append(x)
        per[x['group']] += 1
    chosen.sort(key=rank_key)
    chosen.sort(key=lambda x: order.get(x['group'], 99))
    return chosen, per


# ---------- 子命令 ----------

def cmd_start(a):
    cfg = common.load_config(a.config)
    dc = daily_cfg(cfg)
    d, date = work(a, cfg)
    os.makedirs(d, exist_ok=True)
    if os.path.isfile(os.path.join(d, 'pushed.txt')) and not a.force:
        with open(os.path.join(d, 'pushed.txt'), encoding='utf-8') as f:
            at = f.readline().strip()
        print('[start] %s 的日报已经推送过（%s）。要重跑并再推一次，加 --force。' % (date, at))
        common.out({'ok': True, 'already_pushed': True, 'date': date, 'work_dir': d})
        return 0
    print('[start] 日报 %s。工作目录：%s。%s' % (date, d, '样张模式：最后一步只预览，不推送。' if lit.dry_requested() else '跑完后推送微信。'))
    on = [k for k in SOURCE_ORDER if dc['sources'].get(k, True)]
    print('[start] 名额：必读 %d 篇（最多 %d），速览 %d 条（最多 %d），合计 %d 篇。来源：%s。主题：%s。' % (
        dc['must_read_target'], dc['must_read_max'], dc['quick_scan_target'], dc['quick_scan_max'], dc['total_target'], '、'.join(SOURCE_LABEL.get(k, k) for k in on),
        '、'.join(labels_of(dc).values())))
    cands = read_candidates(d)
    if cands.get('papers'):
        cnt = collections.Counter(p['group'] for p in cands['papers'])
        labels = labels_of(dc)
        print('[start] 今天的候选池已经检索过：%d 篇（%s）。要重新检索就再运行一次 collect。' % (
            len(cands['papers']), '、'.join('%s %d 篇' % (labels.get(k, k), v) for k, v in cnt.items())))
    else:
        print('[start] 今天还没有检索。下一步：collect。')
    common.out({'ok': True, 'date': date, 'work_dir': d, 'dry_run': lit.dry_requested(), 'already_pushed': False,
                'quota': {k: dc[k] for k in ('must_read_target', 'must_read_max', 'quick_scan_target', 'quick_scan_max', 'total_target', 'pool_max')},
                'collected': bool(cands.get('papers')), 'topics': [{'key': t['key'], 'label': t.get('label') or t['key'], 'max_items': t.get('max_items')} for t in dc['topics']]})
    return 0


def cmd_collect(a):
    cfg = common.load_config(a.config)
    dc = daily_cfg(cfg)
    d, date = work(a, cfg)
    os.makedirs(d, exist_ok=True)
    # 窗口到运行日当天为止：运行时当天的记录大多还没入库，窗口两头都留一天重叠，跨天的去重由状态库负责。
    w_epmc = ((dt.date.fromisoformat(date) - dt.timedelta(days=int(dc['lookback_days']))).isoformat(), date)
    w_arx = ((dt.date.fromisoformat(date) - dt.timedelta(days=int(dc['arxiv_lookback_days']))).isoformat(), date)
    w_pre = ((dt.date.fromisoformat(date) - dt.timedelta(days=int(dc['preprint_lookback_days']))).isoformat(), date)
    t0, cands, sources = time.time(), [], collections.OrderedDict()
    if dc['sources'].get('pubmed', True):
        got, st = collect_pubmed(dc, w_epmc)
        cands += got
        sources['pubmed'] = st
    if dc['sources'].get('europepmc', True):
        got, st = collect_europepmc(dc, w_epmc)
        cands += got
        sources['europepmc'] = st
    got, st = collect_arxiv(dc, w_arx)
    if st:
        cands += got
        sources['arxiv'] = st
    for name, (got, st) in collect_preprints(dc, w_pre).items():
        cands += got
        sources[name] = st
    got, st = collect_researchsquare(dc, w_pre)
    if st:
        cands += got
        sources['researchsquare'] = st
    con = open_state()
    try:
        seen = seen_before(con, date)
    finally:
        con.close()
    keep, known, dropped_seen, dropped_dup = [], set(), 0, 0
    for x in sorted(cands, key=rank_key):
        ks = keys_of(x['id'], x.get('doi'), x.get('pmid'), x.get('arxiv_id'), x['title'])
        if any(k in seen for k in ks):
            dropped_seen += 1
        elif any(k in known for k in ks):
            dropped_dup += 1
        else:
            known.update(ks)
            keep.append(x)
    chosen, per = build_pool(keep, dc)
    con = open_state()
    try:
        record_pool(con, date, chosen)
    finally:
        con.close()
    tz = ZoneInfo(tzname(cfg))
    out = {'schema_version': 1, 'date': date, 'timezone': tzname(cfg),
           'lookback_days': {k: (int(dc['arxiv_lookback_days']) if k == 'arxiv' else int(dc['lookback_days']) if k in ('pubmed', 'europepmc')
                                    else int(dc['preprint_lookback_days'])) for k in sources},
           'sources': dict(sources), 'candidate_count': len(chosen), 'generated_at': dt.datetime.now(tz).isoformat(timespec='seconds'),
           'papers': chosen}
    lit.write_json(os.path.join(d, 'candidates.json'), out)
    labels = labels_of(dc)
    print('[collect] PubMed 和 Europe PMC 取 %s 至 %s 入库的；bioRxiv、medRxiv、Research Square 直连，取 %s 至 %s 挂出的；arXiv 取 %s 至 %s 提交的（%.0f 秒）。' % (
        w_epmc[0], w_epmc[1], w_pre[0], w_pre[1], w_arx[0], w_arx[1], time.time() - t0))
    for k, st in sources.items():
        print('[collect]   %s：%s%s；命中 %s 篇%s。' % (SOURCE_LABEL.get(k, k), '正常' if st['status'] == 'ok' else '失败',
                                                   ('（%s）' % st['error']) if st.get('error') else '', st['count'],
                                                   ('（翻了 %d 条记录）' % st['scanned']) if st.get('scanned') else ''))
    print('[collect]   往期已经进过日报的 %d 篇不再收，重复的 %d 篇合并。' % (dropped_seen, dropped_dup))
    if chosen:
        print('[collect] 候选池 %d 篇：%s。' % (len(chosen), '、'.join('%s %d 篇' % (labels.get(k, k), per[k]) for k in labels if per.get(k))))
    elif sources and all(st['status'] == 'failed' for st in sources.values()):
        print('[collect] 候选池是空的，而且每个来源都失败了：这是没取到，不是今天没有新论文。不要推送，在回复里写明。')
    else:
        print('[collect] 候选池是空的。日报只写标题和页脚，push 会发一行“今天没有新论文”。')
    pages = -(-len(chosen) // SHOW_PAGE) if chosen else 0
    print('[collect] 下一步：show 分页读（每页 %d 篇，共 %d 页）。' % (SHOW_PAGE, pages))
    common.out({'ok': True, 'date': date, 'work_dir': d, 'candidate_count': len(chosen),
                'sources': {k: {'status': v['status'], 'count': v['count']} for k, v in sources.items()},
                'by_topic': {k: per[k] for k in labels if per.get(k)}, 'dropped_seen': dropped_seen, 'dropped_dup': dropped_dup,
                'window': {'europepmc': list(w_epmc), 'preprints': list(w_pre), 'arxiv': list(w_arx)}, 'show_pages': pages})
    return 0


def cmd_show(a):
    cfg = common.load_config(a.config)
    dc = daily_cfg(cfg)
    d, date = work(a, cfg)
    cands = read_candidates(d)
    papers = cands.get('papers') or []
    if not cands:
        print('[show] 今天还没有检索，先运行 collect。')
        common.out({'ok': False, 'error': 'not_collected', 'date': date, 'work_dir': d})
        return 3
    labels, limit = labels_of(dc), (a.limit or 8)
    page = papers[a.offset:a.offset + limit]
    left = len(papers) - a.offset - len(page)
    print('[show] %s 的候选池共 %d 篇，列第 %d–%d 篇，这页之后还有 %d 篇。' % (date, len(papers), a.offset + 1, a.offset + len(page), left))
    for k, p in enumerate(page, a.offset + 1):
        print('%d. [%s] %s ｜%s｜%s｜%s' % (k, p['group'], p['title'], labels.get(p['group'], p['group']), p.get('venue') or '来源未知',
                                         '预印本' if p.get('is_preprint') else '期刊论文'))
        print('   日期：%s｜链接：%s｜命中：%s' % (p.get('date') or '未知', p['url'], '、'.join(p.get('matched_terms') or []) or '（按检索式）'))
        print('   摘要：%s' % (clip(p.get('abstract'), a.abstract) if p.get('abstract') else '（这一篇没有摘要）'))
    common.out({'ok': True, 'date': date, 'total': len(papers), 'offset': a.offset, 'count': len(page), 'has_more': left > 0,
                'index': list(range(a.offset + 1, a.offset + len(page) + 1))})
    return 0


# ---------- 核对 ----------

def split_sections(text):
    secs, cur, buf = collections.OrderedDict(), '_head', []
    for ln in text.splitlines():
        if ln.startswith('## '):
            secs[cur] = '\n'.join(buf).strip()
            cur, buf = ln[3:].strip(), []
        else:
            buf.append(ln)
    secs[cur] = '\n'.join(buf).strip()
    return secs


def sub_bullets(body, name):
    """“- 亮点及创新点：”这样的字段：同一行有内容就取它，否则取下面缩进的子条目，直到下一个顶层条目。"""
    lines = body.splitlines()
    for i, ln in enumerate(lines):
        m = re.match(r'^\s*-\s*%s[:：]\s*(.*)$' % name, ln)
        if not m:
            continue
        out = [m.group(1).strip()] if m.group(1).strip() else []
        for sub in lines[i + 1:]:
            ms = re.match(r'^\s+[-*]\s*(.+)$', sub)
            if ms:
                out.append(ms.group(1).strip())
            elif sub.strip():
                break
        return out
    return None          # 这个字段整行都没有


def field(body, name):
    m = re.search(r'^\s*-\s*%s[:：]\s*(.*)$' % name, body, re.M)
    return m.group(1).strip() if m else ''


def must_read_entries(section):
    out, cur = [], None
    for ln in section.splitlines():
        if ln.startswith('###'):
            cur = {'title': re.sub(r'^\d+\s*[.、)]\s*', '', ln.lstrip('#').strip()).strip(), 'raw': ''}
            out.append(cur)
        elif cur is not None:
            cur['raw'] += ln + '\n'
    for e in out:
        e['tags'], e['summary'], e['flow'] = field(e['raw'], '标签'), field(e['raw'], '摘要'), field(e['raw'], '研究流程')
        e['highlights'], e['limits'] = sub_bullets(e['raw'], '亮点及创新点'), sub_bullets(e['raw'], '局限性')
        e['links'] = re.findall(r'\[([^\]]*)\]\((\S+?)\)', e['raw'])
    return out


def quick_lines(section):
    out = []
    for ln in section.splitlines():
        m = re.match(r'^\s*-\s*\*\*(.+?)\*\*\s*[—–-]\s*(.*)$', ln)
        if not m:
            continue
        rest = m.group(2)
        summ = re.search(r'摘要[:：]\s*(.+?)(?=\s·\s*研究流程|$)', rest)
        flow = re.search(r'研究流程[:：]\s*(.+?)(?=\s·\s*局限性|$)', rest)
        lim = re.search(r'局限性[:：]\s*(.+?)(?=\s·\s*\[|$)', rest)
        out.append({'title': m.group(1).strip(), 'tags': re.findall(r'`([^`]+)`', rest.split('摘要', 1)[0]),
                    'summary': summ.group(1).strip() if summ else '', 'flow': flow.group(1).strip() if flow else '',
                    'limits': [lim.group(1).strip()] if lim and lim.group(1).strip() else [],
                    'links': re.findall(r'\[([^\]]*)\]\((\S+?)\)', rest)})
    return out


def flow_problems(flow, hay_lines):
    nodes = [x.strip() for x in re.split(r'→|->', flow or '')]
    if not FLOW_MIN <= len(nodes) <= FLOW_MAX:
        return ['研究流程要 %d 到 %d 个节点，现在是 %d 个' % (FLOW_MIN, FLOW_MAX, len(nodes))]
    hay, out = flat(' '.join(hay_lines)), []
    for n in nodes:
        if len(re.sub(r'\s+', '', n)) > NODE_MAX:
            out.append('流程节点超过 %d 个字：%s' % (NODE_MAX, n))
        elif flat(n) not in hay:
            out.append('流程节点在这一条的摘要或亮点里找不到（要原样取自那里）：%s' % n)
    if len(set(nodes)) != len(nodes):
        out.append('研究流程的节点有重复')
    return out


def number_problems(texts, abstract):
    """这些文字里的数字（3 位以上的整数和小数）必须能在摘要里找到。"""
    hay = re.sub(r'\s+', '', flatten(abstract))
    return sorted({m.group(0).replace(',', '') for t in texts for m in NUM.finditer(flatten(t)) if m.group(0).replace(',', '') not in hay})


def check_selection(sel, cands, dc, problems):
    papers = pool(cands)
    topics = {t['key']: t for t in dc['topics']}
    items = sel.get('papers')
    if not isinstance(items, list):
        problems.append('缺 selection.json（或里面没有 papers 列表）：先写它，再写日报')
        return {}, collections.Counter()
    if str(sel.get('date') or cands.get('date')) != str(cands.get('date') or ''):
        problems.append('selection.json 的 date（%s）和候选池的 date（%s）不一致' % (sel.get('date'), cands.get('date')))
    sel_map, per_sec, per_topic = {}, collections.Counter(), collections.Counter()
    for k, x in enumerate(items, 1):
        if not isinstance(x, dict):
            problems.append('selection 第 %d 条不是对象' % k)
            continue
        p = papers.get(str(x.get('id') or ''))
        if not p:
            problems.append('selection 第 %d 条不在今天的候选池里：%s' % (k, x.get('id') or '（空）'))
            continue
        if p['id'] in sel_map:
            problems.append('《%s》在 selection 里选了两次' % clip(p['title'], 40))
            continue
        if x.get('section') not in SECTIONS:
            problems.append('《%s》的 section 只能是 must_read 或 quick_scan' % clip(p['title'], 40))
            continue
        sel_map[p['id']] = x
        per_sec[x['section']] += 1
        per_topic[p['group']] += 1
        if x.get('group') and x['group'] != p['group']:
            problems.append('《%s》的 group 应为 %s' % (clip(p['title'], 40), p['group']))
        if not str(x.get('reason') or '').strip():
            problems.append('《%s》在 selection 里没有写入选理由' % clip(p['title'], 40))
        if x['section'] == 'must_read':
            if topics.get(p['group'], {}).get('allow_must_read') is False:
                problems.append('主题“%s”的论文不进必读：《%s》' % (labels_of(dc).get(p['group'], p['group']), clip(p['title'], 40)))
            ls = x.get('limitations_source')
            if not isinstance(ls, list) or not ls or not {str(v) for v in ls} <= {'author', 'model'}:
                problems.append('《%s》的 limitations_source 应是 author、model 的非空子集' % clip(p['title'], 40))
    n, groups = len(papers), {p['group'] for p in papers.values()}
    eligible = sum(1 for p in papers.values() if topics.get(p['group'], {}).get('allow_must_read') is not False)
    if per_sec['must_read'] > int(dc['must_read_max']):
        problems.append('必读最多 %d 篇，现在 %d 篇' % (dc['must_read_max'], per_sec['must_read']))
    if per_sec['quick_scan'] > int(dc['quick_scan_max']):
        problems.append('速览最多 %d 条，现在 %d 条' % (dc['quick_scan_max'], per_sec['quick_scan']))
    if per_sec['must_read'] < min(int(dc['must_read_target']), eligible):
        problems.append('必读不足：应为 %d 篇，现在 %d 篇' % (min(int(dc['must_read_target']), eligible), per_sec['must_read']))
    if len(sel_map) < min(int(dc['total_target']), n):
        problems.append('入选总数不足：应为 %d 篇，现在 %d 篇' % (min(int(dc['total_target']), n), len(sel_map)))
    for key, t in topics.items():
        cap = t.get('max_selected')
        if cap is not None and per_topic[key] > int(cap):
            problems.append('主题“%s”最多入选 %s 篇，现在 %d 篇' % (labels_of(dc).get(key, key), cap, per_topic[key]))
        if dc.get('cover_each_topic', True) and key in groups and not per_topic[key] \
                and min(int(dc['total_target']), n) >= len(groups) and int(cap or 1) > 0:
            problems.append('候选池里有主题“%s”的论文，却没有一篇入选' % labels_of(dc).get(key, key))
    return sel_map, per_sec


def run_check(cands, sel, text, date, dc):
    """全部硬规则。返回 (问题列表, 提醒列表)。"""
    problems, warns = [], []
    papers = pool(cands)
    by_title = collections.defaultdict(list)
    for p in papers.values():
        by_title[plain(p['title'])].append(p)
    sel_map, per_sec = check_selection(sel, cands, dc, problems) if cands else ({}, collections.Counter())
    first = next((ln.strip() for ln in text.splitlines() if ln.strip()), '')
    if first != '# 学术速递 · %s' % (cands.get('date') or date):
        problems.append('第一行应是“# 学术速递 · %s”，现在是：%s' % (cands.get('date') or date, clip(first, 40)))
    if re.search(r'^\s*\|.*\|\s*$', text, re.M):
        problems.append('日报里有表格：微信里会超出手机屏幕，改成列表')
    m = SECRET.search(text)
    if m:
        problems.append('正文里出现了像密钥的内容（%s…），删掉' % m.group(0))
    secs = split_sections(text)
    must_sec = next((v for k, v in secs.items() if '必读' in k), '')
    quick_sec = next((v for k, v in secs.items() if '速览' in k), '')
    ents, quicks = must_read_entries(must_sec), quick_lines(quick_sec)
    used = collections.Counter()

    def find(title):
        ps = by_title.get(plain(title)) or []
        return ps[0] if len(ps) == 1 else None

    for k, e in enumerate(ents, 1):
        p = find(e['title'])
        if not p:
            problems.append('必读第 %d 条的题目不在候选池里，或被改写了（要逐字照抄）：%s' % (k, clip(e['title'], 60)))
            continue
        used[p['id']] += 1
        item = sel_map.get(p['id'])
        if not item or item.get('section') != 'must_read':
            problems.append('必读第 %d 条《%s》没有在 selection.json 里登记成 must_read' % (k, clip(p['title'], 40)))
        what = '必读《%s》' % clip(p['title'], 30)
        for name, val in (('标签', e['tags']), ('摘要', e['summary']), ('研究流程', e['flow'])):
            if not val:
                problems.append('%s缺“%s”' % (what, name))
        if e['highlights'] is None:
            problems.append('%s缺“亮点及创新点”' % what)
        elif not e['highlights']:
            problems.append('%s的“亮点及创新点”没有条目' % what)
        if e['limits'] is None:
            problems.append('%s缺“局限性”' % what)
        if not any(u.rstrip('/') == p['url'].rstrip('/') for _, u in e['links']):
            problems.append('%s的原文链接不对，应为 %s' % (what, p['url']))
        for pr in flow_problems(e['flow'], [e['summary']] + (e['highlights'] or [])):
            problems.append('%s：%s' % (what, pr))
        lost = number_problems([e['summary']] + (e['highlights'] or []) + (e['limits'] or []), p.get('abstract'))
        if lost:
            problems.append('%s里这些数字在摘要里找不到：%s' % (what, '、'.join(lost[:10])))
        # 局限性每条都要标明是谁说的；一条里可以既有作者说明又有模型判断
        if [b for b in (e['limits'] or []) if '模型判断' not in b and '作者说明' not in b]:
            problems.append('%s的“局限性”每一条里要有“（模型判断）”或“（作者说明）”' % what)
        marks = {mk for b in (e['limits'] or []) for mk, zh in (('model', '模型判断'), ('author', '作者说明')) if zh in b}
        if item and isinstance(item.get('limitations_source'), list) and item['limitations_source']:
            src = {str(v) for v in item['limitations_source']}
            if marks != src:
                problems.append('%s的局限性标注（%s）和 selection 里的 limitations_source（%s）不一致' % (
                    what, '、'.join(sorted(marks)) or '无', '、'.join(sorted(src))))
    for k, q in enumerate(quicks, 1):
        p = find(q['title'])
        if not p:
            problems.append('速览第 %d 条的题目不在候选池里，或被改写了（要逐字照抄）：%s' % (k, clip(q['title'], 60)))
            continue
        used[p['id']] += 1
        item = sel_map.get(p['id'])
        if not item or item.get('section') != 'quick_scan':
            problems.append('速览第 %d 条《%s》没有在 selection.json 里登记成 quick_scan' % (k, clip(p['title'], 40)))
        what = '速览《%s》' % clip(p['title'], 30)
        for name, val in (('标签', q['tags']), ('摘要', q['summary']), ('研究流程', q['flow']), ('局限性', q['limits'])):
            if not val:
                problems.append('%s缺“%s”' % (what, name))
        if not any(u.rstrip('/') == p['url'].rstrip('/') for _, u in q['links']):
            problems.append('%s的链接不对，应为 %s' % (what, p['url']))
        for pr in flow_problems(q['flow'], [q['summary']]):
            problems.append('%s：%s' % (what, pr))
        lost = number_problems([q['summary']] + q['limits'], p.get('abstract'))
        if lost:
            problems.append('%s里这些数字在摘要里找不到：%s' % (what, '、'.join(lost[:10])))
    for pid, n in used.items():
        if n > 1:
            problems.append('《%s》在日报里出现了 %d 次，同一题目只能出现一次' % (clip(papers[pid]['title'], 40), n))
    for pid, item in sel_map.items():
        if not used[pid]:
            problems.append('《%s》在 selection 里登记了，日报里却没有写它' % clip(papers[pid]['title'], 40))
    if per_sec['must_read'] != len(ents):
        problems.append('必读条数和 selection 不一致：日报 %d 条，selection %d 条' % (len(ents), per_sec['must_read']))
    if per_sec['quick_scan'] != len(quicks):
        problems.append('速览条数和 selection 不一致：日报 %d 条，selection %d 条' % (len(quicks), per_sec['quick_scan']))
    tail = text.rsplit('\n---', 1)[-1] if '\n---' in text else '\n'.join(text.splitlines()[-6:])
    src_line = next((ln for ln in reversed(tail.splitlines()) if ln.strip().startswith('来源')), '')
    for name, st in (cands.get('sources') or {}).items():
        ok = re.search(r'%s\s*[（(]?\s*(ok|正常)' % re.escape(name), src_line, re.I)
        bad = re.search(r'%s\s*[（(]?\s*(failed|失败)' % re.escape(name), src_line, re.I)
        if not (ok if st.get('status') == 'ok' else bad):
            problems.append('页脚的“来源：”里要写上 %s 的状态（%s）' % (name, 'ok' if st.get('status') == 'ok' else 'failed'))
    m = re.search(r'候选[:：]\s*(\d+)', tail)
    if not m or int(m.group(1)) != len(papers):
        problems.append('页脚要写“候选：%d”（候选池的篇数）' % len(papers))
    m = re.search(r'入选[:：]\s*(\d+)', tail)
    if not m or int(m.group(1)) != len(sel_map):
        problems.append('页脚要写“入选：%d”（selection 的篇数）' % len(sel_map))
    m = re.search(r'生成[:：]\s*(\S+)', tail)
    try:
        dt.datetime.fromisoformat(m.group(1)) if m else None
    except ValueError:
        m = None
    if not m:
        problems.append('页脚要写“生成：<ISO8601 时间>”，例如 生成：2026-12-23T08:10:00+08:00')
    return problems, warns


def cmd_check(a):
    cfg = common.load_config(a.config)
    dc = daily_cfg(cfg)
    d, date = work(a, cfg)
    cands = read_candidates(d)
    if not cands:
        print('[check] 今天还没有检索，先运行 collect。')
        common.out({'ok': False, 'error': 'not_collected', 'date': date})
        return 3
    path = os.path.expanduser(a.file)
    if not os.path.isfile(path):
        common.out({'ok': False, 'error': '日报文件不存在', 'file': path})
        return 2
    with open(path, encoding='utf-8') as f:
        text = f.read()
    problems, warns = run_check(cands, lit.read_json(os.path.join(d, 'selection.json')) or {}, text, date, dc)
    size = len(text.encode('utf-8'))
    for p in problems:
        print('[check] 问题：' + p)
    for w in warns:
        print('[check] 提醒：' + w)
    print('[check] %s。全文 %d 字节，推微信是 %d 条。' % ('不通过，共 %d 个问题' % len(problems) if problems else '通过', size, len(lit.split_message(text))))
    common.out({'ok': not problems, 'problems': problems, 'warnings': warns, 'bytes': size})
    return 0 if not problems else 3


def cmd_push(a):
    cfg = common.load_config(a.config)
    d, date = work(a, cfg)
    cands = read_candidates(d)
    path = os.path.expanduser(a.file)
    if not cands or not os.path.isfile(path):
        common.out({'ok': False, 'error': '找不到日报或今天的候选池（先 start、collect）', 'file': path})
        return 2
    with open(path, encoding='utf-8') as f:
        text = f.read()
    if not a.force:
        problems, _ = run_check(cands, lit.read_json(os.path.join(d, 'selection.json')) or {}, text, date, daily_cfg(cfg))
        if problems:
            for p in problems:
                print('[push] 不发送，日报还没通过核对：%s' % p)
            common.out({'ok': False, 'error': 'check_failed', 'problems': problems})
            return 3
    title = '学术速递 · %s' % date[5:]
    sts = cands.get('sources') or {}
    if sts and all((v or {}).get('status') == 'failed' for v in sts.values()) and not a.force:
        print('[push] 不发送：每个来源都失败了，这是没取到，不是今天没有新论文。')
        common.out({'ok': False, 'error': 'all_sources_failed', 'date': date})
        return 3
    if not cands.get('papers') and not a.send_empty:
        if a.no_send_empty:
            print('[push] 候选池是空的，按要求不发送。')
            common.out({'ok': True, 'skipped': 'empty_pool', 'date': date})
            return 0
        text = '# %s\n\n今天没有新论文。' % title
    sec = a.secrets_file or (cfg.get('push') or {}).get('secrets_file')
    if sec and not lit.dry_requested(a.dry_run) and not os.path.isfile(os.path.expanduser(sec)):      # 预览不需要密钥
        print('[push] 密钥文件不存在，不发送：%s' % sec)
        common.out({'ok': False, 'error': 'secrets_file_not_found', 'secrets_file': sec, 'date': date})
        return 2
    res = lit.send(text, title, secrets_file=sec, dry=a.dry_run, result_json=os.path.join(d, 'push-result.json'))
    if res.get('ok') and not res.get('dry_run'):
        with open(os.path.join(d, 'pushed.txt'), 'w', encoding='utf-8') as f:
            f.write(dt.datetime.now(ZoneInfo(tzname(cfg))).isoformat(timespec='seconds') + '\n' + title + '\n')
    common.out(res)
    return 0 if res.get('ok') else 1


def cmd_seed(a):
    """把以前已经在日报里出现过的论文编号（一行一个：doi:… / arxiv:… / pmid:…，或 DOI、arXiv 编号本身）记进状态库。"""
    path = os.path.expanduser(a.ids_file)
    with open(path, encoding='utf-8') as f:
        lines = [ln.strip() for ln in f if ln.strip() and not ln.startswith('#')]
    con = open_state()
    n = 0
    try:
        for ln in lines:
            pid = ln.lower()
            if not re.match(r'^(doi|arxiv|pmid):', pid):
                pid = ('arxiv:' + re.sub(r'v\d+$', '', pid)) if re.match(r'^\d{4}\.\d{4,5}', pid) else 'doi:' + pid
            con.execute('INSERT OR IGNORE INTO papers VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
                        (pid, pid[4:] if pid.startswith('doi:') else '', pid[4:] if pid.startswith('pmid:') else '',
                         re.sub(r'v\d+$', '', pid[6:]) if pid.startswith('arxiv:') else '', '', '', a.date or '', a.date or ''))
            n += 1
        con.commit()
    finally:
        con.close()
    print('[seed] 记了 %d 个编号（日期 %s）：它们不会再进日报。' % (n, a.date or '更早'))
    common.out({'ok': True, 'seeded': n, 'date': a.date})
    return 0


def main():
    shared = argparse.ArgumentParser(add_help=False)
    shared.add_argument('--date', default=argparse.SUPPRESS, help='哪一天的日报（YYYY-MM-DD），默认今天；写在子命令前后都行')
    shared.add_argument('--config', default=argparse.SUPPRESS, help='配置文件（默认是仓库根目录的 config.yaml）；写在子命令前后都行')
    ap = argparse.ArgumentParser(description='日报的数据脚本', parents=[shared])
    sub = ap.add_subparsers(dest='cmd', required=True, parser_class=lambda **kw: argparse.ArgumentParser(**dict(kw, parents=[shared])))

    def add(name, fn, *args):
        p = sub.add_parser(name)
        for opts, kw in args:
            p.add_argument(*opts, **kw)
        p.set_defaults(fn=fn)
        return p
    add('start', cmd_start, (('--force',), {'action': 'store_true', 'help': '今天已经推送过也照样从头跑（会再推一次）'}))
    add('collect', cmd_collect)
    add('show', cmd_show, (('--offset',), {'type': int, 'default': 0}), (('--limit',), {'type': int, 'default': SHOW_PAGE}),
        (('--abstract',), {'type': int, 'default': 1500, 'help': '每篇摘要最多显示多少字'}))
    add('check', cmd_check, (('--file',), {'required': True, 'help': '日报正文 digest.md'}))
    add('push', cmd_push, (('--file',), {'required': True, 'help': '日报正文 digest.md'}), (('--dry-run',), {'action': 'store_true'}),
        (('--secrets-file',), {}), (('--send-empty',), {'action': 'store_true', 'help': '候选池为空时照发日报本身，而不是一行提示'}),
        (('--no-send-empty',), {'action': 'store_true', 'help': '候选池为空时不发送'}),
        (('--force',), {'action': 'store_true', 'help': '不核对就直接发（不建议）'}))
    add('seed', cmd_seed, (('--ids-file',), {'required': True, 'help': '一行一个编号：doi:… / arxiv:… / pmid:…，或 DOI、arXiv 编号本身'}))
    a = ap.parse_args()
    a.date = getattr(a, 'date', None)
    a.config = getattr(a, 'config', None)     # 不给这两个设默认值：设了会把子命令前面写的值冲掉
    return a.fn(a)


if __name__ == '__main__':
    sys.exit(main())
