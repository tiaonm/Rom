/** 模拟演练不等于真实测试；副本写入需单独确认，原项目始终保持不变。 */
import React, { useEffect, useRef, useState } from 'react';
import { Alert, Button, Checkbox, Select } from 'antd';

export default function SandboxSimulationSection({ taskId, proposal, isConnected }) {
  const [scenario, setScenario] = useState('success');
  const [allowCopy, setAllowCopy] = useState(false);
  const [result, setResult] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const generation = useRef(0);
  const inFlight = useRef(false);
  const requestKey = useRef(null);
  const request = async body => {
    const response = await fetch(`http://localhost:32684/api/v2/tasks/${encodeURIComponent(taskId)}/sandbox-simulation`,
      body ? { method: 'POST', headers: { 'Content-Type': 'application/json', 'Idempotency-Key': requestKey.current },
        body: JSON.stringify(body) } : undefined);
    const payload = await response.json();
    if (!response.ok) throw new Error(typeof payload.detail === 'string' ? payload.detail : '模拟演练请求失败');
    return payload.data;
  };
  useEffect(() => {
    const current = ++generation.current;
    setAllowCopy(false); setResult(null); setError(''); setBusy(false); requestKey.current = null;
    request().then(value => { if (generation.current === current) setResult(value); }).catch(() => {});
    return () => { generation.current += 1; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [taskId, proposal?.payload_ref]);
  const run = async create => {
    if (inFlight.current) return;
    inFlight.current = true;
    const current = generation.current;
    setBusy(true); setError('');
    if (create && !requestKey.current) requestKey.current = `simulation-${crypto.randomUUID()}`;
    try {
      const value = await request(create ? { proposal_ref: proposal.payload_ref, scenario, allow_copy: allowCopy } : undefined);
      if (generation.current === current) setResult(value);
    } catch (e) { if (generation.current === current) setError(`${e.message}。结果不明时先查看已有结果，不要新建演练。`); }
    finally { inFlight.current = false; if (generation.current === current) setBusy(false); }
  };
  const names = { success: '模拟成功', failure: '模拟失败', timeout: '模拟超时', cancelled: '模拟取消',
    retry_exhausted: '模拟重试耗尽', retry_success: '模拟重试后成功' };
  return <section aria-label="沙箱模拟演练" style={{ border: '1px solid #e6c46b', padding: 16, marginTop: 16, borderRadius: 10 }}>
    <h4>沙箱模拟演练 · 非真实代码测试</h4>
    <Alert type="warning" showIcon message="只验证流程：副本修改真实发生，执行结果为模拟。不会运行生成代码或修改原项目。" />
    <p>涉及文件：{proposal?.edits?.map(edit => edit.path).join('、') || '尚无可用代码草案'}</p>
    <Select aria-label="模拟场景" value={scenario} disabled={busy || !!requestKey.current}
      options={Object.entries(names).map(([value, label]) => ({ value, label }))} onChange={setScenario} />
    <div><Checkbox checked={allowCopy} disabled={busy} onChange={e => setAllowCopy(e.target.checked)}>
      允许复制上述文件并仅在任务副本中应用这份草案；副本会保留供检查，不授予原项目写入或执行权限
    </Checkbox></div>
    <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', marginTop: 12 }}>
      <Button disabled={busy || !isConnected || !allowCopy || proposal?.status !== 'proposal_ready'} onClick={() => run(true)}>准备副本并模拟测试</Button>
      <Button disabled={busy || !isConnected} onClick={() => run(false)}>查看演练结果</Button>
      <Button disabled={busy} onClick={() => { requestKey.current = null; setResult(null); setAllowCopy(false); }}>新建一轮模拟</Button>
    </div>
    {busy && <p role="status">正在核对来源并准备任务副本……</p>}
    {error && <p role="alert">{error}</p>}
    {result && <div>
      <p><strong>模拟结果：{result.status}</strong></p>
      <p>真实测试：未执行；代码正确性：未验证；原项目：未修改。</p>
      {result.copy_modified && <p>代码草案已应用到任务副本，不是原项目。</p>}
      {result.attempts?.map(attempt => <p key={attempt.attempt}>第 {attempt.attempt} 次模拟：{attempt.simulated_outcome}</p>)}
      {result.reason && <p>准备失败类型：{result.reason}</p>}
      {result.run_id && <p>副本运行编号：{result.run_id}</p>}
      {result.copies_retained && <p>副本保留供检查，尚未自动清理。</p>}
    </div>}
  </section>;
}
