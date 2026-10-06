import React, { useState } from 'react';
import { Alert, Button, Card, List, Space, Tag } from 'antd';
import useExecutionActivity, { activitySource, activityStatus } from './useExecutionActivity';
import ActivityDetails from './ActivityDetails';
import './AutomationDashboard.css';
import { activityNarrative } from '../utils/activityNarrative.mjs';

export default function AutomationDashboard({ autoRefresh = true }) {
  const [page, setPage] = useState(1);
  const activity = useExecutionActivity(20, autoRefresh, 'tasks', page);
  return <Card className="automation-dashboard" title="自动化任务" extra={<Button onClick={activity.refresh}>刷新记录</Button>}>
    <p>每张卡片代表一个任务，展开可查看本任务的工具、步骤和保存位置。后台轮询不计为用户任务。{autoRefresh ? '每 5 秒更新。' : '仅打开或点击刷新时加载。'}</p>
    {(activity.error || activity.unavailable_sources.length > 0) && <Alert type="warning" showIcon message={activity.error || '部分任务来源暂时无法读取'} description="暂时读取失败不代表任务被删除；请稍后刷新。" />}
    <List dataSource={activity.items} locale={{ emptyText: '本页没有任务；较早任务可在上一页查看。未确认的草案不属于已创建任务。' }} renderItem={task => <List.Item key={task.id} style={{ display: 'block' }}>
      <details>
        <summary><strong>{task.name}</strong> <Tag>{activitySource[task.source]}</Tag><Tag>{activityStatus[task.status] || '状态待确认'}</Tag></summary>
        <p>最近更新：{new Date(task.timestamp).toLocaleString()}</p>
        <p><strong>调用的工具：</strong>{task.tools?.length ? task.tools.join('、') : '尚未记录工具调用'}</p>
        <p><strong>操作目标：</strong>{task.locations?.length ? task.locations.join('；') : '未记录本机文件或目录目标'}</p>
        <p><strong>结果保存在哪里：</strong>{task.storage_note}</p>
        {task.saved_files?.length > 0 && <p>已保存文件：{task.saved_files.join('、')}</p>}
        {task.result_titles?.length > 0 && <><strong>找到的新闻：</strong><ul>{task.result_titles.map((title, i) => <li key={i}>{title}</li>)}</ul></>}
        {task.detail_error && <Alert type="warning" message={task.detail_error} />}
        <h4>执行步骤（按记录时间排列）</h4>
        {task.events_truncated && <p>该任务步骤较多，下方仅展示最近 200 条；未删除更早记录。</p>}
        <ol>{(task.events || []).map((event, index) => {
          const view = activityNarrative(event);
          return <li key={event.id} style={{ paddingBottom: 16 }}>
            <strong>{event.source === 'tool' ? event.name : view.title}</strong> · {view.result}
            <p>{event.message || view.explanation}</p>
            <small>{new Date(event.timestamp).toLocaleString()}</small>
            <ActivityDetails item={event} />
          </li>;
        })}</ol>
        <details><summary>任务技术编号（排查时使用）</summary><p>{task.task_id}</p></details>
      </details>
    </List.Item>} />
    <Space style={{ marginTop: 16 }}>
      <Button disabled={page <= 1} onClick={() => setPage(value => value - 1)}>上一页</Button>
      <span>第 {page} 页 · 每页最多 20 个任务</span>
      <Button disabled={!activity.has_more || Boolean(activity.error)} onClick={() => setPage(value => value + 1)}>更早任务</Button>
    </Space>
  </Card>;
}
