import React, { useEffect, useRef, useState } from 'react';
import { Alert, Button, Input, List, Modal, Space } from 'antd';

// Lists directory names only. Selecting a folder grants no read/write permission.
export default function ProjectDirectoryPicker({ value, onChange, onSelect, disabled }) {
  const [open, setOpen] = useState(false);
  const [directory, setDirectory] = useState(null);
  const [path, setPath] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const version = useRef(0);
  useEffect(() => () => { version.current += 1; }, []);
  const browse = async next => {
    const token = ++version.current;
    setBusy(true); setError(''); setDirectory(null);
    try {
      const response = await fetch(`http://localhost:32684/api/v2/file-organizer/directories${next ? `?path=${encodeURIComponent(next)}` : ''}`);
      const result = await response.json();
      if (!response.ok) throw new Error(result.detail || '读取目录失败');
      if (token === version.current) { setDirectory(result.data); setPath(result.data.path); }
    } catch (e) { if (token === version.current) setError(e.message); }
    finally { if (token === version.current) setBusy(false); }
  };
  const close = () => { version.current += 1; setOpen(false); setBusy(false); };
  return <>
    <Space.Compact style={{ width: '100%' }}><Input aria-label="项目目录" value={value} disabled={disabled} placeholder="完整本机路径；可选已有文件夹或输入新目录" onChange={e => onChange(e.target.value)} /><Button disabled={disabled} onClick={() => { setOpen(true); setPath(value); void browse(); }}>选择文件夹</Button></Space.Compact>
    <Modal title="选择本机项目文件夹" open={open} onCancel={close} okText="使用此文件夹" okButtonProps={{ disabled: !directory || busy }} onOk={() => { (onSelect || onChange)(directory.path); close(); }}>
      <p>这里只浏览文件夹名称。读取源码和保存文件仍需另行确认；也可关闭此窗口后手填新目录。</p>
      <Space.Compact style={{ width: '100%' }}><Input aria-label="浏览目录路径" value={path} onChange={e => setPath(e.target.value)} onPressEnter={() => browse(path)} /><Button loading={busy} onClick={() => browse(path)}>转到</Button></Space.Compact>
      {error && <Alert type="error" showIcon message={error} />}
      <Space wrap style={{ margin: '12px 0' }}><Button disabled={!directory || busy} onClick={() => browse(directory.parent)}>上一级</Button>{directory?.drives.map(drive => <Button key={drive} disabled={busy} onClick={() => browse(drive)}>{drive}</Button>)}</Space>
      <List loading={busy} style={{ maxHeight: 320, overflow: 'auto' }} dataSource={directory?.directories || []} locale={{ emptyText: '没有可显示的子文件夹' }} renderItem={item => <List.Item><Button type="text" onClick={() => browse(item.path)}>{item.name} →</Button></List.Item>} />
    </Modal>
  </>;
}
