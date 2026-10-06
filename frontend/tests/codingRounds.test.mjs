import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';

test('manual continuation has no cumulative round gate or stale three-round labels', () => {
  const read = name => readFileSync(new URL('../src/components/' + name, import.meta.url), 'utf8');
  const hook = read('useCodingTask.js');
  const expression = hook.match(/const canContinue = ([^;]+);/)[1];
  const canContinue = new Function('task', 'return ' + expression);
  for (const count of [0, 3, 4, 10000]) {
    for (const phase of ['planned', 'failed', 'preview', 'review', 'cancelled', 'interrupted']) {
      assert.equal(canContinue({ phase, rounds: { length: count } }), true);
    }
  }
  for (const phase of ['running', 'cancelling', 'saved', 'saving', 'save_interrupted']) {
    assert.equal(canContinue({ phase, rounds: [] }), false);
  }
  assert.equal(canContinue(null), false);
  for (const name of ['ChatInterface.js', 'CodingTaskDock.js', 'CodingTaskPanel.js']) {
    assert.doesNotMatch(read(name), /\/3 轮|总共最多 3 轮/);
  }
  const receiver = hook.slice(hook.indexOf('const receive ='), hook.indexOf("window.addEventListener('message'"));
  assert.doesNotMatch(receiver, /await start\(/, 'iframe errors must not start another paid batch');
  assert.match(receiver, /setFeedback/);
});
