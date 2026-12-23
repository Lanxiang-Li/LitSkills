"""把一篇精读排成一个自包含的 HTML 页面（精读页.html）。

用法：
  page.py --card <精读.md> [--image <技术路线图.png>] [--figures <主图文件夹>] [--out <精读页.html>]

为什么要自包含：在微信里打开一个 HTML 文件时，页面引用的外部样式、字体和图片都可能加载不出来。
这里把样式直接写进页面、把路线图和主图转成 base64 嵌入，文件传到哪里都能原样显示。
页面内容全部来自精读文件：一句话总结、研究流程、路线图、第 1–11 节。

“主图拆解”一节的每个“### 图 N”标题下面，会放上 主图/图N.jpg（figures.py 从原文 PDF 裁出的图区，
--figures 默认是精读文件旁边的 主图/ 文件夹），这样读面板讲解时图就在眼前。找不到图片就只排文字。
"""
import argparse
import base64
import datetime
import html
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import common  # noqa: E402

CSS = """
*{box-sizing:border-box}
body{margin:0;background:#e9edf1;color:#1b2733;font-family:-apple-system,BlinkMacSystemFont,"PingFang SC","Noto Sans CJK SC","Microsoft YaHei",sans-serif;font-size:16px;line-height:1.8}
main{max-width:760px;margin:0 auto;padding:20px 18px 40px;background:#fff;min-height:100vh}
header{border-bottom:2px solid #2F6DB3;padding-bottom:12px;margin-bottom:16px}
.kicker{color:#2F6DB3;font-size:13px;letter-spacing:.04em}
h1{font-size:22px;line-height:1.45;margin:6px 0}
.orig{margin:0}.orig a{color:#566270;font-size:13px;text-decoration:none}
.meta{color:#66727d;font-size:13px;margin:6px 0 0}
h2{font-size:18px;margin:26px 0 10px;padding-left:10px;border-left:4px solid #2F6DB3;line-height:1.5}
h3{font-size:17px;line-height:1.5;margin:24px 0 8px;color:#1F4E8C}
p{margin:0 0 10px}
.figflow{background:#EEF4FB;border-left:4px solid #2F6DB3;border-radius:0 10px 10px 0;padding:8px 12px;margin:8px 0 10px}
.figlead{background:#F6F8FA;border-radius:10px;padding:8px 12px;margin:0 0 8px}
.fignote{color:#566270;font-size:14px;margin:0 0 10px}
li strong{color:#1F4E8C}
section ul li{margin:7px 0}
ul,ol{margin:0 0 10px;padding-left:1.4em}li{margin:4px 0}
a{color:#2F6DB3;word-break:break-word}
.card{background:#EEF4FB;border-radius:14px;padding:14px 16px}
.card h2{border:0;padding:0;margin:0 0 8px;font-size:16px;color:#1F4E8C}
.flow{display:flex;flex-wrap:wrap;align-items:center;gap:6px}
.node{background:#fff;border:2px solid #2F6DB3;color:#1F4E8C;border-radius:999px;padding:3px 12px;font-size:15px;line-height:1.7}
.arrow{color:#2F6DB3;font-size:20px}
figure{margin:14px 0}
img{max-width:100%;height:auto;display:block;border-radius:10px}
figcaption{font-size:13px;color:#66727d;text-align:center;margin-top:4px}
footer{margin-top:30px;padding-top:12px;border-top:1px solid #dfe4ea;color:#8a949e;font-size:12px;word-break:break-all}
"""


def inline(s):
    """Escape, then apply the few inline Markdown forms the note uses: **bold**, `code`, [text](url)."""
    e = html.escape(s or '')
    e = re.sub(r'\[([^\]]+)\]\((https?://[^)\s]+)\)', r'<a href="\2">\1</a>', e)
    e = re.sub(r'\*\*(.+?)\*\*', r'<strong>\1</strong>', e)
    e = re.sub(r'`([^`]+)`', r'<code>\1</code>', e)
    return e


def blocks(text):
    """Line-based Markdown subset: headings, bullet and numbered lists, paragraphs."""
    out, para, lst, kind = [], [], [], None

    def flush_para():
        nonlocal para
        if para:
            text = ' '.join(para)
            cls = ''
            if len(para) == 1 and re.match(r'^\*\*图 \d+ 流程：\*\*', text):
                cls = ' class="figflow"'
            elif text.startswith('**这张图想说明什么：**'):
                cls = ' class="figlead"'
            elif text.startswith('**怎么读：**'):
                cls = ' class="fignote"'
            out.append('<p%s>%s</p>' % (cls, inline(text)))
            para = []

    def flush_list():
        nonlocal lst, kind
        if lst:
            out.append('<%s>%s</%s>' % (kind, ''.join('<li>%s</li>' % inline(x) for x in lst), kind))
            lst, kind = [], None

    for raw in (text or '').splitlines():
        line = raw.strip()
        if not line:
            flush_para()
            flush_list()
            continue
        if line in ('---', '***'):
            flush_para()
            flush_list()
            out.append('<hr>')
            continue
        m = re.match(r'^(#{1,6})\s+(.*)$', line)
        if m:
            flush_para()
            flush_list()
            level = min(6, max(2, len(m.group(1))))
            out.append('<h%d>%s</h%d>' % (level, inline(m.group(2)), level))
            continue
        m = re.match(r'^[-*]\s+(.*)$', line)
        if m:
            flush_para()
            if kind != 'ul':
                flush_list()
                kind = 'ul'
            lst.append(m.group(1))
            continue
        m = re.match(r'^\d+[.)]\s+(.*)$', line)
        if m:
            flush_para()
            if kind != 'ol':
                flush_list()
                kind = 'ol'
            lst.append(m.group(1))
            continue
        if kind:
            lst[-1] += ' ' + line     # continuation of a list item
        else:
            para.append(line)
    flush_para()
    flush_list()
    return '\n'.join(out)


def figure_image(figdir, n):
    """The cropped figure n as a data URI, or None when 主图/图N.jpg does not exist."""
    path = os.path.join(figdir, '图%s.jpg' % n)
    if not os.path.isfile(path):
        return None
    with open(path, 'rb') as f:
        return base64.b64encode(f.read()).decode('ascii')


def render_section(text, figdir):
    """One section as HTML. Under every “### 图 N” heading the cropped figure is placed, so each
    panel explanation can be read with the figure itself in view."""
    if not re.search(r'(?m)^### 图\s*\d+', text):
        return blocks(text), 0
    out, placed = [], 0
    for piece in re.split(r'\n(?=### 图\s*\d+)', '\n' + text.strip()):
        if not piece.strip():
            continue
        html_text = blocks(piece)
        m = re.match(r'^### 图\s*(\d+)', piece.strip())
        data = figure_image(figdir, m.group(1)) if m else None
        if data:
            fig = ('<figure><img alt="图 %s" src="data:image/jpeg;base64,%s">'
                   '<figcaption>图 %s（从原文 PDF 裁出，仅供个人阅读）</figcaption></figure>' % (m.group(1), data, m.group(1)))
            html_text = re.sub(r'(<h3>.*?</h3>)', lambda mo: mo.group(1) + fig, html_text, count=1)
            placed += 1
        out.append(html_text)
    return '\n'.join(out), placed


def build(card, image, figdir=None):
    meta, body = common.read_frontmatter(card)
    secs = common.split_sections(body)
    # Text before the first '## ' heading: the paper's title line (dropped, the header shows it) and its citation.
    lead = [ln.strip() for h, t in secs if h == '' for ln in t.splitlines() if ln.strip()]
    rest = [ln for ln in lead if not ln.startswith('#')]
    info = [meta.get('venue') or '', meta.get('version') or '', str(meta.get('date') or '')]
    if meta.get('kind') in ('preprint', 'arxiv'):
        info.append('预印本')
    tag = str(meta.get('id') or '')
    tag = tag.zfill(3) if tag.isdigit() else tag
    parts = ['<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">',
             '<meta name="viewport" content="width=device-width, initial-scale=1">',
             '<title>%s</title><style>%s</style></head><body><main>' % (html.escape(str(meta.get('zh_title') or meta.get('title') or '精读')), CSS),
             '<header><div class="kicker">精读%s</div>' % (' #' + tag if tag else ''),
             '<h1>%s</h1>' % html.escape(str(meta.get('zh_title') or meta.get('title') or '')),
             '<p class="orig"><a href="%s">%s</a></p>' % (html.escape(str(meta.get('link') or ''), quote=True), html.escape(str(meta.get('title') or ''))),
             '<p class="meta">%s</p></header>' % html.escape(' · '.join(x for x in info if x))]
    if rest:
        parts.append('<p class="meta">%s</p>' % inline(' '.join(rest)))
    one = common.find_section(secs, '一句话').strip()
    if one:
        parts.append('<section class="card"><h2>一句话总结</h2>%s</section>' % blocks(one))
    flow = common.find_section(secs, '研究流程').strip()
    if flow:
        chips = []
        for i, node in enumerate(x.strip() for x in flow.splitlines()[0].split('→')):
            if i:
                chips.append('<span class="arrow">→</span>')
            chips.append('<span class="node">%s</span>' % html.escape(node))
        parts.append('<section><h2>研究流程</h2><div class="flow">%s</div></section>' % ''.join(chips))
    embedded = False
    if image and os.path.isfile(image):
        with open(image, 'rb') as f:
            data = base64.b64encode(f.read()).decode('ascii')
        parts.append('<figure><img alt="技术路线图" src="data:image/png;base64,%s"><figcaption>技术路线图</figcaption></figure>' % data)
        embedded = True
    placed = 0
    if figdir is None:
        figdir = os.path.join(os.path.dirname(os.path.abspath(card)), '主图')
    for heading, text in secs:
        if heading == '' or heading in ('一句话总结', '研究流程'):
            continue
        inner, n = render_section(text, figdir)
        placed += n
        parts.append('<section><h2>%s</h2>%s</section>' % (html.escape(heading), inner))
    parts.append('<footer>精读文件：%s<br>生成于 %s</footer>' % (html.escape(os.path.abspath(card)), datetime.datetime.now().strftime('%Y-%m-%d %H:%M')))
    parts.append('</main></body></html>')
    return '\n'.join(parts), embedded, placed


def main():
    ap = argparse.ArgumentParser(description='把一篇精读排成一个自包含的 HTML 页面')
    ap.add_argument('--card', required=True)
    ap.add_argument('--image')
    ap.add_argument('--figures', help='主图文件夹，默认是精读文件旁边的 主图/')
    ap.add_argument('--out')
    a = ap.parse_args()
    if not os.path.isfile(a.card):
        common.out({'ok': False, 'error': '精读文件不存在', 'card': a.card})
        return 2
    page, embedded, placed = build(a.card, a.image, a.figures)
    out = a.out or os.path.join(os.path.dirname(os.path.abspath(a.card)), '精读页.html')
    with open(out, 'w', encoding='utf-8') as f:
        f.write(page)
    size = os.path.getsize(out)
    print('[page] 已生成 %s（%d KB，%s，嵌入主图 %d 张）' % (out, size // 1024, '路线图已嵌入' if embedded else '未嵌入路线图', placed))
    if a.image and not embedded:
        print('[page] 提示：找不到路线图 %s，页面里没有路线图' % a.image)
    heads = len(re.findall(r'(?m)^### 图\s*\d+', common.find_section(common.split_sections(common.read_frontmatter(a.card)[1]), '主图拆解')))
    if heads > placed:
        print('[page] 提示：精读里有 %d 张主图的讲解，但只嵌入了 %d 张图；缺的用 figures.py crop --out "%s" 裁出来再生成。' % (heads, placed, os.path.dirname(out) + '/主图'))
    common.out({'ok': True, 'html': out, 'bytes': size, 'image_embedded': embedded, 'figures': placed})
    return 0


if __name__ == '__main__':
    sys.exit(main())
