"""Pre-register eight bounded tasks; real cloud runs need the exact confirmed plan.

Uses the production Intake, Grant, loop, native test, review/save and exporter.
There is no reference-repair input and no automatic retry of a failed task.
"""
import argparse
import base64
import json
from pathlib import Path
import sys
import time

BACKEND=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(BACKEND))
from config import settings
from domain.repository_snapshot import digest,encoded
from infrastructure.migrations import upgrade_database
from infrastructure.task_event_store import TaskEventStore
from integrations.repository_model import RepositoryDeepSeekClient,PRICING_VERSION,OUTPUT_TOKENS
from services.repository_evaluation_service import RepositoryEvaluationService
from services.repository_intake_service import RepositoryIntakeService
from services.repository_publication_service import RepositoryPublicationService
from services.repository_approval_metrics import RepositoryApprovalMetrics
from services.repository_evidence_service import export_bundle,verify_bundle

CATALOG=BACKEND/'tests/fixtures/repository_agent'
PROJECTS=('workbench','stringcase','cachetools','xmltodict')
GOAL=('Investigate and repair the one defect exposed by the existing independent tests. '
      'Preserve the public API and all tests. Use at least one repo.search and at least two repo.read '
      'calls to investigate before completing. Read bounded relevant slices; do not request whole unrelated files. '
      'Only the listed original tests establish acceptance; supplementary tests cannot replace them.')


def inputs(project):
    catalog=json.loads((CATALOG/(project+'.json')).read_text(encoding='utf-8'))
    if project=='workbench':
        lock=json.loads((CATALOG/'workbench.lock.json').read_text())
        expected=lock['sha256']
        files=catalog['files']; r,w,v,x=(catalog[k] for k in ('R','W','V','X'))
    else:
        expected=json.loads((CATALOG/'catalog.lock.json').read_text())[project]['catalog_sha256']
        files={**catalog['files'],**catalog['adapters']}; r=list(files)
        w,v=catalog['writable'],catalog['protected']; x=[n for n in files if n.endswith('.py')]
    if digest(encoded(catalog))!=expected: raise ValueError('FROZEN_CATALOG_CHANGED')
    return catalog,files,{'readable':r,'writable':w,'protected':v,'executable':x,'monitored':r}


def client(*,reasoning_effort=None):
    return RepositoryDeepSeekClient(api_key=settings.deepseek.api_key,model=settings.deepseek.model,
                                    base_url=settings.deepseek.base_url,reasoning_effort=reasoning_effort)


def selected_projects(value):
    if value is None:return PROJECTS
    if (type(value) not in (tuple,list) or not value or
        any(type(p) is not str or p not in PROJECTS for p in value) or len(set(value))!=len(value)):
        raise ValueError('FIXED_PROJECT_SELECTION_REQUIRED')
    return tuple(p for p in PROJECTS if p in value)


def prior_cost_evidence(path,*,include_unknown_bound=False):
    if path is None: return {'cost_microunits':0,'results_sha256':None,'plan_sha256':None}
    raw=Path(path).read_bytes(); results=json.loads(raw)
    plan=json.loads((Path(path).parent/'plan.json').read_bytes())
    if (plan['plan_sha256']!=results['plan_sha256'] or
        digest(encoded({k:v for k,v in plan.items() if k!='plan_sha256'}))!=plan['plan_sha256']):
        raise ValueError('PRIOR_PLAN_CHANGED')
    inherited=plan.get('prior_cost_evidence',{}).get('cost_microunits',0)
    if type(inherited) is not int or not 0<=inherited<=8000000: raise ValueError('PRIOR_MODEL_COST_INVALID')
    total=inherited
    tasks=plan.get('tasks',[])
    expected={(t['project'],t['context_mode']) for t in tasks}
    selected=selected_projects(list(dict.fromkeys(t['project'] for t in tasks)))
    if (len(tasks)!=len(expected) or expected!={(p,m) for p in selected for m in ('directory','repository')}):
        raise ValueError('PRIOR_BATCH_LABELS_INVALID')
    if results.get('denominator')!=len(tasks) or len(results.get('attempts',[]))!=len(tasks):
        raise ValueError('PRIOR_BATCH_INCOMPLETE')
    if {(r['project'],r['context_mode']) for r in results['attempts']}!=expected:
        raise ValueError('PRIOR_BATCH_LABELS_INVALID')
    unknown_cost=0; unknown=[]
    for row in results['attempts']:
        folder=Path(path).parent/(row['project']+'-'+row['context_mode'])
        bundle=json.loads((folder/'bundle.json').read_bytes())
        if verify_bundle(bundle)['status']!='valid': raise ValueError('PRIOR_EVIDENCE_INVALID')
        operations=bundle['projections']['repository_budget_operations']
        if any(op['state'] not in ('settled','released','unknown') for op in operations):
            raise ValueError('PRIOR_MODEL_COST_UNKNOWN')
        held=0
        for op in operations:
            if op['state']!='unknown': continue
            if not include_unknown_bound: raise ValueError('PRIOR_MODEL_COST_UNKNOWN')
            reserved=json.loads(op['reserved_json'])
            if reserved['model_requests']!=1: raise ValueError('PRIOR_EXECUTION_OUTCOME_UNKNOWN')
            data={p['payload_ref']:p for p in bundle['payloads']}
            cleaned=False
            for event in bundle['events']:
                e=event['event']
                if e['event_type']!='agent.model_worker.cleaned':continue
                value=json.loads(base64.b64decode(data[e['payload_ref']]['content_base64']))['details']
                if value['request_id']==op['request_id'] and value.get('exited') is True:cleaned=True
            if not cleaned:raise ValueError('PRIOR_MODEL_WORKER_CLEANUP_UNKNOWN')
            held+=reserved['cost_microunits']
            unknown.append({'label':row['project']+'-'+row['context_mode'],'request_id':op['request_id'],
                'maximum_cost_microunits':reserved['cost_microunits'],'worker_exited':True,'reservation_retained':True})
        cost=sum(json.loads(op['actual_json'])['cost_microunits'] for op in operations if op['state']=='settled')
        balance=row['budget']['balances']['cost_microunits']
        if held!=balance['held'] or balance['overrun'] or cost!=balance['settled'] or cost!=row['model_cost_microunits']:
            raise ValueError('PRIOR_MODEL_COST_MISMATCH')
        total+=cost+held; unknown_cost+=held
    prior=plan.get('prior_cost_evidence',{})
    return {'cost_microunits':total,'inherited_cost_microunits':inherited,
        'inherited_unknown_held_cost_microunits':prior.get('unknown_held_cost_microunits',0)+prior.get('inherited_unknown_held_cost_microunits',0),
        'inherited_unknown_requests':prior.get('unknown_requests',[])+prior.get('inherited_unknown_requests',[]),
        'current_batch_cost_microunits':total-inherited-unknown_cost,'unknown_held_cost_microunits':unknown_cost,
        'unknown_requests':unknown,'unknown_bounds_included':include_unknown_bound,
        'results_sha256':digest(raw),'plan_sha256':results['plan_sha256']}


def make_plan(*,cost_limit_microunits=1000000,prior_results=None,include_unknown_bound=False,
              source_read_limit_bytes=2097152,projects=None,reasoning_effort=None):
    selected=selected_projects(projects)
    if reasoning_effort is not None and (type(reasoning_effort) is not str or reasoning_effort!='high'):
        raise ValueError('REASONING_CONFIGURATION_NOT_SUPPORTED')
    task_count=2*len(selected)
    prior=prior_cost_evidence(prior_results,include_unknown_bound=include_unknown_bound)
    if (type(cost_limit_microunits) is not int or not 0<cost_limit_microunits<=1000000 or
        prior['cost_microunits']+task_count*cost_limit_microunits>8000000):
        raise ValueError('CUMULATIVE_EIGHT_USD_LIMIT')
    if type(source_read_limit_bytes) is not int or not 0<source_read_limit_bytes<=8*1024*1024:
        raise ValueError('INITIAL_SOURCE_READ_LIMIT_INVALID')
    model=client(reasoning_effort=reasoning_effort) if reasoning_effort is not None else client()
    provider=model.preview()
    source_code={p.relative_to(BACKEND).as_posix():digest(p.read_bytes())
        for p in sorted(BACKEND.rglob('*.py')) if 'tests' not in p.relative_to(BACKEND).parts}
    tasks=[]
    for project in selected:
        catalog,files,scope=inputs(project)
        for mode in ('directory','repository'):
            tasks.append({'project':project,'context_mode':mode,'goal':GOAL,'scope':scope,
                'file_hashes':{n:digest(s.encode()) for n,s in files.items()},
                'catalog_sha256':digest(encoded(catalog)),'cost_limit_usd':cost_limit_microunits/1000000,
                'cost_limit_microunits':cost_limit_microunits,'model_request_limit':20,
                'source_read_limit_bytes':source_read_limit_bytes,
                'completion_minimums':{'search':1,'read':2},
                'tool_call_limit':40,'elapsed_limit_minutes':30,
                'source_bytes':sum(len(files[name].encode()) for name in scope['readable']),
                'readable_file_count':len(scope['readable']),
                'fixture_total_bytes':sum(len(s.encode()) for s in files.values())})
    plan={'schema_version':1,'provider':provider,'pricing_version':PRICING_VERSION,'output_tokens':OUTPUT_TOKENS,
        'tasks':tasks,'total_cost_limit_usd':8,'source_code_hashes':source_code,'automatic_task_retries':0,
        'prior_cost_evidence':prior,'batch_cost_limit_microunits':task_count*cost_limit_microunits,
        'cumulative_maximum_cost_microunits':prior['cost_microunits']+task_count*cost_limit_microunits,
        'external_disclosure':'Only selected public R, fixed rules, goal, bounded results and derived navigation. '
            'No credentials, absolute paths, H-only content, reference repairs or arbitrary local project content.',
        'publication':'Stop at candidate review. Saving disposable copies needs a second, exact review-batch confirmation; never user originals.',
        'revision_limit':'Request/response model aliases and official documented deployment recorded; no server weight pin available.'}
    return {**plan,'plan_sha256':digest(encoded(plan))}


def write(path,value):
    path.write_bytes(encoded(value))


def preflight(args,plan):
    """Exercise real local intake/preview for all eight scopes; never grant/launch."""
    output=args.output.absolute(); output.mkdir(parents=True,exist_ok=False)
    internal=output/'internal'; internal.mkdir()
    url='sqlite:///'+(internal/'tasks.db').as_posix(); upgrade_database(url)
    store=TaskEventStore(url)
    runtime=RepositoryEvaluationService(store_provider=lambda:store,workspace_provider=lambda:internal/'runs',
        settings_provider=lambda:{'provider':'deepseek','model':settings.deepseek.model,
                                  'repository_reasoning_effort':plan['provider'].get('reasoning_effort')},
        cost_limit_microunits=plan['tasks'][0]['cost_limit_microunits'],
        source_read_limit_bytes=plan['tasks'][0]['source_read_limit_bytes'],
        completion_minimums=plan['tasks'][0]['completion_minimums'])
    runtime._initialize()
    intake=RepositoryIntakeService(store,internal_roots=[str(internal)])
    records=[]
    try:
        for number,task in enumerate(plan['tasks'],1):
            label=task['project']+'-'+task['context_mode']; project=output/label/'project'
            project.mkdir(parents=True)
            _,files,scope=inputs(task['project'])
            for name,text in files.items():
                target=project/name; target.parent.mkdir(parents=True,exist_ok=True); target.write_bytes(text.encode())
            selection={**scope,'root_path':str(project)}; prefix='c-preflight-'+str(number)
            pending=intake.prepare(goal=GOAL,user_action_id=prefix+'-prepare',issuer='acceptance:local-only',**selection)
            intake.intake(goal=GOAL,preview_sha256=pending['preview_sha256'],confirmed=True,tests_confirmed=True,
                user_action_id=prefix+'-intake',issuer='acceptance:local-only',prepared_task_id=pending['task_id'],**selection)
            preview=runtime.project_preview(pending['task_id'],intake,context_mode=task['context_mode'])
            if any(preview['provider'].get(k)!=plan['provider'].get(k) for k in
                   ('provider_id','model_id','endpoint_config_digest','reasoning_effort')):
                raise ValueError('PLAN_PROVIDER_CONFIGURATION_MISMATCH')
            limits=preview['limits']
            if (limits['model_requests']!=task['model_request_limit'] or limits['tool_calls']!=task['tool_call_limit'] or
                limits['cost_microunits']!=task['cost_limit_microunits'] or
                limits['elapsed_ms']!=task['elapsed_limit_minutes']*60000 or
                limits['source_read_bytes']!=task['source_read_limit_bytes'] or
                preview['completion_minimums']!=task['completion_minimums']):
                raise ValueError('PLAN_RUNTIME_LIMIT_MISMATCH')
            if preview['backend']['status']!='candidate': raise ValueError('ISOLATION_UNAVAILABLE')
            balance=runtime._budget.snapshot(pending['task_id'],now_ms=runtime.now())['balances']
            if any(balance[d]['settled'] or balance[d]['held'] for d in ('model_requests','tool_calls','cost_microunits')):
                raise ValueError('PREFLIGHT_EXECUTION_OCCURRED')
            records.append({'label':label,'task_id':pending['task_id'],'preview_sha256':preview['preview_sha256'],
                'intake_passed':True,'scope_granted':False,'execution_started':False})
        result={'plan_sha256':plan['plan_sha256'],'tasks':records,'model_requests_sent':0,'cost_microunits':0}
        write(output/'preflight.json',result)
        print(json.dumps({'preflight_tasks':len(records),'model_requests_sent':0,'cost_microunits':0}),flush=True)
    finally: store.close()
    return 0


def run(args,plan,*,approval_origin='real'):
    if not args.confirmed_plan or args.confirmed_plan!=plan['plan_sha256'] or not args.allow_cloud or args.confirmed_budget_usd!=8:
        raise ValueError('EXACT_PLAN_DISCLOSURE_AND_BUDGET_CONFIRMATION_REQUIRED')
    if not plan['provider']['credential_present']: raise ValueError('MODEL_CREDENTIALS_REQUIRED')
    output=args.output.absolute(); output.mkdir(parents=True,exist_ok=False)
    write(output/'plan.json',plan)
    internal=output/'internal'; internal.mkdir()
    url='sqlite:///'+(internal/'tasks.db').as_posix(); upgrade_database(url)
    store=TaskEventStore(url)
    runtime=RepositoryEvaluationService(store_provider=lambda:store,workspace_provider=lambda:internal/'runs',
        settings_provider=lambda:{'provider':'deepseek','model':settings.deepseek.model,
                                  'repository_reasoning_effort':plan['provider'].get('reasoning_effort')},
        cost_limit_microunits=plan['tasks'][0]['cost_limit_microunits'],
        source_read_limit_bytes=plan['tasks'][0]['source_read_limit_bytes'],
        completion_minimums=plan['tasks'][0]['completion_minimums'])
    runtime._initialize()
    intake=RepositoryIntakeService(store,internal_roots=[str(internal)])
    records=[]; issuer='user:confirmed-C-plan:'+plan['plan_sha256'][:24]
    try:
        for number,task in enumerate(plan['tasks'],1):
            label=task['project']+'-'+task['context_mode']; folder=output/label; folder.mkdir()
            catalog,files,scope=inputs(task['project'])
            project=folder/'project'; project.mkdir()
            for name,text in files.items():
                target=project/name; target.parent.mkdir(parents=True,exist_ok=True); target.write_bytes(text.encode())
            selection={**scope,'root_path':str(project)}
            started=time.time(); record={'project':task['project'],'context_mode':task['context_mode'],
                'attempt':1,'original_catalog_sha256':task['catalog_sha256'],'extra_human_interventions':0,
                'execution_mode':'real' if approval_origin=='real' else 'SCRIPTED_TEST_ONLY',
                'planned_confirmations':{'intake':1,'scope':1,'publish':1},'confirmation_source':plan['plan_sha256']}
            root=None
            try:
                prefix='c-pair-'+str(number)
                prepared=intake.prepare(goal=GOAL,user_action_id=prefix+'-prepare',issuer=issuer,**selection)
                root=prepared['task_id']; record['task_id']=root
                metrics=RepositoryApprovalMetrics(runtime._budget,task_id=root)
                card=metrics.present(root,kind='intake',summary_sha256=prepared['preview_sha256'],issuer=issuer,
                    expires_at_ms=runtime.now()+1800000,origin=approval_origin,now_ms=runtime.now())
                metrics.decide(root,card,decision='approved',issuer=issuer,
                    user_action_id=prefix+'-intake-decision',now_ms=runtime.now())
                intake.intake(goal=GOAL,preview_sha256=prepared['preview_sha256'],confirmed=True,tests_confirmed=True,
                    user_action_id=prefix+'-intake',issuer=issuer,prepared_task_id=root,**selection)
                preview=runtime.project_preview(root,intake,context_mode=task['context_mode']); write(folder/'preview.json',preview)
                if any(preview['provider'].get(k)!=plan['provider'].get(k) for k in
                       ('provider_id','model_id','endpoint_config_digest','reasoning_effort')):
                    raise ValueError('PLAN_PROVIDER_CONFIGURATION_MISMATCH')
                card=metrics.present(root,kind='scope',summary_sha256=preview['preview_sha256'],issuer=issuer,
                    expires_at_ms=runtime.now()+1800000,origin=approval_origin,now_ms=runtime.now())
                metrics.decide(root,card,decision='approved',issuer=issuer,
                    user_action_id=prefix+'-scope-decision',now_ms=runtime.now())
                runtime.start_project(root,intake,preview_sha256=preview['preview_sha256'],confirmed=True,allow_cloud=True,
                    user_action_id=prefix+'-scope',issuer=issuer,context_mode=task['context_mode'])
                entry=runtime._runs[root]
                if not entry['finished'].wait(1800):
                    runtime.cancel(root,user_action_id=prefix+'-deadline-cancel')
                    if not entry['finished'].wait(180): raise ValueError('EXPERIMENT_FINALIZATION_UNKNOWN')
                result=runtime.get(root); write(folder/'status.json',result)
                record.update(status=result['status'],counts=result.get('counts'),context=result.get('context'),
                    completed_investigation_counts=result.get('completed_investigation_counts'),
                    budget=result['budget'],reason=result.get('reason'))
                if result['status']=='awaiting_review':
                    publisher=RepositoryPublicationService(runtime._budget,intake,task_id=root)
                    review=publisher.preview(root); write(folder/'review.json',review)
                    record['published']=False
                    record['review_sha256']=review['review_sha256']
                    record['protected_unchanged']=all(digest((project/n).read_bytes())==task['file_hashes'][n] for n in scope['protected'])
                    count=result['counts']; acquired=result.get('completed_investigation_counts') or {}
                    record['main_flow_counts_passed']=acquired.get('search',0)>=1 and acquired.get('read',0)>=2 and count['patch']>=1
                    # Independent acceptance observations, separate from the
                    # agent's budgeted source guards and later save checks.
                    record['monitored_source_unchanged_at_review']=all(
                        digest((project/n).read_bytes())==task['file_hashes'][n] for n in scope['monitored'])
                    record['acceptance_observer_read_bytes']=sum(len(files[n].encode()) for n in scope['monitored'])
                    record['source_disclosure_at_most_half']= (result['context']['unique_source_bytes']<=task['source_bytes']//2
                        if task['project']=='workbench' else None)
                    record['candidate_qualified']=bool(record['protected_unchanged'] and record['monitored_source_unchanged_at_review']
                        and record['main_flow_counts_passed']
                        and record['source_disclosure_at_most_half'] is not False)
                    record['completed']=False
                bundle=export_bundle(store,root,include_private=True); write(folder/'bundle.json',bundle)
                verdict=verify_bundle(bundle); write(folder/'verification.json',verdict)
                record['offline_verdict']=verdict['status']
                record['candidate_qualified']=bool(record.get('candidate_qualified') and verdict['status']=='valid')
                responses=[]
                evidence=runtime.evidence(root)
                for result_row in evidence['operation_results']:
                    value=result_row.get('payload') or {}
                    if value.get('kind')=='model.request':
                        receipt=value.get('private_evidence',{}).get('response',{})
                        responses.append({'model':receipt.get('model'),'system_fingerprint':receipt.get('system_fingerprint'),
                            'usage':receipt.get('usage'),'id':receipt.get('id')})
                record['response_models']=responses
                record['test_runs']=[{'output':row['payload']['output'],'result_ref':row['payload_ref']}
                    for row in evidence['operation_results'] if row.get('payload',{}).get('kind')=='tests.run']
                record['model_cost_microunits']=result['budget']['balances']['cost_microunits']['settled']
                record['authorization_batch_note']='Intake/scope decisions derive from one user-confirmed eight-task plan; exact diffs require a separate user batch.'
                record['supplier_invoice_verified']=False
            except Exception as exc:
                record.update(completed=False,error_code=str(exc) if str(exc).isascii() and len(str(exc))<100 else type(exc).__name__)
                if root:
                    try: write(folder/'failed-bundle.json',export_bundle(store,root,include_private=True))
                    except Exception: pass
            record['wall_seconds']=round(time.time()-started,3); records.append(record)
            write(folder/'record.json',record); write(output/'results.json',{'plan_sha256':plan['plan_sha256'],'attempts':records,
                'completed':sum(r.get('completed',False) for r in records),'denominator':len(records),'planned_tasks':len(plan['tasks'])})
            print(json.dumps({'task':label,'completed':record.get('completed',False),'status':record.get('status'),
                'error_code':record.get('error_code')},ensure_ascii=False),flush=True)
    finally:
        store.close()
    reviews=[]
    for record in records:
        label=record['project']+'-'+record['context_mode']; path=output/label/'review.json'
        if path.exists(): reviews.append({'label':label,'task_id':record['task_id'],'review':json.loads(path.read_bytes())})
    batch={'plan_sha256':plan['plan_sha256'],'reviews':reviews,'scope':'disposable_experiment_copies_only'}
    write(output/'reviews.json',{**batch,'review_batch_sha256':digest(encoded(batch))})
    return 0 if len(records)==len(plan['tasks']) and all(r.get('candidate_qualified') for r in records) else 1


def publish(args,*,approval_origin='real'):
    from infrastructure.repository_budget_store import RepositoryBudgetStore
    output=args.output.absolute(); plan=json.loads((output/'plan.json').read_bytes())
    batch=json.loads((output/'reviews.json').read_bytes())
    body={k:v for k,v in batch.items() if k!='review_batch_sha256'}
    if (not args.confirmed_review or args.confirmed_review!=batch['review_batch_sha256'] or
        digest(encoded(body))!=args.confirmed_review or body['plan_sha256']!=plan['plan_sha256']):
        raise ValueError('EXACT_DIFF_REVIEW_CONFIRMATION_REQUIRED')
    internal=output/'internal'; store=TaskEventStore('sqlite:///'+(internal/'tasks.db').as_posix())
    budget=RepositoryBudgetStore(store,clock=lambda:int(time.time()*1000)); intake=RepositoryIntakeService(store,internal_roots=[str(internal)])
    results=json.loads((output/'results.json').read_bytes()); issuer='user:confirmed-C-diffs:'+args.confirmed_review[:24]
    try:
        for row in batch['reviews']:
            record=next(r for r in results['attempts'] if r['task_id']==row['task_id'])
            publisher=RepositoryPublicationService(budget,intake,task_id=row['task_id'])
            current=publisher.preview(row['task_id'])
            if current!=row['review']: raise ValueError('REVIEW_BATCH_CHANGED')
            original,source,_=intake.load(row['task_id'])
            if Path(source['root_path']).absolute()!=output/row['label']/'project':
                raise ValueError('PUBLICATION_NOT_AN_EXPERIMENT_COPY')
            metrics=RepositoryApprovalMetrics(budget,task_id=row['task_id']); prefix='c-save-'+record['task_id']
            card=metrics.present(row['task_id'],kind='publish',summary_sha256=current['review_sha256'],issuer=issuer,
                expires_at_ms=publisher.now()+30000,origin=approval_origin,now_ms=publisher.now())
            metrics.decide(row['task_id'],card,decision='approved',issuer=issuer,
                user_action_id=prefix+'-decision',now_ms=publisher.now())
            saved=publisher.publish(row['task_id'],review_sha256=current['review_sha256'],confirmed=True,
                user_action_id=prefix,issuer=issuer)
            folder=output/row['label']; write(folder/'publication.json',saved)
            bundle=export_bundle(store,row['task_id'],include_private=True); write(folder/'bundle.json',bundle)
            verdict=verify_bundle(bundle); write(folder/'verification.json',verdict)
            record.update(published=saved['published'],offline_verdict=verdict['status'],
                actual_confirmations={'intake':1,'scope':1,'publish':1},review_confirmation_source=args.confirmed_review,
                completed=bool(saved['published'] and verdict['status']=='valid' and record.get('candidate_qualified')))
            write(folder/'record.json',record)
        results['completed']=sum(r.get('completed',False) for r in results['attempts'])
        write(output/'results.json',results)
    finally: store.close()
    return 0 if len(results['attempts'])==len(plan['tasks']) and all(r.get('completed') for r in results['attempts']) else 1


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--run',action='store_true')
    parser.add_argument('--preflight',action='store_true')
    parser.add_argument('--publish',action='store_true')
    parser.add_argument('--confirmed-review')
    parser.add_argument('--confirmed-plan')
    parser.add_argument('--allow-cloud',action='store_true')
    parser.add_argument('--confirmed-budget-usd',type=int)
    parser.add_argument('--task-cost-limit-microunits',type=int,default=1000000)
    parser.add_argument('--task-source-read-limit-bytes',type=int,default=2097152)
    parser.add_argument('--prior-results',type=Path)
    parser.add_argument('--include-prior-unknown-cost-bound',action='store_true')
    parser.add_argument('--projects',nargs='+',choices=PROJECTS)
    parser.add_argument('--reasoning-effort',choices=('high',))
    args=parser.parse_args()
    if sum((args.run,args.preflight,args.publish))>1: parser.error('select one execution mode')
    if args.publish: return publish(args)
    plan=make_plan(cost_limit_microunits=args.task_cost_limit_microunits,prior_results=args.prior_results,
                   include_unknown_bound=args.include_prior_unknown_cost_bound,
                   source_read_limit_bytes=args.task_source_read_limit_bytes,
                   projects=args.projects,reasoning_effort=args.reasoning_effort)
    if args.preflight: return preflight(args,plan)
    if not args.run:
        args.output.parent.mkdir(parents=True,exist_ok=True)
        write(args.output,plan)
        print(json.dumps({'plan_sha256':plan['plan_sha256'],'tasks':len(plan['tasks']),
            'provider':plan['provider']['model_id'],'credential_present':plan['provider']['credential_present'],
            'total_cost_limit_usd':8,'model_requests_sent':0}))
        return 0
    return run(args,plan)


if __name__=='__main__': raise SystemExit(main())
