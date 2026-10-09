"""Fixed transport child. No project imports, tools, redirects, retries or logs."""
import http.client
import json
import ssl
import sys


def main():
    raw = sys.stdin.buffer.read(1024 * 1024 + 1)
    if len(raw) > 1024 * 1024:
        return 2
    request = json.loads(raw)
    if set(request) != {'api_key', 'payload'}:
        return 2
    payload = request['payload'].encode('utf-8')
    if not 1 <= len(payload) <= 128 * 1024:
        return 2
    connection = http.client.HTTPSConnection('api.deepseek.com', timeout=110, context=ssl.create_default_context())
    try:
        connection.request('POST', '/chat/completions', body=payload, headers={
            'Authorization': 'Bearer ' + request['api_key'], 'Content-Type': 'application/json',
            'Accept': 'application/json', 'Accept-Encoding': 'identity'})
        response = connection.getresponse()
        if response.status != 200 or response.getheader('Content-Encoding', 'identity') != 'identity':
            return 3
        body = response.read(128 * 1024 + 1)
        if len(body) > 128 * 1024:
            return 4
        sys.stdout.buffer.write(body)
        return 0
    finally:
        connection.close()


if __name__ == '__main__':
    try:
        code = main()
    except Exception:
        code = 5  # Never print headers, credential-bearing exceptions or request bodies.
    raise SystemExit(code)
