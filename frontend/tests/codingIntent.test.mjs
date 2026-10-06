import test from 'node:test';
import assert from 'node:assert/strict';
import { isCodingTask, isCodingFollowup, codingDefaults, codingRequestMode } from '../src/utils/codingIntent.mjs';
test('创建项目和修复错误进入编程任务', () => {
  assert.equal(isCodingTask('帮我在桌面创建一个名为mkl的文件夹，并生成可运行的贪吃蛇项目'), true);
  assert.equal(isCodingTask('修复 Python 项目的报错'), true);
  assert.equal(isCodingTask('你好'), false);
  assert.equal(codingDefaults('创建名为mkl的贪吃蛇项目', 'C:\\Users\\demo\\Desktop').target_path, 'C:\\Users\\demo\\Desktop\\mkl');
  assert.equal(codingDefaults('修复 Python 项目', '').mode, 'edit');
  assert.equal(codingRequestMode('创建一个新的俄罗斯方块项目'), 'new');
  assert.equal(codingRequestMode('修复当前项目的报错'), 'repair');
  assert.equal(codingRequestMode('继续改进这个网页'), 'repair');
});

test('natural requests need no programming mode; questions remain chat', () => {
  for (const text of ['我要做一个学生成绩管理系统', '帮我做个计算器', '制作一个俄罗斯方块', '搭建一个网站']) {
    assert.equal(isCodingTask(text), true, text);
  }
  for (const text of ['如何创建一个网站？', '为什么代码报错？', '不要生成代码，解释一下', '今天星期几']) {
    assert.equal(isCodingTask(text), false, text);
  }
});

test('followups require a current project; new projects never reuse it', () => {
  for (const text of ['加一个导出功能', '帮我修复这个报错', '继续开发']) {
    assert.equal(isCodingFollowup(text, { task_id: 'current' }), true, text);
    assert.equal(isCodingFollowup(text, null), false, text);
    assert.equal(codingRequestMode(text), 'repair', text);
  }
  assert.equal(isCodingFollowup('今天星期几', {}), false);
  assert.equal(codingRequestMode('帮我做一个新的计算器'), 'new');
});
