"""核对精读里的数字与引文是否真的来自原文，以及研究流程、主图拆解的写法是否合规。

用法：verify.py --card <精读.md> --source <全文.txt|原文.pdf> [--pdf <原文.pdf>]

为什么要这一步：模型精读最常见的失实不是观点错，而是把数字写错或写出一个原文没有的数字。
这里把精读第 1–8 节和“一句话总结”里的数字（小数、百分数、三位以上的整数）逐个拿回原文里找，
找不到的就列出来。只报不改：改哪一句由写精读的人决定。
第 9–11 节不检查（启示、词典、个人备注），那里本来就会出现你自己课题里的数字。
“主图拆解”一节里，凡是句子里带了“（看图）”或“（看图：…)”的，其中的数字不查：它们来自看图，正文里本来就没有。

另外检查三样东西：
- `## 研究流程` 一节：必须只有一行，3–6 个节点，每个不超过 16 字，且每个节点都能在精读正文里找到；
- `## 主图拆解` 一节：图号从 1 起连续，每张图有页码、恰好一行“图 N 流程”（2–6 个节点，每个不超过 16 字）、
  一行“这张图想说明什么”和至少一条面板条目；
- 主图所在的 PDF（--pdf；或 --source 本身是 PDF）可用时，再拿每张图的图注对照精读里的面板条目：
  图注里有的面板字母，精读里必须讲到。正文取自 XML、PDF 另取（可能是预印本版本）时，数字仍对 全文.txt，
  图注用 --pdf 指定。
退出码：0 全部通过；3 有找不到的数字，或有不合规的地方。
"""
import argparse
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import common  # noqa: E402

NUM = re.compile(r'(?<![\w.])(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+\.\d+|\d{3,})(?![\w])')

FLOW_MIN, FLOW_MAX, NODE_MAX = 3, 6, 16
FIG_NODE_MIN, FIG_NODE_MAX = 2, 6
FIG_HEAD = re.compile(r'^### 图\s*(\d+)[^\n]*$', re.M)
FIG_SECTION = '主图拆解'
NO_PDF_MARK = '无法详细拆解'          # “暂无 PDF 文件，无法详细拆解。”


def flat(s):
    """Whitespace- and punctuation-insensitive form, with Markdown emphasis and link syntax dropped."""
    s = re.sub(r'\[([^\]]*)\]\([^)]*\)', r'\1', s or '')
    return common.norm_text(s.replace('*', '').replace('`', ''))


def flat_nodes(nodes, rest, what):
    """Shared rules for the one-line flows: count, length, uniqueness, and every node found in `rest`."""
    low, high = (FLOW_MIN, FLOW_MAX) if what == '研究流程' else (FIG_NODE_MIN, FIG_NODE_MAX)
    problems = []
    if not low <= len(nodes) <= high:
        problems.append('%s需要 %d 到 %d 个节点，现在是 %d 个' % (what, low, high, len(nodes)))
    hay = flat(rest)
    for node in nodes:
        if not 1 <= len(node) <= NODE_MAX:
            problems.append('节点需要 1 到 %d 个字：%r' % (NODE_MAX, node))
        elif what == '研究流程' and flat(node) not in hay:
            problems.append('这个节点在精读里找不到：%s' % node)
    if len(set(nodes)) != len(nodes):
        problems.append('节点有重复')
    return problems


def check_flow(flow_text, rest):
    """The flow lives in its own section so that it is visible in the note itself. `rest` is the
    note without that section, so a node cannot be "found" by pointing at the flow line itself."""
    if not flow_text:
        return ['缺少“## 研究流程”一节']
    lines = [ln.strip() for ln in flow_text.splitlines() if ln.strip()]
    if len(lines) != 1:
        return ['研究流程必须只有一行，现在是 %d 行' % len(lines)]
    return flat_nodes([x.strip() for x in lines[0].split('→')], rest, '研究流程')


def bullet_letters(block):
    """Panel letters the note actually covers: “- **(A) …”, “- **(F)–(H) …”, “- **(C) …、(D) …**”."""
    letters = set()
    for label in re.findall(r'^- \*\*(.+?)\*\*', block, re.M):
        for a, b in re.findall(r'\(([A-Za-z])\)[–-]\(([A-Za-z])\)', label):
            letters |= {chr(c) for c in range(ord(a.upper()), ord(b.upper()) + 1)}
        letters |= {c.upper() for c in re.findall(r'\(([A-Za-z])\)', label)}
    return letters


def legend_letters(pdf, page, n):
    """Panel letters of figure n as its legend lists them, kept only as the unbroken run from A, so a
    stray “(P) (Pearson’s …)” line or a missed line cannot produce a false complaint. The note names
    the page the figure is on; when the legend is typeset on a neighbouring page, look there too."""
    import figures
    lines = []
    for p in (page, page - 1, page + 1, page - 2, page + 2):
        if p >= 1:
            lines = figures.legend_lines(pdf, p, n)
            if lines:
                break
    letters = figures.legend_panel_letters(lines)
    run, c = [], ord('A')
    while chr(c) in letters:
        run.append(chr(c))
        c += 1
    return run


def check_figures(text, pdf=None):
    """Structure of the 主图拆解 section: figure numbers, page pointers, one flow per figure, a
    purpose line, panel bullets, and (with the PDF) no panel left out that the legend describes."""
    heads = list(FIG_HEAD.finditer(text))
    if not heads:
        if NO_PDF_MARK in text:                 # 全文取自 XML 或网页、手里没有 PDF 时，如实写明做不了
            return []
        return ['主图拆解一节里没有“### 图 N”小标题%s' % ('' if pdf else '（也没有写“暂无 PDF 文件，无法详细拆解”）')]
    nums = [int(m.group(1)) for m in heads]
    problems = ['图号要从 1 起连续，现在是 %s' % nums] if nums != list(range(1, len(nums) + 1)) else []
    for i, m in enumerate(heads):
        n = nums[i]
        block = text[m.end():heads[i + 1].start() if i + 1 < len(heads) else len(text)]
        where = '图 %d' % n
        if not re.search(r'（PDF 第 \d+ 页）', m.group(0)):
            problems.append('%s 的标题末尾要写“（PDF 第 N 页）”' % where)
        if '**这张图想说明什么：**' not in block:
            problems.append('%s 缺少“**这张图想说明什么：**”一行' % where)
        flows = re.findall(r'^\*\*图 %d 流程：\*\*\s*(.+)$' % n, block, re.M)
        if len(flows) != 1:
            problems.append('%s 需要恰好一行“**图 %d 流程：** A → B → C”' % (where, n))
        else:
            problems += ['%s 的流程：%s' % (where, p) for p in flat_nodes([x.strip() for x in flows[0].split('→')], '', '图流程')]
        covered = bullet_letters(block)
        if not covered:
            problems.append('%s 没有面板条目（写成“- **(A) …”）' % where)
        page = re.search(r'PDF 第 (\d+) 页', m.group(0))
        if pdf and page:
            missing = [c for c in legend_letters(pdf, int(page.group(1)), n) if c not in covered]
            if missing:
                problems.append('%s 的图注里有、精读里没有讲到的面板：%s' % (where, '、'.join(missing)))
    return problems


def flatten(s):
    s = re.sub(r'https?://\S+|10\.\d{4,9}/\S+', ' ', s)          # 链接与 DOI 里的数字不算
    s = s.replace('·', '.').replace('‧', '.').replace('−', '-').replace('–', '-')
    s = re.sub(r'(?<=\d),(?=\d{3}(?!\d))', '', s)                 # 千分位
    return s


def drop_seen_from_image(text):
    """Remove every sentence (ending in 。or ；) that carries “（看图）” or “（看图：…)”: its numbers
    come from the figure image, so they are not expected to occur in the text."""
    return re.sub(r'[^。；\n]*（看图[：）][^。；\n]*[。；]?', ' ', text)


def source_text(path):
    if path.lower().endswith('.pdf'):
        rc, so, se = common.run(['pdftotext', '-enc', 'UTF-8', path, '-'], timeout=240)
        return so.decode('utf-8', 'replace') if rc == 0 else ''
    with open(path, encoding='utf-8') as f:
        return f.read()


def main():
    ap = argparse.ArgumentParser(description='核对精读里的数字是否真的来自原文，以及研究流程、主图拆解的写法是否合规')
    ap.add_argument('--card', required=True)
    ap.add_argument('--source', required=True)
    ap.add_argument('--pdf', help='主图所在的 PDF，图注对照面板用；不写则拿 --source 当它本身是 PDF 时来用')
    a = ap.parse_args()
    meta, body = common.read_frontmatter(a.card)
    secs = common.split_sections(body)
    flow_text = common.find_section(secs, '研究流程')
    flow_count = len(flow_text.split('→')) if flow_text else 0
    fig_text = common.find_section(secs, FIG_SECTION)
    flow_problems = check_flow(flow_text, '\n'.join(t for h, t in secs if '研究流程' not in h))
    for p in flow_problems:
        print('[verify] 研究流程不合格：%s' % p)
    pdf = a.pdf or (a.source if a.source.lower().endswith('.pdf') else None)
    fig_problems = check_figures(fig_text, pdf if pdf and os.path.isfile(pdf) else None) if fig_text else []
    for p in fig_problems:
        print('[verify] 主图拆解不合格：%s' % p)
    src = flatten(source_text(a.source))
    src_flat = re.sub(r'\s+', '', src)
    checked, skipped, missing = 0, 0, []
    for heading, text in secs:
        m = re.match(r'^(\d+)\.', heading)
        in_scope = (not heading) or ('一句话' in heading) or (m and int(m.group(1)) <= 8)
        if not in_scope:
            continue
        if FIG_SECTION in heading:
            skipped = len(NUM.findall(flatten(text)))
            text = drop_seen_from_image(text)
            skipped -= len(NUM.findall(flatten(text)))
        for n in NUM.findall(flatten(text)):
            if 1900 <= int(float(n.replace(',', ''))) <= 2099 and '.' not in n:
                continue                                             # 年份来自元数据，不在正文里也正常
            checked += 1
            probe = n.replace(',', '').lstrip('0') or '0'
            if probe not in src_flat:
                missing.append({'section': heading or '（开头）', 'number': n})
    bad = bool(missing or flow_problems or fig_problems)
    if missing:
        print('[verify] 有 %d 个数字在原文里找不到（共核对了 %d 个）:' % (len(missing), checked))
        for x in missing:
            print('  - %s：%s' % (x['section'], x['number']))
        print('[verify] 逐个回到原文核对：写错了就改，原文确实没有就删掉这个数字；确实是从图上读到的，就把那句话标上“（看图）”。')
    print('[verify] 数字：%d 个能在原文里找到%s' % (checked - len(missing), '，%d 个找不到' % len(missing) if missing else ''))
    print('[verify] 研究流程：%s' % ('合格，%d 个节点' % flow_count if not flow_problems else '不合格'))
    if fig_text:
        done = '未做（暂无 PDF）' if not fig_problems and NO_PDF_MARK in fig_text else (
            '合格，%d 张图' % len(FIG_HEAD.findall(fig_text)) if not fig_problems else '不合格')
        print('[verify] 主图拆解：%s' % done)
    common.out({'ok': not bad, 'checked': checked, 'skipped_seen_from_image': skipped, 'missing': missing,
                'flow_nodes': flow_count, 'flow_problems': flow_problems, 'figure_problems': fig_problems})
    return 3 if bad else 0


if __name__ == '__main__':
    sys.exit(main())
