import React, { useEffect, useState } from 'react';
import { Alert, Button, Checkbox, Input, Tag } from 'antd';

const STORAGE = 'xing-shu:capability-candidate';
function saved() {
  try { return JSON.parse(localStorage.getItem(STORAGE)) || {}; } catch { return {}; }
}

/** 模型建议与执行审批分离；刷新只读取账本，不自动再次调用模型。 */
export default function CapabilityCandidateSection({ goal, getActions, consent, active, sourceTask, call, onStarted }) {
  const [context, setContext] = useState(saved);
  const [candidate, setCandidate] = useState(null);
  const [allowCloud, setAllowCloud] = useState(false);
  const [allowModel, setAllowModel] = useState(false);
  const [feedback, setFeedback] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const continuation = sourceTask && ['failed', 'cancelled'].includes(sourceTask.task_status);
  function remember(value) { setContext(value); localStorage.setItem(STORAGE, JSON.stringify(value)); }
  async function refresh() {
    if (!context.taskId) return;
    try { setCandidate(await call(`/tasks/${context.taskId}/capability-candidates/latest`)); }
    catch (failure) { setError(failure.message); }
  }
  useEffect(() => { refresh(); }, [context.taskId]); // 仅恢复服务器已有候选，不调用模型。
  useEffect(() => {
    if (continuation && sourceTask.task_id !== context.taskId) {
      setCandidate(null);
      remember({ taskId: sourceTask.task_id });
    }
  }, [continuation, sourceTask?.task_id]);
  async function propose() {
    setBusy(true); setError('');
    try {
      let current = { ...context };
      let actions = null;
      if (continuation) {
        if (current.taskId !== sourceTask.task_id) current = { taskId: sourceTask.task_id };
      } else {
        actions = getActions();
        const signature = JSON.stringify({ goal, actions });
        if (current.signature !== signature) current = { signature, createKey: crypto.randomUUID() };
        // 创建键在发请求前保存；响应丢失后恢复不会产生第二个规划容器。
        remember(current);
        if (!current.taskId) {
          const created = await call('/tasks', { goal }, current.createKey);
          current.taskId = created.task.task_id;
        }
      }
      current.requestKey ||= crypto.randomUUID();
      remember(current);
      const result = await call(`/tasks/${current.taskId}/capability-candidates`,
        { actions, feedback, allow_model: allowModel, allow_cloud: allowCloud }, current.requestKey);
      setCandidate(result);
      if (result.status !== 'requested') remember({ ...current, requestKey: null });
      setAllowModel(false); setAllowCloud(false);
    } catch (failure) { setError(failure.message); } finally { setBusy(false); }
  }
  async function confirm() {
    setBusy(true); setError('');
    try {
      const result = await call(`/tasks/${context.taskId}/capability-candidates/${encodeURIComponent(candidate.request_key)}/confirm`, {});
      onStarted(result);
    } catch (failure) { setError(failure.message); } finally { setBusy(false); }
  }
  return <div style={{ display: 'grid', gap: 8, padding: 12, border: '1px solid #d5dfec', borderRadius: 8 }}>
    <strong>模型候选与受控续作</strong>
    <small>模型只选择上面已配置的能力，不修改精确参数。失败或取消后，从原计划未完成项提出续作；整条任务链最多调用 3 次。</small>
    {continuation && <Alert type="info" message="将基于当前终止任务提出关联续作，不重做已完成项" />}
    <Input.TextArea value={feedback} maxLength={1000} disabled={busy || active} placeholder="补充目标或失败后的反馈（可选，不可用来扩展资源权限）" onChange={(e) => setFeedback(e.target.value)} />
    <Checkbox checked={allowModel} disabled={busy || active} onChange={(e) => setAllowModel(e.target.checked)}>允许本次调用配置的模型</Checkbox>
    <Checkbox checked={allowCloud} disabled={busy || active} onChange={(e) => setAllowCloud(e.target.checked)}>若使用 DeepSeek，允许本次外发目标、反馈、能力名称和执行状态（不发送文件正文或精确路径参数）</Checkbox>
    <Button loading={busy} disabled={active || !allowModel || (!continuation && (!consent || !goal.trim()))} onClick={propose}>{continuation ? '提出受控续作建议' : '生成模型候选计划'}</Button>
    <Button disabled={busy || !context.taskId} onClick={refresh}>读取已保存候选（不调用模型）</Button>
    {error && <Alert type="error" message={error} />}
    {candidate && <>
      <Tag>{candidate.status} · 已用 {candidate.attempts_used ?? '—'} / 3 次</Tag>
      {candidate.status === 'requested' && <Button disabled={busy || active} onClick={() => remember({ ...context, requestKey: null })}>放弃未明请求的重放，下次使用新调用额度</Button>}
      <p>{candidate.explanation || '请求已登记；若进程中断，系统不会用相同请求键再次调用模型。'}</p>
      {candidate.actions && <details open><summary>确认前检查候选顺序与精确参数</summary><pre style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{JSON.stringify(candidate.actions, null, 2)}</pre></details>}
      <Button disabled={busy || active || candidate.status !== 'candidate'} onClick={confirm}>确认此候选，创建关联任务并开始预演</Button>
      <small>该确认不批准真实操作；新任务仍逐项审批。不会自动继承记忆，含任务锚点的来源暂须人工处理。</small>
    </>}
  </div>;
}
