import React, { useEffect, useRef, useState } from 'react';
import AutomationDashboard from './AutomationDashboard';
import { Alert, Button, Card, Col, Descriptions, Empty, Form, Input, InputNumber, Modal, Progress, Row, Select, Space, Statistic, Table, Tag, Typography, message } from 'antd';
import { AuditOutlined, CheckCircleOutlined, CloseCircleOutlined, DownloadOutlined, ReloadOutlined, SafetyOutlined, WarningOutlined } from '@ant-design/icons';

const { Title, Text } = Typography;
const STATUS_SNAPSHOT_URL = 'http://localhost:32684/api/v2/security/status_snapshot';
const STATUS_CHECKS_URL = 'http://localhost:32684/api/v2/security/status_checks';
// 监控页只读取系统状态；审计详情不包含聊天正文、密码或密钥。
const ranges = [{ value: 1, label: '一天' }, { value: 3, label: '三天' }, { value: 7, label: '七天' }, { value: 30, label: '一个月' }, { value: 180, label: '半年' }, { value: 365, label: '一年' }];

const StatusTag = ({ available, enabled }) => {
  if (!available) return <Tag icon={<WarningOutlined />} color="default">无法读取</Tag>;
  return enabled ? <Tag icon={<CheckCircleOutlined />} color="success">已启用</Tag> : <Tag icon={<CloseCircleOutlined />} color="error">未启用</Tag>;
};

const formatTime = (value) => {
  if (!value) return '—';
  // 兼容后端可能返回的 .NET 格式，例如 /Date(1786888777897)/。
  const dotNetTimestamp = typeof value === 'string' ? value.match(/\/Date\((\d+)(?:[+-]\d+)?\)\//) : null;
  const rawValue = dotNetTimestamp ? Number(dotNetTimestamp[1]) : value;
  const date = new Date(typeof rawValue === 'number' ? (rawValue > 1e12 ? rawValue : rawValue * 1000) : rawValue);
  return Number.isNaN(date.getTime()) ? String(value) : date.toLocaleString('zh-CN', { hour12: false });
};

const formatBytes = (value = 0) => {
  const units = ['B', 'KB', 'MB', 'GB', 'TB'];
  let index = 0; let amount = Number(value) || 0;
  while (amount >= 1024 && index < units.length - 1) { amount /= 1024; index += 1; }
  return `${amount.toFixed(index ? 1 : 0)} ${units[index]}`;
};

// The server only supplies an allow-listed set of non-sensitive metadata.
// Render it as a readable table instead of exposing raw JSON to the user.
const auditDetailLabels = {
  schema_version: '记录版本', timestamp: '记录时间', request_method: '请求方法',
  request_path: '接口路径', status_code: '响应状态', duration_ms: '处理耗时',
  client_type: '调用来源', error_type: '错误类型', command_name: '命令名称',
  exit_code: '退出码', application_name: '应用程序', process_id: '进程 ID',
  launch_status: '启动状态', operation_status: '操作状态', interface_id: '网卡编号',
  capture_duration_seconds: '抓包时长', filter_enabled: '已启用过滤条件',
  audit_retention_days: '审计保留天数', capture_retention_hours: '抓包保留小时数',
  deleted_audit_records: '已清理审计记录', deleted_capture_files: '已清理抓包文件',
};

const formatAuditDetail = (key, value) => {
  if (key === 'timestamp') return formatTime(value);
  if (key === 'duration_ms') return `${value} ms`;
  if (key === 'capture_duration_seconds') return `${value} 秒`;
  if (key === 'audit_retention_days') return `${value} 天`;
  if (key === 'capture_retention_hours') return `${value} 小时`;
  if (typeof value === 'boolean') return value ? '是' : '否';
  if (value && typeof value === 'object') return JSON.stringify(value);
  return String(value);
};

const SecurityMonitor = ({ onOpenPacketAnalysis, onOpenSystem }) => {
  const radarCanvasRef = useRef(null);
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(false);
  const [statusTask, setStatusTask] = useState(null);
  const [collectionAvailable, setCollectionAvailable] = useState(false);
  const [networkAvailable, setNetworkAvailable] = useState(false);
  const [days, setDays] = useState(1);
  const [selectedAudit, setSelectedAudit] = useState(null);
  const [selectedNetworkAlert, setSelectedNetworkAlert] = useState(null);
  const [selectedConnection, setSelectedConnection] = useState(null);
  const [selectedSecurityEvent, setSelectedSecurityEvent] = useState(null);
  const [showHandledEvents, setShowHandledEvents] = useState(false);
  const [network, setNetwork] = useState(null);
  const [networkLoading, setNetworkLoading] = useState(false);
  const [networkInterface, setNetworkInterface] = useState('all');
  const [captureOpen, setCaptureOpen] = useState(false);
  const [captureInterfaces, setCaptureInterfaces] = useState([]);
  const [captureLoading, setCaptureLoading] = useState(false);
  const [captureProviders, setCaptureProviders] = useState(null);
  const [captureStatus, setCaptureStatus] = useState(null);
  const [captureReport, setCaptureReport] = useState(null);
  const [captureHistory, setCaptureHistory] = useState([]);
  const [captureForm] = Form.useForm();

  const loadStatus = async (force = false) => {
    setLoading(true);
    try {
      const response = await fetch(`${STATUS_SNAPSHOT_URL}?days=${days}`);
      const payload = await response.json();
      if (!response.ok || payload.code !== 200) throw new Error(payload.detail || payload.message);
      setCollectionAvailable(payload.data?.collection_available === true);
      setNetworkAvailable(payload.data?.network_collection_available === true);
      setData({ ...(payload.data?.snapshot || {}), ...(payload.data?.records || {}),
        _snapshot_available: Boolean(payload.data?.snapshot) });
      if (payload.data?.task) {
        setStatusTask(payload.data.task);
        return;
      }
    } catch (error) {
      message.error(`读取安全状态失败：${error.message || '请检查后端服务'}`);
    } finally {
      setLoading(false);
    }
  };

  // 只刷新已保存的快照与记录；不发起系统检测或网络采集。
  // eslint-disable-next-line react-hooks/exhaustive-deps
  useEffect(() => {
    loadStatus();
    const timer = window.setInterval(loadStatus, 5 * 60 * 1000);
    return () => window.clearInterval(timer);
  }, [days]);

  // Poll only a task that is actually running. Completed security data is then
  // read from the lightweight snapshot endpoint instead of rerunning checks.
  useEffect(() => {
    if (!statusTask?.task_id || !['queued', 'running'].includes(statusTask.status)) return undefined;
    const timer = window.setInterval(async () => {
      try {
        const response = await fetch(`${STATUS_CHECKS_URL}/${statusTask.task_id}`);
        if (response.status === 404) {
          // Task state is in memory and may expire while the page is open.
          // Stop polling the stale ID and return to the saved snapshot.
          setStatusTask(null);
          const snapshotResponse = await fetch(`${STATUS_SNAPSHOT_URL}?days=${days}`);
          const snapshotPayload = await snapshotResponse.json();
          if (snapshotResponse.ok && snapshotPayload.data?.snapshot) setData(snapshotPayload.data.snapshot);
          return;
        }
        const payload = await response.json();
        if (!response.ok || payload.code !== 200) throw new Error(payload.detail || payload.message);
        setStatusTask(payload.data);
        if (payload.data.status === 'completed') {
          const snapshotResponse = await fetch(`${STATUS_SNAPSHOT_URL}?days=${days}`);
          const snapshotPayload = await snapshotResponse.json();
          if (snapshotResponse.ok && snapshotPayload.data?.snapshot) setData(snapshotPayload.data.snapshot);
          message.success('安全检查已完成');
        } else if (payload.data.status === 'failed') {
          message.error(`安全检查失败：${payload.data.error || '未知错误'}`);
        }
      } catch (error) { message.error(`安全检查任务读取失败：${error.message || '后端未连接'}`); }
    }, 1200);
    return () => window.clearInterval(timer);
  }, [statusTask?.task_id, statusTask?.status, days]);

  const deleteCurrentRange = () => {
    // 清理审计记录是不可恢复操作，因此始终使用二次确认对话框。
    const label = ranges.find((item) => item.value === days)?.label;
    Modal.confirm({ title: '确认删除审计记录', content: `确定删除最近${label}的审计记录吗？此操作不可恢复。`, okText: '确认删除', okType: 'danger', cancelText: '取消', onOk: async () => {
      try {
        const response = await fetch(`http://localhost:32684/api/v2/security/audit_logs?days=${days}`, { method: 'DELETE' });
        const payload = await response.json();
        if (!response.ok || payload.code !== 200) throw new Error(payload.detail || payload.message);
        message.success(`已删除 ${payload.data.deleted} 条记录`);
        await loadStatus();
      } catch (error) { message.error(`删除失败：${error.message || '未知错误'}`); }
    } });
  };

  const updateSecurityEventStatus = async (event, status) => {
    try {
      const response = await fetch(`http://localhost:32684/api/v2/security/events/${event.id}`, { method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ status }) });
      const payload = await response.json();
      if (!response.ok || payload.code !== 200) throw new Error(payload.detail || payload.message);
      message.success('事件状态已更新');
      setSelectedSecurityEvent(payload.data);
      // Do not rerun the full Windows inspection after a status-only action.
      setData((previous) => previous ? {
        ...previous,
        security_events: (previous.security_events || []).map((item) => (
          item.id === payload.data.id ? payload.data : item
        )),
      } : previous);
    } catch (error) { message.error(`更新事件失败：${error.message || '未知错误'}`); }
  };

  const clearHandledSecurityEvents = () => {
    Modal.confirm({
      title: '清理已处理安全事件',
      content: '将永久删除“已解决”或“已忽略”的事件摘要，不会删除待处理事件。此操作不可恢复。',
      okText: '确认清理', okType: 'danger', cancelText: '取消',
      onOk: async () => {
        try {
          const response = await fetch('http://localhost:32684/api/v2/security/events/processed', { method: 'DELETE' });
          const payload = await response.json();
          if (!response.ok || payload.code !== 200) throw new Error(payload.detail || payload.message);
          setData((previous) => previous ? {
            ...previous,
            security_events: (previous.security_events || []).filter((item) => !['resolved', 'ignored'].includes(item.status)),
          } : previous);
          setSelectedSecurityEvent(null);
          message.success(`已清理 ${payload.data.deleted} 条已处理事件`);
        } catch (error) { message.error(`清理失败：${error.message || '未知错误'}`); }
      },
    });
  };

  const exportCurrentRange = async () => {
    // CSV 经受控本地会话请求取得，再由浏览器保存；令牌不会出现在 URL 中。
    try {
      const response = await fetch(`http://localhost:32684/api/v2/security/audit_logs/export?days=${days}`);
      if (!response.ok) throw new Error('审计记录导出失败');
      const link = document.createElement('a');
      link.href = URL.createObjectURL(await response.blob());
      link.download = `astracore-audit-${days}days.csv`;
      link.click();
      URL.revokeObjectURL(link.href);
    } catch (error) {
      message.error(error.message || '审计记录导出失败');
    }
  };

  const auditColumns = [
    { title: '类型', dataIndex: 'type', key: 'type', render: (value) => <Tag>{value}</Tag> },
    { title: '结果', dataIndex: 'success', key: 'success', render: (value) => value ? <Tag color="success">成功</Tag> : <Tag color="error">失败</Tag> },
    { title: '说明', dataIndex: 'message', key: 'message' },
    { title: '时间', dataIndex: 'timestamp', key: 'timestamp', render: formatTime },
  ];
  const connectionColumns = [
    { title: '进程', dataIndex: 'process', key: 'process' },
    { title: 'PID', dataIndex: 'pid', key: 'pid', width: 76, render: (value) => value || '—' },
    { title: '协议', dataIndex: 'protocol', key: 'protocol', width: 68 },
    { title: '本地地址', key: 'local', render: (_, row) => `${row.local_ip || '—'}:${row.local_port}` },
    { title: '远程地址', key: 'remote', render: (_, row) => `${row.remote_ip}:${row.remote_port}` },
    { title: '范围', dataIndex: 'remote_scope', width: 112, render: (value) => <Tag color={value === '公网' ? 'blue' : 'default'}>{value}</Tag> },
    { title: '状态', dataIndex: 'status', key: 'status', width: 112, render: (value) => <Tag color="blue">{value}</Tag> },
  ];
  // Alert snapshots are displayed inside another modal, so give every row an
  // explicit action rather than relying on the main-table row click handler.
  // TIME_WAIT connections may no longer have an owning PID on Windows, but
  // their endpoint evidence remains useful and should still be viewable.
  const snapshotConnectionColumns = [
    ...connectionColumns,
    { title: '操作', key: 'action', width: 112, render: (_, row) => <Button type="link" size="small" onClick={() => setSelectedConnection(row)}>连接详情</Button> },
  ];
  const alertColumns = [
    { title: '级别', dataIndex: 'level', width: 80, render: (value) => <Tag color={value === 'warning' ? 'orange' : 'blue'}>{value === 'warning' ? '警告' : '提示'}</Tag> },
    { title: '规则', dataIndex: 'rule', width: 140 },
    { title: '说明', dataIndex: 'message' },
    { title: '操作', key: 'action', width: 110, render: (_, row) => <Button type="link" size="small" onClick={(event) => { event.stopPropagation(); setSelectedNetworkAlert(row); }}>查看详情</Button> },
  ];
  const trendMax = Math.max(1, ...(network?.trend || []).flatMap((point) => [point.upload_rate, point.download_rate]));
  const visibleSecurityEvents = (data?.security_events || []).filter((item) => (
    (showHandledEvents || !['resolved', 'ignored'].includes(item.status))
    && ['high', 'medium'].includes(item.severity)
  ));

  const summarizeDefenderEvent = (item) => {
    const eventId = Number(item.Id);
    if (eventId === 2000) return 'Defender 安全情报版本已更新。';
    if (eventId === 5007) return '检测到 Defender 配置变更；如非预期，请在 Windows 安全中心复核。';
    if (eventId === 1150) return 'Defender 客户端正在正常运行。';
    if (eventId === 1151) return 'Defender 已生成健康状态报告。';
    return String(item.Message || 'Defender 记录了一条系统事件。').replace(/\s+/g, ' ').slice(0, 110);
  };

  const score = data?._snapshot_available ? data?.score ?? '—' : '—';
  const protectionLabel = (entry, key) => !data?._snapshot_available || !entry?.available ? '尚未检测' : entry[key] ? '已启用' : '未启用';
  const pendingCount = visibleSecurityEvents.filter((item) => item.status === 'open').length;
  const handledCount = (data?.security_events || []).filter((item) => ['resolved', 'ignored'].includes(item.status)).length;
  const radarMetrics = [
    { label: '网络', value: Math.max(20, 100 - Math.min(75, (network?.alerts?.length || 0) * 25)) },
    { label: '防护', value: data?.defender?.realtime_enabled ? 92 : 28 },
    { label: '防火墙', value: data?.firewall?.enabled ? 90 : 30 },
    { label: 'Defender', value: data?.defender?.antivirus_enabled ? 95 : 25 },
    { label: '启动安全', value: data?.secure_boot?.enabled ? 88 : 45 },
  ];
  const radarSignature = `${Boolean(data?._snapshot_available)}:` + radarMetrics.map((metric) => metric.value).join(':');
  // 使用参考界面同款 Canvas 雷达：避免 SVG 被全局样式覆盖，也让网格、扫描线在不同屏幕尺寸下保持比例。
  useEffect(() => {
    const canvas = radarCanvasRef.current;
    if (!canvas) return undefined;
    const context = canvas.getContext('2d');
    let frameId = null;
    let angle = 0;
    const draw = () => {
      const bounds = canvas.getBoundingClientRect();
      const width = Math.max(1, bounds.width);
      const height = Math.max(1, bounds.height);
      const dpr = window.devicePixelRatio || 1;
      if (canvas.width !== Math.round(width * dpr) || canvas.height !== Math.round(height * dpr)) {
        canvas.width = Math.round(width * dpr);
        canvas.height = Math.round(height * dpr);
      }
      context.setTransform(dpr, 0, 0, dpr, 0, 0);
      context.clearRect(0, 0, width, height);
      const centerX = width / 2;
      const centerY = height / 2;
      const radius = Math.min(width, height) * 0.31;
      const step = (Math.PI * 2) / radarMetrics.length;
      const point = (index, scale) => {
        const current = -Math.PI / 2 + index * step + angle;
        return [centerX + Math.cos(current) * radius * scale, centerY + Math.sin(current) * radius * scale];
      };
      for (let ring = 1; ring <= 5; ring += 1) {
        context.beginPath();
        for (let index = 0; index <= radarMetrics.length; index += 1) {
          const [x, y] = point(index % radarMetrics.length, ring / 5);
          if (index === 0) context.moveTo(x, y); else context.lineTo(x, y);
        }
        context.closePath();
        context.strokeStyle = `rgba(31, 45, 62, ${0.025 + ring * 0.008})`;
        context.lineWidth = 1;
        context.stroke();
      }
      radarMetrics.forEach((metric, index) => {
        const [x, y] = point(index, 1);
        context.beginPath(); context.moveTo(centerX, centerY); context.lineTo(x, y);
        context.strokeStyle = 'rgba(31, 45, 62, .055)'; context.lineWidth = 1; context.stroke();
        const [labelX, labelY] = point(index, 1.19);
        context.fillStyle = 'rgba(55, 71, 88, .58)'; context.font = '12px Inter, Microsoft YaHei, sans-serif';
        context.textAlign = 'center'; context.textBaseline = 'middle'; context.fillText(metric.label, labelX, labelY);
      });
      if (!data?._snapshot_available) { frameId = window.requestAnimationFrame(draw); return; }
      context.beginPath();
      radarMetrics.forEach((metric, index) => {
        const [x, y] = point(index, metric.value / 100);
        if (index === 0) context.moveTo(x, y); else context.lineTo(x, y);
      });
      context.closePath(); context.fillStyle = 'rgba(212, 168, 83, .045)'; context.fill(); context.strokeStyle = '#d4a853'; context.lineWidth = 2.5; context.stroke();
      radarMetrics.forEach((metric, index) => {
        const [x, y] = point(index, metric.value / 100);
        context.beginPath(); context.arc(x, y, 5, 0, Math.PI * 2); context.fillStyle = '#d4a853'; context.shadowColor = 'rgba(212,168,83,.2)'; context.shadowBlur = 11; context.fill(); context.shadowBlur = 0;
      });
      const sweep = Date.now() * 0.0006 + angle;
      const endX = centerX + Math.cos(sweep) * radius * .95;
      const endY = centerY + Math.sin(sweep) * radius * .95;
      const gradient = context.createLinearGradient(centerX, centerY, endX, endY);
      gradient.addColorStop(0, 'rgba(212,168,83,0)'); gradient.addColorStop(1, 'rgba(212,168,83,.24)');
      context.beginPath(); context.moveTo(centerX, centerY); context.lineTo(endX, endY); context.strokeStyle = gradient; context.lineWidth = 1.6; context.stroke();
      angle += 0.0014;
      frameId = window.requestAnimationFrame(draw);
    };
    frameId = window.requestAnimationFrame(draw);
    return () => { if (frameId) window.cancelAnimationFrame(frameId); };
  // radarSignature refreshes the plotted values when real system status changes.
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [radarSignature]);
  const timelineItems = [
    ...visibleSecurityEvents.slice(0, 3).map((item) => ({ key: `security-${item.id}`, type: item.severity === 'high' ? 'risk' : 'warning', title: item.title, detail: item.description, time: item.last_seen, source: '系统安全', action: () => setSelectedSecurityEvent(item) })),
    ...(data?.defender_events || []).slice(0, 2).map((item, index) => ({ key: `defender-${item.Id}-${index}`, type: item.LevelDisplayName === 'Error' ? 'risk' : item.LevelDisplayName === 'Warning' ? 'warning' : 'good', title: summarizeDefenderEvent(item), detail: item.LevelDisplayName || '信息', time: item.TimeCreated, source: 'Defender' })),
    ...(network?.alerts || []).slice(0, 1).map((item, index) => ({ key: `network-${index}`, type: 'risk', title: item.message || '检测到异常网络连接', detail: item.rule || '网络风险提示', time: item.timestamp, source: '网络', action: () => setSelectedNetworkAlert(item) })),
  ].slice(0, 6);
  return <div className="security-monitor">
    <AutomationDashboard />
    <section className="security-console security-console--radar">
      <nav className="security-console__tabs" aria-label="安全与监控页面切换"><button type="button" className="is-active">安全雷达</button><button type="button" disabled title="网络采集尚未纳入 V2 执行链路">网络态势（待开放）</button><button type="button" onClick={onOpenSystem}>系统监控</button></nav>
      {!data?._snapshot_available && <Alert type="info" showIcon message="尚无系统安全检测快照" description="当前显示已保存的安全事件与操作审计。系统防护检测和网络采集尚未开放，未知状态不代表防护已关闭。" />}
      <section className="security-radar-layout">
        <article className="security-radar-card">
          <div className="security-radar-stat security-radar-stat--pending"><b>{pendingCount}</b><span>待处理事件</span></div>
          <div className="security-radar-stat security-radar-stat--handled"><b>{handledCount}</b><span>已处理事件</span></div>
          <div className="security-radar-stat security-radar-stat--connections"><b>{network?.active_connections ?? '—'}</b><span>活动连接</span></div>
          <div className="security-radar-stat security-radar-stat--alerts"><b>{network?.alerts?.length ?? '—'}</b><span>异常提示</span></div>
          <div className="security-radar-graph" aria-label="本机安全评分雷达图">
            <canvas ref={radarCanvasRef} role="img" aria-label="本机安全评分雷达图" />
            <div className="security-radar-score"><strong>{score}</strong><span>/100</span><small>整体防护</small></div>
          </div>
          <div className="security-radar-protections">
            <div><i>●</i><span>Defender 实时防护</span><b className="is-muted">{protectionLabel(data?.defender, 'realtime_enabled')}</b></div>
            <div><i>●</i><span>Windows 防火墙</span><b className="is-muted">{protectionLabel(data?.firewall, 'enabled')}</b></div>
            <div><i>●</i><span>Python 隔离执行</span><b className="is-muted">以每次任务验证为准</b></div>
          </div>
        </article>
        <div className="security-radar-right">
          <article className="security-activity-card">
            <div className="security-console__section-head"><h3>⚡ 安全动态 <em>已保存记录</em></h3><Space><Button size="small" onClick={() => setShowHandledEvents((value) => !value)}>{showHandledEvents ? '仅看待处理' : '查看已处理'}</Button><Button size="small" danger onClick={clearHandledSecurityEvents} disabled={!handledCount}>清理已处理</Button></Space></div>
            <div className="security-activity-list">{timelineItems.length ? timelineItems.map((item) => <button type="button" className={`security-activity-item is-${item.type}`} key={item.key} onClick={item.action}><time>{formatTime(item.time).replace(/^.*\s/, '')}</time><span className="security-activity-item__icon">{item.type === 'risk' ? '!' : item.type === 'warning' ? '▲' : '✓'}</span><span className="security-activity-item__copy"><b>{item.title}</b><small>{item.type === 'risk' ? '异常' : item.type === 'warning' ? '待处理' : '正常'}　{item.source} {item.detail ? `· ${item.detail}` : ''}</small></span><span className="security-activity-item__action">{item.action ? '查看' : '详情'}</span></button>) : <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无安全动态" />}</div>
          </article>
          <article className="security-audit-card"><div className="security-console__section-head"><h3>▣ 本程序操作审计</h3><Space><Select value={days} options={ranges} size="small" style={{ width: 86 }} onChange={setDays} /><Button size="small" icon={<DownloadOutlined />} onClick={exportCurrentRange} disabled={!data?.audit_events?.length}>导出</Button><Button size="small" danger onClick={deleteCurrentRange} disabled={!data?.audit_events?.length}>清除</Button></Space></div>{data?.audit_events?.length ? <div className="security-console__audit-list">{data.audit_events.slice(0, 50).map((item) => <button type="button" key={item.id} onClick={() => setSelectedAudit(item)}><time>{formatTime(item.timestamp).replace(/^.*\s/, '')}</time><span>{item.type}</span><b className={item.success ? 'is-good' : 'is-risk'}>{item.success ? '✓ 成功' : '× 失败'}</b></button>)}</div> : <div className="security-console__quiet">暂无本程序安全审计记录。</div>}</article>
        </div>
      </section>
    </section>

    <Button icon={<ReloadOutlined />} onClick={() => loadStatus()} loading={loading}>刷新记录</Button>
    <Alert type="info" message="每 5 分钟刷新已保存的事件和审计；系统防护检测、网络采集和抓包尚未开放。" />

    <Card title="安全事件中心" style={{ marginBottom: 16 }} loading={loading} extra={<Text type="secondary">事件仅保存证据摘要，不保存原始网络载荷</Text>}>
      <Space style={{ marginBottom: 12 }}>
        <Button size="small" onClick={() => setShowHandledEvents((value) => !value)}>
          {showHandledEvents ? '仅看待处理' : '查看已处理历史'}
        </Button>
        <Button size="small" danger onClick={clearHandledSecurityEvents} disabled={!(data?.security_events || []).some((item) => ['resolved', 'ignored'].includes(item.status))}>
          清理已处理事件
        </Button>
      </Space>
      {visibleSecurityEvents.length ? <Table size="small" rowKey="id" pagination={{ pageSize: 6 }} dataSource={visibleSecurityEvents} onRow={(record) => ({ onClick: () => setSelectedSecurityEvent(record), style: { cursor: 'pointer' } })} columns={[
        { title: '级别', dataIndex: 'severity', width: 86, render: (value) => <Tag color={value === 'high' ? 'error' : value === 'medium' ? 'warning' : 'blue'}>{value === 'high' ? '高' : value === 'medium' ? '中' : '提示'}</Tag> },
        { title: '类别', dataIndex: 'category', width: 92 }, { title: '事件', dataIndex: 'title', width: 220, ellipsis: true }, { title: '证据摘要', dataIndex: 'description', ellipsis: true }, { title: '次数', dataIndex: 'occurrences', width: 68 }, { title: '最后发现', dataIndex: 'last_seen', width: 168, render: formatTime },
        { title: '状态', dataIndex: 'status', width: 100, render: (value) => <Tag color={value === 'resolved' ? 'success' : value === 'ignored' ? 'default' : value === 'acknowledged' ? 'processing' : 'error'}>{({ open: '待处理', acknowledged: '已确认', resolved: '已解决', ignored: '已忽略' })[value] || value}</Tag> },
      ]} /> : <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂未形成安全事件；防护状态、Defender 事件和网络异常会在刷新时自动归并" />}
    </Card>

    <Card title={<Space><AuditOutlined /><span>本程序操作审计</span></Space>} extra={<Space><Select value={days} options={ranges} style={{ width: 100 }} onChange={setDays} /><Button icon={<DownloadOutlined />} onClick={exportCurrentRange} disabled={!data?.audit_events?.length}>导出 CSV</Button><Button danger onClick={deleteCurrentRange} disabled={!data?.audit_events?.length}>清除当前范围</Button></Space>}>
      {data?.audit_events?.length ? <Table columns={auditColumns} dataSource={data.audit_events} rowKey="id" pagination={{ pageSize: 8 }} size="small" onRow={(record) => ({ onClick: () => setSelectedAudit(record), style: { cursor: 'pointer' } })} /> : <Empty description="暂无本程序安全审计记录" />}
    </Card>
    <Modal title="审计日志详情" open={Boolean(selectedAudit)} onCancel={() => setSelectedAudit(null)} footer={<Button onClick={() => setSelectedAudit(null)}>关闭</Button>}>
      {selectedAudit && <Descriptions bordered column={1} size="small">
        <Descriptions.Item label="操作类型">{selectedAudit.type}</Descriptions.Item>
        <Descriptions.Item label="结果">{selectedAudit.success ? '成功' : '失败'}</Descriptions.Item>
        <Descriptions.Item label="说明">{selectedAudit.message}</Descriptions.Item>
        <Descriptions.Item label="时间">{formatTime(selectedAudit.timestamp)}</Descriptions.Item>
        {Object.entries(selectedAudit.details || {}).length ? Object.entries(selectedAudit.details).map(([key, value]) => <Descriptions.Item key={key} label={auditDetailLabels[key] || key}><Text code={typeof value !== 'boolean'}>{formatAuditDetail(key, value)}</Text></Descriptions.Item>) : <Descriptions.Item label="技术详情">无额外详情</Descriptions.Item>}
      </Descriptions>}
    </Modal>
    <Modal title="异常外联详情与连接证据" open={Boolean(selectedNetworkAlert)} onCancel={() => setSelectedNetworkAlert(null)} footer={<Button onClick={() => setSelectedNetworkAlert(null)}>关闭</Button>} width={1080}>
      {selectedNetworkAlert && <Descriptions bordered column={1} size="small">
        <Descriptions.Item label="级别"><Tag color={selectedNetworkAlert.level === 'warning' ? 'orange' : 'blue'}>{selectedNetworkAlert.level === 'warning' ? '警告' : '提示'}</Tag></Descriptions.Item>
        <Descriptions.Item label="触发规则">{selectedNetworkAlert.rule}</Descriptions.Item>
        <Descriptions.Item label="说明">{selectedNetworkAlert.message}</Descriptions.Item>
        <Descriptions.Item label="进程">{selectedNetworkAlert.process || '系统/未知进程'}</Descriptions.Item>
        {selectedNetworkAlert.pid && <Descriptions.Item label="进程 ID">{selectedNetworkAlert.pid}</Descriptions.Item>}
        {selectedNetworkAlert.process_path && <Descriptions.Item label="程序路径"><Text code>{selectedNetworkAlert.process_path}</Text></Descriptions.Item>}
        {selectedNetworkAlert.process_started_at && <Descriptions.Item label="进程启动时间">{formatTime(selectedNetworkAlert.process_started_at)}</Descriptions.Item>}
        {selectedNetworkAlert.connection_count !== undefined && <Descriptions.Item label="活动外联数量">{selectedNetworkAlert.connection_count}</Descriptions.Item>}
        {selectedNetworkAlert.unique_remote_ips !== undefined && <Descriptions.Item label="不同远程 IP">{selectedNetworkAlert.unique_remote_ips} 个</Descriptions.Item>}
        {selectedNetworkAlert.public_connection_count !== undefined && <Descriptions.Item label="其中公网连接">{selectedNetworkAlert.public_connection_count} 条</Descriptions.Item>}
        {selectedNetworkAlert.local_ips?.length ? <Descriptions.Item label="本地地址"><Space wrap>{selectedNetworkAlert.local_ips.map((value) => <Tag key={value}>{value}</Tag>)}</Space></Descriptions.Item> : null}
        {selectedNetworkAlert.remote_ips?.length ? <Descriptions.Item label="远程地址摘要"><Space wrap>{selectedNetworkAlert.remote_ips.map((value) => <Tag color="blue" key={value}>{value}</Tag>)}</Space></Descriptions.Item> : null}
        {selectedNetworkAlert.protocol_distribution?.length ? <Descriptions.Item label="协议分布"><Space wrap>{selectedNetworkAlert.protocol_distribution.map((item) => <Tag color="cyan" key={item.protocol}>{item.protocol} · {item.connections} 条</Tag>)}</Space></Descriptions.Item> : null}
        {selectedNetworkAlert.top_remote_ports?.length ? <Descriptions.Item label="常用远程端口"><Space wrap>{selectedNetworkAlert.top_remote_ports.map((item) => <Tag color="purple" key={item.port}>{item.port} · {item.connections} 条</Tag>)}</Space></Descriptions.Item> : null}
        {selectedNetworkAlert.protocol && <Descriptions.Item label="协议">{selectedNetworkAlert.protocol}</Descriptions.Item>}
        {selectedNetworkAlert.remote_ip && <Descriptions.Item label="远程地址">{`${selectedNetworkAlert.remote_ip}:${selectedNetworkAlert.remote_port}`}</Descriptions.Item>}
        {selectedNetworkAlert.local_port && <Descriptions.Item label="本地端口">{selectedNetworkAlert.local_port}</Descriptions.Item>}
        <Descriptions.Item label="发现时间">{formatTime(selectedNetworkAlert.detected_at)}</Descriptions.Item>
      </Descriptions>}
      {selectedNetworkAlert?.connection_samples?.length ? <Card size="small" title={`触发时连接快照（最多 ${selectedNetworkAlert.connection_samples.length} 条）`} style={{ marginTop: 16 }}>
        <Alert type="info" showIcon style={{ marginBottom: 12 }} message="这是告警触发时采集的连接元数据快照。它包含地址、端口、协议与状态，不含报文正文或应用内容。" />
        <Table size="small" rowKey={(row) => `${row.pid}-${row.protocol}-${row.local_ip}-${row.local_port}-${row.remote_ip}-${row.remote_port}`} dataSource={selectedNetworkAlert.connection_samples} columns={snapshotConnectionColumns} pagination={{ pageSize: 8, showSizeChanger: false }} scroll={{ x: 980 }} />
      </Card> : null}
    </Modal>
    <Modal title="活动连接证据" open={Boolean(selectedConnection)} onCancel={() => setSelectedConnection(null)} footer={<Button onClick={() => setSelectedConnection(null)}>关闭</Button>}>
      {selectedConnection && <Descriptions bordered column={1} size="small">
        <Descriptions.Item label="进程">{selectedConnection.process || '系统/未知进程'}</Descriptions.Item>
        <Descriptions.Item label="进程 ID">{selectedConnection.pid || '未归属'}</Descriptions.Item>
        <Descriptions.Item label="程序路径"><Text code>{selectedConnection.process_path || '该连接可能已结束（例如 TIME_WAIT），或受保护进程/当前权限限制导致 Windows 未提供归因信息。'}</Text></Descriptions.Item>
        <Descriptions.Item label="进程启动时间">{formatTime(selectedConnection.process_started_at)}</Descriptions.Item>
        <Descriptions.Item label="本地地址">{`${selectedConnection.local_ip || '—'}:${selectedConnection.local_port}`}</Descriptions.Item>
        <Descriptions.Item label="远程地址">{`${selectedConnection.remote_ip}:${selectedConnection.remote_port}`}</Descriptions.Item>
        <Descriptions.Item label="协议与状态">{`${selectedConnection.protocol} · ${selectedConnection.status}`}</Descriptions.Item>
        <Descriptions.Item label="地址范围">{selectedConnection.remote_scope}</Descriptions.Item>
      </Descriptions>}
    </Modal>
    <Modal title="安全事件详情" open={Boolean(selectedSecurityEvent)} onCancel={() => setSelectedSecurityEvent(null)} footer={<Space><Button onClick={() => setSelectedSecurityEvent(null)}>关闭</Button>{selectedSecurityEvent?.status === 'open' && <Button onClick={() => updateSecurityEventStatus(selectedSecurityEvent, 'acknowledged')}>确认关注</Button>}<Button danger={selectedSecurityEvent?.status !== 'resolved'} onClick={() => updateSecurityEventStatus(selectedSecurityEvent, 'resolved')}>标记已解决</Button><Button onClick={() => updateSecurityEventStatus(selectedSecurityEvent, 'ignored')}>忽略</Button></Space>}>
      {selectedSecurityEvent && <Descriptions bordered column={1} size="small">
        <Descriptions.Item label="事件">{selectedSecurityEvent.title}</Descriptions.Item>
        <Descriptions.Item label="风险级别">{selectedSecurityEvent.severity}</Descriptions.Item>
        <Descriptions.Item label="状态">{selectedSecurityEvent.status}</Descriptions.Item>
        <Descriptions.Item label="说明">{selectedSecurityEvent.description}</Descriptions.Item>
        <Descriptions.Item label="首次发现">{formatTime(selectedSecurityEvent.first_seen)}</Descriptions.Item>
        <Descriptions.Item label="最后发现">{formatTime(selectedSecurityEvent.last_seen)}</Descriptions.Item>
        <Descriptions.Item label="出现次数">{selectedSecurityEvent.occurrences}</Descriptions.Item>
        {Object.entries(selectedSecurityEvent.evidence || {}).map(([key, value]) => <Descriptions.Item key={key} label={auditDetailLabels[key] || key}><Text code>{formatAuditDetail(key, value)}</Text></Descriptions.Item>)}
      </Descriptions>}
    </Modal>
  </div>;
};

export default SecurityMonitor;
