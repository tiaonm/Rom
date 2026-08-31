/**
 * 独立网络态势分析台。
 * 只展示抓包的包头元数据（协议、地址、端口、大小与时间），不渲染载荷正文。
 */
import React, { useEffect, useMemo, useState } from 'react';
import { Alert, Badge, Button, Card, Col, Empty, Input, InputNumber, Modal, Progress, Row, Select, Space, Statistic, Table, Tabs, Tag, Typography, message } from 'antd';
import { ApiOutlined, DeleteOutlined, EyeOutlined, FullscreenExitOutlined, FullscreenOutlined, PlayCircleOutlined, RadarChartOutlined, ReloadOutlined, StopOutlined, ZoomInOutlined, ZoomOutOutlined } from '@ant-design/icons';

const { Text, Title } = Typography;
const BASE = 'http://localhost:32684/api/v1/security/packet_capture';
const NETWORK_URL = 'http://localhost:32684/api/v1/security/network_monitor';

const formatBytes = (value = 0) => {
  const units = ['B', 'KB', 'MB', 'GB'];
  let amount = Number(value) || 0; let index = 0;
  while (amount >= 1024 && index < units.length - 1) { amount /= 1024; index += 1; }
  return `${amount.toFixed(index ? 1 : 0)} ${units[index]}`;
};

const formatTime = (value) => {
  const date = new Date(Number(value) * 1000);
  return Number.isNaN(date.getTime()) ? '—' : date.toLocaleTimeString('zh-CN', { hour12: false });
};

// Npcap 的原始设备路径很长，只在下拉选项中保留可辨识的编号，避免破坏控制台布局。
const formatInterfaceName = (item) => {
  if (item?.display_name) return item.display_name;
  const rawName = String(item?.name || '本机网络适配器');
  const guid = rawName.match(/\{([0-9A-Fa-f-]{8})/);
  if (rawName.includes('NPF_')) return `Npcap 适配器 · ${guid?.[1] || `#${item.id}`}`;
  return rawName.length > 30 ? `${rawName.slice(0, 30)}…` : rawName;
};

const PacketAnalysis = ({ onOpenSecurity, onOpenSystem }) => {
  const [interfaces, setInterfaces] = useState([]);
  const [interfaceId, setInterfaceId] = useState();
  // 网卡编号会在重装 Npcap、启停虚拟网卡后变化。只有用户明确手动选择后，
  // 才保留该选择；否则每次刷新都使用后端识别出的真实联网推荐网卡。
  const [interfaceManuallySelected, setInterfaceManuallySelected] = useState(false);
  const [duration, setDuration] = useState(30);
  const [captureFilter, setCaptureFilter] = useState('');
  const [status, setStatus] = useState(null);
  const [report, setReport] = useState(null);
  const [history, setHistory] = useState([]);
  const [rawPacket, setRawPacket] = useState(null);
  const [rawFontScale, setRawFontScale] = useState(1);
  const [rawFullscreen, setRawFullscreen] = useState(false);
  const [loading, setLoading] = useState(false);
  const [ready, setReady] = useState(false);
  const [network, setNetwork] = useState(null);
  const [networkLoading, setNetworkLoading] = useState(false);
  const [networkInterface, setNetworkInterface] = useState('all');
  // 当前在流量拓扑中被用户选中的节点；只保留在页面内，不写入任何审计数据。
  const [selectedTopologyNodeId, setSelectedTopologyNodeId] = useState(null);

  const request = async (url, options) => {
    const response = await fetch(url, options);
    const payload = await response.json();
    if (!response.ok || payload.code !== 200) throw new Error(payload.detail || payload.message || '请求失败');
    return payload.data;
  };

  const loadBase = async () => {
    setLoading(true);
    try {
      const [providerData, interfaceData, historyData] = await Promise.all([
        request(`${BASE}/providers`), request(`${BASE}/interfaces`), request(`${BASE}/history`),
      ]);
      setReady(Boolean(providerData?.tshark?.available));
      const nextInterfaces = interfaceData.interfaces || [];
      setInterfaces(nextInterfaces);
      // 后端已按在线实体网卡排序并返回推荐项，避免误选第一个虚拟接口。
      // 同时校验旧编号仍在本次列表中，避免网卡重建后继续把流量抓到错误接口。
      const recommendedId = interfaceData.default_interface_id || nextInterfaces[0]?.id;
      setInterfaceId((current) => {
        const currentStillExists = nextInterfaces.some((item) => item.id === current);
        return interfaceManuallySelected && currentStillExists ? current : recommendedId;
      });
      setHistory(historyData.captures || []);
    } catch (error) { message.error(`无法读取抓包环境：${error.message}`); }
    finally { setLoading(false); }
  };

  // 页面进入时读取一次本机网卡与抓包环境；loadBase 会更新本组件状态，不能直接作为依赖项避免循环请求。
  // eslint-disable-next-line react-hooks/exhaustive-deps
  useEffect(() => { loadBase(); }, []);

  const chooseInterface = (value) => {
    setInterfaceManuallySelected(true);
    setInterfaceId(value);
  };

  const loadNetwork = async () => {
    setNetworkLoading(true);
    try { setNetwork(await request(`${NETWORK_URL}?interface=${encodeURIComponent(networkInterface)}`)); }
    catch (error) { message.error(`无法读取网络态势：${error.message}`); }
    finally { setNetworkLoading(false); }
  };

  // The network view is lightweight metadata only and refreshes independently
  // from packet capture sessions.
  // eslint-disable-next-line react-hooks/exhaustive-deps
  useEffect(() => {
    loadNetwork();
    const timer = window.setInterval(loadNetwork, 30000);
    return () => window.clearInterval(timer);
  }, [networkInterface]);

  // 仅在抓包会话状态变化时重建轮询器，完成时同步刷新历史档案。
  // eslint-disable-next-line react-hooks/exhaustive-deps
  useEffect(() => {
    if (!status?.capture_id || !status.running) return undefined;
    const timer = window.setInterval(async () => {
      try {
        const next = await request(`${BASE}/${status.capture_id}`);
        setStatus(next);
        if (!next.running) {
          await loadBase();
          // 新版拓扑只读取报告数据；在采集结束后自动分析，避免用户看到已完成
          // 但拓扑仍为空的假象。分析仅读取本地 pcapng 的元数据。
          const filename = String(next.path || '').split(/[\\/]/).pop();
          const reference = filename ? `?filename=${encodeURIComponent(filename)}` : '';
          const generatedReport = await request(`${BASE}/${next.capture_id}/report${reference}`);
          setReport(generatedReport);
          const frameCount = Number(generatedReport?.summary?.total_frames || 0);
          if (frameCount) {
            message.success(`抓包完成，已载入 ${frameCount} 帧网络元数据`);
          } else {
            message.warning('抓包已完成，但未捕获到业务流量。请优先选择 WLAN（推荐）并在抓包期间访问网页后重试。');
          }
        }
      } catch (error) { message.error(error.message); }
    }, 1500);
    return () => window.clearInterval(timer);
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [status?.capture_id, status?.running]);

  const startCapture = async () => {
    if (!interfaceId) { message.warning('请先选择需要抓包的网卡'); return; }
    setLoading(true);
    try {
      const data = await request(`${BASE}/start`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ interface_id: interfaceId, duration_seconds: duration, capture_filter: captureFilter }) });
      setStatus({ ...data, running: true }); setReport(null);
      message.success('抓包任务已启动');
    } catch (error) { message.error(`启动抓包失败：${error.message}`); }
    finally { setLoading(false); }
  };

  const refreshStatus = async () => {
    if (!status?.capture_id) return;
    try { setStatus(await request(`${BASE}/${status.capture_id}`)); } catch (error) { message.error(error.message); }
  };

  const cancelCapture = () => {
    if (!status?.capture_id || !status.running) return;
    Modal.confirm({
      title: '停止当前抓包？',
      content: '将停止 TShark 采集，但会保留已经写入的本地 pcapng 文件，之后仍可生成分析报告。',
      okText: '停止并保留文件', okButtonProps: { danger: true }, cancelText: '继续抓包',
      onOk: async () => {
        setLoading(true);
        try {
          const next = await request(`${BASE}/${status.capture_id}/cancel`, { method: 'POST' });
          setStatus(next);
          message.success('抓包已停止，已保留当前文件');
          await loadBase();
        } catch (error) { message.error(`停止抓包失败：${error.message}`); }
        finally { setLoading(false); }
      },
    });
  };

  const createReport = async () => {
    if (!status?.capture_id) return;
    setLoading(true);
    try {
      const filename = String(status.path || '').split(/[\\/]/).pop();
      const historyReference = filename ? `?filename=${encodeURIComponent(filename)}` : '';
      setReport(await request(`${BASE}/${status.capture_id}/report${historyReference}`));
      message.success('网络态势报告已生成');
    }
    catch (error) { message.error(`报告生成失败：${error.message}`); }
    finally { setLoading(false); }
  };

  const openHistoryCapture = async (record) => {
    setLoading(true);
    try {
      // 历史记录没有内存会话 ID 时使用一个占位 ID，后端根据 filename 安全解析本地 pcapng。
      const captureId = record.capture_id || `history-${record.filename}`;
      const nextStatus = { capture_id: captureId, running: false, path: record.filename, size: record.size, duration: record.duration || 0 };
      setStatus(nextStatus);
      setReport(await request(`${BASE}/${captureId}/report?filename=${encodeURIComponent(record.filename)}`));
      message.success(`已重新载入 ${record.filename}`);
    } catch (error) { message.error(`读取历史抓包失败：${error.message}`); }
    finally { setLoading(false); }
  };

  const deleteCapture = (record) => Modal.confirm({
    title: '删除抓包文件？', content: `将永久删除 ${record.filename}，该操作不可恢复。`, okText: '删除', okButtonProps: { danger: true }, cancelText: '取消',
    onOk: async () => {
      try {
        await request(`${BASE}/history/${encodeURIComponent(record.filename)}`, { method: 'DELETE' });
        message.success('抓包文件已删除'); await loadBase();
      } catch (error) { message.error(error.message); }
    },
  });

  const viewRawPacket = (packet) => {
    if (!status?.capture_id) { message.warning('请先在当前会话中完成抓包并生成报告'); return; }
    Modal.confirm({
      title: `查看第 ${packet.number} 号包的原始帧？`,
      width: 520,
      content: '原始帧可能包含网页内容、账号标识、Cookie 或局域网设备信息。内容只在当前浏览器临时展示，不写入审计数据库。',
      okText: '仅本机查看', cancelText: '取消',
      onOk: async () => {
        setLoading(true);
        try {
          const filename = String(status.path || '').split(/[\\/]/).pop();
          const historyReference = filename ? `?filename=${encodeURIComponent(filename)}` : '';
          const data = await request(`${BASE}/${status.capture_id}/packet/${packet.number}/raw${historyReference}`);
          setRawFontScale(1);
          setRawFullscreen(false);
          setRawPacket({ ...data, packet });
        } catch (error) { message.error(`读取原始帧失败：${error.message}`); }
        finally { setLoading(false); }
      },
    });
  };

  const maxProtocol = Math.max(1, ...(report?.protocols || []).map((item) => item.frames));
  const trendMax = Math.max(1, ...(network?.trend || []).flatMap((point) => [point.upload_rate, point.download_rate]));
  // 兼容旧抓包报告：若没有聚合会话，则由已解析的帧样本临时聚合，确保拓扑随抓包结果联动。
  const fallbackFlows = useMemo(() => {
    const grouped = new Map();
    (report?.packet_samples || []).forEach((packet) => {
      const sourceIp = packet.source_ip || '-';
      const targetIp = packet.destination_ip || '-';
      const sourcePort = packet.source_port || '-';
      const targetPort = packet.destination_port || '-';
      if (sourceIp === '-' && targetIp === '-') return;
      const transport = packet.layers?.transport || packet.transport || 'IP';
      const key = `${sourceIp}-${sourcePort}-${targetIp}-${targetPort}-${transport}`;
      const current = grouped.get(key) || { source_ip: sourceIp, source_port: sourcePort, destination_ip: targetIp, destination_port: targetPort, transport, bytes: 0, frames: 0 };
      current.bytes += Number(packet.length || packet.bytes || 0);
      current.frames += 1;
      grouped.set(key, current);
    });
    return [...grouped.values()].sort((a, b) => b.bytes - a.bytes || b.frames - a.frames);
  }, [report]);
  // 拓扑及实时会话优先使用当前抓包分析结果；尚未抓包时不虚构网络端点。
  const liveSessions = useMemo(() => ((report?.top_flows?.length ? report.top_flows : fallbackFlows) || []).slice(0, 7).map((flow, index) => ({
    id: `${flow.source_ip}-${flow.source_port}-${flow.destination_ip}-${flow.destination_port}-${index}`,
    source: `${flow.source_ip || '—'}${flow.source_port ? `:${flow.source_port}` : ''}`,
    target: `${flow.destination_ip || '—'}${flow.destination_port ? `:${flow.destination_port}` : ''}`,
    targetIp: flow.destination_ip || '未知端点',
    protocol: String(flow.transport || 'IP').toUpperCase(),
    bytes: Number(flow.bytes || 0),
    frames: Number(flow.frames || 0),
  })), [report, fallbackFlows]);
  const selectedTopologyNode = useMemo(() => {
    if (!selectedTopologyNodeId) return null;
    if (selectedTopologyNodeId === 'local') {
      const protocols = [...new Set(liveSessions.map((item) => item.protocol))];
      return {
        type: '本机节点', label: '本机',
        summary: `已关联 ${liveSessions.length} 条当前抓包会话`,
        protocols: protocols.join(' · ') || '等待抓包数据',
        frames: liveSessions.reduce((total, item) => total + item.frames, 0),
        bytes: liveSessions.reduce((total, item) => total + item.bytes, 0),
      };
    }
    const current = liveSessions.find((item) => item.id === selectedTopologyNodeId);
    if (!current) return null;
    const related = liveSessions.filter((item) => item.targetIp === current.targetIp);
    return {
      type: '远端节点', label: current.targetIp, summary: `${current.source} → ${current.target}`,
      protocols: [...new Set(related.map((item) => item.protocol))].join(' · '),
      frames: related.reduce((total, item) => total + item.frames, 0),
      bytes: related.reduce((total, item) => total + item.bytes, 0),
    };
  }, [selectedTopologyNodeId, liveSessions]);
  useEffect(() => {
    if (selectedTopologyNodeId && selectedTopologyNodeId !== 'local' && !liveSessions.some((item) => item.id === selectedTopologyNodeId)) setSelectedTopologyNodeId(null);
  }, [liveSessions, selectedTopologyNodeId]);
  const topologyPositions = [
    [20, 25], [53, 14], [76, 31], [83, 57], [67, 80], [34, 83], [13, 54],
  ];
  const captureReady = Boolean(ready && interfaceId);
  return <div className="packet-lab">
    <section className="network-topology-console" aria-label="网络态势分析">
      <nav className="network-topology-console__tabs" aria-label="安全与监控页面切换">
        <button type="button" onClick={onOpenSecurity}>安全雷达</button><button type="button" className="is-active">网络态势</button><button type="button" onClick={onOpenSystem}>系统监控</button>
      </nav>
      <div className="network-topology-console__layout">
        <section className="topology-map-card">
          <header><b>流量拓扑 · 实时交互</b><span>节点 <em>{Math.max(1, liveSessions.length + 1)}</em>　连接 <em>{liveSessions.length}</em>　活跃 <strong>{network?.active_connections ?? 0}</strong></span></header>
          <div className="topology-map-card__canvas">
            <svg viewBox="0 0 100 100" role="img" aria-label="本机与远程端点的实时流量拓扑">
              <defs><filter id="topologyGlow"><feGaussianBlur stdDeviation="1.1" result="blur" /><feMerge><feMergeNode in="blur" /><feMergeNode in="SourceGraphic" /></feMerge></filter></defs>
              {liveSessions.map((item, index) => { const position = topologyPositions[index]; const selected = selectedTopologyNodeId === item.id; return <g key={item.id} className={`topology-node-hit${selected ? ' is-selected' : ''}`} role="button" tabIndex="0" aria-label={`查看节点 ${item.targetIp} 的详情`} onClick={() => setSelectedTopologyNodeId(item.id)} onKeyDown={(event) => { if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); setSelectedTopologyNodeId(item.id); } }}><line x1="50" y1="54" x2={position[0]} y2={position[1]} className={`topology-link topology-link--${item.protocol.toLowerCase()}`} /><circle cx={position[0]} cy={position[1]} r="2.15" className={`topology-node topology-node--${item.protocol.toLowerCase()}`} /><text x={position[0]} y={position[1] - 3.5} textAnchor="middle">{item.targetIp}</text><text x={position[0]} y={position[1] + .8} className="topology-node__frames" textAnchor="middle">{item.frames}</text></g>; })}
              <g className={`topology-node-hit topology-node-hit--local${selectedTopologyNodeId === 'local' ? ' is-selected' : ''}`} role="button" tabIndex="0" aria-label="查看本机节点详情" onClick={() => setSelectedTopologyNodeId('local')} onKeyDown={(event) => { if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); setSelectedTopologyNodeId('local'); } }}><circle cx="50" cy="54" r="4.2" className="topology-local" filter="url(#topologyGlow)" /><text x="50" y="60.5" className="topology-local__label" textAnchor="middle">本机</text></g>
            </svg>
            {!liveSessions.length && <div className="topology-map-card__empty">完成一次抓包并分析后，将在这里展示真实的源/目标 IP、端口、协议与通信关系。</div>}
            {selectedTopologyNode && <div className="topology-node-detail" role="status"><button type="button" aria-label="关闭节点详情" onClick={() => setSelectedTopologyNodeId(null)}>×</button><span>{selectedTopologyNode.type}</span><b>{selectedTopologyNode.label}</b><small>{selectedTopologyNode.summary}</small><div><em>{selectedTopologyNode.protocols}</em><i>{selectedTopologyNode.frames} 帧 · {formatBytes(selectedTopologyNode.bytes)}</i></div></div>}
          </div>
        </section>
        <aside className="topology-side-panel">
          <section className="topology-kpis"><div><span>连接</span><b>{network?.active_connections ?? 0}</b></div><div><span>上行</span><b className="is-gold">{formatBytes(network?.upload_rate)}/s</b></div><div><span>下行</span><b className="is-green">{formatBytes(network?.download_rate)}/s</b></div><div><span>异常</span><b className="is-danger">{network?.alerts?.length || 0}</b></div></section>
          <section className="topology-session-card"><header><b>实时会话</b><span>{liveSessions.length ? '当前抓包分析结果' : '等待抓包数据'}</span></header><div className="topology-session-list">{liveSessions.length ? liveSessions.map((item) => <div className="topology-session-row" key={item.id}><code>{item.source}</code><code>{item.target}</code><Tag className={`topology-protocol topology-protocol--${item.protocol.toLowerCase()}`}>{item.protocol}</Tag><i className="is-active" /><small>{formatBytes(item.bytes)}</small></div>) : <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无可展示的会话" />}</div></section>
          <div className="topology-mini-grid">
            <section className="topology-mini-card topology-capture-mini"><header><b>采集控制台</b><Button type="text" size="small" icon={<ReloadOutlined />} onClick={loadBase} loading={loading}>刷新</Button></header><div className="topology-capture-fields"><div className="topology-capture-field"><label>监听网卡</label><Select size="small" loading={loading} value={interfaceId} onChange={chooseInterface} options={interfaces.map((item) => ({ value: item.id, label: `${item.id}. ${formatInterfaceName(item)}` }))} /></div><div className="topology-capture-field topology-capture-field--duration"><label>采集时长</label><InputNumber size="small" value={duration} min={5} max={300} onChange={setDuration} addonAfter="秒" /></div><div className="topology-capture-field topology-capture-field--filter"><label>BPF 过滤器（可选）</label><Input size="small" value={captureFilter} onChange={(event) => setCaptureFilter(event.target.value)} placeholder="例如 tcp port 443、dns 或 host 1.1.1.1" /></div></div><div className="topology-capture-actions">{status?.running ? <Button danger size="small" icon={<StopOutlined />} onClick={cancelCapture} loading={loading}>停止</Button> : <Button type="primary" size="small" icon={<PlayCircleOutlined />} disabled={!captureReady} onClick={startCapture} loading={loading}>开始抓包</Button>}<Badge status={status?.running ? 'processing' : ready ? 'success' : 'error'} text={status?.running ? '采集中' : ready ? '就绪' : '引擎不可用'} /></div></section>
            <section className="topology-mini-card topology-archive-mini"><header><b>抓包档案</b><Button type="text" size="small" icon={<ReloadOutlined />} onClick={loadBase}>刷新</Button></header><div className="topology-archive-list">{history.slice(0, 3).map((item) => <div key={item.filename}><span title={item.filename}>{item.filename}</span><small>{formatBytes(item.size)}</small><Tag color={item.running ? 'processing' : 'success'}>{item.running ? '采集' : '完成'}</Tag><Button type="link" size="small" disabled={item.running} onClick={() => openHistoryCapture(item)}>分析</Button><Button danger type="text" size="small" disabled={item.running} icon={<DeleteOutlined />} onClick={() => deleteCapture(item)} /></div>) || <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无档案" />}</div></section>
          </div>
        </aside>
      </div>
    </section>
    <section className="network-overview">
      <header className="network-overview__header"><div><span>安全与监控 / 网络态势</span><h2>网络态势分析</h2></div><Space><Select value={networkInterface} style={{ width: 160 }} onChange={setNetworkInterface} options={[{ value: 'all', label: '全部网卡' }, ...(network?.interfaces || []).map((item) => ({ value: item.name, label: item.name }))]} /><Button icon={<ReloadOutlined />} onClick={loadNetwork} loading={networkLoading}>刷新网络数据</Button></Space></header>
      <div className="network-overview__stats"><div><b>{network?.active_connections ?? 0}</b><span>活动连接</span></div><div><b>{formatBytes(network?.upload_rate)}/s</b><span>当前上行</span></div><div><b>{formatBytes(network?.download_rate)}/s</b><span>当前下行</span></div><div><b>{network?.alerts?.length || 0}</b><span>异常提示</span></div></div>
      <div className="network-overview__grid"><section><div className="network-overview__head"><h3>最近 15 分钟流量趋势</h3><small>每 30 秒自动更新</small></div><div className="network-overview__trend">{(network?.trend || []).map((point, index) => <div key={`${point.timestamp}-${index}`} title={`上行 ${formatBytes(point.upload_rate)}/s，下行 ${formatBytes(point.download_rate)}/s`}><i style={{ height: `${Math.max(3, (point.upload_rate / trendMax) * 100)}%` }} /><b style={{ height: `${Math.max(3, (point.download_rate / trendMax) * 100)}%` }} /></div>)}</div><div className="network-overview__legend"><span>上行</span><span>下行</span></div></section><aside><div className="network-overview__head"><h3>异常外联提示</h3><small>{network?.alerts?.length || 0} 条</small></div>{network?.alerts?.length ? network.alerts.slice(0, 3).map((item) => <div className="network-overview__alert" key={`${item.rule}-${item.message}`}><b>{item.rule}</b><span>{item.message}</span></div>) : <div className="network-overview__quiet">当前未发现需要关注的连接规则。</div>}</aside></div>
      <div className="network-overview__connections"><div className="network-overview__head"><h3>连接最多的进程</h3><small>当前网络快照</small></div>{(network?.top_processes || []).slice(0, 4).map((item) => <div key={item.process}><span>{item.process}</span><b>{item.connections} 个连接</b></div>)}</div>
    </section>
    <section className="packet-lab__hero">
      <div className="packet-lab__hero-copy">
        <Badge status={ready ? 'processing' : 'error'} text={ready ? 'NPcap / TShark 分析引擎在线' : '抓包引擎不可用'} />
        <Title level={2}>网络态势分析台</Title>
        <Text>从链路层到应用层，按会话流、IP 地址、端口和协议栈还原本机网络活动。</Text>
      </div>
      <div className="packet-lab__radar"><RadarChartOutlined /><span>PACKET<br />INTELLIGENCE</span></div>
    </section>

    <Card className="packet-command" bordered={false}>
      <div className="packet-command__title"><ApiOutlined /> 采集控制台 <Text type="secondary">仅采集你拥有或已授权网络的包头元数据</Text></div>
      <div className="packet-command__controls">
        <div><Text type="secondary">监听网卡</Text><Select loading={loading} value={interfaceId} onChange={chooseInterface} options={interfaces.map((item) => ({ value: item.id, label: `${item.id}. ${formatInterfaceName(item)}`, title: item.name }))} /></div>
        <div><Text type="secondary">采集时间</Text><div className="packet-duration"><InputNumber value={duration} min={5} max={300} onChange={setDuration} /><span>秒</span></div></div>
        <div className="packet-command__filter"><Text type="secondary">可选 BPF 过滤器</Text><Input value={captureFilter} onChange={(event) => setCaptureFilter(event.target.value)} placeholder="例如 tcp port 443、dns 或 host 1.1.1.1" /></div>
        <Space className="packet-command__actions"><Button icon={<ReloadOutlined />} onClick={loadBase} loading={loading}>刷新环境</Button><Button type="primary" icon={<PlayCircleOutlined />} disabled={!ready || status?.running} onClick={startCapture} loading={loading}>{status?.running ? '正在采集' : '开始抓包'}</Button></Space>
      </div>
      {status && <div className="packet-command__status">
        <Badge status={status.running ? 'processing' : status.cancelled ? 'warning' : status.runtime_task?.status === 'failed' ? 'error' : 'success'} text={status.running ? '采集中' : status.cancelled ? '已停止并保留文件' : status.runtime_task?.status === 'failed' ? '采集失败' : '采集完成'} />
        <span>任务 {status.runtime_task?.status || '已创建'}</span><span>文件 {formatBytes(status.size)}</span><span>时长 {status.duration || duration} 秒</span>
        <Button size="small" onClick={refreshStatus}>刷新状态</Button>
        {status.running && <Button danger size="small" icon={<StopOutlined />} onClick={cancelCapture} loading={loading}>停止抓包</Button>}
        {!status.running && <Button type="primary" size="small" onClick={createReport} loading={loading}>生成态势报告</Button>}
      </div>}
    </Card>

    {!report && <Card className="packet-lab__empty" bordered={false}><Empty description="完成一次抓包后，这里将呈现通信拓扑、协议分层、风险提示和包级元数据" /></Card>}
    {report && <>
      <Alert className="packet-lab__notice" type="info" showIcon message={report.notice} />
      <Row gutter={[16, 16]} className="packet-kpis">
        <Col xs={12} lg={6}><Card bordered={false}><Statistic title="采集数据包" value={report.summary?.total_frames || 0} suffix="帧" /></Card></Col>
        <Col xs={12} lg={6}><Card bordered={false}><Statistic title="网络元数据" value={formatBytes(report.summary?.total_bytes)} /></Card></Col>
        <Col xs={12} lg={6}><Card bordered={false}><Statistic title="外部通信 IP" value={report.summary?.unique_endpoints || 0} suffix="个" /></Card></Col>
        <Col xs={12} lg={6}><Card bordered={false}><Statistic title="可见域名" value={report.summary?.domain_count || 0} suffix="个" /></Card></Col>
      </Row>

      <Row gutter={[16, 16]}>
        <Col xs={24} xl={15}><Card className="packet-panel" title="通信流向 · 主会话" bordered={false} extra={<Tag color="cyan">SOURCE → DESTINATION</Tag>}>
          <div className="flow-map">{(report.top_flows || []).slice(0, 7).map((flow, index) => <div className="flow-map__row" key={`${flow.source_ip}-${flow.source_port}-${index}`}>
            <div className="flow-map__node"><Text code>{flow.source_ip}</Text><small>源端口 {flow.source_port}</small></div>
            <div className="flow-map__line"><span>{flow.transport}</span><i /><b>{formatBytes(flow.bytes)} · {flow.frames} 帧</b></div>
            <div className="flow-map__node flow-map__node--target"><Text code>{flow.destination_ip}</Text><small>目标端口 {flow.destination_port}</small></div>
          </div>) || <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="未识别到包含 IP 的通信会话" />}</div>
        </Card></Col>
        <Col xs={24} xl={9}><Card className="packet-panel" title="四层协议矩阵" bordered={false}>
          <div className="layer-matrix">{(report.four_layer_summary || []).map((layer) => <div className="layer-matrix__item" key={layer.layer}><span>{layer.layer}</span><div>{(layer.items || []).map((item) => <Tag key={item.protocol}>{item.protocol}<b>{item.frames}</b></Tag>)}</div></div>)}</div>
        </Card></Col>
      </Row>

      <Row gutter={[16, 16]} className="packet-analysis-row">
        <Col xs={24} xl={11}><Card className="packet-panel" title="协议活跃度" bordered={false}>{(report.protocols || []).map((item) => <div className="protocol-meter" key={item.protocol}><span><b>{item.protocol}</b><small>{item.chinese}</small></span><Progress percent={Math.round((item.frames / maxProtocol) * 100)} showInfo={false} strokeColor={{ '0%': '#3ee8ff', '100%': '#4169ff' }} /><em>{item.frames} 帧</em></div>)}</Card></Col>
        <Col xs={24} xl={13}><Card className="packet-panel" title="远程端点与常用端口" bordered={false}><Table size="small" pagination={{ pageSize: 5 }} rowKey="remote_ip" dataSource={report.top_endpoints || []} columns={[
          { title: '远程 IP', dataIndex: 'remote_ip', render: (value) => <Text code>{value}</Text> }, { title: '方向', dataIndex: 'directions' }, { title: '流量', dataIndex: 'bytes', render: formatBytes }, { title: '帧数', dataIndex: 'frames' },
        ]} /></Card></Col>
      </Row>

      <Card className="packet-panel packet-panel--table" title="包级元数据 · 可追溯细节" bordered={false} extra={<Text type="secondary">不含报文正文</Text>}>
          <Table className="packet-metadata-table" size="small" rowKey={(item) => `${item.number}-${item.timestamp}`} pagination={{ pageSize: 10, showSizeChanger: false }} scroll={{ x: 1280 }} dataSource={report.packet_samples || []} columns={[
            { title: '#', dataIndex: 'number', width: 60 }, { title: '时间', dataIndex: 'timestamp', width: 110, render: formatTime },
            { title: '源 IP:端口', width: 240, render: (_, item) => <Text className="packet-metadata-table__address" code title={`${item.source_ip || '—'}:${item.source_port || '—'}`}>{item.source_ip || '—'}:{item.source_port || '—'}</Text> }, { title: '目标 IP:端口', width: 240, render: (_, item) => <Text className="packet-metadata-table__address" code title={`${item.destination_ip || '—'}:${item.destination_port || '—'}`}>{item.destination_ip || '—'}:{item.destination_port || '—'}</Text> },
          { title: '协议层级', width: 300, render: (_, item) => <Space size={[2, 2]} wrap><Tag>{item.layers?.link}</Tag><Tag color="cyan">{item.layers?.network}</Tag><Tag color="blue">{item.layers?.transport}</Tag><Tag color="purple">{item.layers?.application}</Tag></Space> }, { title: '大小', dataIndex: 'bytes', render: formatBytes, width: 90 },
          { title: '详情', width: 104, render: (_, item) => <Button type="link" size="small" icon={<EyeOutlined />} onClick={() => viewRawPacket(item)}>原始帧</Button> },
        ]} />
      </Card>
    </>}

    <Card className="packet-history" title="本地抓包档案" bordered={false} extra={<Button type="text" icon={<ReloadOutlined />} onClick={loadBase}>刷新</Button>}>
      <Table size="small" rowKey="filename" pagination={{ pageSize: 4 }} dataSource={history} locale={{ emptyText: '暂无可管理的本地抓包文件' }} columns={[
        { title: '文件', dataIndex: 'filename', ellipsis: true }, { title: '大小', dataIndex: 'size', render: formatBytes, width: 110 }, { title: '状态', dataIndex: 'running', width: 100, render: (value) => <Tag color={value ? 'processing' : 'default'}>{value ? '采集中' : '已完成'}</Tag> },
        { title: '操作', width: 180, render: (_, item) => <Space size={2}><Button type="link" disabled={item.running} icon={<RadarChartOutlined />} onClick={() => openHistoryCapture(item)}>分析</Button><Button danger type="text" disabled={item.running} icon={<DeleteOutlined />} onClick={() => deleteCapture(item)}>删除</Button></Space> },
      ]} />
    </Card>
    <Modal className={`packet-raw-modal${rawFullscreen ? ' packet-raw-modal--fullscreen' : ''}`} title={`第 ${rawPacket?.packet_number || ''} 号包 · 原始帧分析`} open={Boolean(rawPacket)} onCancel={() => setRawPacket(null)} width={rawFullscreen ? 'calc(100vw - 32px)' : 1100} style={{ top: rawFullscreen ? 16 : 100 }} footer={<Space wrap>
      <Button icon={<ZoomOutOutlined />} disabled={rawFontScale <= 0.75} onClick={() => setRawFontScale((value) => Math.max(0.75, Number((value - 0.1).toFixed(2))))}>缩小</Button>
      <Button icon={<ReloadOutlined />} onClick={() => setRawFontScale(1)}>重置</Button>
      <Button icon={<ZoomInOutlined />} disabled={rawFontScale >= 1.7} onClick={() => setRawFontScale((value) => Math.min(1.7, Number((value + 0.1).toFixed(2))))}>放大</Button>
      <Button icon={rawFullscreen ? <FullscreenExitOutlined /> : <FullscreenOutlined />} onClick={() => setRawFullscreen((value) => !value)}>{rawFullscreen ? '退出全屏' : '全屏查看'}</Button>
      <Button type="primary" onClick={() => setRawPacket(null)}>关闭并清除显示</Button>
    </Space>}>
      <Alert type="warning" showIcon message={rawPacket?.notice} style={{ marginBottom: 14 }} />
      {rawPacket?.truncated && <Alert type="info" showIcon message="该帧展示内容过长，页面仅显示前 180,000 个字符。原始 pcapng 文件未被修改。" style={{ marginBottom: 14 }} />}
      <section className="raw-frame-overview" aria-label="当前数据包概览">
        <div><small>源端点</small><Text code>{rawPacket?.packet?.source_ip}:{rawPacket?.packet?.source_port}</Text></div>
        <span className="raw-frame-overview__arrow">→</span>
        <div><small>目标端点</small><Text code>{rawPacket?.packet?.destination_ip}:{rawPacket?.packet?.destination_port}</Text></div>
        <div><small>帧大小</small><b>{formatBytes(rawPacket?.packet?.bytes)}</b></div>
        <div className="raw-frame-overview__layers"><small>协议栈</small><Space size={[3, 3]} wrap>{Object.values(rawPacket?.packet?.layers || {}).map((layer) => <Tag key={layer}>{layer}</Tag>)}</Space></div>
      </section>
      <Tabs defaultActiveKey="localized" items={[
        {
          key: 'localized', label: '中文字段解读',
          children: <><Alert type="info" showIcon message={rawPacket?.translation_notice} style={{ marginBottom: 14 }} /><pre className="raw-frame" style={{ fontSize: `${Math.round(12 * rawFontScale)}px` }}>{rawPacket?.localized_text || rawPacket?.raw_text}</pre></>,
        },
        { key: 'original', label: '原始英文 / 十六进制', children: <pre className="raw-frame" style={{ fontSize: `${Math.round(12 * rawFontScale)}px` }}>{rawPacket?.raw_text}</pre> },
      ]} />
    </Modal>
  </div>;
};

export default PacketAnalysis;
