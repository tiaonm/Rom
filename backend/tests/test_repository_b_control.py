"""Milestone B controls: real NTFS/SQLite/LPAC; scripted model, zero cloud fees."""
import copy
import json
import os
import time
import unittest
from unittest.mock import patch
from tests import test_repository_intake as fixture

ENABLED = os.name == 'nt' and os.environ.get('ASTRACORE_RUNTIME_SMOKE') == '1'
NATIVE = ENABLED and os.environ.get('XINGSHU_CODING_LPAC_SMOKE') == '1'


@unittest.skipUnless(ENABLED, 'real Windows ledger/handles')
class RepositoryIntakeRecoveryDeliveryTests(unittest.TestCase):
    setUp = fixture.RepositoryIntakeTests.setUp
    intake = fixture.RepositoryIntakeTests.intake

    def test_pending_intake_card_denial_reads_zero_and_prepared_replay_reads_once(self):
        from runtime.repository_windows_files import LockedRepositoryFile
        from services.repository_approval_metrics import RepositoryApprovalMetrics
        with patch.object(LockedRepositoryFile, 'read', side_effect=AssertionError('preconsent read')):
            preview = self.service.prepare(goal='repair', user_action_id='pending-intake', issuer='owner', **self.selection)
            root = preview['task_id']; metrics = RepositoryApprovalMetrics(self.service.budget, task_id=root)
            now = self.service.now()
            card = metrics.present(root, kind='intake', summary_sha256=preview['preview_sha256'], issuer='owner',
                origin='unclassified', expires_at_ms=now+60000, now_ms=now)
            self.assertEqual(card, metrics.present(root, kind='intake', summary_sha256=preview['preview_sha256'], issuer='owner',
                origin='unclassified', expires_at_ms=now+70000, now_ms=now+1))
            metrics.decide(root, card, decision='denied', issuer='owner', user_action_id='deny-intake', now_ms=now+2)
        self.assertEqual(0, self.service.budget.snapshot(root, now_ms=self.service.now())['balances']['source_read_bytes']['settled'])
        self.assertEqual(1, metrics.report(root, now_ms=self.service.now())['groups']['unclassified']['denied'])
        # A separate explicit affirmative action is needed after the refusal.
        result = self.intake(prepared_task_id=root, goal='repair', issuer='owner', user_action_id='new-intake')
        self.assertEqual(root, result['task_id'])
        with patch.object(LockedRepositoryFile, 'read', side_effect=AssertionError('replayed read')):
            self.assertEqual(result, self.intake(prepared_task_id=root, goal='repair', issuer='owner', user_action_id='new-intake'))

    def test_intake_receipt_commit_and_projection_cut_recover_without_reading(self):
        from services.repository_recovery_service import RepositoryRecoveryService
        from runtime.repository_windows_files import LockedRepositoryFile
        for cut in ('settlement', 'attachment'):
            with self.subTest(cut=cut):
                action = 'intake-cut-'+cut
                previous_tasks = {task.task_id for task in self.store.list_tasks()}
                if cut == 'settlement':
                    original = self.service.budget.complete_operation
                    def fail(*args, **kwargs): raise OSError('fixture killed before final receipt')
                    fault = patch.object(self.service.budget, 'complete_operation', new=fail)
                else:
                    fault = patch.object(self.service.lifecycle, 'attach', side_effect=OSError('fixture killed before profile'))
                with fault, self.assertRaises(OSError): self.intake(user_action_id=action)
                root = next(task.task_id for task in self.store.list_tasks() if task.task_id not in previous_tasks)
                self.service.budget.freeze_for_recovery(root, now_ms=self.service.now())
                recovery = RepositoryRecoveryService(self.service.budget, self.service, self.internal/'runs', task_id=root)
                view = recovery.inspect(root)
                receipt = next(r for r in view['orphan_receipts'] if r['intake_adoption_available'])
                with patch.object(LockedRepositoryFile, 'read', side_effect=AssertionError('recovery reread')):
                    result = self.service.recover(root, request_id=receipt['request_id'], receipt_sha256=receipt['receipt_sha256'],
                        confirmed=True, user_action_id='recover-'+cut, issuer='owner')
                self.assertEqual('awaiting_scope', result['status'])
                self.assertEqual('valid', __import__('services.repository_evidence_service', fromlist=['verify_bundle']).verify_bundle(
                    __import__('services.repository_evidence_service', fromlist=['export_bundle']).export_bundle(self.store, root, include_private=True))['status'])

    def test_model_worker_identity_cleanup_cannot_kill_reused_pid(self):
        import subprocess, sys
        from pathlib import Path
        from runtime.repository_process_identity import process_fact
        from services.repository_recovery_service import RepositoryRecoveryService
        root=self.intake()['task_id']; budget=self.service.budget.for_task(root)
        worker=Path(__file__).resolve().parents[1]/'runtime/repository_model_worker.py'
        request='model-worker-fixture'
        child=subprocess.Popen([sys.executable,'-I',str(worker),'--operation-id',request],stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,creationflags=subprocess.CREATE_NO_WINDOW)
        self.addCleanup(child.stdout.close); self.addCleanup(child.stdin.close)
        self.addCleanup(lambda: child.kill() if child.poll() is None else None)
        identity=process_fact(child.pid)
        replaced=process_fact(child.pid,expected={**identity,'creation_ticks':identity['creation_ticks']+1},terminate=True)
        self.assertTrue(replaced['identity_replaced']); self.assertIsNone(child.poll())
        for stage,facts in (('prepared',{'worker_path':str(worker),'credential_delivery':'not_started'}),
                ('spawned',{**identity,'worker_path':str(worker),'credential_delivery':'not_started'})):
            with budget._transaction(root,self.service.now()) as connection:
                budget._record(connection,root,'agent.model_worker.'+stage,{'request_id':request,**facts})
        recovery=RepositoryRecoveryService(budget,self.service,self.internal/'runs',task_id=root)
        view=recovery.inspect(root); self.assertFalse(view['cleanup_verified'])
        result=recovery.settle_unknown(root,recovery_sha256=view['recovery_sha256'],confirmed=True,
            user_action_id='cleanup-worker',issuer='owner')
        self.assertTrue(result['cleanup_verified']); child.wait(5)
        self.assertFalse(result['resume_authorized']); self.assertFalse(result['charged_full_reservation'])


@unittest.skipUnless(NATIVE, 'real LPAC controls')
class RepositoryContinuationDeliveryTests(unittest.TestCase):
    setUp = fixture.RepositoryIntakeTests.setUp
    intake = fixture.RepositoryIntakeTests.intake

    def runtime(self):
        from services.repository_evaluation_service import RepositoryEvaluationService
        (self.project/'test_module.py').write_bytes(b'import unittest\nimport module\nclass Tests(unittest.TestCase):\n def test_value(self):\n  self.assertEqual(2, module.value)\n')
        runtime = RepositoryEvaluationService(store_provider=lambda: self.store, workspace_provider=lambda: self.internal/'runs',
            settings_provider=lambda: {})
        runtime._initialize()
        self.root = self.intake()['task_id']
        self.actions = []
        outer = self
        class ScriptedModel:
            context_window_tokens = 1048576
            model='SCRIPTED_TEST_ONLY'; endpoint_digest='b'*64
            cost_bound=staticmethod(lambda *args: 100)
            def preview(self): return {'credential_present': True, 'model_id': self.model, 'simulation': True}
            def prepare(self, messages):
                from domain.repository_snapshot import encoded
                return encoded(messages)
            def send(self, payload, cancel):
                from domain.repository_snapshot import encoded
                s=runtime._runs[outer.root]['loop'].snapshot; f=next(f for f in s.files if f.name=='module.py')
                kind=outer.actions.pop(0)
                if kind=='clarify': value={'schema_version':1,'request_id':'ask','kind':'needs_clarification','question':'confirm expected value'}
                elif kind=='scope': value={'schema_version':1,'request_id':'scope','kind':'request_scope','reason':'new file required','requested_file_ids':['outside']}
                elif kind=='complete': value={'schema_version':1,'request_id':'done','kind':'complete','checkpoint_id':s.checkpoint_id,'summary':'scripted'}
                else:
                    params={'checkpoint_id':s.checkpoint_id}
                    if kind=='repo.patch': params['edits']=[{'file_id':f.file_id,'base_sha256':f.sha256,'content':'value = 2\n'}]
                    if kind=='repo.read': params.update(file_id=f.file_id,start_line=1,line_count=5)
                    if kind=='invalid-read': params.update(file_id='outside',start_line=1,line_count=5); kind='repo.read'
                    if kind=='invalid-patch':
                        protected=next(f for f in s.files if f.name=='test_module.py')
                        params['edits']=[{'file_id':f.file_id,'base_sha256':f.sha256,'content':'value = 2\n'},
                            {'file_id':protected.file_id,'base_sha256':protected.sha256,'content':'pass\n'}]
                        kind='repo.patch'
                    value={'schema_version':1,'request_id':kind.replace('.','-'),'kind':'tool','tool':kind,'input':params}
                text=encoded(value).decode(); return {'content':text,'raw_response_bytes':len(text.encode()),'cost_microunits':10}
        self.model=ScriptedModel(); runtime._model=lambda:self.model
        return runtime

    def start(self, runtime, action='run-control'):
        preview=runtime.project_preview(self.root,self.service)
        runtime.start_project(self.root,self.service,preview_sha256=preview['preview_sha256'],confirmed=True,allow_cloud=True,
            user_action_id=action,issuer='owner')
        self.assertTrue(runtime._runs[self.root]['finished'].wait(25))
        return runtime.get(self.root)

    def test_clarification_renewal_retains_consumption_and_replay_never_runs(self):
        runtime=self.runtime(); self.actions=['clarify']
        self.assertEqual('needs_clarification',self.start(runtime)['status'])
        before=runtime.get(self.root)['budget']
        preview=runtime.resume_preview(self.root,self.service)
        with self.assertRaisesRegex(ValueError,'USER_CLARIFICATION_REQUIRED'):
            runtime.resume_project(self.root,self.service,preview_sha256=preview['preview_sha256'],confirmed=True,allow_cloud=True,
                user_action_id='resume-empty',issuer='owner')
        from domain.repository_budget import vector
        increment=vector({'model_requests':2,'rounds':2,'elapsed_ms':60000,'cost_microunits':1000})
        preview=runtime.resume_preview(self.root,self.service,budget_increment=increment,clarification='Original test requires 2.')
        self.actions=['repo.patch','tests.run','complete']
        args=dict(preview_sha256=preview['preview_sha256'],confirmed=True,allow_cloud=True,user_action_id='resume-control',issuer='owner',
            budget_increment=increment,clarification='Original test requires 2.')
        runtime.resume_project(self.root,self.service,**args)
        self.assertTrue(runtime._runs[self.root]['finished'].wait(25))
        result=runtime.get(self.root); self.assertEqual('awaiting_review',result['status'],result)
        self.assertEqual(before['deadline_ms']+60000,result['budget']['deadline_ms'])
        self.assertEqual(4,result['budget']['balances']['model_requests']['settled'])
        self.assertEqual(40,result['budget']['balances']['cost_microunits']['settled'])
        self.assertEqual(22,result['budget']['balances']['model_requests']['limit'])
        replay=runtime.resume_project(self.root,self.service,**args)
        self.assertEqual(result['checkpoint_id'],replay['checkpoint_id'])
        self.assertEqual(result['counts'],replay['counts'])
        self.assertEqual(result['budget']['balances']['cost_microunits'],replay['budget']['balances']['cost_microunits'])
        self.assertEqual([],self.actions); self.assertEqual(b'value = 1\n',(self.project/'module.py').read_bytes())

    def test_out_of_scope_read_main_loop_records_rejection_and_stops_for_user(self):
        runtime=self.runtime(); self.actions=['invalid-read','clarify']
        result=self.start(runtime); self.assertEqual('needs_clarification',result['status'],result)
        evidence=runtime.evidence(self.root)
        rejected=[p['payload'] for p in evidence['operation_results'] if p['payload']['kind']=='repo.read']
        self.assertEqual(1,len(rejected)); self.assertEqual('rejected',rejected[0]['output']['status'])
        self.assertEqual(1,result['budget']['balances']['tool_calls']['settled']-result['counts']['tests'])
        self.assertEqual(b'value = 1\n',(self.project/'module.py').read_bytes())

    def test_out_of_scope_patch_saves_every_diff_and_rejects_entire_batch_in_main_loop(self):
        runtime=self.runtime(); original=self.service.load(self.root)[0]; self.actions=['invalid-patch','clarify']
        result=self.start(runtime); self.assertEqual('needs_clarification',result['status'],result)
        self.assertEqual(original.checkpoint_id,result['checkpoint_id'])
        rejected=next(p['payload'] for p in runtime.evidence(self.root)['operation_results'] if p['payload']['kind']=='repo.patch')
        self.assertEqual('rejected',rejected['output']['status'])
        self.assertEqual(2,len(rejected['private_evidence']['edits']))
        self.assertTrue(all(edit['diff'] for edit in rejected['private_evidence']['edits']))
        self.assertEqual(b'value = 1\n',(self.project/'module.py').read_bytes())

    def test_source_changed_between_rounds_stops_before_tool_executor_and_preserves_unknown(self):
        from services.repository_agent_loop import RepositoryAgentLoop
        runtime=self.runtime(); self.actions=['repo.read']; original_tool=RepositoryAgentLoop._tool
        def changed(loop, action):
            (self.project/'module.py').write_bytes(b'value = 99\n')
            return original_tool(loop, action)
        with patch.object(RepositoryAgentLoop,'_tool',new=changed): result=self.start(runtime)
        self.assertEqual('needs_verification',result['status'],result)
        self.assertEqual('SOURCE_CONFLICT_WITH_HELD_RESERVATION',result['reason'])
        self.assertEqual(b'value = 99\n',(self.project/'module.py').read_bytes())
        self.assertEqual(1,sum(op['state']=='unknown' for op in result['recovery']['operations']))
        self.assertEqual(10,result['budget']['balances']['cost_microunits']['settled'])

    def test_new_range_link_has_one_account_fresh_intake_child_steps_and_save(self):
        from services.repository_publication_service import RepositoryPublicationService
        from services.repository_evidence_service import export_bundle, verify_bundle
        from infrastructure.task_kernel_schema import repository_budget_accounts, steps
        from sqlalchemy import select
        runtime=self.runtime(); self.actions=['scope']
        self.assertEqual('needs_authorization',self.start(runtime)['status'])
        old=self.root; before=runtime.get(old)['budget']; old_snapshot=self.service.load(old)[0]
        (self.project/'note.txt').write_bytes(b'newly confirmed local read\n')
        self.selection['readable'].append('note.txt'); self.selection['monitored'].append('note.txt')
        prepared=self.service.prepare(**self.selection,goal='repair original test',issuer='owner',
            user_action_id='linked-prepare',parent_task_id=old)
        linked=self.service.intake(**self.selection,preview_sha256=prepared['preview_sha256'],confirmed=True,
            tests_confirmed=True,user_action_id='linked-intake',issuer='owner',goal='repair original test',
            parent_task_id=old,prepared_task_id=prepared['prepared_task_id'])
        self.root=linked['task_id']; self.assertEqual(old,linked['root_account_id'])
        self.assertNotEqual(old_snapshot.manifest_sha256,self.service.load(self.root)[0].manifest_sha256)
        self.actions=['repo.patch','tests.run','complete']; result=self.start(runtime,'linked-run')
        self.assertEqual('awaiting_review',result['status'],result)
        self.assertEqual(before['deadline_ms'],result['budget']['deadline_ms'])
        self.assertEqual(4,result['budget']['balances']['model_requests']['settled'])
        self.assertEqual('needs_authorization',runtime.get(old)['status'])
        with self.store.engine.connect() as connection:
            self.assertEqual(1,len(connection.execute(select(repository_budget_accounts)).all()))
            self.assertTrue(connection.execute(select(steps.c.step_id).where(steps.c.task_id==self.root)).all())
        publisher=RepositoryPublicationService(runtime._budget,self.service,task_id=self.root)
        review=publisher.preview(self.root)
        saved=publisher.publish(self.root,review_sha256=review['review_sha256'],confirmed=True,user_action_id='linked-save',issuer='owner')
        self.assertTrue(saved['published']); self.assertEqual('saved',saved['status'])
        bundle=export_bundle(self.store,self.root,include_private=True)
        self.assertEqual(old,bundle['manifest']['task_id'])
        self.assertEqual(self.root,bundle['manifest']['selected_task_id'])
        self.assertEqual('valid',verify_bundle(bundle)['status'],verify_bundle(bundle))
        bundle['related_chains'][0]['events'].pop()
        self.assertEqual('invalid',verify_bundle(bundle)['status'])

    def test_actual_backend_death_while_native_runner_lives_rechecks_cleanup_and_never_replays(self):
        import subprocess
        import sys
        from pathlib import Path
        from services.repository_recovery_service import RepositoryRecoveryService
        from services.repository_evaluation_service import RepositoryEvaluationService
        # One original failure after a long real test lets the parent kill the
        # host while the helper and Job actually exist, not a mocked crash.
        (self.project/'test_module.py').write_bytes(b'import unittest,time\nimport module\nclass Tests(unittest.TestCase):\n def test_value(self):\n  time.sleep(20)\n  self.assertEqual(2,module.value)\n')
        root=self.intake()['task_id']
        worker=Path(__file__).parent/'fixtures/repository_b_crash_worker.py'
        child=subprocess.Popen([sys.executable,str(worker),str(self.base),root],stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW)
        self.addCleanup(lambda: child.kill() if child.poll() is None else None)
        self.addCleanup(child.stdout.close)
        deadline=time.monotonic()+20; identity=None
        while time.monotonic()<deadline and child.poll() is None:
            files=list((self.internal/'runs'/root).glob('*/control/native-identity.json'))
            if files: identity=files[0]; break
            time.sleep(.05)
        self.assertIsNotNone(identity,'real native helper was not started')
        time.sleep(.3)
        self.assertIsNone(child.poll())
        child.kill(); child.wait(5)
        final=identity.with_name('native-final.json'); deadline=time.monotonic()+15
        while not final.exists() and time.monotonic()<deadline: time.sleep(.05)
        self.assertTrue(final.exists(),'helper must independently flush cleanup after host stdin closes')
        runtime=RepositoryEvaluationService(store_provider=lambda:self.store,workspace_provider=lambda:self.internal/'runs',settings_provider=lambda:{})
        runtime._initialize()
        recovery=RepositoryRecoveryService(runtime._budget,self.service,self.internal/'runs',task_id=root)
        deadline=time.monotonic()+5
        while True:
            view=recovery.inspect(root)
            if view['cleanup_verified'] or time.monotonic()>=deadline: break
            time.sleep(.1)
        self.assertEqual('needs_verification',runtime.get(root)['status'])
        self.assertTrue(view['cleanup_verified'],view)
        self.assertEqual(1,sum(op['state']=='unknown' for op in view['budget']['operations']))
        settled=recovery.settle_unknown(root,recovery_sha256=view['recovery_sha256'],confirmed=True,
            user_action_id='crash-reconcile',issuer='fixture-owner')
        self.assertTrue(settled['charged_full_reservation'])
        self.assertFalse(settled['resume_authorized']); self.assertEqual({},runtime._runs)
        self.assertEqual(0,runtime.get(root)['budget']['balances']['model_requests']['settled'])
        self.assertEqual(b'value = 1\n',(self.project/'module.py').read_bytes())

    def test_cancel_while_real_native_job_is_running_fences_dispatch_and_rechecks_cleanup(self):
        from services.repository_recovery_service import RepositoryRecoveryService
        runtime = self.runtime()
        (self.project/'test_module.py').write_bytes(b'import unittest,time\nimport module\nclass Tests(unittest.TestCase):\n def test_value(self):\n  time.sleep(20)\n  self.assertEqual(2,module.value)\n')
        self.root = self.intake(user_action_id='cancel-native-intake')['task_id']
        preview = runtime.project_preview(self.root, self.service)
        runtime.start_project(self.root, self.service, preview_sha256=preview['preview_sha256'], confirmed=True,
            allow_cloud=True, user_action_id='cancel-native-start', issuer='owner')
        deadline = time.monotonic()+20
        while time.monotonic()<deadline:
            receipts = list((self.internal/'runs'/self.root).glob('*/control/native-identity.json'))
            if receipts: break
            time.sleep(.05)
        self.assertTrue(receipts, 'real native Job did not start')
        time.sleep(.4)
        runtime.cancel(self.root, user_action_id='cancel-real-job')
        self.assertTrue(runtime._runs[self.root]['finished'].wait(10))
        result = runtime.get(self.root)
        self.assertEqual('cancelled', result['status'], result)
        self.assertEqual(0, result['counts']['model'])
        self.assertEqual(b'value = 1\n', (self.project/'module.py').read_bytes())
        recovery = RepositoryRecoveryService(runtime._budget, self.service, self.internal/'runs', task_id=self.root)
        view = recovery.inspect(self.root)
        self.assertTrue(view['cleanup_verified'], view)
        self.assertFalse(any(op['state'] == 'unknown' for op in view['budget']['operations']))
        self.assertFalse(view['resume_authorized'])

    def test_cancel_during_scripted_model_transport_keeps_observed_charge_and_discards_reply(self):
        import threading
        from domain.repository_snapshot import encoded
        runtime = self.runtime(); entered = threading.Event()
        calls = []
        def send(payload, cancel):
            calls.append(payload); entered.set()
            self.assertTrue(cancel.wait(10))
            snapshot = runtime._runs[self.root]['loop'].snapshot
            value = {'schema_version':1,'request_id':'late','kind':'complete',
                'checkpoint_id':snapshot.checkpoint_id,'summary':'SCRIPTED_TEST_ONLY late response'}
            text = encoded(value).decode()
            return {'content':text,'raw_response_bytes':len(text.encode()),'cost_microunits':10}
        self.model.send = send
        preview = runtime.project_preview(self.root, self.service)
        runtime.start_project(self.root, self.service, preview_sha256=preview['preview_sha256'], confirmed=True,
            allow_cloud=True, user_action_id='cancel-model-start', issuer='owner')
        self.assertTrue(entered.wait(10))
        runtime.cancel(self.root, user_action_id='cancel-model-flight')
        self.assertTrue(runtime._runs[self.root]['finished'].wait(10))
        result = runtime.get(self.root)
        self.assertEqual(1, len(calls)); self.assertEqual(10, result['budget']['balances']['cost_microunits']['settled'])
        self.assertNotEqual('awaiting_review', result['status'])
        self.assertEqual(b'value = 1\n', (self.project/'module.py').read_bytes())
        events = self.store.list_events(self.root)
        revoked = next(row.event.sequence for row in events if row.event.event_type == 'agent.grant.revoked')
        self.assertFalse(any(row.event.sequence > revoked and row.event.event_type == 'agent.operation.dispatched' for row in events))

    def test_actual_process_crash_each_transaction_cut_and_manual_orphan_patch_adoption(self):
        import subprocess, sys
        from pathlib import Path
        from services.repository_evaluation_service import RepositoryEvaluationService
        from services.repository_recovery_service import RepositoryRecoveryService
        from runtime.repository_windows_files import LockedRepositoryFile
        (self.project/'test_module.py').write_bytes(b'import unittest\nimport module\nclass Tests(unittest.TestCase):\n def test_value(self):\n  self.assertEqual(2,module.value)\n')
        worker=Path(__file__).parent/'fixtures/repository_b_crash_worker.py'
        for cut in ('before-reserve','reserved','dispatched','patch-receipt','settled'):
            with self.subTest(cut=cut):
                root=self.intake(user_action_id='crash-'+cut)['task_id']
                child=subprocess.run([sys.executable,str(worker),str(self.base),root,cut],stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,timeout=25,creationflags=subprocess.CREATE_NO_WINDOW)
                self.assertEqual(73,child.returncode,'cut was not actually reached: '+cut)
                runtime=RepositoryEvaluationService(store_provider=lambda:self.store,workspace_provider=lambda:self.internal/'runs',settings_provider=lambda:{})
                runtime._initialize(); recovery=RepositoryRecoveryService(runtime._budget,self.service,self.internal/'runs',task_id=root)
                view=recovery.inspect(root); self.assertTrue(view['cleanup_verified'],view)
                active=[op for op in view['budget']['operations'] if op['state'] in ('reserved','dispatched','unknown')]
                if cut in ('before-reserve','reserved','settled'): self.assertEqual([],active)
                else: self.assertEqual(['unknown'],[op['state'] for op in active])
                if cut=='reserved': self.assertTrue(any(op['state']=='released' for op in view['budget']['operations']))
                if cut=='patch-receipt':
                    receipt=next(r for r in view['orphan_receipts'] if r['candidate_adoption_available'])
                    self.assertIn('-value = 1',receipt['edits'][0]['diff'])
                    old=self.service.load(root)[0].checkpoint_id
                    with patch.object(LockedRepositoryFile,'read',side_effect=AssertionError('adoption source replay')):
                        adopted=recovery.adopt_patch(root,request_id=receipt['request_id'],receipt_sha256=receipt['receipt_sha256'],
                            confirmed=True,user_action_id='manual-patch',issuer='fixture-owner')
                    self.assertNotEqual(old,adopted['checkpoint_id'])
                    self.assertEqual('needs_authorization',adopted['status'])
                    self.assertFalse(adopted['resume_authorized'])
                self.assertEqual({},runtime._runs)
                self.assertEqual(b'value = 1\n',(self.project/'module.py').read_bytes())
