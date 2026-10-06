import React, { lazy, Suspense, useEffect, useMemo, useState } from 'react';
import { Badge, Button, Drawer, Layout, Space, Tag, Typography } from 'antd';
import {
  AppstoreOutlined,
  MenuFoldOutlined,
  MenuUnfoldOutlined,
  RobotOutlined,
  SafetyCertificateOutlined,
  SettingOutlined,
} from '@ant-design/icons';
import './App.css';
import './components/SettingsPanel.css';
import './components/SecurityMonitor.css';
import TaskAnchorPanel from './components/TaskAnchorPanel';
import ConversationAnchorPanel from './components/ConversationAnchorPanel';
import './components/WorkspaceStudio.css';

// 首屏仅加载工作台。资源管理、抓包和设置等重量级页面在用户实际打开时
// 再下载，避免开发服务器首次请求数千个模块而出现长时间白屏。
const ChatInterface = lazy(() => import('./components/ChatInterface'));
const ResourceCenter = lazy(() => import('./components/ResourceCenter'));
const SecurityMonitor = lazy(() => import('./components/SecurityMonitor'));
const PacketAnalysis = lazy(() => import('./components/PacketAnalysis'));
const SettingsPanel = lazy(() => import('./components/SettingsPanel'));
const SystemDashboard = lazy(() => import('./components/SystemDashboard'));

const { Content } = Layout;
const { Text } = Typography;

const PageLoading = () => <div className="clock-content-surface" role="status">正在加载工作区…</div>;

const WORKSPACE_META = {
  workspace: { title: '智能工作台', description: '对话、任务与自动化执行' },
  resources: { title: '资源中心', description: '文件、软件与本机存储' },
  observability: { title: '安全与监控', description: '安全事件、网络分析与系统状态' },
  settings: { title: '系统设置', description: '本地运行与偏好配置' },
};

function App() {
  const [selectedMenu, setSelectedMenu] = useState('workspace');
  const [monitorTab, setMonitorTab] = useState('security');
  const [systemStatus, setSystemStatus] = useState({});
  const [isConnected, setIsConnected] = useState(false);
  const [navCollapsed, setNavCollapsed] = useState(false);
  const [taskDetailsOpen, setTaskDetailsOpen] = useState(false);
  const [taskToolsOpen, setTaskToolsOpen] = useState(false);
  const [contextPreferences, setContextPreferences] = useState({ useMemory: true, allowCloud: false });
  const openAnchor = () => { setTaskToolsOpen(false); setTaskDetailsOpen(true); };

  const checkConnection = async () => {
    try {
      const response = await fetch('http://localhost:32684/health');
      if (!response.ok) throw new Error('health check failed');
      const data = await response.json();
      setSystemStatus(data.data || {});
      setIsConnected(true);
    } catch (error) {
      setIsConnected(false);
    }
  };

  useEffect(() => {
    checkConnection();
    const interval = window.setInterval(checkConnection, 30000);
    return () => window.clearInterval(interval);
  }, []);

  const menuItems = useMemo(() => [
    { key: 'workspace', icon: <RobotOutlined />, label: '智能工作台' },
    { key: 'resources', icon: <AppstoreOutlined />, label: '资源中心' },
    { key: 'observability', icon: <SafetyCertificateOutlined />, label: '安全与监控' },
    { key: 'settings', icon: <SettingOutlined />, label: '系统设置' },
  ], []);

  const renderContent = () => {
    if (selectedMenu === 'workspace') return <ChatInterface isConnected={isConnected} contextPreferences={contextPreferences} onContextPreferencesChange={setContextPreferences} onOpenAnchor={openAnchor} />;
    if (selectedMenu === 'resources') return <ResourceCenter />;
    if (selectedMenu === 'settings') return <SettingsPanel />;

    return (
      <div className="monitor-workspace">
        {monitorTab === 'security'
          ? <SecurityMonitor onOpenPacketAnalysis={() => setMonitorTab('packet')} onOpenSystem={() => setMonitorTab('system')} />
          : monitorTab === 'packet'
            ? <PacketAnalysis onOpenSecurity={() => setMonitorTab('security')} onOpenSystem={() => setMonitorTab('system')} />
            : <SystemDashboard
              systemStatus={systemStatus}
              onOpenSecurity={() => setMonitorTab('security')}
              onOpenPacketAnalysis={() => setMonitorTab('packet')}
            />}
      </div>
    );
  };

  const meta = WORKSPACE_META[selectedMenu];

  return (
    <Layout className="clock-app-shell app-shell-v2">
      <aside className={`app-shell-navigation ${navCollapsed ? 'is-collapsed' : ''}`} aria-label="主导航">
        <div className="app-shell-navigation__brand">
          <span className="app-shell-navigation__logo"><RobotOutlined /></span>
          <span><strong>超控助手</strong><small>LOCAL CONTROL PLATFORM</small></span>
        </div>
        <nav className="app-shell-navigation__menu">
          {menuItems.map((item) => {
            const isActive = item.key === selectedMenu;
            return <button key={item.key} type="button" className={isActive ? 'is-active' : ''} onClick={() => setSelectedMenu(item.key)} aria-current={isActive ? 'page' : undefined}><span>{item.icon}</span>{item.label}</button>;
          })}
        </nav>
        <div className={`app-shell-navigation__status ${isConnected ? 'is-online' : 'is-offline'}`}><i /><span><small>本地服务</small><b>{isConnected ? '运行正常' : '等待连接'}</b></span></div>
        <button type="button" className="app-shell-navigation__collapse" onClick={() => setNavCollapsed((collapsed) => !collapsed)} aria-label={navCollapsed ? '展开导航栏' : '收缩导航栏'}>
          {navCollapsed ? <MenuUnfoldOutlined /> : <MenuFoldOutlined />}<span>{navCollapsed ? '展开导航' : '收缩导航'}</span>
        </button>
      </aside>

      <Layout className={`clock-app-main app-shell-main ${navCollapsed ? 'is-nav-collapsed' : ''}`}>
        {selectedMenu !== 'settings' && <header className="clock-app-header">
          <div className="clock-app-header__location">
            <span>工作区</span>
            <i />
            <strong>{meta.title}</strong>
          </div>
          <Space size={10}>
            <Text className="clock-app-header__description">{meta.description}</Text>
            {selectedMenu === 'workspace' && <Button className="studio-task-details-entry" size="small" onClick={openAnchor}>对话锚点</Button>}
            <Tag className={`connection-tag ${isConnected ? 'is-online' : 'is-offline'}`}>
              <Badge status={isConnected ? 'success' : 'error'} />
              {isConnected ? '服务已连接' : '服务未连接'}
            </Tag>
            <Button className="refresh-button" size="small" onClick={checkConnection}>刷新</Button>
          </Space>
        </header>}

        <Content className={`clock-app-content ${selectedMenu === 'settings' ? 'settings-route-content' : ''}`}>
          <div className={selectedMenu === 'workspace' ? 'workspace-anchor-layout' : ''}>
            <Suspense fallback={<PageLoading />}><main className="clock-content-surface">{renderContent()}</main></Suspense>
          </div>
        </Content>
        <Drawer title={taskToolsOpen ? '任务工具' : '对话锚点'} open={taskDetailsOpen} onClose={() => setTaskDetailsOpen(false)} width={520} rootClassName="task-details-drawer" styles={{ body: { padding: 0, overflow: 'hidden' } }}>
          {taskToolsOpen ? <div className="anchor-advanced-tools"><Button onClick={() => setTaskToolsOpen(false)}>← 返回对话锚点</Button><TaskAnchorPanel isConnected={isConnected} embedded /></div> : <ConversationAnchorPanel isConnected={isConnected} preferences={contextPreferences} onPreferencesChange={setContextPreferences} onOpenTools={() => setTaskToolsOpen(true)} />}
        </Drawer>
      </Layout>
    </Layout>
  );
}

export default App;
