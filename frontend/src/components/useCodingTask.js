import { useEffect, useRef, useState } from 'react';
import { codingDefaults } from '../utils/codingIntent.mjs';

export const phaseLabels = {
  planned: '等待确认方案', running: '编写与验证中', cancelling: '正在停止', cancelled: '已停止',
  preview: '等待预览验收', review: '等待审阅保存', failed: '需要处理', interrupted: '已中断，可继续',
  saving: '正在保存', save_interrupted: '保存中断，请检查记录', saved: '已保存并核对文件',
};
export const isRunning = task => ['running', 'cancelling', 'saving'].includes(task?.phase);
async function request(path, body, method = 'POST') {
  const response = await fetch('http://localhost:32684/api/v2/coding' + path, body === undefined ? { cache: 'no-store' } : {
    method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  });
  const value = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(typeof value.detail === 'string' ? value.detail : Array.isArray(value.detail)
    ? value.detail.map(item => `${item.loc?.filter(p => p !== 'body').join('.')}: ${item.msg}`).join('；')
    : `请求未完成 (${response.status})，请核对任务状态`);
  return value.data;
}

// One controller per conversation. The dock and workspace never fetch competing copies.
export default function useCodingTask({ conversationId, seed, isConnected, visible, onSnapshot }) {
  const storageKey = `astra-coding-task:${conversationId}`;
  const [taskId, setTaskId] = useState(() => localStorage.getItem(storageKey) || '');
  const [task, setTask] = useState(null);
  const [goal, setGoal] = useState('');
  const [form, setForm] = useState(codingDefaults('', ''));
  const [capabilities, setCapabilities] = useState(null);
  const [history, setHistory] = useState([]);
  const [allowRead, setAllowRead] = useState(false);
  const [allowCloud, setAllowCloud] = useState(false);
  const [confirmed, setConfirmed] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [feedback, setFeedback] = useState('');
  const [preview, setPreview] = useState(null);
  const [previewLoaded, setPreviewLoaded] = useState(false);
  const [previewErrors, setPreviewErrors] = useState([]);
  const [reload, setReload] = useState(0);
  const [tab, setTab] = useState('space');
  const iframe = useRef(null);
  const previewLoadId = useRef(0);
  const scope = useRef(0);
  const writeVersion = useRef(0);
  const locked = useRef(false);
  const alive = useRef(true);
  const current = useRef(null);
  const reported = useRef('');
  const consumedSeed = useRef(null);
  const formTouched = useRef(false);
  current.current = { task, taskId, confirmed, allowCloud };
  const valid = version => alive.current && scope.current === version;

  useEffect(() => {
    alive.current = true;
    return () => { alive.current = false; scope.current += 1; };
  }, []);
  useEffect(() => {
    if (!isConnected) return;
    let closed = false;
    request('/capabilities').then(value => {
      if (closed) return;
      setCapabilities(value);
      if (!formTouched.current) setForm(codingDefaults('', value.desktop));
    }).catch(e => { if (!closed) setError(e.message); });
    return () => { closed = true; };
  }, [isConnected]);

  useEffect(() => {
    if (!isConnected || !visible) return;
    let closed = false;
    const writes = writeVersion.current;
    request('/tasks').then(value => {
      if (!closed && writes === writeVersion.current) setHistory(value);
    }).catch(e => { if (!closed) setError(e.message); });
    return () => { closed = true; };
  }, [isConnected, visible]);

  const remember = id => {
    if (id) localStorage.setItem(storageKey, id); else localStorage.removeItem(storageKey);
    window.dispatchEvent(new CustomEvent('astra:coding-task', { detail: { conversationId, taskId: id } }));
  };
  const commit = value => {
    current.current = { ...current.current, task: value, taskId: value.task_id };
    setTask(value); setTaskId(value.task_id); remember(value.task_id);
    setHistory(items => [value, ...items.filter(t => t.task_id !== value.task_id)]);
  };
  const clearPreview = () => { setPreview(null); setPreviewLoaded(false); setPreviewErrors([]); reported.current = ''; };
  const selectTask = (id = '') => {
    scope.current += 1; writeVersion.current += 1; locked.current = false;
    current.current = { task: null, taskId: id, confirmed: false, allowCloud: false };
    setTaskId(id); setTask(null); remember(id); clearPreview();
    setConfirmed(false); setAllowCloud(false); setAllowRead(false); setBusy(false); setError(''); setFeedback('');
    setTab('space'); setReload(n => n + 1);
    if (!id) { setGoal(''); setForm(codingDefaults('', capabilities?.desktop)); }
  };

  useEffect(() => {
    if (!taskId || !isConnected) return;
    let closed = false; let timer;
    const version = scope.current;
    const poll = async () => {
      const writes = writeVersion.current;
      try {
        const value = await request(`/tasks/${taskId}`);
        if (closed || !valid(version)) return;
        // A read started before a mutation cannot roll the task back to an older phase.
        if (!locked.current && writes === writeVersion.current) { commit(value); setError(''); }
        if (isRunning(value) || locked.current || writes !== writeVersion.current) timer = setTimeout(poll, 1200);
      } catch (e) {
        if (!closed && valid(version)) { setError(e.message); timer = setTimeout(poll, 5000); }
      }
    };
    poll();
    return () => { closed = true; clearTimeout(timer); };
  }, [taskId, task?.phase, isConnected, reload]);

  useEffect(() => {
    onSnapshot?.({ conversationId, taskId, task, error, loading: Boolean(taskId && !task) });
  }, [conversationId, taskId, task, error, onSnapshot]);

  useEffect(() => {
    if (!seed?.goal || consumedSeed.current === seed.nonce || (taskId && !task) || !capabilities) return;
    consumedSeed.current = seed.nonce;
    if (seed.taskId && seed.taskId !== task?.task_id) {
      setError('当前项目已切换，请确认要修改的项目后重新发送需求。');
      return;
    }
    if (seed.action === 'cancel') {
      if (task?.phase === 'running') void act(() => request(`/tasks/${task.task_id}/cancel`, {}));
      return;
    }
    if (seed.action === 'repair' && task && task.phase !== 'saved') {
      setFeedback(seed.goal); setTab('issues');
      if (isRunning(task)) {
        setError('当前任务仍在执行；补充需求已保留，停止或完成本轮后再继续。');
      } else if (confirmed && (task.provider !== 'deepseek' || allowCloud)
          && ['planned', 'failed', 'preview', 'review', 'cancelled', 'interrupted'].includes(task.phase)) {
        void start(seed.goal);
      }
    }
    else {
      const previous = task;
      selectTask(); setGoal(seed.goal); formTouched.current = true;
      const defaults = codingDefaults(seed.goal, capabilities.desktop);
      const nextForm = previous && seed.action === 'repair'
          ? { mode: 'edit', profile: previous.profile, target_path: previous.target_path, files: previous.file_list.map(f => f.path).join('\n') }
        : defaults;
      if (seed.autoPrepare && nextForm.mode === 'new' && !/(?:名为|叫做|叫)/.test(seed.goal)) {
        nextForm.target_path += '-' + Date.now();
      }
      setForm(nextForm);
      // Preparing a new task only allocates an internal draft; no model call,
      // source read, execution approval or original-project write is implied.
      if (seed.autoPrepare && nextForm.mode === 'new' && nextForm.target_path) {
        void act(() => request('/tasks', { goal: seed.goal, ...nextForm,
          files: nextForm.files.split('\n').filter(Boolean), source_path: '', allow_read: false }));
      }
    }
  }, [seed?.nonce, capabilities, taskId, task]);

  const act = async operation => {
    if (locked.current || !isConnected) return;
    const version = scope.current;
    locked.current = true; writeVersion.current += 1; setBusy(true); setError('');
    try {
      const result = await operation();
      if (!valid(version)) return;
      if (result?.task_id) commit(result);
      return result;
    } catch (e) { if (valid(version)) setError(e.message); }
    finally { if (valid(version)) { locked.current = false; setBusy(false); } }
  };
  const prepare = () => act(() => request('/tasks', { goal, ...form,
    files: form.files.split(/[\n,，]/).map(p => p.trim()).filter(Boolean),
    source_path: form.mode === 'edit' || form.mode === 'existing' ? form.target_path : '', allow_read: allowRead }));
  const start = async (text = feedback) => {
    if (locked.current) return;
    const s = current.current;
    const value = await act(() => request(`/tasks/${s.taskId}/start`, { plan_sha256: s.task.plan_sha256,
      confirmed: s.confirmed, allow_cloud: s.allowCloud, feedback: text }));
    if (value) { clearPreview(); setTab('space'); }
  };
  const openPreview = async () => {
    const version = scope.current;
    const s = current.current.task;
    if (!s || locked.current) return;
    const value = await act(() => request(`/tasks/${s.task_id}/preview`));
    if (!value || !valid(version) || current.current.task?.task_id !== s.task_id
        || current.current.task?.revision !== value.revision) return;
    clearPreview(); setPreview({ ...value, taskId: s.task_id, loadId: ++previewLoadId.current }); setTab('preview');
  };
  useEffect(() => {
    if (!visible) { clearPreview(); return; }
    if (task?.phase === 'preview') void openPreview();
  }, [visible, task?.task_id, task?.phase, task?.revision]);

  useEffect(() => {
    if (!preview) return;
    let timer;
    const version = scope.current;
    const matches = () => valid(version) && current.current.task?.task_id === preview.taskId
      && current.current.task?.revision === preview.revision;
    const receive = event => {
      if (!matches() || event.source !== iframe.current?.contentWindow || event.origin !== 'null'
        || event.data?.type !== 'xingshu-coding-preview') return;
      if (event.data.loaded) setPreviewLoaded(true);
      const errors = Array.isArray(event.data.errors) ? event.data.errors.filter(e => typeof e === 'string').slice(0, 10).map(e => e.slice(0, 1000)) : [];
      if (!errors.length || JSON.stringify(errors) === reported.current) return;
      reported.current = JSON.stringify(errors); setPreviewErrors(errors);
      clearTimeout(timer);
      const report = async () => {
        if (!matches()) return;
        // Saved checkpoints are immutable. Show local errors, but never send repair
        // feedback to an endpoint that only accepts preview/review tasks.
        if (!['preview', 'review'].includes(current.current.task?.phase)) return;
        if (locked.current) { timer = setTimeout(report, 350); return; }
        const updated = await act(() => request(`/tasks/${preview.taskId}/feedback`, { revision: preview.revision, errors }));
        if (!updated || !matches()) return;
        // Browser messages report errors only; another paid batch needs a user action.
        setFeedback('网页运行错误，请修复：\n' + errors.join('\n'));
        setTab('issues');
      };
      timer = setTimeout(report, 700);
    };
    window.addEventListener('message', receive);
    return () => { window.removeEventListener('message', receive); clearTimeout(timer); };
  }, [preview, isConnected]);

  const continueProject = () => {
    const previous = task; const nextGoal = feedback;
    selectTask(); setGoal(nextGoal || '继续改进此项目：'); formTouched.current = true;
    setForm({ mode: 'edit', profile: previous.profile, target_path: previous.target_path,
      files: previous.file_list.map(f => f.path).join('\n') });
  };
  const removeHistory = async id => {
    const version = scope.current;
    const result = await act(async () => {
      const latest = await request(`/tasks/${id}`);
      return request(`/tasks/${id}`, { confirmed: true, review_sha256: latest.review_sha256 }, 'DELETE');
    });
    if (!result?.removed || !valid(version)) return;
    // Clear all local conversation pointers to this record, not other task data.
    Object.keys(localStorage).filter(key => key.startsWith('astra-coding-task:') && localStorage.getItem(key) === id)
      .forEach(key => localStorage.removeItem(key));
    setHistory(items => items.filter(item => item.task_id !== id));
    if (current.current.taskId === id) selectTask();
    window.dispatchEvent(new Event('astra:activity-changed'));
  };
  const running = isRunning(task);
  const canContinue = ['planned', 'failed', 'preview', 'review', 'cancelled', 'interrupted'].includes(task?.phase);
  const cloud = (task?.provider || capabilities?.provider) === 'deepseek';
  return { taskId, task, goal, setGoal, form, setForm: value => { formTouched.current = true; setForm(value); }, capabilities,
    history, allowRead, setAllowRead, allowCloud, setAllowCloud, confirmed, setConfirmed, busy, error, feedback, setFeedback,
    modelConfigured: capabilities?.model_configured !== false,
    preview, previewLoaded, previewErrors, iframe, tab, setTab, running, canContinue, cloud,
    selectTask, prepare, start, openPreview, continueProject, removeHistory, retry: () => setReload(n => n + 1),
    setDestination: path => act(() => request(`/tasks/${taskId}/destination`, {
      target_path: path, review_sha256: task.review_sha256, confirmed: true })).then(result => {
        if (result) { setConfirmed(false); setAllowCloud(false); }
        return result;
      }),
    cancel: () => act(() => request(`/tasks/${taskId}/cancel`, {})),
    accept: () => act(() => request(`/tasks/${taskId}/accept-preview`, { review_sha256: task.review_sha256, confirmed: true })),
    publish: () => act(() => request(`/tasks/${taskId}/publish`, { review_sha256: task.review_sha256, confirmed: true })),
  };
}
