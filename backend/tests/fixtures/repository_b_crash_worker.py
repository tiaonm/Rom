"""Isolated acceptance worker. CLI is fixture-only, no model or arbitrary command."""
import json
from pathlib import Path
import sys
import time
import os
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from infrastructure.task_event_store import TaskEventStore
from services.repository_evaluation_service import RepositoryEvaluationService
from services.repository_intake_service import RepositoryIntakeService

base, root = Path(sys.argv[1]), sys.argv[2]
cut = sys.argv[3] if len(sys.argv)>3 else 'native-active'
store = TaskEventStore('sqlite:///' + (base/'host/test.db').as_posix())
intake = RepositoryIntakeService(store, internal_roots=[str(base/'host')])
runtime = RepositoryEvaluationService(store_provider=lambda:store,workspace_provider=lambda:base/'host/runs',settings_provider=lambda:{})
if cut == 'publish-cut':
    from infrastructure.repository_budget_store import RepositoryBudgetStore
    from services.repository_publication_service import RepositoryPublicationService
    from runtime.repository_windows_files import LockedRepositoryFile
    original_replace = LockedRepositoryFile.replace
    def replace(handle, before, raw):
        original_replace(handle, before, raw)
        os._exit(73)  # flushed real first file, no file_written/receipt transaction
    LockedRepositoryFile.replace=replace
    publisher=RepositoryPublicationService(RepositoryBudgetStore(store),intake,task_id=root)
    review=publisher.preview(root)
    publisher.publish(root,review_sha256=review['review_sha256'],confirmed=True,user_action_id='crash-publish',issuer='fixture-owner')
    raise AssertionError('crash cut was not reached')
class NoModel:
    context_window_tokens=1048576
    model='SCRIPTED_TEST_ONLY'; endpoint_digest='b'*64
    def preview(self): return {'credential_present':True,'model_id':self.model,'simulation':True}
    def send(self,*args): raise AssertionError('model must not run in crash fixture')
    cost_bound=staticmethod(lambda *args:100)
    def prepare(self,*args): raise AssertionError('model must not prepare')
runtime._model=lambda:NoModel()
if cut != 'native-active':
    from domain.repository_snapshot import encoded
    from infrastructure.repository_budget_store import RepositoryBudgetStore
    original_reserve, original_dispatch, original_complete = RepositoryBudgetStore.reserve, RepositoryBudgetStore._mark_dispatched, RepositoryBudgetStore.complete_operation
    if cut in ('before-reserve','reserved'):
        def reserve(self,*args,**kwargs):
            if cut=='before-reserve': os._exit(73)
            result=original_reserve(self,*args,**kwargs); os._exit(73)
        RepositoryBudgetStore.reserve=reserve
    if cut=='dispatched':
        # Exit after the complete dispatch transaction, not while its CAS could roll back.
        from infrastructure.repository_authorization_store import RepositoryAuthorizationStore
        original=RepositoryAuthorizationStore.dispatch
        def dispatch(self,*args,**kwargs):
            original(self,*args,**kwargs); os._exit(73)
        RepositoryAuthorizationStore.dispatch=dispatch
    if cut in ('patch-receipt','settled'):
        def complete(self,*args,**kwargs):
            if kwargs['result']['kind']=='repo.patch' and cut=='patch-receipt': os._exit(73)
            result=original_complete(self,*args,**kwargs)
            if kwargs['result']['kind']=='repo.patch': os._exit(73)
            return result
        RepositoryBudgetStore.complete_operation=complete
        class PatchModel(NoModel):
            def prepare(self,messages): return encoded(messages)
            def send(self,payload,cancel):
                s=runtime._runs[root]['loop'].snapshot; f=next(f for f in s.files if f.name=='module.py')
                action={'schema_version':1,'request_id':'patch','kind':'tool','tool':'repo.patch',
                    'input':{'checkpoint_id':s.checkpoint_id,'edits':[{'file_id':f.file_id,'base_sha256':f.sha256,'content':'value = 2\n'}]}}
                text=encoded(action).decode(); return {'content':text,'raw_response_bytes':len(text.encode()),'cost_microunits':10}
        runtime._model=lambda:PatchModel()
preview=runtime.project_preview(root,intake)
runtime.start_project(root,intake,preview_sha256=preview['preview_sha256'],confirmed=True,allow_cloud=True,
    user_action_id='crash-native-start',issuer='fixture-owner')
print(json.dumps({'task_id':root,'worker_started':True}),flush=True)
while not runtime._runs[root]['finished'].wait(.1): pass
print(json.dumps(runtime.get(root)),flush=True)
