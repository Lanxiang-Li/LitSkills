"""线索池：日报里和这个课题相关的文献先收进来，精读了才进总表。

线索池是课题文件夹里的两个文件：线索池.jsonl（脚本读写）和 线索池.md（给人看，由前者生成，不要手工改行）。

  leads.py sync [--wait-minutes 60]          日报出完后：把日报里映射到课题的主题下的候选并入线索池
  leads.py backfill --project 课题           （只对另装的 academic-digest）把它状态库里已有的候选补进线索池
  leads.py enrich --project 课题             给缺摘要的线索补摘要
  leads.py list --project 课题 [--status 未判定] [--offset 0 --limit 12]   分页列出，周总结判定时用
  leads.py judge --project 课题 --file 判定.txt     批量改状态（待读 / 不相关）；一行一条“L001 待读 理由”，也接受 JSON
  leads.py recommend --project 课题 --file 推荐.txt  记下本周的推荐语；一行一条“L001 为什么值得读”
  leads.py mark-read --project 课题 --paper 论文文件夹  精读完一篇后把它标成“已精读”
  leads.py set --project 课题 --id 编号 --status 状态  改一条的状态

状态四种：未判定（新进来，等周总结判定）、待读（判定为相关）、已精读、不相关。

日报从哪里来，看 config.yaml 的 leads.source：
  daily   本仓库的日报技能 paper-daily，每期在 <仓库>/data/daily/<日期>/；
  digest  另装的 academic-digest 日报仓库（leads.digest_repo）。它的 out/ 每天覆盖，所以这里每天跟在它后面
          拉一次，存档到 <仓库>/archive/digest/<日期>/。
两种情况下每期都是同样三个文件：candidates.json、selection.json、digest.md。

标准库 + PyYAML。输出：给人看的几行，最后一行 JSON。
"""
import argparse
import datetime as _dt
import glob
import json
import os
import re
import shutil
import sqlite3
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / '_shared'))
import lit  # noqa: E402
common = lit.common

STATUSES = ('未判定', '待读', '已精读', '不相关')
ARCHIVE_FILES = ('candidates.json', 'selection.json', 'digest.md')
DEFAULT_TITLE_TERMS = []       # 默认不排除任何词；要排除的在 config.yaml 的 leads.exclude_title_terms 里写
DEFAULT_EXCLUDE = []
PREPRINT_SOURCES = ('biorxiv', 'medrxiv', 'researchsquare', 'arxiv', 'ppr')


def norm(s):
    return ''.join(ch.translate(common.PUNCT).lower() for ch in str(s or '') if not ch.isspace())


def today():
    return _dt.date.today().isoformat()


def leads_cfg(cfg):
    """(leads 配置, 主题到课题的映射, (题目里的排除词, 题目或摘要里的排除词), 日报来源, 每期日报所在的目录)。"""
    lc = cfg.get('leads') or {}
    groups = lc.get('groups') or {}
    title_terms = [str(x) for x in (lc.get('exclude_title_terms') or [])]
    anywhere = [str(x) for x in (lc.get('exclude_terms') or [])]
    source = str(lc.get('source') or ('digest' if lc.get('digest_repo') else 'daily')).lower()
    if source == 'digest':
        root = os.path.join(lit.ROOT, 'archive', 'digest')
    else:
        source, root = 'daily', str(Path(lit.ROOT) / 'data' / 'daily')
    return lc, groups, (title_terms, anywhere), source, root


def issue_dirs(root):
    """每期日报一个以日期命名的文件夹，按日期排序。"""
    return sorted(d for d in glob.glob(os.path.join(root, '*')) if os.path.isdir(d)) if os.path.isdir(root) else []


def issue_ready(d, min_age=180):
    """这一期日报算不算出完了：已经推送过；或者正文写好且几分钟没再变动（推送失败时也能并进线索池）。"""
    if os.path.isfile(os.path.join(d, 'pushed.txt')):
        return True
    f = os.path.join(d, 'digest.md')
    if not os.path.isfile(f):
        return False
    try:
        return time.time() - os.path.getmtime(f) >= min_age
    except OSError:
        return False


def pool_path(p):
    return os.path.join(p, '线索池.jsonl')


def load(p):
    """读线索池。早先没有短编号的条目在这里补上 L001、L002…（按进入顺序，固定不变）。"""
    rows = lit.read_jsonl(pool_path(p))
    changed = False
    for e in rows:
        if not e.get('code'):
            e['code'] = next_code(rows)
            changed = True
    if changed:
        lit.write_jsonl(pool_path(p), rows)
    return rows


def project_name(p):
    meta, _ = common.read_frontmatter(os.path.join(p, '课题.md'))
    return meta.get('name') or os.path.basename(p.rstrip('/'))


def save(p, rows):
    lit.write_jsonl(pool_path(p), rows)
    write_md(p, rows)


def cell(s, n=110):
    return lit.clip(s, n).replace('|', '／')


def write_md(p, rows):
    by = {s: [] for s in STATUSES}
    for e in rows:
        by.setdefault(e.get('status') or '未判定', []).append(e)
    order = lambda e: (e.get('recommended_at') or '', e.get('seen') or '', e.get('date') or '')
    lines = ['# 线索池：%s' % project_name(p), '',
             '> 日报里和这个课题相关的文献，由 leads.py 维护，请不要手工改行。',
             '> 状态：**待读** 周总结判定为相关，值得读；**未判定** 新进来的，等周日 20:00 的周总结判定；'
             '**已精读** 已在 `papers/` 和 `文献总表.md` 里；**不相关** 不用再管。',
             '> 想改状态或现在就精读，直接说：“线索池里 L012 不相关”“精读 L012”。', '',
             '共 %d 条：待读 %d、未判定 %d、已精读 %d、不相关 %d（更新于 %s）。' % (
                 len(rows), len(by['待读']), len(by['未判定']), len(by['已精读']), len(by['不相关']), today()), '']
    todo = sorted(by['待读'], key=order, reverse=True)
    lines += ['## 待读（%d 条）' % len(todo), '']
    if todo:
        lines += ['| 编号 首次见到 | 标题 | 来源 | 周总结的推荐语 | 日报里的介绍 |', '|---|---|---|---|---|']
        for e in todo:
            lines.append('| %s %s | %s | %s | %s | %s |' % (
                e.get('code') or '', (e.get('seen') or '')[5:], link(e), cell(e.get('venue'), 24), cell(e.get('recommend'), 90) or cell(e.get('reason'), 90),
                cell(summary_of(e), 90)))
        lines.append('')
    else:
        lines += ['（暂无。周总结会把判定为相关的放进来。）', '']
    wait = sorted(by['未判定'], key=order, reverse=True)
    lines += ['## 未判定（%d 条，周日 20:00 判定）' % len(wait), '']
    if wait:
        lines += ['| 编号 首次见到 | 标题 | 来源 | 日报里的介绍 |', '|---|---|---|---|']
        for e in wait[:200]:
            lines.append('| %s %s | %s | %s | %s |' % (e.get('code') or '', (e.get('seen') or '')[5:], link(e), cell(e.get('venue'), 24),
                                                  cell(summary_of(e), 90)))
        lines.append('')
    done = sorted(by['已精读'], key=order, reverse=True)
    lines += ['## 已精读（%d 条）' % len(done), ''] + ['- %s → #%s %s（%s 精读）' % (e.get('code') or '', e.get('paper') or '?', link(e), e.get('read_at') or '?') for e in done] + ['']
    no = sorted(by['不相关'], key=order, reverse=True)
    lines += ['## 不相关（%d 条）' % len(no), ''] + ['- %s' % e.get('title') for e in no[:300]] + ['']
    with open(os.path.join(p, '线索池.md'), 'w', encoding='utf-8') as f:
        f.write('\n'.join(lines).rstrip() + '\n')


def link(e):
    t = cell(e.get('title'), 110)
    return '[%s](%s)' % (t, e.get('url')) if e.get('url') else t


def summary_of(e):
    """日报里那段介绍的摘要部分。没有留存时说明原因（补录的、或日报没推送这篇）。"""
    m = re.search(r'摘要[:：]\s*(.+?)(?=\s‖|$)', e.get('digest') or '', re.S)
    if m:
        return lit.clip(m.group(1), 300)
    return '' if e.get('digest') else ('（补录：当时的日报介绍没有留存）' if e.get('origin') == 'backfill' and e.get('pushed')
                                        else '（日报没有推送这篇）' if not e.get('pushed') else '（日报里只有一行）')


def next_code(rows):
    n = 0
    for e in rows:
        m = re.match(r'^L(\d+)$', str(e.get('code') or ''))
        if m:
            n = max(n, int(m.group(1)))
    return 'L%03d' % (n + 1)


def upsert(rows, entries):
    """按编号（或 DOI）合并。已有的条目只补日报相关字段，不动状态。返回 (新增数, 更新数)。"""
    index = {}
    for i, e in enumerate(rows):
        if e.get('id'):
            index[e['id'].lower()] = i
        if e.get('doi'):
            index['doi:' + str(e['doi']).lower()] = i
    added = updated = 0
    for n in entries:
        keys = [k.lower() for k in (n.get('id'), 'doi:' + n['doi'] if n.get('doi') else None) if k]
        i = next((index[k] for k in keys if k in index), None)
        if i is None:
            n['code'] = next_code(rows)
            rows.append(n)
            for k in keys:
                index[k] = len(rows) - 1
            added += 1
            continue
        e = rows[i]
        changed = False
        for k in ('title', 'venue', 'url', 'date', 'pmid'):
            if n.get(k) and not e.get(k):
                e[k] = n[k]
                changed = True
        if n.get('abstract') and n['abstract'] != e.get('abstract'):
            e['abstract'] = n['abstract']
            changed = True
        for k in ('pushed', 'section', 'digest', 'group', 'seen'):
            if n.get(k) is not None and n.get(k) != e.get(k) and not (k == 'pushed' and not n[k]):
                e[k] = n[k]
                changed = True
        updated += int(changed)
    return added, updated


def digest_blocks(md):
    """把日报正文拆成“每篇一段”：{规范化题名: 文字}。必读是“### 序号. 题名”加几行条目，速览是一行“- **题名** — …”。"""
    out, cur, buf = {}, None, []

    def flush():
        if cur:
            out.setdefault(cur, '\n'.join(buf).strip())
    for ln in md.splitlines():
        if ln.startswith('#'):
            flush()
            m = re.match(r'^#{3,}\s*\d+[.、)]\s*(.+)$', ln)
            cur, buf = (norm(m.group(1)), []) if m else (None, [])
        elif cur:
            buf.append(ln)
        else:
            m = re.match(r'^\s*[-*]\s+\*\*(.+?)\*\*\s*[—–-]\s*(.*)$', ln)
            if m:
                out.setdefault(norm(m.group(1)), ln.strip())
    flush()
    return out


def digest_text(blocks, title):
    """从日报里找出这篇的介绍，抽“摘要 / 研究流程 / 亮点及创新点”，拼成一段。"""
    n = norm(title)
    text = ''
    if n:
        for k, v in blocks.items():
            if k[:50] == n[:50] or (len(n) > 40 and k[:40] == n[:40]):
                text = v
                break
    if not text:
        return ''
    one = '\n' not in text
    parts = []
    m = (re.search(r'[·|]\s*摘要[:：]\s*(.+?)(?=\s·\s|$)', text, re.S) if one
         else re.search(r'^\s*-\s*摘要[:：]\s*(.+)$', text, re.M))
    if m:
        parts.append('摘要：' + lit.clip(m.group(1), 500))
    for name in ('研究流程', '亮点及创新点', '亮点'):
        m = re.search(r'%s[:：]\s*(.+?)(?=\n|\s·\s|$)' % name, text, re.S)
        if m:
            parts.append('%s：%s' % (name, lit.clip(m.group(1), 200)))
            break
    return ' ‖ '.join(parts)


def _has(text, term):
    """英文词按整词匹配（否则 crop 会命中 macropHAGE 里的 crop，plant 会命中 transplant）；中文词按连续字符匹配。"""
    if re.match(r'^[\x00-\x7f]+$', term):
        return re.search(r'(?<![a-z])%s(?![a-z])' % re.escape(term.lower()), text) is not None
    return term.lower() in text


def excluded(e, terms):
    """(题目里的通用词, 题目或摘要里的专门词)。通用词只看题目：摘要里写“某某植物提取物”的衰老论文不该被这条规则带走。"""
    title, anywhere = terms
    t = (e.get('title') or '').lower()
    both = t + ' ' + (e.get('abstract') or '').lower()
    return [x for x in title if _has(t, x)] + [x for x in anywhere if _has(both, x)]


def resolve_project(a, cfg):
    return lit.find_project(a.project, cfg) if a.project else None


def cmd_sync(a):
    cfg = common.load_config(a.config)
    lc, mapping, terms, source, root = leads_cfg(cfg)
    if source == 'daily':
        return sync_daily(a, cfg, root)
    repo = os.path.expanduser(a.digest_repo or lc.get('digest_repo') or '')
    if not repo or not os.path.isdir(repo):
        common.out({'ok': False, 'error': '日报仓库不存在', 'digest_repo': repo})
        return 2
    db = os.path.join(repo, 'state', 'academic-digest.sqlite3')
    waited, state = 0, {}
    if a.wait_minutes > 0:
        while waited < a.wait_minutes * 60:
            state = lit.digest_runs_finished_today(db) or {}
            runs = state.get('runs_today') or []
            if any((r.get('pushed_count') or 0) > 0 or (r.get('selected_count') or 0) > 0 for r in runs):
                break
            if not runs and waited >= a.give_after_minutes * 60:
                print('[leads] 等了 %d 分钟，日报今天还没有运行；什么都不做。' % (waited // 60))
                common.out({'ok': True, 'skipped': 'digest_not_run_today', 'waited_seconds': waited})
                return 0
            time.sleep(30)
            waited += 30
    cands = lit.read_json(os.path.join(repo, 'out', 'candidates.json')) or {}
    date = cands.get('date') or str(cands.get('generated_at') or '')[:10]
    if not date or not cands.get('papers'):
        common.out({'ok': False, 'error': '日报的 candidates.json 读不到或没有日期', 'digest_repo': repo})
        return 2
    dest = Path(lit.ROOT) / 'archive' / 'digest' / date
    dest.mkdir(parents=True, exist_ok=True)
    copied = []
    for fn in ARCHIVE_FILES:
        src = os.path.join(repo, 'out', fn)
        if os.path.isfile(src):
            shutil.copy2(src, str(dest / fn))
            copied.append(fn)
    added, updated, issues = import_archive(cfg)
    print('[leads] 已存档日报 %s（%s）；等待 %d 秒。线索池新增 %d 条、更新 %d 条（已处理的日期 %s）。' % (
        date, '、'.join(copied), waited, added, updated, '、'.join(issues[-3:])))
    common.out({'ok': True, 'source': 'digest', 'date': date, 'archived': copied, 'added': added, 'updated': updated,
                'waited_seconds': waited, 'issues': len(issues)})
    return 0


def sync_daily(a, cfg, root):
    """本仓库的日报：每期已经在 data/daily/<日期>/ 里，不用再存档，等它出完就直接并入。"""
    today = _dt.date.today().isoformat()
    d = os.path.join(root, today)
    waited = 0
    while not issue_ready(d):
        if waited >= (a.wait_minutes or 0) * 60:
            print('[leads] 等了 %d 秒，今天的日报还没有出完（%s 里还没有 digest.md）；什么都不做。' % (waited, d))
            common.out({'ok': True, 'skipped': 'daily_issue_not_ready', 'waited_seconds': waited, 'issue': d})
            return 0
        time.sleep(30)
        waited += 30
    added, updated, issues = import_archive(cfg)
    print('[leads] 今天（%s）的日报已出完；等待 %d 秒。线索池新增 %d 条、更新 %d 条（日报共 %d 期）。' % (today, waited, added, updated, len(issues)))
    common.out({'ok': True, 'source': 'daily', 'date': today, 'added': added, 'updated': updated, 'waited_seconds': waited, 'issues': len(issues)})
    return 0


def import_archive(cfg, project=None):
    """把每期日报里映射到课题的主题下的候选并入线索池（重复运行是安全的）。每期日报是一个日期文件夹。"""
    lc, mapping, terms, source, root = leads_cfg(cfg)
    if not mapping:
        return 0, 0, []
    issues = issue_dirs(root)
    entries = {}
    for d in issues:
        cands = lit.read_json(os.path.join(d, 'candidates.json')) or {}
        sel = {p.get('id'): p for p in ((lit.read_json(os.path.join(d, 'selection.json')) or {}).get('papers') or [])}
        blocks = {}
        if os.path.isfile(os.path.join(d, 'digest.md')):
            with open(os.path.join(d, 'digest.md'), encoding='utf-8') as f:
                blocks = digest_blocks(f.read())
        for c in cands.get('papers') or []:
            name = mapping.get(c.get('group') or '')
            if not name:
                continue
            doi = (c.get('doi') or '').lower()
            pid = c.get('id') or ('doi:' + doi if doi else '')
            if not pid:
                continue
            s = sel.get(pid) or {}
            entry = {'id': pid, 'doi': doi, 'pmid': c.get('pmid') or '', 'title': c.get('title') or '', 'venue': c.get('venue') or '',
                     'date': c.get('date') or '', 'seen': cands.get('date') or os.path.basename(d), 'group': c.get('group'),
                     'url': c.get('url') or ('https://doi.org/' + doi if doi else ''), 'abstract': c.get('abstract') or '',
                     'digest': digest_text(blocks, c.get('title')), 'digest_tags': c.get('tags') or [],
                     'kind': 'preprint' if str(c.get('source') or '').lower() in PREPRINT_SOURCES else 'article',
                     'pushed': pid in sel, 'section': s.get('section') or '', 'origin': 'digest',
                     'status': '未判定', 'paper': None, 'reason': '', 'recommend': '', 'recommended_at': None, 'read_at': None}
            hit = excluded(entry, terms)
            if hit:
                entry.update({'status': '不相关', 'reason': '规则：题目或摘要里有 %s' % '、'.join(hit[:3]), 'rule': True})
            entries.setdefault(name, []).append(entry)
    added = updated = 0
    for name, ents in entries.items():
        if project and name != project_name(project):
            continue
        p = next((x['path'] for x in lit.projects(cfg) if x['name'] == name), None)
        if not p or not os.path.isdir(p):
            print('[leads] 配置里的课题“%s”在 config.yaml 的 projects 里找不到，跳过 %d 条。' % (name, len(ents)))
            continue
        rows = load(p)
        for e in rows:                      # 规则改过之后，按规则判过的条目重新判一遍
            if e.get('rule'):
                hit = excluded(e, terms)
                if hit:
                    e.update({'status': '不相关', 'reason': '规则：题目或摘要里有 %s' % '、'.join(hit[:3])})
                elif e.get('status') == '不相关':
                    e.update({'status': '未判定', 'reason': ''})
                e['rule'] = bool(hit)
        ad, up = upsert(rows, ents)
        save(p, rows)
        added, updated = added + ad, updated + up
    return added, updated, [os.path.basename(d) for d in issues]


def cmd_backfill(a):
    cfg = common.load_config(a.config)
    lc, mapping, terms, source, root = leads_cfg(cfg)
    p = resolve_project(a, cfg)
    repo = os.path.expanduser(a.digest_repo or lc.get('digest_repo') or '')
    db = os.path.join(repo, 'state', 'academic-digest.sqlite3')
    if source != 'digest' or not repo:
        common.out({'ok': False, 'error': 'backfill 只在 leads.source 为 digest（另装的 academic-digest）时有用'})
        return 2
    if not p or not os.path.isfile(db):
        common.out({'ok': False, 'error': '课题或日报状态库不存在', 'project': a.project, 'db': db})
        return 2
    want = {g for g, n in mapping.items() if n == p['name']}
    con = sqlite3.connect('file:%s?mode=ro' % db, uri=True, timeout=10)
    try:
        pushes = {r[0]: r[1] for r in con.execute('SELECT item_id, MIN(digest_date) FROM pushes GROUP BY item_id')}
        papers = con.execute('SELECT id, doi, pmid, title, source, group_name, first_seen FROM papers').fetchall()
    finally:
        con.close()
    rows = load(p['path'])
    have = {str(e.get('id')).lower() for e in rows} | {'doi:' + str(e.get('doi')).lower() for e in rows if e.get('doi')}
    ents = []
    for pid, doi, pmid, title, source, group, first_seen in papers:
        if group not in want or str(pid).lower() in have:
            continue
        doi = (doi or '').lower()
        ents.append({'id': pid, 'doi': doi, 'pmid': pmid or '', 'title': title or '', 'venue': '', 'date': '',
                     'seen': str(first_seen)[:10], 'group': group, 'url': 'https://doi.org/' + doi if doi else '',
                     'abstract': '', 'digest': '', 'digest_tags': [], 'pushed': pid in pushes, 'section': '',
                     'push_date': pushes.get(pid, ''), 'origin': 'backfill', 'kind': 'article', 'status': '未判定', 'paper': None,
                     'reason': '', 'recommend': '', 'recommended_at': None, 'read_at': None})
    found = lit.epmc_by_ids([e['id'] for e in ents if e['id'].startswith(('doi:', 'pmid:'))])
    for e in ents:
        f = found.get(e['id']) or (found.get('doi:' + e['doi']) if e['doi'] else None)
        if f:
            e.update({'abstract': f['abstract'], 'venue': f['venue'], 'date': f['date'], 'url': f['url'] if f['kind'] == 'preprint' else e['url'],
                      'kind': f['kind']})
        hit = excluded(e, terms)
        if hit:
            e.update({'status': '不相关', 'reason': '规则：题目或摘要里有 %s' % '、'.join(hit[:3]), 'rule': True})
    added, updated = upsert(rows, ents)
    save(p['path'], rows)
    missing = sum(1 for e in ents if not e['abstract'])
    print('[leads] 补录：新增 %d 条、更新 %d 条；其中 %d 条没取到摘要。线索池现有 %d 条。' % (added, updated, missing, len(rows)))
    common.out({'ok': True, 'added': added, 'updated': updated, 'no_abstract': missing, 'total': len(rows)})
    return 0


def cmd_enrich(a):
    cfg = common.load_config(a.config)
    p = resolve_project(a, cfg)
    if not p:
        return no_project(a)
    rows = load(p['path'])
    todo = [e for e in rows if not e.get('abstract') and str(e.get('id')).startswith(('doi:', 'pmid:'))][:a.limit]
    found = lit.epmc_by_ids([e['id'] for e in todo])
    n = 0
    for e in todo:
        f = found.get(e['id']) or (found.get('doi:' + str(e.get('doi')).lower()) if e.get('doi') else None)
        if f:
            e.update({'abstract': f['abstract'] or e.get('abstract'), 'venue': f['venue'] or e.get('venue'),
                      'date': f['date'] or e.get('date'), 'url': e['url'] or f['url']})
            n += 1
    save(p['path'], rows)
    print('[leads] 补了 %d 条摘要（共有 %d 条缺摘要）。' % (n, len(todo)))
    common.out({'ok': True, 'enriched': n, 'tried': len(todo)})
    return 0


def cmd_list(a):
    cfg = common.load_config(a.config)
    p = resolve_project(a, cfg)
    if not p:
        return no_project(a)
    rows = load(p['path'])
    want = [s for s in re.split(r'[,，]', a.status or '') if s] or list(STATUSES)
    sel = [e for e in rows if e.get('status') in want]
    if a.since:
        sel = [e for e in sel if (e.get('seen') or '') >= a.since]
    order = {'待读': 0, '未判定': 1, '已精读': 2, '不相关': 3}
    sel.sort(key=lambda e: (e.get('seen') or '', e.get('date') or ''), reverse=True)
    sel.sort(key=lambda e: order.get(e.get('status'), 9))
    page = sel[a.offset:a.offset + a.limit]
    left = len(sel) - a.offset - len(page)
    print('[leads] %s：共 %d 条，列第 %d–%d 条，这页之后还有 %d 条。' % ('、'.join(want), len(sel), a.offset + 1, a.offset + len(page), left))
    for k, e in enumerate(page, a.offset + 1):
        print('%d. [%s] %s%s ｜%s｜%s｜首次见到 %s%s' % (k, e.get('code') or '-', '[已推送过] ' if e.get('pushed') else '', e.get('title'),
                                                e.get('venue') or '来源未知', '预印本' if e.get('kind') == 'preprint' else '期刊论文', e.get('seen'),
                                                ('｜推荐语：' + e['recommend']) if e.get('recommend') else ''))
        if e.get('digest'):
            print('   日报：%s' % lit.clip(e['digest'], 300))
        if a.abstract and e.get('abstract'):
            print('   摘要：%s' % lit.clip(e['abstract'], a.abstract))
    common.out({'ok': True, 'project': p['path'], 'total': len(sel), 'offset': a.offset, 'count': len(page), 'has_more': left > 0,
                'codes': [e.get('code') for e in page]})
    return 0


def read_items(path):
    """判定 / 推荐文件两种写法都行：
    JSON：{"items": [{"code": "L001", …} 或 {"id": "doi:…", …}]}；
    纯文本：一行一条，“L001 待读 一句话理由”“L002 不相关 理由”（给 judge）；“L003 为什么值得读”（给 recommend，整行都是推荐语）。"""
    full = os.path.expanduser(path)
    if not os.path.isfile(full):
        raise ValueError('文件不存在：%s' % full)
    with open(full, encoding='utf-8') as f:
        raw = f.read()
    try:
        data = json.loads(raw)
    except ValueError:
        items = []
        for ln in raw.splitlines():
            ln = ln.strip().lstrip('-*').strip()
            m = re.match(r'^(L\d+|[a-z]+:\S+?)[\s|,，;；]+(.*)$', ln)
            if not m:
                continue
            key, rest = m.group(1), m.group(2).strip()
            item = {'code': key} if key.startswith('L') else {'id': key}
            head, _, tail = rest.partition(' ')
            if head in ('待读', '不相关', '未判定'):
                item.update({'status': head, 'reason': tail.strip()})
            else:
                item['note'] = rest
            items.append(item)
        return items
    items = data.get('items') if isinstance(data, dict) else data
    if not isinstance(items, list):
        raise ValueError('文件里应有 {"items": [...]} 或直接是一个列表')
    return [x for x in items if isinstance(x, dict)]


def cmd_judge(a):
    cfg = common.load_config(a.config)
    p = resolve_project(a, cfg)
    if not p:
        return no_project(a)
    try:
        items = read_items(a.file)
    except ValueError as e:
        common.out({'ok': False, 'error': str(e)})
        return 2
    rows = load(p['path'])
    index = {}
    for i, e in enumerate(rows):
        if e.get('id'):
            index[str(e['id']).lower()] = i
        if e.get('doi'):
            index['doi:' + str(e['doi']).lower()] = i
        if e.get('code'):
            index[str(e['code']).lower()] = i
    done, unknown, bad = 0, [], []
    for x in items:
        key = str(x.get('code') or x.get('id') or '').strip()
        i = index.get(key.lower())
        st = str(x.get('status') or '').strip()
        if i is None:
            unknown.append(x.get('id'))
        elif st not in ('待读', '不相关', '未判定'):
            bad.append({'id': x.get('id'), 'status': st})
        else:
            rows[i]['status'] = st
            rows[i]['reason'] = str(x.get('reason') or '')[:300]
            rows[i]['rule'] = False
            if st != '待读':                      # 改判成待读以外的状态，推荐语和推荐日期一并清掉
                rows[i]['recommend'] = ''
                rows[i]['recommended_at'] = None
            done += 1
    save(p['path'], rows)
    by = {s: sum(1 for e in rows if e.get('status') == s) for s in STATUSES}
    print('[leads] 改了 %d 条；线索池现在：待读 %d、未判定 %d、已精读 %d、不相关 %d。' % (done, by['待读'], by['未判定'], by['已精读'], by['不相关']))
    common.out({'ok': not unknown and not bad, 'changed': done, 'unknown_ids': unknown[:20], 'bad_status': bad[:20], 'counts': by})
    return 0 if not unknown and not bad else 3


def cmd_recommend(a):
    cfg = common.load_config(a.config)
    p = resolve_project(a, cfg)
    if not p:
        return no_project(a)
    try:
        items = read_items(a.file)
    except ValueError as e:
        common.out({'ok': False, 'error': str(e)})
        return 2
    rows = load(p['path'])
    index = {str(e.get('id')).lower(): i for i, e in enumerate(rows)}
    index.update({str(e.get('code')).lower(): i for i, e in enumerate(rows) if e.get('code')})
    done, unknown, not_todo = 0, [], []
    for x in items:
        i = index.get(str(x.get('code') or x.get('id') or '').strip().lower())
        if i is None:
            unknown.append(x.get('id'))
        elif rows[i].get('status') != '待读':
            not_todo.append(x.get('id'))
        else:
            rows[i]['recommend'] = str(x.get('note') or x.get('reason') or '')[:200]
            rows[i]['recommended_at'] = today()
            done += 1
    save(p['path'], rows)
    print('[leads] 记下了 %d 条推荐语。' % done)
    common.out({'ok': not unknown, 'recommended': done, 'unknown_ids': unknown[:20], 'not_in_待读': not_todo[:20]})
    return 0 if not unknown else 3


def cmd_mark_read(a):
    cfg = common.load_config(a.config)
    p = resolve_project(a, cfg)
    if not p:
        return no_project(a)
    do, title, pid = [a.doi], a.title, a.id
    if a.paper:
        meta = lit.read_json(os.path.join(a.paper, 'meta.json')) or {}
        note = os.path.join(a.paper, '精读.md')
        nmeta = common.read_frontmatter(note)[0] if os.path.isfile(note) else {}
        do = [meta.get('doi'), meta.get('published_doi'), meta.get('preprint_doi'), nmeta.get('doi'), a.doi]
        title, pid = nmeta.get('title') or meta.get('title') or a.title, os.path.basename(a.paper.rstrip('/'))[:3]
    rows = load(p['path'])
    dois = {('doi:' + str(d).lower()) for d in do if d}
    hit = None
    for e in rows:
        if ('doi:' + str(e.get('doi')).lower()) in dois or (title and norm(title) and norm(title)[:50] == norm(e.get('title'))[:50]):
            hit = e
            break
    if not hit:
        print('[leads] 这篇不在线索池里，不用改。')
        common.out({'ok': True, 'found': False, 'project': p['path']})
        return 0
    hit.update({'status': '已精读', 'paper': pid, 'read_at': today()})
    save(p['path'], rows)
    print('[leads] 线索池里的《%s》已标成“已精读”（#%s）。' % (lit.clip(hit.get('title'), 60), pid))
    common.out({'ok': True, 'found': True, 'id': hit.get('id'), 'paper': pid})
    return 0


def cmd_set(a):
    cfg = common.load_config(a.config)
    p = resolve_project(a, cfg)
    if not p:
        return no_project(a)
    if a.status not in ('未判定', '待读', '不相关'):
        common.out({'ok': False, 'error': '只能改成 未判定 / 待读 / 不相关；已精读请用 mark-read'})
        return 2
    rows = load(p['path'])
    n = norm(a.id)
    hit = next((e for e in rows if str(e.get('id')).lower() == a.id.lower() or str(e.get('code') or '').lower() == a.id.lower()
                 or (n and n in norm(e.get('title')))), None)
    if not hit:
        common.out({'ok': False, 'error': '线索池里没有这一条', 'id': a.id})
        return 3
    hit['status'] = a.status
    hit['reason'] = a.reason or ''
    hit['rule'] = False
    if a.status != '待读':
        hit['recommend'] = ''
        hit['recommended_at'] = None
    save(p['path'], rows)
    print('[leads] 《%s》改成“%s”。' % (lit.clip(hit.get('title'), 60), a.status))
    common.out({'ok': True, 'id': hit.get('id'), 'status': a.status})
    return 0


def no_project(a):
    common.out({'ok': False, 'error': '课题文件夹不存在', 'project': a.project})
    return 2


def main():
    def shared_of(default):      # 主解析器和子解析器各要一份：共用同一个参数对象的话，子解析器的默认值会盖掉子命令前面给的值
        p = argparse.ArgumentParser(add_help=False)
        p.add_argument('--config', default=default, help='配置文件（默认是仓库根目录的 config.yaml）；写在子命令前后都行')
        return p

    shared_main, shared_sub = shared_of(None), shared_of(argparse.SUPPRESS)
    ap = argparse.ArgumentParser(description='线索池：日报里和课题相关的文献', parents=[shared_main])
    sub = ap.add_subparsers(dest='cmd', required=True, parser_class=lambda **kw: argparse.ArgumentParser(**dict(kw, parents=[shared_sub])))
    p = sub.add_parser('sync', help='日报跑完后存档当期，并把课题相关组的候选并入线索池')
    p.add_argument('--digest-repo')
    p.add_argument('--wait-minutes', type=int, default=0, help='最多等日报多少分钟（定时任务用 60）')
    p.add_argument('--give-after-minutes', type=int, default=15, help='等了这么久日报还没开始跑，就当今天没有日报')
    p.set_defaults(fn=cmd_sync)
    p = sub.add_parser('backfill', help='把日报状态库里已有的候选补进线索池')
    p.add_argument('--project', required=True)
    p.add_argument('--digest-repo')
    p.set_defaults(fn=cmd_backfill)
    p = sub.add_parser('enrich', help='给缺摘要的线索补摘要')
    p.add_argument('--project', required=True)
    p.add_argument('--limit', type=int, default=60)
    p.set_defaults(fn=cmd_enrich)
    p = sub.add_parser('list', help='分页列出线索')
    p.add_argument('--project', required=True)
    p.add_argument('--status', help='逗号分隔，默认全部')
    p.add_argument('--since', help='只看这一天之后首次见到的（YYYY-MM-DD）')
    p.add_argument('--offset', type=int, default=0)
    p.add_argument('--limit', type=int, default=25)
    p.add_argument('--abstract', type=int, default=900, help='每条摘要最多显示多少字，0 不显示')
    p.set_defaults(fn=cmd_list)
    p = sub.add_parser('judge', help='批量改状态')
    p.add_argument('--project', required=True)
    p.add_argument('--file', required=True, help='一行一条“L001 待读|不相关 理由”的文本，或 {"items":[{"code" 或 "id":…,"status":…,"reason":…}]}')
    p.set_defaults(fn=cmd_judge)
    p = sub.add_parser('recommend', help='记下本周推荐语')
    p.add_argument('--project', required=True)
    p.add_argument('--file', required=True, help='一行一条“L001 为什么值得读”的文本，或 {"items":[{"code" 或 "id":…,"note":…}]}')
    p.set_defaults(fn=cmd_recommend)
    p = sub.add_parser('mark-read', help='精读完一篇后，把它在线索池里标成“已精读”')
    p.add_argument('--project', required=True)
    p.add_argument('--paper', help='论文文件夹，如 papers/003_xxx')
    p.add_argument('--doi')
    p.add_argument('--title')
    p.add_argument('--id')
    p.set_defaults(fn=cmd_mark_read)
    p = sub.add_parser('set', help='改一条的状态')
    p.add_argument('--project', required=True)
    p.add_argument('--id', required=True, help='编号，或题目的一部分')
    p.add_argument('--status', required=True)
    p.add_argument('--reason')
    p.set_defaults(fn=cmd_set)
    a = ap.parse_args()
    return a.fn(a)


if __name__ == '__main__':
    sys.exit(main())
