import React from 'react';
import { activityNarrative } from '../utils/activityNarrative.mjs';

const labels = { target_path: '目标目录', source_path: '读取目录', workspace_path: '工作副本目录',
  revision: '检查点', file_hashes: '本次文件及 SHA256', original_hashes: '原始文件 SHA256',
  saved_files: '已保存文件', file_operations: '副本相对原项目的变更（不等于已保存）', plan_sha256: '确认方案摘要', resource_scope: '授权资源范围',
  parameter_hash: '参数摘要', approval_id: '审批编号', dry_run: '是否只读预演',
  started_at: '开始时间', finished_at: '完成时间', error_code: '错误原因', command_record: '命令记录',
  invocation: '实际 Runner 调用（argv / 工作目录 / PID）', run_id: '运行编号',
  evidence_sha256: '证据摘要', tests_passed: '测试是否通过', verifier_passed: '隔离验证是否通过',
  exit_code: '退出码', rejected_edit: '被拒绝的改动（仅摘要，未应用）', note: '说明' };

export default function ActivityDetails({ item }) {
  const view = activityNarrative(item);
  const invocation = item.details?.invocation;
  return <details style={{ marginTop: 8, maxWidth: '100%' }}><summary>查看具体做了什么</summary>
    <p><strong>做了什么：</strong>{view.title}</p>
    <p><strong>结果怎样：</strong>{view.result}。{view.explanation}</p>
    <p><strong>操作位置：</strong>{view.location}</p>
    {view.changes.length > 0 && <><strong>工作副本里的改动（不代表已保存）：</strong><ul>{view.changes.map((change, i) =>
      <li key={i}>{({ create: '新增', modify: '修改', delete: '删除' })[change.action] || '变更'}：{change.path}</li>)}</ul></>}
    <p><strong>保存情况：</strong>{view.saved.length ? `截至这条记录，已保存：${view.saved.join('、')}` : '这条记录没有提供已保存文件，不能据此判断原项目发生了变化。'}</p>
    <p><strong>运行命令：</strong>{invocation?.process_started && Array.isArray(invocation.argv)
      ? '已启动下面的隔离执行程序，参数按实际记录展示（不是让你复制执行）。' : '这条记录没有提供实际命令；普通接口请求不等于运行命令。'}</p>
    {invocation?.process_started && Array.isArray(invocation.argv) && <pre style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{invocation.argv.map(arg => JSON.stringify(arg)).join(' ')}</pre>}
    <details><summary>技术详情（排查问题时使用）</summary>
    <p>任务编号：{item.task_id || '未关联'} · 记录编号：{item.id}</p>
    <p>原始名称：{item.name} · 操作：{item.operation} · 工具：{item.tool || '未记录'} · 状态：{item.status}</p>
    <p>原始说明：{item.message}</p>
    {Object.entries(item.details || { note: '该历史来源没有操作详情，不能从聊天内容推测执行行为。' }).map(([key, value]) =>
      <div key={key}><strong>{labels[key] || key}</strong><pre style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere', maxHeight: 240, overflow: 'auto' }}>
        {value == null ? '未记录 / 不适用' : typeof value === 'object' ? JSON.stringify(value, null, 2) : String(value)}
      </pre></div>)}
    </details>
  </details>;
}
