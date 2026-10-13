import React, { useEffect, useRef, useState } from 'react';
import { Alert, Button, Checkbox, Input } from 'antd';

const BASE = 'http://127.0.0.1:32684/api/v2/repository-projects';
const STORAGE = 'rom.repository-project.task';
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
  const [scopeConfirmed, setScopeConfirmed] = useState(false);
  const [cloud, setCloud] = useState(false);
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
  const change = (key, value) => {
    generation.current += 1;
    setForm(previous => ({ ...previous, [key]: value }));
    setPreview(null); setConfirmed(false); setTests(false); action.current = null;
  };
  const perform = async callback => {
    setBusy(true); setError('');
    try { await callback(); } catch (value) { setError(value.message); } finally { setBusy(false); }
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
    <Button disabled={!isConnected || !enabled || busy || !form.root || !form.goal.trim()} onClick={() => perform(async () => {
      const version = generation.current;
      const value = await request('/preview', selection(form));
      if (generation.current !== version) return;
      setPreview(value); setConfirmed(false); setTests(false); action.current = crypto.randomUUID();
    })}>查看文件范围</Button>
    {preview && <div>
      <ul>{preview.H.map(name => <li key={name}>{name}（{preview.W.includes(name) ? '工作副本可改' :
        preview.V.includes(name) ? '保护测试' : preview.R.includes(name) ? '模型只读' : '仅本机监测'}）</li>)}</ul>
      <p>排除 {preview.inventory.filter(row => row.excluded).length} 个目录项。扫描最多 128 个文件、512 KiB 正文、30 秒。</p>
      <div><Checkbox checked={confirmed} disabled={busy} onChange={event => setConfirmed(event.target.checked)}>允许本机读取并建立上述文件的快照</Checkbox></div>
      <div><Checkbox checked={tests} disabled={busy} onChange={event => setTests(event.target.checked)}>确认列出的原有测试及辅助文件完整，可作为本任务的独立验收依据</Checkbox></div>
      <Button disabled={!enabled || busy || !confirmed || !tests} onClick={() => perform(async () => {
        const value = await request('/intake', { ...selection(form), goal: form.goal,
          preview_sha256: preview.preview_sha256, confirmed, tests_confirmed: tests,
          user_action_id: action.current });
        localStorage.setItem(STORAGE, value.task_id); setTask(value);
        setRunPreview(null); setScopeConfirmed(false); setCloud(false); runAction.current = null;
      })}>确认并在本机扫描</Button>
    </div>}
    {task && <div>
      <Alert type={task.status === 'awaiting_scope' || task.status === 'awaiting_review' ? 'success' : 'info'}
        message={task.status === 'awaiting_scope' ? '本机快照已建立，等待运行范围与费用授权' :
          task.status === 'awaiting_review' ? '候选修改已通过列出的原有测试，等待审阅' : `任务状态：${task.status}`}
        description={task.reason || '原项目尚未写回。重启后不会自动重新调用模型。'} />
      <p>任务：{task.task_id}</p>
      <Button disabled={!canRun || busy || !['awaiting_scope', 'needs_authorization'].includes(task.status)} onClick={() => perform(async () => {
        setRunPreview(null); setScopeConfirmed(false); setCloud(false);
        const value = await request('/' + encodeURIComponent(task.task_id) + '/run-preview');
        setRunPreview(value); runAction.current = crypto.randomUUID();
      })}>查看运行范围和费用</Button>
      {runPreview && <div>
        <p>本次目标：{runPreview.goal}</p>
        <ul>{runPreview.catalog.files.map(file => <li key={file.file_id}>{file.path}（{file.writable ? '工作副本可改' : '只读'}）</li>)}</ul>
        <p>模型：{runPreview.provider.model_id}；费用上限 {(runPreview.limits.cost_microunits / 1000000).toFixed(2)} USD。
          最多 {runPreview.limits.model_requests} 次模型请求、{runPreview.limits.tool_calls} 次工具调用、{runPreview.limits.elapsed_ms / 60000} 分钟。
          每次操作前都校验原项目，读取量也计入预算。仅支持已有测试恰好一个失败的标准库 Python 项目。</p>
        <div><Checkbox checked={scopeConfirmed} disabled={busy} onChange={event => setScopeConfirmed(event.target.checked)}>
          确认上述修复目标、工作副本修改范围和费用上限</Checkbox></div>
        <div><Checkbox checked={cloud} disabled={busy} onChange={event => setCloud(event.target.checked)}>
          允许将上述文件、目标和测试结果发送给 DeepSeek；绝对路径及仅本机监测的文件不会外发</Checkbox></div>
        <Button disabled={busy || !scopeConfirmed || !cloud || !runPreview.provider.credential_present || runPreview.backend.status !== 'candidate'}
          onClick={() => perform(async () => {
            const value = await request('/' + encodeURIComponent(task.task_id) + '/run', {
              preview_sha256: runPreview.preview_sha256, confirmed: scopeConfirmed, allow_cloud: cloud,
              user_action_id: runAction.current });
            setTask(value); setRunPreview(null); setScopeConfirmed(false); setCloud(false);
          })}>确认范围与费用并开始修复</Button>
      </div>}
      {['running', 'finalizing', 'cancelling'].includes(task.status) && <Button disabled={busy || task.status === 'cancelling'}
        onClick={() => perform(async () => setTask(await request('/' + encodeURIComponent(task.task_id) + '/cancel',
          { user_action_id: crypto.randomUUID() }))) }>停止本任务</Button>}
    </div>}
    {error && <Alert type="error" message={error} />}
  </details>;
}
