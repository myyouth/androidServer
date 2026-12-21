"""Stage a minimal update against exports of the existing report and filter."""
import argparse
import copy
from pathlib import Path
import time
import xml.etree.ElementTree as ET

REPORT = 'MFDZ_CostRestoreRpt'
FILTER = 'MFDZ_CostRestoreFilter'
CONTROL = 'F_MFDZ_RefreshHistory'
CAPTION = '重新取数并更新存档（已结账期间默认读取历史存档）'
FIELD_IDS = {
    'CheckBoxField': '62d40e8b-09eb-4e28-aa2e-7e7f95f2fa59',
    'CheckBoxFieldAppearance': 'eaee7cec-a8c9-488b-992c-fdb05d572b41',
}


def unique(nodes, title):
    if len(nodes) != 1:
        raise ValueError('Expected exactly one ' + title)
    return nodes[0]


def update_filter(doc):
    for kind, field_id in FIELD_IDS.items():
        target = './/Elements' if kind == 'CheckBoxField' else './/LayoutInfo/Appearances'
        parent = unique(doc.findall(target), target)
        original = unique([item for item in parent.findall(kind)
                           if item.findtext('Key') == 'F_MFDZ_IncludeOpenPeriod'], kind)
        field = copy.deepcopy(original)
        field.find('Key').text = CONTROL
        field.find('Id').text = field_id
        if kind == 'CheckBoxField':
            for name in ('PropertyName', 'FieldName'):
                field.find(name).text = CONTROL
            field.find('Name').text = CAPTION
            field.find('./DefValue/DefaultValue/Value').text = 'False'
        else:
            if field.findtext('Container') != 'FCUSTOMPANEL':
                raise ValueError('Unexpected filter layout')
            for name, value in [('Caption', CAPTION), ('Top', '390'), ('Left', '118'), ('Width', '510')]:
                field.find(name).text = value
        existing = [item for item in parent if item.findtext('Key') == CONTROL or item.findtext('Id') == field_id]
        if existing:
            if structure(unique(existing, kind)) != structure(field):
                raise ValueError('Conflicting existing refresh field')
        else:
            parent.insert(list(parent).index(original) + 1, field)


def structure(node):
    return (node.tag, sorted(node.attrib.items()), (node.text or '').strip(),
            [structure(child) for child in node])


def update(doc, identity, script, prior):
    key = unique(doc.findall('./TablePK/Column'), 'object key')
    if (doc.get('businessObjectId') != identity or doc.get('TableName') != 'T_META_OBJECTTYPE'
            or key.get('Name') != 'FID' or key.get('Value') != identity
            or doc.findtext('./SQLData/Comment/FID') != identity
            or doc.findtext('./SQLData/Comment/FSUBSYSID') != 'CB'):
        raise ValueError('Wrong business object')
    if identity == REPORT:
        form = unique(doc.findall('.//SysReportForm'), 'report')
        if (form.findtext('Id') != identity or form.findtext('FilterObject') != FILTER
                or doc.findtext('./SQLData/Comment/FBASEOBJECTID') != 'BOS_SimpleSysReport'):
            raise ValueError('Unexpected filter')
        slot = unique([p for p in form.findall('./SysReportServicePlugins/PlugIn')
                       if p.findtext('ClassName') == 'MFDZ_CostRestoreService'], 'report service')
        if slot.findtext('IsEnabled', 'True').lower() not in ('true', '1') or slot.findtext('PlugInType') != '1':
            raise ValueError('Unexpected service registration')
        code = unique(slot.findall('PyScript'), 'script')
        if code.text != prior:
            raise ValueError('Live script differs from the reviewed baseline')
        code.text = script
    elif identity == FILTER:
        form = unique(doc.findall('.//Elements/Form'), 'filter')
        if (form.findtext('Id') != identity or form.findtext('HelpContextId') != REPORT
                or doc.findtext('./SQLData/Comment/FBASEOBJECTID') != 'HS_INOUTSTOCKSUMMARYFILTER'):
            raise ValueError('Unexpected filter base or report')
        update_filter(doc)
    else:
        raise ValueError('Unexpected object')
    versions = [unique(doc.findall('./SQLData/Comment/' + key), key) for key in ('FVERSION', 'FMAINVERSION')]
    version = max([time.time_ns() // 100 + 621355968000000000] + [int(n.text) + 1 for n in versions])
    for node in versions:
        node.text = str(version)


def stage(baseline, output, prior):
    if baseline.resolve() == output.resolve():
        raise ValueError('Keep the baseline separate from staged files')
    code = (Path(__file__).resolve().parents[1] / 'report/MFDZ_CostRestoreReport.py').read_text()
    documents = {}
    for name in (REPORT, FILTER):
        doc = ET.parse(baseline / (name + '.dym')).getroot()
        update(doc, name, code, prior.read_text())
        documents[name] = doc
    output.mkdir(exist_ok=True, parents=True)
    for name, doc in documents.items():
        path = output / (name + '.dym')
        path.write_text(ET.tostring(doc, encoding='unicode'), encoding='utf-16')
        actual = ET.parse(path).getroot()
        if structure(actual) != structure(doc):
            raise ValueError('Metadata round trip failed for ' + name)
        if name == REPORT and actual.findtext('.//SysReportServicePlugins/PlugIn/PyScript') != code:
            raise ValueError('Script readback failed')
        print(name, actual.findtext('./SQLData/Comment/FVERSION'))


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('baseline', type=Path)
    parser.add_argument('output', type=Path)
    parser.add_argument('prior_script', type=Path)
    args = parser.parse_args()
    stage(args.baseline, args.output, args.prior_script)
