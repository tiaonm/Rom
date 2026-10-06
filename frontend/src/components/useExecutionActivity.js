import { useEffect, useState } from 'react';

export const activityStatus = {
  recorded: '事件记录', created: '已创建', planned: '待确认', proposed: '已提议，未执行',
  authorized: '已授权，待执行', awaiting_approval: '待审批', running: '执行中',
  cancelling: '停止中', cancelled: '已停止', timed_out: '超时', interrupted: '已中断',
  preview: '待人工预览', review: '待审阅保存', saving: '保存中', saved: '已保存',
  save_interrupted: '保存中断', failed: '失败', succeeded: '执行成功', success: '成功',
  completed: '已完成', no_results: '无搜索结果', rejected: '已拒绝，未应用',
};
export const activitySource = { coding: '编程', network: '公开搜索', trusted: '任务事件', tool: '工具调用', audit: '操作审计', legacy: '历史自动化' };

export default function useExecutionActivity(limit = 100, autoRefresh = true, view = 'events', page = 1) {
  const [data, setData] = useState({ items: [], running_count: null, unavailable_sources: [] });
  const [error, setError] = useState('');
  const [refresh, setRefresh] = useState(0);
  useEffect(() => {
    let closed = false; let timer;
    const controller = new AbortController();
    const poll = async () => {
      try {
        const response = await fetch(`http://localhost:32684/api/v2/activity?limit=${limit}&view=${view}&page=${page}`, { cache: 'no-store', signal: controller.signal });
        const result = await response.json();
        if (!response.ok) throw new Error('执行记录暂时无法更新');
        if (!closed) { setData(result.data); setError(''); }
      } catch (e) { if (!closed) setError(e.message); }
      finally { if (!closed && autoRefresh) timer = setTimeout(poll, 5000); }
    };
    const changed = () => setRefresh(n => n + 1);
    void poll();
    if (autoRefresh) window.addEventListener('astra:activity-changed', changed);
    return () => { closed = true; controller.abort(); clearTimeout(timer); window.removeEventListener('astra:activity-changed', changed); };
  }, [limit, refresh, autoRefresh, view, page]);
  return { ...data, error, refresh: () => setRefresh(n => n + 1) };
}
