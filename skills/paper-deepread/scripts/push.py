"""把一篇精读推到微信。

用法：
  push.py --card <精读.md> [--spec <spec.json>] [--image <技术路线图.png>] [--image-url <公网地址>]
          [--figures brief|full|none] [--only-figures] [--dry-run] [--secrets-file <文件>] [--result-json <文件>]

消息由精读文件和路线图描述 spec.json 生成（一句话总结 → 一行研究流程 → 技术路线图 → 精读内容），
所以推到微信的内容与归档的永远一致。

微信里默认只推主图拆解的简版（--figures brief，用户 2026-12-22 定的）：每张图保留流程、“这张图想说明什么”和
“怎么读”，逐个面板的讲解不推，但在这部分的开头写明完整讲解在哪两个文件里（精读.md 和 精读页.html）。
--figures full 推全部面板讲解：这一节很长，按“图”拆成小块，装不下的放到下一条消息；none 整节不推；
--only-figures 只推这一节（补做主图拆解之后用）。

技术路线图在消息里是一个等宽文字树状图（代码块）：Server酱 的消息页用等宽字体渲染代码块
（2026-12-22 实测），所以路线图不需要图片地址就能在微信里显示成带线条的流程。
Server酱 Turbo 不收本地图片（官方 FAQ：图片须引用公网 URL），所以没有 --image-url 时只给出路线图的保存路径。
SendKey 只从环境变量读；--secrets-file 只是把文件里的变量载入环境，任何输出都不会包含它。
退出码：0 已发送；1 发送失败；2 配置或文件错误。
"""
import argparse
import json
import os
import re
import sys
import time
import unicodedata
import urllib.error
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import common  # noqa: E402

MAX_BYTES = 30000      # Server酱单条上限 32768 字节，留出标题与换行余量
LAST_RESPONSE = {}    # 最近一次发送接口的返回；--result-json 会把它写盘
HARD_MAX = 32768
KEY_VARS = ('SERVERCHAN_SENDKEY', 'PUSHPLUS_TOKEN', 'WECOM_CORPID', 'WECOM_AGENTID', 'WECOM_SECRET')


def load_secrets(path):
    """Load KEY=VALUE lines into the environment. The values are never printed or logged."""
    path = os.path.expanduser(path) if path else path      # 配置里可以写 ~/.litskills/secrets.env 这样的路径
    if not path:
        return []
    loaded = []
    with open(path, encoding='utf-8') as f:
        for ln in f:
            m = re.match(r'\s*(?:export\s+)?([A-Z0-9_]+)\s*=\s*(.*?)\s*$', ln)
            if m and m.group(1) in KEY_VARS and m.group(1) not in os.environ:
                os.environ[m.group(1)] = m.group(2).strip('"\'')
                loaded.append(m.group(1))
    return loaded


def _cols(s):
    """Width in monospace columns: CJK and full-width characters take two."""
    return sum(2 if unicodedata.east_asian_width(ch) in 'WF' else 1 for ch in s)


def _wrap(text, limit):
    """Split one line so the code block never needs horizontal scrolling on a phone. A break after
    a clause mark (；，、) is preferred; otherwise the line is cut at the limit."""
    text = str(text or '').strip()
    parts = []
    while _cols(text) > limit:
        width, cut, mark = 0, 0, 0
        for i, ch in enumerate(text):
            width += 2 if unicodedata.east_asian_width(ch) in 'WF' else 1
            if width > limit:
                break
            cut = i + 1
            if ch in '；，、':
                mark = i + 1
        cut = mark if mark >= cut // 2 else max(cut, 1)
        parts.append(text[:cut].strip())
        text = text[cut:].strip()
    parts.append(text)
    return [p for p in parts if p]


def roadmap_tree(spec_path, limit=36):
    """The same spec that renders the PNG, drawn as a left-aligned tree inside a code block.

    Measured on 2026-12-22 on the real ServerChan message page: a code block renders in a
    monospace font and the tree lines line up. Only the left side is drawn on purpose: a box
    with a right border never lines up when Chinese and Latin text are mixed. Lines are wrapped
    to `limit` columns because code blocks do not wrap (36 columns plus the 4-column branch indent
    is about 300 px, measured against the message page on a 430 px wide viewport). Returns ''
    when there is no usable spec."""
    try:
        with open(spec_path, encoding='utf-8') as f:
            spec = json.load(f)
    except (OSError, ValueError):
        return ''
    stages = spec.get('stages') or []
    if not stages:
        return ''
    out = []
    for i, st in enumerate(stages):
        if i:
            out.append('  ▼')
        name = '%d %s' % (i + 1, str(st.get('name') or '').replace('`', '＇'))
        if spec.get('warn_last') and i == len(stages) - 1:
            name += '（作者结论）'
        out.append(name)
        lines = st.get('lines') or []
        for j, ln in enumerate(lines):
            branch = '  └ ' if j == len(lines) - 1 else '  ├ '
            for k, piece in enumerate(_wrap(ln, limit)):
                out.append((branch if k == 0 else '    ') + piece.replace('`', '＇'))
    details = spec.get('details') or []
    if details:
        out += ['', '细节']
        for j, d in enumerate(details):
            branch = '  └ ' if j == len(details) - 1 else '  ├ '
            for k, piece in enumerate(_wrap('%s：%s' % (d.get('title', ''), d.get('text', '')), limit)):
                out.append((branch if k == 0 else '    ') + piece.replace('`', '＇'))
    text = ['## 技术路线图', '', '```', '\n'.join(out), '```']
    if spec.get('flags'):
        text += ['', '；'.join(str(x) for x in spec['flags'])]
    return '\n'.join(text)


FIG_SECTION = '主图拆解'


def brief_figures(text, card):
    """The short form of the figure section for WeChat: where the full version is kept, then for each
    figure its heading, flow, purpose and how-to-read lines. Panel bullets stay in the note and the page."""
    keep, out = False, []
    for ln in text.splitlines():
        if re.match(r'^### 图\s*\d+', ln):
            keep = True
        if keep and (ln.startswith('### 图 ') or re.match(r'^\*\*图 \d+ 流程：\*\*', ln)
                     or ln.startswith(('**这张图想说明什么：**', '**怎么读：**'))):
            out.append(ln)
    if not out:
        return text                     # only the “no PDF” line, or nothing to shorten
    folder = os.path.dirname(os.path.abspath(card))
    note = '逐个面板的完整讲解在 %s 的“主图拆解”一节。' % os.path.join(folder, '精读.md')
    page = os.path.join(folder, '精读页.html')
    if os.path.isfile(page):
        note += '带图的版本是 %s。' % page
    return '\n\n'.join([note] + out)


def pieces(secs, figures, card):
    """Message pieces in order: (section heading, text, label). One per numbered section; the figure
    section is cut further at each figure so that a long one can spread over several messages. The
    label is shown only when a piece has to open a new message in the middle of its section."""
    out = []
    for h, t in secs:
        if not re.match(r'^\d+\.', h):
            continue
        is_fig = FIG_SECTION in h
        if is_fig and figures != 'full':
            if figures == 'brief':
                out.append((h, '### %s\n\n%s' % (h, brief_figures(t, card)), None))
            continue
        if is_fig:
            # Section headings are ### in the message, so headings inside the section go one level down.
            t = re.sub(r'(?m)^### (?=图 )', '#### ', t)
            blocks_ = [b for b in re.split(r'\n(?=#### 图 )', '\n' + t.strip()) if b.strip()]
            out.append((h, '### %s\n' % h + '\n\n'.join(blocks_[:2]), None))
            out += [(h, b, '**%s（续）**' % h) for b in blocks_[2:]]
        else:
            out.append((h, '### %s\n%s' % (h, t), None))
    return out


def build_messages(card, image, image_url, spec=None, figures='brief', only=None):
    """`only` is a section keyword (e.g. 主图拆解): just that section is pushed, as a supplement."""

    meta, body = common.read_frontmatter(card)
    secs = common.split_sections(body)
    one = common.find_section(secs, '一句话')
    tag = str(meta.get('id') or '')
    tag = tag.zfill(3) if tag.isdigit() else tag
    title = ('#' + tag + ' ' if tag else '') + str(meta.get('zh_title') or meta.get('oneliner') or meta.get('title') or '精读')
    if len(title) > 30:
        title = title[:29] + '…'
    info = [meta.get('venue') or '', meta.get('version') or '', str(meta.get('date') or '')]
    if meta.get('kind') in ('preprint', 'arxiv'):
        info.append('预印本')
    # Blank lines matter: on the message page a single newline is folded into one paragraph.
    head = ['**%s**' % meta.get('title'), '', ' · '.join(x for x in info if x), '']
    parts = [x for x in pieces(secs, figures, card) if not only or only in x[0]]
    if only:
        head += ['## %s（补充）' % parts[0][0].split('. ', 1)[-1]]
    else:
        head += ['## 一句话总结', one or '（精读文件里没有“一句话总结”一节）', '']
        flow = common.find_section(secs, '研究流程').strip()
        if flow:
            head += ['## 研究流程', flow, '']
        road = roadmap_tree(spec or os.path.join(os.path.dirname(os.path.abspath(card)), 'spec.json'))
        if road:
            head += [road, '']        # 文字版路线图：树状图在微信里直接显示，不需要图片地址
        elif image_url:
            head.append('![技术路线图](%s)' % image_url)
        elif image and os.path.isfile(image):
            head.append('技术路线图（图片）：%s' % os.path.abspath(image))
    page = os.path.join(os.path.dirname(os.path.abspath(card)), '精读页.html')
    has_fig = bool(re.search(r'(?m)^### 图\s*\d+', common.find_section(secs, FIG_SECTION)))
    if os.path.isfile(page) and not (has_fig and figures == 'brief'):
        head += ['图文版（路线图和主图嵌在页面里，可在微信里打开）：%s' % page]
    intro = '\n'.join(head + ['', '## 精读内容' if not only else ''])
    cont = '\n'.join(['**（续）%s**' % meta.get('title'), '', '## 精读内容（续）'])
    msgs, cur, nbytes = [], intro, len(intro.encode())
    for _, text, label in parts:
        b = len(text.encode())
        if nbytes + b > MAX_BYTES and nbytes > len(intro.encode()):
            msgs.append(cur)
            cur, nbytes = cont, len(cont.encode())
        if label and cur == cont:
            cur, nbytes = cur + '\n\n' + label, nbytes + len(('\n\n' + label).encode())
        cur, nbytes = cur + '\n\n' + text, nbytes + b + 2
    msgs.append(cur)
    if only:
        title += '·补充'
    return meta, title, msgs


def send_serverchan(key, title, desp):
    body = json.dumps({'title': title, 'desp': desp}, ensure_ascii=False).encode('utf-8')
    last = ''
    for attempt in range(2):
        req = urllib.request.Request('https://sctapi.ftqq.com/%s.send' % key, data=body,
                                     headers={'Content-Type': 'application/json', 'User-Agent': common.UA})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                resp = json.loads(r.read().decode('utf-8', 'replace'))
            if resp.get('code') == 0:
                LAST_RESPONSE.update(resp)
                return True, 'pushid=%s' % (resp.get('data') or {}).get('pushid')
            last = 'code=%s %s' % (resp.get('code'), str(resp.get('message'))[:200])
            LAST_RESPONSE.update(resp)
            if resp.get('code') not in (40001,):   # bad key is final; anything else is worth one retry
                time.sleep(3)
        except urllib.error.HTTPError as e:
            last = 'HTTP %s %s' % (e.code, e.read(200).decode('utf-8', 'replace'))
            time.sleep(3)
        except Exception as e:  # noqa: BLE001
            last = type(e).__name__
            time.sleep(3)
    return False, last.replace(key, '***')


def main():
    ap = argparse.ArgumentParser(description='把一篇精读推到微信')
    ap.add_argument('--card', required=True)
    ap.add_argument('--image')
    ap.add_argument('--spec', help='路线图描述 spec.json；默认用精读文件同目录下的那一份')
    ap.add_argument('--image-url', help='路线图的公网地址；有就把图片也放进消息')
    ap.add_argument('--figures', choices=('brief', 'full', 'none'), default='brief',
                    help='主图拆解一节怎么推：brief 简版（默认，每张图的流程、想说明什么、怎么读）；full 全部面板讲解；none 不推')
    ap.add_argument('--only-figures', action='store_true', help='只推“主图拆解”一节（补做主图拆解之后用）')
    ap.add_argument('--dry-run', action='store_true')
    ap.add_argument('--result-json', help='把最后一次发送接口的返回写进这个文件（含 pushid 与 readkey）')
    ap.add_argument('--secrets-file')
    a = ap.parse_args()
    if not os.path.isfile(a.card):
        common.out({'ok': False, 'error': '精读文件不存在', 'card': a.card})
        return 2
    meta, title, msgs = build_messages(a.card, a.image, a.image_url, a.spec, a.figures, FIG_SECTION if a.only_figures else None)
    sizes = [len(m.encode('utf-8')) for m in msgs]
    for i, m in enumerate(msgs):
        if sizes[i] > HARD_MAX:
            cut = m.rfind('\n', 0, HARD_MAX - 200)
            msgs[i] = m[:cut] + '\n\n（本条过长已截断，全文见归档的精读文件）'
            sizes[i] = len(msgs[i].encode('utf-8'))
    if a.dry_run:
        print('[push] 预览（不发送）：共 %d 条，%s 字节；主图拆解：%s' % (
            len(msgs), ' + '.join(str(s) for s in sizes), {'full': '完整', 'brief': '简版', 'none': '不推'}[a.figures]))
        for i, m in enumerate(msgs, 1):
            print('--- 第 %d 条，标题：%s%s ---' % (i, title, '（%d/%d）' % (i, len(msgs)) if len(msgs) > 1 else ''))
            print(m[:700] + ('…' if len(m) > 700 else ''))
        common.out({'ok': True, 'dry_run': True, 'parts': len(msgs), 'bytes': sizes, 'title': title})
        return 0
    loaded = load_secrets(a.secrets_file)
    key = os.environ.get('SERVERCHAN_SENDKEY')
    if not key:
        print('[push] 环境里没有 SERVERCHAN_SENDKEY%s。先加载你的密钥文件，再用 --secrets-file 指给它。' % (
            '（已从密钥文件载入 %s）' % ', '.join(loaded) if loaded else ''))
        common.out({'ok': False, 'error': 'no_sendkey'})
        return 2
    sent = []
    for i, m in enumerate(msgs, 1):
        t = title if len(msgs) == 1 else title[:26] + '（%d/%d）' % (i, len(msgs))
        ok, info = send_serverchan(key, t, m)
        sent.append({'part': i, 'ok': ok, 'info': info})
        print('[push] 第 %d 条：%s %s' % (i, '已发送' if ok else '失败', info))
        if not ok:
            if a.result_json and LAST_RESPONSE:
                with open(a.result_json, 'w', encoding='utf-8') as f:
                    json.dump(LAST_RESPONSE, f, ensure_ascii=False, indent=2)
            common.out({'ok': False, 'error': 'send_failed', 'sent': sent})
            return 1
    if a.result_json and LAST_RESPONSE:
        with open(a.result_json, 'w', encoding='utf-8') as f:
            json.dump(LAST_RESPONSE, f, ensure_ascii=False, indent=2)
    common.out({'ok': True, 'parts': len(msgs), 'bytes': sizes})
    return 0


if __name__ == '__main__':
    sys.exit(main())
