const statuses = { recorded: '已记录', created: '任务已创建', planned: '等待你确认', proposed: '已提出，尚未执行',
  authorized: '已获授权，等待执行', awaiting_approval: '等待审批', running: '正在处理', cancelling: '正在停止',
  cancelled: '已停止', timed_out: '已超时', interrupted: '执行中断', preview: '等待你查看预览',
  review: '等待你审阅并保存', saving: '正在保存', saved: '已保存', save_interrupted: '保存中断，需要检查',
  failed: '未成功', succeeded: '工具报告执行成功', success: '记录显示成功', completed: '已完成',
  no_results: '没有找到结果', rejected: '已拦截，未应用' };
const operations = { 'model.generate': '请 AI 编写或修复代码', 'unittest.run': '准备运行 Python 单元测试',
  'web.check': '准备检查网页代码', 'verification.completed': '查看本轮代码检查结果',
  'patch.rejected': '拦截了不允许的代码修改' };

export function activityNarrative(item) {
  const d = item.details || {};
  let title = operations[item.operation] || '更新任务进度';
  let result = statuses[item.status] || '状态未识别，请查看技术详情';
  let explanation = item.message || '这条记录没有提供更详细的说明。';
  if (item.source === 'audit') {
    title = '处理了一次程序请求';
    result = ['success', 'succeeded'].includes(item.status) ? '请求处理成功' : item.status === 'failed' ? '请求处理失败' : '已记录请求';
    explanation = '这里只记录了程序接口的处理结果，不能据此认定用户任务已经完成。';
    if (/\bPOST\s+\/api\/v2\/execution-jobs\/lease(?:\s|$)/.test(item.name || '')) {
      title = '后台检查有没有等待执行的任务';
      explanation = '执行服务向任务队列询问是否有工作可领取。这条记录没有说明是否领到了任务，也没有证明已运行命令或修改文件。';
    }
  } else if (item.source === 'coding') {
    if (!operations[item.operation]) title = '编程任务进度更新';
    if (item.operation === 'model.generate') explanation = '正在请求模型提出代码修改；此时不代表代码已经运行或保存。';
    if (item.operation === 'patch.rejected') explanation = d.rejected_edit?.path
      ? `模型提出修改受保护的测试文件“${d.rejected_edit.path}”。这份修改已被拦截，没有应用到工作副本。` : item.message;
    if (item.operation === 'verification.completed') {
      explanation = d.tests_passed === true ? '本轮测试报告通过。是否写入你的项目，还需要看保存记录。'
        : d.tests_passed === false ? '本轮测试尚未通过；具体问题请查看任务中的测试结果。'
        : '本轮检查已有结果；网页仍需你预览验收，不能当作自动测试通过。';
    }
  } else if (item.source === 'tool') {
    title = d.dry_run ? '检查操作能否安全执行（预演）' : '调用工具处理任务';
    explanation = d.dry_run ? '这是预演记录，不等于已经执行正式操作。' : item.message;
  } else if (item.source === 'network') {
    title = '通过公开新闻服务搜索信息';
  } else if (item.source === 'trusted') {
    title = '更新任务状态'; explanation = '这是一条任务进度记录；是否实际操作文件或运行工具，需要看对应的工具记录。';
  } else if (item.source === 'legacy') title = '查看以前的自动化执行记录';
  const location = d.target_path || d.source_path || '这条记录未提供具体目录';
  const saved = Array.isArray(d.saved_files) ? d.saved_files : [];
  const changes = Array.isArray(d.file_operations) ? d.file_operations : [];
  return { title, result, explanation, location, saved, changes };
}
