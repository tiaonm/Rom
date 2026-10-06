"""Host-written, bounded execution artifacts shared by both Python entrypoints."""
import hashlib
import io
import json
import zipfile
from pathlib import Path

from domain.sandbox import SandboxDenied, canonical
from runtime.python_runner_verifier import junit_xml


def persist_evidence(job, evidence):
    control = Path(job) / 'control'
    control.mkdir(exist_ok=True)
    artifacts = {'manifest.json': canonical(evidence['manifest']), 'junit.xml': junit_xml(evidence)}
    for name in ('stdout', 'stderr'):
        path = control / (name + '.txt')
        if path.exists() and hashlib.sha256(path.read_bytes()).hexdigest() != evidence[name + '_sha256']:
            raise SandboxDenied('EVIDENCE_LOG_CHANGED')
        if not path.exists():
            artifacts[name + '.txt'] = b''
    for name, content in artifacts.items():
        with (control / name).open('xb') as output:
            output.write(content)
    artifact_hashes = {name: hashlib.sha256((control / name).read_bytes()).hexdigest()
                       for name in ('manifest.json', 'junit.xml', 'stdout.txt', 'stderr.txt')}
    evidence['artifact_hashes'] = artifact_hashes
    evidence.pop('evidence_sha256', None)
    evidence['evidence_sha256'] = hashlib.sha256(canonical(evidence)).hexdigest()
    with (control / 'evidence.json').open('xb') as output:
        output.write(canonical(evidence))
    return evidence


def evidence_archive(job, expected_digest):
    control = Path(job) / 'control'
    raw = (control / 'evidence.json').read_bytes()
    evidence = json.loads(raw)
    digest = evidence.pop('evidence_sha256')
    if digest != expected_digest or hashlib.sha256(canonical(evidence)).hexdigest() != digest:
        raise SandboxDenied('EVIDENCE_CHANGED')
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, 'w', zipfile.ZIP_DEFLATED) as archive:
        archive.writestr('evidence.json', raw)
        for name in ('manifest.json', 'junit.xml', 'stdout.txt', 'stderr.txt'):
            path = control / name
            if path.stat().st_size > 262144:
                raise SandboxDenied('EVIDENCE_SIZE_LIMIT')
            content = path.read_bytes()
            if hashlib.sha256(content).hexdigest() != evidence['artifact_hashes'][name]:
                raise SandboxDenied('EVIDENCE_ARTIFACT_CHANGED')
            archive.writestr(name, content)
    return stream.getvalue()
