"""Merge only a named pair on the isolated Local API server."""
import json
from pathlib import Path
import unittest
import uuid
from unittest.mock import patch

import test_execution
from zotero_library.errors import LibraryError
from zotero_library.identity import duplicate_identity
from zotero_library.request import validate


class ParentMerge(unittest.TestCase):
    setUp = test_execution.NativeExecutionTests.setUp
    tearDown = test_execution.NativeExecutionTests.tearDown
    installed_command = test_execution.NativeExecutionTests.installed_command

    def pair(self, keep=None, duplicate=None):
        rows = self.f.control(seed=[
            {'key': 'KEEP1111', 'itemType': 'journalArticle',
             'fields': {'title': 'The article', 'DOI': 'https://doi.org/10.1234/ABC', **(keep or {})}},
            {'key': 'DUPE2222', 'itemType': 'journalArticle',
             'fields': {'title': 'Imported title', 'DOI': ' doi:10.1234/abc ', **(duplicate or {})}},
        ])['items'][:2]
        return {'schema': 1, 'library': {'type': 'user'}, **{
            role: {'key': row['key'], 'expected_version': row['version']}
            for role, row in zip(('keep', 'duplicate'), rows)}}

    def writes(self):
        return [e['method'] for e in self.f.control()['events'] if e['event'] == 'api_write']

    def live(self, key='DUPE2222'):
        return self.f.client().get({'type': 'user'}, key, trashed=True)['data']

    def test_cli_union_preserves_originals_and_repeated_call_only_reads(self):
        request = self.pair({'tags': [{'tag': 'shared', 'type': 1}, {'tag': 'old'}],
                             'collections': ['COLL1111', 'COLL2222']},
                            {'tags': [{'tag': 'shared'}, {'tag': 'new', 'type': 1}],
                             'collections': ['COLL2222', 'COLL3333']})
        original = self.f.control(seed=[
            {'key': 'FILE1111', 'parentKey': 'KEEP1111', 'itemType': 'attachment',
             'contentType': 'application/pdf', 'file': str(self.f.pdf)},
            {'itemType': 'annotation', 'parentKey': 'FILE1111'},
            {'itemType': 'note', 'parentKey': 'KEEP1111', 'note': 'Keep this note'}])['items']
        path = self.f.root / 'merge.json'
        path.write_text(json.dumps(request), 'utf-8')
        skill = Path(__file__).resolve().parents[1]
        result = self.installed_command(skill, 'merge', '--request', str(path))
        self.assertEqual(result['state'], 'completed', result)
        self.assertEqual(result['native']['matchedBy'], 'doi')
        self.assertEqual(result['native']['trashed'], ['DUPE2222'])
        self.assertTrue(result['readback_verified'])
        state = self.f.control()
        self.assertEqual(state['items'][2:], original[2:])
        keep, duplicate = state['items'][:2]
        self.assertTrue(duplicate['data']['deleted'])
        self.assertEqual(duplicate['data'], dict(original[1]['data'], deleted=True, version=duplicate['version']))
        self.assertEqual(keep['data'], dict(original[0]['data'], version=keep['version'],
            collections=['COLL1111', 'COLL2222', 'COLL3333'],
            tags=original[0]['data']['tags'] + [{'tag': 'new', 'type': 1}]))
        self.assertEqual(self.writes(), ['POST', 'POST'])
        self.assertEqual(sum(e['event'] == 'authorize' for e in state['events']), 2)
        again = self.installed_command(skill, 'merge', '--request', str(path))
        self.assertEqual(again['state'], 'completed', again)
        self.assertEqual(self.f.control()['events'], state['events'])

    def test_both_missing_doi_need_complete_matching_metadata(self):
        authors = [{'creatorType': 'author', 'firstName': 'Ada', 'lastName': 'Example'},
                   {'creatorType': 'author', 'name': 'Example Lab'}]
        meta = {'DOI': '', 'title': 'The Article', 'creators': authors, 'date': '2023-11-16'}
        for mismatch in ({'title': 'Article'}, {'title': ''}, {'date': '2022'}, {'date': 'n.d.'},
                         {'creators': []}, {'creators': authors[::-1]}, {'creators': authors[:1]},
                         {'creators': [{'creatorType': 'editor', 'name': 'Example Lab'}]},
                         {'DOI': '10.1234/example'}, {'DOI': 'doi:'}):
            with self.subTest(mismatch=mismatch):
                self.assertIsNone(duplicate_identity(meta, dict(meta, **mismatch)))
        for incomplete in ({'date': 'n.d.'}, {'title': ''}, {'creators': []}, {'DOI': 'invalid'},
                           {'creators': [{'creatorType': 'author', 'name': '  '}]}):
            value = dict(meta, **incomplete)
            self.assertIsNone(duplicate_identity(value, value))
        result = self.f.executor().run(self.pair(meta, dict(meta, title=' THE   ARTICLE ', date='2023')), 'merge')
        self.assertEqual(result['state'], 'completed', result)
        self.assertEqual(result['native']['matchedBy'], 'title_authors_year')
        self.assertEqual(self.writes(), ['POST'])

    def test_request_allowlist_and_operation_binding(self):
        request = self.pair()
        for change in ({'keep': request['duplicate']}, {'duplicate': dict(request['duplicate'], extra=True)},
                       {'keep': dict(request['keep'], expected_version=True)}, {'all': True},
                       {'duplicate': {'key': 'bad'}}, {'operation_id': 'bad'}, {'library': {'type': 'group'}},
                       {'library': {'type': 'user', 'id': 1}}, {'schema': True}):
            with self.subTest(change=change), self.assertRaises(LibraryError):
                validate(dict(request, **change), 'merge')
        request['operation_id'] = str(uuid.uuid4())
        executor = self.f.executor()
        self.assertEqual(executor.run(request, 'merge')['state'], 'completed')
        request['keep']['expected_version'] += 1
        with self.assertRaisesRegex(LibraryError, 'operation_request_conflict'):
            executor.run(request, 'merge')

    def test_rejects_identity_parent_and_version_before_authorization(self):
        for a, b, reason in [
                ({}, {'DOI': '10.1234/different', 'title': 'The article'}, 'merge_identity_mismatch'),
                ({}, {'DOI': ''}, 'merge_identity_mismatch'),
                ({'deleted': True}, {}, 'merge_keep_trashed'),
                ({}, {'deleted': True}, 'merge_duplicate_trashed'),
                ({'itemType': 'note'}, {}, 'merge_not_parent'),
                ({}, {'itemType': 'attachment'}, 'merge_not_parent'),
                ({}, {'parentItem': 'OTHER333'}, 'merge_not_parent')]:
            with self.subTest(reason=reason):
                result = self.f.executor().run(self.pair(a, b), 'merge')
                self.assertEqual(result['error'], reason)
        for role in ('keep', 'duplicate'):
            request = self.pair()
            request[role]['expected_version'] += 1
            self.assertEqual(self.f.executor().run(request, 'merge')['error'], 'merge_state_changed_requires_review')
        self.assertFalse(any(x['event'] == 'authorize' for x in self.f.control()['events']))

    def test_even_trashed_children_block_before_copy(self):
        request = self.pair(duplicate={'tags': [{'tag': 'new'}]})
        for item_type in ('attachment', 'note', 'annotation'):
            self.f.control(seed=[{'key': 'CHILD111', 'itemType': item_type, 'parentKey': 'DUPE2222',
                                  'fields': {'deleted': item_type == 'attachment'}}])
            request['operation_id'] = str(uuid.uuid4())
            result = self.f.executor().run(request, 'merge')
            self.assertEqual(result['error'], 'merge_duplicate_has_children')
            self.assertEqual(result['native']['skipped'][0]['children'][0]['itemType'], item_type)
        self.assertEqual(self.writes(), [])

    def intercept(self, request, hook):
        executor = self.f.executor()
        original = executor.client.api.json

        def intercept(path, **kwargs):
            if kwargs.get('method') == 'POST' and path.endswith('/items'):
                row = kwargs['body'][0]
                self.assertEqual(row['version'], self.live(row['key'])['version'])
                self.assertEqual(int(kwargs['headers']['If-Unmodified-Since-Version']), self.f.control()['version'])
                return hook(row, lambda: original(path, **kwargs))
            return original(path, **kwargs)

        with patch.object(executor.client.api, 'json', side_effect=intercept):
            return executor.run(request, 'merge')

    def test_new_child_after_copy_stops_before_trash(self):
        def add_child(row, send):
            result = send()
            self.f.control(seed=[{'itemType': 'note', 'parentKey': 'DUPE2222'}])
            return result
        result = self.intercept(self.pair(duplicate={'tags': [{'tag': 'new'}]}), add_child)
        self.assertEqual(result['error'], 'merge_duplicate_has_children')
        self.assertEqual(self.writes(), ['POST'])
        self.assertEqual(self.live('KEEP1111')['tags'], [{'tag': 'new'}])
        self.assertFalse(self.live().get('deleted'))

    def test_lost_membership_after_copy_blocks_trash(self):
        def race(row, send):
            result = send()
            self.f.control(update={'key': 'KEEP1111', 'fields': {'collections': []}})
            return result
        result = self.intercept(self.pair(duplicate={'collections': ['COLL1111']}), race)
        self.assertEqual(result['error'], 'merge_state_changed_requires_review')
        self.assertEqual(self.writes(), ['POST'])
        self.assertFalse(self.live().get('deleted'))

    def test_denied_second_write_resumes_only_recycle(self):
        def deny(row, send):
            if row.get('deleted'):
                self.f.control(config={'authorizationStatus': 403})
            return send()
        result = self.intercept(self.pair(duplicate={'tags': [{'tag': 'new'}]}), deny)
        self.assertEqual(result['error'], 'local_api_authorization_denied')
        self.assertFalse(self.live().get('deleted'))
        self.f.control(config={'authorizationStatus': 200})
        result = self.f.executor().resume(result['operation_id'])
        self.assertEqual(result['state'], 'completed', result)
        self.assertEqual(self.writes(), ['POST', 'POST'])

    def test_library_change_after_last_check_blocks_recycle(self):
        def race(row, send):
            self.f.control(seed=[{'itemType': 'note', 'parentKey': 'DUPE2222'}])
            return send()
        result = self.intercept(self.pair(), race)
        self.assertEqual(result['error'], 'local_api_version_conflict')
        self.assertFalse(self.live().get('deleted'))
        self.assertEqual(self.f.executor().resume(result['operation_id'])['error'], 'merge_duplicate_has_children')
        self.assertEqual(self.writes(), ['POST'])

    def test_never_restore_another_clients_trash(self):
        def race(row, send):
            self.f.control(update={'key': 'DUPE2222', 'fields': {'deleted': True}})
            return send()
        result = self.intercept(self.pair(), race)
        self.assertEqual(result['error'], 'local_api_version_conflict')
        self.assertNotEqual(self.f.executor().resume(result['operation_id'])['state'], 'completed')
        self.assertTrue(self.live()['deleted'])
        self.assertEqual(self.writes(), ['POST'])

    def test_child_after_confirmed_trash_restores_only_duplicate(self):
        def race(row, send):
            result = send()
            self.f.control(seed=[{'itemType': 'annotation', 'parentKey': 'DUPE2222'}])
            return result
        result = self.intercept(self.pair(), race)
        self.assertEqual(result['state'], 'failed', result)
        self.assertEqual(result['native']['restored'], ['DUPE2222'])
        self.assertFalse(self.live().get('deleted'))
        self.assertEqual(self.writes(), ['POST', 'PATCH'])
        self.assertNotEqual(self.f.executor().resume(result['operation_id'])['state'], 'completed')
        self.assertEqual(self.writes(), ['POST', 'PATCH'])

    def test_changed_trash_version_is_unknown_and_never_overwritten(self):
        def race(row, send):
            result = send()
            self.f.control(update={'key': 'DUPE2222', 'fields': {'title': 'Edited'}})
            return result
        result = self.intercept(self.pair(), race)
        self.assertEqual(result['state'], 'unknown')
        self.assertEqual(result['error'], 'trash_restore_unknown')
        self.assertEqual(self.live()['title'], 'Edited')
        self.assertEqual(self.writes(), ['POST'])

    def test_lost_restore_reply_does_not_block_database_after_verification(self):
        def race(row, send):
            result = send()
            self.f.control(update={'key': 'KEEP1111', 'fields': {'title': 'New title'}},
                           config={'patchDisconnect': True})
            return result
        result = self.intercept(self.pair(), race)
        self.assertEqual(result['state'], 'unknown', result)
        self.assertEqual(result['error'], 'trash_restore_unknown')
        self.assertFalse(self.live().get('deleted'))
        executor = self.f.executor()
        result = executor.resume(result['operation_id'])
        self.assertEqual(result['state'], 'failed', result)
        self.assertEqual(result['native']['restored'], ['DUPE2222'])
        self.assertEqual(self.writes(), ['POST', 'PATCH'])
        self.assertEqual(executor.run(self.pair(), 'merge')['state'], 'completed')

    def test_resume_lost_copy_reply_does_not_duplicate_additions(self):
        def disconnect(row, send):
            send()
            raise LibraryError('local_api_result_unknown')
        result = self.intercept(self.pair(duplicate={'collections': ['COLL1111']}), disconnect)
        self.assertEqual(result['state'], 'unknown')
        executor = self.f.executor()
        self.assertNotEqual(executor.status(result['operation_id'])['state'], 'completed')
        self.assertEqual(self.writes(), ['POST'])
        result = executor.resume(result['operation_id'])
        self.assertEqual(result['state'], 'completed', result)
        self.assertEqual(self.live('KEEP1111')['collections'], ['COLL1111'])
        self.assertEqual(self.writes(), ['POST', 'POST'])

    def test_lost_trash_reply_is_checked_without_writing_again(self):
        def disconnect(row, send):
            send()
            raise LibraryError('local_api_result_unknown')
        result = self.intercept(self.pair(), disconnect)
        self.assertEqual(result['state'], 'unknown')
        executor = self.f.executor()
        self.assertEqual(executor.status(result['operation_id'])['state'], 'completed')
        self.assertEqual(executor.resume(result['operation_id'])['state'], 'completed')
        self.assertEqual(self.writes(), ['POST'])

    def test_unconfirmed_recycle_with_new_child_remains_unknown(self):
        def race(row, send):
            send()
            self.f.control(seed=[{'itemType': 'note', 'parentKey': 'DUPE2222'}])
            raise LibraryError('local_api_result_unknown')
        result = self.intercept(self.pair(), race)
        self.assertEqual(self.f.executor().resume(result['operation_id'])['state'], 'unknown')
        self.assertTrue(self.live()['deleted'])
        self.assertEqual(self.writes(), ['POST'])

    def test_completed_operation_does_not_revert_a_later_edit(self):
        executor = self.f.executor()
        result = executor.run(self.pair(), 'merge')
        self.f.control(update={'key': 'KEEP1111', 'fields': {'title': 'New title'}})
        self.assertNotEqual(executor.resume(result['operation_id'])['state'], 'completed')
        self.assertTrue(self.live()['deleted'])
        self.assertEqual(self.writes(), ['POST'])


if __name__ == '__main__':
    unittest.main()
