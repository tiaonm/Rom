import React, { useEffect, useRef, useState } from 'react';
import { Alert, Button, Card, Col, Descriptions, Empty, Form, Input, InputNumber, Modal, Progress, Row, Select, Space, Statistic, Table, Tag, Typography, message } from 'antd';
import { AuditOutlined, CheckCircleOutlined, CloseCircleOutlined, DownloadOutlined, ReloadOutlined, SafetyOutlined, WarningOutlined } from '@ant-design/icons';

const { Title, Text } = Typography;
const NETWORK_URL = 'http://localhost:32684/api/v1/security/network_monitor';
const STATUS_SNAPSHOT_URL = 'http://localhost:32684/api/v1/security/status_snapshot';
const STATUS_CHECKS_URL = 'http://localhost:32684/api/v1/security/status_checks';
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
      if (payload.data?.snapshot) setData(payload.data.snapshot);
      if (payload.data?.task) {
        setStatusTask(payload.data.task);
        return;
      }
      if (force || !payload.data?.snapshot || Number(payload.data?.age_seconds || 0) >= 300) {
        const checkResponse = await fetch(STATUS_CHECKS_URL, {
          method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ days, force }),
        });
        const checkPayload = await checkResponse.json();
        if (!checkResponse.ok || checkPayload.code !== 200) throw new Error(checkPayload.detail || checkPayload.message);
        if (checkPayload.data?.snapshot) setData(checkPayload.data.snapshot.data);
        if (checkPayload.data?.task) setStatusTask(checkPayload.data.task);
      }
    } catch (error) {
      message.error(`读取安全状态失败：${error.message || '请检查后端服务'}`);
    } finally {
      setLoading(false);
    }
  };

  // 安全基线每 5 分钟自动复查一次；事件中心按键去重，不会因轮询无限新增记录。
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

  const loadNetwork = async () => {
    setNetworkLoading(true);
    try {
      const response = await fetch(`${NETWORK_URL}?interface=${encodeURIComponent(networkInterface)}`);
      const payload = await response.json();
      if (!response.ok || payload.code !== 200) throw new Error(payload.detail || payload.message);
      setNetwork(payload.data);
    } catch (error) { message.error(`读取网络监控失败：${error.message || '请检查后端服务'}`); }
    finally { setNetworkLoading(false); }
  };

  // loadNetwork 仅随所选网卡变化，轮询计时器会在切换网卡时重新创建。
  useEffect(() => {
    loadNetwork();
    const timer = window.setInterval(loadNetwork, 30000);
    return () => window.clearInterval(timer);
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [networkInterface]);

  const deleteCurrentRange = () => {
    // 清理审计记录是不可恢复操作，因此始终使用二次确认对话框。
    const label = ranges.find((item) => item.value === days)?.label;
    Modal.confirm({ title: '确认删除审计记录', content: `确定删除最近${label}的审计记录吗？此操作不可恢复。`, okText: '确认删除', okType: 'danger', cancelText: '取消', onOk: async () => {
      try {
        const response = await fetch(`http://localhost:32684/api/v1/security/audit_logs?days=${days}`, { method: 'DELETE' });
        const payload = await response.json();
        if (!response.ok || payload.code !== 200) throw new Error(payload.detail || payload.message);
        message.success(`已删除 ${payload.data.deleted} 条记录`);
        await loadStatus();
      } catch (error) { message.error(`删除失败：${error.message || '未知错误'}`); }
    } });
  };

  const updateSecurityEventStatus = async (event, status) => {
    try {
      const response = await fetch(`http://localhost:32684/api/v1/security/events/${event.id}`, { method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ status }) });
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
          const response = await fetch('http://localhost:32684/api/v1/security/events/processed', { method: 'DELETE' });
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

  const openCapture = async () => {
    setCaptureLoading(true);
    try {
      const providersResponse = await fetch('http://localhost:32684/api/v1/security/packet_capture/providers');
      const providersPayload = await providersResponse.json();
      if (!providersResponse.ok) throw new Error(providersPayload.detail || providersPayload.message);
      setCaptureProviders(providersPayload.data);
      const response = await fetch('http://localhost:32684/api/v1/security/packet_capture/interfaces');
      const payload = await response.json();
      if (response.ok) setCaptureInterfaces(payload.data.interfaces || []);
      else setCaptureInterfaces([]);
      await loadCaptureHistory();
      captureForm.setFieldsValue({ duration_seconds: 30, capture_filter: '' });
      setCaptureOpen(true);
    } catch (error) { message.error(`无法准备抓包：${error.message || '请确认科来或 Wireshark/Npcap 已安装'}`); }
    finally { setCaptureLoading(false); }
  };

  const loadCaptureHistory = async () => {
    try {
      const response = await fetch('http://localhost:32684/api/v1/security/packet_capture/history');
      const payload = await response.json();
      if (!response.ok) throw new Error(payload.detail || payload.message);
      setCaptureHistory(payload.data?.captures || []);
    } catch (error) { message.error(error.message || '读取抓包历史失败'); }
  };

  const startNewCapture = () => {
    if (captureStatus?.running) { message.warning('当前抓包仍在进行，请完成后再新建抓包'); return; }
    setCaptureStatus(null);
    setCaptureReport(null);
    captureForm.setFieldsValue({ duration_seconds: 30, capture_filter: '' });
  };

  const deleteCaptureHistory = (record) => {
    Modal.confirm({
      title: '删除此抓包文件？',
      content: `将永久删除 ${record.filename}（${formatBytes(record.size)}），无法恢复。`,
      okText: '确认删除', okButtonProps: { danger: true }, cancelText: '取消',
      onOk: async () => {
        const response = await fetch(`http://localhost:32684/api/v1/security/packet_capture/history/${encodeURIComponent(record.filename)}`, { method: 'DELETE' });
        const payload = await response.json();
        if (!response.ok) throw new Error(payload.detail || payload.message);
        if (captureStatus?.path?.endsWith(record.filename)) { setCaptureStatus(null); setCaptureReport(null); }
        message.success(payload.message);
        await loadCaptureHistory();
      },
    });
  };

  const launchColasoft = async () => {
    setCaptureLoading(true);
    try {
      const response = await fetch('http://localhost:32684/api/v1/security/packet_capture/colasoft/launch', { method: 'POST' });
      const payload = await response.json();
      if (!response.ok) throw new Error(payload.detail || payload.message);
      message.success(payload.message);
    } catch (error) { message.error(error.message || '启动科来失败'); }
    finally { setCaptureLoading(false); }
  };

  const startCapture = async (values) => {
    setCaptureLoading(true);
    try {
      const response = await fetch('http://localhost:32684/api/v1/security/packet_capture/start', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(values) });
      const payload = await response.json();
      if (!response.ok) throw new Error(payload.detail || payload.message);
      setCaptureStatus({ ...payload.data, running: true }); setCaptureReport(null); message.success('已开始本机抓包');
    } catch (error) { message.error(error.message || '启动抓包失败'); }
    finally { setCaptureLoading(false); }
  };

  const refreshCapture = async () => {
    if (!captureStatus?.capture_id) return;
    try {
      const response = await fetch(`http://localhost:32684/api/v1/security/packet_capture/${captureStatus.capture_id}`);
      const payload = await response.json();
      if (!response.ok) throw new Error(payload.detail || payload.message);
      setCaptureStatus(payload.data);
    } catch (error) { message.error(error.message || '读取抓包状态失败'); }
  };

  const generateCaptureReport = async () => {
    if (!captureStatus?.capture_id) return;
    setCaptureLoading(true);
    try {
      const response = await fetch(`http://localhost:32684/api/v1/security/packet_capture/${captureStatus.capture_id}/report`);
      const payload = await response.json();
      if (!response.ok) throw new Error(payload.detail || payload.message);
      setCaptureReport(payload.data);
    } catch (error) { message.error(error.message || '生成报告失败'); }
    finally { setCaptureLoading(false); }
  };

  const exportCurrentRange = async () => {
    // CSV 经受控本地会话请求取得，再由浏览器保存；令牌不会出现在 URL 中。
    try {
      const response = await fetch(`http://localhost:32684/api/v1/security/audit_logs/export?days=${days}`);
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

  const score = data?.score ?? 0;
  const pendingCount = visibleSecurityEvents.filter((item) => item.status === 'open').length;
  const handledCount = (data?.security_events || []).filter((item) => ['resolved', 'ignored'].includes(item.status)).length;
  const radarMetrics = [
    { label: '网络', value: Math.max(20, 100 - Math.min(75, (network?.alerts?.length || 0) * 25)) },
    { label: '防护', value: data?.defender?.realtime_enabled ? 92 : 28 },
    { label: '防火墙', value: data?.firewall?.enabled ? 90 : 30 },
    { label: 'Defender', value: data?.defender?.antivirus_enabled ? 95 : 25 },
    { label: '启动安全', value: data?.secure_boot?.enabled ? 88 : 45 },
  ];
  const radarSignature = radarMetrics.map((metric) => metric.value).join(':');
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
    <section className="security-console security-console--radar">
      <nav className="security-console__tabs" aria-label="安全与监控页面切换"><button type="button" className="is-active">安全雷达</button><button type="button" onClick={() => onOpenPacketAnalysis ? onOpenPacketAnalysis() : openCapture()}>网络态势</button><button type="button" onClick={onOpenSystem}>系统监控</button></nav>
      <section className="security-radar-layout">
        <article className="security-radar-card">
          <div className="security-radar-stat security-radar-stat--pending"><b>{pendingCount}</b><span>待处理事件</span></div>
          <div className="security-radar-stat security-radar-stat--handled"><b>{handledCount}</b><span>已处理事件</span></div>
          <div className="security-radar-stat security-radar-stat--connections"><b>{network?.active_connections ?? 0}</b><span>活动连接</span></div>
          <div className="security-radar-stat security-radar-stat--alerts"><b>{network?.alerts?.length || 0}</b><span>异常提示</span></div>
          <div className="security-radar-graph" aria-label="本机安全评分雷达图">
            <canvas ref={radarCanvasRef} role="img" aria-label="本机安全评分雷达图" />
            <div className="security-radar-score"><strong>{score}</strong><span>/100</span><small>整体防护</small></div>
          </div>
          <div className="security-radar-protections">
            <div><i>●</i><span>Defender 实时防护</span><b className={data?.defender?.realtime_enabled ? 'is-good' : 'is-risk'}>{data?.defender?.realtime_enabled ? '已启用' : '未启用'}</b></div>
            <div><i>●</i><span>Windows 防火墙</span><b className={data?.firewall?.enabled ? 'is-good' : 'is-risk'}>{data?.firewall?.enabled ? '已启用' : '未启用'}</b></div>
            <div><i>●</i><span>本程序安全沙箱</span><b className={data?.sandbox?.sandbox_enabled ? 'is-good' : 'is-muted'}>{data?.sandbox?.sandbox_enabled ? '已启用' : '未启用'}</b></div>
          </div>
        </article>
        <div className="security-radar-right">
          <article className="security-activity-card">
            <div className="security-console__section-head"><h3>⚡ 安全动态 <em>● 实时</em></h3><Space><Button size="small" onClick={() => setShowHandledEvents((value) => !value)}>{showHandledEvents ? '仅看待处理' : '查看已处理'}</Button><Button size="small" danger onClick={clearHandledSecurityEvents} disabled={!handledCount}>清理已处理</Button></Space></div>
            <div className="security-activity-list">{timelineItems.length ? timelineItems.map((item) => <button type="button" className={`security-activity-item is-${item.type}`} key={item.key} onClick={item.action}><time>{formatTime(item.time).replace(/^.*\s/, '')}</time><span className="security-activity-item__icon">{item.type === 'risk' ? '!' : item.type === 'warning' ? '▲' : '✓'}</span><span className="security-activity-item__copy"><b>{item.title}</b><small>{item.type === 'risk' ? '异常' : item.type === 'warning' ? '待处理' : '正常'}　{item.source} {item.detail ? `· ${item.detail}` : ''}</small></span><span className="security-activity-item__action">{item.action ? '查看' : '详情'}</span></button>) : <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无安全动态" />}</div>
          </article>
          <article className="security-audit-card"><div className="security-console__section-head"><h3>▣ 本程序操作审计</h3><Space><Select value={days} options={ranges} size="small" style={{ width: 86 }} onChange={setDays} /><Button size="small" icon={<DownloadOutlined />} onClick={exportCurrentRange} disabled={!data?.audit_events?.length}>导出</Button><Button size="small" danger onClick={deleteCurrentRange} disabled={!data?.audit_events?.length}>清除</Button></Space></div>{data?.audit_events?.length ? <div className="security-console__audit-list">{data.audit_events.slice(0, 50).map((item) => <button type="button" key={item.id} onClick={() => setSelectedAudit(item)}><time>{formatTime(item.timestamp).replace(/^.*\s/, '')}</time><span>{item.type}</span><b className={item.success ? 'is-good' : 'is-risk'}>{item.success ? '✓ 成功' : '× 失败'}</b></button>)}</div> : <div className="security-console__quiet">暂无本程序安全审计记录。</div>}</article>
        </div>
      </section>
    </section>

    <div className="security-monitor__header">
      <Title level={3} style={{ margin: 0 }}>安全监控中心</Title>
      <Button icon={<ReloadOutlined />} onClick={() => loadStatus(true)} loading={loading || ['queued', 'running'].includes(statusTask?.status)}>立即安全检查</Button>
    </div>

    <Alert showIcon type="info" style={{ marginBottom: 16 }} message="此页面每 5 分钟自动检查 Windows 安全基线、Defender 事件和本机网络摘要；事件会去重归并，不会扫描个人文件、删除内容或修改系统安全设置。" />

    <Row gutter={16} style={{ marginBottom: 16 }}>
      <Col span={6}><Card><Statistic title="安全评分" value={score} suffix="/100" prefix={<SafetyOutlined />} valueStyle={{ color: score >= 80 ? '#52c41a' : score >= 50 ? '#faad14' : '#ff4d4f' }} /><Progress percent={score} showInfo={false} status={score >= 80 ? 'success' : 'normal'} /></Card></Col>
      <Col span={6}><Card><Statistic title="Defender 实时防护" value={data?.defender?.realtime_enabled ? '已启用' : '未启用'} valueStyle={{ fontSize: 24, color: data?.defender?.realtime_enabled ? '#52c41a' : '#ff4d4f' }} /><Text type="secondary">{data?.defender?.available ? '来自 Windows Defender' : '无法读取 Defender 状态'}</Text></Card></Col>
      <Col span={6}><Card><Statistic title="Windows 防火墙" value={data?.firewall?.enabled ? '已启用' : '未启用'} valueStyle={{ fontSize: 24, color: data?.firewall?.enabled ? '#52c41a' : '#ff4d4f' }} /><Text type="secondary">{data?.firewall?.available ? `${data.firewall.profiles.length} 个配置文件` : '无法读取防火墙状态'}</Text></Card></Col>
      <Col span={6}><Card><Statistic title="本程序审计事件" value={data?.audit_events?.length || 0} prefix={<AuditOutlined />} /><Text type="secondary">仅记录本程序执行过的操作</Text></Card></Col>
    </Row>

    <Card title="Windows 保护组件" style={{ marginBottom: 16 }} loading={loading}>
      <Descriptions bordered column={2} size="small">
        <Descriptions.Item label="Windows Defender"><StatusTag available={data?.defender?.available} enabled={data?.defender?.antivirus_enabled} /></Descriptions.Item>
        <Descriptions.Item label="实时防护"><StatusTag available={data?.defender?.available} enabled={data?.defender?.realtime_enabled} /></Descriptions.Item>
        <Descriptions.Item label="Windows 防火墙"><StatusTag available={data?.firewall?.available} enabled={data?.firewall?.enabled} /></Descriptions.Item>
        <Descriptions.Item label="UAC 用户帐户控制"><StatusTag available={data?.uac?.available} enabled={data?.uac?.enabled} /></Descriptions.Item>
        <Descriptions.Item label="安全启动 Secure Boot"><StatusTag available={data?.secure_boot?.available} enabled={data?.secure_boot?.enabled} /></Descriptions.Item>
        <Descriptions.Item label="Defender 行为监控"><StatusTag available={data?.defender?.available} enabled={data?.defender?.behavior_monitor_enabled} /></Descriptions.Item>
        <Descriptions.Item label="Defender 下载保护"><StatusTag available={data?.defender?.available} enabled={data?.defender?.download_protection_enabled} /></Descriptions.Item>
        <Descriptions.Item label="Defender 网络检测"><StatusTag available={data?.defender?.available} enabled={data?.defender?.network_inspection_enabled} /></Descriptions.Item>
        <Descriptions.Item label="Defender 签名更新时间">{formatTime(data?.defender?.signature_updated)}</Descriptions.Item>
        <Descriptions.Item label="Defender 签名版本">{data?.defender?.signature_version || '无法读取'}</Descriptions.Item>
        <Descriptions.Item label="最近快速扫描">{formatTime(data?.defender?.quick_scan_started)}</Descriptions.Item>
        <Descriptions.Item label="最近完整扫描">{formatTime(data?.defender?.full_scan_started)}</Descriptions.Item>
        <Descriptions.Item label="已安装 Windows 更新">{data?.updates?.available ? `${data.updates.installed_count ?? 0} 项` : '无法读取'}</Descriptions.Item>
        <Descriptions.Item label="待安装 Windows 更新">{data?.updates?.pending_available ? <Tag color={(data.updates.pending_count || 0) > 0 ? 'warning' : 'success'}>{(data.updates.pending_count || 0) > 0 ? `${data.updates.pending_count} 项，建议更新` : '暂无待安装更新'}</Tag> : '无法读取'}</Descriptions.Item>
        <Descriptions.Item label="本程序安全沙箱">{data?.sandbox?.sandbox_enabled ? <Tag color="success">已启用</Tag> : <Tag color="default">未启用</Tag>}</Descriptions.Item>
        <Descriptions.Item label="最后检查时间">{formatTime(data?.checked_at)}</Descriptions.Item>
      </Descriptions>
    </Card>

    <Row gutter={16} style={{ marginBottom: 16 }}>
      <Col xs={24} lg={12}><Card title="安全评分依据" loading={loading}>
        {(data?.score_evidence || []).map((item) => <div key={item.name} style={{ display: 'grid', gridTemplateColumns: '150px 1fr 64px', gap: 12, alignItems: 'center', marginBottom: 12 }}><Text>{item.name}</Text><Progress percent={item.enabled ? 100 : 0} showInfo={false} strokeColor={item.enabled ? '#52c41a' : '#ff7875'} /><Tag color={item.enabled ? 'success' : 'error'}>{item.enabled ? `+${item.weight}` : '+0'}</Tag></div>)}
        <Text type="secondary">评分反映本机基础防护的开启状态；不是漏洞扫描或入侵结论。</Text>
      </Card></Col>
      <Col xs={24} lg={12}><Card title="防火墙与磁盘保护" loading={loading}>
        <Table size="small" pagination={false} rowKey={(row) => row.Name || row.MountPoint} dataSource={[...(data?.firewall?.profiles || []).map((profile) => ({ ...profile, type: '防火墙' })), ...(data?.bitlocker?.volumes || []).map((volume) => ({ ...volume, type: '磁盘加密' }))]} locale={{ emptyText: '无法读取本机防火墙或磁盘加密信息' }} columns={[
          { title: '类型', dataIndex: 'type', width: 90 }, { title: '对象', render: (_, row) => row.Name || row.MountPoint || '—' }, { title: '状态', render: (_, row) => <Tag color={row.Enabled || row.ProtectionStatus === 'On' ? 'success' : 'default'}>{row.Enabled ? '已启用' : row.ProtectionStatus || '未启用'}</Tag> }, { title: '策略/进度', render: (_, row) => row.DefaultInboundAction ? `入站 ${row.DefaultInboundAction} · 出站 ${row.DefaultOutboundAction}` : row.EncryptionPercentage !== undefined ? `${row.EncryptionPercentage}%` : '—' },
        ]} />
      </Card></Col>
    </Row>

    <Card title="近期 Windows Defender 安全事件（最近 24 小时）" style={{ marginBottom: 16 }} loading={loading}>
      {(data?.defender_events || []).length ? <Table size="small" rowKey={(row, index) => `${row.Id}-${row.TimeCreated}-${index}`} pagination={{ pageSize: 5 }} columns={[{ title: '时间', dataIndex: 'TimeCreated', width: 170, render: formatTime }, { title: '事件 ID', dataIndex: 'Id', width: 100 }, { title: '级别', dataIndex: 'LevelDisplayName', width: 100, render: (value) => <Tag color={value === 'Error' ? 'error' : value === 'Warning' ? 'warning' : 'blue'}>{value || '信息'}</Tag> }, { title: '说明', dataIndex: 'Message', render: (value) => <Text ellipsis={{ tooltip: value }}>{String(value || '—').replace(/\s+/g, ' ').slice(0, 260)}</Text> }]} dataSource={data.defender_events} /> : <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="未读取到 Defender 事件；可能无事件、服务不可用或当前权限不足" />}
    </Card>

    <Card title="本机网络流量与连接监控" style={{ marginBottom: 16 }} loading={networkLoading} extra={<Space><Button onClick={() => onOpenPacketAnalysis ? onOpenPacketAnalysis() : openCapture()} loading={captureLoading}>抓包分析</Button><Select value={networkInterface} style={{ width: 160 }} onChange={setNetworkInterface} options={[{ value: 'all', label: '全部网卡' }, ...(network?.interfaces || []).map((item) => ({ value: item.name, label: item.name }))]} /><Button icon={<ReloadOutlined />} onClick={loadNetwork}>刷新网络数据</Button></Space>}>
      <Alert showIcon type="info" style={{ marginBottom: 16 }} message="仅显示本机流量统计与连接元数据，不抓取或保存通信内容。每 30 秒自动刷新；速率趋势仅保留 15 分钟并自动清除。" />
      <Row gutter={16} style={{ marginBottom: 16 }}>
        <Col span={6}><Statistic title="当前上行速率" value={formatBytes(network?.upload_rate)} suffix="/s" /></Col>
        <Col span={6}><Statistic title="当前下行速率" value={formatBytes(network?.download_rate)} suffix="/s" /></Col>
        <Col span={6}><Statistic title="累计发送" value={formatBytes(network?.total_sent)} /></Col>
        <Col span={6}><Statistic title="活动连接" value={network?.active_connections ?? 0} /></Col>
      </Row>
      <Row gutter={16}>
        <Col span={8}><Card size="small" title="连接数最多的进程"><Table size="small" rowKey="process" pagination={false} columns={[{ title: '进程', dataIndex: 'process' }, { title: '连接数', dataIndex: 'connections', width: 82 }]} dataSource={network?.top_processes || []} /></Card></Col>
        <Col span={16}><Card size="small" title="活动外联连接"><Table size="small" rowKey={(row) => `${row.pid}-${row.remote_ip}-${row.remote_port}-${row.local_port}`} pagination={{ pageSize: 5 }} columns={connectionColumns} dataSource={network?.connections || []} onRow={(record) => ({ onClick: () => setSelectedConnection(record), style: { cursor: 'pointer' } })} /></Card></Col>
      </Row>
      <Card size="small" title="最近 15 分钟流量趋势" style={{ marginTop: 16 }}>
        <div style={{ height: 108, display: 'flex', alignItems: 'flex-end', gap: 3, padding: '8px 0' }}>
          {(network?.trend || []).map((point, index) => <div key={`${point.timestamp}-${index}`} title={`${new Date(point.timestamp * 1000).toLocaleTimeString()} 上行 ${formatBytes(point.upload_rate)}/s，下行 ${formatBytes(point.download_rate)}/s`} style={{ flex: 1, minWidth: 4, display: 'flex', alignItems: 'flex-end', gap: 1, height: '100%' }}>
            <span style={{ flex: 1, height: `${Math.max(2, (point.upload_rate / trendMax) * 100)}%`, background: '#ff7875', borderRadius: '2px 2px 0 0' }} />
            <span style={{ flex: 1, height: `${Math.max(2, (point.download_rate / trendMax) * 100)}%`, background: '#1677ff', borderRadius: '2px 2px 0 0' }} />
          </div>)}
        </div>
        <Text type="secondary">红色：上行　蓝色：下行　趋势数据只保留在内存 15 分钟。</Text>
      </Card>
      <Card size="small" title="异常外联提示" style={{ marginTop: 16 }}>
        {network?.alerts?.length ? <Table size="small" rowKey={(row) => `${row.rule}-${row.message}`} pagination={false} columns={alertColumns} dataSource={network.alerts} onRow={(record) => ({ onClick: () => setSelectedNetworkAlert(record), style: { cursor: 'pointer' } })} /> : <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="当前未发现需要关注的连接规则" />}
      </Card>
    </Card>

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
    <Modal title="本机网络抓包与中文分析" open={captureOpen} onCancel={() => setCaptureOpen(false)} footer={null} width={960}>
      <Alert type="warning" showIcon style={{ marginBottom: 16 }} message="仅限你拥有或已获授权的网络。抓包可能包含敏感信息；本系统只生成协议、地址和域名等中文元数据报告，不展示密码、Cookie 或聊天内容。" />
      {captureProviders?.colasoft?.available && <Card size="small" title="推荐：使用科来网络分析系统" style={{ marginBottom: 16 }}>
        <Space direction="vertical" size={8} style={{ width: '100%' }}>
          <Text>已检测到科来技术交流版。点击后会打开科来独立窗口，请在科来中选择网卡并手动开始/停止抓包。</Text>
          <Text strong>本机可用网卡：</Text>
          <Space wrap>{(captureProviders.colasoft.interfaces || []).map((item) => <Tag color={item.active ? 'processing' : 'default'} key={item.name}>{item.name}{item.ipv4?.length ? `（${item.ipv4.join('、')}）` : '（未分配 IPv4）'}</Tag>)}</Space>
          <Text type="secondary">平台不会读取科来的实时通信内容；后续可导入你主动导出的统计文件进行中文整理。</Text>
          <Button type="primary" onClick={launchColasoft} loading={captureLoading}>打开科来并开始手动抓包</Button>
        </Space>
      </Card>}
      {!captureProviders?.tshark?.available && <Alert type="info" showIcon style={{ marginBottom: 16 }} message="当前未检测到可用的 TShark/Npcap，下面的“平台短时抓包”不可用；请优先使用上方科来。" />}
      {!captureStatus?.capture_id && captureProviders?.tshark?.available && <Form form={captureForm} layout="vertical" onFinish={startCapture}>
        <Form.Item name="interface_id" label="抓包网卡" rules={[{ required: true, message: '请选择网卡' }]}><Select options={captureInterfaces.map((item) => ({ value: item.id, label: `${item.id}. ${item.name}` }))} /></Form.Item>
        <Form.Item name="duration_seconds" label="抓包时长（秒）" rules={[{ required: true }]}><InputNumber min={5} max={300} style={{ width: '100%' }} /></Form.Item>
        <Form.Item name="capture_filter" label="可选过滤条件"><Input placeholder="例如：tcp port 443 或 dns" /></Form.Item>
        <Button type="primary" htmlType="submit" loading={captureLoading}>确认并开始抓包</Button>
      </Form>}
      {captureStatus?.capture_id && <><Descriptions bordered size="small" column={1}><Descriptions.Item label="状态">{captureStatus.running ? '抓包进行中' : '抓包已完成'}</Descriptions.Item><Descriptions.Item label="文件大小">{formatBytes(captureStatus.size || 0)}</Descriptions.Item><Descriptions.Item label="本地文件">{captureStatus.path}</Descriptions.Item></Descriptions><Space style={{ marginTop: 16 }}><Button onClick={refreshCapture}>刷新状态</Button>{!captureStatus.running && <Button type="primary" onClick={generateCaptureReport} loading={captureLoading}>生成中文报告</Button>}</Space></>}
      {captureReport && <div style={{ marginTop: 16 }}>
        <Alert type="info" message={captureReport.notice} />
        <Row gutter={[12, 12]} style={{ marginTop: 12 }}>
          <Col xs={12} md={6}><Card size="small"><Statistic title="数据包数量" value={captureReport.summary?.total_frames || 0} suffix="帧" /></Card></Col>
          <Col xs={12} md={6}><Card size="small"><Statistic title="元数据总大小" value={formatBytes(captureReport.summary?.total_bytes || 0)} /></Card></Col>
          <Col xs={12} md={6}><Card size="small"><Statistic title="远程 IP" value={captureReport.summary?.unique_endpoints || 0} suffix="个" /></Card></Col>
          <Col xs={12} md={6}><Card size="small"><Statistic title="抓包时长" value={captureReport.summary?.duration_seconds || 0} suffix="秒" /></Card></Col>
        </Row>
        <Card size="small" title="四层协议概览" style={{ marginTop: 12 }}>
          <Row gutter={[12, 12]}>
            {(captureReport.four_layer_summary || []).map((layer) => <Col xs={24} md={12} key={layer.layer}>
              <div style={{ padding: 12, borderRadius: 8, background: '#f6faff', border: '1px solid #d8eafe' }}>
                <Text strong>{layer.layer}</Text>
                <div style={{ marginTop: 8 }}>{(layer.items || []).length ? layer.items.map((item) => <Tag color="blue" key={`${layer.layer}-${item.protocol}`}>{item.protocol} · {item.frames} 帧</Tag>) : <Text type="secondary">未识别</Text>}</div>
              </div>
            </Col>)}
          </Row>
        </Card>
        <Card size="small" title="主要通信会话（源 IP → 目标 IP）" style={{ marginTop: 12 }}>
          <Table size="small" rowKey={(record) => `${record.source_ip}-${record.source_port}-${record.destination_ip}-${record.destination_port}-${record.transport}`} pagination={{ pageSize: 6 }} scroll={{ x: 900 }} dataSource={captureReport.top_flows || []} columns={[
            { title: '源地址', width: 185, render: (_, record) => <Text code>{record.source_ip}:{record.source_port}</Text> },
            { title: '目标地址', width: 185, render: (_, record) => <Text code>{record.destination_ip}:{record.destination_port}</Text> },
            { title: '传输层', dataIndex: 'transport', width: 100, render: (value) => <Tag color={value === 'TCP' ? 'blue' : value === 'UDP' ? 'green' : 'default'}>{value}</Tag> },
            { title: '应用层', dataIndex: 'application', width: 126, render: (value) => <Tag>{value}</Tag> },
            { title: '协议栈', dataIndex: 'protocol_stack', ellipsis: true },
            { title: '元数据大小', dataIndex: 'bytes', width: 108, render: formatBytes },
            { title: '帧数', dataIndex: 'frames', width: 72 },
          ]} />
        </Card>
        <Card size="small" title="代表性数据包（只显示包头元数据）" style={{ marginTop: 12 }}>
          <Table size="small" rowKey={(record) => `${record.number}-${record.timestamp}`} pagination={{ pageSize: 8, showSizeChanger: false }} scroll={{ x: 1050 }} dataSource={captureReport.packet_samples || []} columns={[
            { title: '#', dataIndex: 'number', width: 60 },
            { title: '时间', dataIndex: 'timestamp', width: 165, render: (value) => formatTime(Number(value)) },
            { title: '源 IP:端口', width: 190, render: (_, record) => <Text code>{record.source_ip}:{record.source_port}</Text> },
            { title: '目标 IP:端口', width: 190, render: (_, record) => <Text code>{record.destination_ip}:{record.destination_port}</Text> },
            { title: '四层协议', width: 255, render: (_, record) => <Space size={[2, 2]} wrap><Tag>{record.layers?.link}</Tag><Tag color="cyan">{record.layers?.network}</Tag><Tag color="blue">{record.layers?.transport}</Tag><Tag color="purple">{record.layers?.application}</Tag></Space> },
            { title: '大小', dataIndex: 'bytes', width: 92, render: formatBytes },
          ]} />
        </Card>
        <Card size="small" title="协议活跃度与抓包时间趋势（最近 30 秒）" style={{ marginTop: 12 }}>
          {(captureReport.protocols || []).slice(0, 6).map((item) => {
            const maximum = Math.max(1, ...(captureReport.protocols || []).map((entry) => entry.frames));
            return <div key={item.protocol} style={{ display: 'grid', gridTemplateColumns: '92px 1fr 64px', gap: 10, alignItems: 'center', marginBottom: 8 }}><Text strong>{item.protocol}</Text><Progress percent={Math.round((item.frames / maximum) * 100)} showInfo={false} strokeColor="#1677ff" /><Text>{item.frames} 帧</Text></div>;
          })}
          <div style={{ height: 110, display: 'flex', alignItems: 'flex-end', gap: 3, paddingTop: 8 }}>
            {(captureReport.timeline || []).map((point) => { const maximum = Math.max(1, ...(captureReport.timeline || []).map((entry) => entry.frames)); return <div key={point.timestamp} title={`${formatTime(Number(point.timestamp))}：${point.frames} 帧`} style={{ flex: 1, minWidth: 6, height: `${Math.max(4, (point.frames / maximum) * 100)}%`, background: 'linear-gradient(180deg, #69b1ff, #1677ff)', borderRadius: '3px 3px 0 0' }} />; })}
          </div>
          <Text type="secondary">柱高表示每秒捕获的数据包数量，仅反映流量活跃程度。</Text>
        </Card>
        <Row gutter={[12, 12]} style={{ marginTop: 12 }}>
          <Col xs={24} md={14}><Card size="small" title="远程主机活动（已合并双向通信）"><Table size="small" pagination={false} rowKey="remote_ip" dataSource={captureReport.top_endpoints || []} columns={[{ title: '远程地址', dataIndex: 'remote_ip', ellipsis: true }, { title: '范围', dataIndex: 'scope', width: 104, render: (value) => <Tag color={value === '公网地址' ? 'blue' : 'default'}>{value}</Tag> }, { title: '方向', dataIndex: 'directions', width: 100 }, { title: '流量', dataIndex: 'bytes', width: 86, render: formatBytes }, { title: '帧数', dataIndex: 'frames', width: 62 }]} /></Card></Col>
          <Col xs={24} md={10}><Card size="small" title="远程服务端口"><Table size="small" pagination={false} rowKey="port" dataSource={captureReport.top_ports || []} columns={[{ title: '端口', dataIndex: 'port', width: 62 }, { title: '常见用途', dataIndex: 'service', ellipsis: true }, { title: '帧数', dataIndex: 'frames', width: 58 }]} /></Card></Col>
        </Row>
        <Card size="small" title="中文解读" style={{ marginTop: 12 }}>
          {(captureReport.findings || []).map((item, index) => <Alert key={`${item.title}-${index}`} type={item.level === 'success' ? 'success' : item.level === 'notice' ? 'warning' : 'info'} showIcon message={item.title} description={item.description} style={{ marginBottom: 8 }} />)}
        </Card>
        <Card size="small" title="发现的域名" style={{ marginTop: 12 }}>{captureReport.domains?.length ? captureReport.domains.map((domain) => <Tag key={domain}>{domain}</Tag>) : '未发现可分析的 DNS/TLS 域名'}</Card>
      </div>}
      {captureStatus?.capture_id && !captureStatus.running && <Button style={{ marginTop: 16 }} onClick={startNewCapture}>开始一次新的抓包</Button>}
      <Card size="small" title="本地抓包历史" style={{ marginTop: 16 }} extra={<Button size="small" onClick={loadCaptureHistory}>刷新</Button>}>
        <Table size="small" rowKey="filename" pagination={{ pageSize: 5 }} dataSource={captureHistory} locale={{ emptyText: '暂无本地抓包文件' }} columns={[
          { title: '文件', dataIndex: 'filename', ellipsis: true },
          { title: '时间', dataIndex: 'created_at', width: 165, render: formatTime },
          { title: '大小', dataIndex: 'size', width: 100, render: formatBytes },
          { title: '状态', dataIndex: 'running', width: 90, render: (running) => <Tag color={running ? 'processing' : 'default'}>{running ? '抓包中' : '已完成'}</Tag> },
          { title: '操作', width: 90, render: (_, record) => <Button danger size="small" disabled={record.running} onClick={() => deleteCaptureHistory(record)}>删除</Button> },
        ]} />
      </Card>
    </Modal>
  </div>;
};

export default SecurityMonitor;
