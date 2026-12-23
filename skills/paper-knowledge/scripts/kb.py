"""在课题的文献知识库里查。知识库就是课题文件夹本身：

    papers/NNN_*/精读.md   读过全文的精读（内容可信）
    线索池.jsonl           只在日报里见过的线索（摘要级，可信度低）
    主题笔记/*.md          跨论文的综合笔记（建了之后一并检索）

    kb.py overview [--project 课题]              已读几篇、每篇一行、标签、线索池概况
    kb.py search 词语 [词语…] [--project 课题]    全文检索（中文按连续字符匹配，所以多给几个同义词）
    kb.py show   --project 课题 --id 001 [--section 名]   读某一篇的某几节
    kb.py related --project 课题 --title 新论文标题 [--text 全文文件] [--tags a,b]  读新论文前，找已读的相关文献

标准库 + PyYAML。输出：给人看的几行，最后一行 JSON。
"""
import argparse
import collections
import glob
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / '_shared'))
import lit  # noqa: E402
common = lit.common

DEFAULT_SECTIONS = ['一句话总结', '研究流程', '创新点', '不足', '对本课题的启示']
# 新旧论文匹配时不算数的词：到处都是，区分不了文章
STOP = set('''a an the and or of to in on for with from by as at is are was were be been being this that these those it its
their our we they not no than then which who whose what when where how why all any both each few more most other some such
only own same so too very can could may might must shall should will would has have had do does did also between within
during after before into over under about across against among while however thus therefore respectively via per
we here there observed observe found find identified identify suggest suggests suggested known novel new role roles effect
effects high low increased decreased significantly significant associated association compared compare human humans
patient patients group groups control controls level levels expression analysis analyzed using used use based method methods
approach approaches result results study studies data set target targeting targets aged young old years age
aging ageing senescence senescent immune immunity immunological immunology aging-related age-related cells cell cellular
mice mouse rat rats species cohort cohorts samples sample patients healthy donors donor'''.split())
# 太常见的英文词：基因名、细胞名、技术名才算数，这些到处都是，区分不了文章
STOP.update('''mrna cdna dna rna snrna lncrna trna scrna gene genes genome genomic genomics transcript transcripts transcriptome transcriptomic
proteome proteomic protein proteins peptide peptides tissue tissues organ organs blood serum plasma subject subjects participant
participants volunteer volunteers individual individuals children child adult adults elderly female females male males women men sex
year years month months week weeks day days young older early late high low large small total mean average median range model
models system systems role roles function functions mechanism mechanisms pathway pathways signal signaling signals network networks
score scores index indices value values change changes increase increased increases reduce reduced decrease decreases affect affects
induce induced induces promote promotes promoted inhibit inhibits inhibited regulate regulates regulated regulation regulator response
responses stress inflammation inflammatory disease diseases disorder cancer tumor tumors tumour clinical health risk time times rate
rates number numbers two three four five significantly different differential similar specific specifically potential possible
important key major multiple several various single well transcriptomics analyses analyzed characterize characterized reveal revealed
demonstrate demonstrated show shown shows suggest suggested identify identified associated association compare compared comparison
derived obtained observed measure measured assess assessed determine determined evaluate evaluated predict predicted signature signatures
cluster clusters clustering atlas profiling profile profiles sequencing expression levels brain liver kidney heart lung skin muscle
'''.split())
TOKEN = re.compile(r'[A-Za-z][A-Za-z0-9][A-Za-z0-9\-]+')
# 新论文是英文、精读是中文：这些英文词在精读里通常写成右边的中文，匹配时一并算上。
# 新论文是英文、精读是中文：这些英文词在精读里通常写成右边的中文，匹配时一并算上。
# 词表在 references/lexicon.json（英文词 → 中文说法列表），可以按自己的领域增删。
REF = Path(__file__).resolve().parent.parent / 'references'
LEXICON = lit.read_json(REF / 'lexicon.json') or {}


def variants(term):
    """一个英文关键词在精读里可能出现的形式：它自己（整词匹配）和词典里的中文说法（连续字符匹配）。"""
    out = [(term, False)] + [(zh, True) for zh in LEXICON.get(term, [])]
    return out


def count_in(text, term, cjk):
    if cjk:
        return text.count(term)
    return len(re.findall(r'(?<![a-z0-9])%s(?![a-z0-9])' % re.escape(term), text))




def fmt_id(v):
    s = str(v if v is not None else '')
    return s.zfill(3) if s.isdigit() else s


def norm(s):
    """去空白、统一标点、转小写。检索两边都做同样的处理，格式差异就不会漏掉。"""
    return ''.join(ch.translate(common.PUNCT).lower() for ch in str(s or '') if not ch.isspace())


class Pos:
    """规范化文本，以及每个规范化字符在原文里的位置（取上下文片段用）。"""

    def __init__(self, raw):
        chars, pos = [], []
        for i, ch in enumerate(raw or ''):
            if ch.isspace():
                continue
            for c in ch.translate(common.PUNCT).lower():
                chars.append(c)
                pos.append(i)
        self.raw = raw or ''
        self.text = ''.join(chars)
        self.pos = pos

    def snippet(self, start, end, ctx=70):
        if not self.pos:
            return ''
        a = self.pos[max(0, start - 1)] if start > 0 else 0
        b = self.pos[min(end, len(self.pos)) - 1]
        return lit.clip(self.raw[max(0, a - ctx):b + ctx], 2 * ctx + 40)


def tags_of(meta):
    t = meta.get('tags') or []
    return [str(x) for x in t] if isinstance(t, list) else ([str(t)] if t else [])


def note_docs(project):
    docs = []
    for d in sorted(glob.glob(os.path.join(project, 'papers', '*'))):
        if not re.match(r'\d{3}_', os.path.basename(d)) or not os.path.isfile(os.path.join(d, '精读.md')):
            continue
        meta, body = common.read_frontmatter(os.path.join(d, '精读.md'))
        docs.append({'kind': 'note', 'id': fmt_id(meta.get('id')), 'title': meta.get('title') or '', 'path': os.path.join(d, '精读.md'),
                     'dir': d, 'tags': tags_of(meta), 'meta': meta,
                     'sections': [{'heading': h, 'text': t} for h, t in common.split_sections(body)]})
    return docs


def fields_of(doc):
    """把一篇文献拆成 (字段名, 权重, 原文)：题名和标签最重，其次一句话总结，正文每节 1。"""
    if doc['kind'] == 'note':
        m = doc['meta']
        fs = [('题名', 6, doc['title']), ('标签', 6, ' '.join(doc['tags'])), ('一句话总结', 4, m.get('oneliner') or ''),
              ('创新点', 3, m.get('novelty') or ''), ('对本课题的启示', 3, m.get('insight') or '')]
        return fs + [(s['heading'] or '正文', 1, s['text']) for s in doc['sections']]
    if doc['kind'] == 'lead':
        return [('题名', 6, doc['title']), ('日报介绍', 3, doc.get('digest') or ''), ('摘要', 1, doc.get('abstract') or '')]
    return [('题名', 6, doc['title'])] + [(s['heading'] or '正文', 1, s['text']) for s in doc['sections']]


def lead_docs(project, statuses=('待读', '未判定', '已精读')):
    return [{'kind': 'lead', 'id': e.get('id'), 'title': e.get('title') or '', 'status': e.get('status'), 'entry': e}
            for e in lit.read_jsonl(os.path.join(project, '线索池.jsonl')) if e.get('status') in statuses]


def theme_docs(project):
    docs = []
    for path in sorted(glob.glob(os.path.join(project, '主题笔记', '*.md'))):
        _, body = common.read_frontmatter(path)
        docs.append({'kind': 'theme', 'id': os.path.basename(path), 'title': os.path.basename(path)[:-3], 'path': path,
                     'tags': [], 'sections': [{'heading': h, 'text': t} for h, t in common.split_sections(body)]})
    return docs


def label(doc):
    return {'note': '已精读', 'lead': '线索池·%s' % doc.get('status'), 'theme': '主题笔记'}[doc['kind']]


def run_search(docs, terms, ctx=70):
    variants = []
    for t in terms:
        n = norm(t)
        if len(n) < 2:
            continue
        vs = [n]
        if re.match(r'^[a-z][a-z\-]+s$', n) and len(n) > 4:
            vs.append(n[:-1])
        variants.append((t, vs))
    hits = []
    for d in docs:
        score, where, snippets = 0.0, [], []
        for name, w, raw in fields_of(d):
            if not raw.strip():
                continue
            p = Pos(raw)
            for t, vs in variants:
                best = None
                for v in vs:
                    c = p.text.count(v)
                    if c and (best is None or c > best[0]):
                        best = (c, v)
                if best:
                    c, v = best
                    gain = w * (1 + 0.5 * min(c - 1, 2))
                    score += gain
                    where.append((t, name, c))
                    snippets.append((gain, name, p.snippet(p.text.find(v), p.text.find(v) + len(v), ctx)))
        if score > 0:
            hits.append({'id': d['id'], 'kind': d['kind'], 'label': label(d), 'title': d['title'], 'tags': d.get('tags') or [],
                         'score': round(score, 1), 'path': d.get('path'), 'status': d.get('status'),
                         'where': ['%s→%s×%d' % (t, n or '正文', c) for t, n, c in where],
                         'snippets': [s for _, _, s in sorted(snippets, reverse=True)[:3]]})
    hits.sort(key=lambda h: -h['score'])
    return hits


def pick_note(docs, ident):
    ident = (ident or '').strip()
    for d in docs:
        if d['id'] == fmt_id(ident) or d['id'] == ident or norm(ident) and norm(ident) in norm(d['title']) \
                or ident.lower().replace('https://doi.org/', '') in str((d.get('meta') or {}).get('doi') or '').lower():
            return d
    return None


def cmd_overview(a):
    cfg = common.load_config(a.config)
    projs = [lit.find_project(a.project, cfg)] if a.project else lit.projects(cfg)
    res = []
    for p in projs:
        if not p or not os.path.isdir(p['path']):
            res.append({'error': '课题文件夹不存在', 'project': a.project})
            continue
        docs = note_docs(p['path'])
        leads = lit.read_jsonl(os.path.join(p['path'], '线索池.jsonl'))
        by = collections.Counter(e.get('status') for e in leads)
        tagc = collections.Counter(t for d in docs for t in d['tags'])
        _, brief = common.read_frontmatter(os.path.join(p['path'], '课题.md'))
        item = {'name': p['name'], 'path': p['path'], 'notes': len(docs), 'leads': dict(by), 'themes': len(theme_docs(p['path'])),
                'tags': [t for t, _ in tagc.most_common()]}
        print('# 课题：%s（已精读 %d 篇；线索池：待读 %s、未判定 %s、已精读 %s、不相关 %s；主题笔记 %d 份）' % (
            p['name'], len(docs), by.get('待读', 0), by.get('未判定', 0), by.get('已精读', 0), by.get('不相关', 0), item['themes']))
        if not brief.strip():
            print('  （课题描述还是空的）')
        for d in docs:
            m = d['meta']
            print('  #%s %s｜%s｜%s｜%s' % (d['id'], d['title'], m.get('venue') or '', m.get('type') or '', '、'.join(d['tags']) or '（没有标签）'))
            print('      一句话：%s' % lit.clip(m.get('oneliner'), 120))
        if item['tags']:
            print('  已用过的标签：%s' % '、'.join(item['tags']))
        res.append(item)
    common.out({'ok': True, 'projects': res})
    return 0


def cmd_search(a):
    docs = []
    for p in ([a.project] if a.project else [x['path'] for x in lit.projects()]):
        if not p or not os.path.isdir(p):
            continue
        docs += note_docs(p) + theme_docs(p)
        if not a.no_leads:
            docs += lead_docs(p)
    hits = run_search(docs, a.terms, a.context)[:a.max]
    print('# “%s” 命中 %d 篇%s' % (' '.join(a.terms), len(hits), '' if len(hits) <= a.max else '（只列前 %d）' % a.max))
    for h in hits:
        print('- [%s] %s%s %s' % (h['label'], '#%s ' % h['id'] if h['kind'] == 'note' else '', h['title'][:90], '（%s 分）' % h['score']))
        print('    命中：%s' % '，'.join(h['where'][:8]))
        for s in h['snippets'][:a.snippets]:
            print('    · %s' % s)
        if h['path']:
            print('    文件：%s' % h['path'])
    common.out({'ok': True, 'hits': hits})
    return 0


def cmd_show(a):
    cfg = common.load_config(a.config)
    p = lit.find_project(a.project, cfg)
    doc = pick_note(note_docs(p['path']), a.id) if p else None
    if not doc:
        print('没有找到这篇精读：%s' % a.id)
        common.out({'ok': False, 'error': 'not_found', 'id': a.id})
        return 3
    m = doc['meta']
    print('# #%s %s' % (doc['id'], doc['title']))
    print('期刊：%s｜类型：%s｜精读日期：%s｜标签：%s' % (m.get('venue') or '', m.get('type') or '', m.get('date') or '', '、'.join(doc['tags'])))
    print('一句话总结：%s' % m.get('oneliner'))
    print('文件：%s' % doc['path'])
    want = a.section or DEFAULT_SECTIONS
    got = []
    for w in want:
        for s in doc['sections']:
            if w and norm(w) in norm(s['heading']) and s['text'].strip():
                print('\n## %s\n%s' % (s['heading'], s['text']))
                got.append(s['heading'])
    if not got:
        secs = [s['heading'] for s in doc['sections'] if s['heading']]
        print('没有匹配到小节。这一篇的小节有：%s' % '；'.join(secs))
    common.out({'ok': True, 'id': doc['id'], 'path': doc['path'], 'sections': got})
    return 0 if got else 3


def keywords(title, text):
    """新论文的英文关键词：题名里的词最重，正文里反复出现的词次之。"""
    kw = collections.Counter()
    for t in set(TOKEN.findall(title or '')):
        tl = t.lower()
        if len(tl) >= 3 and tl not in STOP and not tl.isdigit():
            kw[tl] += 6
            for part in re.split(r'-', tl):
                if len(part) >= 4 and part not in STOP:
                    kw[part] += 3
    for t in TOKEN.findall((text or '')[:20000]):
        tl = t.lower()
        if len(tl) >= 4 and tl not in STOP and not tl.isdigit():
            kw[tl] += 1
    return {t: min(c, 10) / 2 for t, c in kw.most_common(70)}


def related_notes(project, title, text='', tags=(), top=5):
    """已精读的文献里，哪些和新论文（题名 + 全文前 2 万字符 + 标签）最相关。paper-deepread 和领域周报共用。"""
    kw = keywords(title, text)
    new_tags = [str(t).strip() for t in tags if str(t).strip()]
    docs, res = note_docs(project), []
    for d in docs:
        head = norm(d['title'] + ' ' + ' '.join(d['tags']))
        secs = [(s['heading'], norm(s['text'])) for s in d['sections'] if s['heading']]
        score, matched, sec_hits = 0.0, [], collections.Counter()
        for t, w in kw.items():
            c = sum(count_in(head, v, zh) for v, zh in variants(t))
            counts = [(h, sum(count_in(tx, v, zh) for v, zh in variants(t))) for h, tx in secs]
            n = c + sum(x for _, x in counts)
            if not n:
                continue
            gain = w * min(n, 5) * (2 if c else 1)
            score += gain
            matched.append((round(gain, 1), t, n))
            for h, x in counts:
                sec_hits[h] += x * w
        for t in new_tags:
            if t in d['tags']:
                score += 8
                matched.append((8, t, 1))
        if score > 0:
            res.append({'id': d['id'], 'title': d['title'], 'oneliner': d['meta'].get('oneliner') or '', 'tags': d['tags'],
                        'score': round(score, 1), 'matched': ['%s×%d' % (t, c) for _, t, c in sorted(matched, reverse=True)[:8]],
                        'sections': [h for h, _ in sec_hits.most_common(3)]})
    res.sort(key=lambda r: -r['score'])
    return res[:top], len(docs)


def cmd_related(a):
    cfg = common.load_config(a.config)
    p = lit.find_project(a.project, cfg)
    if not p:
        common.out({'ok': False, 'error': '课题文件夹不存在', 'project': a.project})
        return 2
    text = ''
    if a.text and os.path.isfile(a.text):
        with open(a.text, encoding='utf-8', errors='replace') as f:
            text = f.read()
    res, total = related_notes(p['path'], a.title, text, re.split(r'[,，;；]', a.tags or ''), a.top)
    print('# 与“%s”相关的已精读文献：%d 篇（共 %d 篇已精读）' % (lit.clip(a.title, 60), len(res), total))
    for r in res:
        print('- #%s %s（%s 分）' % (r['id'], r['title'][:90], r['score']))
        print('    一句话：%s' % r['oneliner'])
        print('    共同点：%s｜先读这几节：%s' % ('，'.join(r['matched']), '；'.join(r['sections'])))
    common.out({'ok': True, 'project': p['path'], 'related': res, 'notes': total})
    return 0


def main():
    def shared_of(default):      # 主解析器和子解析器各要一份：共用同一个参数对象的话，子解析器的默认值会盖掉子命令前面给的值
        p = argparse.ArgumentParser(add_help=False)
        p.add_argument('--config', default=default, help='配置文件（默认是仓库根目录的 config.yaml）；写在子命令前后都行')
        return p

    shared_main, shared_sub = shared_of(None), shared_of(argparse.SUPPRESS)
    ap = argparse.ArgumentParser(description='在课题的文献知识库里查', parents=[shared_main])
    sub = ap.add_subparsers(dest='cmd', required=True, parser_class=lambda **kw: argparse.ArgumentParser(**dict(kw, parents=[shared_sub])))
    p = sub.add_parser('overview', help='已读几篇、每篇一行、标签、线索池概况')
    p.add_argument('--project')
    p.set_defaults(fn=cmd_overview)
    p = sub.add_parser('search', help='全文检索；多个词之间是“或”，命中的词越多分越高')
    p.add_argument('terms', nargs='+')
    p.add_argument('--project')
    p.add_argument('--no-leads', action='store_true', help='不查线索池')
    p.add_argument('--max', type=int, default=12)
    p.add_argument('--snippets', type=int, default=2)
    p.add_argument('--context', type=int, default=70)
    p.set_defaults(fn=cmd_search)
    p = sub.add_parser('show', help='读某一篇精读的某几节')
    p.add_argument('--project', required=True)
    p.add_argument('--id', required=True, help='编号，如 001；也可以是题目的一部分')
    p.add_argument('--section', action='append', help='小节名的一部分，可重复；不写则读 一句话总结/研究流程/创新点/不足/对本课题的启示')
    p.set_defaults(fn=cmd_show)
    p = sub.add_parser('related', help='读新论文前，找已精读的相关文献')
    p.add_argument('--project', required=True)
    p.add_argument('--title', required=True)
    p.add_argument('--text', help='新论文的全文文本文件（全文.txt）')
    p.add_argument('--tags', help='新论文的标签，逗号分隔')
    p.add_argument('--top', type=int, default=5)
    p.set_defaults(fn=cmd_related)
    a = ap.parse_args()
    return a.fn(a)


if __name__ == '__main__':
    sys.exit(main())
