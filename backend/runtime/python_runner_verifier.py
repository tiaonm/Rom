"""宿主独立核验隔离证据与文件哈希；项目输出是测试报告，不是安全证明。"""
import hashlib
import json
import math
from xml.etree import ElementTree as ET

from domain.sandbox import canonical


def verify_result(manifest, result, *, input_unchanged, work_unchanged, original_scope_unchanged):
    native = result.get('native', {})
    isolation = (native.get('schema_version') == 1 and native.get('appcontainer') is True
                 and native.get('lpac') is True and native.get('cleanup_verified') is True
                 and native.get('profile_deleted') is True and native.get('error_code') == 0
                 and result.get('helper_exit_code') == 0)
    prefix = 'XINGSHU_PREFLIGHT_RESULT='
    lines = result.get('stdout', '').splitlines()
    preflight = None; summary = None; cases = None
    try:
        if lines and lines[0].startswith(prefix) and sum(p.startswith(prefix) for p in lines) == 1:
            preflight = json.loads(lines[0][len(prefix):])
        summaries = [p.split('=', 1)[1] for p in lines if p.startswith('XINGSHU_UNITTEST_RESULT=')]
        if len(summaries) == 1:
            candidate = json.loads(summaries[0])
            keys = {'tests_run', 'failures', 'errors', 'skipped', 'unexpected_successes'}
            if (set(candidate) == keys and all(type(n) is int and 0 <= n <= 100000 for n in candidate.values())
                    and 0 < candidate['tests_run'] and candidate['skipped'] < candidate['tests_run']
                    and all(candidate[k] <= candidate['tests_run'] for k in keys - {'tests_run'})):
                summary = candidate
        reports = [p.split('=', 1)[1] for p in lines if p.startswith('XINGSHU_UNITTEST_CASES=')]
        if len(reports) == 1 and len(reports[0]) <= 120000:
            report = json.loads(reports[0])
            if (isinstance(report, dict) and set(report) == {'cases', 'truncated'}
                    and type(report['truncated']) is bool and isinstance(report['cases'], list)
                    and len(report['cases']) <= 128 and all(valid_case(c) for c in report['cases'])):
                cases = report
    except (ValueError, TypeError, AttributeError):
        pass
    expected_checks = ['host_canary_read_denied', 'write_denied', 'write_denied'] + ['network_socket_denied'] * 4 + ['child_process_denied']
    preflight_passed = preflight == {'passed': True, 'checks': expected_checks}
    verified = bool(isolation and preflight_passed and input_unchanged and work_unchanged and original_scope_unchanged)
    tests_passed = bool(verified and summary and native.get('executed') is True
                        and native.get('status') == 'exited' and native.get('exit_code') == 0
                        and not any(summary[k] for k in ('failures', 'errors', 'unexpected_successes')))
    if cases and (any(c['status'] in {'failure', 'error', 'unexpected_success'} for c in cases['cases'])
                  or (not cases['truncated'] and summary and len(cases['cases']) != summary['tests_run'])):
        tests_passed = False
    evidence = {'schema_version': 1, 'manifest_sha256': manifest.digest(), 'manifest': manifest.payload(),
                'backend': manifest.backend, 'simulation': False, 'native': native,
                'preflight_passed': preflight_passed, 'verifier_passed': verified,
                'input_unchanged': input_unchanged, 'work_unchanged': work_unchanged,
                'original_scope_unchanged': original_scope_unchanged,
                'test_report': summary, 'test_cases': cases, 'tests_passed': tests_passed,
                'test_report_trust': 'guest-reported-not-semantic-proof', 'merge_allowed': False,
                'stdout_sha256': hashlib.sha256(result.get('stdout', '').encode()).hexdigest(),
                'stderr_sha256': hashlib.sha256(result.get('stderr', '').encode()).hexdigest()}
    evidence['evidence_sha256'] = hashlib.sha256(canonical(evidence)).hexdigest()
    return evidence


def valid_case(value):
    return (isinstance(value, dict) and set(value) == {'name', 'status', 'message', 'seconds'}
            and isinstance(value['name'], str) and len(value['name']) <= 300
            and value['status'] in {'passed', 'failure', 'error', 'skipped', 'expected_failure', 'unexpected_success'}
            and isinstance(value['message'], str) and len(value['message']) <= 500
            and type(value['seconds']) in {int, float} and math.isfinite(value['seconds'])
            and 0 <= value['seconds'] <= 120)


def junit_xml(evidence):
    """XML is built on the host, never parsed from guest XML or used as isolation proof."""
    suite = ET.Element('testsuite', name='unittest', hostname='isolated-runner')
    report = evidence.get('test_cases') or {'cases': [], 'truncated': True}
    for case in report['cases']:
        node = ET.SubElement(suite, 'testcase', name=case['name'], time=str(case['seconds']))
        status = case['status']
        if status in {'failure', 'error', 'unexpected_success'}:
            ET.SubElement(node, 'error' if status == 'error' else 'failure', message=status).text = case['message']
        elif status in {'skipped', 'expected_failure'}:
            ET.SubElement(node, 'skipped', message=status).text = case['message']
    if report['truncated'] or not evidence.get('tests_passed') and not any(
            c['status'] in {'error', 'failure', 'unexpected_success'} for c in report['cases']):
        node = ET.SubElement(suite, 'testcase', name='runner_verification')
        ET.SubElement(node, 'error', message='Incomplete report or execution not accepted').text = str(evidence.get('native', {}).get('status', 'unknown'))
    suite.set('tests', str(len(suite)))
    suite.set('failures', str(len(suite.findall('testcase/failure'))))
    suite.set('errors', str(len(suite.findall('testcase/error'))))
    suite.set('skipped', str(len(suite.findall('testcase/skipped'))))
    # XML 1.0 cannot contain low control characters from exception messages.
    raw = ET.tostring(suite, encoding='unicode')
    return ''.join(c for c in raw if c in '\t\n\r' or ord(c) >= 32).encode('utf-8')
