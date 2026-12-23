"""精读周总结的数据脚本：收集这一周各课题的新精读和线索池情况，核对写好的总结，推送。

    weekly.py start                        算出窗口，收集各课题这一周的情况，写 input.json
    weekly.py digest                       收集这一周日报的必读论文（按关键词组），写 digest-recap.json
    weekly.py check --file 推送.md          核对总结里引用的精读、“N 篇”、日报回顾里的论文和数字是否属实
    weekly.py push --file 推送.md [--dry-run] [--secrets-file F]

窗口默认是 7 天，最后一天是昨天（精读是本地文件，没有入库延迟）。
总结由模型来写（见 SKILL.md）：每个课题一份，存在 <课题>/周总结/<窗口最后一天>.md；
几个课题合起来的一条推送文稿存在 <仓库>/data/weekly/weeks/<窗口最后一天>/推送.md，末尾带一节“本周日报回顾”。

日报回顾的数据来自每期日报（本仓库的日报在 <仓库>/data/daily/<日期>/；另装的 academic-digest 的存档在
<仓库>/archive/digest/<日期>/）。没有留存的日期不算，回顾里写明缺了哪几天。

标准库 + PyYAML。输出：给人看的几行，最后一行 JSON。退出码 3 表示有不合规的地方。
"""
import argparse
import collections
import datetime as dt
import glob
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / '_shared'))
import lit  # noqa: E402
common = lit.common
HERE = Path(__file__).resolve().parent


def week_dir(end):
    return str(lit.data_dir('weekly', 'weeks', end))


def window(a, cfg=None):
    t = (cfg or common.load_config(getattr(a, 'config', None))).get('weekly') or {}
    days = int(t.get('window_days') or 7)
    end = getattr(a, 'week', None) or (dt.date.today() - dt.timedelta(days=int(t.get('end_offset_days', 1)))).isoformat()
    return lit.week_window(end, days)


def find_dir(a):
    if getattr(a, 'week_dir', None):
        return a.week_dir
    return week_dir(window(a)[1])


def fmt_id(v):
    s = str(v if v is not None else '')
    return s.zfill(3) if s.isdigit() else s


def note_docs(project):
    docs = []
    for d in sorted(glob.glob(os.path.join(project, 'papers', '*'))):
        if not re.match(r'\d{3}_', os.path.basename(d)) or not os.path.isfile(os.path.join(d, '精读.md')):
            continue
        meta, body = common.read_frontmatter(os.path.join(d, '精读.md'))
        tags = meta.get('tags') or []
        docs.append({'id': fmt_id(meta.get('id')), 'title': meta.get('title') or '', 'zh_title': meta.get('zh_title') or '', 'venue': meta.get('venue') or '',
                     'kind': meta.get('kind') or '', 'date': str(meta.get('date') or ''), 'oneliner': meta.get('oneliner') or '',
                     'novelty': meta.get('novelty') or '', 'insight': meta.get('insight') or '', 'type': meta.get('type') or '',
                     'tags': [str(x) for x in tags] if isinstance(tags, list) else [], 'path': os.path.join(d, '精读.md'), 'dir': d})
    try:
        docs.sort(key=lambda x: int(x['id']))
    except ValueError:
        pass
    return docs


def collect(cfg, start, end):
    out = []
    for p in lit.projects(cfg):
        if not os.path.isdir(p['path']):
            continue
        docs = note_docs(p['path'])
        leads = lit.read_jsonl(os.path.join(p['path'], '线索池.jsonl'))
        by = collections.Counter(e.get('status') for e in leads)
        _, brief = common.read_frontmatter(os.path.join(p['path'], '课题.md'))
        summaries = sorted(os.path.basename(f)[:-3] for f in glob.glob(os.path.join(p['path'], '周总结', '*.md')))
        out.append({
            'name': p['name'], 'path': p['path'],
            'new_notes': [d for d in docs if start <= d['date'] <= end], 'notes': docs,
            'leads_new': [e for e in leads if start <= (e.get('seen') or '') <= end],
            'leads_pending': sum(1 for e in leads if e.get('status') == '未判定'),
            'leads_todo': sum(1 for e in leads if e.get('status') == '待读'),
            'leads_read': sum(1 for e in leads if e.get('status') == '已精读'),
            'brief_empty': not brief.strip(), 'brief_version': common.read_frontmatter(os.path.join(p['path'], '课题.md'))[0].get('version'),
            'summaries': summaries})
    return out


def cmd_start(a):
    cfg = common.load_config(a.config)
    start, end = window(a, cfg)
    d = week_dir(end)
    projs = collect(cfg, start, end)
    lit.write_json(os.path.join(d, 'input.json'), {'start': start, 'end': end, 'projects': projs})
    dry = lit.dry_requested()
    print('精读周总结 %s 至 %s。工作目录：%s。%s' % (start, end, d, '样张模式：只预览不推送。' if dry else '跑完后推送微信。'))
    for x in projs:
        print('- 课题“%s”（%s）：这周新精读 %d 篇（累计 %d 篇）；线索池这周新进 %d 条，未判定 %d 条，待读 %d 条，已精读 %d 条。' % (
            x['name'], x['path'], len(x['new_notes']), len(x['notes']), len(x['leads_new']), x['leads_pending'], x['leads_todo'], x['leads_read']))
        for n in x['new_notes']:
            print('    #%s %s｜%s' % (n['id'], n['date'], n['title'][:80]))
    arch = digest_setup(cfg)[0]
    kept = [x for x in sorted(os.listdir(arch)) if os.path.isfile(os.path.join(arch, x, 'selection.json'))] if arch.is_dir() else []
    kept = [x for x in kept if start <= x <= end]
    print('- 日报回顾：这一周有存档的日报 %d 期%s；运行 digest 子命令取必读论文。' % (
        len(kept), '（%s）' % '、'.join(x[5:] for x in kept) if kept else ''))
    common.out({'ok': True, 'week_dir': d, 'start': start, 'end': end, 'dry_run': dry,
                'projects': [{'name': x['name'], 'path': x['path'], 'new_notes': len(x['new_notes']), 'notes': len(x['notes']),
                              'leads_new': len(x['leads_new']), 'leads_pending': x['leads_pending'], 'leads_todo': x['leads_todo'],
                              'leads_read': x['leads_read'], 'summaries': x['summaries']} for x in projs]})
    return 0


NUM = re.compile(r'(?<![\w.])(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+\.\d+|\d{3,})(?![\w])')


def norm(s):
    return ''.join(ch.translate(common.PUNCT).lower() for ch in str(s or '') if not ch.isspace())


def flatten(s):
    s = re.sub(r'https?://\S+|10\.\d{4,9}/\S+', ' ', s or '')
    s = s.replace('·', '.').replace('‧', '.').replace('−', '-').replace('–', '-')
    return re.sub(r'(?<=\d),(?=\d{3}(?!\d))', '', s)


def digest_setup(cfg):
    """每期日报所在的目录，和日报主题的名称。来源由 leads.source 决定：
    daily（本仓库的日报）读 config.yaml 的 daily.topics；digest（另装的 academic-digest）读它自己的 config.yaml。"""
    sys.path.insert(0, str(HERE.parents[1] / 'paper-knowledge' / 'scripts'))
    import leads  # noqa: E402
    labels = {}
    _lc, _m, _t, source, root = leads.leads_cfg(cfg)
    if source == 'digest':
        repo = os.path.expanduser((cfg.get('leads') or {}).get('digest_repo') or '~/academic-digest')
        try:
            import yaml
            with open(os.path.join(repo, 'config.yaml'), encoding='utf-8') as f:
                for t in (yaml.safe_load(f) or {}).get('topics') or []:
                    if isinstance(t, dict) and t.get('name'):
                        labels[str(t['name'])] = str(t.get('label') or t['name'])
        except (OSError, ValueError):        # PyYAML 的异常都是 ValueError 的子类
            pass
    else:
        for t in (cfg.get('daily') or {}).get('topics') or []:
            if isinstance(t, dict) and t.get('key'):
                labels[str(t['key'])] = str(t.get('label') or t['key'])
    return Path(root), labels


def entry_fields(text):
    """从日报里一篇的介绍中取“摘要、研究流程、亮点”。必读是几行条目，速览是一行。"""
    f = {'summary': '', 'flow': '', 'highlights': []}
    if not text:
        return f
    m = re.search(r'^\s*-\s*摘要[:：]\s*(.+)$', text, re.M) or re.search(r'摘要[:：]\s*(.+?)(?=\n|\s·\s|$)', text, re.S)
    if m:
        f['summary'] = m.group(1).strip()
    m = re.search(r'^\s*-\s*研究流程[:：]\s*(.+)$', text, re.M) or re.search(r'研究流程[:：]\s*(.+?)(?=\n|\s·\s|$)', text, re.S)
    if m:
        f['flow'] = m.group(1).strip()
    lines = text.splitlines()
    for i, ln in enumerate(lines):
        if re.match(r'^\s*-\s*亮点', ln):
            rest = re.split(r'[:：]', ln, 1)
            if len(rest) > 1 and rest[1].strip():
                f['highlights'].append(rest[1].strip())
            for sub in lines[i + 1:]:
                ms = re.match(r'^\s+[-*]\s*(.+)$', sub)
                if ms:
                    f['highlights'].append(ms.group(1).strip())
                elif sub.strip():
                    break
            break
    return f


def item_text(x):
    return ' '.join([x.get('summary', ''), x.get('flow', ''), x.get('abstract', '')] + list(x.get('highlights') or []))


def collect_digest(cfg, start, end):
    sys.path.insert(0, str(HERE.parents[1] / 'paper-knowledge' / 'scripts'))
    import leads  # noqa: E402  （和线索池共用同一种日报正文拆法）
    root, labels = digest_setup(cfg)
    pool_map = {}
    for pj in lit.projects(cfg):
        for e in lit.read_jsonl(os.path.join(pj['path'], '线索池.jsonl')):
            if e.get('id'):
                pool_map.setdefault(e['id'], []).append('%s（%s）' % (e.get('code'), e.get('status')))
    fr_map = {}
    for f in sorted(glob.glob(str(Path(lit.ROOT) / 'data' / 'trends' / 'weeks' / '*' / 'selection.json')))[-6:]:
        w = os.path.basename(os.path.dirname(f))
        for x in ((lit.read_json(f) or {}).get('picks') or []) + ((lit.read_json(f) or {}).get('also') or []):
            if x.get('id'):
                fr_map.setdefault(x['id'], []).append(w)
    present, missing, items = [], [], []
    day, last = dt.date.fromisoformat(start), dt.date.fromisoformat(end)
    while day <= last:
        ds = day.isoformat()
        dp = root / ds
        day += dt.timedelta(days=1)
        if not ((dp / 'selection.json').is_file() and (dp / 'candidates.json').is_file()):
            missing.append(ds)
            continue
        present.append(ds)
        sel = lit.read_json(dp / 'selection.json') or {}
        cands = {c.get('id'): c for c in ((lit.read_json(dp / 'candidates.json') or {}).get('papers') or [])}
        blocks = leads.digest_blocks((dp / 'digest.md').read_text(encoding='utf-8')) if (dp / 'digest.md').is_file() else {}
        for sp in sel.get('papers') or []:
            c = cands.get(sp.get('id')) or {}
            title = c.get('title') or ''
            text = ''
            if title:
                n = leads.norm(title)
                text = next((v for k, v in blocks.items() if k[:50] == n[:50]), '')
            x = {'date': ds, 'id': sp.get('id'), 'group': sp.get('group') or '', 'section': sp.get('section') or '', 'title': title,
                 'url': c.get('url') or ('https://doi.org/' + c['doi'] if c.get('doi') else ''), 'venue': c.get('venue') or '',
                 'kind': 'preprint' if str(c.get('source') or '').lower() in leads.PREPRINT_SOURCES else 'article',
                 'tags': c.get('tags') or [], 'abstract': c.get('abstract') or ''}
            x.update(entry_fields(text))
            x['lead'] = '、'.join(pool_map.get(x['id']) or [])
            x['field_report'] = '、'.join(fr_map.get(x['id']) or [])
            items.append(x)
    groups = []
    for g in sorted({x['group'] for x in items}):
        its = [x for x in items if x['group'] == g]
        label = labels.get(g, g)
        groups.append({'name': g, 'label': label, 'key': re.split(r'\s*[/／]\s*|\s*&\s*', label)[0].strip() or label,
                       'must_read': [x for x in its if x['section'] == 'must_read'],
                       'quick_scan': [x for x in its if x['section'] != 'must_read']})
    must = sum(len(g['must_read']) for g in groups)
    return {'start': start, 'end': end, 'present': present, 'missing': missing, 'issues': len(present), 'must_total': must,
            'quick_total': sum(len(g['quick_scan']) for g in groups), 'groups': groups,
            'counts': sorted({len(g['must_read']) for g in groups} | {len(g['quick_scan']) for g in groups} | {must, len(present)})}


def cmd_digest(a):
    cfg = common.load_config(a.config)
    d = find_dir(a)
    data = lit.read_json(os.path.join(d, 'input.json')) or {}
    start, end = data.get('start'), data.get('end')
    if not start or not end:
        start, end = window(a, cfg)
    r = collect_digest(cfg, start, end)
    lit.write_json(os.path.join(d, 'digest-recap.json'), r)
    print('[digest] %s 至 %s：日报存档留存 %d 期%s%s；必读 %d 篇，速览 %d 篇。' % (
        start, end, r['issues'], ('（%s 至 %s）' % (r['present'][0][5:], r['present'][-1][5:])) if r['present'] else '',
        ('，%s 这 %d 期没有留存' % ('、'.join(x[5:] for x in r['missing']), len(r['missing']))) if r['missing'] else '', r['must_total'], r['quick_total']))
    for g in r['groups']:
        if not g['must_read']:
            continue
        print('\n== %s（必读 %d 篇，另有速览 %d 篇）==' % (g['label'], len(g['must_read']), len(g['quick_scan'])))
        for x in g['must_read']:
            print('- [%s] %s（%s；%s）' % (x['date'][5:], x['title'], x['venue'] or '来源未知', '预印本' if x['kind'] == 'preprint' else '期刊论文'))
            print('  链接：%s' % x['url'])
            if x['flow']:
                print('  研究流程：%s' % x['flow'])
            if x['summary']:
                print('  摘要：%s' % lit.clip(x['summary'], 320))
            for h in x['highlights'][:3]:
                print('  亮点：%s' % lit.clip(h, 140))
            extra = [e for e in (('线索池：' + x['lead']) if x['lead'] else '', ('领域周报：' + x['field_report']) if x['field_report'] else '') if e]
            if extra:
                print('  ' + '；'.join(extra))
        if g['quick_scan']:
            print('  速览（只列题目）：%s' % '；'.join('%s（%s）' % (lit.clip(x['title'], 70), x['date'][5:]) for x in g['quick_scan']))
    other = [g['label'] for g in r['groups'] if not g['must_read']]
    if other:
        print('\n这一周没有必读、只有速览的关键词组：%s（不单列，可在“本周要点”里提一句）。' % '、'.join(other))
    print('\n写法：每个有关键词组一节（### 关键词组名（必读 N 篇，另有速览 M 篇）），必读每篇一行“日期 [题目](链接)：日报里的一句话”，'
          '列表后写一段“**小结**：…”；最后“### 本周要点”2 到 6 条。题目和链接照抄上面的。')
    common.out({'ok': True, 'week_dir': d, 'issues': r['issues'], 'present': r['present'], 'missing': r['missing'],
                'must_total': r['must_total'], 'quick_total': r['quick_total'],
                'groups': [{'label': g['label'], 'must_read': len(g['must_read']), 'quick_scan': len(g['quick_scan'])} for g in r['groups']]})
    return 0


def check_recap(secs, recap, problems):
    """“本周日报回顾”一节：必读论文和链接一篇不漏、篇数属实、每个关键词组有小结、小结和要点里的数字出自日报原文。"""
    if not recap or not recap.get('must_total'):
        return
    sec = next((k for k in secs if '日报回顾' in k), None)
    if sec is None:
        problems.append('缺“## 本周日报回顾”一节（这一周日报的必读有 %d 篇）' % recap['must_total'])
        return
    body = secs[sec]
    allowed = {str(n) for n in recap.get('counts') or []} | {str(y) for y in range(1990, 2100)}
    allowed |= {str(len(g['must_read'])) for g in recap['groups']} | {str(len(g['quick_scan'])) for g in recap['groups']}
    if not re.search(r'必读\s*%d\s*篇' % recap['must_total'], body):
        problems.append('“本周日报回顾”里没有写必读的总篇数（%d 篇）' % recap['must_total'])
    if recap.get('missing') and not re.search(r'没有留存|未留存|缺失|没有存档|没有保存', body):
        problems.append('这一周有 %d 期的日报存档没有留存，“本周日报回顾”开头要写明是哪几天' % len(recap['missing']))
    blocks, cur, buf = collections.OrderedDict(), '', []
    for ln in body.splitlines():
        if ln.startswith('###'):
            blocks[cur] = cur + '\n' + '\n'.join(buf).strip()
            cur, buf = ln.lstrip('#').strip(), []
        else:
            buf.append(ln)
    blocks[cur] = cur + '\n' + '\n'.join(buf).strip()
    src_all = ''
    for g in recap['groups']:
        if not g['must_read']:
            continue
        for x in g['must_read']:
            if norm(x['title'])[:40] not in norm(body):
                problems.append('“本周日报回顾”里漏了 %s 的必读《%s》' % (x['date'][5:], lit.clip(x['title'], 50)))
            elif x.get('url') and x['url'] not in body:
                problems.append('《%s》的链接没有写，或和日报里的不一样：%s' % (lit.clip(x['title'], 40), x['url']))
        blk = next((v for k, v in blocks.items() if g['key'] and g['key'] in k), None)
        if blk is None:
            problems.append('“本周日报回顾”缺“### %s”这一组（它的 %d 篇必读）' % (g['label'], len(g['must_read'])))
            continue
        if ('%d 篇' % len(g['must_read'])) not in blk:
            problems.append('“%s”一组的小标题或正文里要写它的必读篇数（%d 篇）' % (g['label'], len(g['must_read'])))
        summ = re.findall(r'\*\*小结\*\*\s*[:：]?\s*(.+)', blk)
        if not summ:
            problems.append('“%s”一组缺小结：列表后面写一段“**小结**：…”' % g['label'])
        hay = re.sub(r'\s+', '', flatten(' '.join(item_text(x) for x in g['must_read'] + g['quick_scan'])))
        for para in summ:
            for m in NUM.finditer(flatten(para)):
                n = m.group(0).replace(',', '')
                if n not in hay and n not in allowed:
                    problems.append('“%s”小结里的数字 %s 在这一组日报的原文里找不到' % (g['label'], n))
        src_all += flatten(' '.join(item_text(x) for x in g['must_read'] + g['quick_scan'])) + ' '
    pts = next((v for k, v in blocks.items() if '本周要点' in k), None)
    if pts is None:
        problems.append('“本周日报回顾”缺“### 本周要点”')
    else:
        bullets = [ln for ln in pts.splitlines() if ln.strip().startswith(('-', '*'))]
        if not 2 <= len(bullets) <= 6:
            problems.append('“本周要点”写 2 到 6 条，现在是 %d 条' % len(bullets))
        hay_all = re.sub(r'\s+', '', src_all)
        for ln in bullets:
            for m in NUM.finditer(flatten(ln)):
                n = m.group(0).replace(',', '')
                if n not in hay_all and n not in allowed:
                    problems.append('“本周要点”里的数字 %s 在这一周日报的原文里找不到' % n)


def cmd_check(a):
    d = find_dir(a)
    data = lit.read_json(os.path.join(d, 'input.json')) or {}
    path = os.path.expanduser(a.file)
    if not os.path.isfile(path) or not data.get('projects'):
        common.out({'ok': False, 'error': '找不到总结文件或 input.json（先运行 start）', 'file': path})
        return 2
    with open(path, encoding='utf-8') as f:
        text = f.read()
    problems, warns = [], []
    if '\n|' in text:
        warns.append('总结里有表格：微信里会超出屏幕，改成列表')
    secs, cur, buf = collections.OrderedDict(), '_head', []
    for ln in text.splitlines():
        if ln.startswith('## '):
            secs[cur] = '\n'.join(buf).strip()
            cur, buf = ln[3:].strip(), []
        else:
            buf.append(ln)
    secs[cur] = '\n'.join(buf).strip()
    covered = set()
    for x in data['projects']:
        sec = next((k for k in secs if k.replace(' ', '').endswith(x['name'])), None)
        if sec is None:
            problems.append('缺“## 课题：%s”一节' % x['name'])
            continue
        covered.add(x['name'])
        body = secs[sec]
        ids = {n['id'] for n in x['notes']}
        for m in re.finditer(r'#(\d{3})', body):
            if m.group(1) not in ids:
                problems.append('课题“%s”里引用了不存在的精读 #%s' % (x['name'], m.group(1)))
        new_ids = [n['id'] for n in x['new_notes']]
        for i in new_ids:
            if ('#%s' % i) not in body:
                problems.append('课题“%s”这周新精读的 #%s 没有写到' % (x['name'], i))
        pool = {e['id']: e for e in lit.read_jsonl(os.path.join(x['path'], '线索池.jsonl'))}
        todo_now = sum(1 for e in pool.values() if e.get('status') == '待读')
        for label, n in (('新精读', len(x['new_notes'])), ('线索池新进', len(x['leads_new'])), ('待读', todo_now)):
            if not re.search(r'%d\s*(篇|条)' % n, body):
                problems.append('课题“%s”一节里没有写%s的数字（%d %s）' % (x['name'], label, n, '篇' if label == '新精读' else '条'))
        today = dt.date.today().isoformat()
        recs = [e for e in pool.values() if e.get('recommended_at') and (data['start'] <= (e.get('recommended_at') or '') <= today)]
        for e in recs:
            key = lit.clip(e.get('title'), 30)
            if e.get('status') == '待读' and key[:20] not in body:
                problems.append('课题“%s”本周推荐了《%s》，总结里没有写它' % (x['name'], key))
        if x['new_notes'] and '下周' not in body and len(data['projects']) == 1:
            problems.append('课题“%s”一节缺“下周建议”' % x['name'])
    for k in secs:
        if k != '_head' and k.startswith('课题') and not any(k.replace(' ', '').endswith(x['name']) for x in data['projects']):
            problems.append('“%s”不是登记在 config.yaml 里的课题' % k)
    check_recap(secs, lit.read_json(os.path.join(d, 'digest-recap.json')), problems)
    size = len(text.encode('utf-8'))
    for p in problems:
        print('[check] 问题：' + p)
    for w in warns:
        print('[check] 提醒：' + w)
    print('[check] %s。全文 %d 字节，推微信是 %d 条。' % ('不通过，共 %d 个问题' % len(problems) if problems else '通过', size, len(lit.split_message(text))))
    common.out({'ok': not problems, 'problems': problems, 'warnings': warns, 'bytes': size})
    return 0 if not problems else 3


def cmd_push(a):
    d = find_dir(a)
    data = lit.read_json(os.path.join(d, 'input.json')) or {}
    path = os.path.expanduser(a.file)
    if not os.path.isfile(path):
        common.out({'ok': False, 'error': '总结文件不存在', 'file': path})
        return 2
    with open(path, encoding='utf-8') as f:
        text = f.read()
    title = '精读周总结 %s 至 %s' % ((data.get('start') or '')[5:], (data.get('end') or '')[5:])
    res = lit.send(text, title, secrets_file=a.secrets_file or (common.load_config(a.config).get('push') or {}).get('secrets_file'),
                   dry=a.dry_run, result_json=os.path.join(d, 'push-result.json'))
    if res.get('ok') and not res.get('dry_run'):
        with open(os.path.join(d, 'pushed.txt'), 'w', encoding='utf-8') as f:
            f.write(dt.datetime.now().strftime('%Y-%m-%dT%H:%M:%S') + '\n' + title + '\n')
    common.out(res)
    return 0 if res.get('ok') else 1


def main():
    def shared_of(default):      # 主解析器和子解析器各要一份：共用同一个参数对象的话，子解析器的默认值会盖掉子命令前面给的值
        p = argparse.ArgumentParser(add_help=False)
        p.add_argument('--config', default=default, help='配置文件（默认是仓库根目录的 config.yaml）；写在子命令前后都行')
        p.add_argument('--week', default=default, help='窗口最后一天（YYYY-MM-DD），默认昨天')
        p.add_argument('--week-dir', default=default, help='直接指定工作目录')
        return p

    shared_main, shared_sub = shared_of(None), shared_of(argparse.SUPPRESS)
    ap = argparse.ArgumentParser(description='精读周总结的数据脚本', parents=[shared_main])
    sub = ap.add_subparsers(dest='cmd', required=True, parser_class=lambda **kw: argparse.ArgumentParser(**dict(kw, parents=[shared_sub])))
    p = sub.add_parser('start', help='算出窗口，收集各课题这一周的情况')
    p.set_defaults(fn=cmd_start)
    p = sub.add_parser('digest', help='收集这一周日报的必读论文（按关键词组），供写“本周日报回顾”')
    p.set_defaults(fn=cmd_digest)
    p = sub.add_parser('check', help='核对推送文稿')
    p.add_argument('--file', required=True, help='合成后的推送文稿')
    p.set_defaults(fn=cmd_check)
    p = sub.add_parser('push', help='推微信')
    p.add_argument('--file', required=True)
    p.add_argument('--dry-run', action='store_true')
    p.add_argument('--secrets-file')
    p.set_defaults(fn=cmd_push)
    a = ap.parse_args()
    return a.fn(a)


if __name__ == '__main__':
    sys.exit(main())
