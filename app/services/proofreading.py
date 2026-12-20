"""Round-trip a single revision of a subtitle or dubbing document."""
import io
import json
import re
import zipfile
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape

MAX_BYTES = 8 * 1024 * 1024
HEADERS = ['#', 'Start / 开始', 'End / 结束', 'Source / 原文', 'Translation / 当前译文', 'Revision / 修订译文']
FIELDS = ['number', 'start', 'end', 'source', 'translation', 'revision']
NS = 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'
REL = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships'


def check(ok, reason='invalid'):
    if not ok:
        raise ValueError(reason)


def stamp(seconds):
    hours, rest = divmod(round(seconds * 1000), 3600000)
    minutes, rest = divmod(rest, 60000)
    return f'{hours:02}:{minutes:02}:{rest // 1000:02},{rest % 1000:03}'


def table(view):
    return [[str(row['index'] + 1), stamp(row['start']), stamp(row['end']),
             row.get('source_text') or '', row['target_text'], ''] for row in view['rows']]


def workbook(tag, rows):
    # Always write strings, including cells starting with "=". The last column
    # is preformatted as text so Excel preserves numbers and leading zeros.
    sheet = [f'<worksheet xmlns="{NS}"><sheetViews><sheetView workbookViewId="0">'
             '<pane ySplit="2" topLeftCell="A3" state="frozen"/></sheetView></sheetViews>'
             '<cols><col min="1" max="1" width="8" customWidth="1"/>'
             '<col min="2" max="3" width="18" customWidth="1"/>'
             '<col min="4" max="6" width="48" customWidth="1"/></cols><sheetData>']
    for i, row in enumerate([[tag], HEADERS, *rows], 1):
        sheet.append(f'<row r="{i}">')
        for col, value in zip('ABCDEF', row):
            check(len(value) <= 32767, 'size')
            style = 2 if i == 2 else 1
            sheet.append(f'<c r="{col}{i}" t="inlineStr" s="{style}"><is>'
                         f'<t xml:space="preserve">{escape(value)}</t></is></c>')
        sheet.append('</row>')
    sheet.append('</sheetData><mergeCells count="1"><mergeCell ref="A1:F1"/></mergeCells></worksheet>')
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as z:
        mime = 'application/vnd.openxmlformats-officedocument.spreadsheetml.'
        z.writestr('[Content_Types].xml',
                   '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                   '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                   '<Default Extension="xml" ContentType="application/xml"/>'
                   f'<Override PartName="/xl/workbook.xml" ContentType="{mime}sheet.main+xml"/>'
                   f'<Override PartName="/xl/styles.xml" ContentType="{mime}styles+xml"/>'
                   f'<Override PartName="/xl/worksheets/sheet1.xml" ContentType="{mime}worksheet+xml"/></Types>')
        rels = '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        z.writestr('_rels/.rels', rels + f'<Relationship Id="rId1" Type="{REL}/officeDocument" Target="xl/workbook.xml"/></Relationships>')
        z.writestr('xl/_rels/workbook.xml.rels', rels +
                   f'<Relationship Id="rId1" Type="{REL}/worksheet" Target="worksheets/sheet1.xml"/>'
                   f'<Relationship Id="rId2" Type="{REL}/styles" Target="styles.xml"/></Relationships>')
        z.writestr('xl/workbook.xml', f'<workbook xmlns="{NS}" xmlns:r="{REL}"><sheets>'
                   '<sheet name="Proofreading" sheetId="1" r:id="rId1"/></sheets></workbook>')
        z.writestr('xl/styles.xml', f'<styleSheet xmlns="{NS}">'
                   '<fonts count="2"><font><sz val="11"/><name val="Calibri"/></font>'
                   '<font><b/><color rgb="FF3149AE"/></font></fonts>'
                   '<fills count="2"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/></fill></fills>'
                   '<borders count="1"><border/></borders><cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
                   '<cellXfs count="3"><xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>'
                   '<xf numFmtId="49" fontId="0" fillId="0" borderId="0" xfId="0" applyAlignment="1" applyNumberFormat="1"><alignment vertical="top" wrapText="1"/></xf>'
                   '<xf numFmtId="49" fontId="1" fillId="0" borderId="0" xfId="0" applyFont="1"/></cellXfs>'
                   '<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles></styleSheet>')
        xml = ''.join(sheet).encode()
        check(len(xml) <= 4 * MAX_BYTES, 'size')
        z.writestr('xl/worksheets/sheet1.xml', xml)
    return buf.getvalue()


def read_sheet(raw, tag, count):
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        def xml(path):
            info = z.getinfo(path)
            check(info.file_size <= 4 * MAX_BYTES and info.compress_type in (0, 8), 'size')
            text = z.read(info).decode('utf-8-sig')
            check('<!' not in text and '\0' not in text)
            return ET.fromstring(text)

        def string(node):
            return ''.join(t.text or '' for t in node.iter(f'{{{NS}}}t'))

        shared = []
        if 'xl/sharedStrings.xml' in z.namelist():
            shared = [string(node) for node in xml('xl/sharedStrings.xml')]
        grid = {}
        budget = 4 * MAX_BYTES
        for cell in xml('xl/worksheets/sheet1.xml').iter(f'{{{NS}}}c'):
            address = cell.get('r', '')
            check(cell.find(f'{{{NS}}}f') is None, 'formula')
            kind = cell.get('t', 'n')
            value = string(cell) if kind == 'inlineStr' else cell.findtext(f'{{{NS}}}v', '')
            if kind == 's':
                check(value.isdecimal() and int(value) < len(shared))
                value = shared[int(value)]
            else:
                check(kind in ('inlineStr', 'n', 'str'))
            if value:
                budget -= len(value)
                check(budget >= 0, 'size')
                check(re.fullmatch('[A-F][1-9][0-9]*', address) and int(address[1:]) <= count + 2
                      and address not in grid, 'rows')
                grid[address] = value
        check(grid.get('A1') == tag, 'version')
        check([grid.get(c + '2') for c in 'ABCDEF'] == HEADERS)
        return [[grid.get(c + str(i), '') for c in 'ABCDEF'] for i in range(3, count + 3)]


def export_file(tag, view, fmt):
    rows = table(view)
    if fmt == 'xlsx':
        data = workbook(tag, rows)
    elif fmt == 'json':
        data = json.dumps({'document': tag, 'rows': [dict(zip(FIELDS, row)) for row in rows]},
                          ensure_ascii=False, indent=2).encode()
    else:
        data = '\n\n'.join(f'{n}\n{a} --> {b}\n{src}\n{text}'.rstrip('\n')
                           for n, a, b, src, text, _ in rows).encode()
    check(len(data) <= MAX_BYTES, 'size')
    return data


def changes(tag, view, name, raw, fmt):
    expected = table(view)
    if fmt == 'xlsx':
        rows = read_sheet(raw, tag, len(expected))
    elif fmt == 'json':
        obj = json.loads(raw.decode('utf-8-sig'))
        check(isinstance(obj, dict) and obj.get('document') == tag, 'version')
        check(isinstance(obj.get('rows'), list) and len(obj['rows']) == len(expected), 'rows')
        rows = []
        for item in obj['rows']:
            check(isinstance(item, dict) and set(item) == set(FIELDS))
            rows.append([item[k] for k in FIELDS])
    else:
        # SRT has no document metadata. Bind it to the exported filename.
        check(tag in name, 'version')
        text = raw.decode('utf-8-sig').replace('\r\n', '\n').strip('\n')
        blocks = re.split(r'\n\n(?=\d+\n[0-9]+:\d\d:\d\d,\d{3} --> )', text)
        check(len(blocks) == len(expected), 'rows')
        rows = []
        for block, original in zip(blocks, expected):
            n, a, b, src, old, _ = original
            header = f'{n}\n{a} --> {b}'
            check(block == header or block.startswith(header + '\n'), 'rows')
            body = block[len(header):].removeprefix('\n')
            check(not src or body == src or body.startswith(src + '\n'), 'locked')
            revision = body[len(src):].removeprefix('\n') if src else body.lstrip('\n')
            check(not old.strip() or revision.strip(), 'empty')
            rows.append([*original[:5], revision])
    edits = []
    for i, (before, row) in enumerate(zip(expected, rows)):
        check(row[:3] == before[:3], 'rows')
        check(row[3:5] == before[3:5], 'locked')
        value = row[5]
        check(isinstance(value, str) and len(value) <= 32767 and
              not re.search(r'[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff]', value))
        if value.strip() and value != before[4]:
            edits.append({'index': i, 'target_text': value})
    check(len(json.dumps(edits, ensure_ascii=False).encode()) <= MAX_BYTES, 'size')
    check(sum(len(expected[e['index']][4].encode()) + 60 for e in edits) <= MAX_BYTES, 'size')
    return edits
