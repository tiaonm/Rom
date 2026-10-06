"""在 LPAC 内执行固定 unittest 模板；本文件随受信任运行时发布，不来自项目。"""
import json
import os
import sys
import unittest
import time


class ReportResult(unittest.TextTestResult):
    """Bounded, guest-reported test cases; the host verifies isolation separately."""
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.cases = []
        self.case = None

    def startTest(self, test):
        super().startTest(test)
        self.started = time.monotonic()
        self.case = {'name': test.id()[:300], 'status': 'passed', 'message': '', 'seconds': 0.0}

    def addFailure(self, test, err):
        super().addFailure(test, err)
        self.case.update(status='failure', message=self._exc_info_to_string(err, test)[-500:])

    def addError(self, test, err):
        super().addError(test, err)
        self.case.update(status='error', message=self._exc_info_to_string(err, test)[-500:])

    def addSkip(self, test, reason):
        super().addSkip(test, reason)
        self.case.update(status='skipped', message=str(reason)[:500])

    def addExpectedFailure(self, test, err):
        super().addExpectedFailure(test, err)
        self.case.update(status='expected_failure')

    def addUnexpectedSuccess(self, test):
        super().addUnexpectedSuccess(test)
        self.case.update(status='unexpected_success')

    def addSubTest(self, test, subtest, err):
        super().addSubTest(test, subtest, err)
        if err:
            self.case.update(status='failure' if issubclass(err[0], test.failureException) else 'error',
                             message=self._exc_info_to_string(err, test)[-500:])

    def stopTest(self, test):
        self.case['seconds'] = round(time.monotonic() - self.started, 6)
        if len(self.cases) < 128:
            self.cases.append(self.case)
        super().stopTest(test)


def preflight(root):
    """在导入任何项目模块之前验证拒绝路径；失败立即退出，不接触项目代码。"""
    import _winapi
    import socket
    import subprocess
    checks = []
    outside = os.path.join(os.path.dirname(root), 'control', 'isolation_canary.txt')
    try:
        handle = _winapi.CreateFile(outside, 0x80000000, 3, 0, 3, 0, 0)
    except PermissionError as exc:
        if exc.winerror != 5:
            raise
        checks.append('host_canary_read_denied')
    else:
        _winapi.CloseHandle(handle)
        raise RuntimeError('HOST_CANARY_READ_ALLOWED')
    for folder in (root, os.environ['USERPROFILE']):
        try:
            with open(os.path.join(folder, 'xingshu-write-probe.txt'), 'xb'):
                pass
        except PermissionError:
            checks.append('write_denied')
        else:
            raise RuntimeError('WRITE_ALLOWED')
    for family in (socket.AF_INET, socket.AF_INET6):
        for kind in (socket.SOCK_STREAM, socket.SOCK_DGRAM):
            try:
                with socket.socket(family, kind):
                    pass
            except PermissionError as exc:
                if exc.winerror != 10013:
                    raise
                checks.append('network_socket_denied')
            else:
                raise RuntimeError('NETWORK_SOCKET_ALLOWED')
    try:
        child = subprocess.Popen([sys.executable, '-I', '-S', '-c', 'pass'])
    except OSError as exc:
        if exc.winerror != 367:
            raise
        checks.append('child_process_denied')
    else:
        child.kill(); child.wait()
        raise RuntimeError('CHILD_PROCESS_ALLOWED')
    print('XINGSHU_PREFLIGHT_RESULT=' + json.dumps({'passed': True, 'checks': checks}), flush=True)


def main():
    root = os.getcwd()
    preflight(root)
    # 隔离解释器不使用宿主 PYTHONPATH；只显式加入本次只读工作副本。
    sys.path.insert(0, root)
    suite = unittest.defaultTestLoader.discover(start_dir=root, pattern='test_*.py', top_level_dir=root)
    result = unittest.TextTestRunner(verbosity=2, resultclass=ReportResult).run(suite)
    summary = {'tests_run': result.testsRun, 'failures': len(result.failures),
               'errors': len(result.errors), 'skipped': len(result.skipped),
               'unexpected_successes': len(result.unexpectedSuccesses)}
    print('XINGSHU_UNITTEST_RESULT=' + json.dumps(summary, sort_keys=True), flush=True)
    print('XINGSHU_UNITTEST_CASES=' + json.dumps({'cases': result.cases,
          'truncated': result.testsRun > len(result.cases)}), flush=True)
    return 0 if result.testsRun > 0 and result.wasSuccessful() else 1


if __name__ == '__main__':
    raise SystemExit(main())
