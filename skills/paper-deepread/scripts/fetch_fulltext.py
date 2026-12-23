"""取全文：按阶梯逐个尝试，成功一种就停。

用法：
  fetch_fulltext.py --meta meta.json --out <论文文件夹> [--max-chars 150000]

写入 --out：
  原文.pdf      拿到 PDF 时保存（本地 PDF 会被复制进来）
  全文.txt      供精读的正文（不含参考文献表，保留正文里的引用标记）
  参考文献.txt   参考文献表（判断“最近先例”时再看）

阶梯：本地 PDF → Europe PMC 全文 XML → 预印本 PDF → 预印本 HTML → arXiv PDF → 其他 OA 链接。
每个来源失败都只记录、不中断。全部失败时退出码 3 —— 这时应返回“请提供全文”，不要拿摘要冒充精读。
bioRxiv 对连续请求会限流（实测 429），所以每篇论文对它最多发一次请求，失败就换来源。

正文取自 XML 或网页时，手里没有 PDF，而主图拆解必须有 PDF。所以这时再按开放获取地址取一份 PDF，
只供看图（出版社的开放获取 PDF，或预印本版本）；来路记在 meta.json 的 figure_pdf 里，preprint 为
true 表示它是预印本版本，主图可能与正式版有出入。取不到 PDF 不影响正文：精读照常写，只是第 4 节
写明“暂无 PDF 文件，无法详细拆解”。2026-12-22 实测：预印本和 Nature 系、Frontiers、PLoS 的开放获取
论文多数能取到；Cell Press、Science 系的 PDF 对脚本返回 403。
"""
import argparse
import os
import re
import shutil
import sys
import time
from html.parser import HTMLParser

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import common  # noqa: E402

EPMC = 'https://www.ebi.ac.uk/europepmc/webservices/rest/'
REF_HEADS = re.compile(r'^(references?( and notes)?|literature cited|bibliography)\s*$', re.I)


# ---------- 文本整理 ----------
METHODS_HEADS = re.compile(r'^(STAR\s*[*★·]?\s*Methods?|Methods?|Materials and methods|Experimental procedures)\s*$', re.I)


def cut_references(lines):
    """Split body from the reference list. A PDF keeps everything, so look for a bare
    'References' heading in the latter part of the document; anything after it is the list.
    Exception: Cell Press and similar journals print the methods after the references, so when a
    methods heading shows up inside that tail, everything from it onward goes back to the body."""
    start = None
    for i in range(int(len(lines) * 0.3), len(lines)):
        s = lines[i].strip()
        if s and len(s) < 40 and REF_HEADS.match(s):
            start = i
            break
    if start is None:
        return lines, []
    tail = lines[start + 1:]
    for j, ln in enumerate(tail):
        s = ln.strip()
        if s and len(s) < 40 and METHODS_HEADS.match(s):
            if j <= 20:          # a "References" heading followed at once by methods was not a reference list
                return lines, []
            return lines[:start] + ['', '## ' + s] + tail[j + 1:], [x for x in tail[:j] if x.strip()]
    return lines[:start], [ln for ln in tail if ln.strip()]


def tidy(lines):
    out = []
    for ln in lines:
        s = ln.rstrip()
        if not s or re.fullmatch(r'(\d+|[IVXLC]+|[A-Z]?\d{1,3} of \d+|\s*·\s*)', s.strip()):
            if out and out[-1] != '':
                out.append('')
            continue
        if out and out[-1] == '' and s.strip() == '':
            continue
        out.append(s)
    text = '\n'.join(out)
    return re.sub(r'\n{3,}', '\n\n', text).strip()


def pdf_to_text(path):
    rc, so, se = common.run(['pdftotext', '-enc', 'UTF-8', path, '-'], timeout=240)
    return so.decode('utf-8', 'replace') if rc == 0 else ''


# ---------- JATS ----------
def jats_to_text(body):
    import io
    import xml.etree.ElementTree as ET
    raw = body.decode('utf-8', 'replace')
    raw = re.sub(r'<\?xml[^>]*\?>', '', raw)
    # Namespace declarations must stay (xlink:href and friends would be unbound without them),
    # so instead the namespace is stripped from each element name while parsing.
    root = None
    try:
        for event, el in ET.iterparse(io.BytesIO(raw.encode('utf-8')), events=('start', 'end')):
            if event == 'start':
                if isinstance(el.tag, str) and el.tag.startswith('{'):
                    el.tag = el.tag.split('}', 1)[1]
                if root is None:
                    root = el
            elif isinstance(el.tag, str) and el.tag.startswith('{'):
                el.tag = el.tag.split('}', 1)[1]
    except ET.ParseError:
        return None
    if root is None:
        return None

    def t(el):
        return re.sub(r'\s+', ' ', ''.join(el.itertext())).strip() if el is not None else ''

    lines = []

    def walk(sec):
        ttl = sec.find('title')
        if ttl is not None and t(ttl):
            lines.extend(['', '## ' + t(ttl)])
        for ch in sec:
            if ch.tag == 'sec':
                walk(ch)
            elif ch.tag == 'p':
                if t(ch):
                    lines.append(t(ch))
            elif ch.tag in ('fig', 'table-wrap'):
                lines.append('[%s] %s %s' % ('图' if ch.tag == 'fig' else '表', t(ch.find('label')), t(ch.find('caption'))))
            elif ch.tag == 'boxed-text':
                walk(ch)
            elif ch.tag == 'list':
                for li in ch.iter('list-item'):
                    if t(li):
                        lines.append('- ' + t(li))

    title = root.find('.//article-title')
    lines.append('# ' + (t(title) or ''))
    for ab in root.findall('./front/article-meta/abstract'):
        lines.extend(['', '## 摘要'] + [t(p) for p in ab.iter('p') if t(p)])
    body_el = root.find('./body')
    if body_el is not None:
        for sec in body_el.findall('sec'):
            walk(sec)
        for ch in body_el.findall('fig'):
            lines.append('[图] %s %s' % (t(ch.find('label')), t(ch.find('caption'))))
    refs = []
    for rl in root.findall('.//ref-list'):
        for ref in rl.findall('ref'):
            s = t(ref)
            if s:
                refs.append(s)
    return {'body': tidy(lines), 'refs': refs, 'route': 'epmc_xml'}


# ---------- HTML ----------
class Extractor(HTMLParser):
    SKIP = {'script', 'style', 'noscript', 'svg', 'math', 'button', 'nav', 'footer', 'head'}
    BLOCK = {'p', 'div', 'section', 'li', 'tr', 'blockquote', 'dd', 'dt', 'figcaption', 'caption', 'ul', 'ol', 'table'}
    HEAD = {'h1', 'h2', 'h3', 'h4'}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts, self.blocks, self.skip, self.heading = [], [], 0, None

    def flush(self):
        s = re.sub(r'\s+', ' ', ''.join(self.parts)).strip()
        self.parts = []
        if len(s) >= 12:
            self.blocks.append(('p', s))

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self.skip += 1
            return
        if self.skip:
            return
        if tag in self.HEAD:
            self.flush()
            self.heading = tag
        elif tag == 'br':
            self.parts.append(' ')
        elif tag in self.BLOCK:
            self.flush()

    def handle_endtag(self, tag):
        if tag in self.SKIP:
            self.skip = max(0, self.skip - 1)
            return
        if self.skip:
            return
        if tag in self.HEAD:
            s = re.sub(r'\s+', ' ', ''.join(self.parts)).strip()
            self.parts = []
            if s:
                self.blocks.append(('h', s))
            self.heading = None
        elif tag in self.BLOCK:
            self.flush()

    def handle_data(self, data):
        if not self.skip:
            self.parts.append(data)


def html_to_text(body):
    ex = Extractor()
    try:
        ex.feed(body.decode('utf-8', 'replace'))
    except Exception:  # noqa: BLE001 - malformed HTML must not abort the other routes
        pass
    ex.flush()
    lines = []
    for kind, s in ex.blocks:
        if kind == 'h':
            if re.search(r'^(abstract|introduction|results|methods|discussion|conclusions?|materials and methods)', s, re.I):
                lines.extend(['', '## ' + s[:120]])
            else:
                lines.extend(['', '**' + s[:120] + '**'])
        else:
            lines.append(s)
    return {'body': '\n'.join(lines), 'route': 'html'}


# ---------- 各条取全文的路 ----------
def try_get(url, tries=3, timeout=120):
    status, body, final, ctype = common.http_get(url, timeout=timeout, tries=tries)
    return status, body, final, ctype


def fetch_figure_pdf(meta, tried, pdf_route):
    """A PDF for reading the figures when the text came from XML or HTML: try the open-access PDF
    addresses (meta.json, from Semantic Scholar, Crossref, Europe PMC and OpenAlex), the published
    version first and a preprint copy second. At most four requests, at most one to bioRxiv/medRxiv
    (they rate-limit this machine). Returns {'bytes', 'source', 'url', 'preprint'} or None."""
    urls, seen = [], {t.get('url') for t in tried}
    if meta.get('oa_pdf'):
        urls.append(('s2_oa', meta['oa_pdf']))
    for u in meta.get('fulltext_urls') or []:
        if u.get('url') and u.get('avail') in ('OA', 'O', 'F') and (u.get('style') in ('pdf', '') or '.pdf' in u['url'].lower()):
            if u.get('site') == 'openalex':
                urls.append(('OpenAlex：%s' % (u.get('venue') or '开放获取副本'), u['url']))
            elif 'europepmc.org' not in u['url']:          # Europe PMC 的 PDF 从本机取是 403，不必再试
                urls.append((str(u.get('site') or '链接'), u['url']))
    first, second, rx_seen = [], [], False
    for label, u in urls:
        if not u or u in seen or any(u == x[1] for x in first + second):
            continue
        seen.add(u)
        if re.search(r'(biorxiv|medrxiv)\.org', u, re.I):
            if rx_seen or any(t['route'].endswith(('_pdf', '_html')) for t in tried):
                continue
            rx_seen = True
        (second if re.search(r'(biorxiv|medrxiv|arxiv|researchsquare|ssrn)\.', u, re.I) else first).append((label, u))
    for label, u in (first + second)[:4]:
        b = pdf_route(u, 'figure_pdf:' + label, tries=1)
        tried[-1]['url'] = u
        if b:
            return {'bytes': b, 'source': label, 'url': u,
                    'preprint': bool(re.search(r'(biorxiv|medrxiv|arxiv|researchsquare|ssrn)\.', u, re.I))}
        time.sleep(2)
    return None


def main():
    ap = argparse.ArgumentParser(description='取全文：按阶梯尝试，成功一种就停')
    ap.add_argument('--meta', required=True)
    ap.add_argument('--out', required=True)
    ap.add_argument('--max-chars', type=int, default=150000)
    a = ap.parse_args()
    with open(a.meta, encoding='utf-8') as f:
        import json
        meta = json.load(f)
    os.makedirs(a.out, exist_ok=True)
    pdf_path = os.path.join(a.out, '原文.pdf')
    tried, pdf, text, refs, route = [], None, None, None, None

    def pdf_route(url, label, tries=3):
        s, b, final, ctype = try_get(url, tries=tries)
        ok = s == 200 and b[:5] == b'%PDF-'
        tried.append({'route': label, 'status': s, 'ok': ok})
        return b if ok else None

    def from_pdf(path, label):
        txt = pdf_to_text(path)
        lines = [ln for ln in txt.splitlines()]
        body, ref = cut_references(lines)
        return {'body': tidy(body), 'refs': [ln.strip() for ln in ref if ln.strip()], 'route': label, 'chars_raw': len(txt)}

    # 1 本地 PDF
    if meta.get('pdf') and os.path.isfile(meta['pdf']):
        if not os.path.exists(pdf_path):
            shutil.copy2(meta['pdf'], pdf_path)
        pdf = pdf_path
        res = from_pdf(pdf, 'local_pdf')
        if res['chars_raw'] > 2000:
            text, refs, route = res['body'], res['refs'], res['route']
        else:
            tried.append({'route': 'local_pdf', 'status': 'no_text', 'ok': False})
            pdf = None

    # 2 Europe PMC 全文 XML（有 PMCID 的开放获取论文）
    if text is None and meta.get('pmcid'):
        s, b, *_ = try_get(EPMC + meta['pmcid'] + '/fullTextXML', tries=4)
        res = jats_to_text(b) if s == 200 and b'<article' in b[:3000] else None
        ok = bool(res) and len(res['body']) > 2000
        tried.append({'route': 'epmc_xml', 'status': s if s != 200 else ('ok' if ok else 'parse_failed'), 'ok': ok})
        if ok:
            text, refs, route = res['body'], res['refs'], res['route']

    # 3/4 预印本：先 PDF（一次请求），失败再 HTML
    if text is None and meta.get('type') == 'preprint' and meta.get('doi'):
        servers = [meta.get('preprint_server')] if meta.get('preprint_server') else ['biorxiv', 'medrxiv']
        base = 'https://www.%s.org/content/%s'
        for srv in servers:
            b = pdf_route(base % (srv, meta['doi']) + '.full.pdf', srv + '_pdf', tries=2)
            if b:
                with open(pdf_path, 'wb') as f:
                    f.write(b)
                pdf = pdf_path
                res = from_pdf(pdf, srv + '_pdf')
                text, refs, route = res['body'], res['refs'], res['route']
                break
            time.sleep(2)
            if any(t['route'] == srv + '_pdf' and t['status'] == 404 for t in tried):
                continue  # 这个服务器上没有，换下一个
            s, b, *_ = try_get(base % (srv, meta['doi']) + '.full', tries=2)
            ok = s == 200 and b'<html' in b[:2000].lower()
            tried.append({'route': srv + '_html', 'status': s, 'ok': ok})
            if ok:
                res = html_to_text(b)
                if len(res['body']) > 2000:
                    text, refs, route = res['body'], None, res['route']
                    break

    # 5 arXiv
    if text is None and meta.get('arxiv_id'):
        b = pdf_route('https://arxiv.org/pdf/' + meta['arxiv_id'], 'arxiv_pdf', tries=2)
        if b:
            with open(pdf_path, 'wb') as f:
                f.write(b)
            pdf = pdf_path
            res = from_pdf(pdf, 'arxiv_pdf')
            text, refs, route = res['body'], res['refs'], res['route']

    # 6 其他 OA 链接（Europe PMC / Crossref / OpenAlex / Semantic Scholar 给出的 PDF 地址）
    if text is None:
        urls = []
        if meta.get('oa_pdf'):
            urls.append(('s2_oa', meta['oa_pdf']))
        for u in meta.get('fulltext_urls') or []:
            if u.get('url') and (u.get('avail') in ('OA', 'O', 'F')) and (u.get('style') in ('pdf', '') or '.pdf' in u['url'].lower()):
                urls.append(('epmc:' + str(u.get('site')), u['url']))
        # 预印本服务器已经试过就不再碰（再请求只会换来 429）
        rx_server = any(t['route'].endswith('_pdf') or t['route'].endswith('_html') for t in tried)
        for label, u in urls:
            if rx_server and re.search(r'(biorxiv|medrxiv)\.org', u or ''):
                continue
            b = pdf_route(u, label, tries=2)
            tried[-1]['url'] = u
            tried[-1]['url'] = u
            if b:
                with open(pdf_path, 'wb') as f:
                    f.write(b)
                pdf = pdf_path
                res = from_pdf(pdf, label)
                text, refs, route = res['body'], res['refs'], res['route']
                break
            time.sleep(2)

    # 正文取自 XML 或网页时手里没有 PDF，而主图拆解必须有 PDF（图在 PDF 里才看得清）。
    # 所以再按开放获取地址取一份 PDF，只供看图；取不到不影响正文。
    figure_pdf = None
    if pdf is None:
        figure_pdf = fetch_figure_pdf(meta, tried, pdf_route)
        if figure_pdf:
            with open(pdf_path, 'wb') as f:
                f.write(figure_pdf.pop('bytes'))
            pdf = pdf_path
            meta['figure_pdf'] = figure_pdf
            with open(a.meta, 'w', encoding='utf-8') as f:
                json.dump(meta, f, ensure_ascii=False, indent=2)

    if text is None:
        print('[fulltext] 没有取到全文。尝试过的来源：')
        for t in tried:
            print('  - %s → %s' % (t['route'], t['status']))
        common.out({'ok': False, 'error': 'no_fulltext', 'tried': tried})
        return 3

    truncated = False
    if len(text) > a.max_chars:
        cut = text.rfind('\n\n', 0, a.max_chars)
        text, truncated = text[:cut if cut > a.max_chars * 0.8 else a.max_chars], True
    with open(os.path.join(a.out, '全文.txt'), 'w', encoding='utf-8') as f:
        f.write(text + '\n')
    if refs:
        with open(os.path.join(a.out, '参考文献.txt'), 'w', encoding='utf-8') as f:
            f.write('\n'.join(refs) + '\n')
    heads = [ln[3:].strip() for ln in text.splitlines() if ln.startswith('## ')][:40]
    print('[fulltext] 取到全文：%s（%d 字，%s）%s' % (route, len(text), '有 PDF' if pdf else '无 PDF', '，已截断' if truncated else ''))
    if figure_pdf:
        print('[fulltext] 正文来自 %s；另取到 PDF 供看图：%s%s' % (
            route, figure_pdf['source'], '（这是预印本版本，主图可能与正式版有出入）' if figure_pdf['preprint'] else ''))
    elif not pdf:
        print('[fulltext] 没有 PDF：主图拆解做不了，精读第 4 节写“暂无 PDF 文件，无法详细拆解”，其余各节照常。')
    print('[fulltext] 小节：%s' % ' ｜ '.join(h[:24] for h in heads[:12]))
    common.out({'ok': True, 'route': route, 'chars': len(text), 'truncated': truncated, 'pdf': pdf,
                'refs': len(refs or []), 'sections': heads, 'dir': os.path.abspath(a.out), 'tried': tried,
                'figure_pdf': figure_pdf})
    return 0


if __name__ == '__main__':
    sys.exit(main())
