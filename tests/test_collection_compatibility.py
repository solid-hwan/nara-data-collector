import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from sionlab_procurement import Client, Procurement
from sionlab_procurement.client import scrub
from sionlab_procurement.export import export_records
from sionlab_procurement.jobs import get_state, put_state


QUERY = {'service': 'bids', 'start': '2026-10-01', 'end': '2026-10-01'}


def fixture(rows):
    return Client(transport=lambda url, params: {
        'response': {'header': {'resultCode': '00'}, 'body': {'items': rows, 'totalCount': len(rows)}}
    }, interval=0)


class CollectionCompatibilityTests(unittest.TestCase):
    def test_known_contact_fields_and_share_rates(self):
        rates = {'cnsttyAccotShreRateList': '가상 공종 40%', 'ntceInsttOfclDeptNm': '가상부서'}
        names = ('exctvNm', 'mkrNm', 'ofclEmail', 'aptCeoAdrs', 'prcrmntReqOfclEmpNo', 'ofclTelNo')
        self.assertEqual(scrub([dict(rates, **dict.fromkeys(names, '가상 담당자'))]), [rates])
        service = Procurement(fixture([dict(rates, exctvNm='가상 집행관')]))
        self.assertEqual(service.search(**QUERY)['data'][0]['raw'], rates)

    def test_older_database_records_are_scrubbed_on_read_and_export(self):
        with tempfile.TemporaryDirectory(prefix='공고 #%?') as directory:
            engine = Procurement(fixture([{'bidNtceNo': 'SYNTH-100'}]), directory)
            engine.collect('old', QUERY)
            path = Path(directory, 'old.sqlite3')
            with sqlite3.connect(path) as db:
                stored = json.loads(db.execute('SELECT body FROM records').fetchone()[0])
                stored['raw']['nested'] = {'mkrNm': 'SYNTH_PRIVATE'}
                db.execute('UPDATE records SET body=?', (json.dumps(stored),))
            status = engine.job_status('old', include_data=True)
            self.assertTrue(status['ok'])
            self.assertNotIn('SYNTH_PRIVATE', json.dumps(status))
            self.assertNotIn('SYNTH_PRIVATE', json.dumps(engine.collect('old')))
            output = Path(directory, 'out')
            export_records([stored], output)
            self.assertNotIn('SYNTH_PRIVATE', (output / 'records.jsonl').read_text())
            self.assertNotIn('SYNTH_PRIVATE', (output / 'records.csv').read_text())
            with sqlite3.connect(path) as db:
                self.assertIn('SYNTH_PRIVATE', db.execute('SELECT body FROM records').fetchone()[0])

    def test_old_completed_award_rebuilds_public_meaning_without_touching_db(self):
        with tempfile.TemporaryDirectory() as directory:
            engine = Procurement(fixture([{'opengRank': '1', 'sucsfYn': 'N',
                                          'fnlSucsfCorpNm': 'SYNTH-WINNER'}]), directory)
            query = dict(QUERY, service='standard', operation='getDataSetOpnStdScsbidInfo',
                         params={'bsnsDivCd': '3'})
            engine.collect('award', query)
            with sqlite3.connect(Path(directory, 'award.sqlite3')) as db:
                stored = json.loads(db.execute('SELECT body FROM records').fetchone()[0])
                stored['normalized'] = {'record_semantics': 'opening_results_not_final_award',
                                        'preserved_note': 'SYNTH-NOTE'}
                db.execute('UPDATE records SET body=?', (json.dumps(stored),))
            shown = engine.job_status('award', True)['data'][0]['normalized']
            self.assertIs(shown['bidder_won'], False)
            self.assertEqual(shown['record_semantics'], 'opening_and_award_results')
            self.assertEqual(shown['notice_final_award']['fnlSucsfCorpNm'], 'SYNTH-WINNER')
            self.assertEqual(shown['preserved_note'], 'SYNTH-NOTE')
            with sqlite3.connect(Path(directory, 'award.sqlite3')) as db:
                self.assertNotIn('bidder_won', db.execute('SELECT body FROM records').fetchone()[0])

    def test_legacy_contact_field_pages_cannot_mix_deduplication_policies(self):
        with tempfile.TemporaryDirectory() as directory:
            def paged(url, params):
                if params['pageNo'] == '1':
                    return {'response': {'header': {'resultCode': '00'}, 'body': {
                        'items': [{'bfSpecRgstNo': 'SYNTH-SPEC', 'mkrNm': 'SYNTH-AUTHOR'}], 'totalCount': 2}}}
                return {'response': {'header': {'resultCode': '01'}}}
            engine = Procurement(Client(transport=paged, interval=0), directory)
            query = dict(QUERY, service='specs', operation='getPublicPrcureThngOpinionInfoCnstwk', page_size=1)
            stored = engine.collect('partial', query)
            self.assertEqual(stored['unique_count'], 1)
            with sqlite3.connect(Path(directory, 'partial.sqlite3')) as db:
                state = get_state(db)
                del state['source_contract']
                put_state(db, state)
            resumed = engine.collect('partial', retry_failed=True)
            self.assertEqual(resumed['reason'], 'source_contract_changed_use_new_job_id')
            self.assertEqual(engine.job_status('partial')['calls_reserved'], stored['calls_reserved'])

    def test_query_rejects_secret_selector_before_storing_or_sending(self):
        with tempfile.TemporaryDirectory() as directory:
            engine = Procurement(Client(), directory)
            query = dict(QUERY, filters={'serviceKey': 'SYNTH-SECRET'})
            result = engine.collect('private', query)
            self.assertEqual(result['reason'], 'private_query_field_not_supported')
            self.assertNotIn('SYNTH-SECRET', json.dumps(result))
            with sqlite3.connect(Path(directory, 'private.sqlite3')) as db:
                self.assertIsNone(get_state(db))

    def test_no_key_then_resume_including_historical_reservation(self):
        for legacy in (False, True):
            with self.subTest(legacy=legacy), tempfile.TemporaryDirectory() as directory:
                engine = Procurement(Client(), directory)
                result = engine.collect('local', QUERY, max_calls=1)
                self.assertEqual((result['reason'], result['calls_reserved']), ('missing_api_key', 0))
                if legacy:
                    with sqlite3.connect(Path(directory, 'local.sqlite3')) as db:
                        state = get_state(db)
                        del state['source_contract']
                        state['calls'] = 1
                        put_state(db, state)
                result = engine.collect('local', max_calls=1, retry_failed=True)
                self.assertEqual((result['reason'], result['calls_reserved']), ('missing_api_key', 0))
                engine.client = fixture([{'bidNtceNo': 'SYNTH-100'}])
                result = engine.collect('local', max_calls=1, retry_failed=True)
                self.assertEqual((result['status'], result['calls_reserved']), ('complete', 1))
                self.assertEqual(result['failed_segments'], [])
