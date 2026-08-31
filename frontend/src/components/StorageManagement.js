import React, { useCallback, useEffect, useState } from 'react';
import { Button, Modal, Select, message } from 'antd';
import {
  BarChartOutlined, ClockCircleOutlined, CloudDownloadOutlined, DatabaseOutlined,
  DeleteOutlined, FileTextOutlined, FolderOpenOutlined, ReloadOutlined,
  SafetyCertificateOutlined, ThunderboltOutlined,
} from '@ant-design/icons';

const API_BASE = 'http://localhost:32684/api/v1/storage';
const RETENTION_OPTIONS = [
  { value: 1, label: '1 天' }, { value: 3, label: '3 天' }, { value: 7, label: '7 天' },
  { value: 30, label: '1 个月' }, { value: 180, label: '半年' }, { value: 365, label: '1 年' },
];

const formatBytes = (bytes = 0) => {
  if (!bytes) return '0 B';
  const units = ['B', 'KB', 'MB', 'GB'];
  const index = Math.min(Math.floor(Math.log(bytes) / Math.log(1024)), units.length - 1);
  return `${(bytes / (1024 ** index)).toFixed(index ? 1 : 0)} ${units[index]}`;
};

export default function StorageManagement({ refreshToken = 0 }) {
  const [summary, setSummary] = useState(null);
  const [loading, setLoading] = useState(false);
  const [retentionDays, setRetentionDays] = useState(365);
  const [captureHours, setCaptureHours] = useState(24);
  const [lastUpdated, setLastUpdated] = useState(null);
  const [storageSamples, setStorageSamples] = useState([]);

  const loadSummary = useCallback(async ({ notify = false } = {}) => {
    setLoading(true);
    try {
      const response = await fetch(`${API_BASE}/summary?_=${Date.now()}`, { cache: 'no-store' });
      const payload = await response.json();
      if (!response.ok || payload.code !== 200) throw new Error(payload.detail || payload.message);
      setSummary(payload.data);
      setRetentionDays(payload.data?.policy?.retention_days || 365);
      setCaptureHours(payload.data?.policy?.capture_retention_hours || 24);
      const refreshedAt = new Date();
      setLastUpdated(refreshedAt);
      const currentBytes = Number(payload.data?.database_bytes || 0) + Number(payload.data?.capture_bytes || 0);
      setStorageSamples((previous) => [...previous, { bytes: currentBytes, at: refreshedAt }].slice(-16));
      if (notify) message.success('存储统计已刷新');
    } catch (error) {
      message.error(`无法读取存储统计：${error.message || '后端未连接'}`);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { loadSummary(); }, [loadSummary, refreshToken]);

  const savePolicy = async (nextRetentionDays, nextCaptureHours) => {
    setRetentionDays(nextRetentionDays);
    setCaptureHours(nextCaptureHours);
    setLoading(true);
    try {
      const requestOptions = {
        method: 'PUT', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ retention_days: nextRetentionDays, capture_retention_hours: nextCaptureHours }),
      };
      let response;
      try {
        response = await fetch(`${API_BASE}/policy`, requestOptions);
      } catch (_) {
        response = await fetch(`${API_BASE.replace('localhost', '127.0.0.1')}/policy`, requestOptions);
      }
      const payload = await response.json();
      if (!response.ok || payload.code !== 200) throw new Error(payload.detail || payload.message);
      message.success('保留策略已保存');
      await loadSummary();
    } catch (error) {
      // A browser can lose only the response after the backend has committed.
      // Verify the authoritative value before presenting a failure.
      try {
        const verifyResponse = await fetch(`${API_BASE}/summary?_=${Date.now()}`, { cache: 'no-store' });
        const verifyPayload = await verifyResponse.json();
        const savedPolicy = verifyPayload.data?.policy;
        if (verifyResponse.ok && savedPolicy?.retention_days === nextRetentionDays && savedPolicy?.capture_retention_hours === nextCaptureHours) {
          message.success('保留策略已保存并验证');
          await loadSummary();
          return;
        }
      } catch (_) { /* The original network error is more useful to the user. */ }
      message.error(`保留策略保存失败：${error.message || '请重试'}`);
      await loadSummary();
    } finally { setLoading(false); }
  };

  const cleanup = async () => {
    setLoading(true);
    try {
      const response = await fetch(`${API_BASE}/cleanup`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ retention_days: retentionDays, capture_retention_hours: captureHours }),
      });
      const payload = await response.json();
      if (!response.ok || payload.code !== 200) throw new Error(payload.detail || payload.message);
      const deleted = payload.data?.deleted || {};
      message.success(`清理完成：审计 ${deleted.audit_logs || 0} 条，自动化历史 ${deleted.automation_history || 0} 条，已处理安全事件 ${deleted.security_events || 0} 条，抓包 ${deleted.captures || 0} 个`);
      await loadSummary();
    } catch (error) {
      message.error(`清理失败：${error.message || '请稍后重试'}`);
    } finally {
      setLoading(false);
    }
  };

  const downloadBackup = async () => {
    try {
      const response = await fetch(`${API_BASE}/backup`);
      if (!response.ok) throw new Error('备份导出失败');
      const link = document.createElement('a');
      link.href = URL.createObjectURL(await response.blob());
      link.download = `astracore-backup-${new Date().toISOString().slice(0, 10)}.zip`;
      link.click();
      URL.revokeObjectURL(link.href);
    } catch (error) {
      message.error(error.message || '备份导出失败');
    }
  };

  const confirmCleanup = () => Modal.confirm({
    title: '清理过期本地数据？',
    content: `将删除超过 ${retentionDays} 天的审计、自动化历史和已处理安全事件，以及超过 ${captureHours} 小时的原始抓包。待处理、已确认安全事件不会删除。`,
    okText: '确认清理', okButtonProps: { danger: true }, cancelText: '取消', onOk: cleanup,
  });

  const databaseBytes = Number(summary?.database_bytes || 0);
  const captureBytes = Number(summary?.capture_bytes || 0);
  const managedBytes = databaseBytes + captureBytes;
  const databaseShare = managedBytes ? Math.round((databaseBytes / managedBytes) * 100) : 0;
  const auditCount = summary?.counts?.audit_logs || 0;
  const automationCount = summary?.counts?.automation_history || 0;
  const securityCount = summary?.counts?.security_events || 0;
  const activeSecurityCount = summary?.counts?.active_security_events || 0;
  const captureShare = managedBytes ? 100 - databaseShare : 0;
  const sampleValues = storageSamples.map((sample) => sample.bytes);
  const sampleMin = sampleValues.length ? Math.min(...sampleValues) : 0;
  const sampleMax = Math.max(...sampleValues, 1);
  const sampleRange = sampleMax - sampleMin;
  const trendBars = storageSamples.map((sample) => sampleRange
    ? 22 + Math.round(((sample.bytes - sampleMin) / sampleRange) * 70)
    : 55);
  const firstSampleLabel = storageSamples[0]?.at?.toLocaleTimeString('zh-CN', { hour12: false, hour: '2-digit', minute: '2-digit', second: '2-digit' }) || '尚未采样';

  return (
    <div className="storage-lifecycle">
      <header className="storage-lifecycle__header">
        <div>
          <span className="storage-lifecycle__eyebrow">资源中心 / 数据生命周期</span>
          <h2>存储分析与备份</h2>
          <p>查看本机数据占用，设置保留边界，并在需要时导出当前备份。</p>
        </div>
        <div className="storage-lifecycle__refresh"><small>{lastUpdated ? `更新于 ${lastUpdated.toLocaleTimeString('zh-CN', { hour12: false })}` : '等待首次读取'}</small><Button icon={<ReloadOutlined />} loading={loading} onClick={() => loadSummary({ notify: true })}>刷新统计</Button></div>
      </header>

      <div className="storage-lifecycle__metrics storage-lifecycle__metrics--compact">
        <div><span className="storage-metric-icon is-database"><DatabaseOutlined /></span><strong>{formatBytes(managedBytes)}</strong><small>总数据量</small></div>
        <div><span className="storage-metric-icon is-audit"><FileTextOutlined /></span><strong>{auditCount}</strong><small>审计记录</small></div>
        <div><span className="storage-metric-icon is-security"><SafetyCertificateOutlined /></span><strong>{activeSecurityCount}<em>{activeSecurityCount ? '待处理' : ''}</em></strong><small>安全事件</small></div>
        <div><span className="storage-metric-icon is-policy"><ClockCircleOutlined /></span><strong>{retentionDays}<i>天</i></strong><small>保留周期</small></div>
      </div>

      <div className="storage-lifecycle__layout">
        <section className="storage-flow storage-flow--dashboard" aria-label="数据占用流">
          <div className="storage-flow__head"><span><BarChartOutlined /> 数据占用分布</span><small>本机运行数据</small></div>
          <div className="storage-flow__visual">
            <div className="storage-flow__donut" style={{ '--database-share': `${databaseShare}%` }}><span><b>{formatBytes(managedBytes)}</b><small>当前受管数据</small></span></div>
            <div className="storage-flow__legend"><span><i className="is-database" />SQLite 数据库 <b>{formatBytes(databaseBytes)} ({databaseShare}%)</b></span><span><i className="is-capture" />原始抓包 <b>{formatBytes(captureBytes)} ({captureShare}%)</b></span><span><i className="is-audit" />自动化历史 <b>{automationCount} 条</b></span><span><i className="is-security" />安全事件 <b>{securityCount} 条</b></span></div>
          </div>
          <div className="storage-flow__trend"><div className="storage-flow__head"><span>受管数据采样</span><small><i /> 本次会话真实采样 {storageSamples.length} 次</small></div><div className="storage-flow__bars">{trendBars.length ? trendBars.map((height, index) => <i key={index} title={`${storageSamples[index].at.toLocaleTimeString('zh-CN', { hour12: false })} · ${formatBytes(storageSamples[index].bytes)}`} style={{ height: `${height}%` }} />) : <span>等待首次采样</span>}</div><div className="storage-flow__axis"><span>{firstSampleLabel}</span><span>当前</span></div></div>
        </section>

        <aside className="storage-dashboard-side">
          <section className="storage-policy">
            <div className="storage-policy__head"><span><ClockCircleOutlined /> 保留策略</span></div>
            <div className="storage-policy__line"><label>记录保留</label><Select value={retentionDays} loading={loading} onChange={(value) => savePolicy(value, captureHours)} options={RETENTION_OPTIONS} /></div>
            <div className="storage-policy__line"><label>抓包保留</label><Select value={captureHours} loading={loading} onChange={(value) => savePolicy(retentionDays, value)} options={[{ value: 1, label: '1 小时' }, { value: 24, label: '24 小时' }, { value: 72, label: '3 天' }, { value: 168, label: '7 天' }]} /></div>
            <div className="storage-policy__counts"><span>审计记录 <b>{auditCount}</b> 条</span><span>自动化历史 <b>{automationCount}</b> 条</span><strong>安全事件 <b>{activeSecurityCount} 条待处理</b></strong></div>
          </section>
          <section className="storage-policy storage-policy__quick"><div className="storage-policy__head"><span><ThunderboltOutlined /> 快速操作</span></div><div className="storage-policy__actions"><Button icon={<CloudDownloadOutlined />} onClick={downloadBackup}>导出备份</Button><Button danger icon={<DeleteOutlined />} loading={loading} onClick={confirmCleanup}>清理过期</Button></div></section>
          <section className="storage-policy storage-policy__details"><div className="storage-policy__head"><span><DatabaseOutlined /> 数据库详情</span></div><dl><dt>数据库</dt><dd>{summary?.database_path?.split(/[\\/]/).pop() || '读取中…'}</dd><dt>大小</dt><dd>{formatBytes(databaseBytes)}</dd></dl><code><FolderOpenOutlined /> {summary?.database_path || '读取中…'}</code></section>
        </aside>
      </div>
    </div>
  );
}
