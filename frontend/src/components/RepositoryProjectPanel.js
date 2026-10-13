import React, { useEffect, useRef, useState } from 'react';
import { Alert, Button, Checkbox, Input, Select } from 'antd';

const BASE = 'http://127.0.0.1:32684/api/v2/repository-projects';
const STORAGE = 'rom.repository-project.task';
const RENEWAL = { model_requests: 20, rounds: 20, tool_calls: 40, source_read_bytes: 2097152, context_bytes: 2097152,
  model_output_bytes: 1048576, tool_output_bytes: 1048576, evidence_bytes: 16777216, tool_time_ms: 600000,
  test_time_ms: 180000, elapsed_ms: 1800000, cost_microunits: 1000000 };
const names = text => text.split(/[\n,，]/).map(value => value.trim()).filter(Boolean);
const selection = form => ({ root_path: form.root,
  readable: names(form.readable), writable: names(form.writable), protected: names(form.protected),
  executable: names(form.executable), monitored: names(form.monitored) });
async function request(path, body) {
  const response = await fetch(BASE + path, body ? { method: 'POST',
    headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) } : {});
  const value = await response.json();
  if (!response.ok) throw new Error(value.detail === 'PRICE_EVIDENCE_EXPIRED' ?
    '模型费用信息已过期，请先核实费用再授权运行。' : typeof value.detail === 'string' ? value.detail : '项目操作未完成');
  return value.data;
}

export default function RepositoryProjectPanel({ isConnected }) {
  const [enabled, setEnabled] = useState(false);
  const [form, setForm] = useState({ root: '', goal: '', readable: '', writable: '', protected: '', executable: '', monitored: '' });
  const [preview, setPreview] = useState(null);
  const [confirmed, setConfirmed] = useState(false);
  const [tests, setTests] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [task, setTask] = useState(null);
  const [canRun, setCanRun] = useState(false);
  const [runPreview, setRunPreview] = useState(null);
  const [contextMode, setContextMode] = useState('repository');
  const [scopeConfirmed, setScopeConfirmed] = useState(false);
  const [cloud, setCloud] = useState(false);
  const [review, setReview] = useState(null);
  const [saveConfirmed, setSaveConfirmed] = useState(false);
  const [recovery, setRecovery] = useState(null);
  const [recoveryConfirmed, setRecoveryConfirmed] = useState(false);
  const [restorePlan, setRestorePlan] = useState(null);
  const [restoreConfirmed, setRestoreConfirmed] = useState(false);
  const [metrics, setMetrics] = useState(null);
  const [incidentApproval, setIncidentApproval] = useState('');
  const [incidentReason, setIncidentReason] = useState('');
  const [privateExport, setPrivateExport] = useState(false);
  const [clarification, setClarification] = useState('');
  const [addBudget, setAddBudget] = useState(false);
  const [linkTask, setLinkTask] = useState(false);
  const [addReadBudget, setAddReadBudget] = useState(false);
  const [approvalCard, setApprovalCard] = useState(null);
  const [intakeCard, setIntakeCard] = useState(null);
  const [restoreCard, setRestoreCard] = useState(null);
  const saveAction = useRef(null);
  const runAction = useRef(null);
  const action = useRef(null);
  const generation = useRef(0);
  useEffect(() => {
    if (!isConnected) return;
    let alive = true;
    request('/capabilities').then(value => { if (alive) { setEnabled(value.intake_enabled); setCanRun(value.execution_enabled); } })
      .catch(value => { if (alive) setError(value.message); });
    const saved = localStorage.getItem(STORAGE);
    if (saved) request('/' + encodeURIComponent(saved)).then(value => { if (alive) setTask(value); })
      .catch(value => { if (alive) setError(value.message); });
    return () => { alive = false; };
  }, [isConnected]);
  useEffect(() => {
    if (!task || !['running', 'finalizing', 'cancelling'].includes(task.status)) return;
    let alive = true;
    const timer = setInterval(() => request('/' + encodeURIComponent(task.task_id))
      .then(value => { if (alive) setTask(value); }).catch(value => { if (alive) setError(value.message); }), 1500);
    return () => { alive = false; clearInterval(timer); };
  }, [task?.task_id, task?.status]);
  useEffect(() => {
    setReview(null); setSaveConfirmed(false); setRecovery(null); setRecoveryConfirmed(false);
    setRestorePlan(null); setRestoreConfirmed(false); setApprovalCard(null);
    setLinkTask(false); setAddReadBudget(false);
  }, [task?.task_id, task?.status]);
  useEffect(() => {
    const displayed = review || runPreview;
    if (!displayed || !task) return;
    let alive = true;
    request('/' + encodeURIComponent(task.task_id) + '/approval-presented', {
      kind: review ? 'publish' : runPreview.resume ? 'renewal' : 'scope', summary_sha256: review ? review.review_sha256 : runPreview.preview_sha256,
      expires_at_ms: Date.now() + (review ? 300000 : 1800000) - 1000,
      budget_increment: runPreview?.budget_increment || {}, clarification: runPreview?.clarification || '',
      context_mode: runPreview?.context_mode || 'repository',
    }).then(card => { if (alive) setApprovalCard(card); }).catch(value => { if (alive) setError(value.message); });
    return () => { alive = false; };
  }, [review, runPreview, task?.task_id]);
  useEffect(() => {
    if (!preview?.prepared_task_id) return;
    let alive = true;
    request('/' + encodeURIComponent(preview.prepared_task_id) + '/approval-presented', {
      kind: 'intake', summary_sha256: preview.preview_sha256, expires_at_ms: Date.now() + 1800000 - 1000,
    }).then(card => { if (alive) setIntakeCard(card); }).catch(value => { if (alive) setError(value.message); });
    return () => { alive = false; };
  }, [preview]);
  useEffect(() => {
    if (!restorePlan || !task) return;
    let alive = true;
    request('/' + encodeURIComponent(task.task_id) + '/approval-presented', {
      kind: 'restore', summary_sha256: restorePlan.restore_sha256, publication_id: restorePlan.publication_id,
      expires_at_ms: Date.now() + 300000 - 1000,
    }).then(card => { if (alive) setRestoreCard(card); }).catch(value => { if (alive) setError(value.message); });
    return () => { alive = false; };
  }, [restorePlan, task?.task_id]);
  const change = (key, value) => {
    generation.current += 1;
    setForm(previous => ({ ...previous, [key]: value }));
    setPreview(null); setIntakeCard(null); setConfirmed(false); setTests(false); action.current = null;
  };
  const perform = async callback => {
    setBusy(true); setError('');
    try { await callback(); } catch (value) {
      setError(value.message);
      if (task?.task_id) {
        try { setTask(await request('/' + encodeURIComponent(task.task_id))); } catch { /* Keep the known state and error. */ }
      }
    } finally { setBusy(false); }
  };
  return <details className="coding-contract" style={{ margin: '12px 16px' }}>
    <summary>本地项目：确认扫描范围</summary>
    <p>项目可以是普通本地目录。先查看文件清单，再明确允许本机读取；源码保留在本机。扫描完成后等待运行授权。</p>
    {!enabled && <Alert type="info" message="本地项目扫描尚未启用。" />}
    <label>项目目录<Input value={form.root} disabled={busy} onChange={event => change('root', event.target.value)} /></label>
    <label>修复目标<Input.TextArea value={form.goal} disabled={busy} onChange={event => change('goal', event.target.value)} /></label>
    {[
      ['readable', '允许模型读取的文件'], ['writable', '允许修改的业务文件（最多四个）'],
      ['protected', '原有测试及必须保护的辅助文件'], ['executable', '固定测试需要的全部 Python 文件'],
      ['monitored', '允许本机读取并监测的文件（包含上述文件）'],
    ].map(([key, label]) => <label key={key}>{label}<Input.TextArea aria-label={label} value={form[key]}
      placeholder="每行一个项目内相对路径" disabled={busy} onChange={event => change(key, event.target.value)} /></label>)}
      {task && ['cancelled','source_conflict','budget_exhausted','needs_authorization','needs_clarification','publish_interrupted'].includes(task.status) && <div>
        <Checkbox checked={linkTask} disabled={busy} onChange={event => { setLinkTask(event.target.checked); setPreview(null); setIntakeCard(null); }}>
          本次是当前任务的继续或重新选范围：创建关联任务，沿用根预算；旧任务保持停止
        </Checkbox>
        {linkTask && <Checkbox checked={addReadBudget} disabled={busy} onChange={event => setAddReadBudget(event.target.checked)}>
          为本机扫描明确追加 2 MiB 读取、16 MiB 证据、10 分钟累计工具时间、30 分钟期限；此项无模型费用
        </Checkbox>}
      </div>}
    <Button disabled={!isConnected || !enabled || busy || !form.root || !form.goal.trim()} onClick={() => perform(async () => {
      const version = generation.current;
      const value = await request('/prepare-intake', { ...selection(form), goal: form.goal, user_action_id: crypto.randomUUID(),
        ...(linkTask && task ? { parent_task_id: task.task_id } : {}) });
      if (generation.current !== version) return;
      setPreview(value); setIntakeCard(null); setConfirmed(false); setTests(false); action.current = crypto.randomUUID();
    })}>查看文件范围</Button>
    {preview && <div>
      <ul>{preview.H.map(name => <li key={name}>{name}（{preview.W.includes(name) ? '工作副本可改' :
        preview.V.includes(name) ? '保护测试' : preview.R.includes(name) ? '模型只读' : '仅本机监测'}）</li>)}</ul>
      <p>排除 {preview.inventory.filter(row => row.excluded).length} 个目录项。扫描最多 128 个文件、512 KiB 正文、30 秒。</p>
      <div><Checkbox checked={confirmed} disabled={busy} onChange={event => setConfirmed(event.target.checked)}>允许本机读取并建立上述文件的快照</Checkbox></div>
      <div><Checkbox checked={tests} disabled={busy} onChange={event => setTests(event.target.checked)}>确认列出的原有测试及辅助文件完整，可作为本任务的独立验收依据</Checkbox></div>
      <Button disabled={!enabled || busy || !confirmed || !tests || !intakeCard} onClick={() => perform(async () => {
        const decision = await request('/' + encodeURIComponent(preview.prepared_task_id) + '/approval-decision', {
          approval_id: intakeCard.approval_id, decision: 'approved', user_action_id: action.current + '-decision' });
        if (decision.event !== 'approval.decided') throw new Error('读取确认卡片已过期，请重新查看。');
        const value = await request('/intake', { ...selection(form), goal: form.goal,
          preview_sha256: preview.preview_sha256, prepared_task_id: preview.prepared_task_id, confirmed, tests_confirmed: tests,
          ...(preview.parent_task_id ? { parent_task_id: preview.parent_task_id, budget_increment: addReadBudget ? {
            source_read_bytes: 2097152, evidence_bytes: 16777216, tool_time_ms: 600000, elapsed_ms: 1800000 } : {} } : {}),
          user_action_id: action.current });
        localStorage.setItem(STORAGE, value.task_id); setTask(value); setPreview(null); setIntakeCard(null);
        setRunPreview(null); setScopeConfirmed(false); setCloud(false); runAction.current = null;
      })}>确认并在本机扫描</Button>
      <Button disabled={busy || !intakeCard} onClick={() => perform(async () => {
        await request('/' + encodeURIComponent(preview.prepared_task_id) + '/approval-decision', {
          approval_id: intakeCard.approval_id, decision: 'denied', user_action_id: action.current + '-deny' });
        setPreview(null); setIntakeCard(null);
      })}>拒绝本次读取</Button>
    </div>}
    {task && <div>
      <Alert type={task.status === 'awaiting_scope' || task.status === 'awaiting_review' ? 'success' : 'info'}
        message={task.status === 'awaiting_scope' ? '本机快照已建立，等待运行范围与费用授权' :
          task.status === 'awaiting_review' ? '候选修改已通过列出的原有测试，等待审阅' : `任务状态：${task.status}`}
        description={task.reason || (task.status === 'saved' ? '已按独立确认保存并逐文件核验。列出的测试通过不证明全部业务需求。' :
          task.status === 'publish_interrupted' ? '保存中断，可能已写入部分文件。先核实逐文件记录，再决定恢复。' : '原项目尚未写回。重启后不会自动重新调用模型。')} />
      <p>任务：{task.task_id}</p>
      {['awaiting_scope','needs_authorization','needs_clarification','budget_exhausted','verification_failed'].includes(task.status) &&
        <label>项目上下文模式 <Select aria-label="项目上下文模式" value={contextMode} disabled={busy}
          style={{ minWidth: 260 }} options={[{value:'repository',label:'Rom 项目上下文（静态索引）'},
            {value:'directory',label:'目录模式（按需读取）'}]} onChange={value => {
            setContextMode(value); setRunPreview(null); setApprovalCard(null); setScopeConfirmed(false); setCloud(false);
          }} /></label>}
      {task.context && <p>当前上下文模式：{task.context.mode === 'repository' ? '项目静态索引' : '目录'}；
        索引状态：{task.context.index.status}；解析 {task.context.index.parsed_files || 0} 个文件，
        重新核实后复用 {task.context.index.reused_files || 0} 个文件；
        已确认发送的唯一源字节：{task.context.unique_source_bytes}；
        未完整解析 {task.context.coverage.incomplete_files.length} 个文件，
        未静态确定 {task.context.coverage.unresolved_imports} 条导入关系。未知调用另保留，静态索引不代表已理解整个项目。</p>}
      {['needs_authorization', 'needs_clarification', 'budget_exhausted', 'verification_failed'].includes(task.status) && <div>
        <label>补充目标或回答澄清问题<Input.TextArea value={clarification} disabled={busy}
          onChange={event => { setClarification(event.target.value); setRunPreview(null); }} /></label>
        <Checkbox disabled={busy} checked={addBudget} onChange={event => { setAddBudget(event.target.checked); setRunPreview(null); }}>
          明确追加一份有限额度：20 次模型请求、40 次工具、30 分钟和最多 1 USD；原已用与未知费用保留
        </Checkbox>
        <Button disabled={!canRun || busy} onClick={() => perform(async () => {
          setRunPreview(null); setScopeConfirmed(false); setCloud(false); setReview(null); setApprovalCard(null);
          setRunPreview(await request('/' + encodeURIComponent(task.task_id) + '/resume-preview', {
            budget_increment: addBudget ? RENEWAL : {}, clarification, context_mode:contextMode })); runAction.current = crypto.randomUUID();
        })}>重新评估范围、累计预算和澄清</Button>
        <p>修改读取或写入文件、测试依据时，须重新选择并确认项目范围。旧授权不会随恢复复活。</p>
      </div>}
      <Button disabled={!canRun || busy || task.status !== 'awaiting_scope'} onClick={() => perform(async () => {
        setRunPreview(null); setScopeConfirmed(false); setCloud(false);
        const value = await request('/' + encodeURIComponent(task.task_id) + '/run-preview?context_mode=' + contextMode);
        setRunPreview(value); runAction.current = crypto.randomUUID();
      })}>查看运行范围和费用</Button>
      {runPreview && <div>
        <p>本次目标：{runPreview.goal}</p>
        <p>上下文：{runPreview.context_mode === 'repository' ? 'Rom 项目上下文：静态符号和文件关系，按需读取' : '目录模式：按需搜索和读取'}。
          初始不外发源码正文；项目缓存只复用已重新核实的静态事实，授权和测试结论不会跨任务复用。</p>
        {(runPreview.resume || runPreview.shared_budget) && <div>
          {runPreview.resume ? <p>这是新授权。追加费用上限 {(runPreview.budget_increment.cost_microunits / 1000000).toFixed(2)} USD。
            新累计上限包含过去消耗，计数不会重置。补充说明：{runPreview.clarification || '无'}。</p> :
            <p>关联任务继续使用根预算 {runPreview.root_account_id}。以下累计消耗保留，次数、费用和期限不从头计算。</p>}
          <ul>{Object.entries(runPreview.cumulative_spent).map(([dimension, value]) => <li key={dimension}>
            {dimension}：已用 {value.settled}，仍占用 {value.held}，原上限 {value.limit}，新上限 {runPreview.limits[dimension]}</li>)}</ul></div>}
        <ul>{runPreview.catalog.files.map(file => <li key={file.file_id}>{file.path}（{file.writable ? '工作副本可改' : '只读'}）</li>)}</ul>
        <p>模型：{runPreview.provider.model_id}；费用上限 {(runPreview.limits.cost_microunits / 1000000).toFixed(2)} USD。
          最多 {runPreview.limits.model_requests} 次模型请求、{runPreview.limits.tool_calls} 次工具调用、{runPreview.limits.elapsed_ms / 60000} 分钟。
          每次操作前都校验原项目，读取量也计入预算。仅支持已有测试恰好一个失败的标准库 Python 项目。</p>
        <p>测试沙箱禁止联网和创建子进程，每次测试前实测隔离边界；核验失败会停止，不能降级为普通进程执行。
          模型联网仅用于上述已确认提供方。{approvalCard ? `本张确认卡有效至 ${new Date(approvalCard.expires_at_ms).toLocaleString()}。` : ''}</p>
        <div><Checkbox checked={scopeConfirmed} disabled={busy} onChange={event => setScopeConfirmed(event.target.checked)}>
          确认上述修复目标、工作副本修改范围和费用上限</Checkbox></div>
        <div><Checkbox checked={cloud} disabled={busy} onChange={event => setCloud(event.target.checked)}>
          允许将上述文件、目标和测试结果发送给 DeepSeek；绝对路径及仅本机监测的文件不会外发</Checkbox></div>
        <Button disabled={busy || !approvalCard || !scopeConfirmed || !cloud || !runPreview.provider.credential_present || runPreview.backend.status !== 'candidate'}
          onClick={() => perform(async () => {
            const decision = await request('/' + encodeURIComponent(task.task_id) + '/approval-decision', {
              approval_id: approvalCard.approval_id, decision: 'approved', user_action_id: runAction.current + '-decision' });
            if (decision.event !== 'approval.decided') throw new Error('授权卡片已过期，请重新查看。');
            const value = await request('/' + encodeURIComponent(task.task_id) + (runPreview.resume ? '/resume' : '/run'), {
              preview_sha256: runPreview.preview_sha256, confirmed: scopeConfirmed, allow_cloud: cloud,
              context_mode: runPreview.context_mode,
              ...(runPreview.resume ? { budget_increment: runPreview.budget_increment, clarification: runPreview.clarification } : {}),
              user_action_id: runAction.current });
            setTask(value); setRunPreview(null); setScopeConfirmed(false); setCloud(false);
          })}>确认范围与费用并开始修复</Button>
      </div>}
      {['running', 'finalizing', 'cancelling'].includes(task.status) && <Button disabled={busy || task.status === 'cancelling'}
        onClick={() => perform(async () => setTask(await request('/' + encodeURIComponent(task.task_id) + '/cancel',
          { user_action_id: crypto.randomUUID() }))) }>停止本任务</Button>}
      {task.status === 'awaiting_review' && <Button disabled={busy} onClick={() => perform(async () => {
        setApprovalCard(null); setSaveConfirmed(false); setRunPreview(null);
        setReview(await request('/' + encodeURIComponent(task.task_id) + '/review')); saveAction.current = crypto.randomUUID();
      })}>查看候选差异并单独确认保存</Button>}
      {review && <div>
        <p>候选检查点：{review.checkpoint_id}。已通过列出的原有测试；保存只改以下已有业务文件。</p>
        {review.changes.map(change => <div key={change.file_id}><strong>{change.path}</strong><pre style={{ whiteSpace: 'pre-wrap' }}>{change.diff}</pre></div>)}
        <Checkbox disabled={busy} checked={saveConfirmed} onChange={event => setSaveConfirmed(event.target.checked)}>
          我已审阅具体差异，允许写回这些文件；保存时原项目变化则停止
        </Checkbox>
        <Button disabled={busy || !saveConfirmed || !approvalCard} onClick={() => perform(async () => {
          const decision = await request('/' + encodeURIComponent(task.task_id) + '/approval-decision', {
            approval_id: approvalCard.approval_id, decision: 'approved', user_action_id: saveAction.current + '-decision' });
          if (decision.event !== 'approval.decided') throw new Error('保存审批已过期，请重新审阅。');
          await request('/' + encodeURIComponent(task.task_id) + '/publish', { review_sha256: review.review_sha256,
            confirmed: saveConfirmed, user_action_id: saveAction.current });
          setTask(await request('/' + encodeURIComponent(task.task_id)));
        })}>按已审阅差异保存到原项目</Button>
        <Button disabled={busy || !approvalCard} onClick={() => perform(async () => {
          await request('/' + encodeURIComponent(task.task_id) + '/approval-decision', { approval_id: approvalCard.approval_id,
            decision: 'denied', user_action_id: saveAction.current + '-deny' }); setReview(null); setApprovalCard(null);
        })}>拒绝本次保存</Button>
      </div>}
      {['needs_verification', 'needs_authorization', 'publish_interrupted'].includes(task.status) && <Button disabled={busy}
        onClick={() => perform(async () => { setRecoveryConfirmed(false);
          setRecovery(await request('/' + encodeURIComponent(task.task_id) + '/recovery')); })}>核实中断与恢复事实</Button>}
      {recovery && <div>
        <p>本机执行清理：{recovery.cleanup_verified ? '已核实' : '尚未核实'}。旧动作不会自动重放。</p>
        <ul>{recovery.budget.operations.filter(op => ['unknown', 'dispatched', 'reserved'].includes(op.state)).map(op =>
          <li key={op.request_id}>{op.request_id}：{op.state}，仍占用预留预算</li>)}</ul>
        <ul>{recovery.runners.map(run => <li key={run.run_id}>{run.run_id}：{run.reason}</li>)}</ul>
        {recovery.orphan_receipts.map(receipt => <div key={receipt.request_id}>
          <p>孤立回执：{receipt.request_id}（{receipt.kind}）。尚未宣称历史完成。</p>
          {receipt.intake_adoption_available && <Button disabled={busy || !recoveryConfirmed} onClick={() => perform(async () => {
            await request('/' + encodeURIComponent(task.task_id) + '/adopt-intake', { request_id: receipt.request_id,
              receipt_sha256: receipt.receipt_sha256, confirmed: true, user_action_id: crypto.randomUUID() });
            setTask(await request('/' + encodeURIComponent(task.task_id)));
          })}>核对扫描回执并恢复范围确认，不重新读取</Button>}
          {receipt.edits.map(edit => <pre key={edit.file_id} style={{ whiteSpace: 'pre-wrap' }}>{edit.diff}</pre>)}
          <Button disabled={busy || !receipt.candidate_adoption_available || !recovery.cleanup_verified || !recoveryConfirmed}
            onClick={() => perform(async () => {
              await request('/' + encodeURIComponent(task.task_id) + '/adopt-patch', { request_id: receipt.request_id,
                receipt_sha256: receipt.receipt_sha256, confirmed: true, user_action_id: crypto.randomUUID() });
              setTask(await request('/' + encodeURIComponent(task.task_id)));
            })}>按显示差异采用孤立候选，原项目不写回</Button>
        </div>)}
        <Checkbox disabled={busy} checked={recoveryConfirmed} onChange={event => setRecoveryConfirmed(event.target.checked)}>
          允许清理已核实身份的模型进程，并按全部预留保守结算未知费用；这不会授权重新运行
        </Checkbox>
        <Button disabled={busy || !recoveryConfirmed} onClick={() => perform(async () => {
          await request('/' + encodeURIComponent(task.task_id) + '/reconcile', { recovery_sha256: recovery.recovery_sha256,
            confirmed: true, user_action_id: crypto.randomUUID() });
          setRecovery(await request('/' + encodeURIComponent(task.task_id) + '/recovery'));
          setTask(await request('/' + encodeURIComponent(task.task_id)));
        })}>清理并保守结算</Button>
        <Button disabled={busy || !recoveryConfirmed || !recovery.cleanup_verified }
          onClick={() => perform(async () => { await request('/' + encodeURIComponent(task.task_id) + '/adopt-review', {
            confirmed: true, user_action_id: crypto.randomUUID() }); setTask(await request('/' + encodeURIComponent(task.task_id))); })}>
          核对已入账候选并恢复审阅</Button>
      </div>}
      {task.status === 'publish_interrupted' && <Button disabled={busy} onClick={() => perform(async () => {
        const publication = await request('/' + encodeURIComponent(task.task_id) + '/publication');
        const id = publication.publication_id;
        setRestorePlan(await request('/' + encodeURIComponent(task.task_id) + '/restore-preview/' + encodeURIComponent(id)));
        setRestoreConfirmed(false); setRestoreCard(null);
      })}>查看逐文件记录与备份恢复条件</Button>}
      {restorePlan && <div><ul>{restorePlan.files.map(file => <li key={file.path}>{file.path}：{file.state}</li>)}</ul>
        <p>只恢复仍匹配原文或本任务写后哈希的文件。任何外部新内容都会阻止整批恢复；未知预留按全额结算。</p>
        <Checkbox disabled={busy} checked={restoreConfirmed} onChange={event => setRestoreConfirmed(event.target.checked)}>确认恢复本任务备份及原修改时间</Checkbox>
        <Button disabled={busy || !restoreConfirmed || !restoreCard} onClick={() => perform(async () => {
          const decision = await request('/' + encodeURIComponent(task.task_id) + '/approval-decision', {
            approval_id: restoreCard.approval_id, decision: 'approved', user_action_id: crypto.randomUUID() });
          if (decision.event !== 'approval.decided') throw new Error('恢复确认已过期，请重新查看。');
          await request('/' + encodeURIComponent(task.task_id) + '/restore', { publication_id: restorePlan.publication_id,
            restore_sha256: restorePlan.restore_sha256, confirmed: true, user_action_id: crypto.randomUUID() });
          setRestorePlan(null); setTask(await request('/' + encodeURIComponent(task.task_id)));
        })}>按核实条件恢复备份</Button></div>}
      <Button disabled={busy} onClick={() => perform(async () => setMetrics(await request('/' + encodeURIComponent(task.task_id) + '/approval-metrics')))}>查看审批统计</Button>
      {metrics && <ul>{Object.entries(metrics.groups).map(([origin, group]) => <li key={origin}>{origin}：批准 {group.approved}，拒绝 {group.denied}，过期 {group.expired}；
        批准率 {group.approval_rate === null ? 'N/A' : `${(group.approval_rate * 100).toFixed(1)}%`}，耗时 p50 {group.p50_ms === null ? 'N/A' : `${group.p50_ms} ms`}。
        事故 {group.incident_count}，撤销 {group.revoked}；耗时 p95 {group.p95_ms === null ? 'N/A' : `${group.p95_ms} ms`}。
        {group.review_required ? '有事故且无拒绝记录，需要人工复核。' : ''}</li>)}</ul>}
      {metrics?.approved_cards?.length > 0 && <div>
        <label>关联已批准的审批 <select aria-label="事故关联审批" value={incidentApproval}
          onChange={event => setIncidentApproval(event.target.value)}>
          <option value="">请选择</option>{metrics.approved_cards.map(card => <option key={card.approval_id}
            value={card.approval_id}>{card.kind} · {card.origin} · {card.approval_id}</option>)}
        </select></label>
        <Input.TextArea aria-label="人工事故说明" value={incidentReason} maxLength={2000}
          onChange={event => setIncidentReason(event.target.value)} placeholder="记录这次批准之后发生的问题" />
        <Button disabled={busy || !incidentApproval || !incidentReason.trim()} onClick={() => perform(async () => {
          await request('/' + encodeURIComponent(task.task_id) + '/approval-incident', {
            approval_id: incidentApproval, reason: incidentReason.trim(), user_action_id: crypto.randomUUID() });
          setIncidentReason(''); setMetrics(await request('/' + encodeURIComponent(task.task_id) + '/approval-metrics'));
        })}>记录人工事故</Button>
      </div>}
      <Checkbox disabled={busy} checked={privateExport} onChange={event => setPrivateExport(event.target.checked)}>证据导出包含私密源码、目标及完整载荷</Checkbox>
      <Button disabled={busy} onClick={() => perform(async () => {
        const value = await request('/' + encodeURIComponent(task.task_id) + '/evidence-bundle', { include_private: privateExport });
        const blob = new Blob([JSON.stringify(value.bundle, null, 2)], { type: 'application/json' });
        const url = URL.createObjectURL(blob); const link = document.createElement('a'); link.href = url;
        link.download = `rom-evidence-${task.task_id}.json`; link.click(); setTimeout(() => URL.revokeObjectURL(url), 1000);
      })}>导出可离线核验的证据包</Button>
      <p>离线校验可检查包内一致性；私密载荷默认扣留，不宣称证明全部行为或第三方真实性。</p>
    </div>}
    {error && <Alert type="error" message={error} />}
  </details>;
}
