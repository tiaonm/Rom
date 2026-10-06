import React, { useRef, useState } from 'react';

export default function ProjectSpace({ files, changes, selected, onSelect, planned }) {
  const [flat, setFlat] = useState(false);
  const [rotation, setRotation] = useState(-16);
  const [page, setPage] = useState(0);
  const drag = useRef(null);
  const pages = Math.max(1, Math.ceil(files.length / 6));
  const currentPage = Math.min(page, pages - 1);
  const visible = files.slice(currentPage * 6, currentPage * 6 + 6);
  const rotate = delta => setRotation(value => Math.max(-45, Math.min(45, value + delta)));
  return <div className={`project-space${flat ? ' is-flat' : ''}`}>
    <div className="project-space__toolbar"><span><i /> {planned ? '计划文件' : '工作副本'} <b>{files.length}</b></span><div><button type="button" disabled={flat} aria-label="向左旋转项目空间" onClick={() => rotate(-8)}>↶</button><button type="button" disabled={flat} aria-label="向右旋转项目空间" onClick={() => rotate(8)}>↷</button><button type="button" aria-pressed={flat} onClick={() => setFlat(v => !v)}>{flat ? '切换 3D' : '平面视图'}</button></div></div>
    <div className="project-space__viewport" onPointerDown={event => {
      if (flat || event.target.closest('button')) return;
      drag.current = { x: event.clientX, rotation }; event.currentTarget.setPointerCapture(event.pointerId);
    }} onPointerMove={event => { if (drag.current) setRotation(Math.max(-45, Math.min(45, drag.current.rotation + (event.clientX - drag.current.x) / 4))); }} onPointerUp={() => { drag.current = null; }} onPointerCancel={() => { drag.current = null; }}>
      <div className="project-space__world" style={{ '--space-rotation': `${rotation}deg` }}>
        <div className="project-space__grid" />
        <div className="project-space__files">{visible.map(path => {
          const changed = changes.find(c => c.path === path);
          const extension = path.split('.').pop().toUpperCase();
          return <button type="button" key={path} className={`project-file${selected === path ? ' is-selected' : ''}`} aria-pressed={selected === path} title={path} onClick={() => onSelect(path)}>
            <span className="project-file__type">{extension.slice(0, 5)}</span><b>{path.split(/[\\/]/).pop()}</b><small>{planned ? '待生成' : ({ create: '新增文件', modify: '已修改', delete: '已删除' })[changed?.action] || '未修改'}</small>
          </button>;
        })}</div>
      </div>
    </div>
    <div className="project-space__caption"><span>{flat ? '点击文件，查看真实差异' : '拖动空白区域旋转 · 点击选择文件'}</span>{pages > 1 && <div><button type="button" disabled={currentPage === 0} aria-label="上一组文件" onClick={() => setPage(currentPage - 1)}>←</button><span>{currentPage + 1}/{pages}</span><button type="button" disabled={currentPage === pages - 1} aria-label="下一组文件" onClick={() => setPage(currentPage + 1)}>→</button></div>}</div>
  </div>;
}
