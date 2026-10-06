import React, { useEffect, useRef, useState } from 'react';
import { Alert, Button, Input, Modal, Select, Spin, Switch } from 'antd';
import MemoryContextSection from './MemoryContextSection';
import './ConversationAnchorPanel.css';

const readTitles = () => { try { return JSON.parse(localStorage.getItem('astra-task-display-titles') || '{}'); } catch { return {}; } };
async function request(path, body, key, method = 'POST') {
  const response = await fetch('http://localhost:32684/api/v2' + path, body === undefined ? { cache: 'no-store' } : {
    method, headers: { 'Content-Type': 'application/json', 'Idempotency-Key': key || `conversation-anchor-${crypto.randomUUID()}` }, body: JSON.stringify(body),
  });
  const value = await response.json().catch(() => ({}));
  if (!response.ok) {
    const error = new Error(response.status === 404 && (path.startsWith('/conversation-anchors') || path.endsWith('/deletion-preview')) ? '锚点管理接口尚未加载，请重启后端服务后重试。' : typeof value.detail === 'string' ? value.detail : `操作失败 (${response.status})`);
    error.status = response.status; throw error;
  }
  return value.data;
}

export default function ConversationAnchorPanel({ isConnected, preferences, onPreferencesChange, onOpenTools }) {
  const [taskId, setTaskId] = useState(() => localStorage.getItem('astra-chat-task-id') || '');
  const [tasks, setTasks] = useState([]);
  const [titles, setTitles] = useState(readTitles);
  const [anchor, setAnchor] = useState(null);
  const [goal, setGoal] = useState('');
  const [editing, setEditing] = useState(false);
  const [creating, setCreating] = useState(false);
  const [loading, setLoading] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [count, setCount] = useState(0);
  const [reload, setReload] = useState(0);
  const [deletion, setDeletion] = useState(null);
  const [notice, setNotice] = useState('');
  const deleteLocked = useRef(false);
  const generation = useRef(0);
  const locked = useRef(false);
  const alive = useRef(true);
  const pendingCreate = useRef(null);
  const selectedId = useRef(taskId);
  const valid = version => alive.current && generation.current === version;
  useEffect(() => { alive.current = true; return () => { alive.current = false; generation.current++; }; }, []);
  const select = (id, broadcast = true) => {
    generation.current++; locked.current = false; pendingCreate.current = null;
    if (selectedId.current !== (id || '')) setCount(0);
    selectedId.current = id || '';
    setTaskId(id || ''); setAnchor(null); setGoal(''); setError(''); setBusy(false); setCreating(false); setEditing(false); setReload(n => n + 1);
    if (id) localStorage.setItem('astra-chat-task-id', id); else localStorage.removeItem('astra-chat-task-id');
    if (broadcast) window.dispatchEvent(new CustomEvent('astra:task-selection', { detail: { taskId: id || '' } }));
  };
  useEffect(() => {
    const sync = event => select(event.detail?.taskId, false);
    const title = event => setTitles(event.detail || {});
    window.addEventListener('astra:task-selection', sync);
    window.addEventListener('astra:task-titles', title);
    return () => { window.removeEventListener('astra:task-selection', sync); window.removeEventListener('astra:task-titles', title); };
  }, []);
  useEffect(() => {
    if (!isConnected) return;
    let closed = false;
    request(`/conversation-anchors?limit=50&selected_task_id=${encodeURIComponent(taskId)}`).then(data => {
      if (closed) return;
      setTasks(data.tasks || []);
      if (taskId && data.selected_unavailable) select('');
    }).catch(e => { if (!closed) setError(e.message); });
    return () => { closed = true; };
  }, [isConnected, reload, taskId]);
  useEffect(() => {
    if (!taskId || !isConnected || creating) { setLoading(false); return; }
    let closed = false;
    const version = generation.current;
    setLoading(true);
    request(`/tasks/${taskId}/anchor`).then(data => {
      if (closed || !valid(version)) return;
      setAnchor(data.anchor); setGoal(data.anchor?.frame?.current_understanding || '');
      setEditing(!data.anchor?.available); setError('');
    }).catch(e => { if (!closed && valid(version)) setError(e.message); })
      .finally(() => { if (!closed && valid(version)) setLoading(false); });
    return () => { closed = true; };
  }, [taskId, isConnected, reload, creating]);
  const save = async () => {
    if (locked.current || !goal.trim() || !isConnected) return;
    locked.current = true; setBusy(true); setError('');
    const version = generation.current;
    try {
      let id = creating ? pendingCreate.current?.taskId : taskId;
      if (!id) {
        // Keep the creation key across an uncertain response to avoid duplicate topics.
        if (!pendingCreate.current) pendingCreate.current = { key: `anchor-topic-${crypto.randomUUID()}`, goal: goal.trim() };
        const result = await request('/tasks', { goal: pendingCreate.current.goal }, pendingCreate.current.key);
        if (!valid(version)) return;
        id = result.task.task_id; pendingCreate.current.taskId = id;
      }
      const base = creating ? null : anchor;
      const result = await request(`/tasks/${id}/anchor`, {
        expected_anchor_version: base?.version || 0,
        frame: { ...(base?.frame || {}), current_understanding: goal.trim() },
        contract: base?.contract || { acceptance_conditions: ['后续回答围绕当前目标，并遵守用户确认的约束'], expected_outputs: ['连贯的对话回答'], completion_definition: '由用户确认目标完成或切换目标' },
      });
      if (!valid(version)) return;
      const nextTitles = { ...readTitles(), [id]: goal.trim().split('\n')[0].slice(0, 80) };
      localStorage.setItem('astra-task-display-titles', JSON.stringify(nextTitles));
      window.dispatchEvent(new CustomEvent('astra:task-titles', { detail: nextTitles }));
      select(id); setAnchor(result.anchor); setGoal(result.anchor.frame.current_understanding); setEditing(false);
    } catch (e) { if (valid(version)) setError(e.message); }
    finally { if (valid(version)) { locked.current = false; setBusy(false); } }
  };
  const beginNew = () => { generation.current++; pendingCreate.current = null; setLoading(false); setCreating(true); setGoal(''); setError(''); setEditing(true); };
  const previewDeletion = async () => {
    if (!taskId || busy || !isConnected) return;
    const version = generation.current;
    const target = { taskId, title: titles[taskId] || goal || `主题 ${taskId.slice(0, 8)}`, key: `anchor-delete-${crypto.randomUUID()}` };
    setDeletion({ ...target, loading: true });
    try {
      const preview = await request(`/tasks/${taskId}/anchor/deletion-preview`);
      if (valid(version)) setDeletion({ ...target, preview });
    } catch (e) { if (valid(version)) setDeletion({ ...target, error: e.message }); }
  };
  const deleteAnchor = async () => {
    if (deleteLocked.current || !deletion?.preview?.can_delete || !isConnected) return;
    deleteLocked.current = true; setBusy(true);
    const target = deletion;
    try {
      const result = await request(`/tasks/${target.taskId}/anchor`, { expected_sequence: target.preview.expected_sequence }, target.key, 'DELETE');
      if (result?.deleted !== true || result.task_id !== target.taskId) throw new Error('服务未确认删除，请重新检查锚点列表。');
      // Complete shared selection cleanup even if the drawer was closed while
      // the request was in flight. Never clear a newly selected different task.
      if (localStorage.getItem('astra-chat-task-id') === target.taskId) {
        localStorage.removeItem('astra-chat-task-id');
        window.dispatchEvent(new CustomEvent('astra:task-selection', { detail: { taskId: '' } }));
      }
      const nextTitles = { ...readTitles() }; delete nextTitles[target.taskId];
      localStorage.setItem('astra-task-display-titles', JSON.stringify(nextTitles));
      window.dispatchEvent(new CustomEvent('astra:task-titles', { detail: nextTitles }));
      window.dispatchEvent(new CustomEvent('astra:anchor-deleted', { detail: { taskId: target.taskId } }));
      if (alive.current) {
        setTasks(items => items.filter(item => item.task_id !== target.taskId));
        setDeletion(null); setReload(n => n + 1);
        setNotice('锚点及关联记忆已删除。项目文件、聊天消息和执行审计记录未删除。');
      }
    } catch (e) {
      if (alive.current) setDeletion({ ...target, error: e.message, preview: e.status === 409 ? null : target.preview });
    } finally { deleteLocked.current = false; if (alive.current) setBusy(false); }
  };
  const binding = taskId && !creating;
  const rows = anchor?.frame ? [
    ...(anchor.frame.confirmed_decisions || []).map(value => ['已确认', value]),
    ...(anchor.frame.hard_constraints || []).map(value => ['需遵守', value]),
    ...(anchor.frame.prohibitions || []).map(value => ['不允许', value]),
    ...(anchor.frame.soft_preferences || []).map(value => ['偏好', value]),
  ] : [];
  return <section className="conversation-anchor" aria-label="对话锚点与记忆">
    <header className="conversation-anchor__intro"><span>⌖</span><div><h2>让对话始终围绕这件事</h2><p>固定目标和需要记住的要点，后续普通对话会按设置携带它们。</p></div></header>
    {error && <Alert type="error" showIcon message={error} action={<Button size="small" disabled={busy} onClick={() => setReload(n => n + 1)}>重新读取</Button>} />}
    {notice && <Alert type="success" showIcon closable message={notice} onClose={() => setNotice('')} />}
    {!isConnected && <Alert type="warning" message="本地服务未连接，暂时无法读取或保存。" />}
    <div className="conversation-anchor__selector"><Select aria-label="当前对话锚点" allowClear value={taskId || undefined} placeholder="暂不使用锚点" disabled={busy || creating || Boolean(deletion)} onChange={select} options={tasks.map(t => ({ value: t.task_id, label: titles[t.task_id] || `主题 ${t.task_id.slice(0, 8)}` }))} /><Button disabled={busy || creating || Boolean(deletion)} onClick={beginNew}>新锚点</Button><Button danger disabled={!taskId || !isConnected || busy || creating || Boolean(deletion)} onClick={previewDeletion}>删除锚点</Button></div>
    <Modal title="删除这个对话锚点？" open={Boolean(deletion)} onCancel={() => { if (!deleteLocked.current) setDeletion(null); }} maskClosable={false} closable={!busy}
      footer={<><Button disabled={busy} onClick={() => setDeletion(null)}>取消</Button>{deletion?.error && <Button disabled={busy || !isConnected} onClick={previewDeletion}>重新检查</Button>}<Button danger type="primary" loading={busy} disabled={!isConnected || !deletion?.preview?.can_delete || deletion?.loading} onClick={deleteAnchor}>确认删除</Button></>}>
      <Spin spinning={Boolean(deletion?.loading)}><div className="conversation-anchor__delete-scope">
        <p><strong>{deletion?.title}</strong><small>锚点 ID：{deletion?.taskId}</small></p>
        <p>将从锚点列表移除，并清除目标的所有版本、关联记忆（含历史版本）、待确认记忆和已生成的上下文缓存。无法在界面中撤销。</p>
        {deletion?.preview && <p>当前范围：{deletion.preview.anchor_versions} 个目标版本 · {deletion.preview.memories} 条记忆 · {deletion.preview.candidates} 条待确认记忆 · {deletion.preview.contexts} 个上下文缓存</p>}
        <p>项目文件、已有聊天消息和执行审计记录保留。不会撤回已经发送给模型的内容，也不会终止正在进行的请求。</p>
        {deletion?.preview?.blocked_reason && <Alert type="warning" showIcon message={deletion.preview.blocked_reason} />}
        {deletion?.preview?.deleted && <Alert type="info" message="该锚点已删除，关闭弹窗后重新读取列表即可。" />}
        {deletion?.error && <Alert type="error" showIcon message={deletion.error} />}
      </div></Spin>
    </Modal>
    {!binding && !creating && <div className="conversation-anchor__empty"><h3>这段对话要围绕什么？</h3><p>例如：持续完善星枢智控的编程助手体验。</p><Button type="primary" onClick={beginNew}>设置一个目标</Button></div>}
    {(binding || creating) && <Spin spinning={loading}>
      <section className="conversation-anchor__goal"><header><h3>当前目标</h3>{!editing && <Button size="small" disabled={busy || loading} onClick={() => setEditing(true)}>修改</Button>}</header>
        {editing ? <><Input.TextArea aria-label="锚点目标" maxLength={4000} autoSize={{ minRows: 2, maxRows: 5 }} value={goal} onChange={e => setGoal(e.target.value)} placeholder="用一句话描述接下来希望持续讨论的事情" /><footer><Button disabled={busy} onClick={() => { setCreating(false); setGoal(anchor?.frame?.current_understanding || ''); setEditing(!anchor?.available && Boolean(taskId)); }}>取消</Button><Button type="primary" loading={busy} disabled={!isConnected || loading || !goal.trim()} onClick={save}>{creating ? '保存并用于对话' : '保存目标'}</Button></footer></> : <p>{goal || '这个主题尚未设置目标'}</p>}
        {!editing && rows.length > 0 && <details><summary>已确认的决定与约束（{rows.length}）</summary>{rows.map(([label, value], index) => <p key={index}><small>{label}</small>{value}</p>)}</details>}
      </section>
      {binding && !loading && <MemoryContextSection key={taskId} taskId={taskId} isConnected={isConnected} mode="compact" onCountChange={setCount} />}
    </Spin>}
    {binding && <section className="conversation-anchor__usage"><h3>后续对话如何使用</h3><label><span>带上已保存的记忆 <small>{count} 条有效要点</small></span><Switch aria-label="带上已保存的记忆" checked={preferences.useMemory} onChange={value => onPreferencesChange(p => ({ ...p, useMemory: value }))} /></label><label><span>允许云端模型使用锚点和记忆</span><Switch aria-label="允许云端使用锚点和记忆" checked={preferences.allowCloud} onChange={value => onPreferencesChange(p => ({ ...p, allowCloud: value }))} /></label><p>关闭记忆开关仍会携带当前目标。云端模型需要开启上面的云端选项；清除所选锚点即可停止携带全部内容。</p></section>}
    <footer className="conversation-anchor__tools"><span>需要查看原有执行功能？</span><Button type="text" size="small" onClick={onOpenTools}>打开任务工具 →</Button></footer>
  </section>;
}
