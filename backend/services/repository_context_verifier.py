"""Offline context associations and source-byte accounting, never project execution."""
import base64
import json

from domain.repository_snapshot import digest, encoded
from services.repository_context_service import RepositoryContextManager, interval_union
from services.repository_index_service import POLICY_VERSION


def verify_contexts(events, data, operations, fail, unavailable):
    packs, inputs, results, positions = {}, {}, {}, {}
    operation_rows={op['request_id']:op for op in operations}
    for sequence,row in enumerate(events,1):
        event=row['event']; value=data.get(event['payload_ref'])
        if not isinstance(value,dict): continue
        details=value.get('details',{}); request=details.get('request_id')
        if event['event_type']=='agent.context.packed':
            if request in packs: fail('DUPLICATE_CONTEXT_PACK',sequence)
            packs[request]=(details['pack'],event['payload_ref'],sequence)
        if event['event_type']=='agent.operation.input': inputs[request]=details['parameters']
        if event['event_type']=='agent.operation.result':
            ref=next(iter(details.get('evidence_refs',[])),None)
            if ref in data: results[request]=(data[ref],ref,sequence)
        if event['event_type']=='agent.operation.dispatched': positions[request]=sequence
    refs={ref:pack for pack,ref,_ in packs.values()}
    cumulative={}
    for op in sorted(operations,key=lambda o:packs.get(o['request_id'],(None,None,0))[2]):
        binding=json.loads(op['binding_json']); request=op['request_id']
        if not binding.get('context_pack_sha256'): continue  # Historical A packets retain their old format.
        if request not in packs:
            unavailable.append({'request_id':request,'reason':'context_pack_unavailable'}); continue
        pack,ref,sequence=packs[request]; manifest=pack['manifest']
        if (manifest['schema_version']!=1 or manifest['policy_version']!=POLICY_VERSION or
            digest(encoded(manifest))!=binding['context_pack_sha256'] or pack['pack_sha256']!=binding['context_pack_sha256']):
            fail('CONTEXT_MANIFEST_HASH',sequence)
        parameters=inputs.get(request)
        if parameters is None:
            unavailable.append({'request_id':request,'reason':'context_input_unavailable'}); continue
        payload=parameters['payload'].encode(); sent=json.loads(payload)
        messages=sent.get('messages') if isinstance(sent,dict) else sent
        if (messages!=pack['messages'] or digest(encoded(messages))!=manifest['messages_sha256'] or
            digest(payload)!=manifest['payload_sha256'] or len(payload)!=manifest['context_bytes'] or
            not messages or messages[0]['role']!='system' or digest(messages[0]['content'].encode())!=manifest['rules_sha256']):
            fail('CONTEXT_SENT_BYTES_MISMATCH',sequence)
        if any(manifest[k]!=binding[k] for k in ('checkpoint_id','resource_manifest_sha256','grant_id','grant_version')):
            fail('CONTEXT_BINDING_MISMATCH',sequence)
        if request in positions and sequence>=positions[request]: fail('CONTEXT_PACK_AFTER_DISPATCH',sequence)
        if manifest.get('packing_version') == 2:
            for message in messages[1:]:
                if message['role']!='user': continue
                value=json.loads(message['content'])
                if value.get('origin')!='tool_result_history': continue
                result=value['result']; source=results.get(result.get('call_id'))
                row=operation_rows.get(result.get('call_id'))
                expected=({**source[0]['output'],'payload_ref':source[1],
                    'payload_sha256':digest(encoded(source[0])),
                    'observed_usage':json.loads(row['actual_json'])} if source and row and row['actual_json'] else None)
                if result.get('call_id') and (not source or source[2]>=sequence or
                        source[0].get('late_discarded') or expected!=result):
                    fail('CONTEXT_TRANSCRIPT_RESULT',sequence)
        source_pack=pack if pack['source_snapshot'] is not None else refs.get(pack['source_snapshot_ref'])
        if source_pack is None or source_pack.get('source_snapshot') is None:
            unavailable.append({'request_id':request,'reason':'context_source_unavailable'}); continue
        files={}
        for f in source_pack['source_snapshot']:
            raw=base64.b64decode(f['raw_base64'],validate=True)
            if digest(raw)!=f['sha256'] or f['file_id'] in files: fail('CONTEXT_SOURCE_HASH',sequence)
            files[f['file_id']]=(f['sha256'],raw)
        checkpoint=digest(encoded({'manifest':manifest['resource_manifest_sha256'],
            'files':{key:sha for key,(sha,_) in files.items()}}))
        if checkpoint!=manifest['checkpoint_id']: fail('CONTEXT_SOURCE_CHECKPOINT',sequence)
        observed=[]
        for message in messages[1:]:
            if message['role']=='user':
                try: observed.extend(RepositoryContextManager.source_records(json.loads(message['content'])))
                except ValueError: fail('CONTEXT_DATA_SCHEMA',sequence)
        # Repeated latest results can occur in more than one message; they do not create new origins.
        if {encoded(p) for p in observed}!={encoded(p) for p in manifest['origins']}:
            fail('CONTEXT_SOURCE_INVENTORY',sequence)
        task=binding.get('task_id',op['root_task_id'])
        # A packed/released request is a proposal, not evidence of disclosure.
        # Unknown dispatches retain held budget and remain separately uncertain.
        unique={key:[list(pair) for pair in value] for key,value in cumulative.get(task,{}).items()}
        for p in manifest['origins']:
            source=files.get(p['file_id'])
            if not source or source[0]!=p['source_sha256'] or p['checkpoint_id']!=manifest['checkpoint_id']:
                fail('CONTEXT_SOURCE_BINDING',sequence); continue
            if any(type(p[k]) is not int for k in ('byte_start','byte_end','line_start','line_end')) or not 0<=p['byte_start']<=p['byte_end']<=len(source[1]):
                fail('CONTEXT_SOURCE_RANGE',sequence); continue
            operation=results.get(p['operation_id'])
            if not operation:
                unavailable.append({'request_id':request,'reason':'context_origin_operation_unavailable'}); continue
            if operation[2]>=sequence or operation[0].get('late_discarded') or operation[0]['kind'] not in ('repo.read','repo.search','context.index'):
                fail('CONTEXT_ORIGIN_NOT_PRIOR_RESULT',sequence)
            ids=p.get('operation_ids',[p['operation_id']])
            prior=[]
            for origin_id in ids:
                origin=results.get(origin_id)
                if (not origin or origin[2]>=sequence or origin[0].get('late_discarded') or
                    origin[0]['kind'] not in ('repo.read','repo.search','context.index')):
                    fail('CONTEXT_MERGED_ORIGIN',sequence); continue
                prior.extend(RepositoryContextManager.source_records(origin[0]['output']))
            ranges=interval_union([[q['byte_start'],q['byte_end']] for q in prior if
                q['file_id']==p['file_id'] and q['source_sha256']==p['source_sha256']])
            if not any(start<=p['byte_start']<=p['byte_end']<=end for start,end in ranges):
                fail('CONTEXT_ORIGIN_RANGE_NOT_ACQUIRED',sequence)
            key=p['file_id']+':'+p['source_sha256']
            unique[key]=interval_union(unique.get(key,[])+[[p['byte_start'],p['byte_end']]])
        if (unique!=manifest['unique_source_intervals'] or sum(e-s for intervals in unique.values() for s,e in intervals)
                !=manifest['unique_source_bytes']): fail('CONTEXT_UNIQUE_SOURCE_METER',sequence)
        for message in messages[1:]:
            if message['role']!='user': continue
            def check_text(value):
                if isinstance(value,dict):
                    p=value.get('provenance')
                    text=value.get('content',value.get('snippet'))
                    if isinstance(p,dict) and isinstance(text,str):
                        source=files.get(p['file_id'])
                        if source is not None and not source[1][p['byte_start']:p['byte_end']].startswith(text.encode()):
                            fail('CONTEXT_FRAGMENT_SOURCE_TEXT',sequence)
                    for key,item in value.items():
                        if key!='provenance': check_text(item)
                elif isinstance(value,list):
                    for item in value: check_text(item)
            check_text(json.loads(message['content']))
        result=results.get(request)
        if request in positions and op['state']=='settled' and result and not result[0].get('late_discarded'):
            cumulative[task]=unique
    return len(packs)
