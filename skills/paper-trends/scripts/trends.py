"""领域进展周报的数据脚本：检索、分批打分、选篇、统计、核对、推送。周报本身由模型来写（见 SKILL.md）。

一周的工作目录是 <仓库>/data/trends/weeks/<窗口最后一天>/，里面的文件按先后顺序：

    candidates.json   本周检索到的全部论文（含摘要）
    scores.json       模型逐批打的分（score 子命令并入）
    selection.json    最终选的 5 篇和“值得一看”5 条
    stats.json        标签逐周统计        hotspots.json   热点及篇数        gapcheck-N.json  空白核实的检索结果
    周报.md           模型写的周报；check 核对；finish 归档并记标签；push 推微信

    trends.py start | collect | batch --n K | score --file F | shortlist | picks --file F | fulltext --i N
            | overview | stats | hotspots --file F | gapcheck --query Q --out F | check --issue F | finish --issue F
            | push --issue F [--dry-run] [--secrets-file F]

标准库 + PyYAML。输出：给人看的几行，最后一行 JSON。退出码 3 表示有不合规的地方，改了再跑。
"""
import argparse
import collections
import glob
import html
import json
import math
import os
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / '_shared'))
import lit  # noqa: E402
common = lit.common
HERE = Path(__file__).resolve().parent

KINDS = ('机制', '资源', '方法', '分析', '临床', '综述')
NON_RESEARCH = {'News', 'Newspaper Article', 'Newspaper article', 'Comment', 'Editorial', 'Letter', 'Biography', 'Historical Article',
                'Interview', 'Podcast', 'Video-Audio Media', 'Congress'}
RUBRIC = {'rel': 3, 'fit': 3, 'nov': 2, 'rig': 2}          # 各项满分
WEIGHT = {'rel': 3, 'fit': 2, 'nov': 2, 'rig': 1}          # 总分 = Σ 项 × 权重，满分 21
NUM = re.compile(r'(?<![\w.])(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+\.\d+|\d{3,})(?![\w])')
FIELDS = ('文献名', '期刊', '研究流程', '一句话总结', '一句话', '主要研究内容', '为什么入选', '和你课题的关系', '原文')


def norm(s):
    return ''.join(ch.translate(common.PUNCT).lower() for ch in str(s or '') if not ch.isspace())


def flat(s):
    s = re.sub(r'\[([^\]]*)\]\([^)]*\)', r'\1', s or '')
    return common.norm_text(s.replace('*', '').replace('`', ''))


def flatten(s):
    s = re.sub(r'https?://\S+|10\.\d{4,9}/\S+', ' ', s or '')
    s = s.replace('·', '.').replace('‧', '.').replace('−', '-').replace('–', '-')
    return re.sub(r'(?<=\d),(?=\d{3}(?!\d))', '', s)


def cfg_trends(cfg):
    t = cfg.get('trends') or {}
    groups = [g for g in (t.get('groups') or []) if isinstance(g, dict) and g.get('key') and g.get('query')]
    return t, groups


def pools_of(g):
    """一个关键词组由哪几个“来源”构成，每个来源是 (来源键, 显示名, 类型)：
    关键词本身（配了 journals / preprint_servers 的组默认不单独检索，范围太大）、期刊（逐本检索）、预印本（指定服务器）。"""
    ext = bool(g.get('journals') or g.get('preprint_servers'))
    out = []
    if not ext or g.get('standalone'):
        out.append((g['key'], g['name'], 'keywords'))
    if g.get('journals'):
        out.append((g['key'] + ':journal', g['name'] + '（期刊）', 'journal'))
    if g.get('preprint_servers'):
        out.append((g['key'] + ':preprint', g['name'] + '（预印本）', 'preprint'))
    return out


def describe_groups(groups):
    parts = []
    for g in groups:
        bits = []
        if g.get('journals'):
            bits.append('%d 本期刊' % len(g['journals']))
        if g.get('preprint_servers'):
            bits.append('%s 的预印本' % '、'.join(str(x) for x in g['preprint_servers']))
        parts.append(g['name'] + ('（%s）' % '，加 '.join(bits) if bits else ''))
    return '；'.join(parts)


def data_root():
    return lit.data_dir('trends')


def week_dir(end):
    return str(lit.data_dir('trends', 'weeks', end))


def week_window_of(a, cfg=None):
    """窗口的起止日。最后一天默认不是昨天而是再往前几天：新文章入库要两三天，太近的几天还没进 Europe PMC。"""
    import datetime as dt
    t = (cfg or common.load_config(getattr(a, 'config', None))).get('trends') or {}
    days = int(t.get('window_days') or 7)
    end = getattr(a, 'week', None) or (dt.date.today() - dt.timedelta(days=int(t.get('end_offset_days', 3)))).isoformat()
    return lit.week_window(end, days)


def find_week(a):
    """工作目录：给了 --week-dir 就用它；否则按窗口最后一天算。"""
    if getattr(a, 'week_dir', None):
        return a.week_dir
    return week_dir(week_window_of(a)[1])


def meta(d):
    return lit.read_json(os.path.join(d, 'candidates.json')) or {}


def papers(d):
    return meta(d).get('papers') or []


def scores(d):
    return lit.read_json(os.path.join(d, 'scores.json')) or []


def total(s):
    return sum(int(s.get(k) or 0) * w for k, w in WEIGHT.items())


def tags_vocab():
    v = lit.read_json(HERE.parent / 'references' / 'tags.json') or {}
    return {k: [x for x in v.get(k) or []] for k in ('method', 'species', 'topic')}


def by_title(pool, title, n=40):
    t = norm(title)
    return next((p for p in pool if t and norm(p['title'])[:n] == t[:n]), None) if t else None


def archive_dir(cfg=None):
    """周报归档的文件夹：config.yaml 的 trends.archive_dir（用户把它放在课题的 Ref 目录下）。
    没配、或者那个盘没挂上写不进去时，退回本仓库的 data/trends/，并在输出里说明。"""
    t = (cfg if cfg is not None else common.load_config()).get('trends') or {}
    want = os.path.expanduser(str(t.get('archive_dir') or ''))
    if want:
        try:
            os.makedirs(want, exist_ok=True)
            probe = os.path.join(want, '.write-test')
            with open(probe, 'w', encoding='utf-8') as f:
                f.write('ok')
            os.remove(probe)
            return want
        except OSError as e:
            print('[trends] 归档文件夹 %s 用不了（%s），这一期存到 data/trends/。' % (want, type(e).__name__))
    return str(data_root())


def archive_file(week, cfg=None):
    return os.path.join(archive_dir(cfg), '领域周报-%s.md' % week)


def cmd_start(a):
    cfg = common.load_config(a.config)
    t, groups = cfg_trends(cfg)
    start, end = week_window_of(a, cfg)
    d = week_dir(end)
    dry = lit.dry_requested()
    final = archive_file(end, cfg)
    print('领域周报 %s 至 %s。工作目录：%s' % (start, end, d))
    print('归档位置：%s（写周报“八、说明”里的保存路径时照这个写）' % final)
    print('关键词组：%s。%s' % (describe_groups(groups) or '（config.yaml 的 trends.groups 还没有配置）',
                              '样张模式：最后一步只预览，不推送。' if dry else '跑完后推送微信。'))
    common.out({'ok': True, 'week_dir': d, 'start': start, 'end': end, 'dry_run': dry, 'config': a.config or '',
                'archive_file': final, 'collected': os.path.isfile(os.path.join(d, 'candidates.json'))})
    return 0


def cmd_collect(a):
    cfg = common.load_config(a.config)
    t, groups = cfg_trends(cfg)
    if not groups:
        common.out({'ok': False, 'error': 'config.yaml 的 trends.groups 里还没有配置关键词组'})
        return 2
    d = find_week(a)
    m = meta(d)
    start, end = m.get('start'), m.get('end')
    if not start or not end:
        start, end = week_window_of(a, cfg)
    window = 'FIRST_PDATE:[%s TO %s]' % (start, end)
    # 重新检索意味着这一周从头来过：上一轮的打分、选篇、统计、周报都作废，先清掉（归档的周报和标签表由 finish 覆盖）。
    for old in glob.glob(os.path.join(d, 'scores*.json')) + [os.path.join(d, f) for f in (
            'shortlist.json', 'selection.json', 'stats.json', 'hotspots.json', 'picks.json', '周报.md', 'push-result.json', 'pushed.txt')] \
            + glob.glob(os.path.join(d, 'gapcheck-*.json')) + glob.glob(os.path.join(d, 'fulltext-*.txt')):
        if os.path.isfile(old):
            os.remove(old)
    seen, pool, source_counts = {}, [], collections.OrderedDict()

    def add(recs, key, label):
        for r in recs:
            p = lit.epmc_paper(r)
            low = p['title'].lower()
            if p['retracted'] or not p['title'] or low.startswith(('correction', 'erratum', 'retraction', "editor's note", "author correction", 'publisher\'s note')):
                continue
            if set(p['pub_types']) & NON_RESEARCH:      # 新闻稿、评论、社论、读者来信不是研究论文
                continue
            if p['id'] in seen:
                q = pool[seen[p['id']]]
                if key and key not in q['pools']:
                    q['pools'].append(key)
                continue
            seen[p['id']] = len(pool)
            p.update({'pools': [key] if key else [], 'pool': key or label, 'pool_label': label})
            pool.append(p)

    jc = collections.OrderedDict()
    for g in groups:
        for key, label, kind in pools_of(g):
            if kind == 'keywords':
                recs, hits = lit.epmc_search('%s AND %s' % (g['query'], window), max_results=a.max_per_group)
                add(recs, key, label)
                source_counts[label] = hits or 0
                print('[collect] %s：%s 篇' % (label, hits))
            elif kind == 'journal':
                got = 0
                for j in g['journals']:
                    recs, hits = lit.epmc_search('%s AND JOURNAL:"%s" AND %s' % (g['query'], str(j).replace('"', ''), window), max_results=200)
                    jc[j] = hits
                    got += len(recs)
                    add(recs, key, label)
                    time.sleep(0.2)
                source_counts[label] = sum(v or 0 for v in (jc[j] for j in g['journals']))
                print('[collect] %s（%d 本）：%s 篇' % (label, len(g['journals']), source_counts[label]))
            else:
                recs, hits = lit.epmc_search('%s AND SRC:PPR AND %s' % (g['query'], window), max_results=a.max_per_group)
                servers = [str(x).lower() for x in g['preprint_servers']]
                pre = [r for r in recs if (lit.epmc_paper(r)['venue'] or '').lower() in servers]
                add(pre, key, label)
                source_counts[label] = len(pre)
                print('[collect] %s（%s）：%d 篇' % (label, '、'.join(g['preprint_servers']), len(pre)))
            time.sleep(0.3)
    # 每个关键词组的篇数：池子里属于它任一来源的论文数（去重后）
    counts = collections.OrderedDict()
    for g in groups:
        keys = {k for k, _, _ in pools_of(g)}
        counts[g['name']] = sum(1 for p in pool if keys & set(p['pools']))
    pool.sort(key=lambda p: (p.get('date') or '', p.get('title') or ''), reverse=True)
    for i, p in enumerate(pool, 1):
        p['i'] = i
    m = {'week': end, 'start': start, 'end': end, 'generated_at': time.strftime('%Y-%m-%dT%H:%M:%S'), 'counts': dict(counts),
         'source_counts': dict(source_counts), 'journal_counts': dict(jc), 'papers': pool, 'batch_size': t.get('batch_size') or 25}
    lit.write_json(os.path.join(d, 'candidates.json'), m)
    size = m['batch_size']
    lines = ['# %s 至 %s 的候选论文（%d 篇）' % (start, end, len(pool)), '']
    lines += ['- %d｜%s｜%s｜%s｜%s' % (p['i'], p['pool_label'], p['venue'] or '来源未知', p['date'], p['title']) for p in pool]
    with open(os.path.join(d, 'pool.md'), 'w', encoding='utf-8') as f:
        f.write('\n'.join(lines) + '\n')
    print('[collect] 去重后共 %d 篇，分 %d 批（每批 %d 篇）。已写入 %s' % (len(pool), math.ceil(len(pool) / size), size, d))
    common.out({'ok': True, 'week_dir': d, 'start': start, 'end': end, 'total': len(pool), 'counts': dict(counts),
                'batches': math.ceil(len(pool) / size), 'batch_size': size})
    return 0


def cmd_batch(a):
    d = find_week(a)
    m, pool = meta(d), papers(d)
    if not pool:
        common.out({'ok': False, 'error': '还没有检索，先运行 collect', 'week_dir': d})
        return 3
    size = a.size or m.get('batch_size') or 25
    nb = math.ceil(len(pool) / size)
    if not 0 <= a.n < nb:
        common.out({'ok': False, 'error': '没有这一批', 'n': a.n, 'batches': nb})
        return 3
    chunk = pool[a.n * size:(a.n + 1) * size]
    print('第 %d/%d 批：第 %d–%d 篇。' % (a.n + 1, nb, chunk[0]['i'], chunk[-1]['i']))
    for p in chunk:
        print('\n【%d】%s' % (p['i'], p['title']))
        print('来源：%s｜%s｜%s｜%s' % (p['venue'] or '来源未知', p['date'], '预印本' if p['kind'] == 'preprint' else '期刊论文', p['pool_label']))
        print('摘要：%s' % lit.clip(p.get('abstract'), a.abstract) if p.get('abstract') else '摘要：（这一篇没有摘要，按题目和期刊打分，rig 记 0）')
    print('\n把这一批的打分写成 JSON 文件再运行 score：{"scores":[{"i":序号,"rel":0-3,"fit":0-3,"nov":0-2,"rig":0-2,'
          '"kind":"机制|资源|方法|分析|临床|综述","topic":"中文主题,不超过 16 字","tags":{"method":[…],"species":[…],"topic":[…]}}]}')
    common.out({'ok': True, 'batch': a.n, 'batches': nb, 'count': len(chunk), 'first': chunk[0]['i'], 'last': chunk[-1]['i']})
    return 0


def cmd_score(a):
    d = find_week(a)
    pool = papers(d)
    if not pool:
        common.out({'ok': False, 'error': '还没有检索，先运行 collect'})
        return 3
    data = lit.read_json(os.path.expanduser(a.file))
    items = (data.get('scores') if isinstance(data, dict) else data) or []
    vocab = tags_vocab()
    known = {p['i']: p for p in pool}
    old = {s['i']: s for s in scores(d)}
    problems, news = [], {}
    for x in items:
        if not isinstance(x, dict) or x.get('i') not in known:
            problems.append('有不在这周候选里的序号：%r' % (x.get('i') if isinstance(x, dict) else x))
            continue
        bad = []
        for k, top in RUBRIC.items():
            v = x.get(k)
            if not isinstance(v, int) or isinstance(v, bool) or not 0 <= v <= top:
                bad.append('%s 应为 0 到 %d 的整数（现在是 %r）' % (k, top, v))
        if x.get('kind') not in KINDS:
            bad.append('kind 只能是 %s 之一（现在是 %r）' % ('/'.join(KINDS), x.get('kind')))
        tags, other = {}, []
        raw = x.get('tags') or {}
        for cat in ('method', 'species', 'topic'):
            vals = raw.get(cat) or []
            vals = [vals] if isinstance(vals, str) else vals
            ok = [str(v).strip() for v in vals if str(v).strip() in vocab[cat]]
            other += [str(v).strip() for v in vals if str(v).strip() not in vocab[cat]]
            if not ok:
                bad.append('tags.%s 至少选一个词表里的词' % cat)
            tags[cat] = list(collections.OrderedDict.fromkeys(ok))
        if len(re.sub(r'\s+', '', str(x.get('topic') or ''))) > 24:
            bad.append('topic 不超过 24 个字（空格不计）')
        if bad:
            problems.append('序号 %s：%s' % (x.get('i'), '；'.join(bad)))
            continue
        news[x['i']] = {'i': x['i'], 'rel': x['rel'], 'fit': x['fit'], 'nov': x['nov'], 'rig': x['rig'], 'kind': x['kind'],
                        'topic': str(x.get('topic') or '').strip(), 'tags': tags, 'tags_other': other}
    if problems:
        for p in problems:
            print('[score] ' + p)
        print('[score] 这份文件没有并入。按上面的提示改文件，再运行一次 score。')
        common.out({'ok': False, 'error': 'invalid_scores', 'problems': problems})
        return 3
    old.update(news)
    merged = [old[k] for k in sorted(old)]
    lit.write_json(os.path.join(d, 'scores.json'), merged)
    ranked = sorted(merged, key=lambda s: -total(s))
    print('[score] 并入 %d 条；已打分 %d / %d 篇。' % (len(news), len(merged), len(pool)))
    print('[score] 目前总分最高的 12 篇：')
    for s in ranked[:12]:
        p = known[s['i']]
        print('  %2d 分｜%s｜%s｜%s' % (total(s), s['kind'], p['title'][:60], '、'.join(s['tags']['topic'][:2])))
    common.out({'ok': True, 'scored': len(merged), 'total_papers': len(pool), 'added': len(news),
                'remaining_batches': sorted({(p['i'] - 1) // (meta(d).get('batch_size') or 25) for p in pool if p['i'] not in old})})
    return 0


def digest_dates(pid, cfg=None):
    """这篇在日报里推过没有。日报存档从 2026-12-22 才开始有；更早推过的记录在线索池里（补录时带“首次见到”的日期）。"""
    dates = []
    for f in sorted(glob.glob(str(Path(lit.ROOT) / 'archive' / 'digest' / '*' / 'selection.json'))):
        sel = lit.read_json(f) or {}
        if any(p.get('id') == pid for p in (sel.get('papers') or [])):
            dates.append(os.path.basename(os.path.dirname(f)))
    for pj in lit.projects(cfg):
        for e in lit.read_jsonl(os.path.join(pj['path'], '线索池.jsonl')):
            if e.get('id') == pid and e.get('pushed') and e.get('seen') and e['seen'] not in dates:
                dates.append(e['seen'])
    return sorted(dates)


def previous_picks(pid, before):
    """上几期周报已经选过这篇没有。"""
    out = []
    for f in sorted(glob.glob(str(data_root() / 'weeks' / '*' / 'selection.json'))):
        w = os.path.basename(os.path.dirname(f))
        if w >= before:
            continue
        sel = lit.read_json(f) or {}
        if any(p.get('id') == pid for p in (sel.get('picks') or []) + (sel.get('also') or [])):
            out.append(w)
    return out


def cmd_shortlist(a):
    cfg = common.load_config(a.config)
    d = find_week(a)
    m, pool, sc = meta(d), papers(d), {s['i']: s for s in scores(d)}
    if not pool:
        common.out({'ok': False, 'error': '还没有检索，先运行 collect'})
        return 3
    missing = [p['i'] for p in pool if p['i'] not in sc]
    if missing and not a.allow_partial:
        batches = sorted({(i - 1) // (m.get('batch_size') or 25) for i in missing})
        print('[shortlist] 还有 %d 篇没打分（第 %s 批）。先把这些批打完。' % (len(missing), '、'.join(str(b) for b in batches)))
        common.out({'ok': False, 'error': 'not_scored', 'missing': len(missing), 'batches': batches})
        return 3
    ranked = sorted((p for p in pool if p['i'] in sc and (sc[p['i']]['rel'] >= 2 or a.allow_partial)), key=lambda p: -total(sc[p['i']]))
    by_pool = collections.OrderedDict()
    for p in ranked:
        by_pool.setdefault(p['pool'], []).append(p)
    # 第一轮：每个来源先各取分数最高的两篇，小来源不会被大来源挤掉。
    chosen, per_pool, per_topic, taken = [], collections.Counter(), collections.Counter(), set()
    for rank in range(min(a.per_pool, a.top)):
        for key in by_pool:
            if len(by_pool[key]) > rank and len(chosen) < a.top:
                p = by_pool[key][rank]
                taken.add(p['i'])
                per_pool[p['pool']] += 1
                per_topic[(sc[p['i']]['tags'].get('topic') or [sc[p['i']]['topic']])[0]] += 1
                chosen.append(p)
    # 第二轮：按总分补齐；每个来源不超过一半名额，同一主题最多 2 篇。
    for p in ranked:
        if len(chosen) >= a.top:
            break
        s_ = sc[p['i']]
        if p['i'] in taken:
            continue
        topic0 = (s_['tags'].get('topic') or [s_['topic']])[0]
        if per_pool[p['pool']] >= max(a.per_pool, math.ceil(a.top / 2)) or per_topic[topic0] >= 2:
            continue
        per_pool[p['pool']] += 1
        per_topic[topic0] += 1
        chosen.append(p)
    chosen.sort(key=lambda p: -total(sc[p['i']]))
    sys.path.insert(0, str(HERE.parents[1] / 'paper-knowledge' / 'scripts'))
    import kb  # noqa: E402
    projs = lit.projects(cfg)
    short = []
    for p in chosen:
        s = sc[p['i']]
        rel = []
        for pj in projs:
            r, n = kb.related_notes(pj['path'], p['title'], lit.clip(p.get('abstract'), 3000), (), 3)
            rel += [dict(x, project=pj['name']) for x in r]
        item = {'i': p['i'], 'id': p['id'], 'title': p['title'], 'venue': p['venue'], 'date': p['date'], 'kind': p['kind'], 'url': p['url'],
                'pool': p['pool_label'], 'score': total(s), 'scores': {k: s[k] for k in WEIGHT}, 'kind_of': s['kind'], 'topic': s['topic'],
                'tags': s['tags'], 'digest_dates': digest_dates(p['id'], cfg), 'previous_picks': previous_picks(p['id'], m.get('end') or ''),
                'related_read': rel, 'abstract': p.get('abstract') or ''}
        short.append(item)
    lit.write_json(os.path.join(d, 'shortlist.json'), {'week': m.get('end'), 'items': short})
    print('[shortlist] 候选 %d 篇里，领域内扎实进展及以上（rel ≥ 2）的 %d 篇；每个来源先取前 %d 篇、再按分数补齐（同一主题最多 2 篇），挑出前 %d 篇：' % (
        len(pool), sum(1 for s in sc.values() if s['rel'] >= 2), a.per_pool, len(short)))
    for x in short:
        flag = []
        if x['digest_dates']:
            flag.append('日报 %s 推过' % '、'.join(dd[5:] for dd in x['digest_dates'][-2:]))
        if x['previous_picks']:
            flag.append('前几期周报已报过')
        print('  %2d. %s 分｜%s｜%s｜%s%s%s' % (x['i'], x['score'], x['kind_of'], x['venue'] or '来源未知', x['title'][:70],
                                              '（预印本）' if x['kind'] == 'preprint' else '', '｜' + '；'.join(flag) if flag else ''))
        for r in x['related_read']:
            print('      已读相关：#%s（%s）%s' % (r['id'], r['project'], '，'.join(r['matched'][:5])))
    common.out({'ok': True, 'week_dir': d, 'shortlist': [x['i'] for x in short], 'scored': len(sc), 'total_papers': len(pool),
                'kept': sum(1 for s in sc.values() if s['rel'] >= 2)})
    return 0


def cmd_picks(a):
    d = find_week(a)
    m = meta(d)
    short = {x['i']: x for x in ((lit.read_json(os.path.join(d, 'shortlist.json')) or {}).get('items') or [])}
    data = lit.read_json(os.path.expanduser(a.file)) or {}
    picks, also, problems = data.get('picks') or [], data.get('also') or [], []
    per_pool = collections.Counter()
    seen = set()
    for k, x in enumerate(picks, 1):
        i = x.get('i') if isinstance(x, dict) else x
        if i not in short:
            problems.append('本周第 %d 篇的序号 %r 不在 shortlist 里' % (k, i))
            continue
        if i in seen:
            problems.append('序号 %s 选了两次' % i)
        seen.add(i)
        per_pool[short[i]['pool']] += 1
    for pool_name, n in per_pool.items():
        if n > a.per_pool:
            problems.append('“%s”这个来源选了 %d 篇，最多 %d 篇' % (pool_name, n, a.per_pool))
    per_topic = collections.Counter((short[i]['tags'].get('topic') or [short[i]['topic']])[0] for i in seen)
    for topic0, n in per_topic.items():
        if n > a.per_pool:
            problems.append('主题“%s”选了 %d 篇，最多 %d 篇' % (topic0, n, a.per_pool))
    want = min(a.top, len(short))
    kinds = collections.Counter(short[i]['kind_of'] for i in seen)     # 类型看的是打分时的 机制/资源/方法…，不是 期刊论文/预印本
    if want >= 4 and len(kinds) < 2:
        problems.append('5 篇全是同一种类型（%s），至少换一种' % '、'.join(kinds))
    if want >= 4 and not any(short[i]['kind'] == 'preprint' for i in seen):
        pre_ok = [x for x in short.values() if x['kind'] == 'preprint']
        if pre_ok:
            print('[picks] 提醒：5 篇里没有预印本。候选里有的话，换一篇进来，让周报能看到还没过审的新工作。')
    if len(seen) != want:
        problems.append('本周应当选 %d 篇，现在是 %d 篇' % (want, len(seen)))
    for k, x in enumerate(also, 1):
        i = x.get('i') if isinstance(x, dict) else x
        if i in seen or (i not in short and i not in {p['i'] for p in papers(d)}):
            problems.append('“值得一看”第 %d 条的序号 %r 不对（不在候选里，或和本周 5 篇重复）' % (k, i))
    if len(also) > a.also:
        problems.append('“值得一看”最多 %d 条，现在是 %d 条' % (a.also, len(also)))
    if problems:
        for p in problems:
            print('[picks] ' + p)
        common.out({'ok': False, 'error': 'invalid_picks', 'problems': problems})
        return 3
    pool_by_i = {p['i']: p for p in papers(d)}

    def part(x, key):
        return (x.get(key) or '') if isinstance(x, dict) else ''
    pick_ids = [(x.get('i') if isinstance(x, dict) else x) for x in picks]
    out = {'week': m.get('end'),
           'picks': [dict(short[i], reason=part(x, 'reason')) for x, i in zip(picks, pick_ids) if i in short],
           'also': [dict(pool_by_i[x.get('i') if isinstance(x, dict) else x], note=part(x, 'note'))
                    for x in also if (x.get('i') if isinstance(x, dict) else x) in pool_by_i]}
    lit.write_json(os.path.join(d, 'selection.json'), out)
    print('[picks] 本周 %d 篇：%s' % (len(out['picks']), '；'.join(short[i]['title'][:40] for i in pick_ids)))
    print('[picks] 值得一看 %d 条。已写入 selection.json。' % len(out['also']))
    common.out({'ok': True, 'picks': [x['i'] for x in out['picks']], 'also': [x['i'] for x in out['also']]})
    return 0


def cmd_fulltext(a):
    d = find_week(a)
    p = next((x for x in papers(d) if x['i'] == a.i), None)
    if not p:
        common.out({'ok': False, 'error': '没有这个序号', 'i': a.i})
        return 3
    out = os.path.join(d, 'fulltext-%d.txt' % a.i)
    status, body = None, ''
    if p.get('pmcid'):
        st, raw, _ = common.http_get('%s%s/fullTextXML' % (lit.EPMC, p['pmcid']), timeout=120)
        if st == 200 and b'<article' in raw[:3000]:
            body = raw.decode('utf-8', 'replace')
            status = 'epmc'
    if not body:
        print('[fulltext] 第 %d 篇（%s）没有可取的全文（Europe PMC 里没有开放获取的全文 XML），这一篇按摘要写，主要研究内容里注明“据摘要”。' % (a.i, lit.clip(p['title'], 60)))
        common.out({'ok': True, 'i': a.i, 'fulltext': False, 'reason': 'not_open_access_in_epmc'})
        return 0
    txt = re.sub(r'<ref-list.*?</ref-list>', ' ', body, flags=re.S)
    txt = re.sub(r'</(p|title|sec|abstract|caption|td|tr)>', '\n', txt)
    txt = html.unescape(re.sub(r'<[^>]+>', ' ', txt))
    txt = re.sub(r'[ \t]+', ' ', txt)
    txt = re.sub(r'\n\s*\n+', '\n', txt).strip()
    with open(out, 'w', encoding='utf-8') as f:
        f.write(txt[:a.max_chars])
    print('[fulltext] 第 %d 篇的全文已存到 %s（%d 字符）。' % (a.i, out, min(len(txt), a.max_chars)))
    common.out({'ok': True, 'i': a.i, 'fulltext': True, 'file': out, 'chars': min(len(txt), a.max_chars)})
    return 0


def cmd_overview(a):
    d = find_week(a)
    m, sc = meta(d), scores(d)
    if not m or not sc:
        common.out({'ok': False, 'error': '先 collect、打分'})
        return 3
    c = m.get('counts') or {}
    kept = sum(1 for s in sc if s['rel'] >= 2)
    prev = previous_weeks(m.get('end') or '')
    parts = '、'.join('%s %s 篇' % (g['name'], c.get(g['name'], 0)) for g in cfg_trends(common.load_config(a.config))[1]) or '（未配置关键词组）'
    lines = ['本周（%s 至 %s）共检索到 %d 篇：%s；逐篇读过摘要后，算得上领域内扎实进展及以上的 %d 篇。' % (
        (m.get('start') or '')[5:], (m.get('end') or '')[5:], len(m.get('papers') or []), parts, kept)]
    if prev:
        last = prev[-1]
        lines.append('上一期（%s）检索到 %d 篇，这一期%s %d 篇。' % (last['end'][5:], last['total'], '多' if len(m['papers']) >= last['total'] else '少',
                                                               abs(len(m['papers']) - last['total'])))
    kinds = collections.Counter(s['kind'] for s in sc if s['rel'] >= 2)
    lines.append('这 %d 篇里：%s。' % (kept, '、'.join('%s %d 篇' % (k, v) for k, v in kinds.most_common())))
    for ln in lines:
        print(ln)
    common.out({'ok': True, 'lines': lines, 'counts': c, 'kept': kept, 'total': len(m.get('papers') or [])})
    return 0


def previous_weeks(before):
    out = []
    for f in sorted(glob.glob(str(data_root() / 'weeks' / '*' / 'candidates.json'))):
        w = os.path.basename(os.path.dirname(f))
        mm = lit.read_json(f) or {}
        if w < before and mm.get('papers'):
            out.append({'week': w, 'end': mm.get('end') or w, 'total': len(mm['papers']), 'counts': mm.get('counts') or {}})
    return out


def cmd_stats(a):
    d = find_week(a)
    m, sc = meta(d), scores(d)
    pool = {p['i']: p for p in papers(d)}
    week = m.get('end') or ''
    ledger = [r for r in lit.read_jsonl(str(data_root() / 'tags.jsonl')) if r.get('week') != week]
    weeks = sorted({r['week'] for r in ledger})[-int(a.weeks):]
    prev_week = weeks[-1] if weeks else None
    now = {'method': collections.Counter(), 'species': collections.Counter(), 'topic': collections.Counter()}
    for s in sc:
        if s['rel'] >= 2:
            for cat, vals in (s.get('tags') or {}).items():
                now[cat].update(vals)
    before = {c: collections.Counter() for c in now}
    last = {c: collections.Counter() for c in now}
    for r in ledger:
        if r.get('week') in weeks:
            for cat, vals in (r.get('tags') or {}).items():
                if cat in before:
                    before[cat].update(vals)
                    if r.get('week') == prev_week:
                        last[cat].update(vals)
    table = []
    for cat in ('method', 'species', 'topic'):
        for tag, n in now[cat].most_common():
            b, l = before[cat][tag], last[cat][tag]
            if n >= a.min_count or b >= 2 * a.min_count:
                if b == 0:
                    trend = '新出现' if n >= 2 else '首次出现 1 篇'
                elif n >= l + 2 and n >= 3:
                    trend = '比上期多'
                elif n + 2 <= l:
                    trend = '比上期少'
                else:
                    trend = '持平'
                table.append({'category': cat, 'tag': tag, 'now': n, 'last': l, 'before': b, 'trend': trend,
                              'titles': [pool[s['i']]['title'] for s in sc if s['rel'] >= 2 and tag in (s.get('tags') or {}).get(cat, [])][:3]})
    per_week = [{'week': w, 'kept': sum(1 for r in ledger if r.get('week') == w), 'total': next((x['total'] for x in previous_weeks(week) if x['week'] == w), None)}
                for w in weeks]
    res = {'week': week, 'kept_now': sum(1 for s in sc if s['rel'] >= 2), 'scored_now': len(sc), 'weeks_before': weeks, 'per_week': per_week,
           'weeks_of_data': len(weeks) + 1, 'table': table}
    lit.write_json(os.path.join(d, 'stats.json'), res)
    print('[stats] 本周计入统计（rel ≥ 2）的 %d 篇；之前有 %d 期的数据%s。' % (res['kept_now'], len(weeks), '' if len(weeks) >= 4 else '（不足 4 期，只能说本周的计数，不要说“升温”“降温”）'))
    for cat, name in (('method', '方法/数据'), ('species', '物种/体系'), ('topic', '主题')):
        rows = [r for r in table if r['category'] == cat][:a.show]
        if rows:
            print('  %s：%s' % (name, '；'.join('%s %d' % (r['tag'], r['now']) for r in rows)))
    for r in table:
        if r['trend'] in ('新出现', '比上期多', '比上期少') and len(weeks) >= 4:
            print('  变化：%s 本周 %d、上期 %d（%s）' % (r['tag'], r['now'], r['last'], r['trend']))
    print('  每期计入统计的篇数：%s' % '；'.join('%s：%s 篇' % (x['week'][5:], x['kept']) for x in per_week))
    common.out({'ok': True, 'stats': res})
    return 0


def cmd_hotspots(a):
    d = find_week(a)
    pool, sc = {p['i']: p for p in papers(d)}, {s['i']: s for s in scores(d)}
    data = lit.read_json(os.path.expanduser(a.file)) or {}
    items, problems, out = data.get('items') or (data if isinstance(data, list) else []), [], []
    used = set()
    for k, x in enumerate(items, 1):
        name, ids = str(x.get('name') or '').strip(), x.get('i') or []
        good = []
        for i in ids:
            if i in pool and sc.get(i, {}).get('rel', 0) >= 2:
                good.append(i)
            else:
                problems.append('热点“%s”里的序号 %s 不在这周候选里，或不算领域内扎实进展（rel < 2）' % (name[:20], i))
        if len(good) < a.min_papers:
            problems.append('热点“%s”只有 %d 篇，至少 %d 篇才算热点' % (name[:20], len(good), a.min_papers))
        if not 3 <= len(name) <= 20:
            problems.append('热点名要 3 到 20 个字：%r' % name)
        out.append({'name': name, 'i': good, 'count': len(good), 'titles': [pool[i]['title'] for i in good]})
        used.update(good)
    for pr in problems:
        print('[hotspots] %s%s' % ('提醒：' if a.loose else '问题：', pr))
    lit.write_json(os.path.join(d, 'hotspots.json'), {'items': out})
    for x in out:
        print('  %s（%d 篇）：%s' % (x['name'], x['count'], '；'.join(t[:40] for t in x['titles'][:4])))
    print('[hotspots] 共 %d 个热点，涉及 %d 篇（一篇可以进多个热点）。篇数以上面的为准，写周报时照抄。' % (len(out), len(used)))
    common.out({'ok': not problems, 'hotspots': [{'name': x['name'], 'count': x['count'], 'i': x['i']} for x in out], 'problems': problems})
    return 0 if not problems else 3


def cmd_gapcheck(a):
    q = '(%s)' % a.query.strip()
    if a.years:
        import datetime as dt
        t = dt.date.today()
        q += ' AND FIRST_PDATE:[%s TO %s]' % ((t - dt.timedelta(days=int(a.years * 365))).isoformat(), t.isoformat())
    recs, hits = lit.epmc_search(q, max_results=8, sort='CITED desc')
    tops = [{'title': lit.epmc_paper(r)['title'], 'venue': lit.epmc_paper(r)['venue'], 'date': lit.epmc_paper(r)['date']} for r in recs[:5]]
    res = {'query': a.query.strip(), 'years': a.years, 'hits': hits, 'top': tops}
    if a.out:
        lit.write_json(os.path.expanduser(a.out), res)
    print('[gapcheck] %s 近 %s 年：%s 篇。' % (a.query.strip(), a.years or '全部', hits))
    for t in tops:
        print('   - %s（%s，%s）' % (t['title'][:90], t['venue'][:24], t['date']))
    common.out(dict(res, ok=True, file=a.out))
    return 0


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


def find_sec(secs, key):
    return next((v for k, v in secs.items() if key in k), '')


def entries(section):
    """“本周 5 篇”一节拆成条目：每个 ### 小标题一条，字段按“- **字段**：内容”取。"""
    out, cur = [], None
    for ln in section.splitlines():
        if ln.startswith('###'):
            cur = {'title': ln.lstrip('#').strip(), 'raw': ''}
            out.append(cur)
        elif cur is not None:
            cur['raw'] += ln + '\n'
    for e in out:
        e['fields'], last = {}, None
        for ln in e['raw'].splitlines():
            m = re.match(r'^\s*-\s*\*\*(.+?)\*\*\s*[:：]\s*(.*)$', ln)
            if m:
                last = m.group(1).strip()
                e['fields'][last] = m.group(2).strip()
            elif last and ln.strip():
                e['fields'][last] = (e['fields'][last] + ' ' + ln.strip()).strip()
    return out


def cmd_check(a):
    d = find_week(a)
    m, pool, sc = meta(d), papers(d), {s['i']: s for s in scores(d)}
    path = os.path.expanduser(a.issue)
    if not os.path.isfile(path):
        common.out({'ok': False, 'error': '周报文件不存在', 'issue': path})
        return 2
    with open(path, encoding='utf-8') as f:
        text = f.read()
    secs, problems, warns = split_sections(text), [], []
    need = ['本周概览', '本周 5 篇', '另外值得一看', '领域热点', '技术趋势', '研究空白', '建议精读']
    for k in need:
        if not find_sec(secs, k):
            problems.append('缺“## %s”一节' % k)
    if '\n|' in text:
        warns.append('周报里有表格：Server酱 的消息页会把横向表格挤出屏幕，改成列表')
    # 1) 概览里的数字
    ov = find_sec(secs, '本周概览')
    c = m.get('counts') or {}
    kept = sum(1 for s in sc.values() if s['rel'] >= 2)
    wanted = [('总篇数', len(pool))] + [(g['name'], c.get(g['name'], 0)) for g in cfg_trends(common.load_config(a.config))[1]] + \
             [('扎实进展及以上', kept)]
    for label, n in wanted:
        if label != '总篇数' and label != '扎实进展及以上' and label not in ov:
            problems.append('“本周概览”里没有写到关键词组“%s”' % label)
        if ('%s' % n) not in ov:
            problems.append('“本周概览”里没有写到%s的数字 %d（overview 子命令给出现成的一行，照抄）' % (label, n))
    # 2) 本周 5 篇
    sel = lit.read_json(os.path.join(d, 'selection.json')) or {}
    want = [x['i'] for x in sel.get('picks') or []]
    ents = entries(find_sec(secs, '本周 5 篇'))
    if len(ents) != len(want):
        problems.append('“本周 5 篇”里有 %d 条，selection.json 选的是 %d 篇' % (len(ents), len(want)))
    for k, e in enumerate(ents, 1):
        f = e['fields']
        for name in FIELDS:
            if name != '一句话' and not f.get(name):
                problems.append('第 %d 篇（%s）缺“%s”' % (k, e['title'][:16], name))
        p = by_title(pool, f.get('文献名') or '')
        if not p:
            problems.append('第 %d 篇的文献名在这周候选里找不到：%s' % (k, (f.get('文献名') or '')[:60]))
            continue
        if p['i'] not in want:
            problems.append('第 %d 篇（%s）不在 selection.json 选的 5 篇里' % (k, p['title'][:40]))
        if (f.get('原文') or '').strip().rstrip('/') != (p['url'] or '').strip().rstrip('/'):
            problems.append('第 %d 篇的“原文”链接和候选里的不一样，应为 %s' % (k, p['url']))
        flow = [x.strip() for x in re.split(r'→|->', f.get('研究流程') or '')]
        body = ' '.join(f.get(x, '') for x in ('一句话总结', '一句话', '主要研究内容'))
        if not 3 <= len(flow) <= 6:
            problems.append('第 %d 篇的研究流程要 3 到 6 个节点，现在是 %d 个' % (k, len(flow)))
        for node in flow:
            if len(node) > 16:
                problems.append('第 %d 篇的流程节点超过 16 个字：%s' % (k, node))
            elif flat(node) not in flat(body):
                problems.append('第 %d 篇的流程节点在这一条的文字里找不到：%s' % (k, node))
        src = flatten(p.get('abstract') or '')
        ft = os.path.join(d, 'fulltext-%d.txt' % p['i'])
        if os.path.isfile(ft):
            with open(ft, encoding='utf-8') as fh:
                src += ' ' + flatten(fh.read())
        nums = set()
        for x in ('一句话总结', '一句话', '主要研究内容'):
            for mm in NUM.finditer(flatten(f.get(x) or '')):
                nums.add(mm.group(0).replace(',', ''))
        hay = re.sub(r'\s+', '', src)
        lost = sorted(n for n in nums if n not in hay)
        if lost:
            problems.append('第 %d 篇（%s）里这些数字在摘要和全文里找不到：%s' % (k, p['title'][:30], '、'.join(lost[:12])))
        if not os.path.isfile(ft) and '据摘要' not in (f.get('主要研究内容') or ''):
            warns.append('第 %d 篇没有取到全文，主要研究内容里最好注明“据摘要”' % k)
    # 3) 值得一看
    also = [ln for ln in find_sec(secs, '另外值得一看').splitlines() if ln.strip().startswith(('-', '*'))]
    if len(also) != len(sel.get('also') or []):
        problems.append('“另外值得一看”有 %d 条，selection.json 里是 %d 条' % (len(also), len(sel.get('also') or [])))
    for ln in also:
        mt = re.match(r'^\s*[-*]\s*\*\*(.+?)\*\*', ln)
        if not mt or not by_title(pool, mt.group(1)):
            problems.append('“值得一看”里这条的题目在候选里找不到：%s' % ln[:60])
    # 4) 篇数：热点、趋势、空白里“N 篇”必须来自脚本给的数
    allowed = set()
    allowed.update(str(n) for n in c.values())
    allowed.add(str(kept))
    allowed.add(str(len(pool)))
    hs = lit.read_json(os.path.join(d, 'hotspots.json')) or {}
    allowed.update(str(x['count']) for x in hs.get('items') or [])
    st = lit.read_json(os.path.join(d, 'stats.json')) or {}
    allowed.update(str(r['now']) for r in st.get('table') or [])
    allowed.update(str(r['last']) for r in st.get('table') or [])
    allowed.update(str(x['kept']) for x in st.get('per_week') or [])
    for f in glob.glob(os.path.join(d, 'gapcheck-*.json')):
        g = lit.read_json(f) or {}
        if g.get('hits') is not None:
            allowed.add(str(g['hits']))
    for key in ('领域热点', '技术趋势', '研究空白'):
        for mm in re.finditer(r'(\d[\d,]*)\s*篇', find_sec(secs, key)):
            n = mm.group(1).replace(',', '')
            if n not in allowed:
                problems.append('“%s”里的“%s 篇”不是脚本给出的数字，换成 stats / hotspots / gapcheck 输出里的数，或者删掉这个数' % (key, n))
    gap = find_sec(secs, '研究空白')
    gaps = [ln for ln in gap.splitlines() if ln.strip().startswith(('-', '*'))]
    if not 2 <= len(gaps) <= 3:
        problems.append('“研究空白与潜在方向”写 2 到 3 条，现在是 %d 条' % len(gaps))
    for ln in gaps:
        if '推断' not in ln:
            problems.append('空白这一条没有标“推断”：%s' % ln[:40])
    if not (os.path.isfile(os.path.join(d, 'hotspots.json'))):
        problems.append('还没有运行 hotspots')
    if not (os.path.isfile(os.path.join(d, 'stats.json'))):
        problems.append('还没有运行 stats')
    if not glob.glob(os.path.join(d, 'gapcheck-*.json')):
        problems.append('还没有运行 gapcheck：每条空白都要先检索核实')
    size = len(text.encode('utf-8'))
    parts = len(lit.split_message(text))
    for p in problems:
        print('[check] 问题：' + p)
    for w in warns:
        print('[check] 提醒：' + w)
    print('[check] %s。全文 %d 字节，推微信是 %d 条。' % ('不通过，共 %d 个问题' % len(problems) if problems else '通过', size, parts))
    common.out({'ok': not problems, 'problems': problems, 'warnings': warns, 'bytes': size, 'parts': parts})
    return 0 if not problems else 3


def cmd_finish(a):
    d = find_week(a)
    m, pool, sc = meta(d), {p['i']: p for p in papers(d)}, scores(d)
    path = os.path.expanduser(a.issue)
    week = m.get('end') or os.path.basename(d)
    ledger_path = str(data_root() / 'tags.jsonl')
    ledger = [r for r in lit.read_jsonl(ledger_path) if not (sc and r.get('week') == week)]      # 有本周打分才替换这一周的记录
    added = 0
    for s in sc:
        if s['rel'] >= 2 and s['i'] in pool:
            p = pool[s['i']]
            ledger.append({'week': week, 'i': s['i'], 'id': p['id'], 'title': p['title'], 'pool': p['pool'], 'venue': p['venue'],
                           'kind': p['kind'], 'type': s['kind'], 'topic': s['topic'], 'tags': s['tags']})
            added += 1
    lit.write_jsonl(ledger_path, ledger)
    final = archive_file(week, common.load_config(a.config))
    with open(path, encoding='utf-8') as f, open(final, 'w', encoding='utf-8') as g:
        g.write(f.read())
    print('[finish] 已归档到 %s；标签表记了本周 %d 篇（累计 %d 期）。' % (final, added, len({r['week'] for r in ledger})))
    common.out({'ok': True, 'file': final, 'tagged': added, 'weeks': len({r['week'] for r in ledger})})
    return 0


def cmd_push(a):
    d = find_week(a)
    m = meta(d)
    path = os.path.expanduser(a.issue)
    if not os.path.isfile(path):
        common.out({'ok': False, 'error': '周报文件不存在', 'issue': path})
        return 2
    with open(path, encoding='utf-8') as f:
        text = f.read()
    title = '领域周报 %s 至 %s' % ((m.get('start') or '')[5:], (m.get('end') or '')[5:])
    res = lit.send(text, title, secrets_file=a.secrets_file or (common.load_config(a.config).get('push') or {}).get('secrets_file'),
                   dry=a.dry_run, result_json=os.path.join(d, 'push-result.json'))
    if res.get('ok') and not res.get('dry_run'):
        with open(os.path.join(d, 'pushed.txt'), 'w', encoding='utf-8') as f:
            f.write(time.strftime('%Y-%m-%dT%H:%M:%S') + '\n' + title + '\n')
    common.out(res)
    return 0 if res.get('ok') else 1


def main():
    # --week / --week-dir 写在子命令前后都行：先解析到的值不会被后面的默认值盖掉。
    def shared_of(default):      # 主解析器和子解析器各要一份：共用同一个参数对象的话，子解析器的默认值会盖掉子命令前面给的值
        p = argparse.ArgumentParser(add_help=False)
        p.add_argument('--config', default=default, help='配置文件（默认是仓库根目录的 config.yaml）；写在子命令前后都行')
        p.add_argument('--week', default=default, help='窗口最后一天（YYYY-MM-DD），默认昨天')
        p.add_argument('--week-dir', default=default, help='直接指定工作目录')
        return p

    shared_main, shared_sub = shared_of(None), shared_of(argparse.SUPPRESS)
    ap = argparse.ArgumentParser(description='领域进展周报的数据脚本', parents=[shared_main])
    sub = ap.add_subparsers(dest='cmd', required=True, parser_class=lambda **kw: argparse.ArgumentParser(**dict(kw, parents=[shared_sub])))
    p = sub.add_parser('start', help='算出窗口和工作目录')
    p.set_defaults(fn=cmd_start)
    p = sub.add_parser('collect', help='按配置的关键词组检索（含各组指定的期刊和预印本）')
    p.add_argument('--max-per-group', type=int, default=1500)
    p.set_defaults(fn=cmd_collect)
    p = sub.add_parser('batch', help='列出第 K 批的摘要，供打分')
    p.add_argument('--n', type=int, required=True)
    p.add_argument('--size', type=int)
    p.add_argument('--abstract', type=int, default=1400)
    p.set_defaults(fn=cmd_batch)
    p = sub.add_parser('score', help='并入一批打分')
    p.add_argument('--file', required=True)
    p.set_defaults(fn=cmd_score)
    p = sub.add_parser('shortlist', help='按分数和“每个方向最多 2 篇”挑出候选')
    p.add_argument('--top', type=int, default=14)
    p.add_argument('--per-pool', type=int, default=2)
    p.add_argument('--allow-partial', action='store_true', help='还有没打分的也照样挑')
    p.set_defaults(fn=cmd_shortlist)
    p = sub.add_parser('picks', help='登记最终选的 5 篇和值得一看')
    p.add_argument('--file', required=True, help='{"picks":[{"i":序号,"reason":"为什么入选"}],"also":[{"i":序号,"note":"一句话"}]}')
    p.add_argument('--top', type=int, default=5)
    p.add_argument('--also', type=int, default=5)
    p.add_argument('--per-pool', type=int, default=2)
    p.set_defaults(fn=cmd_picks)
    p = sub.add_parser('fulltext', help='给入选的一篇取全文（Europe PMC 开放获取的全文）')
    p.add_argument('--i', type=int, required=True)
    p.add_argument('--max-chars', type=int, default=90000)
    p.set_defaults(fn=cmd_fulltext)
    p = sub.add_parser('overview', help='给出“本周概览”现成的两三行')
    p.set_defaults(fn=cmd_overview)
    p = sub.add_parser('stats', help='标签逐周统计')
    p.add_argument('--weeks', type=int, default=8)
    p.add_argument('--min-count', type=int, default=2)
    p.add_argument('--show', type=int, default=14)
    p.set_defaults(fn=cmd_stats)
    p = sub.add_parser('hotspots', help='登记本周的热点，并由脚本数篇数')
    p.add_argument('--file', required=True, help='{"items":[{"name":"热点名","i":[序号,…]}]}')
    p.add_argument('--min-papers', type=int, default=3)
    p.add_argument('--loose', action='store_true', help='只提醒，不拦')
    p.set_defaults(fn=cmd_hotspots)
    p = sub.add_parser('gapcheck', help='核实一条研究空白：检索式的命中数和前几篇')
    p.add_argument('--query', required=True, help='Europe PMC 检索式，每个词都限定字段，如 (TITLE:clock OR ABSTRACT:clock) AND (TITLE:aging OR ABSTRACT:aging)')
    p.add_argument('--years', type=int, default=3, help='只看最近几年，0 表示不限')
    p.add_argument('--out', help='结果存成文件（gapcheck-1.json …），check 会用')
    p.set_defaults(fn=cmd_gapcheck)
    p = sub.add_parser('check', help='核对周报')
    p.add_argument('--issue', required=True)
    p.set_defaults(fn=cmd_check)
    p = sub.add_parser('finish', help='归档周报，把本周的标签记进标签表')
    p.add_argument('--issue', required=True)
    p.set_defaults(fn=cmd_finish)
    p = sub.add_parser('push', help='推微信')
    p.add_argument('--issue', required=True)
    p.add_argument('--dry-run', action='store_true')
    p.add_argument('--secrets-file')
    p.set_defaults(fn=cmd_push)
    a = ap.parse_args()
    return a.fn(a)


if __name__ == '__main__':
    sys.exit(main())
