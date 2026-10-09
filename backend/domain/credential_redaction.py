"""Versioned shared best-effort masking; never a substitute for scope/consent."""
import re

REDACTION_POLICY_VERSION = 'common-credentials-v1'


def redact_common_credentials(text):
    text = re.sub(r'(?i)\b(api[_-]?key|password|secret|token)\s*[:=]\s*[\"\x27]?[^\s\"\x27,;]+', r'\1=[REDACTED]', text)
    text = re.sub(r'\bsk-[A-Za-z0-9_-]{16,}\b', '[REDACTED]', text)
    return re.sub(r'(?i)\bBearer\s+[A-Za-z0-9._~-]+', 'Bearer [REDACTED]', text)
