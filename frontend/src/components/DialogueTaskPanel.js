/** 聊天中的任务卡片：草案确认、精确审批和结果验收是三个独立用户动作。 */
import React, { useState, useRef, useEffect } from 'react';
import { Button, Input, Select, Switch, Modal } from 'antd';
import TrustedOrchestrationSection from './TrustedOrchestrationSection';
import CodeUnderstandingSection from './CodeUnderstandingSection';
import { FileMoveList } from './PdfOrganizerPanel';
import './PdfOrganizerPanel.css';

export async function dialogueRequest(path, body) {
  const response = await fetch(`http://localhost:32684/api/v2${path}`, body === undefined ? undefined : {
    method: 'POST', headers: { 'Content-Type': 'application/json', 'Idempotency-Key': `dialogue-${crypto.randomUUID()}` },
    body: JSON.stringify(body),
  });
  const result = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(result.detail || result.message || '请求失败，请重试');
  return result.data;
}

export default function DialogueTaskPanel({ value, onChange, onResult, isConnected }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [root, setRoot] = useState(value?.slots?.root_path || '');
  const [directory, setDirectory] = useState(null);
  const [cloud, setCloud] = useState(false);
  const [reportTask, setReportTask] = useState(null);
  const version = useRef(value);
  version.current = value;
  const lastResult = useRef('');
  // 同一会话的新草案不继承上一份失败草案的错误、目录或云端许可。
  useEffect(() => { setError(''); setRoot(value?.slots?.root_path || ''); setCloud(false); }, [value?.draft_id]);
  if (!value) return null;
  const run = async (action) => {
    const current = value;
    setBusy(true); setError('');
    try { const next = await action(); if (version.current === current && next) onChange(next); }
    catch (e) { if (version.current === current) setError(e.message); }
    finally { setBusy(false); }
  };
  const answer = (selections, extra = {}) => run(() => dialogueRequest('/action-dialogue/turn', { text: '', token: value.token, selections, ...extra }));
  const browse = async (path) => {
    try { setDirectory(await dialogueRequest(`/file-organizer/directories${path ? `?path=${encodeURIComponent(path)}` : ''}`)); }
    catch (e) { setError(e.message); }
  };
  const receiveSnapshot = (snapshot) => {
    if (!snapshot) return;
    if (['materials.digest', 'project.inspect'].includes(snapshot.template_id)) setReportTask(snapshot.task_id);
    const marker = `${snapshot.task_id}:${snapshot.phase}`;
    if (lastResult.current === marker) return;
    lastResult.current = marker;
    const descriptions = {
      awaiting_acceptance: '执行已通过机器验证。请核对下面的证据，确认结果是否符合你的要求。',
      completed: snapshot.template_id === 'file.organize'
        ? `任务已完成：已验证 ${snapshot.intent.moves.length} 项移动；${snapshot.intent.organizer_metadata?.rows?.filter(r => r.status === 'skipped').length || 0} 项保持原位。可在任务卡片生成恢复方案。`
        : ['materials.digest', 'project.inspect'].includes(snapshot.template_id)
          ? '只读报告已完成并确认。来源与报告见当前任务卡片；尚未调用云端模型解释资料。'
          : '任务已完成：应用启动通过独立验证，结果已确认。',
      failed: '本次任务未完成，请查看失败证据。系统没有自动扩大范围或重复执行。',
      cancelled: '任务已取消。已经发生的操作请以证据为准，取消不等于撤销。',
      stale_contract: '任务要求已变化，旧计划和审批已停止生效。请重新提出任务并确认新方案。',
      budget_exhausted: '本次任务达到执行预算，已停止自动推进，请查看当前结果。',
      attention_required: '执行需要人工处理，请查看证据及错误说明后重新规划。',
    };
    if (descriptions[snapshot.phase]) onResult(descriptions[snapshot.phase]);
  };
  return <section className="pdf-organizer" aria-label="对话任务" style={{ padding: 16, border: '1px solid #dae3e8', borderRadius: 12, margin: '12px 0' }}>
    <b>{value.task_id ? '当前对话任务' : '一起确认这件事'}</b>
    {value.task_id ? <>
      <TrustedOrchestrationSection taskId={value.task_id} isConnected={isConnected} onSnapshotChange={receiveSnapshot}
        onTaskCreated={(taskId) => onChange({ task_id: taskId })} />
      {reportTask === value.task_id && <CodeUnderstandingSection taskId={value.task_id} isConnected={isConnected} />}
      <Button disabled={busy || !isConnected} onClick={() => run(async () => {
        const task = await dialogueRequest(`/tasks/${value.task_id}`);
        await dialogueRequest(`/tasks/${value.task_id}/cancel`, { expected_version: task.version });
        onResult('已发送取消任务请求；请以任务状态和证据确认结果。');
      })}>取消任务</Button>
      <Button disabled={busy} onClick={() => onChange(null)}>结束查看，提出新任务</Button>
    </> : <>
      <span>{value.message}</span>
      {['materials.digest', 'project.inspect'].includes(value.template_id) && <label>要分析的内容
        <Select aria-label="分析内容类型" value={value.template_id} disabled={busy}
          options={[{ value: 'materials.digest', label: '普通文档资料' }, { value: 'project.inspect', label: '编程项目（读取源码）' }]}
          onChange={template_id => answer({ template_id })} />
      </label>}
      {value.field === 'application_id' && <Select aria-label="选择启动的软件" placeholder="选择匹配的软件" disabled={busy}
        options={(value.applications || []).map(a => ({ value: a.application_id, label: `${a.label} ${a.whitelisted ? '' : '（需先授信）'} · ${a.path}` }))}
        onChange={application_id => answer({ application_id })} />}
      {value.field === 'root_path' && <>
        <Input aria-label="任务目录" value={root} onChange={e => setRoot(e.target.value)} placeholder="也可以直接在聊天里发送完整路径" />
        <div><Button disabled={busy} onClick={() => browse(root)}>浏览本机文件夹</Button><Button disabled={busy || !root.trim()} onClick={() => answer({ root_path: root.trim() })}>使用此目录</Button></div>
      </>}
      {value.field === 'date_source' && <div><Button disabled={busy} onClick={() => answer({ date_source: 'filename' })}>按文件名年月</Button><Button disabled={busy} onClick={() => answer({ date_source: 'modified_time' })}>按最后修改时间</Button></div>}
      {value.field === 'allow_read' && <div><span>{value.slots.root_path}</span><Button disabled={busy} onClick={() => answer({ allow_read: true })}>允许本次本机只读与来源记录</Button></div>}
      {value.preview && <>
        <strong>{value.preview.summary}</strong>
        <span style={{ overflowWrap: 'anywhere' }}>{value.preview.intent.root_path || value.preview.application?.path}</span>
        {value.preview.organizer_metadata && <>
          <span>{value.slots.date_source === 'filename' ? '日期来源：文件名年月' : '日期来源：最后修改时间'}；缺失日期或同名文件保持原位（可在下方修改）。</span>
          <label>日期缺失<Select value={value.slots.missing_policy || 'skip'} disabled={busy} onChange={missing_policy => answer({ missing_policy })} options={[{value:'skip',label:'保持原位'},{value:'stop',label:'停止本次整理'}]} /></label>
          <label>同名冲突<Select value={value.slots.conflict_policy || 'skip'} disabled={busy} onChange={conflict_policy => answer({ conflict_policy })} options={[{value:'skip',label:'保持原位，不覆盖'},{value:'stop',label:'停止本次整理'}]} /></label>
          <FileMoveList rows={value.preview.organizer_metadata.rows} />
        </>}
        <span>验收：{value.preview.acceptance.join('；')}</span>
        <Button type="primary" loading={busy} disabled={!isConnected} onClick={() => run(async () => {
          const snapshot = await dialogueRequest('/action-dialogue/confirm', { token: value.token });
          return { task_id: snapshot.task_id };
        })}>确认方案，进入安全预演</Button>
        {!['materials.digest', 'project.inspect'].includes(value.template_id) && <details><summary>模型建议（可选）</summary>
          <label><Switch checked={cloud} onChange={setCloud} /> 允许本次将目标及文件名、路径范围发送到云端模型</label>
          <Button disabled={busy || !!value.model} onClick={() => answer({}, { use_model: true, allow_cloud: cloud })}>检查候选方案</Button>
          {value.model && <span>{value.model.status === 'candidate_ready' ? '模型候选通过范围校验；仍以当前确认清单执行。' : '模型未给出有效候选，可继续核对当前确定性方案。'}{value.model.questions?.join('；')}</span>}
        </details>}
      </>}
      {value.rows && <FileMoveList rows={value.rows} />}
      <Button disabled={busy} onClick={() => { onChange(null); onResult('草案已取消，尚未执行。'); }}>取消草案</Button>
    </>}
    {error && <p role="alert">{error}</p>}
    <Modal open={!!directory} title="选择要整理的文件夹" onCancel={() => setDirectory(null)} onOk={() => { const path = directory.path; setRoot(path); setDirectory(null); answer({ root_path: path }); }} okText="使用此文件夹">
      {directory && <div className="pdf-organizer"><span>{directory.path}</span><Button disabled={!directory.parent} onClick={() => browse(directory.parent)}>上一级</Button>
        {(directory.directories || []).map(d => <Button key={d.path} onClick={() => browse(d.path)}>{d.name}</Button>)}</div>}
    </Modal>
  </section>;
}
