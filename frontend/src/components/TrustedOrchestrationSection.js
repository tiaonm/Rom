import React, { useEffect, useRef, useState } from 'react';
import { Button, Input, Select, Tag, message } from 'antd';
import { CheckCircleOutlined, ClockCircleOutlined, CloseCircleOutlined, PlayCircleOutlined, SafetyCertificateOutlined } from '@ant-design/icons';
import './TrustedOrchestrationSection.css';
import PlannerCandidateSection from './PlannerCandidateSection';
import PdfOrganizerPanel, { FileMoveList } from './PdfOrganizerPanel';

const API_ROOT = 'http://localhost:32684/api/v2';
const PHASE_LABELS = {
  paused: '已暂停', queued: '排队中', planning: '规划中', preflight: '预演中', awaiting_approval: '等待审批',
  executing: '执行中', verifying: '验证中', completed: '已完成', failed: '失败', cancelled: '已取消',
  awaiting_acceptance: '等待验收', timed_out: '已超时',
  stale_contract: '契约已变更', budget_exhausted: '运行预算已用尽', attention_required: '需要人工处理',
};
const ACTION_LABELS = {
  run_worker: '等待后台 Worker 自动领取任务',
  wait_worker: 'Worker 正在处理，请稍后刷新',
  approve_or_deny: '核对风险和范围后，批准或拒绝本次操作',
  resume: '请先恢复任务', advance: '刷新并推进', approve: '检查并审批', inspect_evidence: '查看证据', none: '无需操作',
  rebuild_plan_for_contract_change: '任务锚点已更新，请基于新契约重建计划',
  rebuild_plan_for_policy_change: '执行规则已更新，请重建计划',
  restore_contract_service: '契约服务不可用，请检查后端',
  cancel_or_review: '请取消任务或人工复核', inspect_projection: '请检查任务投影',
  confirm_result: '请核对证据并确认任务结果',
};
// 这些阶段代表安全闭锁，前端不能用“继续推进”伪装成可恢复操作。
const BLOCKED_PHASES = new Set(['stale_contract', 'budget_exhausted', 'attention_required', 'failed', 'cancelled']);
const STEP_LABELS = { preflight: '安全预演', execute: '真实执行', verify: '独立验证' };
const STATUS_LABELS = {
  pending: '尚未开始', ready: '准备就绪', running: '执行中', succeeded: '已验证',
  failed: '失败', cancelled: '已取消', timed_out: '已超时', blocked: '等待处理',
};

async function request(path, options) {
  const response = await fetch(`${API_ROOT}${path}`, options);
  const payload = await response.json().catch(() => ({}));
  if (!response.ok) {
    const error = new Error(payload.detail || payload.message || `请求失败 (${response.status})`);
    error.status = response.status;
    throw error;
  }
  return payload.data;
}
const idempotencyKey = (prefix) => `${prefix}-${Date.now()}-${Math.random().toString(16).slice(2)}`;

export default function TrustedOrchestrationSection({ taskId, isConnected, mode = 'simple', onSnapshotChange, onTaskCreated }) {
  const [snapshot, setSnapshot] = useState(null);
  const [templateId, setTemplateId] = useState('file.organize');
  const [recoveryError, setRecoveryError] = useState('');
  const recoveryAttempt = useRef(null);
  // 网络失败时保留请求版本和幂等键，重试不能创建第二套计划。
  const startAttempt = useRef(null);
  // 异步请求返回时再次检查任务身份，防止切换任务后显示旧任务的审批内容。
  const currentTaskId = useRef(taskId);
  currentTaskId.current = taskId;
  const [applicationId, setApplicationId] = useState('');
  const [argumentsText, setArgumentsText] = useState('');
  const [rootPath, setRootPath] = useState('');
  const [movesText, setMovesText] = useState('[\n  {"source": "report.txt", "destination": "archive/report.txt"}\n]');
  const [busy, setBusy] = useState(false);
  const pollSequence = useRef(0);
  const [applications, setApplications] = useState([]);
  const [applicationsLoading, setApplicationsLoading] = useState(false);
  const [applicationsError, setApplicationsError] = useState('');
  const applicationLoad = useRef(0);
  const selectedApplication = applications.find((app) => app.application_id === applicationId);
  const refreshApplications = async () => {
    const attempt = ++applicationLoad.current;
    setApplicationsLoading(true); setApplicationsError('');
    try {
      const response = await fetch('http://localhost:32684/api/v2/system/applications');
      const payload = await response.json();
      if (!response.ok || !Array.isArray(payload.data)) throw new Error('软件索引读取失败，请检查服务连接');
      if (attempt === applicationLoad.current) setApplications(payload.data);
    } catch (error) {
      if (attempt === applicationLoad.current) { setApplications([]); setApplicationsError(error.message); }
    } finally { if (attempt === applicationLoad.current) setApplicationsLoading(false); }
  };
  useEffect(() => {
    if (isConnected) void refreshApplications();
    else setApplications([]);
    return () => { applicationLoad.current += 1; };
  }, [isConnected]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    // 操作范围属于当前任务；切换任务后不能沿用上一任务的应用、路径或重试票据。
    setApplicationId(''); setArgumentsText(''); setRootPath(''); setMovesText('[]');
    startAttempt.current = null;
    recoveryAttempt.current = null; setRecoveryError('');
  }, [taskId]);

  const publishSnapshot = (value, requestedTaskId = taskId) => {
    if (currentTaskId.current !== requestedTaskId) return;
    setSnapshot(value); onSnapshotChange?.(value);
    if (value) window.dispatchEvent(new CustomEvent('astra:task-state', { detail: {
      taskId: value.task_id, status: value.task_status, version: value.task_version,
    } }));
  };
  const load = async (selectedTaskId = taskId) => {
    if (!selectedTaskId || !isConnected) return publishSnapshot(null);
    try { publishSnapshot(await request(`/tasks/${selectedTaskId}/orchestration`), selectedTaskId); }
    catch (error) {
      // 普通任务没有可信编排规格是正常情况，不将 404 显示成系统故障。
      publishSnapshot(null, selectedTaskId);
      if (error.status !== 404) message.error(error.message);
    }
  };
  useEffect(() => {
    publishSnapshot(null);
    void load();
  }, [taskId, isConnected]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    if (!taskId || !isConnected) return undefined;
    let stopped = false;
    let timer;
    const sequence = ++pollSequence.current;
    const poll = async () => {
      try {
        // 只读轮询，不发 advance；后台独立推进，即使页面关闭任务也继续运行。
        const value = await request(`/tasks/${taskId}/orchestration`);
        if (!stopped && sequence === pollSequence.current) publishSnapshot(value, taskId);
      } catch { /* 短暂断线或尚无编排，下一轮恢复；不反复弹出 Toast。 */ }
      if (!stopped) timer = setTimeout(poll, 2000);
    };
    timer = setTimeout(poll, 2000);
    return () => { stopped = true; clearTimeout(timer); };
  }, [taskId, isConnected]); // eslint-disable-line react-hooks/exhaustive-deps

  const start = async (candidate = null) => {
    if (!taskId || !isConnected) return message.warning('请先选择任务并连接后端');
    let intent;
    try {
      intent = candidate ? candidate.plan.intent : templateId === 'application.launch'
        ? { application_id: applicationId.trim(), arguments: argumentsText.split('\n').map((item) => item.trim()).filter(Boolean) }
        : { root_path: rootPath.trim(), moves: JSON.parse(movesText) };
    } catch { return message.error('移动计划必须是有效 JSON 数组'); }
    setBusy(true);
    try {
      if (candidate && candidate.task_id !== taskId) throw new Error('候选任务不匹配，请重新生成');
      const chosenTemplate = candidate?.plan.template_id || templateId;
      if (chosenTemplate === 'application.launch' && !applications.some((app) =>
        app.application_id === intent.application_id && app.whitelisted)) {
        throw new Error('所选软件尚未有效授信，请到资源中心核对授权；扫描不会自动授信');
      }
      const signature = JSON.stringify({ taskId, chosenTemplate, intent, version: candidate?.task_version });
      if (startAttempt.current?.signature !== signature) {
        const task = await request(`/tasks/${taskId}`);
        if (candidate && candidate.task_version !== task.version) throw new Error('任务已变化，请重新生成候选');
        startAttempt.current = { signature, key: idempotencyKey('orchestration-start'), version: task.version };
      }
      const data = await request(`/tasks/${taskId}/orchestration`, {
        method: 'POST', headers: { 'Content-Type': 'application/json', 'Idempotency-Key': startAttempt.current.key },
        body: JSON.stringify({ expected_version: startAttempt.current.version, template_id: chosenTemplate, intent, max_runtime_seconds: candidate?.plan.max_runtime_seconds || 600 }),
      });
      publishSnapshot(data);
      message.success('当前任务已生成计划，安全预演已进入隔离队列');
    } catch (error) { message.error(error.message); } finally { setBusy(false); }
  };

  const advance = async () => {
    if (!snapshot?.task_id) return;
    setBusy(true);
    try {
      publishSnapshot(await request(`/tasks/${snapshot.task_id}/orchestration/advance`, { method: 'POST' }));
      message.success('执行状态已推进');
    } catch (error) { message.error(error.message); } finally { setBusy(false); }
  };

  const approve = async () => {
    if (!snapshot?.pending_approval) return;
    setBusy(true);
    try {
      publishSnapshot(await request(`/tasks/${snapshot.task_id}/orchestration/approve`, {
        method: 'POST', headers: { 'Content-Type': 'application/json', 'Idempotency-Key': idempotencyKey('orchestration-approve') },
        body: JSON.stringify({ reason: '用户在可信执行页面确认精确参数与资源范围' }),
      }));
      message.success('一次性授权已消费，真实执行已进入隔离队列');
    } catch (error) { message.error(error.message); } finally { setBusy(false); }
  };

  const deny = async () => {
    if (!snapshot?.pending_approval) return;
    setBusy(true);
    try {
      publishSnapshot(await request(`/tasks/${snapshot.task_id}/orchestration/deny`, {
        method: 'POST', headers: { 'Content-Type': 'application/json', 'Idempotency-Key': idempotencyKey('orchestration-deny') },
        body: JSON.stringify({ reason: '用户在精确审批边界拒绝本次操作' }),
      }));
      message.info('已拒绝本次操作，任务未执行');
    } catch (error) { message.error(error.message); } finally { setBusy(false); }
  };

  const acceptResult = async () => {
    if (!snapshot?.acceptance?.ready) return;
    setBusy(true);
    try {
      publishSnapshot(await request(`/tasks/${snapshot.task_id}/acceptance`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'Idempotency-Key': idempotencyKey('task-acceptance') },
        body: JSON.stringify({ expected_task_version: snapshot.task_version }),
      }));
      message.success('任务结果已按锚点契约验收');
    } catch (error) { message.error(error.message); } finally { setBusy(false); }
  };

  const recoverFiles = async () => {
    if (!snapshot || currentTaskId.current !== snapshot.task_id) return;
    const selected = snapshot.task_id;
    recoveryAttempt.current ||= idempotencyKey('file-recovery');
    setBusy(true); setRecoveryError('');
    try {
      const data = await request(`/tasks/${selected}/file-recovery`, {
        method: 'POST', headers: { 'Content-Type': 'application/json', 'Idempotency-Key': recoveryAttempt.current },
        body: JSON.stringify({ expected_version: snapshot.task_version }),
      });
      if (currentTaskId.current === selected) await onTaskCreated?.(data.task_id, '恢复文件到原位置');
      message.info('恢复方案已创建；核对预演后仍需独立审批');
    } catch (error) { if (currentTaskId.current === selected) setRecoveryError(error.message); }
    finally { setBusy(false); }
  };

  return <section className="trusted-orchestration">
    <header><div><SafetyCertificateOutlined /><span><b>可信执行</b><small>预演、审批、隔离执行和独立验证</small></span></div>{snapshot && <Tag>{PHASE_LABELS[snapshot.phase] || snapshot.phase}</Tag>}</header>
    {!snapshot ? <div className="trusted-orchestration__form">
      <div className="trusted-intro"><b>为当前任务生成执行计划</b><span>沿用当前任务目标；真实操作前会停在审批边界。</span></div>
      <label><span>任务类型</span><Select value={templateId} onChange={setTemplateId} options={[{ value: 'application.launch', label: '启动应用' }, { value: 'file.organize', label: '整理文件' }]} /></label>
      {templateId === 'application.launch' ? <>
        <label><span>选择已扫描的软件</span><Select showSearch allowClear
          value={applicationId || undefined} onChange={(value) => setApplicationId(value || '')}
          loading={applicationsLoading} optionFilterProp="label" placeholder="搜索软件名称，无需手填应用标识"
          options={applications.filter((app) => app.application_id).map((app) => ({
            value: app.application_id, label: `${app.name} · ${app.whitelisted ? '已授权' : '待授权'}`,
          }))} /></label>
        <Button loading={applicationsLoading} disabled={!isConnected} onClick={refreshApplications}>刷新软件列表</Button>
        {applicationsError && <small role="alert">{applicationsError}</small>}
        {!applicationsLoading && !applicationsError && applications.length === 0 && <small>尚无软件索引，请先在资源中心扫描软件，再刷新列表。</small>}
        {selectedApplication && <div><Tag color={selectedApplication.whitelisted ? 'green' : 'orange'}>
          {selectedApplication.whitelisted ? '已有持久授权，执行前仍需精确审批' : '已发现，尚未有效授权，请到资源中心核对'}
        </Tag><small style={{ display: 'block', overflowWrap: 'anywhere' }}>{selectedApplication.path}</small></div>}
        {mode === 'expert' && <label><span>启动参数</span><Input.TextArea value={argumentsText} onChange={(event) => setArgumentsText(event.target.value)} placeholder="每行一项（可以留空）" autoSize /></label>}
      </> : mode === 'simple' ? <PdfOrganizerPanel key={taskId} taskId={taskId} isConnected={isConnected} request={request} onConfirmed={publishSnapshot} /> : <>
        <label><span>整理目录</span><Input value={rootPath} onChange={(event) => setRootPath(event.target.value)} placeholder="选择或填写绝对目录" /></label>
        <label><span>{mode === 'expert' ? '移动计划 JSON' : '文件移动清单'}</span><Input.TextArea value={movesText} onChange={(event) => setMovesText(event.target.value)} autoSize={{ minRows: 4, maxRows: 8 }} /></label>
      </>}
      {(templateId === 'application.launch' || mode === 'expert') && <><Button type="primary" icon={<PlayCircleOutlined />} loading={busy} onClick={() => start()}>按填写范围直接安全预演</Button>
      <PlannerCandidateSection taskId={taskId} disabled={busy || !isConnected || (templateId === 'application.launch' && !!argumentsText.trim())}
        request={request} onConfirm={start} scope={templateId === 'application.launch'
          ? { application_id: applicationId.trim() }
          : { root_path: rootPath.trim(), moves: parseMoves(movesText) }} /></>}
    </div> : <div className="trusted-orchestration__status">
      <div className="execution-summary"><span>当前阶段</span><b>{PHASE_LABELS[snapshot.phase] || snapshot.phase}</b><small>下一步：{ACTION_LABELS[snapshot.next_action] || snapshot.next_action}</small></div>
      {snapshot.runtime && <div role="status"><small>{snapshot.runtime.enabled
        ? '后台自动推进已开启 · 审批与验收仍需你确认'
        : '后台自动 Worker 未开启，请检查运行配置'}{snapshot.runtime.last_error ? ' · 本轮推进遇到问题，后台将重试' : ''}</small></div>}
      {snapshot.contract_binding && <div className={`execution-binding ${snapshot.contract_binding.valid ? '' : 'execution-binding--stale'}`}>
        <SafetyCertificateOutlined /><span><b>{snapshot.contract_binding.mode === 'anchor' ? `已绑定任务锚点 v${snapshot.contract_binding.anchor_version}` : '无锚点受限模式'}</b>
          <small>{snapshot.contract_binding.valid ? '契约与执行规则未变更' : '旧计划和旧审批已停止生效'}</small>
          {mode === 'expert' && <code>{snapshot.contract_binding.policy_version} · {snapshot.contract_binding.rules_hash?.slice(0, 12)}</code>}
        </span>
      </div>}
      <div className="execution-timeline">{snapshot.steps.map((step, index) => <div key={step.step_id} className={`execution-step execution-step--${step.status}`}>
        <i>{stepIcon(step.status, index + 1)}</i><span><b>{stepLabel(step.kind, index)}</b><small>{STATUS_LABELS[step.status] || step.status}</small></span>
        {mode === 'expert' && <code>{step.step_id.slice(0, 8)}</code>}
      </div>)}</div>
      <div className="execution-budget"><span>{snapshot.steps.length}/{snapshot.budget.max_steps} 个步骤</span><span>最长 {snapshot.budget.max_runtime_seconds} 秒</span><span>不自动重规划</span></div>
      {snapshot.report_result && <div className="pdf-organizer" aria-label="对话报告结果">
        <b>{snapshot.report_result.dry_run ? '本机只读预演（尚未生成最终报告）' : '本机只读报告'}</b>
        <small>以下是受控读取的来源与技术结果，不是云端模型对全文的理解。</small>
        <span>已读取 {snapshot.report_result.sources?.length || 0} 个文件 · {snapshot.report_result.bytes_read || 0} 字节</span>
        <pre style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere', maxHeight: 320, overflowY: 'auto' }}>{snapshot.report_result.artifact?.content || snapshot.report_result.sources?.map(source => `${source.path}\n${source.excerpt}`).join('\n\n') || '报告正文不可用'}</pre>
        <details><summary>来源哈希与技术证据</summary><pre style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere', maxHeight: 240, overflowY: 'auto' }}>{JSON.stringify(snapshot.report_result, null, 2)}</pre></details>
      </div>}
      {snapshot.intent?.organizer_metadata && <div className="pdf-organizer">
        <b>{snapshot.phase === 'completed' ? '已完成本次确认的移动范围' : '本次确认的文件范围'}</b>
        <span>{snapshot.intent.root_path}</span>
        <small>{snapshot.intent.organizer_metadata.description}</small>
        <small>确认移动 {snapshot.intent.moves.length} 个；保持原位 {snapshot.intent.organizer_metadata.rows.filter(r => r.status === 'skipped').length} 个。跳过项不算已整理。</small>
        <FileMoveList rows={snapshot.intent.organizer_metadata.rows} completed={['completed', 'awaiting_acceptance'].includes(snapshot.phase) && snapshot.acceptance?.evidence_available !== false} />
        {snapshot.phase === 'completed' && <Button loading={busy} disabled={!onTaskCreated} onClick={recoverFiles}>生成恢复到原位置的方案（需重新审批）</Button>}
        {recoveryError && <p role="alert">{recoveryError}</p>}
        {['failed', 'cancelled', 'timed_out'].includes(snapshot.phase) && <p role="alert">没有宣称整批完成。请核对原目录与年月目录；失败执行可能已自动回滚，仍不确定的文件请人工处理，不要直接重复移动。</p>}
      </div>}
      {snapshot.pending_approval && snapshot.phase === 'awaiting_approval' && <div className="trusted-orchestration__approval">
        <b>需要你的精确授权</b><p>请确认本次操作的风险与资源范围。授权仅能消费一次。</p>
        <dl><div><dt>风险</dt><dd>{snapshot.pending_approval.risk_level}</dd></div><div><dt>范围</dt><dd>{snapshot.pending_approval.resource_scope.join(', ')}</dd></div>{mode === 'expert' && <div><dt>参数哈希</dt><dd>{snapshot.pending_approval.parameter_hash}</dd></div>}</dl>
        <div className="approval-actions"><Button loading={busy} onClick={deny}>拒绝本次操作</Button><Button danger loading={busy} onClick={approve}>确认并执行一次</Button></div>
      </div>}
      {snapshot.acceptance?.checks?.length > 0 && <div className="task-acceptance">
        <div className="task-acceptance__title"><span><b>任务验收与证据</b><small>判断任务是否完成，不授予任何执行权限</small></span><Tag>{snapshot.acceptance.status === 'passed' ? '已通过' : snapshot.acceptance.ready ? '待确认' : '收集中'}</Tag></div>
        <div className="task-acceptance__checks">{snapshot.acceptance.checks.map((check) => <div key={check.check_id} className={`task-acceptance__check task-acceptance__check--${check.status}`}>
          {check.status === 'passed' && check.evidence_available !== false ? <CheckCircleOutlined /> : <ClockCircleOutlined />}
          <span><b>{check.label}</b><small>{check.source === 'machine' ? `机器证据 ${check.evidence_refs.length} 项` : check.status === 'passed' ? '用户已确认' : '需要用户根据实际结果确认'}</small></span>
        </div>)}</div>
        {snapshot.phase === 'awaiting_acceptance' && <Button type="primary" loading={busy} onClick={acceptResult}>确认任务结果符合契约</Button>}
        {snapshot.acceptance.limitations?.map((item) => <small className="task-acceptance__limitation" key={item}>{item}</small>)}
      </div>}
      {BLOCKED_PHASES.has(snapshot.phase) && <div className="execution-blocked"><CloseCircleOutlined /><span><b>执行已安全停止</b><small>{ACTION_LABELS[snapshot.next_action] || snapshot.next_action}</small></span></div>}
      {snapshot.jobs?.filter(job => job.last_error_code).map(job => <p role="alert" key={job.job_id}>
        {job.last_error_code === 'NO_RETRY_SOURCE_CHANGED' ? '预演之后资料已变化，旧审批不能用于新资料。请重新提出任务，核对新的预演结果。' : `执行停止原因：${job.last_error_code}`}
      </p>)}
      {!snapshot.runtime?.enabled && !snapshot.pending_approval && !['completed', 'awaiting_acceptance'].includes(snapshot.phase) && !BLOCKED_PHASES.has(snapshot.phase) && <Button loading={busy} onClick={advance}>手动重试推进</Button>}
      {snapshot.verifications.length > 0 && <div className="trusted-orchestration__evidence"><CheckCircleOutlined /><span><b>{snapshot.acceptance?.evidence_available === false ? '历史验证已保存，部分证据不可用' : '已生成证据'}</b><small>{snapshot.verifications.length} 项验证 · 最新判定 {snapshot.verifications.at(-1).verdict}</small></span></div>}
    </div>}
  </section>;
}

function stepIcon(status, ordinal) {
  if (status === 'succeeded') return <CheckCircleOutlined />;
  if (['failed', 'cancelled', 'timed_out'].includes(status)) return <CloseCircleOutlined />;
  if (status === 'running') return <ClockCircleOutlined />;
  return ordinal;
}

function parseMoves(text) {
  try { return JSON.parse(text); } catch { return []; }
}

function stepLabel(kind, index) {
  if (kind?.endsWith('.preflight')) return '安全预演';
  if (kind?.endsWith('.execute')) return '真实执行与验证';
  return STEP_LABELS[kind] || kind || `步骤 ${index + 1}`;
}
