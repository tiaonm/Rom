import test from 'node:test';
import assert from 'node:assert/strict';
import { activityNarrative } from '../src/utils/activityNarrative.mjs';

test('worker polling success is not presented as task completion', () => {
  const v = activityNarrative({ source: 'audit', name: '程序操作: POST /api/v2/execution-jobs/lease', status: 'success' });
  assert.equal(v.title, '后台检查有没有等待执行的任务');
  assert.equal(v.result, '请求处理成功');
  assert.match(v.explanation, /没有说明是否领到了任务/);
});
test('failed and unknown requests never become completed tasks', () => {
  assert.equal(activityNarrative({ source: 'audit', status: 'failed' }).result, '请求处理失败');
  assert.equal(activityNarrative({ status: 'new-unknown' }).result, '状态未识别，请查看技术详情');
});
test('working copy changes are distinct from saved files and test passes', () => {
  const v = activityNarrative({ source: 'coding', operation: 'verification.completed', status: 'review',
    details: { target_path: 'C:/demo', tests_passed: true, file_operations: [{ path: 'main.py', action: 'modify' }], saved_files: [] } });
  assert.equal(v.location, 'C:/demo');
  assert.equal(v.changes.length, 1);
  assert.equal(v.saved.length, 0);
  assert.match(v.explanation, /还需要看保存记录/);
});
test('rejected test edits explain the file and lack of application', () => {
  const v = activityNarrative({ source: 'coding', operation: 'patch.rejected', status: 'rejected',
    details: { rejected_edit: { path: 'test_main.py', applied: false } } });
  assert.match(v.explanation, /test_main.py/);
  assert.match(v.explanation, /没有应用/);
});
test('historical gaps are not filled with guessed directories', () => {
  assert.equal(activityNarrative({ source: 'tool', details: { dry_run: true } }).title, '检查操作能否安全执行（预演）');
  assert.equal(activityNarrative({}).location, '这条记录未提供具体目录');
});
