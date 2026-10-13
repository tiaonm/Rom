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
  if (!response.ok) throw new Error(typeof value.detail === 'string' ? value.detail : '项目扫描未完成');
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
  const action = useRef(null);
  const generation = useRef(0);
  useEffect(() => {
    if (!isConnected) return;
    let alive = true;
    request('/capabilities').then(value => { if (alive) setEnabled(value.intake_enabled); })
      .catch(value => { if (alive) setError(value.message); });
    const saved = localStorage.getItem(STORAGE);
    if (saved) request('/' + encodeURIComponent(saved)).then(value => { if (alive) setTask(value); })
      .catch(value => { if (alive) setError(value.message); });
    return () => { alive = false; };
  }, [isConnected]);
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
      })}>确认并在本机扫描</Button>
    </div>}
    {task && <Alert type={task.status === 'awaiting_scope' ? 'success' : 'warning'}
      message={task.status === 'awaiting_scope' ? '本机快照已建立，等待运行范围与费用授权' : '扫描结果需要核实'}
      description="当前入口仅完成项目接入；尚未开始模型执行或保存修改。" />}
    {error && <Alert type="error" message={error} />}
  </details>;
}
