"""Real LPAC + ledger + SCRIPTED model retry integration; not real-model acceptance."""
import os
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tests import test_repository_loop as fixture
from services.repository_evaluation_service import evaluation_snapshot
from services.repository_evaluation_tester import RepositoryEvaluationTester
from runtime.appcontainer_backend import AppContainerPythonBackend


@unittest.skipUnless(os.environ.get('XINGSHU_CODING_LPAC_SMOKE') == '1', 'real LPAC integration opt-in')
class RepositoryNativeLoopTests(unittest.TestCase):
    setUp = fixture.RepositoryLoopTests.setUp
    tool = staticmethod(fixture.RepositoryLoopTests.tool)
    _execute_fixture_tests = fixture.RepositoryLoopTests._execute_fixture_tests

    @staticmethod
    def make_snapshot():
        return evaluation_snapshot()[0]

    def test_real_native_original_failure_failed_patch_and_repair(self):
        self.loop.tester = RepositoryEvaluationTester(AppContainerPythonBackend.from_environment(), self.temp.name, 'root')
        source = next(f for f in self.loop.snapshot.files if f.file_id in self.loop.snapshot.writable)
        original = source.raw.decode()
        fixed = original.replace('return filter(str.isalnum, str(string))', "return ''.join(filter(str.isalnum, str(string)))")
        self.assertNotEqual(original, fixed)
        self.script = [
            self.tool('repo.read', 'read', lambda s: {'file_id': source.file_id, 'start_line': 190, 'line_count': 100}),
            self.tool('repo.patch', 'wrong', lambda s: {'edits': [{'file_id': source.file_id,
                'base_sha256': s.file(source.file_id).sha256, 'content': original + '\n# scripted unsuccessful attempt\n'}]}),
            self.tool('tests.run', 'still-fails', lambda s: {}),
            self.tool('repo.patch', 'repair', lambda s: {'edits': [{'file_id': source.file_id,
                'base_sha256': s.file(source.file_id).sha256, 'content': fixed}]}),
            self.tool('tests.run', 'passes', lambda s: {}),
            lambda s: {'schema_version': 1, 'kind': 'complete', 'request_id': 'done',
                       'checkpoint_id': s.checkpoint_id, 'summary': 'SCRIPTED_TEST_ONLY'}]
        result = self.loop.run()
        self.assertEqual('awaiting_review', result['status'], result)
        self.assertEqual(3, result['counts']['tests'])
        self.assertEqual(13, len(self.loop.baseline_ids))
        self.assertTrue(self.store.verify_chain('root').valid)
        self.assertEqual(source.raw, self.loop.original.file(source.file_id).raw)
        for key in self.loop.original.protected:
            self.assertEqual(self.loop.original.file(key), self.loop.snapshot.file(key))
        self.assertFalse(result['published'])
