import React, { useCallback, useEffect, useState } from 'react';
import { Button, Empty, Spin, message } from 'antd';
import { CloudServerOutlined, DesktopOutlined, HddOutlined, ReloadOutlined, SafetyCertificateOutlined, ThunderboltOutlined } from '@ant-design/icons';

const STATUS_URL = 'http://localhost:32684/api/v2/system/status';
const clamp = (value) => Math.min(100, Math.max(0, Number(value) || 0));
// 兼容后端不同版本的资源字段，并在缺少百分比时按已用/总量计算。
const normalizeUsage = (resource = {}) => {
  const total = Number(resource.total) || 0;
  const used = Number(resource.used) || 0;
  const reportedFree = Number(resource.available ?? resource.free);
  const free = Number.isFinite(reportedFree) ? reportedFree : Math.max(0, total - used);
  const calculatedPercent = total > 0 ? (used / total) * 100 : 0;
  const reportedPercent = Number(resource.percentage ?? resource.percent ?? resource.usage_percent);
  const percent = Number.isFinite(reportedPercent) && !(reportedPercent === 0 && calculatedPercent > 0)
    ? reportedPercent
    : calculatedPercent;
  return { total, used, free, percent: clamp(percent) };
};
const gigabytes = (value) => ((Number(value) || 0) / (1024 ** 3)).toFixed(1) + ' GB';
const serviceName = (key) => ({ api_server: '本地 API 服务', ai_engine: '智能引擎', automation_service: '自动化服务', security_service: '安全沙箱' }[key] || key.replace(/_/g, ' '));
const serviceLabel = (value) => ({ running: '运行中', stopped: '未运行', degraded: '需关注' }[value] || '未知');

function MeterRow({ icon, label, detail, value, tone }) {
  const percent = clamp(value);
  return <article className={'system-observatory__meter is-' + tone}>
    <div className="system-observatory__meter-label">{icon}<div><span>{label}</span><small>{detail}</small></div></div>
    <div className="system-observatory__track"><i style={{ width: percent + '%' }} /><b style={{ left: Math.min(98, Math.max(2, percent)) + '%' }} /></div>
    <strong>{percent.toFixed(1)}<em>%</em></strong>
  </article>;
}

export default function SystemDashboard({ systemStatus, onOpenSecurity, onOpenPacketAnalysis }) {
  const [snapshot, setSnapshot] = useState(systemStatus || {});
  const [loading, setLoading] = useState(false);
  const [lastUpdated, setLastUpdated] = useState(null);
  const [selectedService, setSelectedService] = useState(null);
  const [checkingService, setCheckingService] = useState(false);
  const loadSnapshot = useCallback(async () => {
    setLoading(true);
    try {
      const response = await fetch(STATUS_URL);
      if (!response.ok) throw new Error('status unavailable');
      const payload = await response.json();
      setSnapshot(payload.data || {});
      setLastUpdated(new Date());
      return true;
    } catch (error) {
      console.error('Unable to load system status', error);
      message.warning('系统状态暂时无法刷新，正在保留上次可用数据。');
      return false;
    } finally { setLoading(false); }
  }, []);
  useEffect(() => { loadSnapshot(); const timer = window.setInterval(loadSnapshot, 30000); return () => window.clearInterval(timer); }, [loadSnapshot]);
  useEffect(() => { if (systemStatus?.system_info) setSnapshot(systemStatus); }, [systemStatus]);

  const stats = snapshot?.system_info || {};
  const memory = normalizeUsage(stats.memory_usage);
  const disk = normalizeUsage(stats.disk_usage);
  const services = snapshot?.service_status || {};
  const security = snapshot?.security_status || {};
  const entries = Object.entries(services);
  const runningCount = entries.filter(([, status]) => status === 'running').length;
  const enabledSecurity = Object.values(security).filter(Boolean).length;
  const cpuUsage = clamp(stats.cpu_usage);
  const cpuCount = stats.cpu_count ?? stats.cpu_cores;
  const osName = stats.os_name || stats.os || stats.platform || 'Windows';
  const isAdmin = stats.is_admin ?? snapshot?.admin_rights;
  const memoryUsage = memory.percent;
  const diskUsage = disk.percent;
  const updatedLabel = lastUpdated ? lastUpdated.toLocaleTimeString('zh-CN', { hour12: false }) : '等待首次读取';
  const inventory = [
    ['操作系统', osName], ['系统架构', stats.architecture || stats.machine || '—'],
    ['CPU 核心', cpuCount ? cpuCount + ' 核' : '—'], ['总内存', memory.total ? gigabytes(memory.total) : '—'],
    ['磁盘总量', disk.total ? gigabytes(disk.total) : '—'], ['管理员权限', isAdmin === undefined ? '—' : isAdmin ? '管理员权限' : '普通权限'],
  ];
  const checkService = async (key) => { setSelectedService(key); setCheckingService(true); try { if (await loadSnapshot()) message.success(serviceName(key) + ' 已完成状态复检。'); } finally { setCheckingService(false); } };

  return <section className="system-observatory">
    <nav className="system-observatory__tabs" aria-label="安全监控导航"><button type="button" onClick={onOpenSecurity}>安全雷达</button><button type="button" disabled title="V2 尚未发布网络采集能力">网络态势（待开放）</button><button type="button" className="is-active">系统监控</button></nav>
    <section className="system-observatory__statusbar"><div><ThunderboltOutlined /><b>设备运行态势</b><span>每30秒自动刷新</span><small>更新于 {updatedLabel}</small></div><Button icon={<ReloadOutlined spin={loading} />} onClick={loadSnapshot}>刷新状态</Button></section>
    <section className="system-observatory__summary-grid">
      <article className="system-observatory__summary-card"><span className="system-observatory__summary-icon is-gold"><DesktopOutlined /></span><div><small>本机设备</small><strong>{osName}</strong><em>{stats.architecture || stats.machine || '—'}</em></div></article>
      <article className="system-observatory__summary-card"><span className="system-observatory__summary-icon is-cyan"><CloudServerOutlined /></span><div><small>服务心跳</small><strong>{runningCount}/{entries.length || 4}</strong><em>项服务正在运行</em></div></article>
      <article className="system-observatory__summary-card"><span className="system-observatory__summary-icon is-green"><SafetyCertificateOutlined /></span><div><small>安全状态</small><strong>{enabledSecurity}</strong><em>平台配置项（非安全验收）</em></div></article>
    </section>
    <section className="system-observatory__meters">
      <MeterRow icon={<ThunderboltOutlined />} label="处理器" detail={cpuCount ? cpuCount + ' 核处理器' : '实时 CPU 使用率'} value={cpuUsage} tone="gold" />
      <MeterRow icon={<CloudServerOutlined />} label="内存" detail={memory.total ? '已用 ' + gigabytes(memory.used) + ' / ' + gigabytes(memory.total) + ' · 剩余 ' + gigabytes(memory.free) : '实时内存使用率'} value={memoryUsage} tone="cyan" />
      <MeterRow icon={<HddOutlined />} label="存储" detail={disk.total ? '已用 ' + gigabytes(disk.used) + ' / ' + gigabytes(disk.total) + ' · 剩余 ' + gigabytes(disk.free) : '本地磁盘使用率'} value={diskUsage} tone="coral" />
    </section>
    {diskUsage >= 80 && <div className="system-observatory__warning"><SafetyCertificateOutlined /><b>磁盘空间紧张</b><span>建议清理临时文件或转移大文件。</span><em>1 项待关注</em></div>}
    <section className="system-observatory__bottom-grid">
      <article className="system-observatory__panel"><div className="system-observatory__panel-title"><span>服务心跳</span><i /> <small>只读状态</small></div><div className="system-observatory__service-grid">{entries.length ? entries.map(([key, status]) => <button type="button" key={key} className="system-observatory__service" onClick={() => checkService(key)}><i className={status === 'running' ? 'is-running' : 'is-stopped'} /><div><strong>{serviceName(key)}</strong><small>本地组件响应{status === 'running' ? '正常' : '待检查'}</small></div><em>{checkingService && selectedService === key ? <Spin size="small" /> : serviceLabel(status)}</em></button>) : <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无服务状态" />}</div></article>
      <article className="system-observatory__panel system-observatory__inventory"><div className="system-observatory__panel-title"><span>设备档案</span><small>系统基础信息</small></div><div className="system-observatory__inventory-list">{inventory.map(([label, value]) => <div key={label}><span>{label}</span><strong>{value}</strong></div>)}</div></article>
    </section>
  </section>;
}
