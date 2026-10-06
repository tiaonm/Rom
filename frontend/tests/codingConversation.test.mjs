import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import vm from 'node:vm';
import { codingDefaults } from '../src/utils/codingIntent.mjs';

test('conversation seed prepares exactly one draft without granting execution or cloud access', async () => {
  const source = readFileSync(new URL('../src/components/useCodingTask.js', import.meta.url), 'utf8')
    .replace(/^import[^\n]+\n/gm, '').replaceAll('export const ', 'const ').replace('export default function ', 'function ');
  const values = [], dependencies = [], requests = [], pending = [];
  let cursor = 0;
  const memory = new Map();
  const context = vm.createContext({
    codingDefaults,
    useState: initial => {
      const i = cursor++;
      if (!(i in values)) values[i] = typeof initial === 'function' ? initial() : initial;
      return [values[i], value => { values[i] = typeof value === 'function' ? value(values[i]) : value; }];
    },
    useRef: initial => { const i = cursor++; return values[i] || (values[i] = { current: initial }); },
    useEffect: (effect, deps) => {
      const i = cursor++;
      if (!dependencies[i] || deps.some((d, n) => d !== dependencies[i][n])) pending.push(effect);
      dependencies[i] = deps;
    },
    localStorage: { getItem: k => memory.get(k), setItem: (k, v) => memory.set(k, v), removeItem: k => memory.delete(k) },
    window: { dispatchEvent() {}, addEventListener() {}, removeEventListener() {} },
    CustomEvent: class {}, Event: class {}, setTimeout: () => 1, clearTimeout() {},
    fetch: async (url, options = {}) => {
      requests.push({ url, options });
      const data = url.endsWith('/capabilities') ? { desktop: 'C:\\Demo\\Desktop', provider: 'ollama', model: 'fixture' }
        : options.method === 'POST' ? { task_id: 'fixture', phase: 'planned', rounds: [], file_list: [], planned_files: ['index.html'] }
        : url.endsWith('/tasks') ? [] : { task_id: 'fixture', phase: 'planned', rounds: [], file_list: [] };
      return { ok: true, json: async () => ({ data }) };
    },
  });
  vm.runInContext(source, context);
  context.props = { conversationId: 'test', seed: { goal: '帮我做个计算器', action: 'new', autoPrepare: true, nonce: 1 },
    isConnected: true, visible: true };
  for (let i = 0; i < 4; i++) {
    cursor = 0;
    vm.runInContext('globalThis.controller = useCodingTask(props)', context);
    while (pending.length) pending.shift()();
    await new Promise(resolve => setImmediate(resolve));
  }
  const mutations = requests.filter(r => r.options.method === 'POST');
  assert.equal(mutations.length, 1);
  assert.ok(mutations[0].url.endsWith('/tasks'));
  const body = JSON.parse(mutations[0].options.body);
  assert.equal(body.allow_read, false);
  assert.equal(body.goal, '帮我做个计算器');
  assert.equal(context.controller.confirmed, false);
  assert.equal(context.controller.allowCloud, false);
  assert.equal(requests.some(r => r.url.endsWith('/start')), false);
});
