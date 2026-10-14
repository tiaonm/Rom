"""Fixed proposal grammar. Parsing untrusted output never authorizes or dispatches."""
import json
import re

MAX_PROPOSAL_BYTES = 128 * 1024


class ProposalError(ValueError):
    pass


def fields(value, expected):
    if not isinstance(value, dict) or set(value) != set(expected.split()):
        raise ProposalError('SCHEMA_INVALID')


def string(value, low=1, high=64):
    if not isinstance(value, str) or not low <= len(value) <= high:
        raise ProposalError('SCHEMA_INVALID')
    try:
        value.encode('utf-8')
    except UnicodeError as exc:
        raise ProposalError('SCHEMA_INVALID') from exc
    return value


def integer(value, low, high):
    if type(value) is not int or not low <= value <= high:
        raise ProposalError('SCHEMA_INVALID')


def ids(value, low=1):
    if not isinstance(value, list) or not low <= len(value) <= 128:
        raise ProposalError('SCHEMA_INVALID')
    for item in value:
        string(item)
    if len(value) != len(set(value)):
        raise ProposalError('SCHEMA_INVALID')


def parse_proposal(raw):
    if not isinstance(raw, bytes) or not 1 <= len(raw) <= MAX_PROPOSAL_BYTES:
        raise ProposalError('PROPOSAL_SIZE')

    def pairs(items):
        value = {}
        for key, item in items:
            if key in value:
                raise ProposalError('DUPLICATE_KEY')
            value[key] = item
        return value

    def constant(_):
        raise ProposalError('SCHEMA_INVALID')

    try:
        value = json.loads(raw.decode('utf-8'), object_pairs_hook=pairs, parse_constant=constant)
        if not isinstance(value, dict):
            raise ProposalError('SCHEMA_INVALID')
        integer(value.get('schema_version'), 1, 1)
        if not re.fullmatch(r'[A-Za-z0-9_-]{1,64}', string(value.get('request_id'))):
            raise ProposalError('SCHEMA_INVALID')
        kind = value.get('kind')
        if kind == 'complete':
            fields(value, 'schema_version request_id kind checkpoint_id summary')
            string(value['checkpoint_id'])
            string(value['summary'], high=2000)
        elif kind == 'needs_clarification':
            fields(value, 'schema_version request_id kind question')
            string(value['question'], high=2000)
        elif kind == 'request_scope':
            fields(value, 'schema_version request_id kind reason requested_file_ids')
            string(value['reason'], high=2000)
            ids(value['requested_file_ids'], low=0)
        elif kind == 'tool':
            fields(value, 'schema_version request_id kind tool input')
            tool, body = value['tool'], value['input']
            shape = {'repo.read': 'checkpoint_id file_id start_line line_count',
                     'repo.search': 'checkpoint_id literal_query file_ids max_results',
                     'repo.patch': 'checkpoint_id edits', 'tests.run': 'checkpoint_id'}
            if not isinstance(tool, str) or tool not in shape:
                raise ProposalError('TOOL_NOT_REGISTERED')
            fields(body, shape[tool])
            string(body['checkpoint_id'])
            if tool == 'repo.read':
                string(body['file_id'])
                integer(body['start_line'], 1, 2147483647)
                integer(body['line_count'], 1, 200)
            elif tool == 'repo.search':
                string(body['literal_query'], high=256)
                ids(body['file_ids'])
                integer(body['max_results'], 1, 20)
            elif tool == 'repo.patch':
                edits = body['edits']
                if not isinstance(edits, list) or not 1 <= len(edits) <= 4:
                    raise ProposalError('SCHEMA_INVALID')
                for edit in edits:
                    if isinstance(edit,dict) and 'replacements' in edit:
                        fields(edit,'file_id base_sha256 replacements')
                        replacements=edit['replacements']
                        if not isinstance(replacements,list) or not 1<=len(replacements)<=16:
                            raise ProposalError('SCHEMA_INVALID')
                        for item in replacements:
                            fields(item,'old_text new_text')
                            string(item['old_text'],1,32768)
                            string(item['new_text'],0,32768)
                    else:
                        fields(edit, 'file_id base_sha256 content')
                        string(edit['content'], 0, 131072)
                    string(edit['file_id'])
                    if not re.fullmatch('[0-9a-f]{64}', string(edit['base_sha256'])):
                        raise ProposalError('SCHEMA_INVALID')
        else:
            raise ProposalError('SCHEMA_INVALID')
        return value
    except (UnicodeError, json.JSONDecodeError, RecursionError, KeyError, TypeError, ValueError) as exc:
        if isinstance(exc, ProposalError):
            raise
        raise ProposalError('SCHEMA_INVALID') from exc
