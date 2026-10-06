import React, { useEffect, useRef, useState } from 'react';
import { Alert, Button, Checkbox, Input, message } from 'antd';

// 只展示纯文本候选，不执行模型返回的 HTML、脚本或审批指令。
export default function PlannerCandidateSection({ taskId, scope, disabled, request, onConfirm }) {
  const [clarification, setClarification] = useState('');
  const [result, setResult] = useState(null);
  const [busy, setBusy] = useState(false);
  const [errorText, setErrorText] = useState('');
  const [allowCloud, setAllowCloud] = useState(false);
  const identity = JSON.stringify({ taskId, scope, clarification, allowCloud });
  const active = useRef(identity);
  active.current = identity;
  useEffect(() => { setResult(null); setErrorText(''); }, [identity]);
  useEffect(() => { setClarification(''); setAllowCloud(false); }, [taskId]);
  const generate = async () => {
    const requested = identity;
    setBusy(true); setResult(null); setErrorText('');
    try {
      const task = await request(`/tasks/${taskId}`);
      if (active.current !== requested) return;
      const data = await request(`/tasks/${taskId}/plan-candidate`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ expected_version: task.version, ...scope, clarification, allow_cloud: allowCloud }),
      });
      // 切换任务、修改范围或补充说明后，旧响应不能重新出现。
      if (active.current === requested) setResult(data);
    } catch (error) {
      // Toast 很快消失，窄侧栏中必须保留失败原因，让用户知道如何恢复。
      if (active.current === requested) { setErrorText(error.message); message.error(error.message); }
    } finally { setBusy(false); }
  };
  return <div className="planner-candidate">
    <Alert type="info" showIcon message="模型辅助规划（试用）"
      description="使用设置中选择的模型。仅发送任务目标、补充说明和填写的操作范围，不自动发送文件正文或记忆。生成建议不会执行操作。" />
    <Checkbox checked={allowCloud} onChange={(event) => setAllowCloud(event.target.checked)}>
      允许向 DeepSeek 云端发送以上信息（含目录与文件名，可能产生 API 费用）
    </Checkbox>
    <Input.TextArea aria-label="规划补充说明" value={clarification} maxLength={2000}
      onChange={(event) => setClarification(event.target.value)}
      placeholder="用大白话补充希望怎么完成；应用和文件范围请在上方确认" autoSize={{ minRows: 2, maxRows: 5 }} />
    <Button disabled={disabled || !taskId} loading={busy} onClick={generate}>仅生成候选建议</Button>
    {errorText && <Alert type="error" showIcon message="候选未生成" description={errorText} />}
    {result?.status === 'needs_clarification' && <Alert type="warning" message="还需要你确认"
      description={<ul>{result.questions.map((q, index) => <li key={index}>{q}</li>)}</ul>} />}
    {['rejected', 'unavailable'].includes(result?.status) && <Alert type="warning"
      message={result.status === 'unavailable' ? '模型暂不可用' : '候选未通过安全校验'}
      description="没有创建执行计划。请核对应用或文件范围，补充说明后重试。" />}
    {result?.status === 'candidate_ready' && <>
      <pre style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere', maxHeight: 240, overflow: 'auto' }}>
        {JSON.stringify(result.candidate.plan, null, 2)}
      </pre>
      <Button disabled={disabled || busy} onClick={() => onConfirm(result.candidate)}>
        确认候选并进入安全预演
      </Button>
      <small>这不是执行授权；真实操作仍需另行精确审批。</small>
    </>}
  </div>;
}
