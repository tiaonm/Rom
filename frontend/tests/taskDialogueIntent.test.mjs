import test from 'node:test';
import assert from 'node:assert/strict';
import { taskFollowup } from '../src/utils/taskDialogueIntent.mjs';

test('明确停止命令与操作说明互相区分', () => {
  for (const text of ['停止任务', '请取消当前任务。', '停止']) assert.equal(taskFollowup(text), 'cancel');
  for (const text of ['如何停止任务', '请问怎么取消这个任务？']) assert.equal(taskFollowup(text), 'cancel_help');
});
test('普通问题不误触任务控制', () => {
  for (const text of ['解释取消操作的原理', '停止意味着什么', '请总结任务结果的定义', '你好']) assert.equal(taskFollowup(text), null);
});
test('进度查询与修改意图区分', () => {
  assert.equal(taskFollowup('进度怎么样'), 'status');
  assert.equal(taskFollowup('结果怎么样'), 'status');
  assert.equal(taskFollowup('把当前任务改成分析项目'), 'change');
});
