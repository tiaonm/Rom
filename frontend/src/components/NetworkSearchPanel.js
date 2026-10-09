import React, { useEffect, useState } from 'react';
import { Alert, Button, Checkbox, Input, List, Modal, Select, Space, Tag, message } from 'antd';

const API = 'http://localhost:32684/api/v2';
async function request(path, body) {
  const response = await fetch(API + path, body === undefined ? {} : {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  });
  const payload = await response.json();
  if (!response.ok) throw new Error(typeof payload.detail === 'string' ? payload.detail : payload.message || '请求失败');
  return payload.data;
}

export default function NetworkSearchPanel({ open, onClose, initialQuery = '', onPermissionChange }) {
  const [provider, setProvider] = useState('bing');
  const [query, setQuery] = useState('');
  const [permission, setPermission] = useState(null);
  const [consent, setConsent] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [result, setResult] = useState(null);
  const [now, setNow] = useState(Date.now());
  const updatePermission = value => { setPermission(value); onPermissionChange?.(value.granted); };
  useEffect(() => {
    if (!open) return;
    setQuery(initialQuery); setConsent(false); setError(''); setResult(null);
    let closed = false;
    request('/permissions/network_search').then(value => {
      if (!closed) { updatePermission(value); if (value.provider) setProvider(value.provider); }
    }).catch(e => { if (!closed) setError(e.message); });
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => { closed = true; clearInterval(timer); };
  }, [open, initialQuery]);
  const granted = permission?.granted && permission.provider === provider && permission.expires_at * 1000 > now;
  const run = async action => {
    setBusy(true); setError('');
    try { await action(); } catch (e) { setError(e.message); } finally { setBusy(false); }
  };
  const grant = () => run(async () => updatePermission(await request('/permissions/network_search/grant', { provider, confirmed: consent })));
  const revoke = () => run(async () => { updatePermission(await request('/permissions/network_search/revoke', {})); setConsent(false); });
  const search = () => run(async () => {
    setResult(null);
    const value = await request('/network/search', { query: query.trim(), provider, confirmed: consent,
      request_id: crypto.randomUUID().replaceAll('-', '') });
    setResult(value);
    if (value.status === 'failed') message.error('搜索失败，已记录原因；未复用旧结果');
  });
  return <Modal title="授权联网与公开搜索" open={open} onCancel={onClose} footer={null} width={760}>
    <Alert type="info" showIcon message="本项目独立执行的 V2 搜索工具"
      description="仅把下方关键词发送到你选择的公开新闻搜索服务。不发送聊天全文、文件、密钥；不调用模型或启动外部软件，不会给编程沙箱开放网络。授权 15 分钟有效，后端重启即失效。" />
    <label style={{ display: 'block', marginTop: 16 }}>搜索服务
      <Select aria-label="搜索服务" value={provider} disabled={busy} style={{ width: '100%' }}
        onChange={value => { setProvider(value); setConsent(false); setResult(null); }}
        options={[{ value: 'bing', label: 'Bing 新闻（bing.com）' }, { value: 'google', label: 'Google 新闻（news.google.com）' }]} />
    </label>
    <label style={{ display: 'block', margin: '16px 0' }}>公开搜索关键词
      <Input aria-label="公开搜索关键词" maxLength={300} value={query} disabled={busy}
        onChange={e => { setQuery(e.target.value); setConsent(false); setResult(null); }} placeholder="只输入希望外发检索的关键词" />
    </label>
    <Checkbox checked={consent} disabled={busy} onChange={e => setConsent(e.target.checked)}>我确认搜索服务和关键词，允许公开联网检索</Checkbox>
    <Space wrap style={{ margin: '16px 0', display: 'flex' }}>
      <Tag color={granted ? 'green' : 'default'}>{granted ? '公开搜索已授权' : '未授权或已过期'}</Tag>
      <Button onClick={grant} disabled={busy || !consent || granted}>授权联网（仅公开搜索）</Button>
      <Button onClick={revoke} disabled={busy || !permission?.granted}>撤销授权</Button>
      <Button type="primary" aria-label="确认关键词并搜索" onClick={search} loading={busy} disabled={!granted || !consent || !query.trim()}>确认关键词并搜索</Button>
    </Space>
    {error && <Alert type="error" showIcon message={error} />}
    {result && <><Alert type={result.status === 'failed' ? 'error' : 'info'} showIcon message={result.message}
      description={`任务 ${result.task_id} · 工具 ${result.tool} · ${result.status}`} />
      <List dataSource={result.items} locale={{ emptyText: result.status === 'failed' ? '本次搜索失败' : '本次未检索到结果' }}
        renderItem={item => <List.Item><List.Item.Meta title={<a href={item.link} target="_blank" rel="noopener noreferrer">{item.title}</a>}
          description={`${item.source} · ${item.published}`} /></List.Item>} />
      <p>结果来自搜索源，不是模型编写或事实核验结论。资源中心与自动化记录会显示本次工具调用。</p></>}
  </Modal>;
}
