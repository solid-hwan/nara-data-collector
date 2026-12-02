import json
from pathlib import Path
import tempfile
import unittest
from openpyxl import load_workbook
from sionlab_procurement.export import export_records
from sionlab_procurement.service import normalize


class ExportTests(unittest.TestCase):
    def test_exact_large_amount_formula_nested_and_long_text(self):
        original={'bidNtceNo':'00001','bidNtceOrd':'001','bidNtceNm':'=HYPERLINK("https://invalid")',
                  'presmptPrce':'1234567890123456789012345','nested':{'a':['한글',1]},'long':'문'*40000}
        record=normalize(original,'getBidPblancListInfoCnstwk')
        with tempfile.TemporaryDirectory() as temp:
            manifest=export_records([record],temp);folder=Path(temp)
            self.assertEqual(json.loads((folder/'records.jsonl').read_text())['raw'],original)
            book=load_workbook(folder/'records.xlsx',read_only=True,data_only=False)
            rows=list(book['records'].values);overflow=list(book['long_values'].values)
            restored=''.join(x[3] for x in overflow[1:] if x[1]=='raw')
            self.assertEqual(json.loads(restored),original)
            self.assertEqual(manifest['rows'],1)
            for sheet in book:
                for row in sheet:
                    for cell in row:self.assertNotEqual(cell.data_type,'f')
            book.close()

    def test_plan_overview_preserves_identifiers_month_organization_and_amount(self):
        raw = {'orderPlanUntyNo': 'SYNTH-01', 'orderOrd': '001', 'bizNm': '가상 계획',
               'orderInsttNm': '가상기관', 'orderInsttCd': 'SYNTH-ORG', 'orderYear': '2026',
               'orderMnth': '03', 'sumOrderAmt': '12345678901234567890'}
        record = normalize(raw, 'getOrderPlanSttusListCnstwk')
        with tempfile.TemporaryDirectory() as temp:
            export_records([record], temp, context={'query': {'service': 'plans'}})
            book = load_workbook(Path(temp) / 'records.xlsx', read_only=True)
            headers, values = list(book['Overview'].values)
            self.assertEqual(dict(zip(headers[:8], values[:8])), {
                '발주계획통합번호': 'SYNTH-01', '차수': '001', '사업명': '가상 계획', '발주기관': '가상기관',
                '발주기관코드': 'SYNTH-ORG', '발주연도': '2026', '발주월': '03',
                '발주금액(원문)': '12345678901234567890'})
            self.assertEqual(json.loads(book['records']['B2'].value), raw)
            book.close()

    def test_offline_examples_execute_and_reopen(self):
        import subprocess,sys
        with tempfile.TemporaryDirectory() as temp:
            r=subprocess.run([sys.executable,'examples/run_examples.py','--output',temp],capture_output=True,text=True,timeout=20)
            self.assertEqual(r.returncode,0,r.stderr)
            results=json.loads(r.stdout);self.assertTrue(all(x['excel_reopened'] for x in results));self.assertEqual(len(results),2)
