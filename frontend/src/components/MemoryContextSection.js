import React, { useEffect, useState } from 'react';
import { Button, Empty, Input, Popconfirm, Select, Slider, Switch, Tag, message } from 'antd';
import { CheckOutlined, CloseOutlined, DeleteOutlined, EditOutlined, ExperimentOutlined, ReloadOutlined } from '@ant-design/icons';
import './MemoryContextSection.css';

const API_ROOT = 'http://localhost:32684/api/v2';
const KIND_LABELS = { fact: '事实', preference: '偏好', decision: '决定', constraint: '约束', summary: '摘要' };
const KIND_SUBJECTS = { fact: 'task.fact', preference: 'user.preference', decision: 'task.decision', constraint: 'task.constraint', summary: 'task.summary' };
const KIND_OPTIONS = Object.entries(KIND_LABELS).map(([value, label]) => ({ value, label }));

async function request(path, options) {
  const response = await fetch(`${API_ROOT}${path}`, options);
  const payload = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(payload.detail || payload.message || `请求失败 (${response.status})`);
  return payload.data;
}

// 普通模式只做本地、可解释的分类建议，最终仍必须由用户点击确认后才能写入账本。
function inferMemoryKind(content) {
  if (/(不要|禁止|不得|必须|只能|不能|务必)/.test(content)) return ['constraint', 'task.constraint'];
  if (/(偏好|喜欢|希望|默认|习惯)/.test(content)) return ['preference', 'user.preference'];
  if (/(决定|确定|采用|选择)/.test(content)) return ['decision', 'task.decision'];
  if (/(总结|概括|摘要)/.test(content)) return ['summary', 'task.summary'];
  return ['fact', 'task.fact'];
}

export default function MemoryContextSection({ taskId, isConnected, mode = 'simple', onCountChange }) {
  const [memories, setMemories] = useState([]);
  const [candidates, setCandidates] = useState([]);
  const [content, setContent] = useState('');
  const [subjectKey, setSubjectKey] = useState('task.fact');
  const [kind, setKind] = useState('fact');
  const [confidence, setConfidence] = useState(1);
  const [busy, setBusy] = useState(false);
  const [compiled, setCompiled] = useState(null);
  const [draft, setDraft] = useState(null);
  const [editingMemory, setEditingMemory] = useState(null);
  // 删除后的墓碑默认隐藏，需要审计时由用户主动打开。
  const [showInactive, setShowInactive] = useState(false);

  const load = async () => {
    if (!taskId || !isConnected) {
      setMemories([]); setCandidates([]); setCompiled(null); return;
    }
    try {
      const [memoryData, candidateData] = await Promise.all([
        request(`/tasks/${taskId}/memories?include_inactive=${showInactive}`),
        request(`/tasks/${taskId}/memory-candidates?include_inactive=true`),
      ]);
      setMemories(memoryData.memories || []);
      setCandidates(candidateData.candidates || []);
    } catch (error) { message.error(error.message); }
  };

  const notifyMemoryChanged = () => {
    window.dispatchEvent(new CustomEvent('astra:memory-changed', { detail: { taskId } }));
  };

  useEffect(() => { void load(); }, [taskId, isConnected, showInactive]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    onCountChange?.(memories.filter((item) => item.available).length);
  }, [memories, onCountChange]);
  useEffect(() => {
    // 切换任务时清空未确认草稿，防止把 A 任务的内容写入 B 任务。
    setContent(''); setDraft(null); setEditingMemory(null); setCompiled(null);
  }, [taskId]);
  useEffect(() => {
    // 普通模式永远回到“只看有效记忆”，避免专业模式的审计墓碑泄漏到主视图。
    if (mode !== 'expert') setShowInactive(false);
  }, [mode]);

  const prepare = () => {
    const normalized = content.trim();
    if (!normalized) return message.warning('请填写希望系统记住的内容');
    const [suggestedKind, suggestedSubject] = inferMemoryKind(normalized);
    setKind(suggestedKind); setSubjectKey(suggestedSubject);
    setDraft({ content: normalized, kind: suggestedKind, subjectKey: suggestedSubject });
  };

  const record = async () => {
    const normalized = (draft?.content || content).trim();
    if (!normalized) return message.warning('请填写希望系统记住的内容');
    const [recordKind, recordSubject] = mode === 'compact' ? inferMemoryKind(normalized) : [draft?.kind || kind, draft?.subjectKey || subjectKey.trim() || null];
    setBusy(true);
    try {
      const data = await request(`/tasks/${taskId}/memories`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'Idempotency-Key': `memory-record-${Date.now()}-${Math.random().toString(16).slice(2)}` },
        body: JSON.stringify({
          content: normalized, kind: recordKind, subject_key: recordSubject,
          source_type: 'user', source_ref: 'local-ui', confidence, sensitivity: 'private',
          supersedes_memory_id: editingMemory?.memory_id || null,
        }),
      });
      setContent(''); setDraft(null); setEditingMemory(null); setCompiled(null);
      setMemories((current) => [data.memory, ...current.filter((item) => item.memory_id !== data.memory.memory_id)]);
      await load(); notifyMemoryChanged();
      message.success(editingMemory ? '记忆已纠正并保存为新版本' : '任务记忆已保存');
    } catch (error) { message.error(error.message); } finally { setBusy(false); }
  };

  const beginCorrection = (memory) => {
    // 纠正通过追加新版本实现，旧记录变为 superseded，从而保持审计链完整。
    setEditingMemory(memory); setContent(memory.content || ''); setKind(memory.kind);
    setSubjectKey(memory.subject_key || 'task.fact'); setConfidence(memory.confidence); setDraft(null);
  };

  const cancelDraft = () => { setContent(''); setDraft(null); setEditingMemory(null); };

  const remove = async (memory) => {
    setBusy(true);
    try {
      await request(`/tasks/${taskId}/memories/${memory.memory_id}`, {
        method: 'DELETE', headers: { 'Content-Type': 'application/json', 'Idempotency-Key': `memory-delete-${Date.now()}` },
        body: JSON.stringify({ expected_version: memory.version }),
      });
      setCompiled(null); await load(); notifyMemoryChanged();
      message.success('记忆正文及派生上下文已清除');
    } catch (error) { message.error(error.message); } finally { setBusy(false); }
  };

  const reviewCandidate = async (candidate, decision, selectedMemoryId = null) => {
    setBusy(true);
    try {
      await request(`/tasks/${taskId}/memory-candidates/${candidate.candidate_id}/review`, {
        method: 'POST', headers: { 'Content-Type': 'application/json', 'Idempotency-Key': `candidate-review-${Date.now()}` },
        body: JSON.stringify({ expected_version: candidate.version, decision, selected_memory_id: selectedMemoryId, reason: '用户在本地记忆审查区明确选择' }),
      });
      setCompiled(null); await load(); notifyMemoryChanged(); message.success('候选审查已完成');
    } catch (error) { message.error(error.message); } finally { setBusy(false); }
  };

  const compile = async () => {
    setBusy(true);
    try {
      const data = await request(`/tasks/${taskId}/context/compile`, {
        method: 'POST', headers: { 'Content-Type': 'application/json', 'Idempotency-Key': `context-compile-${Date.now()}` },
        body: JSON.stringify({ purpose: 'model_input', max_chars: 8000 }),
      });
      setCompiled(data.context); await load(); message.success('受控上下文已编译');
    } catch (error) { message.error(error.message); } finally { setBusy(false); }
  };

  const activeCount = memories.filter((item) => item.available).length;
  const pendingCandidates = candidates.filter((item) => item.pending);
  return <section className="memory-context-section">
    <header className="memory-section-title"><div><ExperimentOutlined /><span><b>{mode === 'compact' ? '记住的要点' : '记忆与上下文'}</b><small>{mode === 'compact' ? '保存你确认的事实、偏好和约束' : '告诉系统这项任务中需要记住什么'}</small></span></div><Tag color="green">{activeCount} 条有效</Tag></header>
    {mode !== 'compact' && <div className="memory-boundary"><b>由你确认后才会保存</b><span>模型不能自行写入记忆，记忆也不会成为操作授权。</span></div>}

    <div className="memory-editor">
      {editingMemory && <div className="memory-editing-hint"><EditOutlined /> 正在纠正一条已有记忆；保存后旧版本退出使用。</div>}
      <Input.TextArea aria-label="需要记住的内容" value={content} onChange={(event) => { setContent(event.target.value); setDraft(null); }} autoSize={{ minRows: mode === 'compact' ? 2 : 3, maxRows: 6 }} placeholder={mode === 'compact' ? '例如：界面使用中文；保留 3D 交互；优先完成编程能力' : '例如：生成报告时使用中文，并保存到桌面'} />
      {mode === 'compact' && <div className="memory-editor-actions">{editingMemory && <Button disabled={busy} onClick={cancelDraft}>取消修改</Button>}<Button type="primary" loading={busy} disabled={!isConnected || !content.trim()} onClick={record}>{editingMemory ? '保存修改' : '记住这条'}</Button></div>}
      {mode === 'expert' && <div className="memory-expert-fields">
        <Input value={subjectKey} onChange={(event) => setSubjectKey(event.target.value)} placeholder="主题键，例如 output.language" />
        <Select value={kind} options={KIND_OPTIONS} onChange={setKind} />
        <label><span>置信度 {confidence.toFixed(2)}</span><Slider min={0} max={1} step={0.05} value={confidence} onChange={setConfidence} /></label>
      </div>}
      {mode === 'simple' && !draft && <Button type="primary" loading={busy} onClick={prepare}>{editingMemory ? '整理修改内容' : '整理并确认'}</Button>}
      {mode === 'expert' && <div className="memory-editor-actions"><Button onClick={cancelDraft}>取消</Button><Button type="primary" loading={busy} onClick={record}>{editingMemory ? '保存新版本' : '保存记忆'}</Button></div>}
    </div>

    {mode === 'simple' && draft && <div className="memory-confirm-card">
      <small>请确认系统将保存以下内容</small><p>{draft.content}</p>
      <label><span>归类为</span><Select size="small" value={draft.kind} options={KIND_OPTIONS} onChange={(value) => setDraft((current) => ({ ...current, kind: value, subjectKey: KIND_SUBJECTS[value] }))} /></label>
      <footer><Button size="small" onClick={cancelDraft}>取消</Button><Button size="small" type="primary" icon={<CheckOutlined />} loading={busy} onClick={record}>确认保存</Button></footer>
    </div>}

    <div className="memory-list-block">
      <header><b>已保存</b>{mode === 'expert' && <label title="删除后的正文已经擦除；开启后只显示不含正文的审计墓碑"><span>删除历史</span><Switch size="small" checked={showInactive} onChange={setShowInactive} /></label>}<Tag>{activeCount}</Tag></header>
      <div className="memory-list">
        {!memories.length ? <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={mode === 'compact' ? '还没有额外要点，随时可以补充' : '还没有任务记忆'} /> : memories.map((item) => <article key={item.memory_id} className={!item.available ? 'is-inactive' : ''}>
          <div><Tag color={item.available ? kindColor(item.kind) : 'default'}>{KIND_LABELS[item.kind] || item.kind}</Tag>{mode === 'expert' && <><Tag color={item.available ? 'green' : 'default'}>{item.status}</Tag><code>{item.subject_key || '未分类'}</code><small>置信度 {item.confidence.toFixed(2)} · 使用 {item.usage_count} 次</small></>}</div>
          <p>{item.content || '正文已清除，仅保留不含内容的审计标识'}</p>
          {item.available && <footer><Button type="text" size="small" icon={<EditOutlined />} onClick={() => beginCorrection(item)}>纠正</Button><Popconfirm title="将擦除正文及引用它的上下文，是否继续？" onConfirm={() => remove(item)}><Button type="text" danger size="small" icon={<DeleteOutlined />}>删除</Button></Popconfirm></footer>}
        </article>)}
      </div>
    </div>

    {pendingCandidates.length > 0 && <div className="memory-candidate-list">
      <header><b>系统建议，等待你确认</b><Tag color="gold">{pendingCandidates.length}</Tag></header>
      {pendingCandidates.map((item) => {
        const conflicts = item.conflict_memory_ids.map((memoryId) => memories.find((memory) => memory.memory_id === memoryId) || { memory_id: memoryId, content: '已有记忆' });
        return <article key={item.candidate_id}><div><Tag color="gold">建议</Tag>{mode === 'expert' && <code>{item.subject_key}</code>}</div><p>{item.content}</p>
          {conflicts.length > 0 && <div className="memory-candidate-conflicts">{conflicts.map((memory) => <span key={memory.memory_id}>当前：{memory.content || '已有记忆'}</span>)}</div>}
          <footer>{!conflicts.length && <Button size="small" onClick={() => reviewCandidate(item, 'accept_new')}>接受</Button>}{conflicts.map((memory) => <Button key={memory.memory_id} size="small" danger onClick={() => reviewCandidate(item, 'replace_existing', memory.memory_id)}>用新内容替换</Button>)}<Button size="small" icon={<CloseOutlined />} onClick={() => reviewCandidate(item, 'keep_existing')}>拒绝</Button></footer>
        </article>;
      })}
    </div>}

    {mode === 'expert' && <div className="memory-context-tools"><Button icon={<ReloadOutlined />} loading={busy} onClick={compile}>编译上下文预览</Button>{compiled && <div className="context-preview"><header><b>Context Package</b><span>{compiled.actual_chars}/{compiled.max_chars} 字符 · {compiled.memory_ids.length} 条记忆</span></header><pre>{compiled.content}</pre></div>}</div>}
  </section>;
}

function kindColor(kind) {
  return { fact: 'blue', preference: 'purple', decision: 'gold', constraint: 'volcano', summary: 'cyan' }[kind] || 'default';
}
