"""Versioned host descriptors. Model/tool text never registers capabilities."""
from domain.repository_snapshot import digest, encoded

POLICY_VERSION='repository-capabilities-v2'
CAPABILITIES={'repo.read':(), 'repo.search':(), 'repo.patch':('workspace_write',),
    'tests.run':('process_spawn',), 'model.request':('provider_network',), 'context.index':('process_spawn',)}
MINIMUM_RISK={'repo.read':'low','repo.search':'low','repo.patch':'low','tests.run':'medium',
    'model.request':'medium','context.index':'medium','host.publish':'high','host.restore':'high'}
INPUT_FIELDS={'repo.read':['checkpoint_id','file_id','start_line','line_count'],
    'repo.search':['checkpoint_id','literal_query','file_ids','max_results'],
    'repo.patch':['checkpoint_id','edits'],'tests.run':['checkpoint_id'],'model.request':['payload'],
    'context.index':['checkpoint_id'],'host.publish':['review_sha256','confirmed','user_action_id'],
    'host.restore':['publication_id','restore_sha256','confirmed','user_action_id']}
OUTPUT_FIELDS=['schema_version','call_id','status','origin','trust','checkpoint_id','payload_ref',
    'payload_sha256','truncated','observed_usage','error_code']


def descriptor(kind):
    if kind not in MINIMUM_RISK: raise ValueError('UNREGISTERED_CAPABILITY')
    return {'tool_id':kind,'tool_version':'2' if kind=='repo.patch' else '1','policy_version':POLICY_VERSION,
        'execution_host':'pinned-lpac' if kind in ('tests.run','context.index') else 'host-broker',
        'required_capabilities':list(CAPABILITIES.get(kind,('external_write',))),
        'side_effects':'original-files' if kind.startswith('host.') else 'work-snapshot' if kind=='repo.patch' else 'bounded-call' if kind in ('model.request','tests.run') else 'none',
        'minimum_risk':MINIMUM_RISK[kind], 'input_schema_version':2 if kind=='repo.patch' else 1,'output_schema_version':1,
        'input_schema_sha256':digest(encoded({'version':2 if kind=='repo.patch' else 1,'required':INPUT_FIELDS[kind],'extra_input_fields':False,
            **({'edit_forms':['content','replacements'],'replacement_fields':['old_text','new_text'],
                'replacement_limit':16,'matching':'exact_unique_nonoverlap_current_bytes'} if kind=='repo.patch' else {}),
            'validation':'domain.repository_proposal.parse_proposal' if kind in CAPABILITIES else 'trusted-ui-strict-schema'})),
        'output_schema_sha256':digest(encoded({'version':1,'required':OUTPUT_FIELDS,'data':'kind-specific','trust':'untrusted_data'})),
        'error_codes':['CAPABILITY_FACTS_NOT_VERIFIED','UNREGISTERED_CAPABILITY'],
        'budget_dimensions':['evidence_bytes','tool_time_ms','source_read_bytes']+
            (['model_requests','rounds','context_bytes','model_output_bytes','cost_microunits'] if kind=='model.request' else
             ['tool_calls','test_time_ms','tool_output_bytes'] if kind=='tests.run' else ['tool_calls','tool_output_bytes'] if kind.startswith('repo.') else [])}


def decision(kind, observed=None):
    rule=descriptor(kind)
    result={'risk_level':rule['minimum_risk'],'risk_policy_version':POLICY_VERSION,
        'descriptor_sha256':digest(encoded(rule)),'environment_verification':'legacy_primitive_only' if observed is None else 'host_facts_bound'}
    if observed is not None:
        if not isinstance(observed,dict) or set(observed) != {'capabilities','broker','fixed_snapshot','backend','pins_verified','mandatory_canary','independent_approval','verified_handles'}:
            raise ValueError('CAPABILITY_FACTS_NOT_VERIFIED')
        if sorted(observed['capabilities'])!=sorted(rule['required_capabilities']):
            raise ValueError('CAPABILITY_FACTS_NOT_VERIFIED')
        if kind.startswith('repo.'):
            valid=observed['broker']=='repository-snapshot-v1' and observed['fixed_snapshot'] is True
        elif kind in ('tests.run','context.index'):
            valid=(observed['backend']=='windows-lpac-python-v1' and observed['pins_verified'] is True
                and observed['mandatory_canary'] is True and observed['fixed_snapshot'] is True)
        elif kind=='model.request':
            valid=observed['broker']=='pinned-provider-worker-v1' and observed['independent_approval'] is True
        else:
            valid=observed['broker']=='ntfs-same-handle-v1' and observed['verified_handles'] is True and observed['independent_approval'] is True
        if not valid: raise ValueError('CAPABILITY_FACTS_NOT_VERIFIED')
    return result


def runtime_facts(kind, backend_facts, *, approved=True):
    return {'capabilities':list(CAPABILITIES[kind]),
        'broker':'pinned-provider-worker-v1' if kind=='model.request' else 'repository-snapshot-v1',
        'fixed_snapshot':True, 'backend':backend_facts['backend'],
        'pins_verified':bool(backend_facts.get('helper_sha256') and backend_facts.get('runtime_sha256')),
        'mandatory_canary':backend_facts.get('preflight')=='mandatory_in_each_native_job_before_project_execution',
        'independent_approval':approved,'verified_handles':False}
