"""认论文：题目 / DOI / 链接 / PDF → meta.json

用法：
  resolve.py --doi 10.1038/xxxx [--out 目录]
  resolve.py --url https://www.biorxiv.org/content/... [--out 目录]
  resolve.py --pdf /路径/原文.pdf [--out 目录]
  resolve.py --title "论文标题" [--pick 序号] [--out 目录]    只给标题：有标题完全一致的候选就直接选定，否则列出候选，--pick 选定其一

为什么要先认论文：标题相近的论文很多，PDF 首页印的 DOI 也可能是文中引用的。这里用 Crossref
核对标题、类型和是否已有正式版，用 Europe PMC 取 PMID / PMCID 与全文链接，避免读错论文。
每个来源都可能失败：查不到就留空并记进 notes，不中断。
"""
import argparse
import json
import os
import re
import sys
import urllib.parse

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import common  # noqa: E402

EPMC = 'https://www.ebi.ac.uk/europepmc/webservices/rest/'
OPENALEX = 'https://api.openalex.org/works/'
S2 = 'https://api.semanticscholar.org/graph/v1/paper/'


def parse_url(u):
    u = u.strip()
    m = re.search(r'doi\.org/(10\.\d{4,9}/[^\s?#]+)', u, re.I)
    if m:
        return {'doi': m.group(1)}
    m = re.search(r'(?:biorxiv|medrxiv)\.org/content/(10\.\d{4,9}/[^\s?#]+)', u, re.I)
    if m:
        return {'doi': re.sub(r'v\d+$', '', m.group(1)), 'server': re.search(r'(biorxiv|medrxiv)', u, re.I).group(1).lower()}
    m = re.search(r'arxiv\.org/(?:abs|pdf|html)/(\d{4}\.\d{4,5})', u, re.I)
    if m:
        return {'arxiv': m.group(1)}
    m = re.search(r'pubmed\.ncbi\.nlm\.nih\.gov/(\d+)', u)
    if m:
        return {'pmid': m.group(1)}
    m = re.search(r'europepmc\.org/article/(?:MED|PPR)/(\d+)', u)
    if m:
        return {'pmid': m.group(1)}
    m = re.search(r'(PMC\d+)', u)
    if m:
        return {'pmcid': m.group(1)}
    m = re.search(r'nature\.com/articles/([^\s?#]+)', u)
    if m:
        return {'doi': '10.1038/' + m.group(1)}
    m = re.search(r'(10\.\d{4,9}/[^\s?#]+)', u)
    if m:
        return {'doi': m.group(1)}
    return {}


def pdf_text(path, pages=3):
    rc, so, se = common.run(['pdftotext', '-l', str(pages), '-enc', 'UTF-8', path, '-'])
    return so.decode('utf-8', 'replace') if rc == 0 else ''


def crossref(doi):
    if not doi:
        return {}
    d = common.http_json('https://api.crossref.org/works/' + urllib.parse.quote(doi, safe='/'), timeout=60)
    return (d or {}).get('message') or {}


def cr_title(cr):
    t = cr.get('title') or []
    return re.sub(r'<[^>]+>', '', t[0]).strip() if t else ''


def cr_authors(cr):
    names = []
    for a in cr.get('author') or []:
        fam = a.get('family') or a.get('name') or ''
        giv = a.get('given') or ''
        names.append((giv + ' ' + fam).strip() or a.get('name', ''))
    return names


def cr_year(cr):
    for k in ('published', 'published-online', 'issued', 'posted', 'submitted', 'created'):
        parts = (cr.get(k) or {}).get('date-parts') or []
        if parts and parts[0] and parts[0][0]:
            return str(parts[0][0])
    return ''


def epmc_search(query, core=True, n=5):
    url = EPMC + 'search?query=' + urllib.parse.quote(query) + '&format=json&resultType=%s&pageSize=%d' % (
        'core' if core else 'lite', n)
    d = common.http_json(url)
    return ((d or {}).get('resultList') or {}).get('result') or []


def epmc_record(r):
    ji = r.get('journalInfo') or {}
    return {
        'source': r.get('source'), 'id': r.get('id'), 'title': r.get('title') or '',
        'authors': (r.get('authorString') or '')[:100],
        'venue': ((ji.get('journal') or {}).get('title')) or (r.get('bookOrReportDetails') or {}).get('publisher', ''),
        'year': r.get('pubYear') or '', 'date': r.get('firstPublicationDate') or '',
        'doi': (r.get('doi') or '').lower() or None, 'pmid': r.get('pmid') or None, 'pmcid': r.get('pmcid') or None,
        'cited': r.get('citedByCount'), 'is_oa': r.get('isOpenAccess') == 'Y', 'in_epmc': r.get('inEPMC') == 'Y',
        'pub_types': (r.get('pubTypeList') or {}).get('pubType') or [],
        'fulltext_urls': [{'url': f.get('url'), 'style': f.get('documentStyle'), 'avail': f.get('availabilityCode')}
                          for f in ((r.get('fullTextUrlList') or {}).get('fullTextUrl') or [])],
    }


def search_title(title, n=5):
    cands = []
    for r in epmc_search(title, core=False, n=n):
        cands.append(epmc_record(r))
    if not cands:
        d = common.http_json('https://api.crossref.org/works?query.bibliographic=' + urllib.parse.quote(title) + '&rows=%d' % n)
        for it in ((d or {}).get('message') or {}).get('items') or []:
            cands.append({'source': 'crossref', 'id': it.get('DOI'), 'title': cr_title(it), 'authors': ', '.join(cr_authors(it)[:6]),
                          'venue': (it.get('container-title') or [''])[0], 'year': cr_year(it), 'doi': (it.get('DOI') or '').lower(),
                          'pub_types': [it.get('type') or '']})
    return cands


def arxiv_lookup(aid):
    status, body, *_ = common.http_get('https://export.arxiv.org/api/query?id_list=' + aid, timeout=40)
    if status != 200:
        return {}
    x = body.decode('utf-8', 'replace')
    m = re.search(r'<entry>(.*?)</entry>', x, flags=re.S)
    if not m:
        return {}
    e = m.group(1)
    return {'title': re.sub(r'\s+', ' ', (re.search(r'<title>(.*?)</title>', e, flags=re.S) or [None, ''])[1]).strip(),
            'authors': ', '.join(re.findall(r'<name>(.*?)</name>', e)),
            'year': ((re.search(r'<published>(\d{4})', e) or [None, ''])[1]),
            'arxiv_doi': (re.search(r'<arxiv:doi[^>]*>(.*?)</arxiv:doi>', e) or [None, ''])[1] or None}


def openalex_versions(doi):
    """OpenAlex groups the preprint and the journal version of one paper under `locations` (free, one lookup)."""
    d = common.http_json(OPENALEX + 'doi:' + urllib.parse.quote(doi, safe='/') + '?select=locations,cited_by_count', timeout=40)
    res = {'versions': [], 'cited': None}
    if not d:
        return res
    res['cited'] = d.get('cited_by_count')
    for loc in d.get('locations') or []:
        src = ((loc.get('source') or {}).get('display_name')) or ''
        landing = loc.get('landing_page_url') or ''
        m = re.search(r'10\.\d{4,9}/[^\s?#]+', landing, flags=re.I)
        res['versions'].append({'version': loc.get('version'), 'venue': src, 'doi': m.group(0).lower() if m else None,
                                'oa_pdf': (loc.get('pdf_url') or None)})
    return res


def s2_lookup(doi):
    if not doi:
        return {}
    d = common.http_json(S2 + 'DOI:' + urllib.parse.quote(doi, safe='/') + '?fields=openAccessPdf,externalIds,tldr,citationCount', timeout=40)
    if not d or 'error' in d:
        return {}
    return {'oa_pdf': (d.get('openAccessPdf') or {}).get('url'), 'ids': d.get('externalIds') or {},
            'tldr': (d.get('tldr') or {}).get('text'), 'cited': d.get('citationCount')}


def build(info, local_pdf, notes):
    meta = {'doi': common.norm_doi(info['doi']) if info.get('doi') else None, 'pmid': info.get('pmid'),
            'pmcid': info.get('pmcid'), 'arxiv_id': info.get('arxiv'), 'pdf': local_pdf,
            'title_guess': info.get('title_guess'), 'title': '', 'authors': '', 'venue': '', 'year': '',
            'type': '', 'preprint_server': info.get('server'), 'published_doi': None, 'preprint_doi': None,
            'retracted': False, 'is_oa': False, 'oa_pdf': None, 'fulltext_urls': [], 'cited': None, 'tldr': None}
    cr = crossref(meta['doi'])
    if cr:
        meta['title'], meta['authors'] = cr_title(cr), ', '.join(cr_authors(cr))
        meta['venue'], meta['year'] = (cr.get('container-title') or [''])[0], cr_year(cr)
        rel = cr.get('relation') or {}
        if rel.get('is-preprint-of'):
            meta['published_doi'] = (rel['is-preprint-of'][0] or {}).get('id', '').lower() or None
        if rel.get('has-preprint'):
            meta['preprint_doi'] = (rel['has-preprint'][0] or {}).get('id', '').lower() or None
        if any((u or {}).get('type') == 'retraction' for u in cr.get('update-to') or []):
            meta['retracted'] = True
        for lnk in cr.get('link') or []:
            meta['fulltext_urls'].append({'url': lnk.get('URL'), 'style': 'pdf' if 'pdf' in (lnk.get('content-type') or '') else '',
                                          'avail': 'O', 'site': 'crossref'})
        meta['cr_type'] = cr.get('type')
    else:
        notes.append('Crossref 未返回记录')
    query = ''
    if meta['doi']:
        query = 'DOI:"%s"' % meta['doi']
    elif meta['pmid']:
        query = 'EXT_ID:%s AND SRC:MED' % meta['pmid']
    elif meta['pmcid']:
        query = 'PMCID:%s' % meta['pmcid']
    recs = [epmc_record(r) for r in epmc_search(query, n=5)] if query else []
    if not recs:
        notes.append('Europe PMC 未返回记录')
    rec = next((r for r in recs if r['source'] == 'MED'), recs[0] if recs else None)
    if rec:
        for k in ('title', 'authors', 'venue', 'year'):
            meta[k] = meta[k] or rec[k]
        meta['pmid'], meta['pmcid'] = meta['pmid'] or rec['pmid'], meta['pmcid'] or rec['pmcid']
        meta['is_oa'] = meta['is_oa'] or rec['is_oa']
        meta['fulltext_urls'] += [u for u in rec['fulltext_urls'] if u['url']]
        if 'Retracted Publication' in rec['pub_types']:
            meta['retracted'] = True
        if rec['doi'] and rec['doi'] != meta['doi']:
            meta['published_doi'] = meta['published_doi'] or rec['doi']
    ax = arxiv_lookup(meta['arxiv_id']) if meta['arxiv_id'] and not meta['title'] else {}
    if ax:
        meta['title'], meta['authors'], meta['year'] = ax['title'], ax['authors'], ax['year']
        if ax.get('arxiv_doi'):
            meta['doi'] = meta['doi'] or ax['arxiv_doi'].lower()
    if not meta['title']:
        meta['title'] = meta.pop('title_guess') or ''
    blob = json.dumps(cr, ensure_ascii=False).lower()
    is_preprint_doi = bool(meta['doi']) and meta['doi'].startswith(('10.1101/', '10.64898/'))
    if meta.get('cr_type') == 'posted-content' or (rec and rec['source'] == 'PPR') or is_preprint_doi:
        meta['type'] = 'preprint'
        if not meta['preprint_server']:
            has_b, has_m = 'biorxiv' in blob, 'medrxiv' in blob
            meta['preprint_server'] = None if has_b == has_m else ('biorxiv' if has_b else 'medrxiv')
    elif meta['arxiv_id'] and not meta['doi']:
        meta['type'] = 'arxiv'
    else:
        meta['type'] = 'article'
    if meta['published_doi'] or meta['preprint_doi']:
        notes.append('该论文的预印本与正式版是两条记录')
    s2 = s2_lookup(meta['doi'])
    meta['oa_pdf'] = s2.get('oa_pdf')
    meta['tldr'], meta['cited'] = s2.get('tldr'), s2.get('cited')
    # OpenAlex lists every open-access copy of the paper with its pdf_url: the publisher's OA PDF, or a
    # preprint version. These are what make 主图拆解 possible when the text itself came from XML.
    if meta['doi'] and meta['type'] in ('preprint', 'article'):
        oa = openalex_versions(meta['doi'])
        for v in oa['versions']:
            if v['version'] == 'publishedVersion' and v['doi'] and v['doi'] != meta['doi']:
                meta['published_doi'] = meta['published_doi'] or v['doi']
                meta['published_venue'] = v['venue']
            if v['version'] == 'submittedVersion' and v['doi'] and v['doi'] != meta['doi']:
                meta['preprint_doi'] = meta['preprint_doi'] or v['doi']
            if v.get('oa_pdf'):
                meta['fulltext_urls'].append({'url': v['oa_pdf'], 'style': 'pdf', 'avail': 'O', 'site': 'openalex',
                                              'venue': v['venue'], 'version': v['version']})
        meta['cited'] = meta['cited'] if meta['cited'] is not None else oa['cited']
    if meta['published_doi']:
        notes.append('已有正式版：%s（%s）' % (meta['published_doi'], meta.get('published_venue') or ''))
    return meta


def main():
    ap = argparse.ArgumentParser(description='认论文：题目 / DOI / 链接 / PDF → meta.json')
    ap.add_argument('--doi')
    ap.add_argument('--url')
    ap.add_argument('--title')
    ap.add_argument('--pdf')
    ap.add_argument('--out', help='meta.json 的保存目录')
    ap.add_argument('--pick', type=int, help='只给标题时，选定候选的序号')
    a = ap.parse_args()
    info, local_pdf, notes = {}, None, []
    if a.pdf:
        if not os.path.isfile(a.pdf):
            common.out({'ok': False, 'error': 'PDF 不存在', 'pdf': a.pdf})
            return 2
        local_pdf = os.path.abspath(a.pdf)
        text = pdf_text(local_pdf)
        if not text.strip():
            notes.append('PDF 前 3 页取不出文字（可能是扫描版）')
        m = common.ARXIV_RE.search(text[:6000])
        if m and not (info.get('server')):
            info['arxiv'] = m.group(1)
        dois = common.DOI_RE.findall(text[:6000])
        if dois:
            info['doi'] = dois[0]
        lines = [ln.strip() for ln in text.splitlines() if len(re.findall(r'[A-Za-z]', ln)) >= 15]
        info['title_guess'] = lines[0] if lines else ''
    for k, v in parse_url(a.url or '').items():
        if v and not info.get(k):
            info[k] = v
    if a.doi:
        info['doi'] = a.doi
    if not any(info.get(k) for k in ('doi', 'arxiv', 'pmid', 'pmcid')):
        title = a.title or info.get('title_guess')
        if not title:
            common.out({'ok': False, 'error': '需要 DOI、链接、PDF 或标题'})
            return 2
        cands = search_title(title)
        exact = [i for i, c in enumerate(cands, 1) if c.get('title') and common.norm_text(c['title']) == common.norm_text(title)]
        if not a.pick and exact:
            # The user typed a title that matches one record exactly: take it without asking. When the
            # preprint and the journal version share the title, read the journal version.
            is_ppr = lambda c: c.get('source') == 'PPR' or 'posted-content' in (c.get('pub_types') or [])
            a.pick = next((i for i in exact if not is_ppr(cands[i - 1])), exact[0])
            print('[resolve] 标题与第 %d 个候选完全一致，直接选定。' % a.pick)
            for i in exact:
                if i != a.pick:
                    notes.append('同一标题还有另一条记录（%s，doi=%s）' % ('预印本' if is_ppr(cands[i - 1]) else '正式版', cands[i - 1].get('doi')))
        elif not a.pick:
            print('[resolve] 没有唯一标识，按标题找到 %d 个候选（没有标题完全一致的）：' % len(cands))
            for i, c in enumerate(cands, 1):
                print('  %d. %s ｜ %s ｜ %s %s ｜ doi=%s' % (i, c['title'][:70], (c.get('authors') or '')[:40], c.get('venue') or '', c.get('year') or '', c.get('doi')))
            common.out({'ok': True, 'need_pick': True, 'candidates': cands})
            return 0
        c = cands[a.pick - 1]
        info = {k: c.get(k) for k in ('doi', 'pmid', 'pmcid')}
        info['title'] = c['title']
    meta = build(info, local_pdf, notes)
    if not meta['title']:
        common.out({'ok': False, 'error': '查不到这篇论文的元数据', 'notes': notes})
        return 3
    meta['notes'] = notes
    if a.out:
        os.makedirs(a.out, exist_ok=True)
        with open(os.path.join(a.out, 'meta.json'), 'w', encoding='utf-8') as f:
            json.dump(meta, f, ensure_ascii=False, indent=2)
    print('[resolve] %s' % meta['title'][:90])
    print('[resolve] %s ｜ %s ｜ %s ｜ 类型 %s%s' % ((meta['authors'] or '')[:60], meta['venue'] or '-', meta['year'] or '-',
                                                 meta['type'], ('（' + meta['preprint_server'] + '）') if meta['preprint_server'] else ''))
    for n in notes:
        print('[resolve] 提示：%s' % n)
    common.out({'ok': True, **{k: meta[k] for k in ('title', 'doi', 'pmid', 'pmcid', 'arxiv_id', 'type', 'preprint_server',
                                                     'published_doi', 'retracted', 'is_oa', 'pdf', 'year')},
                'meta_json': os.path.join(a.out, 'meta.json') if a.out else None, 'notes': notes})
    return 0


if __name__ == '__main__':
    sys.exit(main())
