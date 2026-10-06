// 专用开发验收页面：只重定向到明确指定的 loopback 测试后端，不使用真实业务数据库。
import React, { useState } from 'react';
import { createRoot } from 'react-dom/client';
import TrustedOrchestrationSection from './components/TrustedOrchestrationSection';

const query = new URLSearchParams(location.search);
const port = Number(query.get('port'));
if (!Number.isInteger(port) || port < 1024 || port > 65535) throw new Error('必须指定临时测试后端端口');
const base = `http://127.0.0.1:${port}`;
const originalFetch = window.fetch.bind(window);
const authResponse = await originalFetch(`${base}/api/v2/auth/bootstrap`);
const { data: auth } = await authResponse.json();
window.fetch = (url, options = {}) => {
  const rewritten = String(url).replace(/^http:\/\/(localhost|127\.0\.0\.1):32684/, base);
  if (!rewritten.startsWith(`${base}/`)) return originalFetch(url, options);
  return originalFetch(rewritten, { ...options, headers: { ...options.headers,
    'X-Local-Control-Token': auth.token, 'X-Local-Control-Session': auth.session_id } });
};
function Fixture() {
  const [taskId, setTaskId] = useState(query.get('task'));
  return <main style={{ maxWidth: 520, margin: '24px auto', fontFamily: 'sans-serif' }}>
    <h2>PDF 整理隔离验收</h2><p>此页只使用临时测试目录。验收完毕后关闭。</p>
    <TrustedOrchestrationSection key={taskId} taskId={taskId} isConnected mode="simple" onTaskCreated={setTaskId} />
  </main>;
}
createRoot(document.getElementById('root')).render(<Fixture />);
