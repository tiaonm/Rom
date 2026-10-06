import React, { useEffect, useRef, useState } from 'react';
import { Alert, Button, Checkbox, Input, Select, Tag } from 'antd';

const API = 'http://localhost:32684/api/v2';
const SAVED = 'xing-shu:read-report-task';
const TERMINAL = new Set(['succeeded', 'failed', 'cancelled', 'timed_out']);

/** 两类报告共用持久 Task，只缓存任务 ID；正文、审批以服务端为准。 */
export default function ProjectInspectionSection() {
  const [path, setPath] = useState('');
  const [mode, setMode] = useState('project.inspect');
  const [consent, setConsent] = useState(false);
  const [busy, setBusy] = useState(false);
  const [taskId, setTaskId] = useState(() => localStorage.getItem(SAVED) || '');
  const [restoreId, setRestoreId] = useState('');
  const [result, setResult] = useState(null);
  const [error, setError] = useState('');
  const [goal, setGoal] = useState('');
  const [questions, setQuestions] = useState('');
  const [allowModel, setAllowModel] = useState(false);
  const [summary, setSummary] = useState(null);
  const summaryKey = useRef(null);
  const key = useRef(null);
  async function request(url, body, idempotency) {
    const response = await fetch(API + url, {
      method: body === undefined ? 'GET' : 'POST',
      headers: { 'Content-Type': 'application/json', ...(idempotency ? { 'Idempotency-Key': idempotency } : {}) },
      ...(body === undefined ? {} : { body: JSON.stringify(body) }),
    });
    const data = await response.json();
    if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : data.message || '请求失败，请刷新查看任务');
    return data.data;
  }
  useEffect(() => {
    if (!taskId) return undefined;
    let cancelled = false;
    let timer;
    async function poll() {
      try {
        const snapshot = await request('/tasks/' + encodeURIComponent(taskId) + '/orchestration');
        if (cancelled) return;
        if (!['project.inspect', 'materials.digest'].includes(snapshot.template_id)) throw new Error('该任务不是只读报告任务');
        setResult(snapshot); setError('');
        const savedSummary = await request('/tasks/' + encodeURIComponent(taskId) + '/report-summary');
        if (cancelled) return;
        setSummary(savedSummary);
        localStorage.setItem(SAVED, taskId);
        if (!TERMINAL.has(snapshot.task_status)) timer = setTimeout(poll, 2000);
      } catch (failure) { if (!cancelled) setError(failure.message); }
    }
    poll();
    return () => { cancelled = true; clearTimeout(timer); };
  }, [taskId]);
  async function start() {
    setBusy(true); setError('');
    // 网络结果不明时保留同一键，重试不会重复创建任务；修改输入后才换键。
    key.current ||= crypto.randomUUID();
    try {
      const snapshot = await request('/orchestrations', {
        goal: goal.trim() || (mode === 'project.inspect' ? '生成带来源的项目只读分析报告' : '生成带来源的本地资料摘录报告'),
        template_id: mode, intent: { root_path: path.trim(), allow_read: consent }, max_runtime_seconds: 600,
      }, key.current);
      setResult(snapshot); setTaskId(snapshot.task_id); setSummary(null); summaryKey.current = null; setAllowModel(false);
    } catch (failure) { setError(failure.message); }
    finally { setBusy(false); }
  }
  async function act(action) {
    setBusy(true); setError('');
    try {
      const snapshot = await request('/tasks/' + taskId + '/orchestration/' + action, {}, 'report-' + action + '-' + taskId);
      setResult(snapshot);
    } catch (failure) { setError(failure.message); }
    finally { setBusy(false); }
  }
  function download(text, name, mime) {
    // 浏览器显式下载；不向来源目录写入，不将不可信 Markdown 渲染成 HTML。
    const url = URL.createObjectURL(new Blob([text], { type: mime }));
    const link = document.createElement('a'); link.href = url; link.download = name;
    link.click(); setTimeout(() => URL.revokeObjectURL(url), 1000);
  }
  async function understand() {
    setBusy(true); setError('');
    try {
      const value = await request('/report-requests/interpret', { text: goal });
      setQuestions(value.questions.join(' '));
      if (value.template_id) { setMode(value.template_id); setConsent(false); key.current = null; }
    } catch (failure) { setError(failure.message); }
    finally { setBusy(false); }
  }
  async function summarize() {
    setBusy(true); setError('');
    // 刷新或重启后继续同一请求，避免结果不明时换键重复计费；缓存不含资料正文。
    if (!summaryKey.current || summaryKey.current.task !== taskId) {
      const savedKey = localStorage.getItem('xing-shu:summary-request:' + taskId) || crypto.randomUUID();
      summaryKey.current = { task: taskId, key: savedKey };
      localStorage.setItem('xing-shu:summary-request:' + taskId, savedKey);
    }
    try {
      const value = await request('/tasks/' + taskId + '/report-summary', { allow_model: allowModel, allow_cloud: allowModel }, summaryKey.current.key);
      setSummary(value);
    } catch (failure) { setError(failure.message); }
    finally { setBusy(false); }
  }
  const report = result?.report_result;
  const active = Boolean(result && !TERMINAL.has(result.task_status));
  return <section style={{ display: 'grid', gap: 12, minWidth: 0 }}>
    <h3>资料与项目报告</h3>
    <Alert type="info" message="本机读取 → 来源预演 → 精确审批 → 报告与独立验证"
      description="支持 TXT、Markdown、文本 PDF、DOCX；本地报告不调用模型。可在报告完成后另行允许模型解读。" />
    <Input.TextArea aria-label="任务需求" value={goal} maxLength={2000} disabled={busy || active} placeholder="说说你需要什么，例如：帮我总结资料里的主要要求，并指出有哪些矛盾"
      onChange={(event) => { setGoal(event.target.value); key.current = null; }} />
    <Button disabled={busy || active} onClick={understand}>理解需求并选择报告类型</Button>
    {questions && <Alert type="info" message={questions} />}
    <Select aria-label="报告类型" value={mode} disabled={busy || active} onChange={(value) => { setMode(value); setConsent(false); key.current = null; }}
      options={[{ value: 'project.inspect', label: '项目只读分析' }, { value: 'materials.digest', label: '资料汇总（本地摘录）' }]} />
    <label>目录完整路径<Input value={path} disabled={busy || active} placeholder="填写本机具体目录的完整路径"
      onChange={(event) => { setPath(event.target.value); setConsent(false); key.current = null; }} /></label>
    <Checkbox checked={consent} disabled={busy || active} onChange={(event) => { setConsent(event.target.checked); key.current = null; }}>允许只读访问此目录，并在本机任务库保存来源摘录</Checkbox>
    <Button type="primary" loading={busy} disabled={active || !path.trim() || !consent} onClick={start}>创建报告任务并预演</Button>
    <Input.Search aria-label="恢复报告任务" placeholder="粘贴历史报告任务 ID 恢复查看" value={restoreId}
      onChange={(event) => setRestoreId(event.target.value)} onSearch={() => { if (restoreId.trim()) { setResult(null); setTaskId(restoreId.trim()); } }} enterButton="恢复" />
    {error && <Alert type="error" showIcon message={error} />}
    {result && <>
      <span style={{ overflowWrap: 'anywhere' }}>任务：{result.task_id}</span>
      <Tag>{result.task_status} · {result.phase}</Tag>
      <span style={{ overflowWrap: 'anywhere' }}>来源目录：{result.intent.root_path}</span>
      <Button disabled={busy} onClick={() => act('advance')}>刷新并继续到安全边界</Button>
      {result.pending_approval && <>
        <Alert type="warning" message="请核对来源后批准生成报告"
          description={'仅限上述目录，参数哈希：' + result.pending_approval.parameter_hash + '。来源改变会停止，不会自动接受变化。'} />
        <Button type="primary" disabled={busy} onClick={() => act('approve')}>批准本次报告生成</Button>
        <Button danger disabled={busy} onClick={() => act('deny')}>拒绝并停止</Button>
      </>}
      {result.jobs.filter((job) => job.last_error_code).map((job) => <Alert key={job.job_id} type="error" message={job.last_error_code} />)}
      {report && !report.available && <Alert type="warning" message={report.reason} />}
      {report?.available && <>
        <Tag color={report.status === 'partial' || !report.sources.length ? 'orange' : 'green'}>{report.status} · {report.sources.length} 个来源 · 验证：{report.verification}</Tag>
        <Alert type="info" message="验证仅证明来源与报告完整性，不证明语义正确性或程序能运行" />
        <small>任务成功仅表示本地报告闭环完成，不代表原始自然语言需求的业务目标已经全部达成。</small>
        <Button onClick={() => download(JSON.stringify({ task_id: taskId, ...report }, null, 2), '报告来源与观察.json', 'application/json')}>下载来源与观察记录</Button>
        {report.artifact && <>
          <Button onClick={() => download(report.artifact.content, '任务报告.md', 'text/markdown;charset=utf-8')}>下载 Markdown 报告</Button>
          <pre style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere', maxHeight: 420, overflowY: 'auto', margin: 0 }}>{report.artifact.content}</pre>
        </>}
        {result.task_status === 'succeeded' && <>
          <Checkbox checked={allowModel} onChange={(event) => setAllowModel(event.target.checked)}>
            允许本次向当前配置模型发送任务目标和最多 20 份来源的前 400 字摘录；DeepSeek 会外发至官方服务并可能计费
          </Checkbox>
          <Button disabled={busy || !allowModel} onClick={summarize}>生成或查看本次模型解读</Button>
          <Button disabled={busy} onClick={() => {
            if (!window.confirm('开始新的模型请求？可能再次计费；如果只是等待结果，请使用刷新结果。')) return;
            const nextKey = crypto.randomUUID();
            summaryKey.current = { task: taskId, key: nextKey };
            localStorage.setItem('xing-shu:summary-request:' + taskId, nextKey);
            setAllowModel(false); setSummary(null);
          }}>准备新一轮解读</Button>
          <Button disabled={busy} onClick={async () => { try { setSummary(await request('/tasks/' + taskId + '/report-summary')); } catch (failure) { setError(failure.message); } }}>刷新解读结果</Button>
          {summary && <>
            <Tag>模型解读：{summary.status}</Tag>
            <Alert type="warning" message="模型结论未经事实验证，不形成执行授权。请对照来源人工核对。" />
            <pre style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{JSON.stringify(summary, null, 2)}</pre>
            <Button onClick={() => download(JSON.stringify(summary, null, 2), '带引用的模型解读.json', 'application/json')}>下载模型解读</Button>
            <Button danger disabled={busy} onClick={async () => {
              if (!window.confirm('删除本任务所有模型解读正文？本地原始报告会保留，删除后无法恢复。')) return;
              setBusy(true);
              try { setSummary(await request('/tasks/' + taskId + '/report-summary/forget', {})); }
              catch (failure) { setError(failure.message); }
              finally { setBusy(false); }
            }}>删除本任务模型解读</Button>
          </>}
        </>}
        <details><summary>来源清单与未读取项</summary><pre style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{JSON.stringify({ sources: report.source_manifest, omitted: report.omitted }, null, 2)}</pre></details>
      </>}
    </>}
  </section>;
}
