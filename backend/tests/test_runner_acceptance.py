"""Opt-in native acceptance: fixed synthetic code, no user projects or model calls."""
import hashlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
import uuid
import zipfile
from xml.etree import ElementTree as ET

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from domain.execution_manifest import ExecutionManifest
from domain.sandbox import SandboxDenied
from runtime.appcontainer_backend import AppContainerPythonBackend, checked_tree
from runtime.python_runner_verifier import verify_result
from runtime.runner_evidence import persist_evidence, evidence_archive


@unittest.skipUnless(os.environ.get('XINGSHU_CODING_LPAC_SMOKE') == '1', 'explicit native acceptance only')
class NativeAcceptanceTests(unittest.TestCase):
    def run_case(self, code, *, timeout=10, cancel_after=None, output_limit=32768):
        with tempfile.TemporaryDirectory(prefix='xingshu-acceptance-') as temp:
            root = Path(temp)
            source = root / 'original'; source.mkdir()
            (source / 'test_case.py').write_text(code, encoding='utf-8', newline='')
            expected = checked_tree(source)
            job = root / 'run'; job.mkdir()
            for folder in ('input', 'work'):
                (job / folder).mkdir()
                (job / folder / 'test_case.py').write_text(code, encoding='utf-8', newline='')
            backend = AppContainerPythonBackend.from_environment()
            self.assertEqual('candidate', backend.readiness().status)
            manifest = ExecutionManifest(task_id='synthetic-acceptance', run_id=uuid.uuid4().hex,
                input_hashes=expected, work_hashes=expected, writable_files=(),
                runtime_sha256=backend.runtime_sha256, helper_sha256=backend.helper_sha256,
                timeout_seconds=timeout, max_output_bytes=output_limit)
            event = threading.Event()
            timer = threading.Timer(cancel_after, event.set) if cancel_after else None
            if timer: timer.start()
            try:
                result = backend.execute_manifest(job, manifest, event)
            finally:
                if timer: timer.cancel()
            evidence = verify_result(manifest, result, input_unchanged=checked_tree(job / 'input') == expected,
                work_unchanged=checked_tree(job / 'work') == expected, original_scope_unchanged=checked_tree(source) == expected)
            self.assertTrue(evidence['native']['cleanup_verified'], result)
            self.assertTrue(evidence['native']['profile_deleted'], result)
            self.assertTrue(evidence['original_scope_unchanged'])
            self.assertLessEqual(sum((job / 'control' / f'{p}.txt').stat().st_size for p in ('stdout', 'stderr')), output_limit)
            import psutil
            self.assertFalse(psutil.pid_exists(evidence['native']['pid']), 'Runner left a process behind')
            persist_evidence(job, evidence)
            with zipfile.ZipFile(io.BytesIO(evidence_archive(job, evidence['evidence_sha256']))) as archive:
                self.assertEqual({'manifest.json', 'evidence.json', 'junit.xml', 'stdout.txt', 'stderr.txt'}, set(archive.namelist()))
                ET.fromstring(archive.read('junit.xml'))
            (job / 'control/junit.xml').write_text('tampered', encoding='utf-8')
            with self.assertRaises(SandboxDenied):
                evidence_archive(job, evidence['evidence_sha256'])
            return evidence

    def test_pass_and_junit(self):
        e = self.run_case('import unittest\nclass Check(unittest.TestCase):\n def test_add(self): self.assertEqual(2+3,5)\n')
        self.assertTrue(e['tests_passed'])
        self.assertEqual('passed', e['test_cases']['cases'][0]['status'])

    def test_failure_is_not_success(self):
        e = self.run_case('import unittest\nclass Check(unittest.TestCase):\n def test_bad(self): self.assertEqual(2,3)\n')
        self.assertTrue(e['verifier_passed'])
        self.assertFalse(e['tests_passed'])
        self.assertEqual('failure', e['test_cases']['cases'][0]['status'])

    def test_timeout_cleans_process(self):
        e = self.run_case('import unittest,time\nclass Check(unittest.TestCase):\n def test_wait(self): time.sleep(60)\n', timeout=2)
        self.assertEqual('timed_out', e['native']['status'])
        self.assertFalse(e['tests_passed'])

    def test_cancel_cleans_process(self):
        e = self.run_case('import unittest,time\nclass Check(unittest.TestCase):\n def test_wait(self): time.sleep(60)\n', cancel_after=2)
        self.assertEqual('cancelled', e['native']['status'])
        self.assertFalse(e['tests_passed'])

    def test_output_limit_cleans_process(self):
        e = self.run_case('import unittest\nclass Check(unittest.TestCase):\n def test_noise(self):\n  while True: print("x"*2000,flush=True)\n', output_limit=4096)
        self.assertEqual('output_limit', e['native']['status'])
        self.assertFalse(e['tests_passed'])


if __name__ == '__main__':
    unittest.main()
