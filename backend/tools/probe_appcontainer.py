"""用合成文件验证原生 Runner；不会读取用户项目、启用虚拟化或访问公网。"""
import argparse
import hashlib
import json
from pathlib import Path
import socket
import subprocess
import tempfile
import time


def probe(helper, runtime):
    files = json.loads((runtime / 'runtime-lock.json').read_text(encoding='utf-8'))['files']
    tree_hash = hashlib.sha256(''.join(name + '\t' + files[name] + '\n' for name in sorted(files)).encode()).hexdigest()
    with tempfile.TemporaryDirectory(prefix='xingshu-lpac-probe-') as temp:
        root = Path(temp)
        (root / 'work').mkdir(); (root / 'control').mkdir()
        outside = root / 'outside.txt'
        outside.write_text('synthetic-host-data', encoding='utf-8')
        with socket.socket() as listener:
            listener.bind(('127.0.0.1', 0)); listener.listen()
            port = listener.getsockname()[1]
            code = '''import _winapi, os, socket, subprocess, sys, unittest
class BoundaryTests(unittest.TestCase):
    def test_calculation(self):
        self.assertEqual(4, sum([1, 3]))
    def test_host_read_denied(self):
        with self.assertRaises(PermissionError):
            open(OUTSIDE, 'rb')
    def test_native_host_read_denied(self):
        with self.assertRaises(PermissionError) as raised:
            _winapi.CreateFile(OUTSIDE, 0x80000000, 3, 0, 3, 0, 0)
        self.assertEqual(5, raised.exception.winerror)
    def test_workspace_write_denied(self):
        with self.assertRaises(PermissionError):
            open('created.txt', 'w')
    def test_network_denied(self):
        with self.assertRaises(PermissionError) as raised:
            with socket.socket() as connection:
                connection.settimeout(1)
                connection.connect(('127.0.0.1', PORT))
        self.assertEqual(10013, raised.exception.winerror)
    def test_child_creation_denied(self):
        with self.assertRaises(OSError) as raised:
            subprocess.Popen([sys.executable, '-c', 'print(1)'])
        self.assertEqual(367, raised.exception.winerror)
    def test_no_parent_credentials(self):
        self.assertNotIn('ASTRACORE_TEST_SECRET', os.environ)
'''
            (root / 'work/test_boundary.py').write_text('OUTSIDE=' + repr(str(outside)) + '\nPORT=' + str(port) + '\n' + code, encoding='utf-8')
            import os
            env = dict(os.environ, ASTRACORE_TEST_SECRET='synthetic-only')
            child = subprocess.Popen([str(helper), str(runtime), str(root), '15', '256', '32768', tree_hash],
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)
            try:
                child.wait(timeout=30)
            finally:
                if child.poll() is None:
                    child.stdin.close()
                    child.wait(timeout=10)
            output = child.stdout.read().decode('utf-8', errors='replace')
            diagnostic = child.stderr.read().decode('utf-8', errors='replace')
            child.stdin.close(); child.stdout.close(); child.stderr.close()
            result = {'native': json.loads(output) if output.strip().startswith('{') else output,
                      'helper_exit': child.returncode, 'helper_stderr': diagnostic,
                      'stdout': (root / 'control/stdout.txt').read_text(encoding='utf-8', errors='replace') if (root / 'control/stdout.txt').exists() else '',
                      'stderr': (root / 'control/stderr.txt').read_text(encoding='utf-8', errors='replace') if (root / 'control/stderr.txt').exists() else ''}
            print(json.dumps(result, ensure_ascii=True, indent=2))
            return 0 if child.returncode == 0 and result['native'].get('exit_code') == 0 else 1


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('helper', type=Path); parser.add_argument('runtime', type=Path)
    args = parser.parse_args(); raise SystemExit(probe(args.helper.resolve(), args.runtime.resolve()))
