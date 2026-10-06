import React from 'react';
import { phaseLabels, isRunning } from './useCodingTask';
import './CodingTaskDock.css';

export default function CodingTaskDock({ snapshot, conversationId, onOpen }) {
  if (!snapshot?.taskId || snapshot.conversationId !== conversationId) return null;
  const { task, error, loading } = snapshot;
  return <section className={`coding-task-dock${error || task?.phase === 'failed' ? ' is-attention' : ''}${isRunning(task) ? ' is-active' : ''}`} aria-label="当前编程任务状态">
    <button type="button" className="coding-task-dock__main" onClick={onOpen}>
      <span className="coding-task-dock__mark">⌘</span><span className="coding-task-dock__copy"><strong>{task?.goal || '恢复编程任务'}</strong><small>{error || (loading ? '正在读取状态…' : `${phaseLabels[task?.phase] || '状态待更新'} · ${task?.rounds?.length || 0} 轮 · 累计不限`)}</small></span><span>打开 ↗</span>
    </button>
  </section>;
}
