"""把结构化描述渲染成中文技术路线图（PNG）。

用法：
  roadmap.py spec.json --out 技术路线图.png [--check 精读.md]

为什么先写描述再渲染：图上的每句话都必须能在精读文件里找到（--check 强制这一点），版式由
模板决定。这样路线图不会说出精读里没有的话，也不会因为换一次模型就换一种画法。
渲染用本机 Chrome 的无头模式截图，不依赖外部接口。退出码：0 成功；2 描述不合格；3 没通过核对。
"""
import argparse
import html
import json
import os
import re
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import common  # noqa: E402

LIMITS = {'title': 40, 'subtitle': 70, 'name': 8, 'line': 24, 'detail_title': 8, 'text': 40, 'flag': 44}
BROWSERS = ('google-chrome', 'chromium', 'chromium-browser', 'microsoft-edge')

CSS = """
*{box-sizing:border-box}
body{margin:0;background:#fff;color:#1b2733;font-family:"Noto Sans CJK SC","Droid Sans Fallback","Noto Sans SC",sans-serif}
.wrap{width:1200px;padding:36px 40px 30px}
h1{font-size:46px;margin:0 0 6px}
.sub{font-size:29px;color:#566270;margin:0 0 26px}
.row{display:flex;align-items:center;justify-content:center;margin:0 0 8px}
.box{width:520px;border:4px solid #2F6DB3;border-radius:18px;background:#EEF4FB;padding:22px 24px;text-align:center}
.name{font-size:40px;font-weight:700;color:#1F4E8C;margin-bottom:8px}
.line{font-size:34px;line-height:1.45}
.arrow{width:70px;text-align:center;font-size:64px;color:#2F6DB3;line-height:1}
.down{text-align:center;font-size:54px;color:#2F6DB3;line-height:1.1;margin:-4px 0 4px}
.grid{display:grid;gap:16px;margin-top:22px}
.card{border:3px solid #B9CBE3;border-radius:14px;padding:16px 20px;background:#FAFBFD}
.t{font-size:32px;font-weight:700;color:#1F4E8C;margin-bottom:6px}
.x{font-size:30px;line-height:1.45}
.flags{margin-top:20px;font-size:26px;color:#66727d;line-height:1.5}
.warn{border-color:#C0392B;background:#FDF0EE}
.warn .name{color:#A93226}
"""


def validate(spec):
    errs = []
    if not isinstance(spec, dict):
        return ['spec 必须是一个对象']
    for k in ('title', 'stages'):
        if not spec.get(k):
            errs.append('缺少 %s' % k)
    if errs:
        return errs
    if len(spec['title']) > LIMITS['title']:
        errs.append('title 超过 %d 字' % LIMITS['title'])
    if len(spec.get('subtitle', '')) > LIMITS['subtitle']:
        errs.append('subtitle 超过 %d 字' % LIMITS['subtitle'])
    st = spec['stages']
    if not isinstance(st, list) or not 2 <= len(st) <= 6:
        errs.append('stages 需要 2 到 6 个')
        return errs
    for i, s in enumerate(st, 1):
        name, lines = s.get('name', ''), s.get('lines')
        if not 1 <= len(name) <= LIMITS['name']:
            errs.append('第 %d 段的名称需要 1 到 %d 字：%r' % (i, LIMITS['name'], name))
        if not isinstance(lines, list) or not 1 <= len(lines) <= 3:
            errs.append('第 %d 段需要 1 到 3 行' % i)
            continue
        for ln in lines:
            if not isinstance(ln, str) or not 1 <= len(ln) <= LIMITS['line']:
                errs.append('第 %d 段有超长或空行（上限 %d 字）：%r' % (i, LIMITS['line'], ln))
    det = spec.get('details') or []
    if len(det) > 4:
        errs.append('details 最多 4 个')
    for d in det:
        if len(d.get('title', '')) > LIMITS['detail_title'] or len(d.get('text', '')) > LIMITS['text']:
            errs.append('details 有超长项（标题 ≤%d 字，正文 ≤%d 字）：%r' % (LIMITS['detail_title'], LIMITS['text'], d))
    flags = spec.get('flags') or []
    if len(flags) > 3 or any(len(f) > LIMITS['flag'] for f in flags):
        errs.append('flags 最多 3 条，每条 ≤%d 字' % LIMITS['flag'])
    return errs


def flat(s):
    """Drop Markdown emphasis and link syntax before comparing, so bolding a few words in the
    note does not make an otherwise verbatim sentence count as missing."""
    s = re.sub(r'\[([^\]]*)\]\([^)]*\)', r'\1', s or '')
    return common.norm_text(s.replace('*', '').replace('`', ''))


def check_against_note(spec, note_text):
    hay = flat(note_text)
    pieces = [ln for s in spec['stages'] for ln in s['lines']] + [d.get('text', '') for d in spec.get('details') or []]
    return [p for p in pieces if flat(p) not in hay]


def render_html(spec):
    e = html.escape
    rows = [spec['stages'][i:i + 2] for i in range(0, len(spec['stages']), 2)]
    warn_last = bool(spec.get('warn_last'))
    parts = ['<div class="wrap">', '<h1>%s</h1>' % e(spec['title'])]
    if spec.get('subtitle'):
        parts.append('<p class="sub">%s</p>' % e(spec['subtitle']))
    for r_i, row in enumerate(rows):
        if r_i:
            parts.append('<div class="down">↓</div>')
        parts.append('<div class="row">')
        for b_i, s in enumerate(row):
            if b_i:
                parts.append('<div class="arrow">→</div>')
            last = r_i == len(rows) - 1 and b_i == len(row) - 1
            cls = 'box warn' if warn_last and last else 'box'
            parts.append('<div class="%s"><div class="name">%s</div>%s</div>' % (
                cls, e(s['name']), ''.join('<div class="line">%s</div>' % e(ln) for ln in s['lines'])))
        parts.append('</div>')
    det = spec.get('details') or []
    if det:
        cols = 2 if len(det) == 4 else len(det)
        parts.append('<div class="grid" style="grid-template-columns:repeat(%d,1fr)">' % cols)
        for d in det:
            parts.append('<div class="card"><div class="t">%s</div><div class="x">%s</div></div>' % (e(d.get('title', '')), e(d.get('text', ''))))
        parts.append('</div>')
    flags = spec.get('flags') or []
    if flags:
        parts.append('<p class="flags">%s</p>' % e('；'.join(flags)))
    parts.append('</div>')
    return '\n'.join(parts), len(rows), (2 if len(det) == 4 else (1 if det else 0))


def estimate_height(spec, rows, drows):
    stage_lines = sum(len(s['lines']) for s in spec['stages'])
    det_lines = sum(min(3, 1 + len(d.get('text', '')) // 16) for d in spec.get('details') or [])
    h = 170 + rows * 130 + stage_lines * 52 + (rows - 1) * 70 + 30 + drows * 70 + det_lines * 46 + 40 * len(spec.get('flags') or []) + 120
    return int(h)


def trim_bottom(png):
    """The screenshot has a fixed window height; cut the blank strip below the content."""
    try:
        from PIL import Image, ImageChops
        im = Image.open(png)
        bbox = ImageChops.invert(im.convert('L')).getbbox()
        if bbox and bbox[3] + 80 < im.height:
            im.crop((0, 0, im.width, min(im.height, bbox[3] + 80))).save(png)
        return im.width, Image.open(png).height
    except Exception:  # noqa: BLE001 - trimming is cosmetic
        return None, None


def main():
    ap = argparse.ArgumentParser(description='把结构化描述渲染成中文技术路线图（PNG）')
    ap.add_argument('spec')
    ap.add_argument('--out', required=True)
    ap.add_argument('--check', help='精读文件路径：图上每句话都必须在里面出现')
    a = ap.parse_args()
    with open(a.spec, encoding='utf-8') as f:
        try:
            spec = json.load(f)
        except ValueError as e:
            print('[roadmap] spec 不是合法 JSON：%s' % e)
            return 2
    errs = validate(spec)
    if errs:
        for e in errs:
            print('[roadmap] 不合格：%s' % e)
        common.out({'ok': False, 'error': 'invalid_spec', 'problems': errs})
        return 2
    if a.check:
        with open(a.check, encoding='utf-8') as f:
            missing = check_against_note(spec, f.read())
        if missing:
            print('[roadmap] 下面这些话在精读文件里找不到，请改图或先补进精读：')
            for m in missing:
                print('  - %s' % m)
            common.out({'ok': False, 'error': 'not_in_note', 'missing': missing})
            return 3
        print('[roadmap] 图上 %d 句话都能在精读文件里找到' % (
            sum(len(s['lines']) for s in spec['stages']) + len(spec.get('details') or [])))
    page, rows, drows = render_html(spec)
    width, height = 1200, estimate_height(spec, rows, drows)
    with tempfile.TemporaryDirectory(prefix='litroadmap-') as tmp:
        hp = os.path.join(tmp, 'roadmap.html')
        with open(hp, 'w', encoding='utf-8') as f:
            f.write('<!doctype html><html lang="zh"><head><meta charset="utf-8"><style>%s</style></head><body>%s</body></html>' % (CSS, page))
        out_png = os.path.abspath(a.out)
        os.makedirs(os.path.dirname(out_png), exist_ok=True)
        rc, so, se = 127, b'', ''
        for exe in BROWSERS:
            cmd = [exe, '--headless=new', '--no-sandbox', '--disable-gpu', '--hide-scrollbars',
                   '--force-device-scale-factor=2', '--window-size=%d,%d' % (width, height),
                   '--screenshot=' + out_png, 'file://' + hp]
            rc, so, se = common.run(cmd, timeout=120)
            if rc == 0:
                break
            if rc == 127:
                continue
            print('[roadmap] %s 退出码 %s：%s' % (exe, rc, se[-300:]))
        if rc != 0 or not os.path.exists(out_png):
            common.out({'ok': False, 'error': 'render_failed', 'rc': rc, 'hint': '本机没有可用的 Chrome/Chromium 无头模式'})
            return 4
    w, h = trim_bottom(out_png)
    print('[roadmap] 已生成 %s（%s×%s，%d KB）' % (out_png, w, h, os.path.getsize(out_png) // 1024))
    common.out({'ok': True, 'png': out_png, 'width': w, 'height': h, 'bytes': os.path.getsize(out_png),
                'boxes': len(spec['stages']), 'details': len(spec.get('details') or [])})
    return 0


if __name__ == '__main__':
    sys.exit(main())
