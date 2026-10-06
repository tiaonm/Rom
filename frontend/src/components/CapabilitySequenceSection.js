import React, { useEffect, useRef, useState } from 'react';
import { Alert, Button, Checkbox, Input, Select, Tag } from 'antd';
import CapabilityCandidateSection from './CapabilityCandidateSection';

const API = 'http://localhost:32684/api/v2';
const OPTIONS = [
  { value: 'materials.digest', label: '资料汇总' }, { value: 'project.inspect', label: '项目只读分析' },
  { value: 'application.launch', label: '已授信应用启动' }, { value: 'file.organize', label: '文件整理' },
];
const fresh = () => ({ tool: 'materials.digest', root: '', application: '', moves: '' });
const terminal = new Set(['succeeded', 'failed', 'cancelled', 'timed_out']);

/** 一个 Task 中组合已有能力；审批绑定当前 ID，不把旧点击应用到下一步骤。 */
export default function CapabilitySequenceSection() {
  const [goal, setGoal] = useState('');
  const [actions, setActions] = useState([fresh()]);
  const [consent, setConsent] = useState(false);
  const [taskId, setTaskId] = useState(() => localStorage.getItem('xing-shu:sequence-task') || '');
  const [restore, setRestore] = useState('');
  const [state, setState] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const requestKey = useRef(null);
  async function call(path, body, key) {
    const response = await fetch(API + path, { method: body === undefined ? 'GET' : 'POST',
      headers: { 'Content-Type': 'application/json', ...(key ? { 'Idempotency-Key': key } : {}) },
      ...(body === undefined ? {} : { body: JSON.stringify(body) }) });
    const result = await response.json();
    if (!response.ok) throw new Error(typeof result.detail === 'string' ? result.detail : result.message || '任务请求失败');
    return result.data;
  }
  useEffect(() => {
    if (!taskId) return undefined;
    let stopped = false; let timer;
    async function refresh() {
      try {
        const result = await call('/tasks/' + encodeURIComponent(taskId) + '/orchestration');
        if (stopped) return;
        if (result.template_id !== 'capability.sequence') throw new Error('不是组合任务');
        setState(result); localStorage.setItem('xing-shu:sequence-task', taskId);
        if (!terminal.has(result.task_status)) timer = setTimeout(refresh, 2000);
      } catch (failure) { if (!stopped) setError(failure.message); }
    }
    refresh(); return () => { stopped = true; clearTimeout(timer); };
  }, [taskId]);
  function edit(index, field, value) {
    setActions(actions.map((a, i) => i === index ? { ...a, [field]: value } : a));
    setConsent(false); requestKey.current = null;
  }
  // 手动执行和模型候选共享同一份用户确认参数，避免两个入口的资源范围漂移。
  function normalizedActions() {
      return actions.map((a) => {
        let intent;
        if (a.tool === 'application.launch') intent = { application_id: a.application.trim(), arguments: [] };
        else if (a.tool === 'file.organize') intent = { root_path: a.root.trim(), moves: a.moves.split('\n').filter((line) => line.trim()).map((line) => {
          const parts = line.split('|'); if (parts.length !== 2 || parts.some((p) => !p.trim())) throw new Error('每行移动填写：源相对路径 | 目标相对路径');
          return { source: parts[0].trim(), destination: parts[1].trim() };
        }) };
        else intent = { root_path: a.root.trim(), allow_read: consent };
        return { tool_id: a.tool, intent };
      });
  }
  async function start() {
    setBusy(true); setError('');
    try {
      const normalized = normalizedActions();
      requestKey.current ||= crypto.randomUUID();
      const result = await call('/orchestrations', { goal, template_id: 'capability.sequence',
        intent: { actions: normalized }, max_runtime_seconds: 900 }, requestKey.current);
      setTaskId(result.task_id); setState(result);
    } catch (failure) { setError(failure.message); } finally { setBusy(false); }
  }
  async function act(command) {
    setBusy(true); setError('');
    try {
      const approval = state.pending_approval?.approval_id;
      const body = ['approve', 'deny'].includes(command) ? { expected_approval_id: approval } : {};
      setState(await call('/tasks/' + taskId + '/orchestration/' + command, body,
        'seq-' + command + '-' + (approval || taskId)));
    } catch (failure) { setError(failure.message); } finally { setBusy(false); }
  }
  function download(value) {
    const url = URL.createObjectURL(new Blob([JSON.stringify(value, null, 2)], { type: 'application/json' }));
    const link = document.createElement('a'); link.href = url; link.download = '组合任务产物.json'; link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }
  const active = state && !terminal.has(state.task_status);
  return <section style={{ display: 'grid', gap: 12, minWidth: 0 }}>
    <h3>统一能力任务</h3>
    <Alert type="info" message="最多 3 项能力，按顺序预演、审批、执行、观察和验证"
      description="当前由你明确选择能力与资源，不自动生成未知工具或命令。拒绝会停止后续步骤，不会撤销已经完成的操作。" />
    <Input.TextArea placeholder="任务目标（例如：先整理文件，然后汇总资料）" value={goal} maxLength={2000} disabled={busy || active}
      onChange={(e) => { setGoal(e.target.value); requestKey.current = null; }} />
    <Button disabled={busy || active} onClick={async () => {
      setBusy(true); setError('');
      try {
        const draft = await call('/capability-plans/draft', { goal });
        if (draft.status === 'draft') { setActions(draft.actions.map((a) => ({ ...fresh(), tool: a.tool_id }))); setConsent(false); requestKey.current = null; }
        setError(draft.questions.join(' '));
      } catch (failure) { setError(failure.message); }
      finally { setBusy(false); }
    }}>根据目标生成有限草案</Button>
    {actions.map((a, i) => <div key={i} style={{ display: 'grid', gap: 8, padding: 10, border: '1px solid #ddd', borderRadius: 8 }}>
      <strong>第 {i + 1} 项能力</strong>
      <Select value={a.tool} options={OPTIONS} disabled={busy || active} onChange={(value) => edit(i, 'tool', value)} />
      {a.tool === 'application.launch' ? <Input placeholder="已授信 application_id" value={a.application} disabled={busy || active} onChange={(e) => edit(i, 'application', e.target.value)} /> :
        <Input placeholder="本机具体目录完整路径" value={a.root} disabled={busy || active} onChange={(e) => edit(i, 'root', e.target.value)} />}
      {a.tool === 'file.organize' && <Input.TextArea placeholder="每行：源相对路径 | 目标相对路径" value={a.moves} disabled={busy || active} onChange={(e) => edit(i, 'moves', e.target.value)} />}
    </div>)}
    <Button disabled={busy || active || actions.length >= 3} onClick={() => { setActions([...actions, fresh()]); setConsent(false); requestKey.current = null; }}>添加下一项能力</Button>
    <Button disabled={busy || active || actions.length === 1} onClick={() => { setActions(actions.slice(0, -1)); setConsent(false); requestKey.current = null; }}>移除最后一项</Button>
    <Checkbox disabled={busy || active} checked={consent} onChange={(e) => setConsent(e.target.checked)}>确认顺序与资源，允许目录只读预演及本机记录；后续操作另行逐项审批</Checkbox>
    <Button type="primary" disabled={active || !consent || !goal.trim()} loading={busy} onClick={start}>创建有限组合任务</Button>
    <CapabilityCandidateSection goal={goal} getActions={normalizedActions} consent={consent}
      active={Boolean(active || busy)} sourceTask={state} call={call}
      onStarted={(result) => { setTaskId(result.task_id); setState(result); }} />
    <Input.Search placeholder="历史组合任务 ID" value={restore} onChange={(e) => setRestore(e.target.value)} enterButton="恢复" onSearch={() => { if (restore.trim()) { setState(null); setTaskId(restore.trim()); } }} />
    {error && <Alert type="error" message={error} />}
    {state && <>
      <span style={{ overflowWrap: 'anywhere' }}>{state.task_id}</span><Tag>{state.task_status} · {state.phase}</Tag>
      <small>成功表示已选能力通过技术验证，不代表自然语言业务目标已全部满足。</small>
      <details><summary>已冻结的能力顺序和精确参数</summary><pre style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{JSON.stringify(state.intent.actions, null, 2)}</pre></details>
      <ol>{state.steps.map((step) => <li key={step.step_id}>{step.kind} · {step.status}</li>)}</ol>
      {state.pending_approval && <>
        <Alert type="warning" message="请核对本项操作的资源范围" description={state.pending_approval.resource_scope.join('；')} />
        <small style={{ overflowWrap: 'anywhere' }}>参数哈希：{state.pending_approval.parameter_hash}</small>
        <details><summary>本项预演结果</summary><pre style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere', maxHeight: 300, overflowY: 'auto' }}>{JSON.stringify(state.capability_preview, null, 2)}</pre></details>
        <Button disabled={busy || !state.capability_preview?.available} type="primary" onClick={() => act('approve')}>仅批准当前这一项</Button>
        <Button disabled={busy} danger onClick={() => act('deny')}>拒绝并停止后续</Button>
      </>}
      <Button disabled={busy} onClick={() => act('advance')}>刷新并推进到安全边界</Button>
      {state.jobs.filter((job) => job.last_error_code).map((job) => <Alert key={job.job_id} type="error" message={job.last_error_code} />)}
      <Button onClick={() => download({ task_id: state.task_id, results: state.capability_results, verifications: state.verifications })}>下载观察、产物与验证索引</Button>
      <pre style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere', maxHeight: 350, overflowY: 'auto' }}>{JSON.stringify(state.capability_results, null, 2)}</pre>
    </>}
  </section>;
}
