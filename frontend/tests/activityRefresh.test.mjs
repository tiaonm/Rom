import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import vm from 'node:vm';

const source = readFileSync(new URL('../src/components/useExecutionActivity.js', import.meta.url), 'utf8')
  .replace(/import[^\n]+\n/, '').replaceAll('export const ', 'const ').replace('export default function ', 'function ');

for (const automatic of [false, true]) {
  test(`activity refresh: automatic=${automatic}`, async () => {
    let calls = 0, timers = 0, listeners = 0, changes = 0, cleanup;
    const context = vm.createContext({
      useState: initial => [initial, () => { changes++; }],
      useEffect: effect => { cleanup = effect(); },
      fetch: async () => { calls++; return { ok: true, json: async () => ({ data: { items: [] } }) }; },
      AbortController, setTimeout: () => { timers++; return 1; }, clearTimeout: () => {},
      window: { addEventListener: () => { listeners++; }, removeEventListener: () => {} },
    });
    vm.runInContext(source + `\nglobalThis.result = useExecutionActivity(200, ${automatic});`, context);
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(calls, 1, 'opening always loads once');
    assert.equal(timers, automatic ? 1 : 0);
    assert.equal(listeners, automatic ? 1 : 0);
    const previous = changes;
    context.result.refresh();
    assert.equal(changes, previous + 1, 'manual button can request another load');
    cleanup();
  });
}

test('automation drawer opts out; security monitoring keeps default refresh', () => {
  const read = name => readFileSync(new URL('../src/components/' + name, import.meta.url), 'utf8');
  assert.match(read('ChatInterface.js'), /<AutomationDashboard autoRefresh=\{false\}/);
  assert.match(read('SecurityMonitor.js'), /<AutomationDashboard \/>/);
});
