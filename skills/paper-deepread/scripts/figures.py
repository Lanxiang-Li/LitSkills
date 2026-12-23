"""把论文 PDF 里的主图找出来、取出图注、裁出图区、放大切块，供精读时逐个面板看图。

用法：
  figures.py locate --pdf 原文.pdf
      报告每张主图的图注在第几页（按“Figure N.”“Fig. N |”这类图注开头找）
  figures.py legend --pdf 原文.pdf --page 5 --n 2
      打印第 2 张主图的图注，包括排在下一页的续注
  figures.py crop --pdf 原文.pdf --page 5 --n 2 --out "<论文文件夹>/主图" [--box x0,y0,x1,y1]
      把第 2 张主图从第 5 页裁出来，存成 主图/图2.jpg；精读页会把它嵌在这张图的讲解前面
  figures.py zoom --pdf 原文.pdf --page 5 --n 2 --out /tmp/<临时目录> [--grid 2x2] [--box x0,y0,x1,y1]
      高分辨率渲染后切块，列出一组 PNG；用看图工具逐块看，才看得清坐标轴、图例和显著性标记

为什么要单独一个脚本：主图通常占满一页，整页缩小后给看图工具看，刻度、图例和星号都糊了；
而模型读多面板图本来就最容易看错。所以先裁出图区，再按网格放大分块看。图注通常自成一体
（画了什么、n 多少、误差线、检验方法），是讲图的第一依据；图用来确认版面、坐标轴和颜色。
看图得到的数字和说法写进精读时要标“（看图）”，verify.py 不拿它们去对原文。

--box 的四个数是页面宽、高的比例（0–1），顺序是左、上、右、下。不写 --box 时脚本按版面估计
图区：图注上方、正文（或刊头）以下的那一带（正文行又宽又高，图里的字小；刊头是相邻几页
同一位置重复出现的文字）。估计可能偏（图注排在图的侧面、图是横版旋转页时都会偏），
裁完要看一眼，不对就用 --box 修正。
退出码：0 成功；2 参数或文件错误；3 找不到图注，或渲染失败。
"""
import argparse
import html
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import common  # noqa: E402

LEGEND = re.compile(r'^\s*(Figure|Fig\.?)\s*(\d+)\s*[.|:]\s')
NOT_MAIN = re.compile(r'Extended Data|Supplement|Supporting', re.I)
PANEL = re.compile(r'^\s*\(([A-Z](?:\s*(?:and|[,–-])\s*[A-Z])*)\)\s')     # “(D)”“(F–H)”“(N and O)”这类面板标记
ZOOM_DPI, CROP_DPI, TILE_MAX = 300, 200, 1500
FIG_WIDTH = 1300     # 主图/图N.jpg 的最大宽度（像素）：够在手机上看清布局，又不至于把精读页撑得太大


def pages(pdf):
    rc, so, se = common.run(['pdfinfo', pdf], timeout=60)
    m = re.search(rb'Pages:\s+(\d+)', so)
    return int(m.group(1)) if rc == 0 and m else 0


def page_text_lines(pdf, page):
    rc, so, se = common.run(['pdftotext', '-enc', 'UTF-8', '-f', str(page), '-l', str(page), pdf, '-'], timeout=120)
    return so.decode('utf-8', 'replace').splitlines() if rc == 0 else []


def locate(pdf):
    total = pages(pdf)
    found = {}
    for page in range(1, total + 1):
        lines = page_text_lines(pdf, page)
        for i, ln in enumerate(lines):
            m = LEGEND.match(ln)
            if not m:
                continue
            prev = next((x for x in reversed(lines[:i]) if x.strip()), '')
            if NOT_MAIN.search(prev) or NOT_MAIN.search(ln[:m.start(1)]):
                continue                       # “Extended Data Figure 1.”这类不是主图
            found.setdefault(int(m.group(2)), page)
    return total, found


FOOTER = re.compile(r'^(?:\d+|ll|Article|https?://\S+|[A-Z][A-Za-z ]+ \| \(\d{4}\).*|\d{3,5} [A-Z].*, \d{4})\s*$')


def legend_lines(pdf, page, n):
    """The legend of figure n: its part on the figure page, then every paragraph on the next pages
    that opens with a “(X)” panel marker (that is how the continued legend is typeset)."""
    lines = page_text_lines(pdf, page)
    out, on, i, columns = [], False, 0, 0
    while i < len(lines):
        ln = lines[i]
        m = LEGEND.match(ln)
        if not on:
            if m and int(m.group(2)) == n:
                on = True
            else:
                i += 1
                continue
        if not ln.strip():
            # A blank inside the legend: a legend set in two columns puts the second column after a
            # blank line (and the page footer), and that column opens mid-sentence, with a lowercase
            # word. Body text that simply runs on from the previous page looks the same, so the legend
            # is allowed to continue this way only once.
            j = i + 1
            while j < len(lines) and (not lines[j].strip() or FOOTER.match(lines[j].strip())):
                j += 1
            nxt = lines[j].strip() if j < len(lines) else ''
            if nxt and columns < 1 and re.match(r'[a-z(]', nxt):
                columns += 1
                i = j
                continue
            break
        if 'legend continued' in ln.lower():
            break
        out.append(ln)
        i += 1
    if not out:
        return []
    total = pages(pdf)
    for p in (page + 1, page + 2):
        block = []
        for ln in page_text_lines(pdf, p) + ['']:
            if ln.strip():
                block.append(ln)
                continue
            # The continued legend is one paragraph that contains “(X)” panel markers; it may open
            # with the tail of the last panel of the previous page, so the marker need not be first.
            marks = [m for x in block if (m := PANEL.match(x))]
            if len(block) > 1 and marks and not LEGEND.match(block[0]):    # 下一张图的图注不算续注
                out += ['（续，第 %d 页）' % p] + block
            block = []
    return out


def page_lines(pdf, page):
    """Every text line of the page as (x0, y0, x1, y1, words, text, block_x), with page width and height in points."""
    rc, so, se = common.run(['pdftotext', '-bbox-layout', '-enc', 'UTF-8', '-f', str(page), '-l', str(page), pdf, '-'], timeout=120)
    if rc != 0:
        return None
    text = so.decode('utf-8', 'replace')
    pm = re.search(r'<page width="([\d.]+)" height="([\d.]+)"', text)
    if not pm:
        return None
    W, H = float(pm.group(1)), float(pm.group(2))
    out = []
    for b in re.finditer(r'<block xMin="([\d.]+)" yMin="([\d.]+)" xMax="([\d.]+)" yMax="([\d.]+)">(.*?)</block>', text, re.S):
        for ln in re.finditer(r'<line xMin="([\d.]+)" yMin="([\d.]+)" xMax="([\d.]+)" yMax="([\d.]+)">(.*?)</line>', b.group(5), re.S):
            words = [html.unescape(re.sub(r'<[^>]+>', '', w)) for w in re.findall(r'<word [^>]*>.*?</word>', ln.group(5), re.S)]
            if words:
                out.append((float(ln.group(1)), float(ln.group(2)), float(ln.group(3)), float(ln.group(4)),
                            len(words), ' '.join(words), (float(b.group(1)), float(b.group(3)))))
    return W, H, out


def header_bottom(pdf, page, lines, H):
    """Bottom of the running header (journal name, logo, page number): text near the top of this
    page that also sits at the same height on nearby pages. Odd and even pages mirror the header
    from left to right, so only the height has to match. None when there is no such text."""
    top = [ln for ln in lines if ln[3] <= 0.15 * H]
    total = pages(pdf)
    others = []
    for p in (page - 2, page - 1, page + 1, page + 2):
        res = page_lines(pdf, p) if 1 <= p <= total else None
        if res:
            others.append([ln for ln in res[2] if ln[3] <= 0.15 * H])
    need = 2 if len(others) >= 2 else 1        # 两个以上邻页都重复才算刊头，免得把图里的字母当成刊头

    def repeats(ln):
        return sum(any(o[5] == ln[5] and abs(o[1] - ln[1]) <= 2 and abs(o[3] - ln[3]) <= 2 for o in other) for other in others) >= need

    return max((ln[3] for ln in top if repeats(ln)), default=None)


def legend_end(lines, leg):
    """Bottom of the legend block that opens with the line `leg`: the lines that follow within less than
    about two line heights of the one before, in any column."""
    bottom, limit = leg[3], 2.2 * (leg[3] - leg[1])
    for y0, y1 in sorted((ln[1], ln[3]) for ln in lines if ln[1] >= leg[1] - 1):
        if y0 > bottom + limit:
            break
        bottom = max(bottom, y1)
    return bottom


def text_free_band(lines, H, header):
    """The tallest stretch of the page, below the header and above the footer, that holds no text line at
    all: that is where a figure without a text layer sits. Returns (height, (top, bottom))."""
    top = header + 4 if header is not None else 0.045 * H
    bottom, best, pos = top, 0, None
    for y0, y1 in sorted((ln[1], ln[3]) for ln in lines):
        if y1 <= top:
            continue
        if y0 - bottom > best:
            best, pos = y0 - bottom, (bottom, y0)
        bottom = max(bottom, y1)
    if 0.95 * H - bottom > best:
        best, pos = 0.95 * H - bottom, (bottom, 0.95 * H)
    return best or 0, pos


def find_figure(pdf, page, n):
    """Where figure n sits: (page, box, how), or (None, None, reason).

    The figure is the text-free band either above or below its legend, whichever is taller: most journals
    print the legend under the figure, some print it on top. When neither side has room, the figure is on
    a neighbouring page (Nature journals do this: a full-page figure followed by its legend on the next
    page), so the neighbours are searched for a tall text-free band."""
    res = page_lines(pdf, page)
    if not res:
        return None, None, '这一页取不到文字版面'
    W, H, lines = res
    legs = [ln for ln in lines if (m := LEGEND.match(ln[5])) and int(m.group(2)) == n]
    if not legs:
        return None, None, '这一页找不到“Figure %d”的图注开头' % n
    leg = legs[0]
    heights = sorted(ln[3] - ln[1] for ln in lines if ln[2] - ln[0] >= 0.3 * W and ln[4] >= 6)
    if not heights:
        return None, None, '这一页找不到正文行，无法判断图区'
    h_body = heights[len(heights) // 2]
    hb = header_bottom(pdf, page, lines, H)
    floor = (hb + 4) if hb is not None else 0.0

    def body(ln):
        return ln[4] >= 6 and ln[3] - ln[1] >= 0.8 * h_body and ln[2] - ln[0] >= 0.3 * W

    def overlaps(ln):
        return min(ln[2], leg[6][1]) - max(ln[0], leg[6][0]) >= 0.2 * min(ln[2] - ln[0], leg[6][1] - leg[6][0])

    y_leg = leg[1]
    above = [ln for ln in lines if floor < ln[3] <= y_leg - 1 and body(ln) and overlaps(ln)]
    top_a = (max(ln[3] for ln in above), '上接正文') if above else (
        (hb + 4, '上接刊头') if hb is not None else (0.045 * H, '上方到页边'))
    fig = [ln for ln in lines if ln[1] >= top_a[0] - 1 and ln[3] <= y_leg + 1]
    top = top_a
    if not above and fig:                                   # 图里的字比刊头还高时，以图为准
        top = (min(top_a[0], min(ln[1] for ln in fig) - 1), top_a[1])
    y_end = legend_end(lines, leg)
    below = [ln for ln in lines if ln[1] >= y_end + 1 and body(ln)]
    bot_b = min(ln[1] for ln in below) if below else 0.95 * H
    height_a, height_b = y_leg - top[0], bot_b - y_end
    if max(height_a, height_b) >= 0.08 * H:
        if height_a >= height_b:
            y0, y1, kind = top[0], y_leg, '图在图注上方，%s' % top[1]
        else:
            y0, y1, kind = y_end, bot_b, '图在图注下方，%s' % ('下接正文' if below else '下方到页边')
        fig = [ln for ln in lines if ln[1] >= y0 - 1 and ln[3] <= y1 + 1]
        # Left and right: the legend wraps at the width of its column(s), which is the width of the figure.
        span = [ln for ln in lines if ln[1] >= y0 - 1]
        x0, x1 = min(ln[0] for ln in span), max(ln[2] for ln in span)
        pad = 5.0
        return page, (max(0.0, x0 - pad) / W, max(0.0, y0 - pad) / H, min(W, x1 + pad) / W, min(H, y1) / H), '自动估计：%s' % kind

    # 这一行放不下：到相邻页找大段没有文字的区域
    total, cands = pages(pdf), []
    for p in (page - 1, page + 1, page - 2, page + 2):
        r = page_lines(pdf, p) if 1 <= p <= total else None
        if r:
            gap, pos = text_free_band(r[2], r[1], header_bottom(pdf, p, r[2], r[1]))
            if gap >= 0.2 * r[1]:
                cands.append((gap / r[1], p, pos, r))
    if cands:
        _, p, (y0, y1), r = max(cands, key=lambda c: c[0])
        pad = 5.0
        return p, (0.0, max(0.0, y0 - pad) / r[1], 1.0, min(r[1], y1) / r[1]), '自动估计：图注在第 %d 页，图在第 %d 页（按无文字区域找）' % (page, p)
    return None, None, '图注上下都没有放图的空间，相邻页也没有大段无文字的区域；用 zoom --page %d 整页切块看，再用 --box 指定图区' % page


LOW_MARK = re.compile(r'(?<![\w(.:-])[a-z](?:,\s*[a-z])*(?=\s+[A-Z0-9(])')       # “. a Mapping” “. j, l Mean”


def legend_panel_letters(lines):
    """Panel letters a legend covers, whichever way it marks them: “(A) …”, “(F–H) …” at the start of a
    line, or the Nature style of a lone lowercase letter before each panel sentence."""
    letters = set()
    for x in lines:
        if m := PANEL.match(x):
            letters |= set(panel_letters(m.group(1)))
    text = '\n'.join(lines)
    letters |= {c.upper() for mm in LOW_MARK.finditer(text) for c in re.findall(r'[a-z]', mm.group(0))}
    letters |= {c.upper() for c in re.findall(r'\(([a-z])\)', text)}
    return letters


def panel_letters(mark):
    """“D–F” → D E F；“N and O” → N O. Used to report which panels a legend covers."""
    letters = []
    for part in re.split(r'\s*(?:and|,)\s*', mark):
        ab = re.split(r'\s*[–-]\s*', part)
        if len(ab) == 2 and all(len(x) == 1 for x in ab):
            letters += [chr(c) for c in range(ord(ab[0]), ord(ab[1]) + 1)]
        else:
            letters += re.findall(r'[A-Z]', part)
    return letters


def parse_box(s):
    if not s:
        return None
    try:
        vals = [float(x) for x in s.split(',')]
    except ValueError:
        return None
    if len(vals) != 4 or not all(0 <= v <= 1 for v in vals) or vals[0] >= vals[2] or vals[1] >= vals[3]:
        return None
    return tuple(vals)


def render(pdf, page, dpi, tmp_prefix):
    os.makedirs(os.path.dirname(tmp_prefix), exist_ok=True)
    rc, so, se = common.run(['pdftoppm', '-f', str(page), '-l', str(page), '-r', str(dpi), '-png', '-singlefile', pdf, tmp_prefix], timeout=240)
    path = tmp_prefix + '.png'
    if rc != 0 or not os.path.isfile(path):
        return None
    return path


def crop_frac(im, box):
    w, h = im.size
    return im.crop((int(box[0] * w), int(box[1] * h), int(box[2] * w), int(box[3] * h)))


def trim_white(im, pad=14):
    """Cut the blank margins around the figure so the saved image is the figure itself."""
    w, h = im.size
    try:
        from PIL import ImageChops
        diff = ImageChops.difference(im, Image.new('RGB', im.size, (255, 255, 255))).convert('L')
        bb = diff.point(lambda v: 255 if v > 18 else 0).getbbox()
    except Exception:  # noqa: BLE001 - trimming is a convenience; keep the untrimmed image if it fails
        return im
    return im.crop((max(0, bb[0] - pad), max(0, bb[1] - pad), min(w, bb[2] + pad), min(h, bb[3] + pad))) if bb else im


def cmd_locate(a):
    total, found = locate(a.pdf)
    if not total:
        print('[figures] 读不了这个 PDF（pdfinfo 失败）')
        common.out({'ok': False, 'error': 'pdfinfo_failed'})
        return 2
    missing = [n for n in range(1, (max(found) if found else 0) + 1) if n not in found]
    print('[figures] 共 %d 页；主图 %d 张（按图注开头找，图注所在页）：' % (total, len(found)))
    for n in sorted(found):
        print('  图 %d：第 %d 页' % (n, found[n]))
    if missing:
        print('[figures] 这些图号没找到图注，可能编号不连续，或图注开头不是“Figure N.”的写法：%s' % missing)
    if not found:
        print('[figures] 一张主图都没找到。可能是扫描版，或图注写法特殊：用 pdftotext 看几页，再用 zoom --page 逐页看。')
    common.out({'ok': bool(found), 'pages': total, 'figures': {str(n): p for n, p in sorted(found.items())}, 'missing': missing})
    return 0 if found else 3


def cmd_legend(a):
    lines = legend_lines(a.pdf, a.page, a.n)
    if not lines:
        print('[figures] 第 %d 页上找不到“Figure %d”开头的图注。' % (a.page, a.n))
        common.out({'ok': False, 'error': 'legend_not_found', 'page': a.page, 'figure': a.n})
        return 3
    print('[figures] 图 %d 的图注（第 %d 页%s）：' % (a.n, a.page, '及续页' if any('（续' in x for x in lines) else '，没有续页'))
    for ln in lines:
        print(ln)
    panels = sorted(legend_panel_letters(lines))
    common.out({'ok': True, 'figure': a.n, 'page': a.page, 'lines': len(lines), 'panels': panels})
    return 0


def cmd_crop(a):
    from PIL import Image
    box, page, how = parse_box(a.box), a.page, None
    if box is None:
        page, box, how = find_figure(a.pdf, a.page, a.n)
    if box is None:
        print('[figures] %s' % how)
        common.out({'ok': False, 'error': 'box_unknown', 'page': a.page})
        return 3
    src = render(a.pdf, page, CROP_DPI, os.path.join('/tmp', 'litskills-figures-%d' % os.getpid(), 'crop'))
    if not src:
        print('[figures] 这一页渲染失败（pdftoppm）')
        common.out({'ok': False, 'error': 'render_failed', 'page': page})
        return 3
    with Image.open(src) as im:
        fig = trim_white(crop_frac(im.convert('RGB'), box))
        if fig.size[0] > FIG_WIDTH:
            fig = fig.resize((FIG_WIDTH, int(fig.size[1] * FIG_WIDTH / fig.size[0])), Image.LANCZOS)
        os.makedirs(a.out, exist_ok=True)
        path = os.path.join(a.out, '图%d.jpg' % a.n)
        fig.save(path, 'JPEG', quality=86, optimize=True)
    try:
        os.remove(src)
    except OSError:
        pass
    print('[figures] 图 %d 已裁出：%s（%d×%d 像素；第 %d 页，范围 左%.2f 上%.2f 右%.2f 下%.2f；%s）' % (
        a.n, path, fig.size[0], fig.size[1], page, box[0], box[1], box[2], box[3], how or '按 --box'))
    print('[figures] 用看图工具检查这张裁图：图区完整、没把刊头或正文裁进来才算好；不对就用 --box 左,上,右,下 重裁。')
    common.out({'ok': True, 'figure': a.n, 'page': page, 'image': path, 'box': [round(v, 4) for v in box],
                'size': list(fig.size)})
    return 0


def cmd_zoom(a):
    box, page, why = parse_box(a.box), a.page, None
    if box is None and a.n:
        page, box, why = find_figure(a.pdf, a.page, a.n)
        if box is None:
            print('[figures] 图区估计失败（%s），改为整页切块。' % why)
    if box is None:
        box, page = (0.0, 0.0, 1.0, 1.0), a.page
    elif why:
        print('[figures] %s' % why)
    m = re.match(r'^(\d+)[xX×](\d+)$', a.grid)
    if not m:
        print('[figures] --grid 要写成 2x2 这样的“行×列”')
        return 2
    rows, cols = int(m.group(1)), int(m.group(2))
    from PIL import Image
    src = render(a.pdf, page, ZOOM_DPI, os.path.join('/tmp', 'litskills-figures-%d' % os.getpid(), 'zoom'))
    if not src:
        print('[figures] 这一页渲染失败（pdftoppm）')
        common.out({'ok': False, 'error': 'render_failed', 'page': page})
        return 3
    os.makedirs(a.out, exist_ok=True)
    tiles = []
    with Image.open(src) as im:
        im = im.convert('RGB')
        W, H = im.size
        x0, y0, x1, y1 = box[0] * W, box[1] * H, box[2] * W, box[3] * H
        tw, th = (x1 - x0) / cols, (y1 - y0) / rows
        ov = 0.08                                   # 块与块之间留一点重叠，贴边的小字不会被切开
        for r in range(rows):
            for c in range(cols):
                l, t = max(x0, x0 + c * tw - ov * tw), max(y0, y0 + r * th - ov * th)
                rr, b = min(x1, x0 + (c + 1) * tw + ov * tw), min(y1, y0 + (r + 1) * th + ov * th)
                tile = im.crop((int(l), int(t), int(rr), int(b)))
                if max(tile.size) > TILE_MAX:
                    k = TILE_MAX / max(tile.size)
                    tile = tile.resize((int(tile.size[0] * k), int(tile.size[1] * k)), Image.LANCZOS)
                path = os.path.join(a.out, 'p%03d_r%dc%d.png' % (page, r + 1, c + 1))
                tile.save(path, 'PNG', optimize=True)
                tiles.append({'tile': 'r%dc%d' % (r + 1, c + 1), 'path': path, 'size': list(tile.size),
                              'box': [round(l / W, 3), round(t / H, 3), round(rr / W, 3), round(b / H, 3)]})
    try:
        os.remove(src)
    except OSError:
        pass
    print('[figures] 第 %d 页已放大切块（%d dpi，%d 行 × %d 列，块与块之间有重叠），按顺序用看图工具看：' % (page, ZOOM_DPI, rows, cols))
    for t in tiles:
        print('  %s  %s  %d×%d' % (t['tile'], t['path'], t['size'][0], t['size'][1]))
    common.out({'ok': True, 'page': page, 'tiles': tiles})
    return 0


def main():
    ap = argparse.ArgumentParser(description='找出论文 PDF 里的主图：定位、取图注、裁图区、放大切块')
    sub = ap.add_subparsers(dest='cmd', required=True)
    p = sub.add_parser('locate')
    p.add_argument('--pdf', required=True)
    for name in ('legend', 'crop', 'zoom'):
        p = sub.add_parser(name)
        p.add_argument('--pdf', required=True)
        p.add_argument('--page', type=int, required=True, help='PDF 页码，从 1 数')
        p.add_argument('--n', type=int, required=(name != 'zoom'), help='第几张主图')
        if name == 'crop':
            p.add_argument('--box', help='图区范围：左,上,右,下，各为页面宽高的比例；不写则自动估计')
        if name == 'zoom':
            p.add_argument('--box', help='图区范围：左,上,右,下，各为页面宽高的比例；不写则自动估计')
            p.add_argument('--grid', default='2x2', help='切成几行×几列，默认 2x2')
        if name != 'legend':
            p.add_argument('--out', required=True)
    a = ap.parse_args()
    if not os.path.isfile(a.pdf):
        common.out({'ok': False, 'error': 'pdf_not_found', 'pdf': a.pdf})
        return 2
    if getattr(a, 'box', None) and parse_box(a.box) is None:
        print('[figures] --box 要写成 0.1,0.2,0.9,0.8 这样的四个 0–1 的数（左,上,右,下）')
        return 2
    return {'locate': cmd_locate, 'legend': cmd_legend, 'crop': cmd_crop, 'zoom': cmd_zoom}[a.cmd](a)


if __name__ == '__main__':
    sys.exit(main())
