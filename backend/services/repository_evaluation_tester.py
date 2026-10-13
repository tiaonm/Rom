"""Real LPAC test adapter for the fixed public Milestone A evaluation."""
import hashlib
from pathlib import Path
import re
import time
import uuid

from domain.execution_manifest import ExecutionManifest
from domain.repository_snapshot import encoded
from domain.credential_redaction import redact_common_credentials
from runtime.appcontainer_backend import checked_tree
from runtime.python_runner_verifier import verify_result
from runtime.runner_evidence import persist_evidence


def public_test_cases(cases, job):
    """Bounded disclosure view; full native reports remain private and hashed."""
    result=[]
    for case in cases:
        message=case['message']
        # Native reports retain the last 500 characters. Their first line may
        # begin halfway through a host path, beyond the drive/UNC prefix. Keep
        # complete diagnostic lines, not that unverifiable leading fragment.
        if len(message)==500 and not message.startswith('Traceback (most recent call last):'):
            message=message.split('\n',1)[1] if '\n' in message else '<truncated diagnostic>'
        # Preserve relative file/line diagnostics inside this exact job, while
        # preventing its host path (and other drive/UNC paths) from leaving Rom.
        message=re.sub(re.escape(str(job))+r'[\\/](?:work|input)[\\/]',
                       '<execution-root>/',message,flags=re.IGNORECASE)
        message=re.sub(r'(?:[A-Za-z]:[\\/]|\\\\)[^\"\x27\r\n<>]*',
                       '<host-path>',message)
        message=redact_common_credentials(message)
        result.append({**case,'message':message[:500]})
    return result


class RepositoryEvaluationTester:
    def __init__(self, backend, directory, root_task_id, *, local_project=False, budget=None):
        self.backend, self.directory, self.root = backend, Path(directory), root_task_id
        self.local_project = local_project
        self.budget = budget

    def facts(self):
        readiness = self.backend.readiness()
        if readiness.status != 'candidate':
            raise ValueError('ISOLATION_BACKEND_UNAVAILABLE')
        return {'backend': self.backend.name, 'helper_sha256': self.backend.helper_sha256,
                'runtime_sha256': self.backend.runtime_sha256, 'max_execution_files': 32,
                'preflight': 'mandatory_in_each_native_job_before_project_execution'}

    def __call__(self, original, current, operation, cancel):
        self.facts()
        before, after = original.execution_files(), current.execution_files()
        hashes = lambda files: {n: hashlib.sha256(raw).hexdigest() for n, raw in files.items()}
        input_hashes, work_hashes = hashes(before), hashes(after)
        job = self.directory / uuid.uuid4().hex
        if self.budget is not None:
            with self.budget._transaction(self.root, int(time.time() * 1000)) as connection:
                self.budget._record(connection, self.root, 'agent.runner.prepared', {
                    'request_id': operation, 'run_id': job.name, 'directory': str(job),
                    'helper_sha256': self.backend.helper_sha256, 'runtime_sha256': self.backend.runtime_sha256,
                    'input_hashes': input_hashes, 'work_hashes': work_hashes,
                    'checkpoint_id': current.checkpoint_id, 'launch_order': 'identity_before_process'})
        job.mkdir(parents=True, exist_ok=False)
        for folder, files in (('input', before), ('work', after)):
            (job / folder).mkdir()
            for name, raw in files.items():
                path = job / folder / name
                path.parent.mkdir(parents=True, exist_ok=True)
                with path.open('xb') as stream:
                    stream.write(raw)
        manifest = ExecutionManifest(task_id=self.root, run_id=job.name,
            input_hashes=input_hashes, work_hashes=work_hashes,
            writable_files=tuple(f.name for f in current.files if f.file_id in current.writable),
            helper_sha256=self.backend.helper_sha256, runtime_sha256=self.backend.runtime_sha256,
            timeout_seconds=30, memory_mb=512, max_output_bytes=32768)
        started = time.monotonic()
        result = self.backend.execute_manifest(job, manifest, cancel)
        elapsed = max(1, int((time.monotonic() - started) * 1000))
        evidence = verify_result(manifest, result,
            input_unchanged=checked_tree(job / 'input') == input_hashes,
            work_unchanged=checked_tree(job / 'work') == work_hashes,
            original_scope_unchanged=original.execution_files() == before)
        evidence['original_scope_meaning'] = ('frozen consented local snapshot; live H files guarded by host invocation'
            if self.local_project else 'frozen public evaluation input; no user source tree selected')
        persist_evidence(job, evidence)
        if self.budget is not None:
            with self.budget._transaction(self.root, int(time.time() * 1000)) as connection:
                self.budget._record(connection, self.root, 'agent.runner.completed', {
                    'request_id': operation, 'run_id': job.name, 'evidence_sha256': evidence['evidence_sha256'],
                    'cleanup_verified': bool(evidence['native'].get('cleanup_verified')),
                    'profile_deleted': bool(evidence['native'].get('profile_deleted'))})
        cases = evidence.get('test_cases') or {'cases': [], 'truncated': True}
        output = {'origin': 'tool', 'trust': 'untrusted_data', 'verified': evidence['verifier_passed'],
                  'tests_passed': evidence['tests_passed'], 'cases': public_test_cases(cases['cases'],job), 'truncated': cases['truncated'],
                  'evidence_sha256': evidence['evidence_sha256'], 'checkpoint_id': current.checkpoint_id}
        if len(encoded(output)) > 16 * 1024:
            raise ValueError('TEST_OUTPUT_LIMIT')
        # Full native/manifest evidence is private; stdout cannot change host facts.
        artifacts = {name: (job / 'control' / name).read_bytes().decode('utf-8')
            for name in ('manifest.json', 'junit.xml', 'stdout.txt', 'stderr.txt')}
        if any(hashlib.sha256(text.encode()).hexdigest() != evidence['artifact_hashes'][name]
               for name, text in artifacts.items()):
            raise ValueError('RUNNER_ARTIFACT_CHANGED')
        private = {'evidence': evidence, 'stdout': result.get('stdout', ''), 'stderr': result.get('stderr', ''),
            'artifacts': artifacts}
        return output, private, {'tool_output_bytes': len(encoded(output)),
                                'test_time_ms': elapsed}
