"""공식 명세 변경 뒤의 조회 경로, 기간, 결과 의미와 이전 작업 재개."""
import json
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest

from nara_data_mcp import Client, Procurement, __version__
from sionlab_procurement.registry import REGISTRY, requires_new_job, resolve


class CurrentApiTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.calls = []
        self.rows = []
        self.service = Procurement(Client(transport=self.transport, interval=0), self.root)

    def transport(self, url, params):
        self.calls.append((url, params))
        return {'response': {'header': {'resultCode': '00'},
                             'body': {'totalCount': len(self.rows), 'items': self.rows}}}

    def test_public_bid_route_and_legacy_names(self):
        bids = REGISTRY['bids']
        self.assertEqual(len(bids['operations']), 30)
        self.assertEqual(len(bids['operation_aliases']), 24)
        for old, current in bids['operation_aliases'].items():
            with self.subTest(old=old):
                self.assertEqual(resolve('bids', operation=old), resolve('bids', operation=current))
        for operation in (None, 'getBidPblancListInfoCnstwk', 'getBidPblancListInfoCnstwk02'):
            result = self.service.search('bids', operation=operation, start='2026-10-01', end='2026-10-01')
            self.assertTrue(result['ok'])
            self.assertEqual(result['operation'], 'getBidPblancListInfoCnstwk02')
            self.assertEqual(self.calls[-1][0],
                             'https://apis.data.go.kr/1230000/ad/BidPublicInfoService02/getBidPblancListInfoCnstwk02')
        self.assertIn('bidNtceOrd', bids['operations']['getBidPblancListInfoAtchFileInfo02']['parameters'])
        self.assertIn('atchFileUrl', bids['operations']['getBidPblancListInfoAtchFileInfo02']['fields'])
        self.assertEqual(self.service.coverage()['version'], __version__)

    def test_number_lookup_requires_notice_number_and_ordinal_for_four_new_operations(self):
        operations = ('getBidPblancListInfoAtchFileInfo02', 'getBidPblancIncntvRgnListInfo02',
                      'getBidPblancJntcontrctDutyRgnListInfo02', 'getBidPblancSubsiCnsttyIndstrytyListInfo02')
        for operation in operations:
            self.calls.clear()
            with self.subTest(operation=operation):
                args = {'service':'bids', 'operation':operation}
                r = self.service.search(**args, params={'inqryDiv':2, 'bidNtceNo':'SYNTH'})
                self.assertEqual(r['reason'], 'missing_required_parameter_bidNtceOrd')
                r = self.service.detail(**args, identifiers={'bidNtceOrd':'001'})
                self.assertEqual(r['reason'], 'missing_required_parameter_bidNtceNo')
                r = self.service.search(**args, params={'inqryDiv':3}, start='2026-10-01', end='2026-10-01')
                self.assertEqual(r['reason'], 'invalid_inqryDiv')
                self.assertEqual(self.calls, [])
                r = self.service.detail(**args, identifiers={'bidNtceNo':'SYNTH', 'bidNtceOrd':'001'})
                self.assertTrue(r['ok'])
                self.assertEqual(self.calls[-1][1]['bidNtceOrd'], '001')
                self.assertEqual(self.calls[-1][1]['inqryDiv'], '2')

    def test_standard_windows_follow_current_limits(self):
        for operation, start_key, end_key, upper, ranges in (
            ('getDataSetOpnStdBidPblancInfo', 'bidNtceBgnDt', 'bidNtceEndDt', '2026-10-08',
             [('202610010000', '202610072359'), ('202610080000', '202610082359')]),
            ('getDataSetOpnStdCntrctInfo', 'cntrctCnclsBgnDate', 'cntrctCnclsEndDate', '2026-10-02',
             [('20261001', '20261001'), ('20261002', '20261002')]),
        ):
            with self.subTest(operation=operation):
                self.calls.clear()
                query = dict(service='standard', operation=operation, start='2026-10-01', end=upper)
                self.assertEqual(self.service.search(**query)['reason'], 'search_range_too_large_use_collect')
                result = self.service.collect(operation, query)
                self.assertEqual(result['status'], 'complete')
                self.assertEqual([(p[start_key], p[end_key]) for _, p in self.calls], ranges)
        result = self.service.search('standard', params={'bidNtceBgnDt':'202610012359','bidNtceEndDt':'202610080000'})
        self.assertEqual(result['reason'], 'native_date_range_exceeds_policy')

    def test_standard_award_preserves_distinct_bidder_and_final_winner_fields(self):
        self.rows = [{'opengRank': '1', 'sucsfYn': 'N', 'fnlSucsfCorpNm': 'SYNTHETIC', 'fnlSucsfAmt': '1000'}]
        result = self.service.search('standard', operation='getDataSetOpnStdScsbidInfo',
                                     start='2026-10-01', end='2026-10-01', params={'bsnsDivCd':'3'})
        self.assertEqual(result['record_semantics'], 'opening_and_award_results')
        row = result['data'][0]
        self.assertEqual(row['normalized']['record_semantics'], 'opening_and_award_results')
        self.assertEqual(row['raw'], self.rows[0])
        self.assertIs(row['normalized']['bidder_won'], False)
        self.assertEqual(row['normalized']['notice_final_award'], {'fnlSucsfCorpNm':'SYNTHETIC', 'fnlSucsfAmt':'1000'})

    def test_standard_award_does_not_infer_winner_from_rank_or_blank_fields(self):
        self.rows = [
            {'opengRank':'1','sucsfYn':' ', 'fnlSucsfCorpNm':'', 'fnlSucsfAmt':None},
            {'opengRank':'2','sucsfYn':'Y','fnlSucsfCorpNm':'SYNTHETIC','fnlSucsfAmt':'000100'},
            {'opengRank':'3','sucsfYn':'UNKNOWN'},
        ]
        result = self.service.collect('award', {'service':'standard', 'operation':'getDataSetOpnStdScsbidInfo',
                                      'start':'2026-10-01', 'end':'2026-10-01', 'params':{'bsnsDivCd':'3'}})
        self.assertEqual(result['status'], 'complete')
        rows = {r['raw']['opengRank']:r for r in self.service.job_status('award', True)['data']}
        for field in ('bidder_won', 'notice_final_award'):
            self.assertIsNone(rows['1']['normalized'][field])
            self.assertEqual(rows['1']['missing_reasons'][field], 'source_field_missing')
        self.assertIs(rows['2']['normalized']['bidder_won'], True)
        self.assertEqual(rows['2']['normalized']['notice_final_award']['fnlSucsfAmt'], '000100')
        self.assertIsNone(rows['3']['normalized']['bidder_won'])
        self.assertEqual(rows['3']['missing_reasons']['bidder_won'], 'unrecognized_source_value')

    def test_private_selectors_get_no_request_or_echo(self):
        query = {'service':'bids', 'start':'2026-10-01', 'end':'2026-10-01'}
        private = {'exctvNm':'SYNTHETIC-PRIVATE'}
        for result in [self.service.search(**query, filters=private),
                       self.service.search(**query, params=private),
                       self.service.detail(**query, identifiers=private)]:
            self.assertFalse(result['ok'])
            self.assertEqual(result['reason'], 'private_query_field_not_supported')
            self.assertNotIn('SYNTHETIC-PRIVATE', json.dumps(result))
        self.assertEqual(self.calls, [])

    def test_legacy_window_compatibility(self):
        old = [('2026-10-01', '2026-10-28')]
        self.assertTrue(requires_new_job({'service':'standard'}, old, False))
        self.assertTrue(requires_new_job({'service':'standard','operation':'getDataSetOpnStdCntrctInfo'}, old, False))
        self.assertFalse(requires_new_job({'service':'standard'}, [('2026-10-01','2026-10-07')], True))
        self.assertFalse(requires_new_job({'service':'bids'}, old, False))
        self.assertFalse(requires_new_job({'service':'awards'}, old, True))
        self.assertTrue(requires_new_job({'service':'standard','operation':'getDataSetOpnStdScsbidInfo'}, old, True))

    def test_prior_bid_pages_cannot_mix_across_catalog_change(self):
        def paged(url, params):
            page = int(params['pageNo'])
            if page == 2:
                return {'response': {'header': {'resultCode': '01'}}}
            return {'response': {'header': {'resultCode': '00'}, 'body': {
                'items': [{'bidNtceNo':'SYNTHETIC'}], 'totalCount': 2}}}
        self.service.client = Client(transport=paged, interval=0)
        query = {'service':'bids', 'start':'2026-10-01', 'end':'2026-10-01', 'page_size':1}
        failed = self.service.collect('previous', query)
        self.assertEqual((failed['status'], failed['unique_count']), ('failed', 1))
        with closing(sqlite3.connect(self.root / 'previous.sqlite3')) as db:
            state = json.loads(db.execute('SELECT body FROM state').fetchone()[0])
            del state['source_contract']
            db.execute('UPDATE state SET body=?', (json.dumps(state),))
            db.commit()
        self.service.client = Client(transport=self.transport, interval=0)
        result = self.service.collect('previous', retry_failed=True)
        self.assertEqual(result['reason'], 'source_contract_changed_use_new_job_id')
        self.assertEqual(self.calls, [])
        saved = self.service.job_status('previous')
        self.assertEqual((saved['calls_reserved'], saved['unique_count']), (failed['calls_reserved'], 1))
