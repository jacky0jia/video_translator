import io
import json
from zipfile import ZipFile

import pytest

from app.services.proofreading import changes, export_file, NS

VIEW = {'rows': [
    dict(index=0, start=0, end=.96, source_text='', target_text=''),
    dict(index=1, start=33.599, end=35.439, source_text='=Test & <name>\nGame', target_text='原文'),
    dict(index=2, start=40, end=41, source_text='Hi', target_text='你好'),
]}


def revise(raw, fmt):
    if fmt == 'srt':
        return raw.decode().replace('原文', '修订').replace('\n', '\r\n').encode('utf-8-sig')
    if fmt == 'json':
        obj = json.loads(raw)
        obj['rows'][1]['revision'] = '修订'
        return json.dumps(obj).encode()
    return rewrite(raw, '<c r="F4" t="inlineStr" s="1"><is><t xml:space="preserve"></t></is></c>',
                   '<c r="F4" t="s"><v>0</v></c>')


def rewrite(raw, old, new):
    out = io.BytesIO()
    with ZipFile(io.BytesIO(raw)) as src, ZipFile(out, 'w') as dst:
        sheet = src.read('xl/worksheets/sheet1.xml').decode()
        assert old in sheet
        dst.writestr('xl/worksheets/sheet1.xml', sheet.replace(old, new))
        dst.writestr('xl/sharedStrings.xml', f'<sst xmlns="{NS}"><si><t>修订</t></si></sst>'.encode())
    return out.getvalue()


@pytest.mark.parametrize('fmt', ['xlsx', 'json', 'srt'])
def test_round_trip_and_version_lock(fmt):
    raw = export_file('version1', VIEW, fmt)
    assert not changes('version1', VIEW, 'version1', raw, fmt)
    assert changes('version1', VIEW, 'version1', revise(raw, fmt), fmt) == [
        dict(index=1, target_text='修订')]
    with pytest.raises(ValueError, match='version'):
        changes('version2', VIEW, 'version1', raw, fmt)


@pytest.mark.parametrize('column', ['number', 'start', 'end', 'source', 'translation'])
def test_json_locked_columns(column):
    obj = json.loads(export_file('v', VIEW, 'json'))
    obj['rows'][1][column] = 'changed'
    with pytest.raises(ValueError):
        changes('v', VIEW, 'v', json.dumps(obj).encode(), 'json')


def test_sheet_formula_and_srt_row_loss_are_rejected():
    raw = export_file('v', VIEW, 'xlsx')
    with ZipFile(io.BytesIO(raw)) as z:
        xml = z.read('xl/worksheets/sheet1.xml')
        assert b'<f>' not in xml and b'=Test &amp; &lt;name&gt;' in xml
    with pytest.raises(ValueError, match='formula'):
        changes(
            'v', VIEW, 'v', rewrite(raw, '<is>', '<f>1+1</f><is>'), 'xlsx')
    raw = export_file('v', VIEW, 'srt')
    for bad in [raw.replace(b'33,599', b'34,599'), raw.replace(b'Game', b'Different'),
                raw.replace('原文'.encode(), b''), raw.split(b'\n\n3')[0]]:
        with pytest.raises(ValueError):
            changes('v', VIEW, 'v', bad, 'srt')
