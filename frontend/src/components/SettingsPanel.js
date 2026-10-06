import React, { useCallback, useEffect, useMemo, useState } from 'react';
import { Button, Form, Input, InputNumber, Select, Spin, Switch, message } from 'antd';
import {
  ApiOutlined, BellOutlined, BgColorsOutlined, BugOutlined, BulbOutlined, CodeOutlined,
  DatabaseOutlined, DeleteOutlined, ExperimentOutlined, GlobalOutlined, LinkOutlined,
  LockOutlined, MailOutlined, NotificationOutlined, ReloadOutlined, SafetyCertificateOutlined,
  SaveOutlined, SettingOutlined, SoundOutlined, ThunderboltOutlined, UserOutlined,
} from '@ant-design/icons';

const { TextArea } = Input;
const API_BASE = 'http://localhost:32684/api/v2';
const defaultSettings = {
  appName: '超控助手', language: 'zh-CN', theme: 'light', notificationsEnabled: true,
  soundEnabled: true, emailNotifications: false, aiProvider: 'deepseek',
  aiModel: 'deepseek-v4-flash', ollamaBaseUrl: 'http://127.0.0.1:11434',
  newsSearchMode: 'domestic_browser', domesticSearchEngine: 'baidu', maxTokens: 1000,
  temperature: 0.7, autoSave: true, backupInterval: 30, logLevel: 'info', debugMode: false,
  experimentalFeatures: false, apiEndpoint: 'http://localhost:32684', customConfig: '',
};
const defaultAlertPolicy = {
  connection_warning_threshold: 20, signature_stale_days: 7,
  pending_updates_warning_threshold: 1, monitor_defender_events: true,
  monitor_connection_count: true, monitor_sensitive_ports: true,
};
const SECTIONS = [
  { key: 'general', label: '通用', title: '通用设置', subtitle: '名称、语言与提醒方式', icon: <SettingOutlined /> },
  { key: 'model', label: '模型', title: '模型与生成偏好', subtitle: '智能助手、生成参数与模型选择', icon: <BulbOutlined /> },
  { key: 'security', label: '安全', title: '安全策略', subtitle: '访问控制、审计与数据保护', icon: <SafetyCertificateOutlined />, badge: 1 },
  { key: 'backup', label: '备份', title: '备份与告警监测', subtitle: '自动备份、告警规则与恢复策略', icon: <DatabaseOutlined /> },
  { key: 'connection', label: '连接', title: '高级连接', subtitle: '接口地址、代理与实验功能', icon: <LinkOutlined /> },
  { key: 'preset', label: '预设', title: '快捷预设', subtitle: '常用配置快速切换与保存', icon: <ThunderboltOutlined /> },
  { key: 'debug', label: '调试', title: '开发调试', subtitle: '开发者工具、日志与调试选项', icon: <CodeOutlined /> },
];

function SettingCard({ icon, title, description, children, wide = false }) {
  return <article className={`source-setting-card ${wide ? 'is-wide' : ''}`}>
    <div className="source-setting-card__head"><span>{icon}</span><strong>{title}</strong></div>
    <p>{description}</p><div className="source-setting-card__control">{children}</div>
  </article>;
}
function FormSwitch({ name }) {
  return <Form.Item name={name} valuePropName="checked" noStyle><Switch checkedChildren="开启" unCheckedChildren="关闭" /></Form.Item>;
}

export default function SettingsPanel() {
  const [form] = Form.useForm();
  const [settings, setSettings] = useState(defaultSettings);
  const [activeSection, setActiveSection] = useState('general');
  const [loading, setLoading] = useState(false);
  const [connected, setConnected] = useState(false);
  const [alertPolicy, setAlertPolicy] = useState(defaultAlertPolicy);
  const [knowledgeDocuments, setKnowledgeDocuments] = useState([]);
  const [knowledgeTitle, setKnowledgeTitle] = useState('');
  const [knowledgeContent, setKnowledgeContent] = useState('');
  const [knowledgeLoading, setKnowledgeLoading] = useState(false);
  const [presetName, setPresetName] = useState('我的预设');
  const section = useMemo(() => SECTIONS.find((item) => item.key === activeSection) || SECTIONS[0], [activeSection]);

  const loadSettings = useCallback(async ({ quiet = false } = {}) => {
    setLoading(true);
    try {
      const response = await fetch(`${API_BASE}/settings`); const payload = await response.json();
      if (!response.ok || payload.code !== 200) throw new Error(payload.detail || payload.message);
      const loaded = { ...defaultSettings, ...(payload.data || {}) };
      setSettings(loaded); form.setFieldsValue(loaded); setConnected(true);
      if (!quiet) message.success('设置已刷新');
    } catch (error) { setConnected(false); if (!quiet) message.error(`读取设置失败：${error.message || '后端未连接'}`); }
    finally { setLoading(false); }
  }, [form]);
  const loadAlertPolicy = useCallback(async () => {
    try {
      const response = await fetch(`${API_BASE}/security/alert_policy`); const payload = await response.json();
      if (!response.ok || payload.code !== 200) throw new Error(payload.detail || payload.message);
      setAlertPolicy({ ...defaultAlertPolicy, ...(payload.data || {}) });
    } catch (error) { console.error('Unable to load alert policy', error); }
  }, []);
  const loadKnowledgeDocuments = useCallback(async () => {
    try {
      const response = await fetch(`${API_BASE}/knowledge/documents`); const payload = await response.json();
      if (!response.ok || payload.code !== 200) throw new Error(payload.detail || payload.message);
      setKnowledgeDocuments(payload.data || []);
    } catch (error) { console.error('Unable to load knowledge documents', error); }
  }, []);
  useEffect(() => { loadSettings({ quiet: true }); loadAlertPolicy(); loadKnowledgeDocuments(); }, [loadSettings, loadAlertPolicy, loadKnowledgeDocuments]);

  const saveKnowledgeDocument = async () => {
    if (!knowledgeTitle.trim() || !knowledgeContent.trim()) return message.warning('请输入资料标题和内容');
    setKnowledgeLoading(true);
    try {
      const response = await fetch(`${API_BASE}/knowledge/documents`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ title: knowledgeTitle, content: knowledgeContent }) });
      const payload = await response.json(); if (!response.ok || payload.code !== 200) throw new Error(payload.detail || payload.message);
      setKnowledgeTitle(''); setKnowledgeContent(''); await loadKnowledgeDocuments(); message.success('资料已保存到本机知识库');
    } catch (error) { message.error(`保存资料失败：${error.message || '请重试'}`); } finally { setKnowledgeLoading(false); }
  };
  const removeKnowledgeDocument = async (documentId) => {
    setKnowledgeLoading(true);
    try {
      const response = await fetch(`${API_BASE}/knowledge/documents/${documentId}`, { method: 'DELETE' }); const payload = await response.json();
      if (!response.ok || payload.code !== 200) throw new Error(payload.detail || payload.message);
      await loadKnowledgeDocuments(); message.success('已删除本地资料');
    } catch (error) { message.error(`删除资料失败：${error.message || '请重试'}`); } finally { setKnowledgeLoading(false); }
  };
  const saveAlertPolicy = async () => {
    const response = await fetch(`${API_BASE}/security/alert_policy`, { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(alertPolicy) });
    const payload = await response.json(); if (!response.ok || payload.code !== 200) throw new Error(payload.detail || payload.message);
    setAlertPolicy({ ...defaultAlertPolicy, ...(payload.data || {}) });
  };
  const handleSave = async (values) => {
    setLoading(true);
    try {
      const response = await fetch(`${API_BASE}/settings`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ ...settings, ...values }) });
      const payload = await response.json(); if (!response.ok || payload.code !== 200) throw new Error(payload.detail || payload.message);
      if (activeSection === 'security' || activeSection === 'backup') await saveAlertPolicy();
      const saved = { ...defaultSettings, ...(payload.data?.settings || values) };
      setSettings(saved); form.setFieldsValue(saved); setConnected(true); message.success('设置已保存');
    } catch (error) { message.error(`保存失败：${error.message || '请重试'}`); } finally { setLoading(false); }
  };
  const handleReset = () => { form.setFieldsValue(settings); setAlertPolicy(defaultAlertPolicy); message.info('已恢复为上次保存的设置'); };
  const applyPreset = (preset) => {
    const presets = {
      daily: { notificationsEnabled: true, soundEnabled: true, autoSave: true, backupInterval: 30, logLevel: 'info', debugMode: false, experimentalFeatures: false, temperature: 0.7 },
      quiet: { notificationsEnabled: false, soundEnabled: false, autoSave: true, backupInterval: 60, logLevel: 'warn', debugMode: false, experimentalFeatures: false, temperature: 0.5 },
      developer: { notificationsEnabled: true, soundEnabled: true, autoSave: true, backupInterval: 15, logLevel: 'debug', debugMode: true, experimentalFeatures: true, temperature: 0.7 },
    };
    form.setFieldsValue({ ...form.getFieldsValue(), ...presets[preset] }); message.info('预设已应用，保存后写入本地设置');
  };

  const cards = {
    general: <>
      <SettingCard icon={<UserOutlined />} title="应用名称" description="当前工作区显示名称"><Form.Item name="appName" noStyle rules={[{ required: true }]}><Input variant="borderless" /></Form.Item></SettingCard>
      <SettingCard icon={<GlobalOutlined />} title="语言" description="界面显示语言"><Form.Item name="language" noStyle><Select variant="borderless" options={[{ value: 'zh-CN', label: '简体中文' }, { value: 'en-US', label: 'English' }, { value: 'ja-JP', label: '日本語' }]} /></Form.Item></SettingCard>
      <SettingCard icon={<BgColorsOutlined />} title="主题" description="界面配色方案"><Form.Item name="theme" noStyle><Select variant="borderless" options={[{ value: 'light', label: '浅色主题' }, { value: 'dark', label: '深色主题' }, { value: 'auto', label: '跟随系统' }]} /></Form.Item></SettingCard>
      <SettingCard icon={<BellOutlined />} title="启用通知" description="系统事件与状态提醒"><FormSwitch name="notificationsEnabled" /></SettingCard>
      <SettingCard icon={<NotificationOutlined />} title="安静模式" description="关闭声音与桌面通知"><Button type="text" onClick={() => form.setFieldsValue({ notificationsEnabled: false, soundEnabled: false })}>一键启用</Button></SettingCard>
      <SettingCard icon={<SoundOutlined />} title="启用声音" description="通知提示音"><FormSwitch name="soundEnabled" /></SettingCard>
      <SettingCard icon={<MailOutlined />} title="邮件通知" description="重要事件邮件推送"><FormSwitch name="emailNotifications" /></SettingCard>
    </>,
    model: <>
      <SettingCard icon={<BulbOutlined />} title="默认模型" description="选择主要使用的 AI 模型"><Form.Item name="aiModel" noStyle><Input variant="borderless" /></Form.Item></SettingCard>
      <SettingCard icon={<ExperimentOutlined />} title="温度参数" description="控制生成内容的随机性"><Form.Item name="temperature" noStyle><Select variant="borderless" options={[{ value: 0.1, label: '0.1（精确）' }, { value: 0.5, label: '0.5（平衡）' }, { value: 0.7, label: '0.7（自然）' }, { value: 0.9, label: '0.9（创造）' }]} /></Form.Item></SettingCard>
      <SettingCard icon={<CodeOutlined />} title="最大上下文" description="单次生成最大 Token 数"><Form.Item name="maxTokens" noStyle><InputNumber variant="borderless" min={100} max={4000} /></Form.Item></SettingCard>
      <SettingCard icon={<ApiOutlined />} title="模型提供方" description="云端 DeepSeek 或本地 Ollama"><Form.Item name="aiProvider" noStyle><Select variant="borderless" options={[{ value: 'deepseek', label: 'DeepSeek 云端' }, { value: 'ollama', label: '本地 Ollama' }]} /></Form.Item></SettingCard>
      <SettingCard icon={<DatabaseOutlined />} title="本地知识库" description={`本机资料 ${knowledgeDocuments.length} 项`} wide><div className="source-setting-card__knowledge"><Input value={knowledgeTitle} onChange={(e) => setKnowledgeTitle(e.target.value)} placeholder="资料标题" /><TextArea value={knowledgeContent} onChange={(e) => setKnowledgeContent(e.target.value)} placeholder="粘贴本地资料内容…" autoSize={{ minRows: 2, maxRows: 5 }} /><Button onClick={saveKnowledgeDocument} loading={knowledgeLoading}>保存本地资料</Button>{knowledgeDocuments.map((document) => <div className="source-knowledge-row" key={document.document_id}><span>{document.title}</span><Button type="text" danger icon={<DeleteOutlined />} onClick={() => removeKnowledgeDocument(document.document_id)} /></div>)}</div></SettingCard>
    </>,
    security: <>
      <SettingCard icon={<SafetyCertificateOutlined />} title="记录 Defender 事件" description="在审计中保留本机安全事件"><Switch checked={alertPolicy.monitor_defender_events} onChange={(checked) => setAlertPolicy((v) => ({ ...v, monitor_defender_events: checked }))} checkedChildren="开启" unCheckedChildren="关闭" /></SettingCard>
      <SettingCard icon={<LockOutlined />} title="连接数量监控" description="检测单进程异常外联数量"><Switch checked={alertPolicy.monitor_connection_count} onChange={(checked) => setAlertPolicy((v) => ({ ...v, monitor_connection_count: checked }))} checkedChildren="开启" unCheckedChildren="关闭" /></SettingCard>
      <SettingCard icon={<NotificationOutlined />} title="外联告警阈值" description="单进程活动连接临界值"><InputNumber variant="borderless" min={1} max={500} value={alertPolicy.connection_warning_threshold} onChange={(value) => setAlertPolicy((v) => ({ ...v, connection_warning_threshold: value || 1 }))} addonAfter="条" /></SettingCard>
      <SettingCard icon={<ApiOutlined />} title="敏感端口监控" description="监控公网 23 / 445 / 3389 端口"><Switch checked={alertPolicy.monitor_sensitive_ports} onChange={(checked) => setAlertPolicy((v) => ({ ...v, monitor_sensitive_ports: checked }))} checkedChildren="开启" unCheckedChildren="关闭" /></SettingCard>
    </>,
    backup: <>
      <SettingCard icon={<DatabaseOutlined />} title="自动备份" description="定时保存本地配置数据"><FormSwitch name="autoSave" /></SettingCard>
      <SettingCard icon={<ReloadOutlined />} title="备份频率" description="本地设置备份执行间隔"><Form.Item name="backupInterval" noStyle><Select variant="borderless" options={[{ value: 15, label: '每 15 分钟' }, { value: 30, label: '每 30 分钟' }, { value: 60, label: '每小时' }, { value: 1440, label: '每日' }]} /></Form.Item></SettingCard>
      <SettingCard icon={<NotificationOutlined />} title="更新告警阈值" description="待安装更新触发告警的数量"><InputNumber variant="borderless" min={1} max={100} value={alertPolicy.pending_updates_warning_threshold} onChange={(value) => setAlertPolicy((v) => ({ ...v, pending_updates_warning_threshold: value || 1 }))} addonAfter="项" /></SettingCard>
      <SettingCard icon={<SafetyCertificateOutlined />} title="病毒库过期阈值" description="Defender 病毒库过期天数"><InputNumber variant="borderless" min={1} max={60} value={alertPolicy.signature_stale_days} onChange={(value) => setAlertPolicy((v) => ({ ...v, signature_stale_days: value || 1 }))} addonAfter="天" /></SettingCard>
    </>,
    connection: <>
      <SettingCard icon={<LinkOutlined />} title="API 端点" description="星枢智控本地后端服务地址"><Form.Item name="apiEndpoint" noStyle><Input variant="borderless" /></Form.Item></SettingCard>
      <SettingCard icon={<ApiOutlined />} title="Ollama 地址" description="仅允许 localhost 或 127.0.0.1"><Form.Item name="ollamaBaseUrl" noStyle><Input variant="borderless" /></Form.Item></SettingCard>
      <SettingCard icon={<GlobalOutlined />} title="新闻搜索" description="检索方式与国内搜索引擎"><div className="source-inline-controls"><Form.Item name="newsSearchMode" noStyle><Select variant="borderless" options={[{ value: 'domestic_browser', label: '国内浏览器' }, { value: 'verified_rss', label: '可验证 RSS' }]} /></Form.Item><Form.Item name="domesticSearchEngine" noStyle><Select variant="borderless" options={[{ value: 'baidu', label: '百度新闻' }, { value: 'sogou', label: '搜狗新闻' }, { value: '360', label: '360 新闻' }]} /></Form.Item></div></SettingCard>
    </>,
    preset: <>
      <SettingCard icon={<ThunderboltOutlined />} title="快速切换" description="一键切换常用配置"><Select variant="borderless" defaultValue="developer" onChange={applyPreset} options={[{ value: 'daily', label: '日常使用' }, { value: 'quiet', label: '安静模式' }, { value: 'developer', label: '开发模式' }]} /></SettingCard>
      <SettingCard icon={<SaveOutlined />} title="保存预设" description="保存当前配置的预设名称"><div className="source-inline-controls"><Input variant="borderless" value={presetName} onChange={(e) => setPresetName(e.target.value)} /><Button type="text" onClick={() => message.success(`已保留预设名称：${presetName}`)}>确认</Button></div></SettingCard>
    </>,
    debug: <>
      <SettingCard icon={<BugOutlined />} title="启用调试" description="显示调试信息与日志"><FormSwitch name="debugMode" /></SettingCard>
      <SettingCard icon={<CodeOutlined />} title="日志级别" description="控制日志输出详细程度"><Form.Item name="logLevel" noStyle><Select variant="borderless" options={[{ value: 'error', label: 'Error' }, { value: 'warn', label: 'Warn' }, { value: 'info', label: 'Info' }, { value: 'debug', label: 'Debug' }]} /></Form.Item></SettingCard>
      <SettingCard icon={<ExperimentOutlined />} title="实验功能" description="启用测试中的新特性"><FormSwitch name="experimentalFeatures" /></SettingCard>
      <SettingCard icon={<ApiOutlined />} title="自定义配置" description="高级 JSON 配置"><Form.Item name="customConfig" noStyle><TextArea variant="borderless" autoSize={{ minRows: 1, maxRows: 5 }} placeholder='{"key":"value"}' /></Form.Item></SettingCard>
    </>,
  };

  return <section className="source-settings-page">
    <header className="source-settings-page__top"><div><h1>系统设置</h1><span>本地运行与偏好配置</span></div><div className="source-settings-page__actions"><span className={connected ? 'is-connected' : 'is-disconnected'}><i />{connected ? '服务已连接' : '服务未连接'}</span><Button type="text" icon={<ReloadOutlined spin={loading} />} onClick={() => loadSettings()}>刷新</Button></div></header>
    <div className="source-settings-page__body"><aside className="source-settings-page__categories">{SECTIONS.map((item) => <button type="button" key={item.key} className={activeSection === item.key ? 'is-active' : ''} onClick={() => setActiveSection(item.key)}><span>{item.icon}</span><b>{item.label}</b>{item.badge && <em>{item.badge}</em>}</button>)}</aside>
      <main className="source-settings-page__content"><div className="source-settings-page__section-head"><h2>{section.title}</h2><p>{section.subtitle}</p></div>
        <Form className="source-settings-form" form={form} initialValues={defaultSettings} onFinish={handleSave}><Spin spinning={loading}><div className="source-settings-grid">{cards[activeSection]}</div></Spin><footer className="source-settings-page__footer"><Button type="text" onClick={handleReset}>重置</Button><Button type="text" htmlType="submit" loading={loading}>保存所有设置</Button></footer></Form>
      </main></div>
  </section>;
}
