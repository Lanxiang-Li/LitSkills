"""课题文件夹的建立与查询。

用法：
  project.py init  <课题文件夹路径> --name <课题名>     建立课题文件夹（已存在的文件不动）
  project.py list  [--config 配置路径]                 列出所有课题，供提问时选择
  project.py next-id <课题文件夹路径>                  下一个论文编号
  project.py pending <课题文件夹路径>                  列出“待补全文”的论文

一个课题 = 一个文件夹。课题描述（课题.md）是精读时判断“与课题有什么关系”的唯一依据，
所以它有自己的版本号与确认时间；总表和启示汇总由 ledger.py 从精读文件生成。
"""
import argparse
import datetime
import glob
import json
import os
import re
import shutil
import sys

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import common  # noqa: E402

BRIEF = """---
name: {name}
version: 1
updated_at: {today}
confirmed_at:
status: active
---

# 课题：{name}

> 这一页是精读时判断“与课题有什么关系”的唯一依据。控制在一页以内：它会进入每次精读的提示。
> 你可以直接改，也可以在精读前选“有更新”并说出来，由技能整理后写回。

## 一句话

## 研究背景与科学问题

## 数据与方法

## 当前进展与卡点

## 目标（期刊、时间、投稿状态）

## 我想要的启发
<!-- 可选：方法 / 分析设计 / 图表呈现 / 写作 / 数据与工具 / 风险与竞争 -->

## 不关心

## 更新日志
- {today} v1：建立课题文件夹
"""

TABLE_HEAD = """# 文献总表

> 本表由脚本从各篇 `papers/NNN_*/精读.md` 生成，请勿手工改行；要改内容请改对应精读文件后重新生成。

"""


def brief_summary(path):
    meta, body = common.read_frontmatter(path)
    return meta, body


def cmd_init(a):
    created, kept = [], []
    for sub in (('papers', None), ('周总结', None)):
        d = os.path.join(a.path, sub[0])
        if os.path.isdir(d):
            kept.append(sub[0] + '/')
        else:
            os.makedirs(d, exist_ok=True)
            created.append(sub[0] + '/')
    today = datetime.date.today().isoformat()
    brief = os.path.join(a.path, '课题.md')
    if common.write_if_absent(brief, BRIEF.format(name=a.name, today=today)):
        created.append('课题.md')
    else:
        kept.append('课题.md')
    table = os.path.join(a.path, '文献总表.md')
    if common.write_if_absent(table, TABLE_HEAD):
        created.append('文献总表.md')
    else:
        kept.append('文献总表.md')
    print('[init] 新建：%s' % (', '.join(created) or '无'))
    print('[init] 已存在、未改动：%s' % (', '.join(kept) or '无'))
    common.out({'ok': True, 'path': os.path.abspath(a.path), 'created': created, 'kept': kept})


def known_projects(cfg):
    items = []
    for p in cfg.get('projects') or []:
        if isinstance(p, dict) and p.get('path'):
            items.append((p.get('name') or os.path.basename(p['path'].rstrip('/')), p['path']))
    root = cfg.get('projects_root')
    if root and os.path.isdir(root):
        listed = {os.path.realpath(pth) for _, pth in items}
        for d in sorted(glob.glob(os.path.join(root, '*'))):
            if os.path.isfile(os.path.join(d, '课题.md')) and os.path.realpath(d) not in listed:
                items.append((os.path.basename(d), d))
    return items


def paper_dirs(path):
    return sorted(d for d in glob.glob(os.path.join(path, 'papers', '*')) if os.path.isdir(d))


def cmd_list(a):
    cfg = common.load_config(a.config)
    result = []
    for name, path in known_projects(cfg):
        item = {'name': name, 'path': path, 'exists': os.path.isdir(path)}
        brief = os.path.join(path, '课题.md')
        if os.path.isfile(brief):
            meta, body = common.read_frontmatter(brief)
            item.update({'version': meta.get('version'), 'updated_at': str(meta.get('updated_at') or ''),
                         'confirmed_at': str(meta.get('confirmed_at') or ''),
                         'brief_chars': len(body.strip())})
        item['papers'] = len([d for d in paper_dirs(path) if re.match(r'\d{3}_', os.path.basename(d))])
        result.append(item)
    print('[projects] 共 %d 个课题' % len(result))
    for it in result:
        print('  - %s  %s  （v%s，描述 %s 字，已精读 %d 篇）' % (
            it['name'], it['path'], it.get('version') or '?', it.get('brief_chars', 0), it['papers']))
    common.out(result)


def cmd_next_id(a):
    nums = [int(m.group(1)) for d in paper_dirs(a.path) for m in [re.match(r'(\d{3})_', os.path.basename(d))] if m]
    nxt = max(nums, default=0) + 1
    print('[next-id] %03d' % nxt)
    common.out({'next_id': '%03d' % nxt, 'papers': len(nums)})


def cmd_pending(a):
    items = []
    for d in sorted(glob.glob(os.path.join(a.path, 'papers', '待补全文_*'))):
        if not os.path.isdir(d):
            continue
        note = os.path.join(d, '说明.md')
        text = ''
        if os.path.isfile(note):
            with open(note, encoding='utf-8') as f:
                text = f.read().strip().splitlines()
        pdfs = [f for f in os.listdir(d) if f.lower().endswith('.pdf')]
        items.append({'dir': d, 'pdf_present': bool(pdfs), 'note': text[:6]})
    # Loose PDFs in papers/ are the inbox. One is "done" once some paper folder's meta.json
    # points at it; the file itself is never moved or deleted by the skill.
    referenced = set()
    for d in paper_dirs(a.path):
        mp = os.path.join(d, 'meta.json')
        if os.path.isfile(mp):
            try:
                with open(mp, encoding='utf-8') as f:
                    p = json.load(f).get('pdf')
                if p:
                    referenced.add(os.path.realpath(p))
            except (OSError, ValueError):
                pass
    loose = [f for f in sorted(glob.glob(os.path.join(a.path, 'papers', '*.pdf')))
             if os.path.realpath(f) not in referenced]
    print('[pending] 待补全文 %d 篇；papers/ 里尚未精读的 PDF %d 个' % (len(items), len(loose)))
    for it in items:
        print('  - %s%s' % (it['dir'], '（已有 PDF，可继续精读）' if it['pdf_present'] else ''))
    for f in loose:
        print('  - 未精读：%s' % f)
    common.out({'awaiting_fulltext': items, 'unprocessed_pdfs': loose})


def next_number(path):
    nums = [int(m.group(1)) for d in paper_dirs(path) for m in [re.match(r'(\d{3})_', os.path.basename(d))] if m]
    return max(nums, default=0) + 1


def title_slug(title):
    """Folder-name fragment: up to four content words of the English title."""
    stop = {'the', 'and', 'for', 'with', 'from', 'into', 'that', 'this', 'its', 'their', 'are', 'via', 'of', 'in',
            'on', 'by', 'to', 'a', 'an', 'reveals', 'identifies', 'toward', 'towards'}
    words = [w.lower() for w in re.findall(r'[A-Za-z][A-Za-z0-9]*', title or '') if len(w) > 2 and w.lower() not in stop][:4]
    return ('-'.join(words) or common.slug(title))[:40]


def load_meta(d):
    with open(os.path.join(d, 'meta.json'), encoding='utf-8') as f:
        return json.load(f)


def cmd_new_paper(a):
    """Create the numbered paper folder from a resolved meta.json and move the file in.

    This is a script rather than something the agent assembles from mkdir/mv: a fresh session
    otherwise reaches for compound shell commands, which unattended permission rules reject."""
    src = os.path.join(a.from_dir, 'meta.json')
    if not os.path.isfile(src):
        common.out({'ok': False, 'error': '临时目录里没有 meta.json', 'from_dir': a.from_dir})
        return 2
    title = (load_meta(a.from_dir).get('title') or '').strip()
    nxt = next_number(a.path)
    d = os.path.join(a.path, 'papers', '%03d_%s' % (nxt, title_slug(title)))
    if os.path.exists(d):
        common.out({'ok': False, 'error': '文件夹已存在', 'dir': d})
        return 2
    os.makedirs(d)
    shutil.move(src, os.path.join(d, 'meta.json'))   # /tmp and the project folder are usually different filesystems
    print('[new-paper] %s' % d)
    common.out({'ok': True, 'dir': d, 'id': '%03d' % nxt, 'title': title})
    return 0


def cmd_mark_awaiting(a):
    """No full text could be fetched: turn the paper folder into a "待补全文" folder with a note."""
    meta_path = os.path.join(a.paper_dir, 'meta.json')
    if not os.path.isfile(meta_path):
        common.out({'ok': False, 'error': '论文文件夹里没有 meta.json', 'dir': a.paper_dir})
        return 2
    meta = load_meta(a.paper_dir)
    slug = re.sub(r'^\d{3}_', '', os.path.basename(a.paper_dir.rstrip('/')))
    target = os.path.join(os.path.dirname(a.paper_dir.rstrip('/')), '待补全文_' + slug)
    if os.path.abspath(target) != os.path.abspath(a.paper_dir.rstrip('/')) and os.path.exists(target):
        common.out({'ok': False, 'error': '目标文件夹已存在', 'dir': target})
        return 2
    if os.path.abspath(target) != os.path.abspath(a.paper_dir.rstrip('/')):
        os.rename(a.paper_dir.rstrip('/'), target)
    link = meta.get('doi') and 'https://doi.org/' + meta['doi'] or ''
    note = ['# 待补全文：%s' % (meta.get('title') or ''), '',
            '- DOI：%s' % (meta.get('doi') or '—'), '- 链接：%s' % (link or '—'),
            '- 来源：%s %s' % (meta.get('venue') or '', meta.get('year') or ''),
            '- 原因：%s' % a.reason, '',
            '把这篇论文的 PDF 放进本文件夹，然后说“继续精读”即可。', '']
    with open(os.path.join(target, '说明.md'), 'w', encoding='utf-8') as f:
        f.write('\n'.join(note))
    print('[awaiting] 已建待补全文文件夹：%s' % target)
    common.out({'ok': True, 'dir': target, 'flag': '【请提供全文】', 'title': meta.get('title')})
    return 0


def cmd_confirm(a):
    """The user answered "无" (no update): record that the brief was confirmed today. Nothing else.
    "跳过" must not call this: silence is not confirmation."""
    path = os.path.join(a.path, '课题.md')
    if not os.path.isfile(path):
        common.out({'ok': False, 'error': '课题文件夹里没有 课题.md', 'path': a.path})
        return 2
    with open(path, encoding='utf-8') as f:
        text = f.read()
    end = text.find('\n---', 3)
    head, rest = text[:end], text[end:]
    today = datetime.date.today().isoformat()
    new_head, n = re.subn(r'(?m)^confirmed_at:.*$', 'confirmed_at: ' + today, head, count=1)
    if not n:
        new_head = head + '\nconfirmed_at: ' + today
    with open(path, 'w', encoding='utf-8') as f:
        f.write(new_head + rest)
    print('[confirm] 课题描述已于 %s 确认无更新（版本号与内容不变）' % today)
    common.out({'ok': True, 'confirmed_at': today})
    return 0


def main():
    ap = argparse.ArgumentParser(description='课题文件夹的建立与查询')
    sub = ap.add_subparsers(dest='cmd', required=True)
    p = sub.add_parser('init', help='建立课题文件夹')
    p.add_argument('path')
    p.add_argument('--name', required=True)
    p.set_defaults(fn=cmd_init)
    p = sub.add_parser('list', help='列出所有课题')
    p.add_argument('--config')
    p.set_defaults(fn=cmd_list)
    p = sub.add_parser('next-id', help='下一个论文编号')
    p.add_argument('path')
    p.set_defaults(fn=cmd_next_id)
    p = sub.add_parser('pending', help='列出待补全文的论文与尚未精读的 PDF')
    p.add_argument('path')
    p.set_defaults(fn=cmd_pending)
    p = sub.add_parser('new-paper', help='按 meta.json 建立编号论文文件夹')
    p.add_argument('path')
    p.add_argument('--from-dir', required=True, help='resolve.py 输出 meta.json 的临时目录')
    p.set_defaults(fn=cmd_new_paper)
    p = sub.add_parser('mark-awaiting', help='取不到全文：改成“待补全文”文件夹并写说明')
    p.add_argument('paper_dir')
    p.add_argument('--reason', required=True)
    p.set_defaults(fn=cmd_mark_awaiting)
    p = sub.add_parser('confirm', help='用户选“无更新”时：只记录确认时间')
    p.add_argument('path')
    p.set_defaults(fn=cmd_confirm)
    a = ap.parse_args()
    a.fn(a)


if __name__ == '__main__':
    main()
