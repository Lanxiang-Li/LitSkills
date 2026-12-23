"""从各篇精读文件生成总表、Excel 和启示汇总。

用法：ledger.py rebuild <课题文件夹>

总表不是手工维护的：每一行都是某篇 papers/NNN_*/精读.md 文件头字段的投影。这样同一篇重跑
只会更新那一行，精读文件也永远是唯一的事实来源。每格文字有长度上限，超了会被截断并提示 ——
单元格一旦变长，表就没法看了，细节应该留在精读文件里。
"""
import argparse
import csv
import datetime
import glob
import os
import re
import sys
from xml.sax.saxutils import escape

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import common  # noqa: E402

COLS = [('#', 'id', 6), ('日期', 'date', 12), ('标题', 'title', 48), ('来源/版本', '_src', 16), ('类型', 'type', 9),
        ('标签', 'tags', 20), ('一句话总结', 'oneliner', 40), ('创新点', 'novelty', 30), ('不足', 'limitation', 30),
        ('对本课题的启示', 'insight', 30), ('可借鉴', 'borrow', 24)]
CELL_MAX = 80
TAGS_MAX = 48


def fmt_id(v):
    s = str(v if v is not None else '')
    return s.zfill(3) if s.isdigit() else s


def clip(s, n=CELL_MAX):
    s = re.sub(r'\s+', ' ', str(s or '')).strip().replace('|', '／')
    return s if len(s) <= n else s[:n - 1] + '…'


def load_cards(project):
    cards = []
    for d in sorted(glob.glob(os.path.join(project, 'papers', '*'))):
        if not re.match(r'\d{3}_', os.path.basename(d)):
            continue
        path = os.path.join(d, '精读.md')
        if not os.path.isfile(path):
            continue
        meta, body = common.read_frontmatter(path)
        row = {key: meta.get(key) for _, key, _ in COLS if not key.startswith('_')}
        row['_src'] = ' / '.join(str(x) for x in (meta.get('venue') or '', meta.get('version') or '') if x)
        row['_link'] = meta.get('link') or ('https://doi.org/' + meta.get('doi') if meta.get('doi') else '')
        row['_insight'] = common.find_section(common.split_sections(body), '对本课题的启示')
        row['_path'] = d
        tg = meta.get('tags') or []
        row['tags'] = '、'.join(str(x).strip() for x in tg) if isinstance(tg, list) else str(tg).strip()
        row['_untagged'] = not row['tags']
        row['_problems'] = [k for k in ('id', 'title', 'date', 'oneliner', 'novelty', 'limitation', 'insight', 'borrow') if not meta.get(k)]
        cards.append(row)
    try:
        cards.sort(key=lambda r: int(str(r.get('id')) or 0))
    except ValueError:
        pass
    return cards


def table_md(cards):
    lines = ['| ' + ' | '.join(c[0] for c in COLS) + ' |', '|' + '---|' * len(COLS)]
    for r in cards:
        title = '[%s](%s)' % (clip(r['title']), r['_link']) if r['_link'] else clip(r['title'])
        cells = [fmt_id(r.get('id')), clip(r.get('date'), 12), title] + [clip(r.get(k), TAGS_MAX if k == 'tags' else CELL_MAX) for _, k, _ in COLS[3:]]
        lines.append('| ' + ' | '.join(cells) + ' |')
    return '\n'.join(lines)


def pending(project):
    out = []
    for d in sorted(glob.glob(os.path.join(project, 'papers', '待补全文_*'))):
        if os.path.isdir(d):
            out.append(os.path.basename(d))
    return out


def insights_md(cards, name):
    lines = ['# 启示汇总：%s' % name, '', '> 由脚本从各篇精读的“对本课题的启示”一节汇出，请改精读文件后重新生成。', '']
    n = 0
    for r in cards:
        if r['_insight']:
            n += 1
            lines += ['## #%s %s' % (fmt_id(r.get('id')), clip(r['title'], 60)), '', r['_insight'], '']
    if not n:
        lines.append('（还没有带启示的精读）')
    return '\n'.join(lines)


def write_xlsx(path, rows):
    """Minimal single-sheet workbook written by hand, so no extra Python package is needed."""
    ns = 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'
    rn = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships'
    cell = lambda v, s: '<c s="%d" t="inlineStr"><is><t xml:space="preserve">%s</t></is></c>' % (s, escape(str(v)))
    sheet = ['<?xml version="1.0" encoding="UTF-8" standalone="yes"?>', '<worksheet xmlns="%s">' % ns, '<cols>',
             ''.join('<col min="%d" max="%d" width="%d" customWidth="1"/>' % (i + 1, i + 1, w) for i, (_, _, w) in enumerate(COLS)),
             '</cols><sheetData>']
    for i, r in enumerate(rows, 1):
        sheet.append('<row r="%d">%s</row>' % (i, ''.join(cell(v, 1 if i == 1 else 2) for v in r)))
    sheet.append('</sheetData></worksheet>')
    styles = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?><styleSheet xmlns="%s">'
              '<fonts count="2"><font><sz val="11"/><name val="Calibri"/></font><font><b/><sz val="11"/><name val="Calibri"/></font></fonts>'
              '<fills count="2"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/></fill></fills>'
              '<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>'
              '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
              '<cellXfs count="3"><xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>'
              '<xf numFmtId="0" fontId="1" fillId="0" borderId="0" xfId="0" applyFont="1" applyAlignment="1"><alignment wrapText="1" vertical="top"/></xf>'
              '<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0" applyAlignment="1"><alignment wrapText="1" vertical="top"/></xf>'
              '</cellXfs><cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles></styleSheet>' % ns)
    types = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
             '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
             '<Default Extension="xml" ContentType="application/xml"/>'
             '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
             '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
             '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/></Types>')
    rels = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/></Relationships>')
    wb = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?><workbook xmlns="%s" xmlns:r="%s"><sheets>'
          '<sheet name="文献总表" sheetId="1" r:id="rId1"/></sheets></workbook>' % (ns, rn))
    wb_rels = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
               '<Relationship Id="rId1" Type="%s/worksheet" Target="worksheets/sheet1.xml"/>'
               '<Relationship Id="rId2" Type="%s/styles" Target="styles.xml"/></Relationships>' % (rn, rn))
    import zipfile
    with zipfile.ZipFile(path, 'w', zipfile.ZIP_DEFLATED) as z:
        z.writestr('[Content_Types].xml', types)
        z.writestr('_rels/.rels', rels)
        z.writestr('xl/workbook.xml', wb)
        z.writestr('xl/_rels/workbook.xml.rels', wb_rels)
        z.writestr('xl/styles.xml', styles)
        z.writestr('xl/worksheets/sheet1.xml', '\n'.join(sheet))


def main():
    ap = argparse.ArgumentParser(description='从各篇精读文件生成总表、Excel 和启示汇总')
    ap.add_argument('cmd', choices=['rebuild'])
    ap.add_argument('project')
    a = ap.parse_args()
    project = os.path.abspath(a.project)
    if not os.path.isdir(project):
        common.out({'ok': False, 'error': '课题文件夹不存在', 'path': project})
        return 2
    brief, _ = common.read_frontmatter(os.path.join(project, '课题.md'))
    cards = load_cards(project)
    for r in cards:
        for k in r['_problems']:
            print('[ledger] 提示：#%s 的精读文件头缺少字段 %s' % (r.get('id'), k))
        if r['_untagged']:
            print('[ledger] 提示：#%s 的精读文件头还没有 tags（标签），在知识库里按主题找不到它' % r.get('id'))
    table = table_md(cards)
    head = ['# 文献总表：%s' % (brief.get('name') or os.path.basename(project)), '',
            '> 共 %d 篇，由 ledger.py 从各篇 `papers/NNN_*/精读.md` 生成于 %s。要改内容请改精读文件，再重新生成。' % (
                len(cards), datetime.date.today().isoformat()), '']
    pend = pending(project)
    if pend:
        head += ['## 待补全文', '', '把 PDF 放进对应文件夹后再说“继续精读”即可。', ''] + ['- %s' % p for p in pend] + ['']
    head += ['## 总表', '', table, '']
    with open(os.path.join(project, '文献总表.md'), 'w', encoding='utf-8') as f:
        f.write('\n'.join(head))
    rows = [[c[0] for c in COLS]] + [[fmt_id(r.get('id'))] + [clip(r.get(k), TAGS_MAX if k == 'tags' else CELL_MAX) for _, k, _ in COLS[1:]] for r in cards]
    csv_path, xlsx_path = os.path.join(project, '文献总表.csv'), os.path.join(project, '文献总表.xlsx')
    with open(csv_path, 'w', encoding='utf-8-sig', newline='') as f:
        csv.writer(f).writerows(rows)
    try:
        write_xlsx(xlsx_path, rows)
    except Exception as e:  # noqa: BLE001 - Excel is a convenience export; the table itself is already written
        print('[ledger] Excel 导出失败（%s），Markdown 与 CSV 已生成' % type(e).__name__)
        xlsx_path = None
    with open(os.path.join(project, '启示汇总.md'), 'w', encoding='utf-8') as f:
        f.write(insights_md(cards, brief.get('name') or os.path.basename(project)) + '\n')
    print('[ledger] 已更新：文献总表.md（%d 篇）、文献总表.csv、%s、启示汇总.md%s' % (
        len(cards), '文献总表.xlsx' if xlsx_path else '（Excel 未生成）', '，待补全文 %d 篇' % len(pend) if pend else ''))
    common.out({'ok': True, 'papers': len(cards), 'pending': pend, 'project': project, 'xlsx': bool(xlsx_path),
                'problems': {str(r.get('id')): r['_problems'] for r in cards if r['_problems']}})
    return 0


if __name__ == '__main__':
    sys.exit(main())
