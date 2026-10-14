"""Task-local source working set and deterministic, auditable request packing."""
import copy
from collections import OrderedDict
import base64
import json
import re

from domain.repository_snapshot import digest, encoded
from services.repository_index_service import POLICY_VERSION, PARSER_VERSION, validate_entries, bind_index


class ContextCapacityError(ValueError):
    pass


def interval_union(intervals):
    result = []
    for start, end in sorted(intervals):
        if start < 0 or end < start: raise ValueError('CONTEXT_SOURCE_RANGE')
        if result and start <= result[-1][1]: result[-1][1] = max(result[-1][1], end)
        else: result.append([start, end])
    return result


def validate_completion_minimums(value):
    if value is None:
        return {}
    if (type(value) is not dict or set(value) - {'read', 'search'} or
            any(type(n) is not int or not 1 <= n <= 20 for n in value.values())):
        raise ValueError('INVALID_HOST_COMPLETION_MINIMUMS')
    return dict(value)


class RepositoryContextManager:
    def __init__(self, *, snapshot, invocations, rules, goal, mode='directory', index_runner=None,
                 project_cache=None, project_identity=None, completion_minimums=None):
        if mode not in ('directory', 'repository'): raise ValueError('CONTEXT_MODE_INVALID')
        self.snapshot, self.invocations, self.rules, self.goal = snapshot, invocations, rules, goal
        self.original_snapshot = snapshot
        self.completion_minimums = validate_completion_minimums(completion_minimums)
        self.requested_mode, self.mode = mode, mode
        self.runner, self.cache, self.project = index_runner, project_cache, project_identity
        self.index, self.index_receipt = None, None
        self.index_checkpoint = None
        self.latest, self.verification = None, None
        self.baseline = None
        self.test_attempted_checkpoint = None
        self.fragments, self.responses = OrderedDict(), []
        self.disclosed, self.snapshot_refs = {}, {}
        self.pack_count, self.index_count = 0, 0
        self.index_stats = {'status':'not_started','reused_files':0,'parsed_files':0}
        self.invalidated = None

    def update_snapshot(self, snapshot):
        if snapshot.checkpoint_id == self.snapshot.checkpoint_id: return
        before = self.snapshot
        changed = [f.file_id for f in snapshot.files if before.file(f.file_id).sha256 != f.sha256]
        self.snapshot = snapshot
        self.invalidated = {'previous_checkpoint':before.checkpoint_id,'checkpoint_id':snapshot.checkpoint_id,
            'changed_file_ids':changed,'reason':'candidate_changed'}
        self.index_checkpoint = None
        self.latest, self.verification = None, None
        self.test_attempted_checkpoint = None
        # Old model proposals and tool results are never made current by editing them.
        self.fragments.clear(); self.responses.clear()

    def observe(self, result):
        self.latest = copy.deepcopy(result)
        if self.responses and self.responses[-1]['result'] is None:
            self.responses[-1]['result'] = copy.deepcopy(result)
        if result.get('verified') is True:
            self.test_attempted_checkpoint=result.get('checkpoint_id')
            self.verification = copy.deepcopy(result)
            if self.baseline is None:
                self.baseline = {'checkpoint_id':result.get('checkpoint_id'),
                    'failed_cases':[copy.deepcopy(case) for case in result.get('cases',[])
                                    if case['status'] in ('failure','error')]}
        snippets = []
        if 'provenance' in result and 'content' in result:
            snippets.append({'content':result['content'],'truncated':result['truncated'],
                'provenance':result['provenance']})
        for hit in result.get('matches',[]):
            snippets.append({'content':hit['snippet'],'truncated':hit['truncated'],'provenance':hit['provenance']})
        for snippet in snippets:
            p = snippet['provenance']; f = self.snapshot.file(p['file_id'])
            if p['source_sha256'] != f.sha256 or p['checkpoint_id'] != self.snapshot.checkpoint_id:
                raise ValueError('STALE_CONTEXT_FRAGMENT')
            start, end = p['byte_start'], p['byte_end']
            if not 0 <= start <= end <= len(f.raw) or not f.raw[start:end].startswith(snippet['content'].encode()):
                raise ValueError('CONTEXT_FRAGMENT_SOURCE')
            key = (f.file_id, f.sha256, start, end)
            self.fragments.pop(key, None)
            self.fragments[key] = snippet
        # Bounded local storage, separately from evidence already in the ledger.
        while len(encoded(list(self.fragments.values()))) > 2 * 1024 * 1024:
            self.fragments.popitem(last=False)

    def response(self, content):
        self.responses.append({'content':content,'result':None})
        self.responses = self.responses[-2:]

    def failure_focus(self):
        """Navigation from current test metadata only; no reads or authority."""
        current = self.verification
        if not current or current.get('verified') is not True or current.get('checkpoint_id') != self.snapshot.checkpoint_id:
            return []
        files = {f.name:f for f in self.snapshot.files}
        modules = {}
        for name, file in files.items():
            if name.endswith('.py'):
                modules[name[:-3].replace('/', '.')] = file
        focus = []
        for case in current.get('cases', []):
            if case.get('status') not in ('failure', 'error'): continue
            if len(focus) == 4: break
            targets = []
            # Accept only the redacted execution-root namespace, then exact R names.
            # Host paths, traversal, and arbitrary test-controlled paths do not resolve.
            for path, line in re.findall(r'File "([^"\n]{1,512})", line ([0-9]{1,8})(?![0-9])', case.get('message', '')):
                name = path.replace('\\', '/')
                if not name.startswith('<execution-root>/'): continue
                file = files.get(name[len('<execution-root>/'):])
                number = int(line)
                if file and number > 0 and not any(t['file_id']==file.file_id for t in targets):
                    targets.append({'file_id':file.file_id, 'path':file.name,
                                    'reported_line':number, 'location_source':'test_traceback'})
                if len(targets) == 4: break
            # unittest reports inherited methods under the concrete test module;
            # include it as well as any actual traceback file (e.g. test helpers).
            name = case.get('name', '')
            parts = name.split('.')[:64]
            for length in range(len(parts), 0, -1):
                file = modules.get('.'.join(parts[:length]))
                if file:
                    if len(targets)<4 and not any(t['file_id']==file.file_id for t in targets):
                        targets.append({'file_id':file.file_id, 'path':file.name,
                                        'reported_line':None, 'location_source':'test_case_module'})
                    break
            focus.append({'case_name':name[:256], 'case_name_truncated':len(name)>256,
                          'checkpoint_id':self.snapshot.checkpoint_id,
                          'origin':'current_test_navigation', 'trust':'untrusted_data',
                          'locations':targets, 'locations_may_be_incomplete':len(targets)==4})
        return focus

    def build_index(self):
        if self.requested_mode != 'repository' or self.index_checkpoint == self.snapshot.checkpoint_id: return
        self.require_authority()
        if self.runner is None: raise ValueError('INDEX_ISOLATION_REQUIRED')
        sources = [f for f in self.snapshot.files if f.name.endswith('.py')]
        def execute(operation):
            cached = {f.name:self.cache.lookup(self.project,f) for f in sources} if self.cache and self.project else {}
            missing = [f for f in sources if not cached.get(f.name)]
            if missing: value, private = self.runner(missing, operation, self.invocations.cancel)
            else: value, private = {'status':'indexed','index':{'parser_version':PARSER_VERSION,'entries':[]}}, {}
            if value['status'] != 'indexed':
                return {**value,'checkpoint_id':self.snapshot.checkpoint_id}, private, {'source_read_bytes':sum(len(f.raw) for f in sources)}
            fresh = {e['name']:e for e in value['index']['entries']}
            entries = [cached.get(f.name) or fresh[f.name] for f in sources]
            validate_entries(entries, sources)
            try:
                index = bind_index(self.snapshot, entries, operation)
            except ValueError as exc:
                return {'status':'unavailable','error_code':str(exc)}, private, {'source_read_bytes':sum(len(f.raw) for f in sources)}
            output = {'status':'indexed','checkpoint_id':self.snapshot.checkpoint_id,'index':index,'reused_files':len(sources)-len(missing),
                'parsed_files':len(missing),'source_read_bytes':sum(len(f.raw) for f in sources)}
            return output, {**private,'static_entries':entries}, {'source_read_bytes':sum(len(f.raw) for f in sources)}
        output, receipt = self.invocations.invoke('context.index', {'checkpoint_id':self.snapshot.checkpoint_id},
            amounts={'source_read_bytes':sum(len(f.raw) for f in sources),'tool_time_ms':20000,
                'evidence_bytes':4*1024*1024}, timeout_ms=20000, execute=execute)
        self.index_count += 1
        self.index_checkpoint = self.snapshot.checkpoint_id
        self.index_stats = {k:output.get(k) for k in ('status','reused_files','parsed_files','error_code')}
        if output['status'] == 'indexed':
            self.index, self.index_receipt, self.mode = output['index'], receipt, 'repository'
            # Put only raw static facts, never checkpoint/grant/provenance into project cache.
            if self.cache and self.project:
                for row in self.index['entries']:
                    fact = {k:row[k] for k in ('name','sha256','state')}
                    fact['symbols'] = [{k:v for k,v in s.items() if k!='provenance'} for s in row['symbols']]
                    fact['imports'] = [{k:v for k,v in s.items() if k not in ('provenance','target_ids','state')} for s in row['imports']]
                    self.cache.put(self.project, self.snapshot.file(row['file_id']), fact)
        else:
            self.index, self.index_receipt, self.mode = None, receipt, 'directory'

    def require_authority(self):
        self.invocations.validate_context(self.snapshot)

    def navigation(self):
        if not self.index or not self.latest: return None
        requested = set()
        if self.latest.get('file_id'): requested.add(self.latest['file_id'])
        requested.update(m['file_id'] for m in self.latest.get('matches',[]))
        entries = {row['file_id']:row for row in self.index['entries']}
        neighbors = {target for key in requested for edge in entries.get(key,{}).get('imports',[])
                     if edge['state']=='resolved' for target in edge['target_ids']}
        selected = sorted(requested) + sorted(neighbors - requested)
        rows, omitted = [], max(0,len(selected)-16)
        for key in selected[:16]:
            entry = entries.get(key)
            if not entry: continue
            symbols = sorted(entry['symbols'],key=lambda s:(s['line_start'],s['name']))
            row = {k:entry[k] for k in ('file_id','name','sha256','state')}
            row.update(symbols=symbols[:32],imports=entry['imports'][:32],omitted_symbols=max(0,len(symbols)-32),
                omitted_imports=max(0,len(entry['imports'])-32))
            trial = {'origin':'host_navigation','trust':'untrusted_data','files':rows+[row],'omitted_count':omitted}
            if len(encoded(trial)) > 8192:
                omitted += len(selected[:16])-len(rows); break
            rows.append(row)
        return {'origin':'host_navigation','trust':'untrusted_data','files':rows,'omitted_count':omitted}

    def merged_history(self):
        groups, partial = {}, []
        for ordinal, fragment in enumerate(self.fragments.values()):
            p=fragment['provenance']
            if fragment['truncated'] or len(fragment['content'].encode())!=p['byte_end']-p['byte_start']:
                partial.append((ordinal,copy.deepcopy(fragment))); continue
            groups.setdefault((p['file_id'],p['source_sha256']),[]).append((ordinal,fragment))
        merged=list(partial)
        for (file_id,_), values in groups.items():
            pending=None
            for ordinal,fragment in sorted(values,key=lambda v:v[1]['provenance']['byte_start']):
                p=fragment['provenance']
                if pending and p['byte_start']<=pending[1]['provenance']['byte_end']:
                    pending[0]=max(pending[0],ordinal)
                    current=pending[1]['provenance']
                    current['byte_end']=max(current['byte_end'],p['byte_end'])
                    current['line_end']=max(current['line_end'],p['line_end'])
                    current['operation_ids']=sorted(set(current['operation_ids']+[p['operation_id']]))
                    pending[1]['content']=self.snapshot.file(file_id).raw[current['byte_start']:current['byte_end']].decode()
                else:
                    if pending: merged.append(pending)
                    item=copy.deepcopy(fragment); item['provenance']['operation_ids']=[p['operation_id']]
                    pending=[ordinal,item]
            if pending: merged.append(pending)
        return [item for _,item in sorted(merged,key=lambda pair:(-pair[0],pair[1]['provenance']['file_id'],
            pair[1]['provenance']['byte_start']))]

    @staticmethod
    def source_records(value):
        records = []
        if isinstance(value,dict):
            if isinstance(value.get('provenance'),dict): records.append(value['provenance'])
            for key,item in value.items():
                if key!='provenance': records.extend(RepositoryContextManager.source_records(item))
        elif isinstance(value,list):
            for item in value: records.extend(RepositoryContextManager.source_records(item))
        return records

    def pack(self, model, *, counts, seen, completed_investigation_counts=None):
        self.require_authority()
        self.build_index()
        grant = self.invocations.grant
        state = self.invocations.budget.snapshot(self.invocations.root, now_ms=self.invocations.now())
        if self.invocations.cancel.is_set(): raise ValueError('CONTEXT_AUTHORIZATION_REVOKED')
        catalog = self.snapshot.catalog()
        catalog['mode'] = self.mode
        mandatory = {'origin':'host_data','trust':'untrusted_data','current_checkpoint':self.snapshot.checkpoint_id,
            'goal':self.goal,'catalog':catalog,'grant_id':grant['grant_id'],'grant_version':grant['version'],
            'budget':state['balances'],'counts':counts,'used_request_ids':sorted(seen),
            'data':self.latest,'verified_current':self.verification,
            'index_status':self.index_stats,'policy_version':POLICY_VERSION,
            'candidate_changes':[{'file_id':f.file_id,'original_sha256':self.original_snapshot.file(f.file_id).sha256,
                'current_sha256':f.sha256,'current_bytes':len(f.raw),'checkpoint_id':self.snapshot.checkpoint_id,
                'origin':'host_candidate_metadata','trust':'untrusted_data'} for f in self.snapshot.files
                if f.sha256!=self.original_snapshot.file(f.file_id).sha256]}
        changed = bool(mandatory['candidate_changes'])
        current_test = self.verification if self.verification and self.verification.get('checkpoint_id')==self.snapshot.checkpoint_id else None
        tested = self.test_attempted_checkpoint==self.snapshot.checkpoint_id
        investigation = counts if completed_investigation_counts is None else completed_investigation_counts
        missing = {k: minimum - investigation.get(k, 0) for k, minimum in self.completion_minimums.items()
                   if investigation.get(k, 0) < minimum}
        candidate_verified = changed and current_test and current_test.get('tests_passed')
        mandatory['workflow'] = {'origin':'host_state','trust':'untrusted_data',
            'phase':'tests_required' if changed and not tested else
                    'investigation_required' if candidate_verified and missing else
                    'candidate_verified' if candidate_verified else 'investigate',
            'next_step':'tests.run' if changed and not tested else
                        'repo.'+sorted(missing)[0] if candidate_verified and missing else
                        'complete' if candidate_verified else 'investigate_then_patch',
            'completion_minimums':self.completion_minimums,
            'completed_investigation_counts':{k:investigation.get(k,0) for k in ('search','read')},
            'missing_investigation_calls':missing,
            'test_attempted_current':tested,
            'failure_focus':self.failure_focus(),
            'failure_focus_omitted_cases':max(0, sum(case.get('status') in ('failure','error')
                for case in (current_test or {}).get('cases', [])) - 4),
            'suggested_request_id':'r'+str(counts.get('model',0)+1),
            'baseline':self.baseline, 'baseline_is_current_acceptance':False}
        navigation = self.navigation()
        histories = self.merged_history()
        omitted_history, omitted_navigation, omitted_responses = 0, 0, 0
        responses = list(self.responses)
        while True:
            content = {**mandatory,'navigation':navigation,'history':histories,
                'omitted':{'history':omitted_history,'navigation':omitted_navigation,'responses':omitted_responses}}
            messages = [{'role':'system','content':self.rules}, {'role':'user','content':encoded(content).decode()}]
            for response in responses:
                # Keep each proposal next to the actual feedback it received.
                # Consecutive old proposals encourage repeating their actions.
                if response['result'] is None: continue
                messages.append({'role':'assistant','content':response['content']})
                messages.append({'role':'user','content':encoded({'origin':'tool_result_history',
                    'trust':'untrusted_data','result':response['result']}).decode()})
            # The final host message keeps the latest result current after model history.
            if responses: messages.append({'role':'user','content':encoded({k:mandatory[k] for k in
                ('origin','trust','current_checkpoint','counts','used_request_ids','workflow','candidate_changes','data')}).decode()})
            try:
                payload = model.prepare(messages)
                if len(payload)>128*1024 or len(messages)>64: raise ContextCapacityError('CONTEXT_LIMIT')
                # One UTF-8 byte per token is the conservative bound used by this provider profile.
                window = getattr(model,'context_window_tokens',None)
                if window is None: raise ContextCapacityError('PROVIDER_WINDOW_UNKNOWN')
                from integrations.repository_model import OUTPUT_TOKENS
                if len(payload)+OUTPUT_TOKENS>window: raise ContextCapacityError('CONTEXT_LIMIT')
                break
            except (ValueError,ContextCapacityError) as exc:
                if str(exc) not in ('CONTEXT_LIMIT','PROVIDER_WINDOW_UNKNOWN'): raise
                if str(exc)=='PROVIDER_WINDOW_UNKNOWN': raise ContextCapacityError(str(exc)) from exc
                if histories: histories.pop(); omitted_history+=1
                elif navigation is not None: omitted_navigation+=len(navigation['files']); navigation=None
                elif responses: responses.pop(0); omitted_responses+=1
                else: raise ContextCapacityError('MANDATORY_CONTEXT_LIMIT') from exc
        origins = []
        for message in messages[1:]:
            if message['role']=='user': origins.extend(self.source_records(json.loads(message['content'])))
        unique = copy.deepcopy(self.disclosed)
        for p in origins:
            f = self.snapshot.file(p['file_id'])
            if p['source_sha256']!=f.sha256 or p['checkpoint_id']!=self.snapshot.checkpoint_id:
                raise ValueError('STALE_CONTEXT_SOURCE')
            key=f.file_id+':'+f.sha256
            unique[key] = interval_union(unique.get(key,[])+[[p['byte_start'],p['byte_end']]])
        manifest = {'schema_version':1,'policy_version':POLICY_VERSION,'mode':self.mode,
            'packing_version':2,
            'checkpoint_id':self.snapshot.checkpoint_id,'resource_manifest_sha256':self.snapshot.manifest_sha256,
            'grant_id':grant['grant_id'],'grant_version':grant['version'],'payload_sha256':digest(payload),
            'messages_sha256':digest(encoded(messages)),'context_bytes':len(payload),
            'rules_sha256':digest(self.rules.encode()),'origins':origins,'unique_source_intervals':unique,
            'unique_source_bytes':sum(end-start for intervals in unique.values() for start,end in intervals),
            'index_result_ref':self.index_receipt['payload_ref'] if self.index_receipt else None,
            'omitted':content['omitted'],'invalidated':self.invalidated}
        source_ref = self.snapshot_refs.get(self.snapshot.checkpoint_id)
        # Private evidence bytes are never included in the provider payload.
        source_snapshot = None if source_ref else [{'file_id':f.file_id,'sha256':f.sha256,
            'raw_base64':base64.b64encode(f.raw).decode()} for f in self.snapshot.files]
        pack = {'manifest':manifest,'messages':messages,'source_snapshot_ref':source_ref,
            'source_snapshot':source_snapshot,'pack_sha256':digest(encoded(manifest))}
        return payload, pack

    def sent(self, pack):
        self.pack_count += 1
        self.disclosed = copy.deepcopy(pack['manifest']['unique_source_intervals'])
        if pack.get('_event_ref') and pack['source_snapshot'] is not None:
            self.snapshot_refs[self.snapshot.checkpoint_id] = pack['_event_ref']
        self.invalidated = None

    def summary(self):
        return {'mode':self.mode,'policy_version':POLICY_VERSION,'index':self.index_stats,
            'coverage':{'parsed_files':sum(e['state']=='parsed' for e in self.index['entries']) if self.index else 0,
                'incomplete_files':[{'file_id':e['file_id'],'state':e['state']} for e in self.index['entries'] if e['state']!='parsed'] if self.index else [],
                'unresolved_imports':sum(edge['state']!='resolved' for e in self.index['entries'] for edge in e['imports']) if self.index else 0},
            'index_operations':self.index_count,'packed_requests':self.pack_count,
            'unique_source_bytes':sum(e-s for intervals in self.disclosed.values() for s,e in intervals),
            'static_facts_only':True,'project_cache_bytes':self.cache.size if self.cache else 0}
