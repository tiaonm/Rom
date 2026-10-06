import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync, readdirSync } from 'node:fs';
import { createRequire } from 'node:module';
import vm from 'node:vm';
import { isPublishedRequest, withControlSession } from '../src/utils/apiContract.mjs';

const require = createRequire(import.meta.url);
const { parse } = require('@babel/parser');
const traverse = require('@babel/traverse').default;
const root = new URL('../src/', import.meta.url);
const read = path => readFileSync(new URL(path, root), 'utf8');
const contract = JSON.parse(readFileSync(new URL('../../docs/baselines/api_routes.json', import.meta.url)));

test('every published method/path is accepted; retired and invented routes fail closed', () => {
  for (const route of contract.routes) {
    const url = 'http://localhost:32684' + route.path.replace(/\{[^}]+\}/g, 'test-id');
    assert.equal(isPublishedRequest(url, route.method, contract.routes), true, url);
  }
  for (const path of ['/storage/backup', '/storage/cleanup', '/chat/ocr', '/runtime/application_launches',
    '/automation/workflows/prepare', '/automation/plans/confirm', '/security/network_monitor',
    '/file_operations/delete', '/permissions/applications/allow_once', '/unreviewed']) {
    for (const method of ['GET', 'POST', 'DELETE']) {
      assert.equal(isPublishedRequest('http://localhost:32684/api/v2' + path, method, contract.routes), false);
    }
  }
  assert.equal(isPublishedRequest('http://localhost:32684/api/v2/security/status_checks', 'POST', contract.routes), false);
  assert.equal(isPublishedRequest('http://localhost:32684/api/v2/settings/extra', 'GET', contract.routes), false);
});

test('session rebinding preserves task IDs and never puts tokens in URLs', () => {
  const original = 'http://localhost:32684/api/v2/file_operations/list?session_id=old&path=child&task_id=keep';
  const result = new URL(withControlSession(original, 'fresh'));
  assert.equal(result.searchParams.get('session_id'), 'fresh');
  assert.equal(result.searchParams.get('task_id'), 'keep');
  assert.equal(result.searchParams.get('path'), 'child');
  assert.equal(result.searchParams.has('token'), false);
  const request = new Request(original, { method: 'POST', headers: { 'X-Test': 'keep' } });
  const rebound = withControlSession(request, 'new');
  assert.equal(rebound.method, 'POST');
  assert.equal(rebound.headers.get('X-Test'), 'keep');
});

test('real fetch wrapper retries 401 once with fresh session, not stale query; rejects unpublished requests', async () => {
  const calls = []; let bootstraps = 0;
  const mockFetch = async (input, options = {}) => {
    calls.push({ input, options });
    if (String(input).includes('/auth/bootstrap')) {
      bootstraps++;
      return Response.json({ data: { token: 'secret-' + bootstraps, session_id: 'session-' + bootstraps } });
    }
    return bootstraps === 1 ? new Response('', { status: 401 }) : Response.json({ data: [] });
  };
  const window = { fetch: mockFetch };
  const context = vm.createContext({ window, URL, Headers, Request, FormData, contract,
    isPublishedRequest, withControlSession });
  const source = read('index.js').split('const root = ReactDOM')[0].replace(/^import .*;.*$/gm, '');
  vm.runInContext(source, context);
  const response = await window.fetch('http://localhost:32684/api/v2/file_operations/list?session_id=stale&path=sample');
  assert.equal(response.status, 200);
  const requests = calls.filter(c => !c.input.includes('/auth/bootstrap'));
  assert.equal(requests.length, 2);
  for (const [index, call] of requests.entries()) {
    assert.equal(new URL(call.input).searchParams.get('session_id'), 'session-' + (index + 1));
    assert.equal(call.options.headers.get('X-Local-Control-Token'), 'secret-' + (index + 1));
    assert.ok(!call.input.includes('secret-'));
  }
  const before = calls.length;
  await assert.rejects(window.fetch('http://localhost:32684/api/v2/storage/backup'), /未发送请求/);
  assert.equal(calls.length, before);
  assert.equal(calls.some(c => c.input.includes('/permissions/')), false, 'restart must not auto-grant folders');
});

function sourceFiles(dir = root) {
  return readdirSync(dir, { withFileTypes: true }).flatMap(entry => entry.isDirectory()
    ? sourceFiles(new URL(entry.name + '/', dir))
    : /\.(js|mjs)$/.test(entry.name) ? [new URL(entry.name, dir)] : []);
}

test('all frontend API literals refer to published route families (including dormant components)', () => {
  const failures = [];
  for (const file of sourceFiles()) {
    const ast = parse(readFileSync(file, 'utf8'), { sourceType: 'module', plugins: ['jsx'] });
    const constants = new Map();
    traverse(ast, { VariableDeclarator(path) {
      if (path.node.id.type === 'Identifier' && path.node.init?.type === 'StringLiteral')
        constants.set(path.node.id.name, path.node.init.value);
    } });
    const check = value => {
      const offset = value.indexOf('/api/v');
      if (offset < 0) return;
      const route = value.slice(offset).split('?')[0];
      const pattern = '^' + route.split('*').map(x => x.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')).join('[^/]*');
      const matches = contract.routes.some(r => new RegExp(pattern + '(?:/|$)').test(r.path));
      if (!matches) failures.push(file.pathname.split('/').pop() + ': ' + route);
    };
    traverse(ast, {
      StringLiteral(path) { check(path.node.value); },
      TemplateLiteral(path) {
        let value = path.node.quasis[0].value.cooked;
        path.node.expressions.forEach((expr, i) => { value += (constants.get(expr.name) || '*') + path.node.quasis[i + 1].value.cooked; });
        check(value);
      },
    });
  }
  assert.deepEqual([...new Set(failures)], []);
});

test('retired action UI cannot call missing handlers and all local JSX references resolve', () => {
  const globals = new Set(('React window document localStorage sessionStorage console fetch URL URLSearchParams Request Headers FormData Blob File FileReader AbortController navigator crypto requestAnimationFrame cancelAnimationFrame setTimeout clearTimeout setInterval clearInterval ResizeObserver performance Date Math Number String Boolean Object Array Set Map Promise JSON Error TypeError RegExp Intl Infinity NaN undefined parseInt parseFloat isNaN encodeURIComponent decodeURIComponent btoa atob').split(' '));
  globals.add('CustomEvent'); globals.add('Event');
  const failures = [];
  for (const file of sourceFiles()) {
    if (file.pathname.endsWith('/index.js')) continue;
    const ast = parse(readFileSync(file, 'utf8'), { sourceType: 'module', plugins: ['jsx'] });
    traverse(ast, { ReferencedIdentifier(path) {
      const name = path.node.name;
      if (!path.scope.hasBinding(name) && !globals.has(name) && !/^[a-z]/.test(name[0]) && path.node.type === 'JSXIdentifier') return;
      if (!path.scope.hasBinding(name) && !globals.has(name) && path.node.type !== 'JSXIdentifier')
        failures.push(file.pathname.split('/').pop() + ':' + path.node.loc.start.line + ' ' + name);
    } });
  }
  assert.deepEqual([...new Set(failures)], []);
  assert.ok(!read('components/FileManager.js').includes('window.open('));
  assert.ok(read('components/FileManager.js').includes('src={preview.imageUrl}'));
  assert.ok(!read('components/PacketAnalysis.js').includes('fetch('));
});
