"""Minimal synthetic BOS exports for the in-place archive upgrade."""
import copy
from pathlib import Path
import sys
import unittest
import xml.etree.ElementTree as ET

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
from stage_archive import CAPTION, CONTROL, FILTER, REPORT, structure, update


def export(identity):
    prior = 'print("previous")'
    if identity == REPORT:
        base = 'BOS_SimpleSysReport'
        elements = '''<SysReportForm><Id>{}</Id><FilterObject>{}</FilterObject>
        <SysReportServicePlugins>
        <PlugIn><ClassName>unrelated</ClassName><PyScript>unchanged</PyScript></PlugIn>
        <PlugIn><ClassName>MFDZ_CostRestoreService</ClassName><PlugInType>1</PlugInType>
        <IsEnabled>True</IsEnabled><PyScript>{}</PyScript></PlugIn>
        </SysReportServicePlugins></SysReportForm>'''.format(REPORT, FILTER, prior)
        appearances = ''
    else:
        base = 'HS_INOUTSTOCKSUMMARYFILTER'
        elements = '''<Form><Id>{}</Id><HelpContextId>{}</HelpContextId></Form>
        <CheckBoxField><Key>F_MFDZ_IncludeOpenPeriod</Key><Id>old</Id><PropertyName/>
        <FieldName/><Name>existing</Name><DefValue><DefaultValue>
        <Value>True</Value></DefaultValue></DefValue></CheckBoxField>'''.format(FILTER, REPORT)
        appearances = '''<CheckBoxFieldAppearance><Key>F_MFDZ_IncludeOpenPeriod</Key>
        <Container>FCUSTOMPANEL</Container><Caption>existing</Caption><Top>365</Top>
        <Left>423</Left><Width>260</Width><Id>old-appearance</Id></CheckBoxFieldAppearance>'''
    return ET.fromstring('''<MetaData businessObjectId="{0}" TableName="T_META_OBJECTTYPE">
    <TablePK><Column Name="FID" Value="{0}"/></TablePK>
    <SQLData><Comment><FID>{0}</FID><FSUBSYSID>CB</FSUBSYSID><FBASEOBJECTID>{1}</FBASEOBJECTID>
    <FVERSION>10</FVERSION><FMAINVERSION>11</FMAINVERSION></Comment></SQLData>
    <Elements>{2}</Elements><LayoutInfo><Appearances>{3}</Appearances></LayoutInfo>
    <PreInsertData><item>keep permission registration</item></PreInsertData></MetaData>'''.format(
        identity, base, elements, appearances))


class StageTest(unittest.TestCase):
    def test_update_only_touches_selected_service_and_version(self):
        doc = export(REPORT)
        original = copy.deepcopy(doc)
        update(doc, REPORT, 'new', 'print("previous")')
        self.assertEqual([node.text for node in doc.findall('.//PyScript')], ['unchanged', 'new'])
        for key in ('FVERSION', 'FMAINVERSION'):
            self.assertGreater(int(doc.findtext('.//' + key)), 11)
            original.find('.//' + key).text = doc.findtext('.//' + key)
        original.findall('.//PyScript')[1].text = 'new'
        self.assertEqual(structure(doc), structure(original))

    def test_refuse_wrong_or_changed_source(self):
        for path in ('.//IsEnabled', './/FilterObject', './/PyScript[1]', './/FSUBSYSID', './/FBASEOBJECTID'):
            doc = export(REPORT)
            doc.findall(path)[-1].text = 'unexpected'
            with self.assertRaises(ValueError):
                update(doc, REPORT, 'new', 'print("previous")')
        doc = export(REPORT)
        doc.find('./TablePK/Column').set('Value', FILTER)
        with self.assertRaises(ValueError):
            update(doc, REPORT, 'new', 'print("previous")')

    def test_duplicate_registration_is_never_overwritten(self):
        doc = export(REPORT)
        plugins = doc.find('.//SysReportServicePlugins')
        plugins.append(copy.deepcopy(plugins[-1]))
        with self.assertRaises(ValueError):
            update(doc, REPORT, 'new', 'print("previous")')

    def test_filter_default_is_off_and_repeated_upgrades_do_not_duplicate_controls(self):
        doc = export(FILTER)
        for unused in range(2):
            update(doc, FILTER, '', '')
        self.assertEqual(len(doc.findall('.//CheckBoxField')), 2)
        self.assertEqual(len(doc.findall('.//CheckBoxFieldAppearance')), 2)
        prior, refresh = doc.findall('.//CheckBoxField')
        self.assertEqual(prior.findtext('.//Value'), 'True')
        self.assertEqual(refresh.findtext('.//Value'), 'False')
        self.assertEqual(refresh.findtext('Name'), CAPTION)
        self.assertEqual(refresh.findtext('Key'), CONTROL)
        doc.findall('.//CheckBoxFieldAppearance')[1].find('Top').text = '400'
        with self.assertRaises(ValueError):
            update(doc, FILTER, '', '')


if __name__ == '__main__':
    unittest.main()
