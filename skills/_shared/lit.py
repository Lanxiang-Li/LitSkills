"""paper-knowledge / paper-trends / paper-weekly 共用的函数。只依赖标准库和 PyYAML。

网络请求、文字规范化、配置读取沿用 paper-deepread 的 common.py，微信发送沿用它的 push.py，
不另写一份。本技能目录下的脚本这样引入：

    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / '_shared'))
    import lit
"""
import datetime as _dt
import json
import os
import re
import sqlite3
import sys
import time
import urllib.parse
from pathlib import Path

HERE = Path(__file__).resolve().parent          # skills/_shared
SKILLS = HERE.parent                            # skills/
ROOT = SKILLS.parent                            # 仓库根
DEEPREAD = SKILLS / 'paper-deepread' / 'scripts'
sys.path.insert(0, str(DEEPREAD))
import common  # noqa: E402
import push as _push  # noqa: E402

EPMC = 'https://www.ebi.ac.uk/europepmc/webservices/rest/'
MAX_BYTES = _push.MAX_BYTES       # Server酱 单条 32768 字节，留余量
HARD_MAX = _push.HARD_MAX
RETRACT_TYPES = ('Retracted Publication', 'Retraction of Publication', 'Published Erratum', 'Erratum')
out = common.out                  # 脚本最后一行的机器可读输出


def dry_requested(flag=False):
    """run.sh --dry-run 会设 LITSKILLS_DRY_RUN=1：无论模型怎么调用，发送脚本都只预览。"""
    return bool(flag) or os.environ.get('LITSKILLS_DRY_RUN') == '1'


def data_dir(*parts):
    p = ROOT.joinpath('data', *parts)
    p.mkdir(parents=True, exist_ok=True)
    return p


def projects(config=None):
    """config.yaml 里登记的课题，外加 projects_root 下带 课题.md 的文件夹。"""
    cfg = config if config is not None else common.load_config()
    items = []
    for p in cfg.get('projects') or []:
        if isinstance(p, dict) and p.get('path'):
            items.append({'name': p.get('name') or os.path.basename(str(p['path']).rstrip('/')), 'path': os.path.abspath(os.path.expanduser(str(p['path'])))})
    root = cfg.get('projects_root')
    root = os.path.expanduser(str(root)) if root else root
    if root and os.path.isdir(root):
        listed = {os.path.realpath(x['path']) for x in items}
        for d in sorted(os.listdir(root)):
            full = os.path.join(root, d)
            if os.path.isfile(os.path.join(full, '课题.md')) and os.path.realpath(full) not in listed:
                items.append({'name': d, 'path': os.path.abspath(full)})
    return items


def find_project(name_or_path, config=None):
    """按路径或名称找课题文件夹；找不到返回 None。"""
    want = os.path.realpath(os.path.abspath(os.path.expanduser(name_or_path)))
    for p in projects(config):
        if os.path.realpath(p['path']) == want or p['name'] == name_or_path or os.path.basename(p['path']) == name_or_path:
            return p
    return None


def week_window(end=None, days=7):
    """一周的窗口：以 end（默认昨天）为最后一天，往前数 days 天。返回 (起, 止) 两个 'YYYY-MM-DD'。"""
    last = _dt.date.fromisoformat(end) if end else _dt.date.today() - _dt.timedelta(days=1)
    return (last - _dt.timedelta(days=days - 1)).isoformat(), last.isoformat()


def clean(s):
    return re.sub(r'\s+', ' ', re.sub(r'<[^>]+>', ' ', str(s or ''))).strip()


def clip(s, n=80, mark='…'):
    s = re.sub(r'\s+', ' ', str(s or '')).strip()
    return s if len(s) <= n else s[:n - 1] + mark


def read_json(path, default=None):
    try:
        with open(path, encoding='utf-8') as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def write_json(path, obj):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, 'w', encoding='utf-8') as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)


def read_jsonl(path):
    rows = []
    if os.path.isfile(path):
        with open(path, encoding='utf-8') as f:
            for ln in f:
                ln = ln.strip()
                if ln:
                    try:
                        rows.append(json.loads(ln))
                    except ValueError:
                        pass
    return rows


def write_jsonl(path, rows):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, 'w', encoding='utf-8') as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + '\n')


def epmc_search(query, max_results=3000, page_size=100, sort='P_PDATE_D desc', tries=2):
    """Europe PMC 检索，带摘要。返回 (记录列表, 命中总数)。检索失败时记录为空、命中总数为 None。"""
    recs, cursor, hits = [], '*', None
    for _ in range(tries):
        while True:
            url = EPMC + 'search?' + urllib.parse.urlencode({
                'query': query, 'format': 'json', 'pageSize': page_size, 'resultType': 'core',
                'cursorMark': cursor, 'sort': sort})
            data = common.http_json(url, timeout=120)
            if not data:
                break
            hits = data.get('hitCount')
            lst = (data.get('resultList') or {}).get('result') or []
            recs.extend(lst)
            nxt = data.get('nextCursorMark')
            if not lst or not nxt or nxt == cursor or len(recs) >= min(hits or 0, max_results):
                return recs, hits
            cursor = nxt
            time.sleep(0.3)
        if recs:
            break
        time.sleep(5)       # 瞬时 503 之后重来一次
    return recs, hits


def epmc_paper(r):
    """把一条 Europe PMC 记录整理成各处通用的字段。编号沿用日报的写法：doi:… / pmid:… / pprid:…"""
    doi = (r.get('doi') or '').strip().lower()
    pmid = (r.get('pmid') or '').strip()
    if doi:
        pid, url = 'doi:' + doi, 'https://doi.org/' + doi
    elif pmid:
        pid, url = 'pmid:' + pmid, 'https://pubmed.ncbi.nlm.nih.gov/%s/' % pmid
    else:
        pid = 'pprid:' + str(r.get('id') or '')
        url = 'https://europepmc.org/article/%s/%s' % (r.get('source') or 'PPR', r.get('id') or '')
    if r.get('source') == 'PPR':
        url = 'https://europepmc.org/article/PPR/%s' % (r.get('id') or '')
    types = [(t.get('pubType') if isinstance(t, dict) else str(t))
             for t in ((r.get('pubTypeList') or {}).get('pubType') or []) if (t.get('pubType') if isinstance(t, dict) else t)]
    return {
        'id': pid, 'doi': doi, 'pmid': pmid, 'pmcid': r.get('pmcid') or '',
        'title': clean(r.get('title')),
        'venue': clean(((r.get('journalInfo') or {}).get('journal') or {}).get('title') or r.get('journalTitle')
                       or (r.get('bookOrReportDetails') or {}).get('publisher') or ''),
        'date': r.get('firstPublicationDate') or r.get('electronicPublicationDate') or '', 'year': r.get('pubYear') or '',
        'authors': clean(r.get('authorString'))[:200], 'abstract': clean(r.get('abstractText')),
        'url': url, 'kind': 'preprint' if r.get('source') == 'PPR' else 'article',
        'pub_types': types, 'retracted': any(t in types for t in RETRACT_TYPES),
        'in_epmc': r.get('inEPMC') == 'Y', 'is_oa': r.get('isOpenAccess') == 'Y', 'cited': r.get('citedByCount'),
    }


def epmc_by_ids(ids, page=20):
    """按 doi:… / pmid:… 编号批量取记录（带摘要）。返回 {编号: 记录}。"""
    want = {}
    for pid in ids:
        pid = (pid or '').strip()
        if pid.startswith('doi:'):
            want.setdefault('doi', []).append(pid[4:])
        elif pid.startswith('pmid:'):
            want.setdefault('pmid', []).append(pid[5:])
    found = {}
    for kind, vals in want.items():
        for i in range(0, len(vals), page):
            chunk = vals[i:i + page]
            q = ' OR '.join(('DOI:"%s"' % v) if kind == 'doi' else ('EXT_ID:%s AND SRC:MED' % v) for v in chunk)
            recs, _ = epmc_search('(%s)' % q, max_results=len(chunk) + 5)
            for r in recs:
                p = epmc_paper(r)
                found[p['id']] = p
            time.sleep(0.3)
    return found


def split_message(text, max_bytes=MAX_BYTES):
    """按空行把一篇 Markdown 切成每段不超过 max_bytes 字节的几条；能切在标题前就切在标题前。"""
    blocks, buf = [], []
    for ln in text.split('\n'):
        if ln.strip() == '':
            if buf:
                blocks.append('\n'.join(buf) + '\n')
                buf = []
        else:
            buf.append(ln)
    if buf:
        blocks.append('\n'.join(buf) + '\n')
    parts, cur, heads = [], [], []
    for b in blocks:
        size = lambda seq: len(('\n\n'.join(x.rstrip('\n') for x in seq) + '\n').encode('utf-8'))
        if cur and size(cur + [b]) > max_bytes:
            if not b.lstrip().startswith('#') and len(heads) > 1 and size(cur[:heads[-1]]) > max_bytes * 0.45:
                parts.append(cur[:heads[-1]])      # 把最后一个标题留给下一条，不让它孤零零挂在条尾
                cur = cur[heads[-1]:]
                heads = [0]
            else:
                parts.append(cur)
                cur, heads = [], []
        if b.lstrip().startswith('#'):
            heads.append(len(cur))
        cur.append(b)
    if cur:
        parts.append(cur)
    # 段与段之间要留空行：Server酱 的消息页会把单个换行并成一段。
    return ['\n\n'.join(x.rstrip('\n') for x in p) + '\n' for p in parts]


def send(text, title, secrets_file=None, dry=False, result_json=None):
    """把一篇文字推到微信（Server酱 Turbo）。过长时按空行拆条。返回结果字典，不抛异常。"""
    parts = split_message(text)
    sizes = [len(p.encode('utf-8')) for p in parts]
    if dry_requested(dry):
        print('[push] 预览（不发送）：共 %d 条，%s 字节；标题：%s' % (len(parts), ' + '.join(str(s) for s in sizes), title))
        for i, p in enumerate(parts, 1):
            print('--- 第 %d 条（前 600 字）---' % i)
            print(p[:600] + ('…' if len(p) > 600 else ''))
        return {'ok': True, 'dry_run': True, 'parts': len(parts), 'bytes': sizes, 'title': title}
    loaded = _push.load_secrets(secrets_file)
    key = os.environ.get('SERVERCHAN_SENDKEY')
    if not key:
        print('[push] 环境里没有 SERVERCHAN_SENDKEY。用 --secrets-file 指向 config.yaml 里的 push.secrets_file。')
        return {'ok': False, 'error': 'no_sendkey', 'loaded': loaded}
    sent = []
    for i, p in enumerate(parts, 1):
        t = title if len(parts) == 1 else title[:26] + '（%d/%d）' % (i, len(parts))
        ok, info = _push.send_serverchan(key, t, p)
        sent.append({'part': i, 'ok': ok, 'info': info})
        print('[push] 第 %d 条：%s %s' % (i, '已发送' if ok else '失败', info))
        if not ok:
            break
    if result_json and _push.LAST_RESPONSE:
        write_json(result_json, _push.LAST_RESPONSE)
    return {'ok': bool(sent) and all(s['ok'] for s in sent), 'parts': len(parts), 'bytes': sizes, 'sent': sent}


def digest_runs_finished_today(db):
    """日报今天有没有跑完：只读它的状态库，看今天有没有一次带推送或带入选的运行已经结束。"""
    if not os.path.isfile(db):
        return None
    today = _dt.datetime.now().strftime('%Y-%m-%d')
    try:
        con = sqlite3.connect('file:%s?mode=ro' % db, uri=True, timeout=5)
        try:
            rows = con.execute('SELECT started_at, finished_at, status, selected_count, pushed_count FROM runs').fetchall()
        finally:
            con.close()
    except sqlite3.Error as e:
        return {'error': type(e).__name__}
    done = []
    for started, finished, status, selected, pushed in rows:
        day = ''
        try:
            dt = _dt.datetime.fromisoformat(started)
            day = dt.astimezone(_dt.timezone(_dt.timedelta(hours=8))).strftime('%Y-%m-%d')
        except (TypeError, ValueError):
            day = str(started)[:10]
        if day == today:
            done.append({'started_at': started, 'finished_at': finished, 'status': status,
                         'selected_count': selected, 'pushed_count': pushed})
    return {'runs_today': done}
