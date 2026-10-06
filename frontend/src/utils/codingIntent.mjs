export function isCodingTask(text) {
  if (/^(?:请)?(?:解释|介绍|什么是|怎么|如何|为什么)|不要.*(?:生成|创建|开发|编程)/.test(text.trim())) return false;
  return /代码|编程|项目|程序|网页|页面|网站|游戏|贪吃蛇|俄罗斯方块|管理系统|小工具|计算器|记账|待办|HTML|Python|JavaScript|bug|报错/i.test(text)
    && /创建|生成|新建|开发|实现|写|做|搭建|制作|编程|修复|修改|改进|调试|运行|增加|添加|优化|重构/i.test(text);
}

export function isCodingFollowup(text, task) {
  if (!task) return false;
  const value = text.trim();
  if (/^(?:请)?(?:解释|介绍|怎么|如何|为什么)/.test(value)) return false;
  return /^(?:请|帮我|麻烦|再|给它|给这个项目|给当前项目|\s)*(?:(?:加|增加|添加|补充|实现).*(?:功能|按钮|导出|导入|登录|搜索)|(?:修复|解决|处理).*(?:错误|报错|bug)|继续(?:修复|开发|改进|修改)|改成|把.*(?:改成|改为))/i.test(value);
}

// 新的创建请求不能误绑定到尚未保存的旧项目；只有明确的修复语义才复用当前任务。
export function codingRequestMode(text) {
  const value = String(text || '').trim();
  const repair = /^(?:请|帮我|麻烦|再|给它|给这个项目|给当前项目|\s)*(?:继续|修复|修改|调试|解决|处理|根据(?:这个|以下)?报错|补充|加|增加|添加|优化|重构|改成|把)/i.test(value)
    || /(?:当前|这个|本次)(?:项目|任务).*(?:修复|修改|调试|继续|补充)/i.test(value);
  return repair && !/(?:创建|新建|生成一个|另一个|新的项目)/i.test(value) ? 'repair' : 'new';
}

export function codingDefaults(goal, desktop) {
  const mode = /修复|修改|调试|重构|已有|现有|报错/i.test(goal) ? 'edit' : 'new';
  const profile = /python|unittest|\.py\b/i.test(goal) ? 'python' : 'web';
  const named = goal.match(/(?:名为|叫做|叫)\s*[`“"']?([a-zA-Z0-9_-]{1,60})[`”"']?/);
  const name = named?.[1] || 'generated-project';
  return { mode, profile, target_path: mode === 'new' && desktop ? `${desktop}\\${name}` : '',
    files: profile === 'python' ? 'main.py\ntest_main.py' : 'index.html' };
}
