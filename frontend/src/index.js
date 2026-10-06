/**
 * 超控项目 - 前端入口文件
 * React应用启动入口，渲染根组件到DOM
 */
// src/index.js
import React from 'react';
import ReactDOM from 'react-dom/client';
import App from './App'; // 导入App组件
import './App.css'; // 导入样式文件
import contract from '../../docs/baselines/api_routes.json';
import { isPublishedRequest, withControlSession } from './utils/apiContract.mjs';

// 后端进程会在每次启动时签发新的内存令牌。令牌不写入 localStorage、
// sessionStorage 或日志，浏览器刷新/后端重启后会自动重新获取。
// 这里统一为“会改变本机状态”的 API 添加请求头，避免每个功能组件分别
// 保存安全凭据，也避免将令牌放入 URL。
// 所有 V2 接口共享同一本地内存控制会话。
const BACKEND_ORIGIN_PATTERN = /^http:\/\/(localhost|127\.0\.0\.1):32684\/api\/v2\//i;
const originalFetch = window.fetch.bind(window);
let localControlToken = null;
let localControlSessionId = null;
let tokenRequest = null;

function isBackendApi(input) {
  const url = typeof input === 'string' ? input : input?.url;
  return typeof url === 'string' && BACKEND_ORIGIN_PATTERN.test(url);
}

function isBootstrapApi(input) {
  const url = typeof input === 'string' ? input : input?.url;
  return typeof url === 'string' && /\/api\/v2\/auth\/bootstrap(?:[?#]|$)/i.test(url);
}

async function getLocalControlToken(forceRefresh = false) {
  if (forceRefresh) {
    localControlToken = null;
    localControlSessionId = null;
    delete window.__ASTRA_CONTROL_SESSION_ID__;
  }
  if (localControlToken) return localControlToken;
  if (!tokenRequest) {
    const bootstrapOptions = { cache: 'no-store', credentials: 'omit' };
    // Windows/WebView2 may occasionally resolve localhost through IPv6 while
    // the local backend listens on IPv4. Retry the same loopback service by
    // its explicit IPv4 address before reporting a control-session failure.
    tokenRequest = originalFetch('http://localhost:32684/api/v2/auth/bootstrap', bootstrapOptions)
      .catch(() => originalFetch('http://127.0.0.1:32684/api/v2/auth/bootstrap', bootstrapOptions))
      .then(async (response) => {
        if (!response.ok) throw new Error('本地控制会话初始化失败');
        const payload = await response.json();
        if (!payload?.data?.token || !payload?.data?.session_id) throw new Error('本地控制会话信息缺失');
        localControlToken = payload.data.token;
        localControlSessionId = payload.data.session_id;
        // 仅供现有功能组件关联同一次后端会话使用；不落盘、不跨后端重启保存。
        window.__ASTRA_CONTROL_SESSION_ID__ = localControlSessionId;
        return localControlToken;
      })
      .finally(() => { tokenRequest = null; });
  }
  return tokenRequest;
}

// Multipart uploads cannot safely rely on a component manually reproducing
// session state. Expose a short-lived header factory instead of exposing the
// token value as persistent application state.
window.__ASTRA_GET_LOCAL_CONTROL_HEADERS__ = async () => {
  const token = await getLocalControlToken();
  return {
    'X-Local-Control-Token': token,
    'X-Local-Control-Session': localControlSessionId,
  };
};

// Rebind only the local-control session parameter, never task IDs or approval data.
function bindCurrentSessionToUrl(input) {
  return withControlSession(input, localControlSessionId);
}

function bindCurrentSessionToBody(body) {
  if (!body || !localControlSessionId) return body;
  if (body instanceof FormData) {
    body.set('session_id', localControlSessionId);
    return body;
  }
  if (typeof body === 'string') {
    try {
      const payload = JSON.parse(body);
      if (payload && typeof payload === 'object' && Object.prototype.hasOwnProperty.call(payload, 'session_id')) {
        return JSON.stringify({ ...payload, session_id: localControlSessionId });
      }
    } catch (_) {
      // Non-JSON payloads are not used by current privileged APIs.
    }
  }
  return body;
}

window.fetch = async (input, init = {}) => {
  if (isBackendApi(input) && !isBootstrapApi(input)) {
    const method = init.method || (input instanceof Request ? input.method : 'GET');
    if (!isPublishedRequest(input, method, contract.routes)) {
      throw new Error('此操作尚未发布为 V2 接口，未发送请求；请刷新页面或使用受控任务入口。');
    }
    const sendWithCurrentSession = async (refreshSession = false) => {
      const token = await getLocalControlToken(refreshSession);
      const headers = new Headers(init.headers || (input instanceof Request ? input.headers : undefined));
      headers.set('X-Local-Control-Token', token);
      headers.set('X-Local-Control-Session', localControlSessionId);
      return originalFetch(bindCurrentSessionToUrl(input), { ...init, body: bindCurrentSessionToBody(init.body), headers });
    };
    const response = await sendWithCurrentSession();
    // A restarted backend intentionally discards the old memory-only token.
    // Retrying one rejected request is safe because the server rejected it
    // before entering the endpoint and therefore made no state change.
    return response.status === 401 ? sendWithCurrentSession(true) : response;
  }
  return originalFetch(input, init);
};

const root = ReactDOM.createRoot(document.getElementById('root'));

// 界面必须立即可见。后端重启、网络栈超时或令牌初始化失败时，不能让
// 整个 React 根节点一直白屏；后续需要受控会话的请求仍会按需取得令牌。
root.render(
  <App />
);

// 预热本地控制会话以缩短首次操作的等待时间，但绝不阻塞首屏渲染。
void getLocalControlToken().catch(() => null);
