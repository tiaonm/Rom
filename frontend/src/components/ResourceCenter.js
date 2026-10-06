import React, { useCallback, useEffect, useRef, useState } from 'react';
import { Button, Empty, Modal, Progress, Tag } from 'antd';
import ActivityDetails from './ActivityDetails';
import {
  AppstoreOutlined,
  DatabaseOutlined,
  FileTextOutlined,
  FolderOpenOutlined,
  HddOutlined,
  ReloadOutlined,
} from '@ant-design/icons';
import FileManager from './FileManager';
import SoftwareLibrary from './SoftwareLibrary';
import StorageManagement from './StorageManagement';
import useExecutionActivity, { activityStatus } from './useExecutionActivity';

const API_BASE = 'http://localhost:32684/api/v2';
const formatBytes = (bytes = 0) => {
  const value = Number(bytes) || 0;
  if (value < 1024) return `${value} B`;
  const units = ['KB', 'MB', 'GB', 'TB'];
  const index = Math.min(Math.floor(Math.log(value) / Math.log(1024)) - 1, units.length - 1);
  return `${(value / (1024 ** (index + 1))).toFixed(value < 10 * (1024 ** (index + 1)) ? 1 : 0)} ${units[index]}`;
};

const formatTime = (value) => {
  if (!value) return '—';
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? String(value) : date.toLocaleString('zh-CN', { hour12: false });
};

const TASK_TYPE_META = {
  scan: { label: '扫描', color: '#3b82f6' },
  automation: { label: '自动化', color: '#c89a2b' },
  upload: { label: '上传', color: '#18b981' },
  command: { label: '指令', color: '#8b5cf6' },
  database: { label: '数据库', color: '#f59e0b' },
  security: { label: '安全', color: '#ef6262' },
};

const getTaskType = (item = {}) => {
  if (item.source === 'coding') return 'automation';
  const text = `${item.task_name || item.name || ''} ${item.message || ''} ${item.action || ''} ${item.description || ''}`.toLowerCase();
  if (/安全|security|风险|拦截/.test(text)) return 'security';
  if (/扫描|scan/.test(text)) return 'scan';
  if (/上传|upload|备份/.test(text)) return 'upload';
  if (/数据库|database|审计|audit/.test(text)) return 'database';
  if (/打开|启动|指令|command/.test(text)) return 'command';
  return 'automation';
};

// 任务流决定粒子类别与高亮状态；粒子位置为稳定的视觉映射，不会伪造任务记录。
function ResourceNebulaCanvas({ history, activeType, onActiveTypeChange }) {
  const canvasRef = useRef(null);
  const selectedTypeRef = useRef(activeType);

  useEffect(() => { selectedTypeRef.current = activeType; }, [activeType]);

  useEffect(() => {
    const canvas = canvasRef.current;
    const host = canvas?.parentElement;
    if (!canvas || !host) return undefined;

    // 移植自 UI 源码的任务星云算法；任务标签与颜色改为由真实历史记录提供。
    const taskRecords = (history || []).map((item) => ({
      type: getTaskType(item),
      label: item.task_name || item.name || '自动化任务',
    }));
    const sources = taskRecords;
    let tasks = [];
    let width = 0;
    let height = 0;
    let pixelRatio = 1;
    let frameId = 0;
    const context = canvas.getContext('2d');

    const initTasks = () => {
      const createParticle = (source, interactive) => {
        const angle = Math.random() * Math.PI * 2;
        const radius = 20 + Math.random() * (Math.min(width, height) * 0.35);
        const x = width * 0.5 + Math.cos(angle) * radius + (Math.random() - 0.5) * 40;
        const y = height * 0.5 + Math.sin(angle) * radius * 0.65 + (Math.random() - 0.5) * 30;
        return {
          x,
          y,
          targetX: x,
          targetY: y,
          size: interactive ? 4 + Math.random() * 10 : 2.5 + Math.random() * 5.5,
          color: TASK_TYPE_META[source.type].color,
          type: source.type,
          label: source.label,
          interactive,
          alpha: 0.4 + Math.random() * 0.5,
          orbitSpeed: 0.002 + Math.random() * 0.004,
          orbitRadius: 5 + Math.random() * 15,
          phase: Math.random() * Math.PI * 2,
          pulse: 0,
        };
      };

      // 主粒子只来自真实任务记录；环境粒子来自本机资源通道，用于保持
      // 资源星云的多色层次，且不计入任务数、不参与任务详情联动。
      const realParticles = sources.map(source => createParticle(source, true));
      const ambientTypes = Object.keys(TASK_TYPE_META);
      const ambientParticles = Array.from({ length: 26 }, (_, index) => {
        const type = ambientTypes[index % ambientTypes.length];
        return createParticle({ type, label: `${TASK_TYPE_META[type].label}资源通道` }, false);
      });
      tasks = [...realParticles, ...ambientParticles];
    };

    const resize = () => {
      const bounds = host.getBoundingClientRect();
      width = Math.max(1, Math.floor(bounds.width));
      height = Math.max(1, Math.floor(bounds.height));
      pixelRatio = Math.min(window.devicePixelRatio || 1, 2);
      canvas.width = Math.floor(width * pixelRatio);
      canvas.height = Math.floor(height * pixelRatio);
      canvas.style.width = `${width}px`;
      canvas.style.height = `${height}px`;
      context.setTransform(pixelRatio, 0, 0, pixelRatio, 0, 0);
      initTasks();
    };

    const draw = () => {
      context.clearRect(0, 0, width, height);
      const centerX = width * 0.5;
      const centerY = height * 0.5;
      const radial = context.createRadialGradient(centerX, centerY, 0, centerX, centerY, width * 0.45);
      radial.addColorStop(0, 'rgba(184, 148, 46, 0.03)');
      radial.addColorStop(0.6, 'rgba(184, 148, 46, 0.015)');
      radial.addColorStop(1, 'rgba(0,0,0,0)');
      context.fillStyle = radial;
      context.fillRect(0, 0, width, height);

      for (let ratio = 0.2; ratio < 0.8; ratio += 0.15) {
        context.beginPath();
        context.ellipse(centerX, centerY, width * 0.4 * ratio, height * 0.35 * ratio, 0, 0, Math.PI * 2);
        context.strokeStyle = 'rgba(200, 210, 220, 0.15)';
        context.lineWidth = 0.5;
        context.stroke();
      }

      tasks.forEach((task) => {
        task.phase += task.orbitSpeed;
        const orbitX = Math.cos(task.phase) * task.orbitRadius;
        const orbitY = Math.sin(task.phase * 0.7) * task.orbitRadius * 0.6;
        task.x += (task.targetX + orbitX - task.x) * 0.008;
        task.y += (task.targetY + orbitY - task.y) * 0.008;
        task.pulse = 0.7 + 0.3 * Math.sin(Date.now() * 0.003 + task.phase);
        task.alpha = 0.4 + 0.5 * (0.5 + 0.5 * Math.sin(Date.now() * 0.001 + task.phase * 2));
      });

      for (let i = 0; i < tasks.length; i += 1) {
        for (let j = i + 1; j < tasks.length; j += 1) {
          const first = tasks[i];
          const second = tasks[j];
          const selected = selectedTypeRef.current === 'all' || (first.type === selectedTypeRef.current && second.type === selectedTypeRef.current);
          if (!selected) continue;
          const distance = Math.hypot(first.x - second.x, first.y - second.y);
          const maxDistance = Math.min(width, height) * 0.2;
          if (distance < maxDistance) {
            context.beginPath();
            context.moveTo(first.x, first.y);
            context.lineTo(second.x, second.y);
            context.strokeStyle = `rgba(184, 148, 46, ${0.04 * (1 - distance / maxDistance)})`;
            context.lineWidth = 0.5;
            context.stroke();
          }
        }
      }

      tasks.forEach((task) => {
        const selected = !task.interactive || selectedTypeRef.current === 'all' || selectedTypeRef.current === task.type;
        const size = task.size * task.pulse * 0.8;
        const alpha = (selected ? task.alpha : task.alpha * 0.07) * (task.interactive ? 0.6 : 0.34);
        const glow = context.createRadialGradient(task.x, task.y, 0, task.x, task.y, size * 2.5);
        glow.addColorStop(0, `${task.color}${Math.round(alpha * 180).toString(16).padStart(2, '0')}`);
        glow.addColorStop(0.5, `${task.color}${Math.round(alpha * 50).toString(16).padStart(2, '0')}`);
        glow.addColorStop(1, `${task.color}00`);
        context.fillStyle = glow;
        context.beginPath();
        context.arc(task.x, task.y, size * 2.5, 0, Math.PI * 2);
        context.fill();

        const coreAlpha = Math.min(1, alpha + 0.2);
        context.fillStyle = `${task.color}${Math.round(coreAlpha * 200).toString(16).padStart(2, '0')}`;
        context.shadowColor = `${task.color}33`;
        context.shadowBlur = 16;
        context.beginPath();
        context.arc(task.x, task.y, size * 0.6, 0, Math.PI * 2);
        context.fill();
        context.shadowBlur = 0;
        if (task.interactive && size > 6 && selected) {
          context.fillStyle = 'rgba(26, 35, 50, 0.12)';
          context.font = '7px Inter, sans-serif';
          context.textAlign = 'center';
          context.fillText(TASK_TYPE_META[task.type].label, task.x, task.y + size * 3 + 6);
        }
      });

      const activeCount = tasks.filter((task) => task.interactive && (selectedTypeRef.current === 'all' || task.type === selectedTypeRef.current)).length;
      context.fillStyle = 'rgba(106, 122, 138, 0.22)';
      context.font = '10px Inter, sans-serif';
      context.textAlign = 'center';
      context.fillText(`✦ ${activeCount} 条活动映射 · 环境粒子不计为任务`, centerX, height - 16);

      const legendX = width - 110;
      const legendY = height - 82;
      context.fillStyle = 'rgba(255,255,255,0.6)';
      context.beginPath();
      if (context.roundRect) context.roundRect(legendX, legendY, 98, 68, 8);
      context.fill();
      Object.values(TASK_TYPE_META).forEach((type, index) => {
        const y = legendY + 10 + index * 10;
        context.fillStyle = type.color;
        context.beginPath();
        context.arc(legendX + 10, y, 3.5, 0, Math.PI * 2);
        context.fill();
        context.fillStyle = 'rgba(26, 35, 50, 0.42)';
        context.font = '8px Inter, sans-serif';
        context.textAlign = 'left';
        context.fillText(type.label, legendX + 18, y + 3);
      });
      frameId = window.requestAnimationFrame(draw);
    };

    const getNearestTask = (event) => {
      const bounds = canvas.getBoundingClientRect();
      const mouseX = event.clientX - bounds.left;
      const mouseY = event.clientY - bounds.top;
      let nearest = null;
      let nearestDistance = 48;
      tasks.forEach((task) => {
        const distance = Math.hypot(task.x - mouseX, task.y - mouseY);
        if (task.interactive && distance < nearestDistance) { nearest = task; nearestDistance = distance; }
      });
      return nearest;
    };
    const handleMouseMove = (event) => {
      const nearest = getNearestTask(event);
      canvas.style.cursor = nearest ? 'pointer' : 'crosshair';
      if (nearest) onActiveTypeChange(nearest.type);
    };

    const observer = new ResizeObserver(resize);
    observer.observe(host);
    resize();
    frameId = window.requestAnimationFrame(draw);
    canvas.addEventListener('mousemove', handleMouseMove);
    return () => {
      observer.disconnect();
      window.cancelAnimationFrame(frameId);
      canvas.removeEventListener('mousemove', handleMouseMove);
    };
  }, [history, onActiveTypeChange]);

  return <canvas ref={canvasRef} className="resource-nebula__canvas" aria-label="由实时任务流映射的资源星云" />;
}

export default function ResourceCenter() {
  const [overview, setOverview] = useState({ storage: null, drives: [], apps: [], history: [] });
  const activity = useExecutionActivity(100);
  const [loading, setLoading] = useState(false);
  const [activeSection, setActiveSection] = useState('overview');
  const [activeTaskType, setActiveTaskType] = useState('all');
  const [selectedActivity, setSelectedActivity] = useState(null);
  const [storageRefreshToken, setStorageRefreshToken] = useState(0);

  const refreshOverview = useCallback(async () => {
    setLoading(true);
    const request = async (path) => {
      const response = await fetch(`${API_BASE}${path}`);
      if (!response.ok) throw new Error(`请求失败：${path}`);
      return response.json();
    };

    try {
      const [storageResult, driveResult, appsResult] = await Promise.allSettled([
        request('/storage/summary'),
        request('/file_operations/drives'),
        request('/system/applications'),
      ]);

      setOverview({
        storage: storageResult.status === 'fulfilled' ? storageResult.value.data : null,
        drives: driveResult.status === 'fulfilled' ? (driveResult.value.data || []) : [],
        apps: appsResult.status === 'fulfilled' ? (appsResult.value.data || []) : [],
      });
      setStorageRefreshToken((value) => value + 1);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { refreshOverview(); }, [refreshOverview]);

  const totalFree = overview.drives.reduce((sum, drive) => sum + (Number(drive.free) || 0), 0);
  const taskRows = activity.items.map((item) => ({ ...item, type: getTaskType(item) }));
  const visibleTypeLabel = activeTaskType === 'all' ? '全部任务类型' : TASK_TYPE_META[activeTaskType].label;
  const overviewPanel = (
    <div className="resource-nebula">
      <section className="resource-nebula__scene">
        <ResourceNebulaCanvas history={activity.items.slice(0, 8)} activeType={activeTaskType} onActiveTypeChange={setActiveTaskType} />
        <div className="resource-nebula__tag resource-nebula__tag--free"><strong>{formatBytes(totalFree)}</strong><span>总可用空间</span></div>
        <div className="resource-nebula__tag resource-nebula__tag--apps"><strong>{activity.error ? '—' : activity.running_count ?? '—'}</strong><span>运行中任务</span></div>
        <div className="resource-nebula__tag resource-nebula__tag--audit"><strong>{overview.apps.length}</strong><span>已登记软件</span></div>
        <div className="resource-nebula__tag resource-nebula__tag--security"><strong>{overview.storage?.counts?.active_security_events || 0}</strong><span>待处理安全事件 <em>需关注</em></span></div>
        <div className="resource-nebula__hint">当前高亮：{visibleTypeLabel}。移动到粒子或点击右侧任务流可联动查看类别。</div>
      </section>
      <aside className="resource-nebula__side">
        <section className="resource-nebula-card resource-nebula-card--activity">
          <header><span>执行活动</span><i>{activity.error || activity.unavailable_sources.length ? '更新异常 · 数据可能不完整' : '每 5 秒刷新'}</i></header>
          {taskRows.length ? <div className="resource-nebula__activity-list">{taskRows.slice(0, 7).map(item => <button type="button" key={item.id} className={`resource-nebula__activity-item ${activeTaskType === item.type ? 'is-selected' : ''}`} onClick={() => { setActiveTaskType(item.type); setSelectedActivity(item); }} title={`${item.name}\n${item.operation} ${item.tool}\n${item.message}\n任务：${item.task_id}`}><span><Tag>{activityStatus[item.status] || item.status}</Tag><strong>{item.tool || item.name} · {item.operation}</strong></span><time>{formatTime(item.timestamp)}</time></button>)}</div> : <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={activity.error ? '执行活动暂时无法更新' : '暂无执行活动'} />}
        </section>
        <section className="resource-nebula-card resource-nebula-card--storage">
          <header><span>本地磁盘</span><Button size="small" icon={<ReloadOutlined />} loading={loading} onClick={refreshOverview}>刷新</Button></header>
          {overview.drives.length ? overview.drives.map((drive) => { const usage = drive.total ? Math.round((drive.used / drive.total) * 100) : 0; return <div className="resource-nebula__drive" key={drive.path || drive.name}><div><b>{drive.name || drive.path}</b><small>{formatBytes(drive.free)} 可用 / {formatBytes(drive.total)}</small></div><Progress percent={usage} showInfo={false} strokeColor={usage >= 90 ? '#e87878' : '#c49a33'} trailColor="#edf1f4" /></div>; }) : <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="未读取到可访问磁盘" />}
        </section>
      </aside>
    </div>
  );

  const sections = [
    { key: 'overview', label: '资源概览', description: '本机资源状态总览', icon: <AppstoreOutlined /> },
    { key: 'files', label: '文件与目录', description: '授权范围内的文件操作', icon: <FolderOpenOutlined /> },
    { key: 'software', label: '软件资产', description: '扫描结果与应用白名单', icon: <FileTextOutlined /> },
    { key: 'storage', label: '存储分析与备份', description: '数据生命周期与备份', icon: <DatabaseOutlined /> },
  ];
  const currentSection = sections.find((section) => section.key === activeSection) || sections[0];
  const contentBySection = { overview: overviewPanel, files: <FileManager />, software: <SoftwareLibrary />, storage: <StorageManagement refreshToken={storageRefreshToken} /> };

  return (
    <div className="resource-console">
      <Modal title="执行行为详情" open={Boolean(selectedActivity)} onCancel={() => setSelectedActivity(null)} footer={null}>
        {selectedActivity && <ActivityDetails item={selectedActivity} />}
      </Modal>
      <header className="resource-console__header">
        <div><span>LOCAL RESOURCE HUB</span><h1>资源中心</h1><p>在同一处浏览、核对与管理当前设备中的文件、软件和本地数据。</p></div>
        <Button icon={<ReloadOutlined />} loading={loading} onClick={refreshOverview}>刷新资源状态</Button>
      </header>
      <div className="resource-console__shell">
        <aside className="resource-console__navigation" aria-label="资源中心功能导航">
          <div className="resource-console__navigation-title"><span>资源目录</span><small>4 个管理区域</small></div>
          {sections.map((section) => <button key={section.key} type="button" className={activeSection === section.key ? 'is-active' : ''} onClick={() => setActiveSection(section.key)}><i>{section.icon}</i><span><b>{section.label}</b><small>{section.description}</small></span></button>)}
          <div className="resource-console__navigation-foot"><HddOutlined /><span>所有写入、移动与删除操作均需确认。</span></div>
        </aside>
        <section className="resource-console__content">
          <header className="resource-console__content-head"><div><span>{currentSection.label}</span><small>{currentSection.description}</small></div>{activeSection === 'overview' && <Tag>活动自动刷新 · 资源信息手动刷新</Tag>}</header>
          <div className="resource-console__content-body">{contentBySection[activeSection]}</div>
        </section>
      </div>
    </div>
  );
}
