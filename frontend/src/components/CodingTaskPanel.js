import React, { useEffect, useState } from 'react';
import { Alert, Button, Checkbox, Input, Select, Spin, Modal } from 'antd';
import useCodingTask, { phaseLabels } from './useCodingTask';
import ProjectSpace from './ProjectSpace';
import ProjectDirectoryPicker from './ProjectDirectoryPicker';
import RepositoryEvaluationPanel from './RepositoryEvaluationPanel';
import RepositoryProjectPanel from './RepositoryProjectPanel';
import './CodingTaskPanel.css';

export default function CodingTaskPanel({ conversationId, seed, isConnected, visible = true, onSnapshot, onClose }) {
  const c = useCodingTask({ conversationId, seed, isConnected, visible, onSnapshot });
  const { task, form, preview, tab, busy, running } = c;
  const [selectedFile, setSelectedFile] = useState('');
  const [details, setDetails] = useState(false);
  const [saveConfirmed, setSaveConfirmed] = useState(false);
  const [destination, setDestination] = useState('');
  useEffect(() => { setDestination(task?.target_path || ''); }, [task?.task_id, task?.target_path]);
  const deleteHistory = item => Modal.confirm({ title: '从编程历史删除这个任务？',
    content: `${item.goal}。只移出历史列表；已保存项目不变，工作副本与执行证据保留用于审计。这不是删除项目文件。`,
    okText: '删除历史记录', cancelText: '取消', okButtonProps: { danger: true },
    onOk: () => c.removeHistory(item.task_id) });
  useEffect(() => { setSelectedFile(''); setDetails(false); setSaveConfirmed(false); }, [c.taskId, task?.review_sha256]);
  const files = task ? (task.file_list?.length ? task.file_list.map(f => f.path) : task.planned_files) : form.files.split(/[\n,，]/).map(s => s.trim()).filter(Boolean);
  const selected = files.includes(selectedFile) ? selectedFile : files[0];
  const change = task?.changes?.find(item => item.path === selected);
  const errors = [...new Set([task?.error, ...(task?.evidence?.errors || []), ...(task?.browser_errors || []), ...c.previewErrors].filter(Boolean))];
  const projectName = (task?.target_path || form.target_path).split(/[\\/]/).filter(Boolean).pop() || '新项目';
  const attention = ['failed', 'interrupted', 'save_interrupted', 'cancelled'].includes(task?.phase);
  const stage = !task || task.phase === 'planned' ? 0 : task.phase === 'saving' || task.phase === 'save_interrupted' || task.phase === 'saved' ? 3 : running || (attention && !task.revision) ? 1 : 2;
  const tabs = [['space', '项目空间'], ['changes', '代码差异'], ['preview', '预览'], ['issues', '问题', errors.length], ['activity', '记录']];
  const cannotStart = !isConnected || !c.confirmed || !c.modelConfigured || (c.cloud && !c.allowCloud);
  const canPreview = task?.profile === 'web' && task?.revision > 0 && !running;
  return <section className="coding-panel" hidden={!visible} aria-label="编程工作区">
    <header className="coding-panel__header">
      <div className="coding-panel__identity"><span className="coding-panel__symbol">⌘</span><div><small>PROJECT STUDIO</small><h2>{projectName}</h2></div></div>
      <div className="coding-panel__header-actions"><Button size="small" onClick={() => setDetails(v => !v)} aria-expanded={details}>任务详情</Button><Button size="small" onClick={onClose} aria-label="收起编程工作区">收起</Button></div>
    </header>
    <ol className="coding-steps" aria-label="任务进度">{['确认范围', '编写与验证', '预览与审阅', '确认保存'].map((label, index) => <li key={label} className={stage === index ? attention ? 'is-attention' : 'is-current' : stage > index ? 'is-done' : ''} aria-current={stage === index ? 'step' : undefined}><span>{stage === index && attention ? '!' : stage > index ? '✓' : index + 1}</span>{label}</li>)}</ol>
    <RepositoryEvaluationPanel isConnected={isConnected} />
    <RepositoryProjectPanel isConnected={isConnected} />
    {c.error && <Alert className="coding-panel__alert" type="error" showIcon message={c.error} action={<Button size="small" onClick={c.retry} disabled={busy}>刷新状态</Button>} />}
    {!isConnected && <Alert type="warning" message="本地服务未连接，任务不会执行。重连后将恢复状态。" />}
    {details && <div className="coding-contract" aria-label="编程任务详情">
      <b>本次编程的边界</b><p>{task?.goal || c.goal || '请先描述开发目标'}</p>
      <dl><dt>目标目录</dt><dd>{task?.target_path || form.target_path || '尚未选择'}</dd><dt>文件范围</dt><dd>{files.join(' · ') || '待读取并确认'}</dd><dt>执行方式</dt><dd>{(task?.profile || form.profile) === 'python' ? 'Windows LPAC · 固定 unittest · 30 秒/轮 · 禁止网络/子进程' : '独立来源 iframe 受限预览 · 不是操作系统沙箱 · 功能需人工验收'}</dd><dt>保存策略</dt><dd>只修改工作副本；审阅差异并确认后才写入目标目录。</dd>{task && <><dt>任务 / 模型</dt><dd>{task.task_id} · {task.provider} / {task.model}</dd></>}</dl>
      <p>编程任务有独立范围；通用任务的锚点和记忆不会替代这里的授权。</p>
    </div>}
    {c.taskId && !task ? <div className="coding-panel__loading"><Spin spinning={!c.error} /><p>{c.error ? '任务未能读取，原记录仍然保留。' : '正在恢复编程任务…'}</p><Button onClick={() => c.selectTask()}>保留记录，创建新任务</Button></div> : <>
      {!task ? <div className="coding-panel__body coding-panel__setup">
        <div className="coding-setup-heading"><span>从一句需求开始</span><h3>想一起做点什么？</h3><p>先确认范围，再让智能体在副本里开发。</p></div>
        <label className="coding-field">开发目标<Input.TextArea aria-label="开发目标" value={c.goal} onChange={e => c.setGoal(e.target.value)} autoSize={{ minRows: 2, maxRows: 4 }} maxLength={4000} placeholder="例如：做一个可玩的俄罗斯方块；修复 Python 项目中的计算错误" /></label>
        <div className="coding-type-choices" aria-label="项目类型">{[['web', '◈', '网页项目', 'HTML / JavaScript'], ['python', '⌁', 'Python 项目', '标准库 / unittest']].map(([id, icon, label, note]) => <button type="button" key={id} aria-pressed={form.profile === id} className={form.profile === id ? 'is-selected' : ''} onClick={() => c.setForm({ ...form, profile: id, files: form.mode === 'edit' ? '' : id === 'python' ? 'main.py\ntest_main.py' : 'index.html' })}><span>{icon}</span><div><b>{label}</b><small>{note}</small></div><i>{form.profile === id ? '●' : '○'}</i></button>)}</div>
        <div className="coding-panel__row"><label className="coding-field">如何开始<Select aria-label="任务类型" value={form.mode} onChange={mode => { c.setForm({ ...form, mode, target_path: mode === 'edit' ? '' : form.target_path || `${c.capabilities?.desktop || ''}\\generated-project`, files: mode === 'edit' ? '' : form.profile === 'python' ? 'main.py\ntest_main.py' : 'index.html' }); c.setAllowRead(false); }} options={[{ value: 'new', label: '新建项目（目录不存在）' }, { value: 'existing', label: '使用已有文件夹' }, { value: 'edit', label: '修改已有项目源码' }]} /></label>
        <label className="coding-field">{form.mode === 'edit' ? '已有项目目录' : '保存到哪里'}<ProjectDirectoryPicker value={form.target_path} onChange={path => { c.setForm({ ...form, target_path: path }); c.setAllowRead(false); }} onSelect={path => { c.setForm({ ...form, target_path: path, mode: form.mode === 'new' ? 'existing' : form.mode }); c.setAllowRead(false); }} disabled={busy} /></label></div>
        <details className="coding-scope"><summary>文件范围 <span>{files.length ? files.join(' · ') : '读取后逐项确认'}</span></summary><label className="coding-field">允许编辑的文件（每行一个相对路径）<Input.TextArea value={form.files} onChange={e => c.setForm({ ...form, files: e.target.value })} autoSize={{ minRows: 2, maxRows: 6 }} placeholder="已有项目留空：读取支持类型的源码；需要新增文件时列出完整范围。" /></label></details>
        {form.profile === 'python' && c.capabilities?.python_runner && <Alert type={c.capabilities.python_runner.execution_supported ? 'info' : 'warning'} message={`Python 隔离执行：${c.capabilities.python_runner.label}`} description="固定 unittest 测试，无网络、无依赖安装；每轮保留日志、JUnit 和验证证据。" />}
        {c.capabilities && <Alert type={c.capabilities.model_configured ? 'success' : 'warning'} message={c.capabilities.model_configured ? `模型已配置：${c.capabilities.provider} / ${c.capabilities.model}` : '当前没有可用的对话模型'} description={c.capabilities.model_message} />}
        <p className="coding-hint">源码容量：{c.capabilities?.limits?.source_files || 128} 个文件 / {Math.round((c.capabilities?.limits?.source_bytes || 524288) / 1024)} KiB。模型单轮输出另有 token 预算；32 KiB 仅是 Python 测试日志上限，不是代码长度。</p>
        {(form.mode === 'edit' || form.mode === 'existing') && <Checkbox checked={c.allowRead} onChange={e => c.setAllowRead(e.target.checked)}>{form.mode === 'edit' ? '允许读取此目录支持类型的源码建立快照；已有测试保持不变' : '允许读取已有源码；未勾选时只在目标文件不存在时创建清单内文件'}</Checkbox>}
        {c.history.length > 0 && <details className="coding-history"><summary>管理历史项目 <span>{c.history.length} 个任务</span></summary>{c.history.map(item => <div key={item.task_id} style={{ display: 'flex', gap: 8, alignItems: 'center', margin: '8px 0' }}><Button style={{ flex: 1, textAlign: 'left', overflow: 'hidden' }} title={item.goal} onClick={() => c.selectTask(item.task_id)} disabled={busy}>{item.goal.slice(0, 40)} · {phaseLabels[item.phase] || item.phase}</Button><Button danger disabled={busy || ['running', 'cancelling', 'saving', 'save_interrupted'].includes(item.phase)} onClick={() => deleteHistory(item)}>删除</Button></div>)}</details>}
      </div> : <>
        <div className="coding-panel__task-strip"><span className={`coding-phase is-${task.phase}`} role="status"><i />{phaseLabels[task.phase] || task.phase}</span><span>已执行 {task.rounds.length} 轮 · 累计不限 · 检查点 {task.revision || '—'}</span></div>
        <nav className="coding-tabs" aria-label="编程视图">{tabs.map(([id, label, count]) => <button type="button" key={id} aria-pressed={tab === id} className={tab === id ? 'is-selected' : ''} onClick={() => c.setTab(id)}>{label}{count > 0 && <em>{count}</em>}</button>)}</nav>
        <div className="coding-panel__body">
          {tab === 'space' && <>
            <ProjectSpace files={files} changes={task.changes || []} selected={selected} onSelect={setSelectedFile} planned={!task.revision} />
            <div className="coding-file-inspector"><div><small>{task.revision ? '工作副本中的文件' : '计划文件 · 尚未生成'}</small><b>{selected || '等待文件'}</b></div><Button size="small" onClick={() => c.setTab('changes')} disabled={!change}>查看差异 ↗</Button></div>
            <p className="coding-goal">{task.goal}</p>
            <p className="coding-hint">{task.phase === 'planned' ? '下面的确认只授权在副本里开发，不会立即保存到原目录。' : '文件空间展示真实范围；节点位置只用于浏览，不代表代码依赖关系。'}</p>
          </>}
          {tab === 'changes' && <div className="coding-changes"><aside aria-label="项目文件">{files.map(path => <button type="button" key={path} title={path} className={selected === path ? 'is-selected' : ''} onClick={() => setSelectedFile(path)}>{path}</button>)}</aside><div><header><b>{selected || '暂无文件'}</b><small>当前检查点的累计差异</small></header>{change ? <pre aria-label="文件代码差异">{change.diff}</pre> : <p className="coding-hint">{task.revision ? '此文件没有修改。' : '代码尚未生成，确认方案后会显示真实差异。'}</p>}</div></div>}
          <div className="coding-preview" hidden={tab !== 'preview'}>
            {task.profile === 'python' ? <Evidence task={task} /> : <>
              <div className="coding-preview__toolbar"><span>受限网页预览 · 点击画面操作</span><Button size="small" onClick={c.openPreview} disabled={!canPreview || busy}>{preview ? '重新加载' : '打开预览'}</Button></div>
              {preview ? <iframe key={`${preview.taskId}:${preview.revision}:${preview.loadId}`} ref={c.iframe} title="项目受限预览" sandbox="allow-scripts" referrerPolicy="no-referrer" allow="camera 'none'; microphone 'none'; geolocation 'none'; clipboard-read 'none'; clipboard-write 'none'" srcDoc={preview.html} /> : <div className="coding-empty-preview"><span>▷</span><p>{running ? '正在生成与检查代码，完成后可预览。' : '生成网页后，在这里操作并验收。'}</p></div>}
              <p className="coding-hint">预览不能访问父页面或本机控制接口；浏览器预览不等同于操作系统隔离。</p>
              {c.previewErrors.length > 0 && <Alert type="error" message="网页运行发现错误" description={c.previewErrors.join('\n')} />}
              {task.phase === 'saved' && c.previewErrors.length > 0 && <p className="coding-hint">已保存的任务不会继续修复；请点击下方“继续修改此项目”，在新副本中处理这些问题。</p>}
            </>}
          </div>
          {tab === 'issues' && <div className="coding-issues"><h3>{errors.length ? `${errors.length} 项需要关注` : '暂无已报告错误'}</h3>{errors.map((e, i) => <pre key={i}>{e}</pre>)}<Evidence task={task} /><label className="coding-field">补充需求 / 修复建议<Input.TextArea aria-label="修复反馈" value={c.feedback} onChange={e => c.setFeedback(e.target.value)} maxLength={4000} autoSize={{ minRows: 3, maxRows: 6 }} placeholder="描述看到的问题、期望行为或粘贴报错。不会扩大已确认的文件范围。" /></label>{!c.canContinue && !running && <p className="coding-hint">{task.phase === 'saved' ? '项目已保存，可创建后续修改任务。' : '本任务无法继续执行；可保留记录并新建任务，重新确认范围。'}</p>}</div>}
          {tab === 'activity' && <div className="coding-activity"><h3>执行记录</h3>{task.rounds.map(r => <details key={r.round}><summary>第 {r.round} 轮 · {({ generating: '生成中', validating: '验证中', verified: '测试通过', checked: '检查完成', rejected: '补丁被拒绝', failed: '失败' })[r.status] || r.status}</summary><p>{r.summary}</p>{r.error && <pre>{r.error}</pre>}{r.verification && <pre>{JSON.stringify(r.verification, null, 2)}</pre>}</details>)}<ol>{task.events.map(e => <li key={e.sequence}><time>{new Date(e.time * 1000).toLocaleTimeString()}</time><span>{e.message}</span></li>)}</ol><p className="coding-hint">这里只展示真实执行记录，不提供未经验证的版本回退。</p></div>}
        </div>
      </>}
      <footer className="coding-panel__footer">
        {c.canContinue && <div className="coding-approval"><Checkbox checked={c.confirmed} onChange={e => c.setConfirmed(e.target.checked)}>确认文件范围，允许在副本中持续开发与验证（无次数上限；重复无进展时暂停，可随时停止）</Checkbox>{c.cloud && <Checkbox checked={c.allowCloud} onChange={e => c.setAllowCloud(e.target.checked)}>允许需求、范围内源码与日志发送到 {task.provider} / {task.model}，持续调用可能产生 API 费用</Checkbox>}</div>}
        {task?.phase === 'review' && <div style={{ width: '100%' }}><label className="coding-field">保存目录<ProjectDirectoryPicker value={destination} disabled={busy || Object.keys(task.original_hashes || {}).length > 0} onChange={path => { setDestination(path); setSaveConfirmed(false); }} /></label>{destination !== task.target_path && <Button disabled={busy} onClick={() => c.setDestination(destination)}>检查并确认新保存位置</Button>}<Checkbox disabled={destination !== task.target_path} checked={saveConfirmed} onChange={e => setSaveConfirmed(e.target.checked)}>已审阅代码差异，确认写入 {task.target_path}</Checkbox>{Object.keys(task.original_hashes || {}).length > 0 && <p>修改已有源码时，保存到创建任务时选择的原项目；不会绕过原文件冲突检查。</p>}</div>}
        {task?.phase === 'saved' && <p className="coding-saved">✓ 已保存到 <span>{task.target_path}</span></p>}
        <div className="coding-panel__footer-actions">
          <small>{running ? '任务在后台执行，可继续对话。' : task?.phase === 'saved' ? '文件哈希已核对' : '工作副本 · 确认后才保存'}</small>
          {task && !running && <Button size="small" disabled={busy} onClick={() => c.selectTask()}>新任务</Button>}
          {task && !running && <Button danger size="small" disabled={busy || task.phase === 'save_interrupted'} onClick={() => deleteHistory(task)}>删除历史</Button>}
          {!task && <Button type="primary" loading={busy} disabled={!isConnected || !c.goal.trim() || !form.target_path.trim() || (form.mode === 'edit' && !c.allowRead)} onClick={c.prepare}>检查范围，生成方案 →</Button>}
          {task?.phase === 'planned' && <Button type="primary" loading={busy} disabled={cannotStart} onClick={() => c.start()}>开始开发 →</Button>}
          {running && <Button danger disabled={busy || !isConnected || task.phase !== 'running'} onClick={c.cancel}>{task.phase === 'saving' ? '正在安全保存' : task.phase === 'cancelling' ? '正在停止' : '停止任务'}</Button>}
          {c.canContinue && task?.phase !== 'planned' && <Button loading={busy} disabled={cannotStart} onClick={() => c.start()}>继续修复</Button>}
          {task?.phase === 'preview' && <Button type="primary" disabled={!isConnected || busy || !c.previewLoaded || c.previewErrors.length > 0 || errors.length > 0} onClick={c.accept}>确认预览符合要求</Button>}
          {task?.phase === 'review' && <Button type="primary" loading={busy} disabled={!isConnected || !saveConfirmed || destination !== task.target_path} onClick={c.publish}>确认保存</Button>}
          {task?.phase === 'saved' && <Button type="primary" onClick={c.continueProject}>继续修改此项目 →</Button>}
        </div>
      </footer>
    </>}
  </section>;
}

function Evidence({ task }) {
  const [downloadError, setDownloadError] = useState('');
  const download = async () => {
    setDownloadError('');
    try {
      const response = await fetch(`http://localhost:32684/api/v2/coding/tasks/${task.task_id}/evidence`);
      if (!response.ok) throw new Error('证据包读取失败，请刷新任务后重试');
      const url = URL.createObjectURL(await response.blob());
      const a = document.createElement('a'); a.href = url; a.download = 'python-evidence.zip';
      a.click(); setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (error) { setDownloadError(error.message); }
  };
  const evidence = task.evidence;
  if (!evidence) return <p className="coding-hint">尚未产生验证结果。</p>;
  return <div className="coding-evidence"><b>{task.profile === 'python' ? evidence.tests_passed ? '真实 Python 测试通过' : '测试或隔离验证未通过' : evidence.manual_accepted ? '网页功能已由你验收' : '网页功能仍需你操作验收'}</b>
    {evidence.test_report && <p>运行 {evidence.test_report.tests_run} 项测试 · 失败 {evidence.test_report.failures} · 错误 {evidence.test_report.errors}</p>}
    {task.profile === 'python' && <p>隔离验证：{evidence.verifier_passed ? '通过' : '未通过'}；原项目未变化：{evidence.original_scope_unchanged ? '是' : '未确认'}。</p>}
    {task.profile === 'python' && evidence.native && <p>执行结果：{({ exited: '已退出', timed_out: '已超时并停止', cancelled: '已取消', output_limit: '输出达到上限', setup_or_runner_failed: '隔离启动失败' })[evidence.native.status] || evidence.native.status} · 退出码 {evidence.native.exit_code} · 清理{evidence.native.cleanup_verified && evidence.native.profile_deleted ? '已验证' : '未确认'}</p>}
    {evidence.artifact_hashes && <Button size="small" onClick={download}>下载执行证据（日志 / JUnit / 清单）</Button>}
    {downloadError && <p role="alert">{downloadError}</p>}
    {(evidence.stdout_excerpt || evidence.stderr_excerpt) && <details><summary>stdout / stderr</summary><pre>{evidence.stdout_excerpt}{'\n'}{evidence.stderr_excerpt}</pre></details>}
  </div>;
}
