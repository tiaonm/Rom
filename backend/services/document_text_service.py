"""文档解析的资源闸门；这是固定解析器，不是允许用户代码执行的沙箱。"""
import base64
import json
from pathlib import Path
import subprocess
import sys
import time
import psutil
from runtime.execution_policy import application_environment


def extract_document(suffix, raw):
    if len(raw) > 512 * 1024:
        raise ValueError('DOCUMENT_BYTE_LIMIT')
    script = Path(__file__).resolve().parents[1] / 'runtime' / 'document_decoder.py'
    # -I 不加载用户项目路径；子进程只拿到必要系统环境，无模型和 Worker 凭据。
    process = subprocess.Popen([sys.executable, '-I', str(script)],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        env=application_environment(), creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    request = json.dumps({'suffix': suffix, 'data': base64.b64encode(raw).decode('ascii')}).encode('ascii')
    deadline = time.monotonic() + 3
    try:
        while True:
            try:
                output, _ = process.communicate(request, timeout=.1)
                break
            except subprocess.TimeoutExpired:
                request = None
                try:
                    memory = psutil.Process(process.pid).memory_info().rss
                except psutil.NoSuchProcess:
                    memory = 0  # 子进程恰在检查前退出，下一轮 communicate 回收结果。
                if time.monotonic() >= deadline or memory > 160 * 1024 * 1024:
                    raise ValueError('DOCUMENT_RESOURCE_LIMIT')
        if process.returncode or len(output) > 160000:
            raise ValueError('DOCUMENT_PARSE_FAILED')
        result = json.loads(output)
        if 'error' in result:
            raise ValueError(result['error'])
        return result['text']
    finally:
        if process.poll() is None:
            process.kill()
        process.communicate()
