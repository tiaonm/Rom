import React, { useEffect, useRef, useState } from 'react';
import { Alert, Button, Input, Modal, Select } from 'antd';
import './PdfOrganizerPanel.css';

// 用户选择的是明确规则；不把自然语言置信度或“预览确认”当作文件写权限。
export default function PdfOrganizerPanel({ taskId, isConnected, request, onConfirmed }) {
  const [root, setRoot] = useState('');
  const [dateSource, setDateSource] = useState();
  const [missing, setMissing] = useState('skip');
  const [conflict, setConflict] = useState('skip');
  const [preview, setPreview] = useState(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [picker, setPicker] = useState(false);
  const [directory, setDirectory] = useState(null);
  const [location, setLocation] = useState('');
  const [browseError, setBrowseError] = useState('');
  const [browsing, setBrowsing] = useState(false);
  const browseSequence = useRef(0);
  const identity = JSON.stringify([taskId, root, dateSource, missing, conflict]);
  const active = useRef(identity);
  active.current = identity;
  const attempt = useRef(null);
  useEffect(() => { setPreview(null); setError(''); attempt.current = null; }, [identity]);
  useEffect(() => { setRoot(''); setDateSource(undefined); setPicker(false); browseSequence.current += 1; }, [taskId]);

  const browse = async (path = '') => {
    const sequence = ++browseSequence.current;
    setBrowsing(true); setBrowseError('');
    try {
      const data = await request(`/file-organizer/directories${path ? `?path=${encodeURIComponent(path)}` : ''}`);
      if (sequence === browseSequence.current) { setDirectory(data); setLocation(data.path); }
    } catch (err) { if (sequence === browseSequence.current) setBrowseError(err.message); }
    finally { if (sequence === browseSequence.current) setBrowsing(false); }
  };
  const generate = async () => {
    const selected = active.current;
    setBusy(true); setError(''); setPreview(null);
    try {
      const task = await request(`/tasks/${taskId}`);
      if (active.current !== selected) return;
      const data = await request(`/tasks/${taskId}/pdf-preview`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ expected_version: task.version, root_path: root, date_source: dateSource || null,
          missing_policy: missing, conflict_policy: conflict }),
      });
      if (active.current === selected) { setPreview(data); attempt.current = null; }
    } catch (err) { if (active.current === selected) setError(err.message); }
    finally { setBusy(false); }
  };
  const confirm = async () => {
    const selected = active.current;
    if (!preview?.ticket) return;
    // 网络丢失仅响应时复用票据和幂等键，不能重复生成任务。
    attempt.current ||= `pdf-confirm-${crypto.randomUUID()}`;
    setBusy(true); setError('');
    try {
      const data = await request(`/tasks/${taskId}/pdf-confirm`, {
        method: 'POST', headers: { 'Content-Type': 'application/json', 'Idempotency-Key': attempt.current },
        body: JSON.stringify({ ticket: preview.ticket }),
      });
      if (active.current === selected) onConfirmed(data);
    } catch (err) { if (active.current === selected) setError(err.message); }
    finally { setBusy(false); }
  };
  return <div className="pdf-organizer">
    <Alert type="info" showIcon message="把当前目录的 PDF 按月份归档"
      description="不递归、不覆盖、不读取正文判断日期、不向模型发送文件。本次最多 100 个文件；确认方案后还会单独请求执行审批。" />
    <label>1. 选择要整理的文件夹
      <div className="pdf-folder"><Input aria-label="PDF 整理目录" value={root} onChange={e => setRoot(e.target.value)} placeholder="点击选择文件夹，也可以粘贴路径" />
        <Button disabled={!isConnected || busy} onClick={() => { setPicker(true); void browse(root); }}>选择文件夹</Button></div>
    </label>
    <label>2. 月份以什么为准？<Select aria-label="日期来源" value={dateSource} onChange={setDateSource} placeholder="请选择日期来源，系统不会替你猜"
      options={[{ value: 'filename', label: '文件名中的年月（如 2026-09）' }, { value: 'modified_time', label: '文件最后修改时间（本机时区）' }]} /></label>
    <label>文件名没有明确年月时<Select aria-label="缺少日期的处理" value={missing} onChange={setMissing} disabled={dateSource === 'modified_time'}
      options={[{ value: 'skip', label: '保持原位，并在结果中列出' }, { value: 'stop', label: '先停止整批，调整规则后再继续' }]} /></label>
    <label>目标位置有同名文件时<Select aria-label="同名文件的处理" value={conflict} onChange={setConflict}
      options={[{ value: 'skip', label: '保持原位，不覆盖，并列出原因' }, { value: 'stop', label: '停止整批，不移动任何文件' }]} /></label>
    <Button type="primary" disabled={!taskId || !root || !isConnected} loading={busy} onClick={generate}>生成整理预览（不移动文件）</Button>
    {error && <Alert type="error" showIcon message="暂未继续，文件不会因此被移动" description={error} />}
    {preview?.questions?.map(q => <Alert key={q} type="warning" message={q} />)}
    {preview?.proposal && <>
      <strong>计划整理 {preview.planned} 个 · 保持原位 {preview.skipped} 个</strong>
      <FileMoveList rows={preview.proposal.organizer_metadata.rows} />
      {preview.status === 'blocked' && <Alert type="warning" message="有待解决项目，整批不会开始。请调整规则或处理冲突后重新预览。" />}
      {preview.status === 'nothing_to_do' && <Alert type="info" message="当前没有可移动的 PDF。未创建执行任务，也未移动文件。" />}
      {preview.status === 'ready' && <Button type="primary" loading={busy} onClick={confirm}>确认以上范围，进入安全预演</Button>}
    </>}
    <Modal title="选择本机文件夹（只浏览目录名称）" open={picker} onCancel={() => { setPicker(false); browseSequence.current += 1; }}
      footer={<Button type="primary" disabled={!directory || browsing || !!browseError} onClick={() => { setRoot(directory.path); setPicker(false); }}>使用当前文件夹</Button>}>
      <div className="pdf-organizer">
        <div className="pdf-folder"><Input aria-label="文件夹浏览路径" value={location} onChange={e => setLocation(e.target.value)} onPressEnter={() => browse(location)} /><Button onClick={() => browse(location)} loading={browsing}>前往</Button></div>
        <div><Button disabled={!directory || browsing} onClick={() => browse(directory.parent)}>上一级</Button>{directory?.drives.map(d => <Button key={d} onClick={() => browse(d)}>{d}</Button>)}</div>
        {browseError && <Alert type="error" message={browseError} />}
        <div className="pdf-directories">{directory?.directories.map(d => <Button block key={d.path} disabled={browsing} onClick={() => browse(d.path)}>{d.name}</Button>)}</div>
        {directory && !directory.directories.length && <small>没有可进入的子文件夹，可选择当前文件夹。</small>}
      </div>
    </Modal>
  </div>;
}

export function FileMoveList({ rows = [], completed = false }) {
  return <ol className="pdf-move-list">{rows.map((row, index) => <li key={`${index}-${row.source}`}>
    <b>{row.source}</b><span>{row.destination ? `→ ${row.destination}` : '→ 保持原位'}</span>
    <small>{row.status === 'planned' && completed ? '已按确认清单执行并验证' : row.reason}</small>
  </li>)}</ol>;
}
