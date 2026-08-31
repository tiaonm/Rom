import React, { useEffect, useState } from 'react';
import { Button, Form, Input, Modal, Popconfirm, Select, Space, Tag, message } from 'antd';
import {
  AppstoreOutlined, ChromeFilled, CloudOutlined, CodeOutlined,
  ConsoleSqlOutlined, DatabaseOutlined, FileExcelOutlined, FilePptOutlined,
  FileWordOutlined, GithubFilled, GlobalOutlined, PlayCircleOutlined,
  MessageOutlined, PlusOutlined, QqOutlined, ReloadOutlined, StarFilled,
  StarOutlined, ToolOutlined, WindowsFilled,
} from '@ant-design/icons';

const API_BASE = 'http://localhost:32684/api/v1';

/** 管理扫描结果和用户明确登记的软件路径；不会在本页直接启动程序。 */
export default function SoftwareLibrary() {
  const [apps, setApps] = useState([]);
  const [loading, setLoading] = useState(false);
  const [modalOpen, setModalOpen] = useState(false);
  const [aliasOpen, setAliasOpen] = useState(false);
  const [selectedApp, setSelectedApp] = useState(null);
  const [focusedApp, setFocusedApp] = useState(null);
  const [search, setSearch] = useState('');
  const [source, setSource] = useState('all');
  const [launchingTasks, setLaunchingTasks] = useState({});
  const [whitelistPending, setWhitelistPending] = useState(null);
  const [whitelistLoading, setWhitelistLoading] = useState(false);
  const [form] = Form.useForm();
  const [aliasForm] = Form.useForm();

  const loadApps = async () => {
    setLoading(true);
    try {
      const response = await fetch(`${API_BASE}/system/applications`);
      const payload = await response.json();
      if (!response.ok) throw new Error(payload.detail || payload.message);
      setApps(payload.data || []);
    } catch (error) {
      message.error(`读取软件库失败：${error.message || '后端未连接'}`);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => { loadApps(); }, []);

  const savePreference = async (app, patch) => {
    try {
      const response = await fetch(`${API_BASE}/system/applications/preferences`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ app_name: app.name, ...patch }),
      });
      const payload = await response.json();
      if (!response.ok) throw new Error(payload.detail || payload.message);
      await loadApps();
    } catch (error) { message.error(error.message || '保存失败'); }
  };

  const addManual = async (values) => {
    try {
      const response = await fetch(`${API_BASE}/system/applications/manual`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(values),
      });
      const payload = await response.json();
      if (!response.ok) throw new Error(payload.detail || payload.message);
      message.success(payload.message); setModalOpen(false); form.resetFields(); await loadApps();
    } catch (error) { message.error(error.message || '添加失败'); }
  };

  const removeManual = async (app) => {
    try {
      const response = await fetch(`${API_BASE}/system/applications/manual/${encodeURIComponent(app.name)}`, { method: 'DELETE' });
      const payload = await response.json();
      if (!response.ok) throw new Error(payload.detail || payload.message);
      message.success(payload.message); await loadApps();
    } catch (error) { message.error(error.message || '移除失败'); }
  };

  const saveAlias = async (values) => {
    if (!selectedApp) return;
    await savePreference(selectedApp, { alias: values.alias });
    setAliasOpen(false); aliasForm.resetFields();
  };

  const verifyApp = async (app) => {
    try {
      const response = await fetch(`${API_BASE}/system/applications/verify`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ app_name: app.name }) });
      const payload = await response.json();
      if (!response.ok) throw new Error(payload.detail || payload.message);
      const verification = payload.data.verification || {};
      message.info(`${payload.data.exists ? '路径存在' : '路径不存在'}${verification.company_name ? ` · ${verification.company_name}` : ''}${verification.product_name ? ` · ${verification.product_name}` : ''}`);
    } catch (error) { message.error(error.message || '验证失败'); }
  };

  const prepareWhitelistChange = async (app, operation) => {
    setWhitelistLoading(true);
    try {
      const response = await fetch(`${API_BASE}/security/application_whitelist/prepare`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ app_name: app.name, operation }),
      });
      const payload = await response.json();
      if (!response.ok || payload.code !== 200) throw new Error(payload.detail || payload.message);
      setWhitelistPending(payload.data);
    } catch (error) {
      message.error(error.message || '无法准备白名单变更');
    } finally {
      setWhitelistLoading(false);
    }
  };

  const confirmWhitelistChange = async () => {
    if (!whitelistPending?.confirmation_token) return;
    setWhitelistLoading(true);
    try {
      const response = await fetch(`${API_BASE}/security/application_whitelist/confirm`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ confirmation_token: whitelistPending.confirmation_token }),
      });
      const payload = await response.json();
      if (!response.ok || payload.code !== 200) throw new Error(payload.detail || payload.message);
      message.success(payload.message); setWhitelistPending(null); await loadApps();
    } catch (error) {
      message.error(error.message || '白名单变更失败');
    } finally {
      setWhitelistLoading(false);
    }
  };

  const pollLaunchTask = (taskId, appName) => {
    let attempts = 0;
    const timer = window.setInterval(async () => {
      attempts += 1;
      try {
        const response = await fetch(`${API_BASE}/runtime/tasks/${taskId}`);
        const payload = await response.json();
        if (!response.ok || payload.code !== 200) throw new Error(payload.detail || payload.message);
        const task = payload.data;
        setLaunchingTasks((previous) => ({ ...previous, [appName]: task.status }));
        if (task.status === 'completed') {
          window.clearInterval(timer);
          setLaunchingTasks((previous) => { const next = { ...previous }; delete next[appName]; return next; });
          message.success(task.message || `已启动 ${appName}`);
        } else if (task.status === 'failed' || attempts >= 30) {
          window.clearInterval(timer);
          setLaunchingTasks((previous) => { const next = { ...previous }; delete next[appName]; return next; });
          message.error(task.error || task.message || `启动 ${appName} 失败或超时`);
        }
      } catch (error) {
        window.clearInterval(timer);
        setLaunchingTasks((previous) => { const next = { ...previous }; delete next[appName]; return next; });
        message.error(`读取启动任务失败：${error.message || '后端未连接'}`);
      }
    }, 800);
  };

  const launchApp = async (app) => {
    setLaunchingTasks((previous) => ({ ...previous, [app.name]: 'queued' }));
    try {
      const response = await fetch(`${API_BASE}/runtime/application_launches`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ app_name: app.name, confirmed: true }),
      });
      const payload = await response.json();
      if (!response.ok || payload.code !== 200) throw new Error(payload.detail || payload.message);
      const task = payload.data?.task;
      if (!task?.task_id) throw new Error('未创建启动任务');
      setLaunchingTasks((previous) => ({ ...previous, [app.name]: task.status }));
      pollLaunchTask(task.task_id, app.name);
    } catch (error) {
      setLaunchingTasks((previous) => { const next = { ...previous }; delete next[app.name]; return next; });
      message.error(`启动失败：${error.message || '请检查软件路径'}`);
    }
  };

  const openManualEditor = (app = null) => {
    setSelectedApp(app);
    form.setFieldsValue(app ? { app_name: app.name, path: app.path } : { app_name: '', path: '' });
    setModalOpen(true);
  };

  const filteredApps = apps.filter((app) => (source === 'all' || app.source === source) && `${app.name} ${app.path} ${(app.aliases || []).join(' ')}`.toLowerCase().includes(search.toLowerCase()));
  /**
   * 浏览器不能可靠读取 Windows EXE 内嵌图标；因此为常见软件提供语义图标，
   * 未识别的程序再按路径和类别回退，保证每张资产卡片都有可辨认的视觉标识。
   */
  const resolveSoftwareIcon = (app) => {
    const value = `${app.name || ''} ${app.aliases?.join(' ') || ''} ${app.path || ''}`.toLowerCase();
    const has = (...keywords) => keywords.some((keyword) => value.includes(keyword));
    if (has('qq.exe', '\\qq\\', '腾讯qq')) return { Icon: QqOutlined, tone: 'is-qq', label: 'QQ' };
    if (has('wechat', 'weixin', '微信')) return { Icon: MessageOutlined, tone: 'is-wechat', label: '微信' };
    if (has('chrome', 'google')) return { Icon: ChromeFilled, tone: 'is-chrome', label: 'Chrome' };
    if (has('edge')) return { Icon: GlobalOutlined, tone: 'is-edge', label: 'Edge' };
    if (has('firefox')) return { Icon: GlobalOutlined, tone: 'is-firefox', label: 'Firefox' };
    if (has('visual studio code', 'vscode', 'code.exe', 'trae', 'hbuilder')) return { Icon: CodeOutlined, tone: 'is-code', label: '代码编辑器' };
    if (has('git', 'github')) return { Icon: GithubFilled, tone: 'is-git', label: 'Git' };
    if (has('cloudmusic', '网易云', 'netease')) return { Icon: CloudOutlined, tone: 'is-music', label: '网易云音乐' };
    if (has('word', 'winword')) return { Icon: FileWordOutlined, tone: 'is-word', label: 'Word' };
    if (has('excel')) return { Icon: FileExcelOutlined, tone: 'is-excel', label: 'Excel' };
    if (has('powerpoint', 'ppt')) return { Icon: FilePptOutlined, tone: 'is-ppt', label: 'PowerPoint' };
    if (has('access', 'mariadb', 'mysql', 'heidisql', 'database', 'sql')) return { Icon: DatabaseOutlined, tone: 'is-database', label: '数据库' };
    if (has('cmd.exe', 'powershell', 'terminal', 'bash')) return { Icon: ConsoleSqlOutlined, tone: 'is-terminal', label: '终端' };
    if (has('wireshark', 'ensP', 'packet tracer', 'vmware', 'virtualbox')) return { Icon: ToolOutlined, tone: 'is-tool', label: '工具软件' };
    if (has('windows', 'system32')) return { Icon: WindowsFilled, tone: 'is-system', label: 'Windows 工具' };
    return { Icon: AppstoreOutlined, tone: 'is-generic', label: '本地软件' };
  };

  return <section className="software-assets-view">
    <header className="software-assets-view__header"><div><span>资源中心 / 可执行资产</span><h2>本地软件库</h2><p>扫描、登记与白名单状态均来自本机实际软件记录。</p></div><Space><Button icon={<ReloadOutlined />} onClick={loadApps}>刷新</Button><Button type="primary" icon={<PlusOutlined />} onClick={() => openManualEditor()}>添加软件</Button></Space></header>
    <div className="software-assets-view__toolbar"><Input.Search allowClear placeholder="搜索名称、路径或别名" onChange={(event) => setSearch(event.target.value)} /><Select value={source} onChange={setSource} options={[{ value: 'all', label: '全部来源' }, { value: 'scan', label: '扫描发现' }, { value: 'manual', label: '手动添加' }]} /><Tag color="blue">扫描 {apps.filter((item) => item.source === 'scan').length}</Tag><Tag color="cyan">手动 {apps.filter((item) => item.source === 'manual').length}</Tag></div>
    <div className="software-assets-grid" aria-busy={loading}>
      {filteredApps.map((app) => {
        const icon = resolveSoftwareIcon(app);
        const SoftwareIcon = icon.Icon;
        return <article className={`software-asset-card ${focusedApp?.path === app.path ? 'is-focused' : ''}`} key={`${app.name}-${app.path}`} onClick={() => setFocusedApp(app)}>
        <div className="software-asset-card__hero"><span className={`software-asset-icon ${icon.tone}`} title={icon.label}>{app.icon_url ? <img src={app.icon_url} alt="" onError={(event) => { event.currentTarget.style.display = 'none'; }} /> : <SoftwareIcon />}</span><Button type="text" aria-label="收藏软件" icon={app.favorite ? <StarFilled /> : <StarOutlined />} onClick={(event) => { event.stopPropagation(); savePreference(app, { favorite: !app.favorite }); }} /></div>
        <h3 title={app.name}>{app.name}</h3><p title={app.path}>{app.path}</p>
        <div className="software-asset-card__tags"><Tag color={app.source === 'manual' ? 'cyan' : 'blue'}>{app.source === 'manual' ? '手动添加' : '扫描发现'}</Tag><Tag color={app.whitelisted ? 'green' : 'default'}>{app.whitelisted ? '已在白名单' : '需授权'}</Tag></div>
        <footer><Button type="primary" size="small" icon={<PlayCircleOutlined />} loading={Boolean(launchingTasks[app.name])} onClick={(event) => { event.stopPropagation(); Modal.confirm({ title: `启动“${app.name}”？`, content: '将仅启动软件库中已登记的本地 EXE 文件，并写入安全审计记录。', okText: '确认启动', cancelText: '取消', onOk: () => launchApp(app) }); }}>启动</Button><Button size="small" onClick={(event) => { event.stopPropagation(); prepareWhitelistChange(app, app.whitelisted ? 'remove' : 'add'); }}>{app.whitelisted ? '移出白名单' : '加入白名单'}</Button><Button size="small" onClick={(event) => { event.stopPropagation(); verifyApp(app); }}>验证</Button><Button size="small" onClick={(event) => { event.stopPropagation(); setSelectedApp(app); setAliasOpen(true); }}>别名</Button>{app.source === 'manual' && <Popconfirm title="仅从软件库移除此路径，不会卸载软件。" onConfirm={() => removeManual(app)}><Button danger size="small" onClick={(event) => event.stopPropagation()}>移除</Button></Popconfirm>}</footer>
      </article>;
      })}
      {!loading && !filteredApps.length && <div className="software-assets-view__empty">没有匹配的软件；可刷新扫描结果，或手动添加已存在的 EXE 路径。</div>}
    </div>
    <Modal title={selectedApp ? '编辑手动软件路径' : '手动添加本地软件'} open={modalOpen} onCancel={() => setModalOpen(false)} onOk={() => form.submit()} okText="保存路径">
      <Form form={form} layout="vertical" onFinish={addManual}>
        <Form.Item name="app_name" label="软件名称" rules={[{ required: true, message: '请输入软件名称' }]}><Input placeholder="例如：eNSP" /></Form.Item>
        <Form.Item name="path" label="EXE 完整路径" rules={[{ required: true, message: '请输入 .exe 完整路径' }]}><Input placeholder="例如：D:\\Apps\\eNSP\\eNSP_Client.exe" /></Form.Item>
      </Form>
    </Modal>
    <Modal title={`为“${selectedApp?.name || ''}”添加别名`} open={aliasOpen} onCancel={() => setAliasOpen(false)} onOk={() => aliasForm.submit()} okText="保存别名">
      <Form form={aliasForm} layout="vertical" onFinish={saveAlias}><Form.Item name="alias" label="别名" rules={[{ required: true, message: '请输入别名' }]}><Input placeholder="例如：华为模拟器" /></Form.Item></Form>
    </Modal>
    <Modal
      title={whitelistPending?.operation === 'remove' ? '确认移出软件白名单' : '确认加入软件白名单'}
      open={Boolean(whitelistPending)}
      onCancel={() => setWhitelistPending(null)}
      onOk={confirmWhitelistChange}
      confirmLoading={whitelistLoading}
      okText="确认"
      okButtonProps={whitelistPending?.operation === 'remove' ? { danger: true } : {}}
    >
      {whitelistPending && <>
        <p>{whitelistPending.operation === 'remove' ? '移出后，后续启动将再次要求本次允许或重新加入白名单。不会卸载或删除软件。' : '加入后，该软件可被受控工作流启动；程序本身、文件内容和网络权限不会因此获得额外授权。'}</p>
        <p><b>软件：</b>{whitelistPending.name}</p>
        <p style={{ wordBreak: 'break-all' }}><b>路径：</b>{whitelistPending.path}</p>
        {whitelistPending.sha256 && <p style={{ wordBreak: 'break-all' }}><b>SHA-256：</b>{whitelistPending.sha256}</p>}
        {whitelistPending.verification?.company_name && <p><b>发布者：</b>{whitelistPending.verification.company_name}</p>}
      </>}
    </Modal>
  </section>;
}
