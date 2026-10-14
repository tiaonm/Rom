import React, { useEffect, useRef, useState } from 'react';
import { Alert, Button, Checkbox } from 'antd';

const BASE = 'http://127.0.0.1:32684/api/v2/repository-evaluations';
const STORAGE = 'rom.repository-evaluation.task';
const active = task => ['ready', 'running', 'cancelling', 'finalizing'].includes(task?.status);
const labels = { ready: '准备中', running: '运行中', finalizing: '正在保存最终证据', awaiting_review: '候选修复待审阅',
  needs_verification: '结果待核实，已停止', needs_clarification: '需要澄清',
  needs_authorization: '需要重新授权', budget_exhausted: '预算不足，已停止', cancelling: '正在取消并核实在途操作',
  cancelled: '已取消', execution_failed: '执行失败，已停止', source_conflict: '原项目已变化，已停止', stopped: '已停止' };
async function request(path, body) {
  const response = await fetch(BASE + path, body ? { method: 'POST',
    headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) } : {});
  const result = await response.json();
  if (!response.ok) throw new Error(typeof result.detail === 'string' ? result.detail : '请求未通过校验');
  return result.data;
}

export default function RepositoryEvaluationPanel({ isConnected }) {
  const [preview, setPreview] = useState(null);
  const [task, setTask] = useState(null);
  const [confirmed, setConfirmed] = useState(false);
  const [cloud, setCloud] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const action = useRef(null);
  const poll = useRef(false);
  const perform = async callback => {
    setBusy(true); setError('');
    try { await callback(); } catch (e) { setError(e.message); } finally { setBusy(false); }
  };
  useEffect(() => {
    if (!isConnected) return;
    let alive = true;
    const saved = localStorage.getItem(STORAGE);
    if (saved) request('/' + encodeURIComponent(saved)).then(value => { if (alive) setTask(value); })
      .catch(e => { if (alive) setError(e.message); });
    return () => { alive = false; };
  }, [isConnected]);
  useEffect(() => {
    if (!isConnected || !active(task)) return;
    let alive = true;
    const timer = setInterval(async () => {
      if (poll.current) return;
      poll.current = true;
      try { const value = await request('/' + encodeURIComponent(task.task_id)); if (alive) setTask(value); }
      catch (e) { if (alive) setError(e.message); }
      finally { poll.current = false; }
    }, 2000);
    return () => { alive = false; clearInterval(timer); };
  }, [isConnected, task?.task_id, task?.status]);
  const balance = task?.budget?.balances?.cost_microunits;
  return <details className="coding-contract" style={{ margin: '12px 16px' }}>
    <summary>第三阶段 A：公开项目自主修复验收</summary>
    <p>运行固定的 stringcase 公开缺陷与原始测试。模型只修改工作副本，完成后等待审阅；此结果不代表第三阶段全部通过。</p>
    {error && <Alert type="error" showIcon message={error} />}
    <Button disabled={!isConnected || busy || active(task)} onClick={() => perform(async () => {
      setPreview(await request('/preview')); setConfirmed(false); setCloud(false); action.current = crypto.randomUUID();
    })}>查看本次范围与费用</Button>
    {preview && <div>
      <p>模型：{preview.provider.provider_id} / {preview.provider.model_id}；服务：{preview.provider.endpoint}</p>
      <p>费用上限 <strong>USD {(preview.limits.cost_microunits / 1000000).toFixed(2)}</strong>；最多 {preview.limits.model_requests} 次模型请求、{preview.limits.tool_calls} 次工具调用、30 分钟。每次请求先预留费用；取消后已经发出的请求仍可能收费。</p>
      <p>隔离环境禁止网络与子进程；每次测试先验证隔离能力，单次执行限制 30 秒、512 MiB。价格依据有效至 {new Date(preview.provider.price_valid_until * 1000).toLocaleString()}。</p>
      <ul>{preview.catalog.files.map(file => <li key={file.file_id}>{file.path}（{file.writable ? '可修改' : file.protected ? '保护测试' : '只读'}，{file.size} 字节）</li>)}</ul>
      {!preview.provider.credential_present && <Alert type="warning" message="尚未配置模型凭据。请在本地 backend/.env 配置 DEEPSEEK__API_KEY 后重启服务；不要把密钥发到聊天或提交到 Git。" />}
      {preview.backend.status !== 'candidate' && <Alert type="warning" message="本地隔离执行环境尚未就绪。" />}
      <div><Checkbox checked={confirmed} disabled={busy || active(task)} onChange={e => setConfirmed(e.target.checked)}>确认上述文件范围、隔离约束和费用上限</Checkbox></div>
      <div><Checkbox checked={cloud} disabled={busy || active(task)} onChange={e => setCloud(e.target.checked)}>允许向 DeepSeek 发送列出的公开源码、任务目标和有界测试结果</Checkbox></div>
      <Button type="primary" disabled={!isConnected || busy || active(task) || !confirmed || !cloud || !preview.provider.credential_present || preview.backend.status !== 'candidate'} onClick={() => perform(async () => {
        const result = await request('', { preview_sha256: preview.preview_sha256, confirmed: true,
          allow_cloud: true, user_action_id: action.current });
        localStorage.setItem(STORAGE, result.task_id); setTask(result);
      })}>确认并开始真实模型验收</Button>
    </div>}
    {task && <div>
      <p>任务：{task.task_id} · {labels[task.status] || task.status}{task.reason ? ' · ' + task.reason : ''}</p>
      {task.counts && <p>模型 {task.counts.model} 次 · 读取 {task.counts.read} 次 · 补丁 {task.counts.patch} 次 · 测试 {task.counts.tests} 次</p>}
      {balance && <p>按用量上限计费口径已结算 USD {(balance.settled / 1000000).toFixed(6)}；仍预留 USD {(balance.held / 1000000).toFixed(6)}。这不是供应商账单。</p>}
      {task.recovery?.operations?.some(op => op.state === 'unknown' || op.actual_unknown) && <Alert type="warning" message="存在待核实的执行或费用，重启不会自动重试。" description={<ul>{task.recovery.operations.filter(op => op.state === 'unknown' || op.actual_unknown).map(op => <li key={op.request_id}>{op.request_id}：{op.state === 'unknown' ? '预留仍占用，是否执行待核实' : '已按预留上限结算，实际用量仍未知'}</li>)}</ul>} />}
      <Button danger disabled={!isConnected || busy || !active(task)} onClick={() => perform(async () => setTask(await request('/' + task.task_id + '/cancel', { user_action_id: crypto.randomUUID() })))}>取消并撤销授权</Button>
      <Button disabled={!isConnected || busy} onClick={() => perform(async () => setTask(await request('/' + task.task_id)))}>刷新验收状态</Button>
      <Button disabled={!isConnected || busy || active(task)} onClick={() => perform(async () => {
        const evidence = await request('/' + task.task_id + '/evidence');
        const url = URL.createObjectURL(new Blob([JSON.stringify(evidence, null, 2)], { type: 'application/json' }));
        const link = document.createElement('a'); link.href = url; link.download = `repository-evaluation-${task.task_id}.json`; link.click();
        setTimeout(() => URL.revokeObjectURL(url), 1000);
      })}>下载验收证据</Button>
    </div>}
  </details>;
}
