/**
 * 超控项目 - 智能对话组件
 * 提供AI对话界面，支持消息发送/接收、会话管理、流式响应展示
 * 集成后端AI对话API，支持应用启动等自动化操作
 */
import React, { useState, useRef, useEffect } from 'react';
import { Input, Button, List, message, Typography, Drawer, Modal, Descriptions, Upload, Select } from 'antd';
import { SendOutlined, UserOutlined, RobotOutlined, SearchOutlined, ThunderboltOutlined, KeyOutlined, GlobalOutlined, PaperClipOutlined, HistoryOutlined, PlusOutlined } from '@ant-design/icons';
import AutomationDashboard from './AutomationDashboard';
import './ChatTaskCard.css';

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

const ChatInterface = ({ isConnected }) => {
  const [messages, setMessages] = useState([]);
  const [inputValue, setInputValue] = useState('');
  const [loading, setLoading] = useState(false);
  const [scanMode, setScanMode] = useState(null);
  const [engineExpanded, setEngineExpanded] = useState(true);
  const [automationOpen, setAutomationOpen] = useState(false);
  const [workflowOpen, setWorkflowOpen] = useState(false);
  const [workflowTemplates, setWorkflowTemplates] = useState([]);
  const [selectedWorkflowId, setSelectedWorkflowId] = useState('launch_application');
  const [workflowInputs, setWorkflowInputs] = useState({ app_name: '', window: '', folder_name: '', parent_path: '' });
  const [preparedWorkflow, setPreparedWorkflow] = useState(null);
  const [workflowLoading, setWorkflowLoading] = useState(false);
  const [permissionOpen, setPermissionOpen] = useState(false);
  const [fileRoot, setFileRoot] = useState('C:\\Users\\hegua');
  const [grantedRoot, setGrantedRoot] = useState('');
  const [pendingDeletePath, setPendingDeletePath] = useState('');
  const [pendingAppPath, setPendingAppPath] = useState('');
  const [pendingGuiPlan, setPendingGuiPlan] = useState(null);
  const [pendingMusicSearch, setPendingMusicSearch] = useState(null);
  const [musicCandidates, setMusicCandidates] = useState([]);
  const [musicLoading, setMusicLoading] = useState(false);
  const musicSearchSubmittingRef = useRef(false);
  const [networkGranted, setNetworkGranted] = useState(false);
  const [permissionStatusOpen, setPermissionStatusOpen] = useState(false);
  const [permissionStatus, setPermissionStatus] = useState(null);
  const [attachments, setAttachments] = useState([]);
  const [ocrLoading, setOcrLoading] = useState(false);
  // OCR 语言由用户按图片内容选择；多语言组合会稍慢，但不会把图片上传到云端。
  const [ocrLanguages, setOcrLanguages] = useState('chi_sim+eng');
  const [conversationHistoryOpen, setConversationHistoryOpen] = useState(false);
  const [conversations, setConversations] = useState([]);
  const messagesEndRef = useRef(null);
  const composerRef = useRef(null);
  const taskPollersRef = useRef(new Map());
  const taskPollFailuresRef = useRef(new Map());
  // 会话标识由后端在启动时签发，前端不能自行伪造或跨后端重启复用。
  const sessionIdRef = useRef(window.__ASTRA_CONTROL_SESSION_ID__ || 'local-session-unavailable');
  const conversationIdRef = useRef(getPersistentConversationId());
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
          ? `http://localhost:32684/api/v1/automation/status/${taskId}`
          : `http://localhost:32684/api/v1/runtime/tasks/${taskId}`;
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
    const response = await fetch(`http://localhost:32684/api/v1/chat/history?conversation_id=${encodeURIComponent(conversationId)}`);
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
    const conversationId = createConversationId();
    window.localStorage.setItem('astra-control-conversation-id', conversationId);
    conversationIdRef.current = conversationId;
    setMessages([]); setAttachments([]);
    requestAnimationFrame(() => composerRef.current?.focus());
  };

  const openConversationHistory = async () => {
    try {
      const response = await fetch('http://localhost:32684/api/v1/chat/conversations');
      const payload = await response.json();
      if (!response.ok || payload.code !== 200) throw new Error(payload.detail || payload.message);
      setConversations(payload.data || []); setConversationHistoryOpen(true);
    } catch (error) { message.error(`读取历史会话失败：${error.message || '请重试'}`); }
  };

  // 工作流只由后端编译为已验证的动作，前端不拼接命令，也不能绕过确认步骤。
  const openWorkflowAssistant = async () => {
    setWorkflowLoading(true);
    try {
      const response = await fetch('http://localhost:32684/api/v1/automation/workflows/templates');
      const payload = await response.json();
      if (!response.ok || payload.code !== 200) throw new Error(payload.detail || payload.message || '无法读取工作流模板');
      setWorkflowTemplates(payload.data || []);
      setPreparedWorkflow(null);
      setWorkflowOpen(true);
    } catch (error) {
      message.error(`读取工作流失败：${error.message || '请检查后端服务'}`);
    } finally {
      setWorkflowLoading(false);
    }
  };

  const prepareWorkflow = async () => {
    const selected = workflowTemplates.find((item) => item.template_id === selectedWorkflowId);
    if (!selected) return;
    if (selectedWorkflowId === 'react_login_project') {
      message.info('该项目工作流正在完善安全写入步骤，目前请先通过智能对话逐步确认创建。');
      return;
    }
    if (selectedWorkflowId === 'create_authorized_folder' && !workflowInputs.folder_name.trim()) {
      message.warning('请填写要创建的文件夹名称');
      return;
    }
    if (selectedWorkflowId !== 'create_authorized_folder' && !workflowInputs.app_name.trim()) {
      message.warning('请先填写需要启动的软件名称');
      return;
    }
    if (selectedWorkflowId === 'guided_gui_action' && !workflowInputs.window.trim()) {
      message.warning('受控界面操作还需要目标窗口名称');
      return;
    }

    setWorkflowLoading(true);
    try {
      const response = await fetch('http://localhost:32684/api/v1/automation/workflows/prepare', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          session_id: getSessionId(),
          template_id: selectedWorkflowId,
          name: selected.title,
          inputs: workflowInputs,
        }),
      });
      const payload = await response.json();
      if (!response.ok || payload.code !== 200) throw new Error(payload.detail || payload.message || '工作流计划生成失败');
      setPreparedWorkflow({ ...payload.data, title: selected.title, description: selected.description });
    } catch (error) {
      message.error(`工作流计划生成失败：${error.message || '请重试'}`);
    } finally {
      setWorkflowLoading(false);
    }
  };

  const confirmPreparedWorkflow = async () => {
    if (!preparedWorkflow?.confirmation_token) return;
    setWorkflowLoading(true);
    try {
      const response = await fetch('http://localhost:32684/api/v1/automation/plans/confirm', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ session_id: getSessionId(), confirmation_token: preparedWorkflow.confirmation_token }),
      });
      const payload = await response.json();
      if (!response.ok || payload.code !== 200) throw new Error(payload.detail || payload.message || '工作流启动失败');
      const taskId = payload.data.task_id;
      const messageId = `automation-${taskId}`;
      setMessages((previous) => [...previous, {
        client_id: messageId,
        role: 'assistant',
        content: '',
        task: {
          task_id: taskId, type: 'automation_workflow', name: preparedWorkflow.title,
          title: preparedWorkflow.title, status: payload.data.status || 'running', progress: 0,
          current_step: 0, total_steps: payload.data.total_steps,
          current_action: '准备执行', actions: preparedWorkflow.actions.map((action) => action.type),
          message: '任务已交给本地受控执行器',
        },
        timestamp: new Date().toLocaleTimeString(),
      }]);
      startTaskPolling(messageId, taskId, 'automation');
      setWorkflowOpen(false);
      setPreparedWorkflow(null);
      message.success('工作流已启动');
    } catch (error) {
      message.error(`工作流启动失败：${error.message || '请重试'}`);
    } finally {
      setWorkflowLoading(false);
    }
  };

  const selectConversation = async (conversationId) => {
    try {
      conversationIdRef.current = conversationId;
      window.localStorage.setItem('astra-control-conversation-id', conversationId);
      await loadConversation(conversationId);
      setConversationHistoryOpen(false);
    } catch (error) { message.error(`打开历史会话失败：${error.message || '请重试'}`); }
  };

  const attachImage = async (file, { runOcr = true } = {}) => {
    if (!file.type.startsWith('image/')) { message.warning('请选择图片文件'); return Upload.LIST_IGNORE; }
    if (file.size > 8 * 1024 * 1024) { message.warning('图片不能超过 8 MB'); return Upload.LIST_IGNORE; }
    if (attachments.length >= 4) { message.warning('一次最多添加 4 张图片'); return Upload.LIST_IGNORE; }
    setOcrLoading(true);
    const previewUrl = URL.createObjectURL(file);
    try {
      const form = new FormData();
      form.append('session_id', getSessionId());
      form.append('image', file);
      if (runOcr) form.append('languages', ocrLanguages);
      // Upload authentication is requested immediately before sending. This
      // matters when the backend has just restarted and invalidated a prior
      // in-memory local-control session.
      const localControlHeaders = await window.__ASTRA_GET_LOCAL_CONTROL_HEADERS__?.() || {};
      const response = await fetch(`http://localhost:32684/api/v1/chat/${runOcr ? 'ocr' : 'attachments'}`, {
        method: 'POST', body: form, headers: localControlHeaders,
      });
      const payload = await response.json();
      if (!response.ok || payload.code !== 200) throw new Error(payload.detail || payload.message);
      setAttachments((previous) => [...previous, {
        ...payload.data, previewUrl, input_mode: runOcr ? 'ocr' : 'vision',
        ocr_status: runOcr ? payload.data.ocr_status : 'not_requested',
      }]);
      message.success(payload.message);
    } catch (error) {
      URL.revokeObjectURL(previewUrl);
      message.error(`图片识别失败：${error.message || '请检查本地 OCR 环境'}`);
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
    attachImage(pastedFile, { runOcr: false });
  };

  const handleImageDrop = (event) => {
    event.preventDefault();
    const files = Array.from(event.dataTransfer?.files || []).filter((file) => file.type?.startsWith('image/')).slice(0, 4 - attachments.length);
    if (!files.length) { message.warning('请拖入图片文件'); return; }
    files.reduce((queue, file) => queue.then(() => attachImage(file, { runOcr: false })), Promise.resolve());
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

    try {
      const response = await fetch('http://localhost:32684/api/v1/chat/completions', {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
        },
        body: JSON.stringify({
          messages: [...messages, userMessage],
          session_id: getSessionId(),
          conversation_id: conversationIdRef.current,
        }),
      });

      if (response.ok) {
        const data = await response.json();
        const rawContent = data.data.choices[0].message.content;
        // 后端使用内部标记要求敏感操作确认；标记不会直接展示给用户。
        const deletionPrefix = '__DELETE_CONFIRM__:';
        const appPermissionPrefix = '__APP_ALLOW_CONFIRM__:';
        const guiPermissionPrefix = '__GUI_CONFIRM__:';
        const musicSearchPrefix = '__MUSIC_SEARCH_CONFIRM__:';
        const needsDeleteConfirmation = rawContent.startsWith(deletionPrefix);
        const needsAppPermission = rawContent.startsWith(appPermissionPrefix);
        const needsGuiPermission = rawContent.startsWith(guiPermissionPrefix);
        const needsMusicSearchConfirmation = rawContent.startsWith(musicSearchPrefix);
        if (needsDeleteConfirmation) setPendingDeletePath(rawContent.slice(deletionPrefix.length));
        if (needsAppPermission) setPendingAppPath(rawContent.slice(appPermissionPrefix.length));
        if (needsGuiPermission) setPendingGuiPlan(JSON.parse(rawContent.slice(guiPermissionPrefix.length)));
        if (needsMusicSearchConfirmation) setPendingMusicSearch(JSON.parse(rawContent.slice(musicSearchPrefix.length)));
        const aiMessage = {
          role: 'assistant',
          content: needsDeleteConfirmation ? `将删除：${rawContent.slice(deletionPrefix.length)}\n请在弹出的确认框中确认。` : needsAppPermission ? `该软件不在默认白名单中：${rawContent.slice(appPermissionPrefix.length)}\n请确认是否仅允许本次启动。` : needsGuiPermission ? `已生成界面自动化步骤，请在确认框中确认后执行。` : needsMusicSearchConfirmation ? '已识别到网易云音乐搜索请求，请在确认框中确认后执行。' : rawContent,
          execution: data.data.execution,
          timestamp: new Date().toLocaleTimeString()
        };
        setMessages(prev => [...prev, aiMessage]);
      } else {
        throw new Error(`HTTP error! status: ${response.status}`);
      }
    } catch (error) {
      console.error('发送消息失败:', error);
      message.error('发送消息失败，请检查网络连接');
      // 移除用户消息
      setMessages(prev => prev.slice(0, -1));
    } finally {
      setLoading(false);
      requestAnimationFrame(() => composerRef.current?.focus());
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

  const grantFilePermission = async () => {
    try {
      const response = await fetch('http://localhost:32684/api/v1/permissions/file_operations/grant', {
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

  const grantNetworkSearch = async () => {
    try {
      const response = await fetch('http://localhost:32684/api/v1/permissions/network_search/grant', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ session_id: getSessionId() }),
      });
      const data = await response.json();
      if (!response.ok || data.code !== 200) throw new Error(data.detail || data.message);
      setNetworkGranted(true);
      message.success('已授权本次会话联网搜索');
    } catch (error) {
      message.error(`联网授权失败：${error.message || '请重启后端'}`);
    }
  };

  const loadPermissionStatus = async () => {
    try {
      const response = await fetch(`http://localhost:32684/api/v1/permissions/session_status?session_id=${encodeURIComponent(getSessionId())}`);
      const data = await response.json();
      if (!response.ok || data.code !== 200) throw new Error(data.detail || data.message);
      setPermissionStatus(data.data);
      setPermissionStatusOpen(true);
    } catch (error) { message.error(`读取会话授权失败：${error.message || '请重启后端'}`); }
  };

  const confirmDeletion = async () => {
    try {
      const response = await fetch('http://localhost:32684/api/v1/file_operations/delete_confirm', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ session_id: getSessionId() }),
      });
      const data = await response.json();
      if (!response.ok || data.code !== 200) throw new Error(data.detail || data.message);
      setMessages(prev => [...prev, { role: 'assistant', content: `已删除：${data.data.path}`, timestamp: new Date().toLocaleTimeString() }]);
      setPendingDeletePath('');
      message.success('删除完成');
    } catch (error) {
      message.error(`删除失败：${error.message || '请重试'}`);
    }
  };

  const allowApplicationOnce = async () => {
    try {
      const response = await fetch('http://localhost:32684/api/v1/permissions/applications/allow_once', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ session_id: getSessionId() }) });
      const data = await response.json();
      if (!response.ok || data.code !== 200) throw new Error(data.detail || data.message);
      setMessages(prev => [...prev, { role: 'assistant', content: `已仅在本次会话允许并启动：${data.data.path}`, timestamp: new Date().toLocaleTimeString() }]);
      setPendingAppPath('');
    } catch (error) { message.error(`启动失败：${error.message || '请重试'}`); }
  };

  const allowGuiActionOnce = async () => {
    try {
      const response = await fetch('http://localhost:32684/api/v1/permissions/gui/allow_once', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ session_id: getSessionId() }) });
      const data = await response.json();
      if (!response.ok || data.code !== 200) throw new Error(data.detail || data.message);
      setMessages(prev => [...prev, { role: 'assistant', content: data.message, timestamp: new Date().toLocaleTimeString() }]);
      setPendingGuiPlan(null);
    } catch (error) { message.error(`界面自动化失败：${error.message || '请确认窗口和控件名称'}`); }
  };

  const confirmMusicSearch = async () => {
    if (!pendingMusicSearch || musicSearchSubmittingRef.current) return;
    musicSearchSubmittingRef.current = true;
    setMusicLoading(true);
    try {
      const response = await fetch('http://localhost:32684/api/v1/music/netease/search/confirm', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ session_id: getSessionId(), confirmation_token: pendingMusicSearch.token }),
      });
      const data = await response.json();
      if (!response.ok || data.code !== 200) throw new Error(data.detail || data.message);
      const candidates = data.data?.candidates || [];
      setMusicCandidates(candidates);
      setPendingMusicSearch(null);
      setMessages(prev => [...prev, { role: 'assistant', content: `已在网易云中搜索完成，读取到 ${candidates.length} 个候选项。请在弹出的列表中选择播放版本。`, timestamp: new Date().toLocaleTimeString() }]);
    } catch (error) {
      message.error(`网易云搜索失败：${error.message || '请确认网易云窗口已打开'}`);
    } finally {
      musicSearchSubmittingRef.current = false;
      setMusicLoading(false);
    }
  };

  const playMusicCandidate = async (candidate) => {
    setMusicLoading(true);
    try {
      const response = await fetch('http://localhost:32684/api/v1/music/netease/play', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ session_id: getSessionId(), index: candidate.index }),
      });
      const data = await response.json();
      if (!response.ok || data.code !== 200) throw new Error(data.detail || data.message);
      setMessages(prev => [...prev, { role: 'assistant', content: `已请求网易云播放你选择的版本：${candidate.title}`, timestamp: new Date().toLocaleTimeString() }]);
      setMusicCandidates([]);
      message.success('已发送播放请求');
    } catch (error) {
      message.error(`播放失败：${error.message || '搜索结果可能已变化，请重新搜索'}`);
    } finally { setMusicLoading(false); }
  };

  const scanApplications = async (deepScanDDrive = false) => {
    if (!isConnected || loading || scanMode) return;

    setScanMode(deepScanDDrive ? 'deep' : 'normal');
    try {
      const response = await fetch('http://localhost:32684/api/v1/system/software_scans', {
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
    <div className="workspace-canvas workbench-ui">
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
                  </div>
                </article>
              ))}
            </div>
          )}
          <div ref={messagesEndRef} />
        </div>

        <section className={`workspace-engine${engineExpanded ? ' is-expanded' : ' is-collapsed'}`}>
          <button type="button" className="workspace-engine__toggle" onClick={() => setEngineExpanded((expanded) => !expanded)}>
            <span><ThunderboltOutlined /> 执行引擎 <small>本机受控操作</small></span>
            <span aria-hidden="true">{engineExpanded ? '⌄' : '›'}</span>
          </button>
          {engineExpanded && (
            <div className="workspace-engine__grid">
              <button type="button" className="workspace-engine__card is-gold" onClick={openWorkflowAssistant} disabled={!isConnected || workflowLoading}>
                <ThunderboltOutlined /><span><b>创建工作流</b><small>可视化编排</small></span>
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
              <button type="button" className={`workspace-engine__card is-cyan ${networkGranted ? 'is-authorized' : ''}`} onClick={grantNetworkSearch} disabled={!isConnected || networkGranted}>
                <GlobalOutlined /><span><b>联网搜索</b><small>{networkGranted ? '已授权' : '需要授权'}</small></span>
              </button>
              <button type="button" className={`workspace-engine__card is-orange ${grantedRoot ? 'is-authorized' : ''}`} onClick={() => setPermissionOpen(true)} disabled={!isConnected}>
                <KeyOutlined /><span><b>文件操作</b><small>{grantedRoot ? '已授权' : '需要授权'}</small></span>
              </button>
            </div>
          )}
        </section>

        <footer className="workspace-composer">
          <TextArea
            ref={composerRef}
            value={inputValue}
            onChange={(e) => setInputValue(e.target.value)}
            onKeyPress={handleKeyPress}
            onPaste={handleImagePaste}
            onDrop={handleImageDrop}
            onDragOver={(event) => event.preventDefault()}
            placeholder="输入问题，或拖入 / Ctrl+V 粘贴图片…"
            autoSize={{ minRows: 2, maxRows: 5 }}
            disabled={!isConnected || loading || scanMode || ocrLoading}
          />
          <div className="workspace-composer__footer">
            <span>Enter 发送 · Shift + Enter 换行</span>
            <Upload multiple accept="image/png,image/jpeg,image/webp,image/bmp" showUploadList={false} beforeUpload={(file) => attachImage(file, { runOcr: true })} disabled={!isConnected || loading || ocrLoading}>
              <Button icon={<PaperClipOutlined />} loading={ocrLoading}>图片识别 / Ctrl+V 粘贴</Button>
            </Upload>
            <Select
              value={ocrLanguages}
              onChange={setOcrLanguages}
              disabled={!isConnected || loading || ocrLoading}
              style={{ width: 148 }}
              options={[
                { value: 'chi_sim+eng', label: '简中 + 英文' },
                { value: 'chi_tra+eng', label: '繁中 + 英文' },
                { value: 'jpn+eng', label: '日文 + 英文' },
                { value: 'kor+eng', label: '韩文 + 英文' },
                { value: 'fra+deu+spa+eng', label: '欧洲语种' },
                { value: 'rus+eng', label: '俄文 + 英文' },
                { value: 'ara+eng', label: '阿拉伯文 + 英文' },
                { value: 'chi_sim+chi_tra+eng+jpn+kor', label: '东亚多语言' },
              ]}
            />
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
        {attachments.length > 0 && <div className="workspace-composer__attachments">{attachments.map((attachment) => <div key={attachment.attachment_id} className="workspace-composer__attachment"><img src={attachment.previewUrl} alt={attachment.name} /><div><span>{attachment.name} · {attachment.input_mode === 'vision' ? '原图将交给支持视觉能力的当前模型' : attachment.ocr_status === 'completed' ? `已识别 ${attachment.ocr_text?.length || 0} 个字符` : '尚未识别文字'}</span>{attachment.input_mode === 'ocr' && <TextArea value={attachment.ocr_text || ''} onChange={(event) => updateAttachmentText(attachment.attachment_id, event.target.value)} placeholder="可在此修正或补充图片识别文字…" autoSize={{ minRows: 2, maxRows: 5}} />}</div><Button type="link" danger size="small" onClick={() => removeAttachment(attachment.attachment_id)}>移除</Button></div>)}</div>}
      </section>
      <Modal
        title={preparedWorkflow ? `确认工作流：${preparedWorkflow.title}` : '创建受控工作流'}
        open={workflowOpen}
        onCancel={() => { setWorkflowOpen(false); setPreparedWorkflow(null); }}
        onOk={preparedWorkflow ? confirmPreparedWorkflow : prepareWorkflow}
        confirmLoading={workflowLoading}
        okText={preparedWorkflow ? '确认并启动' : '生成执行计划'}
        width={620}
      >
        {!preparedWorkflow ? (
          <div className="workspace-workflow-dialog">
            <p>工作流会先生成受控计划，再由你确认执行。它不会自动输入密码、验证码或付款信息。</p>
            <div className="workspace-workflow-dialog__templates">
              {workflowTemplates.map((template) => (
                <button
                  type="button"
                  key={template.template_id}
                  className={selectedWorkflowId === template.template_id ? 'is-selected' : ''}
                  onClick={() => setSelectedWorkflowId(template.template_id)}
                >
                  <strong>{template.title}</strong>
                  <small>{template.description}</small>
                </button>
              ))}
            </div>
            {selectedWorkflowId === 'create_authorized_folder' ? <>
              <label>文件夹名称<Input value={workflowInputs.folder_name} onChange={(event) => setWorkflowInputs((previous) => ({ ...previous, folder_name: event.target.value }))} placeholder="例如：项目资料" /></label>
              <label>授权目录内的父路径（可选）<Input value={workflowInputs.parent_path} onChange={(event) => setWorkflowInputs((previous) => ({ ...previous, parent_path: event.target.value }))} placeholder="留空表示直接创建在本次授权根目录" /></label>
              <p className="workspace-workflow-dialog__notice">需要先在右侧“授权文件操作”中选择目录；此工作流不会覆盖已有文件夹。</p>
            </> : <label>软件名称<Input value={workflowInputs.app_name} onChange={(event) => setWorkflowInputs((previous) => ({ ...previous, app_name: event.target.value }))} placeholder="例如：notepad、VS Code、网易云音乐" /></label>}
            {selectedWorkflowId === 'guided_gui_action' && <label>目标窗口名称<Input value={workflowInputs.window} onChange={(event) => setWorkflowInputs((previous) => ({ ...previous, window: event.target.value }))} placeholder="例如：网易云音乐" /></label>}
            {selectedWorkflowId === 'react_login_project' && <p className="workspace-workflow-dialog__notice">该模板正在完善项目文件写入与二次确认流程，当前不会直接执行。</p>}
          </div>
        ) : (
          <div className="workspace-workflow-dialog workspace-workflow-dialog__confirm">
            <p>{preparedWorkflow.description}</p>
            <p>以下动作已由后端白名单校验。确认后会立即启动，并写入自动化记录与安全审计。</p>
            <ol>
              {(preparedWorkflow.actions || []).map((action, index) => <li key={`${action.type}-${index}`}>{action.type === 'create_folder' ? `创建文件夹：${action.parent_path || '授权根目录'} / ${action.name}` : action.type === 'launch_app' ? `启动软件：${action.app_name}` : action.type === 'gui_focus' ? `聚焦窗口：${action.window}` : action.type === 'wait' ? `等待 ${action.seconds} 秒` : action.type}</li>)}
            </ol>
          </div>
        )}
      </Modal>
      <Drawer
        title="工作自动化任务"
        open={automationOpen}
        onClose={() => setAutomationOpen(false)}
        width={760}
        styles={{ body: { padding: 24, background: '#f0f2f5' } }}
      >
        <AutomationDashboard />
      </Drawer>
      <Drawer title="本机历史会话" open={conversationHistoryOpen} onClose={() => setConversationHistoryOpen(false)} width={420}>
        <List dataSource={conversations} locale={{ emptyText: '暂无本机历史会话' }} renderItem={(conversation) => <List.Item actions={[<Button key="open" type="link" onClick={() => selectConversation(conversation.conversation_id)}>打开</Button>]}><List.Item.Meta title={conversation.conversation_id === conversationIdRef.current ? '当前会话' : '历史会话'} description={`${conversation.message_count} 条交互 · ${new Date(conversation.last_message_at).toLocaleString()}`} /></List.Item>} />
      </Drawer>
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
        title="授权本次会话的文件操作"
        open={permissionOpen}
        onCancel={() => setPermissionOpen(false)}
        onOk={grantFilePermission}
        okText="授权"
      >
        <p>关闭或刷新页面后需重新授权。仅允许在当前用户目录内操作。</p>
        <Input value={fileRoot} onChange={(event) => setFileRoot(event.target.value)} placeholder="例如 C:\\Users\\hegua\\Desktop" />
      </Modal>
      <Modal title="确认删除" open={Boolean(pendingDeletePath)} onCancel={() => setPendingDeletePath('')} onOk={confirmDeletion} okText="确认删除" okButtonProps={{ danger: true }}>
        <p>此操作会永久删除以下内容，无法恢复：</p>
        <Text strong>{pendingDeletePath}</Text>
      </Modal>
      <Modal title="仅本次允许启动" open={Boolean(pendingAppPath)} onCancel={() => setPendingAppPath('')} onOk={allowApplicationOnce} okText="允许并启动">
        <p>该程序不在默认白名单中。本次会话结束后授权自动失效：</p><Text strong>{pendingAppPath}</Text>
      </Modal>
      <Modal title="确认界面自动化操作" open={Boolean(pendingGuiPlan)} onCancel={() => setPendingGuiPlan(null)} onOk={allowGuiActionOnce} okText="确认执行">
        {pendingGuiPlan && <><p>请确认目标窗口和控件正确。密码、验证码不会被自动输入。</p><Text>窗口：{pendingGuiPlan.window}</Text><br /><Text>操作：{pendingGuiPlan.action === 'click' ? '点击' : pendingGuiPlan.action === 'type' ? '输入文本' : '聚焦窗口'}</Text>{pendingGuiPlan.control && <><br /><Text>控件：{pendingGuiPlan.control}</Text></>}{pendingGuiPlan.text && <><br /><Text>输入：{pendingGuiPlan.text}</Text></>}</>}
      </Modal>
      <Modal title="确认在网易云搜索" open={Boolean(pendingMusicSearch)} onCancel={() => { musicSearchSubmittingRef.current = false; setPendingMusicSearch(null); }} onOk={confirmMusicSearch} confirmLoading={musicLoading} okText="确认搜索">
        <p>系统将只在已登录的网易云音乐客户端中搜索以下关键词，并读取当前结果页最多五项可见名称：</p>
        <Text strong>{pendingMusicSearch?.query}</Text>
        <p style={{ marginTop: 12 }}>不会读取账号信息、密码、Cookie 或付款信息。</p>
      </Modal>
      <Modal title="选择要播放的网易云版本" open={musicCandidates.length > 0} onCancel={() => setMusicCandidates([])} footer={null}>
        <p>请确认要播放的版本。候选项来自当前网易云搜索结果页的可见文字。</p>
        <List dataSource={musicCandidates} renderItem={(candidate) => <List.Item actions={[<Button key="play" type="primary" loading={musicLoading} onClick={() => playMusicCandidate(candidate)}>播放此版本</Button>]}><List.Item.Meta title={`${candidate.index}. ${candidate.title}`} /></List.Item>} />
      </Modal>
    </div>
  );
};
// 新增：默认导出组件（必须添加）
export default ChatInterface;
