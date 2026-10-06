// 开发验收入口：使用真实聊天组件，只连接显式指定的临时测试后端。
import React from 'react';
import { createRoot } from 'react-dom/client';
import ChatInterface from './components/ChatInterface';
import './App.css';
const port = Number(new URLSearchParams(location.search).get('port'));
if (!Number.isInteger(port) || port < 1024 || port > 65535) throw new Error('需要临时后端端口');
const base = `http://127.0.0.1:${port}`;
const originalFetch = window.fetch.bind(window);
const auth = (await (await originalFetch(`${base}/api/v2/auth/bootstrap`)).json()).data;
window.__ASTRA_CONTROL_SESSION_ID__ = auth.session_id;
window.fetch = (url, options = {}) => {
  const rewritten = String(url).replace(/^http:\/\/(localhost|127\.0\.0\.1):32684/, base);
  if (!rewritten.startsWith(`${base}/`)) return originalFetch(url, options);
  return originalFetch(rewritten, { ...options, headers: { ...options.headers, 'X-Local-Control-Token': auth.token, 'X-Local-Control-Session': auth.session_id } });
};
createRoot(document.getElementById('root')).render(<ChatInterface isConnected />);
