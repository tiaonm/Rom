/**
 * 超控项目 - 智能对话组件
 * 提供AI对话界面，支持消息发送/接收、会话管理、流式响应展示
 * 集成后端AI对话API，支持应用启动等自动化操作
 */
import React, { useState, useRef, useEffect } from 'react';
import { Input, Button, List, message, Typography, Drawer, Modal, Descriptions, Upload, Select, Switch, Tag, Popconfirm } from 'antd';
import { SendOutlined, UserOutlined, RobotOutlined, SearchOutlined, ThunderboltOutlined, KeyOutlined, GlobalOutlined, PaperClipOutlined, HistoryOutlined, PlusOutlined } from '@ant-design/icons';
import AutomationDashboard from './AutomationDashboard';
import NetworkSearchPanel from './NetworkSearchPanel';
import DialogueTaskPanel, { dialogueRequest } from './DialogueTaskPanel';
import { taskFollowup } from '../utils/taskDialogueIntent.mjs';
import './ChatTaskCard.css';
import CodingTaskPanel from './CodingTaskPanel';
import CodingTaskDock from './CodingTaskDock';
import { phaseLabels as codingPhaseLabels } from './useCodingTask';
import { isCodingTask, isCodingFollowup, codingRequestMode } from '../utils/codingIntent.mjs';

const { TextArea } = Input;
const { Text } = Typography;

const executionStateLabel = {
  awaiting_confirmation: '等待确认',
  not_executed: '未执行',
  process_started: '进程已启动',
  completed: '已验证完成',
  failed: '执行失败',
};

const terminalTaskStates = new Set(['completed', 'failed', 'cancelled', 'stopped']);
const taskStateLabel = {
  queued: '排队中', running: '执行中', paused: '已暂停', completed: '已完成',
  failed: '失败', cancelled: '已取消', stopped: '已停止',
};

const formatEta = (seconds) => {
  const value = Number(seconds);
  if (!Number.isFinite(value) || value <= 0) return '';
  if (value < 60) return `${Math.max(1, Math.round(value))}s`;
  return `${Math.ceil(value / 60)}min`;
};

const WorkspaceTaskCard = ({ task }) => {
  const [expanded, setExpanded] = useState(true);
  const progress = Math.max(0, Math.min(100, Number(task?.progress) || 0));
  const isScan = task?.type === 'software_scan';
  const isActive = ['queued', 'running', 'paused'].includes(task?.status);
  const items = task?.items || [];
  const title = task?.title || (isScan
    ? task?.metadata?.deep_scan_d_drive ? 'D 盘深度扫描' : '本机软件扫描'
    : task?.name || '自动化任务');
  const completed = Number(task?.completed_steps ?? task?.current_step) || 0;
  const total = Number(task?.total_steps) || 0;
  const detail = total
    ? `已完成 ${Math.min(completed, total)} / ${total} 个${isScan ? '目录' : '步骤'}`
    : isActive ? '正在准备真实任务数据' : task?.message || '';

  return <section className={`workspace-task-card is-${task?.status || 'queued'}`}>
    <header className="workspace-task-card__header">
      <strong><span aria-hidden="true">{isScan ? '♨' : '⚡'}</span>{title} · 实时</strong>
      <div><em>{isActive ? '● ' : ''}{taskStateLabel[task?.status] || task?.status || '等待状态'}</em><button type="button" onClick={() => setExpanded((value) => !value)} aria-label={expanded ? '收起任务详情' : '展开任务详情'}>{expanded ? '▼' : '▶'}</button></div>
    </header>
    {expanded && <div className="workspace-task-card__body">
      <div className="workspace-task-card__summary">
        <div className="workspace-task-card__progress" style={{ '--task-progress': `${progress * 3.6}deg` }}><b>{Math.round(progress)}%</b></div>
        <div><strong>{task?.stage || task?.current_action || task?.message || '正在执行'}</strong><span>{detail}{formatEta(task?.eta_seconds) ? ` · 预计剩余 ${formatEta(task.eta_seconds)}` : ''}</span>{task?.current_path && <code title={task.current_path}>{task.current_path}</code>}</div>
      </div>
      {isScan && items.length > 0 && <div className="workspace-task-card__results">{items.slice(-6).map((item) => <div key={`${item.name}-${item.path}`}><span>📁 <code title={item.path}>{item.path}</code></span><b>{item.name}</b><em>{item.status === 'verified' ? '已验证' : '已发现'}</em></div>)}</div>}
      {!isScan && Array.isArray(task?.actions) && task.actions.length > 0 && <div className="workspace-task-card__steps">{task.actions.map((action, index) => <span key={`${action}-${index}`} className={index + 1 < completed || task.status === 'completed' ? 'is-done' : index + 1 === completed && isActive ? 'is-current' : ''}><i>{index + 1}</i>{action}</span>)}</div>}
      {task?.error && <p className="workspace-task-card__error">{task.error}</p>}
    </div>}
  </section>;
};

const createConversationId = () => `chat-${window.crypto?.randomUUID?.().replaceAll('-', '') || `${Date.now()}${Math.random().toString(36).slice(2)}`}`;

const getPersistentConversationId = () => {
  const key = 'astra-control-conversation-id';
  let value = window.localStorage.getItem(key);
  if (!value) {
    value = createConversationId();
    window.localStorage.setItem(key, value);
  }
  return value;
};

// 长 OCR 结果、日志或模型回复不应把整个工作台撑开；内容仍保留，可按需展开查看。
const CollapsibleMessageContent = ({ content }) => {
  const [expanded, setExpanded] = useState(false);
  const text = String(content || '');
  const collapsedLength = 1100;
  const isLong = text.length > collapsedLength;
  const visibleText = expanded || !isLong ? text : `${text.slice(0, collapsedLength)}…`;

  return (
    <div className={`workspace-message__content${expanded ? ' is-expanded' : ''}`}>
      <div>{visibleText}</div>
      {isLong && (
        <button
          type="button"
          className="workspace-message__expand"
          onClick={() => setExpanded((value) => !value)}
        >
          {expanded ? '收起内容' : `展开全文（${text.length.toLocaleString()} 字符）`}
        </button>
      )}
    </div>
  );
};

const ChatInterface = ({ isConnected, contextPreferences, onContextPreferencesChange, onOpenAnchor }) => {
  const [messages, setMessages] = useState([]);
  const [inputValue, setInputValue] = useState('');
  const [loading, setLoading] = useState(false);
  const [codingOpen, setCodingOpen] = useState(false);
  const [codingSeed, setCodingSeed] = useState(null);
  const [codingSnapshot, setCodingSnapshot] = useState(null);
  const [scanMode, setScanMode] = useState(null);
  const [engineExpanded, setEngineExpanded] = useState(false);
  const [automationOpen, setAutomationOpen] = useState(false);
  const [permissionOpen, setPermissionOpen] = useState(false);
  const [fileRoot, setFileRoot] = useState('');
  const [grantedRoot, setGrantedRoot] = useState('');
  const [networkGranted, setNetworkGranted] = useState(false);
  const [networkOpen, setNetworkOpen] = useState(false);
  const [networkQuery, setNetworkQuery] = useState('');
  const [permissionStatusOpen, setPermissionStatusOpen] = useState(false);
  const [permissionStatus, setPermissionStatus] = useState(null);
  const [attachments, setAttachments] = useState([]);
  // 任务上下文必须由用户在发送前明确选择；记忆开关只影响模型输入，
  // 不改变任务锚点，也不会授予任何本机操作权限。
  const [trustedTasks, setTrustedTasks] = useState([]);
  // 显示标题只用于本机界面，底层请求仍使用不可变 Task ID。
  const [taskDisplayTitles, setTaskDisplayTitles] = useState(() => {
    try { return JSON.parse(window.localStorage.getItem('astra-task-display-titles') || '{}'); } catch { return {}; }
  });
  const [selectedTaskId, setSelectedTaskId] = useState(() => window.localStorage.getItem('astra-chat-task-id') || '');
  const useTaskMemory = contextPreferences?.useMemory ?? true;
  const allowCloudTaskContext = contextPreferences?.allowCloud ?? false;
  const setUseTaskMemory = value => onContextPreferencesChange?.(p => ({ ...p, useMemory: value }));
  const setAllowCloudTaskContext = value => onContextPreferencesChange?.(p => ({ ...p, allowCloud: value }));
  const [selectedMemoryCount, setSelectedMemoryCount] = useState(0);
  const [contextDetail, setContextDetail] = useState(null);
  const [candidateSubmitting, setCandidateSubmitting] = useState(false);
  const [ocrLoading, setOcrLoading] = useState(false);
  // OCR 语言由用户按图片内容选择；多语言组合会稍慢，但不会把图片上传到云端。
  const [conversationHistoryOpen, setConversationHistoryOpen] = useState(false);
  const [conversations, setConversations] = useState([]);
  const messagesEndRef = useRef(null);
  const composerRef = useRef(null);
  const taskPollersRef = useRef(new Map());
  const taskPollFailuresRef = useRef(new Map());
  // 会话标识由后端在启动时签发，前端不能自行伪造或跨后端重启复用。
  const sessionIdRef = useRef(window.__ASTRA_CONTROL_SESSION_ID__ || 'local-session-unavailable');
  const conversationIdRef = useRef(getPersistentConversationId());
  // 草案只存当前浏览器会话；已创建任务由后端持久化，刷新后继续查询真实状态。
  const readDialogue = (id) => { try { return JSON.parse(sessionStorage.getItem(`astra-dialogue:${id}`) || localStorage.getItem(`astra-dialogue-task:${id}`) || 'null'); } catch { return null; } };
  const [dialogueState, setDialogueState] = useState(() => readDialogue(conversationIdRef.current));
  const dialogueInFlight = useRef(false);
  const changeDialogue = (value) => {
    setDialogueState(value);
    if (value) sessionStorage.setItem(`astra-dialogue:${conversationIdRef.current}`, JSON.stringify(value));
    else sessionStorage.removeItem(`astra-dialogue:${conversationIdRef.current}`);
    if (value?.task_id) {
      localStorage.setItem(`astra-dialogue-task:${conversationIdRef.current}`, JSON.stringify({ task_id: value.task_id }));
      // 对话确认的 Task 同步到工作台与记忆选择器，不再留下另一个旧任务的状态。
      localStorage.setItem('astra-chat-task-id', value.task_id);
      setSelectedTaskId(value.task_id);
      window.dispatchEvent(new CustomEvent('astra:task-selection', { detail: { taskId: value.task_id } }));
    }
    else {
      localStorage.removeItem(`astra-dialogue-task:${conversationIdRef.current}`);
      // 主动结束查看只解除本对话绑定，不取消后台任务，也不清空另选的任务。
      if (!value && dialogueState?.task_id === selectedTaskId) {
        localStorage.removeItem('astra-chat-task-id');
        setSelectedTaskId(''); setContextDetail(null);
        window.dispatchEvent(new CustomEvent('astra:task-selection', { detail: { taskId: '' } }));
      }
    }
  };
  const appendDialogueResult = (content) => setMessages(prev => [...prev, { role: 'assistant', content, timestamp: new Date().toLocaleTimeString() }]);
  const getSessionId = () => window.__ASTRA_CONTROL_SESSION_ID__ || sessionIdRef.current;

  const scrollToBottom = () => {
    messagesEndRef.current?.scrollIntoView({ behavior: "smooth" });
  };

  useEffect(() => {
    scrollToBottom();
  }, [messages]);

  useEffect(() => () => {
    taskPollersRef.current.forEach((timer) => window.clearInterval(timer));
    taskPollersRef.current.clear();
  }, []);

  useEffect(() => {
    if (!isConnected) return;
    let disposed = false;
    const loadTrustedTasks = async () => {
      try {
        const response = await fetch(`http://localhost:32684/api/v2/conversation-anchors?limit=50&selected_task_id=${encodeURIComponent(selectedTaskId)}`);
        const payload = await response.json();
        if (!response.ok || payload.code !== 200) throw new Error(payload.detail || payload.message);
        const items = payload.data?.tasks || [];
        if (disposed) return;
        setTrustedTasks(items);
        if (selectedTaskId && payload.data?.selected_unavailable) {
          setSelectedTaskId('');
          window.localStorage.removeItem('astra-chat-task-id');
          window.dispatchEvent(new CustomEvent('astra:task-selection', { detail: { taskId: '' } }));
        }
      } catch (error) {
        console.info('可信任务列表暂不可用', error);
      }
    };
    void loadTrustedTasks();
    return () => { disposed = true; };
  }, [isConnected, selectedTaskId]);

  useEffect(() => {
    const syncTitles = (event) => setTaskDisplayTitles(event.detail || {});
    const removeAnchor = (event) => {
      setTrustedTasks(items => items.filter(item => item.task_id !== event.detail?.taskId));
      setSelectedTaskId(current => current === event.detail?.taskId ? '' : current);
      setContextDetail(null);
    };
    // 状态取自现有卡片读取到的后端投影，不让下拉框一直保留首次加载的 planning。
    const syncState = (event) => setTrustedTasks(items => items.map(item =>
      item.task_id === event.detail?.taskId && (item.version || 0) <= event.detail.version
        ? { ...item, status: event.detail.status, version: event.detail.version } : item));
    window.addEventListener('astra:task-titles', syncTitles);
    window.addEventListener('astra:anchor-deleted', removeAnchor);
    window.addEventListener('astra:task-state', syncState);
    return () => { window.removeEventListener('astra:task-titles', syncTitles); window.removeEventListener('astra:task-state', syncState); window.removeEventListener('astra:anchor-deleted', removeAnchor); };
  }, []);

  useEffect(() => {
    let disposed = false;
    const refreshMemoryCount = async () => {
      if (!isConnected || !selectedTaskId) {
        if (!disposed) setSelectedMemoryCount(0);
        return;
      }
      try {
        const response = await fetch(`http://localhost:32684/api/v2/tasks/${selectedTaskId}/memories`);
        const payload = await response.json();
        if (!response.ok || payload.code !== 200) throw new Error(payload.detail || payload.message);
        if (!disposed) setSelectedMemoryCount((payload.data?.memories || []).filter((item) => item.available).length);
      } catch (error) {
        if (!disposed) setSelectedMemoryCount(0);
        console.info('任务记忆数量暂不可用', error);
      }
    };
    const syncTask = (event) => {
      const nextTaskId = event.detail?.taskId || '';
      setSelectedTaskId(nextTaskId);
      setContextDetail(null);
    };
    const memoryChanged = (event) => {
      if (event.detail?.taskId === selectedTaskId) void refreshMemoryCount();
    };
    window.addEventListener('astra:task-selection', syncTask);
    window.addEventListener('astra:memory-changed', memoryChanged);
    void refreshMemoryCount();
    return () => {
      disposed = true;
      window.removeEventListener('astra:task-selection', syncTask);
      window.removeEventListener('astra:memory-changed', memoryChanged);
    };
  }, [isConnected, selectedTaskId]);

  const selectChatTask = (value) => {
    const taskId = value || '';
    setSelectedTaskId(taskId);
    if (taskId) window.localStorage.setItem('astra-chat-task-id', taskId);
    else window.localStorage.removeItem('astra-chat-task-id');
    setContextDetail(null);
    window.dispatchEvent(new CustomEvent('astra:task-selection', { detail: { taskId } }));
  };

  const updateTaskMessage = (messageId, nextTask) => {
    setMessages((previous) => previous.map((item) => item.client_id === messageId
      ? { ...item, task: { ...(item.task || {}), ...nextTask } }
      : item));
  };

  const startTaskPolling = (messageId, taskId, kind) => {
    const existing = taskPollersRef.current.get(messageId);
    if (existing) window.clearInterval(existing);
    const poll = async () => {
      try {
        const url = kind === 'automation'
          ? `http://localhost:32684/api/v2/automation/status/${taskId}`
          : `http://localhost:32684/api/v2/runtime/tasks/${taskId}`;
        const response = await fetch(url);
        const payload = await response.json();
        if (!response.ok || payload.code !== 200) throw new Error(payload.detail || payload.message || '任务状态读取失败');
        const nextTask = payload.data || {};
        taskPollFailuresRef.current.delete(messageId);
        updateTaskMessage(messageId, nextTask);
        if (terminalTaskStates.has(nextTask.status)) {
          const timer = taskPollersRef.current.get(messageId);
          if (timer) window.clearInterval(timer);
          taskPollersRef.current.delete(messageId);
          if (kind === 'scan') setScanMode(null);
          if (nextTask.status === 'completed') message.success(nextTask.message || '本机任务已完成');
          else message.error(nextTask.error || nextTask.message || '本机任务未完成');
        }
      } catch (error) {
        const failures = (taskPollFailuresRef.current.get(messageId) || 0) + 1;
        taskPollFailuresRef.current.set(messageId, failures);
        if (failures >= 3) {
          const timer = taskPollersRef.current.get(messageId);
          if (timer) window.clearInterval(timer);
          taskPollersRef.current.delete(messageId);
          if (kind === 'scan') setScanMode(null);
          updateTaskMessage(messageId, { status: 'failed', error: error.message || '任务状态连接中断' });
        }
      }
    };
    const timer = window.setInterval(poll, 900);
    taskPollersRef.current.set(messageId, timer);
    poll();
  };

  const loadConversation = async (conversationId) => {
    const response = await fetch(`http://localhost:32684/api/v2/chat/history?conversation_id=${encodeURIComponent(conversationId)}`);
    const payload = await response.json();
    if (!response.ok || payload.code !== 200) throw new Error(payload.detail || payload.message);
    setMessages((payload.data?.messages || []).map((item) => ({ ...item, timestamp: new Date(item.timestamp).toLocaleTimeString() })));
  };

  useEffect(() => {
    const loadHistory = async () => {
      try {
        await loadConversation(conversationIdRef.current);
      } catch (error) { console.info('历史聊天暂不可用', error); }
    };
    loadHistory();
  }, []);

  const startNewConversation = () => {
    setCodingSeed(null); setCodingOpen(false);
    setCodingSnapshot(null);
    const conversationId = createConversationId();
    window.localStorage.setItem('astra-control-conversation-id', conversationId);
    conversationIdRef.current = conversationId;
    setDialogueState(readDialogue(conversationId));
    setMessages([]); setAttachments([]);
    requestAnimationFrame(() => composerRef.current?.focus());
  };

  const openConversationHistory = async () => {
    try {
      const response = await fetch('http://localhost:32684/api/v2/chat/conversations');
      const payload = await response.json();
      if (!response.ok || payload.code !== 200) throw new Error(payload.detail || payload.message);
      setConversations(payload.data || []); setConversationHistoryOpen(true);
    } catch (error) { message.error(`读取历史会话失败：${error.message || '请重试'}`); }
  };

  const deleteConversation = conversation => Modal.confirm({
    title: '删除这段历史会话？',
    content: '会话文本及其本机训练数据副本将删除，不能在历史列表恢复。附件、对话锚点、编程项目和执行审计保留，不会停止正在执行的任务。',
    okText: '删除会话', cancelText: '取消', okButtonProps: { danger: true },
    onOk: async () => {
      const id = conversation.conversation_id;
      try {
        const response = await fetch(`http://localhost:32684/api/v2/chat/conversations/${encodeURIComponent(id)}`, {
          method: 'DELETE', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ confirmed: true }),
        });
        const result = await response.json();
        if (!response.ok) throw new Error(result.detail || '删除失败');
        setConversations(items => items.filter(item => item.conversation_id !== id));
        localStorage.removeItem(`astra-coding-task:${id}`);
        sessionStorage.removeItem(`astra-dialogue:${id}`);
        if (conversationIdRef.current === id) startNewConversation();
        message.success('会话文本已删除；项目与执行记录保留');
      } catch (error) { message.error(error.message); throw error; }
    },
  });

  const selectConversation = async (conversationId) => {
    try {
      setCodingSeed(null); setCodingOpen(false);
      setCodingSnapshot(null);
      conversationIdRef.current = conversationId;
      setDialogueState(readDialogue(conversationId));
      window.localStorage.setItem('astra-control-conversation-id', conversationId);
      await loadConversation(conversationId);
      setConversationHistoryOpen(false);
    } catch (error) { message.error(`打开历史会话失败：${error.message || '请重试'}`); }
  };

  const attachImage = async (file) => {
    if (!file.type.startsWith('image/')) { message.warning('请选择图片文件'); return Upload.LIST_IGNORE; }
    if (file.size > 8 * 1024 * 1024) { message.warning('图片不能超过 8 MB'); return Upload.LIST_IGNORE; }
    if (attachments.length >= 4) { message.warning('一次最多添加 4 张图片'); return Upload.LIST_IGNORE; }
    setOcrLoading(true);
    const previewUrl = URL.createObjectURL(file);
    try {
      const form = new FormData();
      form.append('session_id', getSessionId());
      form.append('image', file);
      // Upload authentication is requested immediately before sending. This
      // matters when the backend has just restarted and invalidated a prior
      // in-memory local-control session.
      const localControlHeaders = await window.__ASTRA_GET_LOCAL_CONTROL_HEADERS__?.() || {};
      const response = await fetch('http://localhost:32684/api/v2/chat/attachments', {
        method: 'POST', body: form, headers: localControlHeaders,
      });
      const payload = await response.json();
      if (!response.ok || payload.code !== 200) throw new Error(payload.detail || payload.message);
      setAttachments((previous) => [...previous, {
        ...payload.data, previewUrl, input_mode: 'vision',
        ocr_status: 'not_requested',
      }]);
      message.success(payload.message);
    } catch (error) {
      URL.revokeObjectURL(previewUrl);
      message.error(`图片上传失败：${error.message || '请检查后端服务'}`);
    } finally { setOcrLoading(false); }
    return Upload.LIST_IGNORE;
  };

  // Clipboard images are treated exactly like files selected through the OCR button.
  // Text-only paste keeps the browser's normal input behaviour.
  const handleImagePaste = (event) => {
    const imageItem = Array.from(event.clipboardData?.items || []).find((item) => item.type?.startsWith('image/'));
    if (!imageItem) return;
    const pastedFile = imageItem.getAsFile();
    if (!pastedFile) return;
    event.preventDefault();
    // Ctrl+V means the user wants to preserve the original image for a
    // vision-capable model; it intentionally does not invoke local OCR.
    attachImage(pastedFile);
  };

  const handleImageDrop = (event) => {
    event.preventDefault();
    const files = Array.from(event.dataTransfer?.files || []).filter((file) => file.type?.startsWith('image/')).slice(0, 4 - attachments.length);
    if (!files.length) { message.warning('请拖入图片文件'); return; }
    files.reduce((queue, file) => queue.then(() => attachImage(file)), Promise.resolve());
  };

  const updateAttachmentText = (attachmentId, ocrText) => {
    setAttachments((previous) => previous.map((item) => (item.attachment_id === attachmentId ? { ...item, ocr_text: ocrText } : item)));
  };

  const removeAttachment = (attachmentId) => {
    setAttachments((previous) => {
      const target = previous.find((item) => item.attachment_id === attachmentId);
      if (target?.previewUrl) URL.revokeObjectURL(target.previewUrl);
      return previous.filter((item) => item.attachment_id !== attachmentId);
    });
  };

  const sendMessage = async () => {
    if (dialogueInFlight.current || loading) return;
    if (!inputValue.trim() && !attachments.length) {
      message.warning('请输入文字或添加一张图片');
      return;
    }

    if (!isConnected) {
      message.error('后端服务未连接，请检查服务状态');
      return;
    }

    const ocrBlock = attachments
      .filter((item) => item.ocr_text)
      .map((item, index) => `\n\n[图片 ${index + 1}：${item.name} 的文字识别结果]\n${item.ocr_text}`)
      .join('');
    const userMessage = {
      role: 'user',
      content: `${inputValue.trim() || `[已添加 ${attachments.length} 张图片]`}${ocrBlock}`,
      attachments,
      timestamp: new Date().toLocaleTimeString(),
    };

    setMessages(prev => [...prev, userMessage]);
    setInputValue('');
    setAttachments([]);
    setLoading(true);
    dialogueInFlight.current = true;
    const sendingConversation = conversationIdRef.current;

    try {
      // 只把用户亲自输入的文字交给操作入口；OCR 和模型回复不作为操作指令。
      if (!userMessage.attachments.length) {
        const currentProject = codingSnapshot?.conversationId === sendingConversation ? codingSnapshot.task : null;
        const codingControl = currentProject && (codingOpen || !dialogueState?.task_id) ? taskFollowup(inputValue) : null;
        if (codingControl && codingControl !== 'change') {
          setCodingOpen(true);
          const currentCoding = codingSnapshot?.task;
          if (codingControl === 'cancel' && currentCoding?.phase === 'running') {
            setCodingSeed({ goal: inputValue.trim(), action: 'cancel', nonce: Date.now() });
            appendDialogueResult('正在请求停止当前编程任务，请以项目工作区返回的状态为准。');
          } else if (codingControl === 'cancel_help') {
            appendDialogueResult('可以输入“停止任务”，或点击项目工作区的“停止任务”。询问操作方法不会取消任务。');
          } else {
            appendDialogueResult(currentCoding ? `当前编程任务：${codingPhaseLabels[currentCoding.phase] || currentCoding.phase}，已用 ${currentCoding.rounds.length} 轮（累计不限）。${codingControl === 'cancel' ? '当前没有可停止的编程执行；保存过程中不能中断写入。' : '详细结果在项目工作区中查看。'}` : '当前没有已创建的编程任务，请先确认开发方案。');
          }
          return;
        }
        if (isCodingTask(inputValue.trim()) || isCodingFollowup(inputValue, currentProject)) {
          const mode = codingRequestMode(inputValue.trim());
          const attachToCurrent = mode === 'repair' && currentProject;
          setCodingSeed({ goal: inputValue.trim(), action: mode, autoPrepare: true, taskId: attachToCurrent?.task_id, nonce: Date.now() });
          setCodingOpen(true);
          setEngineExpanded(false);
          setMessages(previous => [...previous, { role: 'assistant', timestamp: new Date().toLocaleTimeString(),
            content: attachToCurrent
              ? '已将需求交给当前项目。已有授权且任务空闲时会继续开发；需要重新确认、任务仍在运行或范围有变化时，请查看工作区提示。不会自动保存到原项目。'
              : '正在为这条需求准备独立项目方案。请在自动打开的工作区确认目录和必要权限，然后开始生成；你无需切换编程模式。' }]);
          return;
        }
        const followup = taskFollowup(inputValue);
        if (followup === 'cancel_help') {
          if (sendingConversation === conversationIdRef.current) appendDialogueResult('可以输入“停止任务”，或点击当前任务卡片的“取消任务”。这条说明不会取消任务；取消也不等于撤销已经完成的操作。');
          return;
        }
        if (dialogueState?.task_id && followup) {
          if (followup === 'cancel') {
            const task = await dialogueRequest(`/tasks/${dialogueState.task_id}`);
            await dialogueRequest(`/tasks/${dialogueState.task_id}/cancel`, { expected_version: task.version });
            if (sendingConversation === conversationIdRef.current) appendDialogueResult('任务取消请求已处理，请在下方核对当前状态。');
          } else if (sendingConversation === conversationIdRef.current) {
            const snapshot = await dialogueRequest(`/tasks/${dialogueState.task_id}/orchestration`);
            if (sendingConversation !== conversationIdRef.current) return;
            appendDialogueResult(followup === 'change'
              ? '已确认的范围不能直接修改。请取消当前任务，核对已有结果后提出新任务，新方案会重新审批。'
              : `当前对话任务 ${snapshot.task_id.slice(0, 8)}：${({awaiting_approval:'等待你的审批',awaiting_acceptance:'等待你验收结果',completed:'已完成',cancelled:'已取消',failed:'执行失败',queued:'排队中',running:'执行中'})[snapshot.phase] || snapshot.phase}；已完成 ${snapshot.steps.filter(step => step.status === 'succeeded').length}/${snapshot.steps.length} 个步骤。下方卡片显示同一任务的结果和审批。`);
          }
          return;
        }
        const dialogue = await dialogueRequest('/action-dialogue/turn', {
          text: inputValue.trim(), token: dialogueState?.task_id ? undefined : dialogueState?.token,
          conversation_id: sendingConversation,
        });
        if (sendingConversation !== conversationIdRef.current) return;
        if (dialogue.handled) {
          if (dialogueState?.task_id) {
            appendDialogueResult('当前对话已有任务，请在任务卡片查看结果或取消任务，再点击“结束查看，提出新任务”。');
          } else {
            changeDialogue(['cancelled', 'budget_exhausted'].includes(dialogue.status) ? null : dialogue);
            appendDialogueResult(dialogue.message);
          }
          return;
        }
      }
      const contextRequestId = `chat-context-${window.crypto?.randomUUID?.() || `${Date.now()}-${Math.random().toString(16).slice(2)}`}`;
      const response = await fetch('http://localhost:32684/api/v2/chat/completions', {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
        },
        body: JSON.stringify({
          messages: [...messages, userMessage],
          session_id: getSessionId(),
          conversation_id: conversationIdRef.current,
          task_id: selectedTaskId || undefined,
          use_task_memory: Boolean(selectedTaskId) && useTaskMemory,
          allow_cloud_task_context: Boolean(selectedTaskId) && allowCloudTaskContext,
          context_retention_hours: 24,
          context_request_id: selectedTaskId ? contextRequestId : undefined,
        }),
      });

      const data = await response.json().catch(() => ({}));
      if (sendingConversation !== conversationIdRef.current) return;
      if (response.ok) {
        const rawContent = data.data.choices[0].message.content;
        if (data.data.coding_request) {
          setCodingSeed({ goal: data.data.coding_request.goal, action: 'new', autoPrepare: true, nonce: Date.now() });
          setCodingOpen(true);
          setEngineExpanded(false);
        }
        if (data.data.network_request && sendingConversation === conversationIdRef.current) {
          setNetworkQuery(data.data.network_request.query); setNetworkOpen(true);
        }
        if (data.data.trusted_dialogue && sendingConversation === conversationIdRef.current) changeDialogue(data.data.trusted_dialogue);
        // Legacy confirmation markers are not executable V2 authorizations.
        const retiredConfirmation = /^__(DELETE_CONFIRM|APP_ALLOW_CONFIRM|GUI_CONFIRM|MUSIC_SEARCH_CONFIRM)__:/.test(rawContent);
        const aiMessage = {
          role: 'assistant',
          content: retiredConfirmation ? '此结果来自已退役的操作入口，未执行任何操作。请重新发起 V2 受控任务。' : rawContent,
          execution: data.data.execution,
          context: data.data.context,
          timestamp: new Date().toLocaleTimeString()
        };
        setMessages(prev => [...prev, aiMessage]);
      } else {
        throw new Error(data.detail || data.message || `请求失败 (${response.status})`);
      }
    } catch (error) {
      console.error('发送消息失败:', error);
      message.error(`发送消息失败：${error.message || '请检查后端与模型服务'}`);
      // 保留用户原文，失败不会悄悄丢失需求；重试从当前草案继续。
    } finally {
      dialogueInFlight.current = false;
      setLoading(false);
      requestAnimationFrame(() => composerRef.current?.focus({ preventScroll: true }));
    }
  };

  const handleKeyPress = (e) => {
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault();
      sendMessage();
    }
  };

  const quickActions = [
    { text: '打开记事本', command: '帮我打开记事本' },
    { text: '查看系统信息', command: '显示系统信息' },
    { text: '当前时间', command: '现在几点了？' },
    { text: '帮助', command: '你能做什么？' }
  ];

  const handleQuickAction = (command) => {
    setInputValue(command);
  };

  const proposeAnswerAsMemory = async (item, index) => {
    if (!selectedTaskId || !item.content) return;
    setCandidateSubmitting(true);
    try {
      const response = await fetch(`http://localhost:32684/api/v2/tasks/${selectedTaskId}/memory-candidates`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'Idempotency-Key': `chat-memory-candidate-${Date.now()}-${index}` },
        body: JSON.stringify({
          content: item.content, subject_key: 'chat.summary', kind: 'summary',
          source_type: 'model_suggestion', source_ref: conversationIdRef.current,
          confidence: 0.6, sensitivity: 'private', retention_hours: 72,
        }),
      });
      const payload = await response.json();
      if (!response.ok || payload.code !== 200) throw new Error(payload.detail || payload.message);
      setMessages((previous) => previous.map((messageItem, messageIndex) => (
        messageIndex === index ? { ...messageItem, memoryCandidateStatus: 'pending' } : messageItem
      )));
      message.success('已加入待审区，尚未写入正式记忆');
    } catch (error) {
      message.error(`加入候选失败：${error.message || '请重试'}`);
    } finally {
      setCandidateSubmitting(false);
    }
  };

  const deleteCompiledContext = async () => {
    if (!contextDetail?.task_id || !contextDetail?.context_id) return;
    try {
      const response = await fetch(`http://localhost:32684/api/v2/tasks/${contextDetail.task_id}/contexts/${contextDetail.context_id}`, {
        method: 'DELETE',
        headers: { 'Idempotency-Key': `chat-context-delete-${Date.now()}` },
      });
      const payload = await response.json();
      if (!response.ok || payload.code !== 200) throw new Error(payload.detail || payload.message);
      setMessages((previous) => previous.map((item) => item.context?.context_id === contextDetail.context_id
        ? { ...item, context: { ...item.context, status: 'deleted' } }
        : item));
      setContextDetail(null);
      message.success('上下文正文已删除，审计墓碑仍保留');
    } catch (error) {
      message.error(`删除上下文失败：${error.message || '请重试'}`);
    }
  };

  const grantFilePermission = async () => {
    try {
      const response = await fetch('http://localhost:32684/api/v2/permissions/file_operations/grant', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ session_id: getSessionId(), root_path: fileRoot }),
      });
      const data = await response.json();
      if (response.status === 404) {
        throw new Error('后端仍是旧版本，请重启后端服务后再授权');
      }
      if (!response.ok || data.code !== 200) throw new Error(data.detail || data.message);
      setGrantedRoot(data.data.root_path);
      setPermissionOpen(false);
      message.success(`已授权本次会话：${data.data.root_path}`);
    } catch (error) {
      message.error(`授权失败：${error.message || '请检查目录'}`);
    }
  };

  const loadPermissionStatus = async () => {
    try {
      const response = await fetch(`http://localhost:32684/api/v2/permissions/session_status?session_id=${encodeURIComponent(getSessionId())}`);
      const data = await response.json();
      if (!response.ok || data.code !== 200) throw new Error(data.detail || data.message);
      setPermissionStatus(data.data);
      setPermissionStatusOpen(true);
    } catch (error) { message.error(`读取会话授权失败：${error.message || '请重启后端'}`); }
  };

  const scanApplications = async (deepScanDDrive = false) => {
    if (!isConnected || loading || scanMode) return;

    setScanMode(deepScanDDrive ? 'deep' : 'normal');
    try {
      const response = await fetch('http://localhost:32684/api/v2/system/software_scans', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ deep_scan_d_drive: deepScanDDrive }),
      });
      const data = await response.json();
      if (!response.ok || data.code !== 200 || !data.data?.task?.task_id) throw new Error(data.detail || data.message || '扫描任务创建失败');
      const task = data.data.task;
      const messageId = `scan-${task.task_id}`;
      setMessages(prev => [...prev, {
        client_id: messageId,
        role: 'assistant',
        content: '',
        task: { ...task, title: deepScanDDrive ? 'D 盘深度扫描' : '本机软件扫描' },
        timestamp: new Date().toLocaleTimeString(),
      }]);
      startTaskPolling(messageId, task.task_id, 'scan');
    } catch (error) {
      console.error('扫描软件失败', error);
      message.error(`扫描软件失败：${error.message || '请检查后端服务后重试'}`);
      setScanMode(null);
    }
  };

  return (
    <div className={`workspace-canvas workbench-ui workspace-studio${codingOpen ? ' is-coding-open' : ''}`}>
      <section className="workspace-dialogue">
        <header className="workspace-dialogue__header">
          <div>
            <span className="workspace-dialogue__eyebrow">当前会话</span>
            <h1>智能工作台</h1>
          </div>
          <div className="workspace-dialogue__actions"><Button size="small" icon={<HistoryOutlined />} onClick={openConversationHistory}>历史会话</Button><Button size="small" icon={<KeyOutlined />} onClick={loadPermissionStatus} disabled={!isConnected}>会话权限</Button><Button size="small" icon={<PlusOutlined />} onClick={startNewConversation}>新建对话</Button></div>
          <span className={`workspace-dialogue__connection ${isConnected ? 'is-online' : 'is-offline'}`}>
            <i />{isConnected ? '服务已连接' : '服务未连接'}
          </span>
        </header>

        {!codingOpen && <CodingTaskDock conversationId={conversationIdRef.current} snapshot={codingSnapshot}
          onOpen={() => { setCodingOpen(true); }} />}

        <div className="workspace-dialogue__messages">
          {messages.length === 0 ? (
            <div className="workspace-empty">
              <div className="workspace-empty__icon"><RobotOutlined /></div>
              <h2>开始一项工作</h2>
              <p>输入问题、操作目标或任务安排；执行敏感操作前会要求确认。</p>
              <div className="workspace-empty__actions">
                {quickActions.map((action) => (
                  <Button key={action.text} size="small" onClick={() => handleQuickAction(action.command)}>
                    {action.text}
                  </Button>
                ))}
              </div>
            </div>
          ) : (
            <div className="workspace-message-list">
              {messages.map((item, index) => (
                <article key={`${item.timestamp}-${index}`} className={`workspace-message ${item.role === 'user' ? 'is-user' : 'is-assistant'}`}>
                  <div className="workspace-message__meta">
                    <span className="workspace-message__avatar">
                      {item.role === 'user' ? <UserOutlined /> : <RobotOutlined />}
                    </span>
                    <strong>{item.role === 'user' ? '您' : '超控助手'}</strong>
                    <time>{item.timestamp}</time>
                  </div>
                  <div className="workspace-message__bubble">
                    {item.content && <CollapsibleMessageContent content={item.content} />}
                    {item.task && <WorkspaceTaskCard task={item.task} />}
                    {(item.attachments || (item.attachment ? [item.attachment] : [])).map((attachment) => <div key={attachment.attachment_id || attachment.name} className="workspace-message__attachment">{attachment.previewUrl && <img src={attachment.previewUrl} alt={attachment.name} />}<span>图片附件：{attachment.name}{attachment.ocr_status === 'completed' ? '（已本地识别）' : '（未识别文字）'}</span></div>)}
                    {item.execution && item.execution.kind !== 'answer' && (
                      <section className={`workspace-execution is-${item.execution.state || 'not-executed'}`}>
                        <header>
                          <span>本机任务状态</span>
                          <b>{executionStateLabel[item.execution.state] || '状态未知'}</b>
                        </header>
                        {item.execution.plan && <p><small>计划</small>{item.execution.plan}</p>}
                        <p><small>验证</small>{item.execution.verification || '暂无验证信息'}</p>
                        {(item.execution.evidence || []).map((evidence, evidenceIndex) => (
                          <p key={`${evidence.label}-${evidenceIndex}`}><small>{evidence.label}</small>{evidence.value}</p>
                        ))}
                      </section>
                    )}
                    {item.execution?.kind === 'answer' && (
                      <div className="workspace-answer-boundary">
                        <span>回答边界</span>{item.execution.verification}
                      </div>
                    )}
                    {item.role === 'assistant' && item.execution?.kind === 'answer' && selectedTaskId && (
                      <Button className="workspace-memory-candidate" size="small" type="text" icon={<PlusOutlined />}
                        disabled={candidateSubmitting || item.memoryCandidateStatus === 'pending'}
                        onClick={() => proposeAnswerAsMemory(item, index)}>
                        {item.memoryCandidateStatus === 'pending' ? '已加入待审记忆' : '加入记忆候选'}
                      </Button>
                    )}
                    {item.context && <button type="button" className={`workspace-context-chip is-${item.context.status || 'available'}`} onClick={() => setContextDetail(item.context)}>
                      <span>Context</span>
                      <b>{item.context.context_id.slice(0, 8)}</b>
                      <small>{item.context.memory_ids.length} 条记忆 · {item.context.status === 'deleted' ? '正文已删除' : `锚点 v${item.context.anchor_version || 0}`}</small>
                    </button>}
                  </div>
                </article>
              ))}
            </div>
          )}
          <DialogueTaskPanel key={conversationIdRef.current} value={dialogueState} onChange={changeDialogue} onResult={appendDialogueResult} isConnected={isConnected} />
          <div ref={messagesEndRef} />
        </div>

        <section className={`workspace-engine${engineExpanded ? ' is-expanded' : ' is-collapsed'}`}>
          <button type="button" className="workspace-engine__toggle" onClick={() => setEngineExpanded((expanded) => !expanded)}>
            <span><ThunderboltOutlined /> 执行引擎 <small>本机受控操作</small></span>
            <span aria-hidden="true">{engineExpanded ? '⌄' : '›'}</span>
          </button>
          {engineExpanded && (
            <div className="workspace-engine__grid">
              <button type="button" className="workspace-engine__card is-gold" disabled title="可视化编排正在迁移为本项目独立 V2 能力；现有任务可从对话入口发起。">
                <ThunderboltOutlined /><span><b>可视化编排（迁移中）</b><small>现有任务请在对话中发起</small></span>
              </button>
              <button type="button" className="workspace-engine__card is-blue" onClick={() => setAutomationOpen(true)} disabled={!isConnected}>
                <RobotOutlined /><span><b>自动化任务</b><small>查看执行进度</small></span>
              </button>
              <button type="button" className="workspace-engine__card is-green" onClick={() => scanApplications(false)} disabled={!isConnected || loading || Boolean(scanMode)}>
                <SearchOutlined /><span><b>扫描软件</b><small>{scanMode === 'normal' ? '正在扫描' : '快速扫描'}</small></span>
              </button>
              <button type="button" className="workspace-engine__card is-purple" onClick={() => scanApplications(true)} disabled={!isConnected || loading || Boolean(scanMode)}>
                <SearchOutlined /><span><b>深度扫描 D 盘</b><small>{scanMode === 'deep' ? '正在扫描' : '受控扫描'}</small></span>
              </button>
              <button type="button" className={`workspace-engine__card is-cyan ${networkGranted ? 'is-authorized' : ''}`} disabled={!isConnected} onClick={() => { setNetworkQuery(''); setNetworkOpen(true); }}>
                <GlobalOutlined /><span><b>授权联网 / 搜索</b><small>公开搜索 · 确认关键词后执行</small></span>
              </button>
              <button type="button" className={`workspace-engine__card is-orange ${grantedRoot ? 'is-authorized' : ''}`} onClick={() => setPermissionOpen(true)} disabled={!isConnected}>
                <KeyOutlined /><span><b>目录读取授权</b><small>{grantedRoot ? '已授权' : '写入需独立任务审批'}</small></span>
              </button>
            </div>
          )}
        </section>

        <footer className="workspace-composer">
          <div className="workspace-composer__coding-entry">
            <Button size="small" onClick={() => { setCodingOpen(true); setEngineExpanded(false); }}>项目工作区</Button>
            <small>直接描述需求即可创建项目；有当前项目时可继续提出修改。</small>
          </div>
          <div className="chat-anchor-chip"><button type="button" onClick={onOpenAnchor}><span>⌖</span><b>{selectedTaskId ? taskDisplayTitles[selectedTaskId] || '当前对话锚点' : '设置对话锚点'}</b><small>{selectedTaskId ? `${selectedMemoryCount} 条记忆` : '固定目标，记住要点'}</small></button></div>
          <details className="studio-context-settings"><summary>上下文使用设置 <span>{selectedTaskId ? useTaskMemory ? '目标 + 记忆' : '仅目标' : '未使用锚点'}</span></summary>
          <div className="workspace-context-controls">
            <Select
              allowClear
              value={selectedTaskId || undefined}
              onChange={selectChatTask}
              placeholder="不使用锚点"
              options={trustedTasks.map((task) => ({
                value: task.task_id,
                label: taskDisplayTitles[task.task_id] || `主题 ${task.task_id.slice(0, 8)}`,
              }))}
            />
            <label><Switch size="small" checked={useTaskMemory} onChange={setUseTaskMemory} disabled={!selectedTaskId} /><span>带上记忆</span></label>
            <label><Switch size="small" checked={allowCloudTaskContext} onChange={setAllowCloudTaskContext} disabled={!selectedTaskId} /><span>允许云端使用锚点和记忆</span></label>
            <small>{selectedTaskId
              ? `后续普通对话携带${useTaskMemory ? '目标和有效记忆' : '目标'}。使用云端模型时需允许携带这些内容。`
              : '设置目标后，可在后续普通对话中持续使用。'}</small>
          </div>
          </details>
          <TextArea
            ref={composerRef}
            value={inputValue}
            onChange={(e) => setInputValue(e.target.value)}
            onKeyPress={handleKeyPress}
            onPaste={handleImagePaste}
            onDrop={handleImageDrop}
            onDragOver={(event) => event.preventDefault()}
            placeholder="直接说你想做什么，例如：帮我做一个学生成绩管理系统；也可以继续提问…"
            autoSize={{ minRows: 2, maxRows: 5 }}
            disabled={!isConnected || loading || scanMode || ocrLoading}
          />
          <div className="workspace-composer__footer">
            <span>Enter 发送 · Shift + Enter 换行</span>
            <Upload multiple accept="image/png,image/jpeg,image/webp,image/bmp" showUploadList={false} beforeUpload={(file) => attachImage(file)} disabled={!isConnected || loading || ocrLoading}>
              <Button icon={<PaperClipOutlined />} loading={ocrLoading} title="也可以 Ctrl+V 粘贴图片">图片</Button>
            </Upload>
            <small>图片作为附件交给支持视觉的模型；本地 OCR 待开放</small>
            <Button
              type="primary"
              icon={<SendOutlined />}
              onClick={sendMessage}
              loading={loading}
              disabled={!isConnected || (!inputValue.trim() && !attachments.length) || scanMode || ocrLoading}
            >
              发送
            </Button>
          </div>
          {!isConnected && <Text type="danger">后端服务未连接，请先启动后端服务</Text>}
        </footer>
        {attachments.length > 0 && <div className="workspace-composer__attachments">{attachments.map((attachment) => <div key={attachment.attachment_id} className="workspace-composer__attachment"><img src={attachment.previewUrl} alt={attachment.name} /><div><span>{attachment.name} · {attachment.input_mode === 'vision' ? '原图将交给支持视觉能力的当前模型' : attachment.ocr_status === 'completed' ? `已识别 ${attachment.ocr_text?.length || 0} 个字符` : '尚未识别文字'}</span>{attachment.input_mode === 'ocr' && <TextArea value={attachment.ocr_text || ''} onChange={(event) => updateAttachmentText(attachment.attachment_id, event.target.value)} placeholder="可在此修正或补充添加图片文字…" autoSize={{ minRows: 2, maxRows: 5}} />}</div><Button type="link" danger size="small" onClick={() => removeAttachment(attachment.attachment_id)}>移除</Button></div>)}</div>}
      </section>
      <CodingTaskPanel key={conversationIdRef.current} conversationId={conversationIdRef.current} seed={codingSeed}
        isConnected={isConnected} visible={codingOpen} onSnapshot={setCodingSnapshot} onClose={() => setCodingOpen(false)} />
      <Modal
        title="本次回答的上下文来源"
        open={Boolean(contextDetail)}
        onCancel={() => setContextDetail(null)}
        footer={contextDetail?.status === 'deleted' ? <Button onClick={() => setContextDetail(null)}>关闭</Button> : <>
          <Button onClick={() => setContextDetail(null)}>关闭</Button>
          <Popconfirm title="只删除编译后的上下文正文，任务锚点和原始记忆保持不变。" onConfirm={deleteCompiledContext}>
            <Button danger>删除上下文正文</Button>
          </Popconfirm>
        </>}
        width={650}
      >
        {contextDetail && <div className="workspace-context-detail">
          <Descriptions bordered size="small" column={1}>
            <Descriptions.Item label="Context ID">{contextDetail.context_id}</Descriptions.Item>
            <Descriptions.Item label="任务">{contextDetail.task_id}</Descriptions.Item>
            <Descriptions.Item label="状态"><Tag color={contextDetail.status === 'available' ? 'green' : 'default'}>{contextDetail.status}</Tag></Descriptions.Item>
            <Descriptions.Item label="保留至">{new Date(contextDetail.expires_at).toLocaleString()}</Descriptions.Item>
            <Descriptions.Item label="内容哈希">{contextDetail.content_hash}</Descriptions.Item>
          </Descriptions>
          <h4>来源清单</h4>
          <List size="small" dataSource={contextDetail.source_manifest || []} renderItem={(source) => <List.Item><Tag>{source.source_type}</Tag><code>{source.source_id}</code><span>v{source.version}</span>{source.confidence != null && <small>置信度 {Number(source.confidence).toFixed(2)}</small>}</List.Item>} />
          <p>来源内容只用于回答，不会跳过工具审批、扩大资源范围或改变安全策略。</p>
        </div>}
      </Modal>
      <Drawer
        title="工作自动化任务"
        open={automationOpen}
        onClose={() => setAutomationOpen(false)}
        width={760}
        styles={{ body: { padding: 24, background: '#f0f2f5' } }}
      >
        <AutomationDashboard autoRefresh={false} />
      </Drawer>
      <Drawer title="本机历史会话" open={conversationHistoryOpen} onClose={() => setConversationHistoryOpen(false)} width={420}>
        <List dataSource={conversations} locale={{ emptyText: '暂无本机历史会话' }} renderItem={(conversation) => <List.Item actions={[<Button key="open" type="link" onClick={() => selectConversation(conversation.conversation_id)}>打开</Button>, <Button key="delete" danger type="link" disabled={loading || dialogueInFlight.current} onClick={() => deleteConversation(conversation)}>删除</Button>]}><List.Item.Meta title={conversation.conversation_id === conversationIdRef.current ? '当前会话' : '历史会话'} description={`${conversation.message_count} 条交互 · ${new Date(conversation.last_message_at).toLocaleString()}`} /></List.Item>} />
      </Drawer>
      <NetworkSearchPanel open={networkOpen} onClose={() => setNetworkOpen(false)} initialQuery={networkQuery} onPermissionChange={setNetworkGranted} />
      <Drawer title="本次会话权限中心" open={permissionStatusOpen} onClose={() => setPermissionStatusOpen(false)} width={440}>
        <p>以下授权只作用于当前浏览器页面；{permissionStatus?.expires || '关闭或刷新页面后自动失效'}。</p>
        <Descriptions bordered column={1} size="small">
          <Descriptions.Item label="文件操作">{permissionStatus?.file_operations?.granted ? `已授权：${permissionStatus.file_operations.root_path}` : '未授权'}</Descriptions.Item>
          <Descriptions.Item label="联网搜索">{permissionStatus?.network_search?.granted ? '已授权' : '未授权'}</Descriptions.Item>
          <Descriptions.Item label="软件启动">已临时允许 {permissionStatus?.application_launch?.granted_count || 0} 个软件{permissionStatus?.application_launch?.pending ? '（有待确认请求）' : ''}</Descriptions.Item>
          <Descriptions.Item label="界面自动化">{permissionStatus?.gui_automation?.pending ? '有待确认操作' : '无待确认操作'}</Descriptions.Item>
        </Descriptions>
      </Drawer>
      <Modal
        title="授权本次会话的目录读取"
        open={permissionOpen}
        onCancel={() => setPermissionOpen(false)}
        onOk={grantFilePermission}
        okText="授权"
      >
        <p>此处只授予目录读取权限；文件修改必须另行创建并审批 V2 任务。后端重启后需重新授权。</p>
        <Input value={fileRoot} onChange={(event) => setFileRoot(event.target.value)} placeholder="例如 C:\\Users\\hegua\\Desktop" />
      </Modal>
    </div>
  );
};
// 新增：默认导出组件（必须添加）
export default ChatInterface;
