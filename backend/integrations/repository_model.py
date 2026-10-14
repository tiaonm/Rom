"""Bounded DeepSeek transport for repository evaluation; no implicit retries.

Uses a fixed host worker process so DNS, TLS and slow streams share one killable
deadline. Credentials enter only its private stdin, never arguments/evidence.
The existing chat client is deliberately not used: it adds undeclared prompts.
"""
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time

from domain.repository_snapshot import encoded

PRICING_VERSION = 'deepseek-flash-usd-peak-2026-10-13'
PRICING_SOURCE = 'https://api-docs.deepseek.com/quick_start/pricing/'
PRICING_VALID_UNTIL = datetime(2026, 10, 14, 16, 0, tzinfo=timezone.utc).timestamp()
CONTEXT_TOKENS = 1048576  # Conservatively uses the full documented 1M window.
OUTPUT_TOKENS = 16384  # Whole-file patches for the frozen 21–24 KiB modules; still bounded.
MAX_RESPONSE_BYTES = 128 * 1024
ENDPOINT = 'https://api.deepseek.com/chat/completions'
MODELS = frozenset({'deepseek-flash', 'deepseek-v4-flash'})


class ModelOutcomeUnknown(RuntimeError):
    """Possibly sent/billed: retain the complete reservation and stop."""


class RepositoryDeepSeekClient:
    context_window_tokens = CONTEXT_TOKENS
    def __init__(self, *, api_key, model, base_url, reasoning_effort=None):
        if model not in MODELS or base_url.rstrip('/') not in {'https://api.deepseek.com', 'https://api.deepseek.com/v1'}:
            raise ValueError('PROVIDER_CONFIGURATION_NOT_SUPPORTED')
        if reasoning_effort is not None and (type(reasoning_effort) is not str or reasoning_effort != 'high'):
            raise ValueError('REASONING_CONFIGURATION_NOT_SUPPORTED')
        self._api_key, self.model, self.reasoning_effort = api_key, model, reasoning_effort
        configuration = {'endpoint': ENDPOINT, 'model': model,
            'pricing_version': PRICING_VERSION, 'thinking': 'enabled' if reasoning_effort else 'disabled',
            'max_tokens': OUTPUT_TOKENS, 'redirects': False, 'retries': 0}
        if reasoning_effort: configuration['reasoning_effort'] = reasoning_effort
        self.endpoint_digest = hashlib.sha256(encoded(configuration)).hexdigest()

    @staticmethod
    def check_pricing(now=None):
        now = time.time() if now is None else now
        if now >= PRICING_VALID_UNTIL:
            raise ValueError('PRICE_EVIDENCE_EXPIRED')

    @staticmethod
    def cost_bound(input_tokens, output_tokens):
        if any(type(n) is not int or n < 0 for n in (input_tokens, output_tokens)):
            raise ValueError('INVALID_USAGE_RECEIPT')
        # Published peak cache-miss $0.30/M input and $1.20/M output.
        # USD micro-units: ceil((3 * input + 12 * output) / 10).
        return (3 * input_tokens + 12 * output_tokens + 9) // 10

    def preview(self):
        self.check_pricing()
        return {'provider_id': 'deepseek', 'model_id': self.model, 'endpoint': ENDPOINT,
                'endpoint_config_digest': self.endpoint_digest, 'credential_present': bool(self._api_key),
                'pricing_version': PRICING_VERSION, 'pricing_source': PRICING_SOURCE, 'currency': 'USD',
                'price_valid_until': PRICING_VALID_UNTIL, 'input_reservation_basis': 'entire_provider_context_window',
                'maximum_request_cost_microunits': self.cost_bound(CONTEXT_TOKENS, OUTPUT_TOKENS),
                'max_output_tokens': OUTPUT_TOKENS, 'max_response_bytes': MAX_RESPONSE_BYTES,
                'timeout_seconds': 120, 'automatic_retries': 0,
                'thinking_mode': 'enabled' if self.reasoning_effort else 'disabled',
                'reasoning_effort': self.reasoning_effort}

    def prepare(self, messages):
        self.check_pricing()
        if not self._api_key:
            raise ValueError('MODEL_CREDENTIALS_REQUIRED')
        if not isinstance(messages, list) or not 2 <= len(messages) <= 64:
            raise ValueError('CONTEXT_INVALID')
        for i, message in enumerate(messages):
            if (not isinstance(message, dict) or set(message) != {'role', 'content'}
                    or message['role'] not in ({'system'} if i == 0 else {'user', 'assistant'})
                    or not isinstance(message['content'], str)):
                raise ValueError('CONTEXT_INVALID')
        request = {'model': self.model, 'messages': messages,
                   'thinking': {'type': 'enabled' if self.reasoning_effort else 'disabled'},
                   'max_tokens': OUTPUT_TOKENS, 'stream': False,
                   'response_format': {'type': 'json_object'}}
        if self.reasoning_effort: request['reasoning_effort'] = self.reasoning_effort
        else: request['temperature'] = 0
        payload = encoded(request)
        if len(payload) > 128 * 1024:
            raise ValueError('CONTEXT_LIMIT')
        return payload

    def send(self, payload, cancel):
        """Call only after the host has durably consumed a permit and budget."""
        self.check_pricing()
        if not self._api_key or not isinstance(payload, bytes) or len(payload) > 128 * 1024:
            raise ValueError('UNPREPARED_MODEL_REQUEST')
        worker = Path(__file__).resolve().parents[1] / 'runtime/repository_model_worker.py'
        environment = {key: value for key, value in os.environ.items()
                       if key.upper() in {'SYSTEMROOT', 'WINDIR', 'TEMP', 'TMP', 'SYSTEMDRIVE'}}
        observer = getattr(self, 'worker_observer', None)
        if observer is not None:
            observer('prepared', {'worker_path': str(worker), 'credential_delivery': 'not_started'})
        command = [sys.executable, '-I', str(worker)]
        if getattr(self, 'active_request_id', None):
            command += ['--operation-id', self.active_request_id]
        process = subprocess.Popen(command, stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=environment,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        started = time.monotonic()
        data = encoded({'api_key': self._api_key, 'payload': payload.decode('utf-8')})
        try:
            if observer is not None:
                from runtime.repository_process_identity import process_fact
                observer('spawned', {**process_fact(process.pid), 'worker_path': str(worker),
                    'credential_delivery': 'not_started'})
            while True:
                if cancel.is_set() or time.monotonic() - started >= 120:
                    raise ModelOutcomeUnknown('MODEL_CANCELLED_OR_TIMED_OUT')
                try:
                    output, _ = process.communicate(input=data, timeout=min(0.25, 120 - (time.monotonic() - started)))
                    break
                except subprocess.TimeoutExpired:
                    data = None
            if process.returncode != 0 or len(output) > MAX_RESPONSE_BYTES:
                raise ModelOutcomeUnknown('MODEL_TRANSPORT_OR_SIZE_FAILURE')
            value = json.loads(output)
            usage = value['usage']
            cost = self.cost_bound(usage['prompt_tokens'], usage['completion_tokens'])
            if usage.get('completion_tokens_details') is not None:
                details = usage['completion_tokens_details']
                if not isinstance(details, dict): raise ValueError('INVALID_USAGE_RECEIPT')
                if 'reasoning_tokens' in details:
                    reasoning = details['reasoning_tokens']
                    if type(reasoning) is not int or not 0 <= reasoning <= usage['completion_tokens']:
                        raise ValueError('INVALID_USAGE_RECEIPT')
            if value['model'] not in MODELS or value['choices'][0]['finish_reason'] != 'stop':
                raise ModelOutcomeUnknown('MODEL_INCOMPLETE_OR_CHANGED')
            content = value['choices'][0]['message']['content']
            if not isinstance(content, str) or len(content.encode('utf-8')) > MAX_RESPONSE_BYTES:
                raise ModelOutcomeUnknown('MODEL_CONTENT_INVALID')
            return {'content': content, 'response': value, 'raw_response_bytes': len(output),
                    'cost_microunits': cost, 'cost_basis': 'usage_receipt_at_verified_peak_rates',
                    'invoice_verified': False, 'pricing_version': PRICING_VERSION}
        except (ValueError, KeyError, TypeError, IndexError) as exc:
            raise ModelOutcomeUnknown('MODEL_USAGE_OR_RESPONSE_UNVERIFIED') from exc
        finally:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=5)
            for stream in (process.stdin, process.stdout):
                if stream:
                    stream.close()
            if observer is not None:
                observer('cleaned', {'pid': process.pid, 'exited': True})
