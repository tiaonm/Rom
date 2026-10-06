/** 对话内的模型分析和代码草案；外发许可不等于写入或运行许可。 */
import React, { useEffect, useRef, useState } from 'react';
import { Button, Checkbox, Input } from 'antd';
import SandboxSimulationSection from './SandboxSimulationSection';

export default function CodeUnderstandingSection({ taskId, isConnected }) {
  const [allowCloud, setAllowCloud] = useState(false);
  const [instruction, setInstruction] = useState('');
  const [result, setResult] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const generation = useRef(0);
  const request = async (body) => {
    const response = await fetch(`http://localhost:32684/api/v2/tasks/${encodeURIComponent(taskId)}/report-summary`,
      body ? { method: 'POST', headers: { 'Content-Type': 'application/json',
        'Idempotency-Key': `code-${crypto.randomUUID()}` }, body: JSON.stringify(body) } : undefined);
    const payload = await response.json();
    if (!response.ok) throw new Error(typeof payload.detail === 'string' ? payload.detail : '请求失败');
    return payload.data;
  };
  useEffect(() => {
    const current = ++generation.current;
    setResult(null); setError(''); setAllowCloud(false); setInstruction(''); setBusy(false);
    // 读取历史不调用模型，刷新页面不会重复付费。
    request().then(value => { if (generation.current === current) setResult(value); }).catch(() => {});
    return () => { generation.current += 1; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [taskId]);
  const run = async (mode) => {
    const current = generation.current;
    setBusy(true); setError('');
    try {
      const value = await request(mode ? { mode, instruction, allow_model: true, allow_cloud: allowCloud } : undefined);
      if (generation.current === current) setResult(value);
    } catch (e) {
      if (generation.current === current) setError(`${e.message}。请求结果不明时请先“查看已有结果”，不要重复生成。`);
    } finally { if (generation.current === current) setBusy(false); }
  };
  return <section aria-label="模型项目分析与代码草案" style={{ border: '1px solid #dae3e8', borderRadius: 12, padding: 16, margin: '12px 0' }}>
    <h3>模型分析与代码草案</h3>
    <p>先完成本地报告。模型仅看到已读取的有限片段，不代表读完全部项目；代码草案不会自动写入或运行。</p>
    <Input.TextArea aria-label="代码分析或修改需求" value={instruction} onChange={e => setInstruction(e.target.value)} maxLength={2000}
      placeholder="例如：解释登录请求的调用流程，指出有代码依据的问题；或提出修复方案" />
    <Checkbox checked={allowCloud} onChange={e => setAllowCloud(e.target.checked)}>
      允许本次向已配置云端模型发送需求、相对文件名及已读取片段（项目代码片段总计最多 16000 字符，另含有限预览；可能产生 API 费用）
    </Checkbox>
    <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', marginTop: 12 }}>
      <Button disabled={busy || !isConnected} onClick={() => run('analyze')}>模型分析</Button>
      <Button disabled={busy || !isConnected || !instruction.trim()} onClick={() => run('propose_code')}>生成代码修改草案</Button>
      <Button disabled={busy || !isConnected} onClick={() => run(null)}>查看已有结果</Button>
    </div>
    {busy && <p role="status">正在处理，请勿重复提交……</p>}
    {error && <p role="alert">{error}</p>}
    {result && <div style={{ overflowWrap: 'anywhere' }}>
      <p>结果状态：{result.status}</p>
      {result.reason && <p>{result.reason}</p>}
      {result.summary && <p>{result.summary}</p>}
      {result.claims?.map((claim, i) => <p key={i}>{claim.text} [{claim.source_ids.join('、')}]</p>)}
      {result.sources?.map(source => <p key={source.source_id}>{source.source_id} · {source.path}
        {source.end_line ? ` · 已读第 ${source.start_line}–${source.end_line} 行` : ' · 有限摘录'}</p>)}
      {result.edits?.map(edit => <details key={edit.source_id} open><summary>{edit.path} · 待审差异（仅已读取片段）</summary>
        <pre style={{ whiteSpace: 'pre-wrap' }}>{edit.diff}</pre></details>)}
      {result.limitations?.map((item, i) => <p key={i}>限制：{item}</p>)}
      {result.application_status && <p>原项目尚未修改、真实测试未执行。可以在下方进行副本模拟演练。</p>}
    </div>}
    <SandboxSimulationSection taskId={taskId} proposal={result} isConnected={isConnected} />
  </section>;
}
