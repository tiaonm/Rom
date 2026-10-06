import React, { useEffect, useMemo, useState } from 'react';
import { Alert, Button, Empty, Input, Modal, Segmented, Select, Spin, Tag, message } from 'antd';
import { AimOutlined, ExperimentOutlined, HistoryOutlined, PlusOutlined, SafetyCertificateOutlined, SaveOutlined } from '@ant-design/icons';
import './TaskAnchorPanel.css';
import MemoryContextSection from './MemoryContextSection';
import TrustedOrchestrationSection from './TrustedOrchestrationSection';
import ProjectInspectionSection from './ProjectInspectionSection';
import CapabilitySequenceSection from './CapabilitySequenceSection';

const API_ROOT = 'http://localhost:32684/api/v2';
const TITLE_STORAGE_KEY = 'astra-task-display-titles';
const EMPTY_FORM = {
  current_understanding: '', entities: '', confirmed_decisions: '', hard_constraints: '',
  soft_preferences: '', prohibitions: '', open_questions: '', source_refs: '',
  acceptance_conditions: '', expected_outputs: '', completion_definition: '',
};
const STATUS_LABELS = {
  created: '已创建', planning: '规划中', ready: '已就绪', running: '执行中', paused: '已暂停',
  succeeded: '已完成', failed: '失败', cancelled: '已取消', timed_out: '已超时',
};
const TAB_ITEMS = [
  { key: 'inspection', label: '只读报告', icon: <SafetyCertificateOutlined /> },
  { key: 'memory', label: '记忆', icon: <ExperimentOutlined /> },
  { key: 'planning', label: '任务规划', icon: <AimOutlined /> },
  { key: 'execution', label: '可信执行', icon: <SafetyCertificateOutlined /> },
  { key: 'sequence', label: '组合任务', icon: <SafetyCertificateOutlined /> },
];
const PLAN_TEMPLATES = {
  files: {
    label: '文件整理', current_understanding: '整理指定目录中的文件，并保持内容完整',
    hard_constraints: '只处理用户明确选择的目录\n不覆盖已有文件', prohibitions: '不删除源文件\n不访问目录范围之外的路径',
    expected_outputs: '整理结果清单\n失败项目列表', acceptance_conditions: '计划中的文件全部得到核验\n实际结果与预演清单一致',
  },
  application: {
    label: '应用启动', current_understanding: '启动用户指定且已加入白名单的本地应用',
    hard_constraints: '应用必须位于已批准白名单\n启动参数必须与审批内容一致', prohibitions: '不启动未登记程序\n不复用已经消费的授权',
    expected_outputs: '应用进程启动结果\n独立验证证据', acceptance_conditions: '目标进程身份与白名单一致\n启动结果已通过验证',
  },
  development: {
    label: '编程开发', current_understanding: '在指定项目范围内完成代码修改并验证行为',
    hard_constraints: '保留用户已有改动\n修改范围不超出当前任务', prohibitions: '不执行未经许可的破坏性操作\n不擅自提交或推送代码',
    expected_outputs: '可审查的代码改动\n测试或构建结果', acceptance_conditions: '需求对应行为已实现\n相关测试通过',
  },
};

const lines = (value) => value.split('\n').map((item) => item.trim()).filter(Boolean);
const text = (value) => (Array.isArray(value) ? value.join('\n') : '');

function readTaskTitles() {
  try { return JSON.parse(window.localStorage.getItem(TITLE_STORAGE_KEY) || '{}'); } catch { return {}; }
}

function parseEntities(value) {
  return lines(value).map((row, index) => {
    const [label, entityType = 'resource', entityValue = '', source = 'user', confidence = '1'] = row.split('|').map((item) => item.trim());
    return {
      entity_id: `entity-${index + 1}`, label, entity_type: entityType, value: entityValue || label,
      source, confidence: Math.max(0, Math.min(1, Number(confidence) || 0)),
    };
  });
}

function anchorToForm(anchor) {
  if (!anchor?.available || !anchor.frame || !anchor.contract) return EMPTY_FORM;
  return {
    current_understanding: anchor.frame.current_understanding || '',
    entities: (anchor.frame.entities || []).map((item) => [item.label, item.entity_type, item.value, item.source, item.confidence].join(' | ')).join('\n'),
    confirmed_decisions: text(anchor.frame.confirmed_decisions), hard_constraints: text(anchor.frame.hard_constraints),
    soft_preferences: text(anchor.frame.soft_preferences), prohibitions: text(anchor.frame.prohibitions),
    open_questions: text(anchor.frame.open_questions), source_refs: text(anchor.frame.source_refs),
    acceptance_conditions: text(anchor.contract.acceptance_conditions), expected_outputs: text(anchor.contract.expected_outputs),
    completion_definition: anchor.contract.completion_definition || '',
  };
}

async function request(path, options) {
  const response = await fetch(`${API_ROOT}${path}`, options);
  const payload = await response.json().catch(() => ({}));
  if (!response.ok) {
    const error = new Error(payload.detail || payload.message || `请求失败 (${response.status})`);
    error.status = response.status;
    throw error;
  }
  return payload.data;
}

export default function TaskAnchorPanel({ isConnected, embedded = false }) {
  const [collapsed, setCollapsed] = useState(false);
  const [tasks, setTasks] = useState([]);
  const [taskTitles, setTaskTitles] = useState(readTaskTitles);
  // 工作台和聊天共享任务选择，避免记忆、规划和执行落在不同任务上。
  const [taskId, setTaskId] = useState(() => window.localStorage.getItem('astra-chat-task-id') || '');
  const [anchor, setAnchor] = useState(null);
  const [history, setHistory] = useState([]);
  const [form, setForm] = useState(EMPTY_FORM);
  const [goal, setGoal] = useState('');
  const [activeTab, setActiveTab] = useState('execution');
  const [mode, setMode] = useState(() => window.localStorage.getItem('astra-workbench-mode') || 'simple');
  const [createOpen, setCreateOpen] = useState(false);
  const [memoryCount, setMemoryCount] = useState(0);
  const [executionSnapshot, setExecutionSnapshot] = useState(null);
  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [deletion, setDeletion] = useState(null);
  const [deleting, setDeleting] = useState(false);

  const selectedTask = tasks.find((task) => task.task_id === taskId);
  const displayTitle = taskTitles[taskId] || anchor?.frame?.current_understanding?.split('\n')[0] || (taskId ? `任务 ${taskId.slice(0, 8)}` : '尚未选择任务');
  const status = executionSnapshot?.task_status || selectedTask?.status || 'created';
  const taskOptions = useMemo(() => tasks.map((task) => ({
    value: task.task_id,
    label: `${taskTitles[task.task_id] || `任务 ${task.task_id.slice(0, 8)}`} · ${STATUS_LABELS[task.status] || task.status}`,
  })), [tasks, taskTitles]);

  const rememberTitle = (selectedTaskId, title) => {
    const normalized = title.trim().slice(0, 80);
    if (!selectedTaskId || !normalized) return;
    setTaskTitles((current) => {
      const next = { ...current, [selectedTaskId]: normalized };
      window.localStorage.setItem(TITLE_STORAGE_KEY, JSON.stringify(next));
      window.dispatchEvent(new CustomEvent('astra:task-titles', { detail: next }));
      return next;
    });
  };

  const selectTask = (value, broadcast = true) => {
    const selected = value || '';
    setTaskId(selected);
    setExecutionSnapshot(null);
    if (selected) window.localStorage.setItem('astra-chat-task-id', selected);
    else window.localStorage.removeItem('astra-chat-task-id');
    if (broadcast) window.dispatchEvent(new CustomEvent('astra:task-selection', { detail: { taskId: selected } }));
  };

  const loadTasks = async (preferredTaskId) => {
    if (!isConnected) return;
    setLoading(true);
    try {
      const data = await request(`/conversation-anchors?limit=50&selected_task_id=${encodeURIComponent(preferredTaskId || taskId || '')}`);
      const items = data.tasks || [];
      setTasks(items);
      if (data.selected_unavailable) selectTask('');
      else selectTask(preferredTaskId || taskId || '');
    } catch (error) { message.error(error.message); } finally { setLoading(false); }
  };

  const loadAnchor = async (selectedTaskId) => {
    if (!selectedTaskId || !isConnected) {
      setAnchor(null); setHistory([]); setForm(EMPTY_FORM); return;
    }
    setLoading(true);
    try {
      const [currentData, historyData] = await Promise.all([
        request(`/tasks/${selectedTaskId}/anchor`), request(`/tasks/${selectedTaskId}/anchor/history?limit=50`),
      ]);
      const current = currentData.anchor;
      setAnchor(current); setHistory(historyData.anchors || []); setForm(anchorToForm(current));
      if (current?.available && current.frame?.current_understanding && !taskTitles[selectedTaskId]) {
        rememberTitle(selectedTaskId, current.frame.current_understanding.split('\n')[0]);
      }
    } catch (error) { message.error(error.message); } finally { setLoading(false); }
  };

  useEffect(() => { void loadTasks(); }, [isConnected]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { void loadAnchor(taskId); }, [taskId, isConnected]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    const syncFromChat = (event) => selectTask(event.detail?.taskId || '', false);
    window.addEventListener('astra:task-selection', syncFromChat);
    return () => window.removeEventListener('astra:task-selection', syncFromChat);
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  const changeMode = (value) => { setMode(value); window.localStorage.setItem('astra-workbench-mode', value); };
  const setField = (name, value) => setForm((current) => ({ ...current, [name]: value }));

  const createTask = async () => {
    if (!goal.trim()) return message.warning('请先填写任务目标');
    setSaving(true);
    try {
      const data = await request('/tasks', {
        method: 'POST', headers: { 'Content-Type': 'application/json', 'Idempotency-Key': `anchor-task-${Date.now()}` },
        body: JSON.stringify({ goal: goal.trim() }),
      });
      rememberTitle(data.task.task_id, goal);
      setGoal(''); setCreateOpen(false);
      await loadTasks(data.task.task_id);
      message.success('任务已创建');
    } catch (error) { message.error(error.message); } finally { setSaving(false); }
  };

  const selectCreatedOrchestration = async (createdTaskId, createdGoal = '') => {
    if (createdGoal) rememberTitle(createdTaskId, createdGoal);
    await loadTasks(createdTaskId);
    selectTask(createdTaskId);
  };

  const saveAnchor = async () => {
    if (!taskId) return message.warning('请先选择或创建任务');
    if (!form.current_understanding.trim() || !lines(form.acceptance_conditions).length) return message.warning('任务理解和验收条件不能为空');
    setSaving(true);
    try {
      // 普通模式不强迫用户理解“完成定义”，由可验证的验收条件生成安全默认值。
      const completionDefinition = form.completion_definition.trim() || '满足全部验收条件并形成可验证结果';
      const data = await request(`/tasks/${taskId}/anchor`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'Idempotency-Key': `anchor-revision-${Date.now()}-${Math.random().toString(16).slice(2)}` },
        body: JSON.stringify({
          expected_anchor_version: anchor?.version || 0,
          frame: {
            current_understanding: form.current_understanding, entities: parseEntities(form.entities),
            confirmed_decisions: lines(form.confirmed_decisions), hard_constraints: lines(form.hard_constraints),
            soft_preferences: lines(form.soft_preferences), prohibitions: lines(form.prohibitions),
            open_questions: lines(form.open_questions), source_refs: lines(form.source_refs),
          },
          contract: {
            acceptance_conditions: lines(form.acceptance_conditions), expected_outputs: lines(form.expected_outputs),
            completion_definition: completionDefinition,
          },
        }),
      });
      setAnchor(data.anchor); setForm(anchorToForm(data.anchor));
      rememberTitle(taskId, form.current_understanding.split('\n')[0]);
      await loadAnchor(taskId);
      message.success(`任务规划 v${data.anchor.version} 已保存`);
    } catch (error) { message.error(error.message); await loadAnchor(taskId); } finally { setSaving(false); }
  };

  const previewDeletion = async () => {
    if (!taskId || saving || deleting || !isConnected) return;
    const target = { taskId, title: displayTitle, loading: true };
    setDeletion(target);
    try {
      const preview = await request(`/tasks/${taskId}/anchor/deletion-preview`);
      setDeletion({ ...target, loading: false, preview });
    } catch (error) {
      setDeletion({ ...target, loading: false, error: error.message });
    }
  };

  const deleteSelectedAnchor = async () => {
    if (!deletion?.preview?.can_delete || deleting || !isConnected) return;
    setDeleting(true);
    try {
      const data = await request(`/tasks/${deletion.taskId}/anchor`, {
        method: 'DELETE',
        headers: { 'Content-Type': 'application/json', 'Idempotency-Key': `anchor-delete-${Date.now()}-${Math.random().toString(16).slice(2)}` },
        body: JSON.stringify({ expected_sequence: deletion.preview.expected_sequence }),
      });
      if (data?.deleted !== true) throw new Error('服务未确认删除，请重新检查锚点列表。');
      const nextTitles = { ...readTaskTitles() };
      delete nextTitles[deletion.taskId];
      window.localStorage.setItem(TITLE_STORAGE_KEY, JSON.stringify(nextTitles));
      window.dispatchEvent(new CustomEvent('astra:task-titles', { detail: nextTitles }));
      window.dispatchEvent(new CustomEvent('astra:anchor-deleted', { detail: { taskId: deletion.taskId } }));
      setTasks((items) => items.filter((item) => item.task_id !== deletion.taskId));
      selectTask('');
      setDeletion(null);
      message.success('锚点及关联记忆已删除；项目文件和执行审计记录保留。');
    } catch (error) {
      setDeletion((current) => ({ ...current, error: error.message, preview: error.status === 409 ? null : current?.preview }));
    } finally {
      setDeleting(false);
    }
  };

  if (collapsed && !embedded) return <button type="button" className="task-anchor-rail" onClick={() => setCollapsed(false)}><AimOutlined /><span>任务工作台</span></button>;

  return <aside className="task-anchor-panel" aria-label="任务工作台">
    <header className="task-workbench-title">
      <div><AimOutlined /><span><b>{embedded ? '任务锚点与执行记录' : '任务工作台'}</b><small>{embedded ? '通用任务 · 与编程项目独立管理' : 'TASK WORKBENCH'}</small></span></div>
      {!embedded && <Button type="text" size="small" onClick={() => setCollapsed(true)}>收起</Button>}
    </header>
    <Spin spinning={loading}>
      <section className="task-workbench-current">
        <div className="task-workbench-current__top">
          <span><small>当前任务</small><b title={displayTitle}>{displayTitle}</b></span>
          <Tag className={`task-status task-status--${status}`}>{STATUS_LABELS[status] || status}</Tag>
        </div>
        <Select value={taskId || undefined} options={taskOptions} placeholder="选择任务" onChange={(value) => selectTask(value)} />
        <div className="task-workbench-current__meta">
          <span>{memoryCount} 条记忆</span><span>规划 v{anchor?.version || 0}</span>
          <Button type="link" danger size="small" disabled={!taskId || saving || deleting || Boolean(deletion)} onClick={previewDeletion}>删除锚点</Button>
          <Button type="link" size="small" icon={<PlusOutlined />} onClick={() => setCreateOpen(true)}>新建任务</Button>
        </div>
      </section>
      <div className="task-workbench-mode">
        <span>{mode === 'simple' ? '只展示常用内容' : '显示结构化字段与审计信息'}</span>
        <Segmented size="small" value={mode} onChange={changeMode} options={[{ label: '普通', value: 'simple' }, { label: '专业', value: 'expert' }]} />
      </div>
      <nav className="task-workbench-tabs" aria-label="任务工作台模块" style={{ gridTemplateColumns: `repeat(${TAB_ITEMS.length}, minmax(0, 1fr))` }}>
        {TAB_ITEMS.map((item) => <button type="button" key={item.key} className={activeTab === item.key ? 'is-active' : ''} onClick={() => setActiveTab(item.key)}>{item.icon}<span>{item.label}</span>{item.key === 'memory' && memoryCount > 0 && <i>{memoryCount}</i>}</button>)}
      </nav>
      <main className="task-workbench-content">
        {activeTab === 'sequence' ? <CapabilitySequenceSection /> : activeTab === 'inspection' ? <ProjectInspectionSection /> : !taskId ? <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="请先创建或选择任务" /> : <>
          {activeTab === 'memory' && <MemoryContextSection taskId={taskId} isConnected={isConnected} mode={mode} onCountChange={setMemoryCount} />}
          {activeTab === 'planning' && <TaskPlanningSection mode={mode} anchor={anchor} history={history} form={form} saving={saving} setField={setField} saveAnchor={saveAnchor} setForm={setForm} />}
          {activeTab === 'execution' && <TrustedOrchestrationSection taskId={taskId} isConnected={isConnected} mode={mode} onTaskCreated={selectCreatedOrchestration} onSnapshotChange={setExecutionSnapshot} />}
        </>}
      </main>
    </Spin>
    <Modal title="删除这个对话锚点？" open={Boolean(deletion)} onCancel={() => { if (!deleting) setDeletion(null); }} maskClosable={false} closable={!deleting}
      footer={<><Button disabled={deleting} onClick={() => setDeletion(null)}>取消</Button>{deletion?.error && <Button disabled={deleting || !isConnected} onClick={previewDeletion}>重新检查</Button>}<Button danger type="primary" loading={deleting} disabled={!isConnected || deletion?.loading || !deletion?.preview?.can_delete} onClick={deleteSelectedAnchor}>确认删除</Button></>}>
      <Spin spinning={Boolean(deletion?.loading)}><div className="task-anchor-delete-scope">
        <p><strong>{deletion?.title}</strong><small>锚点 ID：{deletion?.taskId}</small></p>
        <p>将清除这个锚点的目标版本、关联记忆、待确认记忆和已生成的上下文缓存。项目文件、聊天消息和执行审计记录保留。</p>
        {deletion?.preview && <p>当前范围：{deletion.preview.anchor_versions} 个目标版本 · {deletion.preview.memories} 条记忆 · {deletion.preview.candidates} 条待确认记忆 · {deletion.preview.contexts} 个上下文缓存</p>}
        {deletion?.preview?.blocked_reason && <Alert type="warning" showIcon message={deletion.preview.blocked_reason} />}
        {deletion?.error && <Alert type="error" showIcon message={deletion.error} />}
      </div></Spin>
    </Modal>
    <Modal title="新建任务" open={createOpen} okText="创建任务" cancelText="取消" confirmLoading={saving} onOk={createTask} onCancel={() => setCreateOpen(false)}>
      <p className="task-create-hint">用一句清楚的话描述想完成的事情，创建后仍可在“任务规划”中补充细节。</p>
      <Input.TextArea autoFocus value={goal} onChange={(event) => setGoal(event.target.value)} autoSize={{ minRows: 3, maxRows: 6 }} placeholder="例如：把下载目录中的报告按年份归档" />
    </Modal>
  </aside>;
}

function TaskPlanningSection({ mode, anchor, history, form, saving, setField, saveAnchor, setForm }) {
  const applyTemplate = (template) => {
    // 模板只填充普通字段，已有开发者字段保持不变，避免覆盖专业用户输入。
    const fields = Object.fromEntries(Object.entries(template).filter(([key]) => key !== 'label'));
    setForm((current) => ({ ...current, ...fields }));
  };
  return <section className="task-planning-section">
    <header><div><AimOutlined /><span><b>任务规划</b><small>明确要做什么，以及怎样才算完成</small></span></div><Tag color="gold">v{anchor?.version || 0}</Tag></header>
    <div className="task-anchor-warning"><b>任务规划不等于安全授权</b><span>这里描述完成方式；文件、应用等具体操作仍需单独审批。</span></div>
    {!anchor && <div className="task-planning-templates"><span>快速模板</span>{Object.values(PLAN_TEMPLATES).map((template) => <Button key={template.label} size="small" onClick={() => applyTemplate(template)}>{template.label}</Button>)}</div>}
    <div className="task-anchor-fields">
      <AnchorField label="任务理解" hint="用自己的话说明这个任务要解决什么问题" required value={form.current_understanding} onChange={(value) => setField('current_understanding', value)} />
      <AnchorField label="已确认信息" value={form.confirmed_decisions} onChange={(value) => setField('confirmed_decisions', value)} />
      <AnchorField label="必须遵守" value={form.hard_constraints} onChange={(value) => setField('hard_constraints', value)} />
      <AnchorField label="不允许发生" value={form.prohibitions} onChange={(value) => setField('prohibitions', value)} />
      <AnchorField label="期望结果" value={form.expected_outputs} onChange={(value) => setField('expected_outputs', value)} />
      <AnchorField label="验收条件" hint="每行一条可以检查的完成标准" required value={form.acceptance_conditions} onChange={(value) => setField('acceptance_conditions', value)} />
      {mode === 'expert' && <div className="task-planning-expert">
        <div className="task-planning-expert__title"><b>开发者字段</b><small>实体、偏好、来源和精确完成定义</small></div>
        <AnchorField label="实体绑定" hint="每行：名称 | 类型 | 值 | 来源 | 置信度" value={form.entities} onChange={(value) => setField('entities', value)} />
        <AnchorField label="软偏好" value={form.soft_preferences} onChange={(value) => setField('soft_preferences', value)} />
        <AnchorField label="完成定义" required value={form.completion_definition} onChange={(value) => setField('completion_definition', value)} />
        <AnchorField label="待澄清问题" value={form.open_questions} onChange={(value) => setField('open_questions', value)} />
        <AnchorField label="来源引用" value={form.source_refs} onChange={(value) => setField('source_refs', value)} />
      </div>}
    </div>
    <Button className="task-anchor-save" type="primary" icon={<SaveOutlined />} loading={saving} onClick={saveAnchor}>保存任务规划</Button>
    <details className="task-anchor-history"><summary><HistoryOutlined /> 版本历史（{history.length}）</summary>{history.map((item) => <button type="button" key={item.anchor_id} onClick={() => setForm(anchorToForm(item))}><b>v{item.version}</b><span>{new Date(item.created_at).toLocaleString()}</span><Tag>{item.available ? '可查看' : '载荷已删除'}</Tag></button>)}</details>
  </section>;
}

function AnchorField({ label, hint, required, value, onChange }) {
  return <label><span>{label}{required && <em>*</em>}</span>{hint && <small>{hint}</small>}<Input.TextArea autoSize={{ minRows: 1, maxRows: 5 }} value={value} onChange={(event) => onChange(event.target.value)} placeholder="每行一项" /></label>;
}
