import React, { useEffect, useRef, useState } from 'react';
import {
  Button, Form, Input, Modal, Space, Table, Typography, Upload, message,
} from 'antd';
import {
  CodeOutlined, DeleteOutlined, DownloadOutlined, FileImageOutlined,
  FileOutlined, FileTextOutlined, FolderOutlined, HddOutlined, PlusOutlined,
  ReloadOutlined, RestOutlined, SearchOutlined, SettingOutlined, UpOutlined, UploadOutlined,
} from '@ant-design/icons';

const { Text } = Typography;
const API_BASE = 'http://localhost:32684/api/v1/file_operations';

// 文件管理使用后端签发的本次桌面会话；后端重启后需要重新授权。

const formatBytes = (bytes) => {
  const value = Number(bytes || 0);
  if (value < 1024) return `${value} B`;
  const units = ['KB', 'MB', 'GB', 'TB'];
  const index = Math.min(Math.floor(Math.log(value) / Math.log(1024)) - 1, units.length - 1);
  return `${(value / (1024 ** (index + 1))).toFixed(value < 10 * (1024 ** (index + 1)) ? 1 : 0)} ${units[index]}`;
};

const formatDate = (timestamp) => new Date(Number(timestamp) * 1000).toLocaleString('zh-CN', { hour12: false });

const getFileKind = (record) => {
  if (record.is_directory) return 'folder';
  const extension = record.name.split('.').pop()?.toLowerCase() || '';
  if (['png', 'jpg', 'jpeg', 'gif', 'webp', 'bmp', 'svg'].includes(extension)) return 'image';
  if (['js', 'jsx', 'ts', 'tsx', 'py', 'java', 'c', 'cpp', 'html', 'css', 'json'].includes(extension)) return 'code';
  if (['log'].includes(extension)) return 'log';
  if (['ini', 'conf', 'yaml', 'yml', 'toml', 'env', 'xml'].includes(extension)) return 'config';
  return 'document';
};

const getTimeGroup = (timestamp) => {
  const date = new Date(Number(timestamp) * 1000);
  const now = new Date();
  const today = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime();
  const distance = today - new Date(date.getFullYear(), date.getMonth(), date.getDate()).getTime();
  if (distance <= 0) return 'today';
  if (distance < 7 * 86400000) return 'week';
  if (date.getFullYear() === now.getFullYear() && date.getMonth() === now.getMonth()) return 'month';
  return 'older';
};

const FileManager = () => {
  const sessionIdRef = useRef(window.__ASTRA_CONTROL_SESSION_ID__ || 'local-session-unavailable');
  const [grantedRoot, setGrantedRoot] = useState('');
  const [rootInput, setRootInput] = useState('C:\\Users\\hegua');
  const [currentPath, setCurrentPath] = useState('');
  const [files, setFiles] = useState([]);
  const [storage, setStorage] = useState(null);
  const [driveStats, setDriveStats] = useState([]);
  const [selectedFiles, setSelectedFiles] = useState([]);
  const [loading, setLoading] = useState(false);
  const [searchText, setSearchText] = useState('');
  const [fileFilter, setFileFilter] = useState('all');
  const [permissionOpen, setPermissionOpen] = useState(true);
  const [createOpen, setCreateOpen] = useState(false);
  const [createForm] = Form.useForm();
  const [operation, setOperation] = useState(null);
  const [operationForm] = Form.useForm();
  const [preview, setPreview] = useState(null);
  const [recycleOpen, setRecycleOpen] = useState(false);
  const [recycleItems, setRecycleItems] = useState([]);

  const loadFiles = async (path = currentPath) => {
    // 后端只接受相对路径，并再次校验授权根目录；前端校验不能替代后端校验。
    if (!grantedRoot) return;
    setLoading(true);
    try {
      const query = new URLSearchParams({ session_id: sessionIdRef.current, path });
      const response = await fetch(`${API_BASE}/list?${query}`);
      const payload = await response.json();
      if (!response.ok || payload.code !== 200) throw new Error(payload.detail || payload.message);
      setFiles(payload.data.entries || []);
      setCurrentPath(payload.data.current_path || '');
      setStorage(payload.data.storage || null);
      setSelectedFiles([]);
    } catch (error) {
      message.error(`读取文件失败：${error.message || '请检查授权目录'}`);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    loadFiles();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [grantedRoot]);

  useEffect(() => {
    fetch(`${API_BASE}/drives`)
      .then((response) => response.json())
      .then((payload) => {
        if (payload.code === 200) setDriveStats(payload.data || []);
      })
      .catch(() => setDriveStats([]));
  }, []);

  const grantRoot = async () => {
    setLoading(true);
    try {
      const response = await fetch('http://localhost:32684/api/v1/permissions/file_operations/grant', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          session_id: sessionIdRef.current,
          root_path: rootInput,
          allow_external_drive: /^[cd]:\\?$/i.test(rootInput.trim()),
        }),
      });
      const payload = await response.json();
      if (!response.ok || payload.code !== 200) throw new Error(payload.detail || payload.message);
      setGrantedRoot(payload.data.root_path);
      setCurrentPath('');
      setPermissionOpen(false);
      message.success(`已授权：${payload.data.root_path}`);
    } catch (error) {
      message.error(`授权失败：${error.message || '目录不可用'}`);
    } finally {
      setLoading(false);
    }
  };

  const waitForRuntimeTask = async (taskId) => {
    for (let attempt = 0; attempt < 90; attempt += 1) {
      await new Promise((resolve) => window.setTimeout(resolve, 700));
      const response = await fetch(`http://localhost:32684/api/v1/runtime/tasks/${taskId}`);
      const payload = await response.json();
      if (!response.ok || payload.code !== 200) throw new Error(payload.detail || payload.message);
      const task = payload.data;
      if (task.status === 'completed') return task;
      if (task.status === 'failed' || task.status === 'cancelled') throw new Error(task.error || task.message || '文件操作失败');
    }
    throw new Error('文件操作等待超时；请稍后刷新目录查看结果');
  };

  const performCreateFolder = async (name) => {
    setLoading(true);
    try {
      const response = await fetch(`${API_BASE}/create_directory`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ session_id: sessionIdRef.current, parent_path: currentPath, name }),
      });
      const payload = await response.json();
      if (!response.ok || payload.code !== 200) throw new Error(payload.detail || payload.message);
      const task = payload.data?.task;
      if (!task?.task_id) throw new Error('未创建文件操作任务');
      const completed = await waitForRuntimeTask(task.task_id);
      message.success(completed.message || '文件夹已创建');
      createForm.resetFields();
      setCreateOpen(false);
      await loadFiles();
    } catch (error) {
      message.error(`创建失败：${error.message || '未知错误'}`);
    } finally {
      setLoading(false);
    }
  };

  const createFolder = ({ name }) => {
    const targetPath = `${grantedRoot}${currentPath ? `\\${currentPath}` : ''}\\${name}`;
    Modal.confirm({
      title: '确认新建文件夹',
      content: `即将在以下位置创建文件夹：${targetPath}`,
      okText: '确认创建',
      cancelText: '取消',
      onOk: () => performCreateFolder(name),
    });
  };

  const uploadFile = async ({ file, onSuccess, onError }) => {
    setLoading(true);
    try {
      const formData = new FormData();
      formData.append('session_id', sessionIdRef.current);
      formData.append('parent_path', currentPath);
      formData.append('file', file);
      const response = await fetch(`${API_BASE}/upload`, { method: 'POST', body: formData });
      const payload = await response.json();
      if (!response.ok || payload.code !== 200) throw new Error(payload.detail || payload.message);
      message.success(payload.message);
      onSuccess?.(payload);
      await loadFiles();
    } catch (error) {
      message.error(`上传失败：${error.message || '未知错误'}`);
      onError?.(error);
    } finally {
      setLoading(false);
    }
  };

  const downloadFile = (record) => {
    const query = new URLSearchParams({ session_id: sessionIdRef.current, path: record.key });
    window.open(`${API_BASE}/download?${query}`, '_blank', 'noopener,noreferrer');
  };

  const openOperation = (type, record) => {
    setOperation({ type, record });
    operationForm.setFieldsValue({ target_parent_path: currentPath, target_name: record.name, new_name: record.name });
  };

  const performOperation = async (values) => {
    if (!operation) return;
    const { type, record } = operation;
    const endpoint = type === 'rename' ? 'rename' : type;
    const body = type === 'rename'
      ? { session_id: sessionIdRef.current, path: record.key, new_name: values.new_name }
      : { session_id: sessionIdRef.current, source_path: record.key, target_parent_path: values.target_parent_path || '', target_name: values.target_name };
    setLoading(true);
    try {
      const response = await fetch(`${API_BASE}/${endpoint}`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
      const payload = await response.json();
      if (!response.ok || payload.code !== 200) throw new Error(payload.detail || payload.message);
      message.success(payload.message);
      setOperation(null);
      await loadFiles();
    } catch (error) {
      message.error(`${type === 'copy' ? '复制' : type === 'move' ? '移动' : '重命名'}失败：${error.message || '未知错误'}`);
    } finally { setLoading(false); }
  };

  const previewFile = async (record) => {
    try {
      const query = new URLSearchParams({ session_id: sessionIdRef.current, path: record.key });
      const response = await fetch(`${API_BASE}/preview?${query}`);
      const payload = await response.json();
      if (!response.ok || payload.code !== 200) throw new Error(payload.detail || payload.message);
      setPreview({ ...payload.data, path: record.key });
    } catch (error) { message.error(`预览失败：${error.message || '未知错误'}`); }
  };

  const openRecycleBin = async () => {
    try {
      const response = await fetch(`${API_BASE}/recycle_bin?${new URLSearchParams({ session_id: sessionIdRef.current })}`);
      const payload = await response.json();
      if (!response.ok || payload.code !== 200) throw new Error(payload.detail || payload.message);
      setRecycleItems(payload.data || []);
      setRecycleOpen(true);
    } catch (error) { message.error(`读取回收站失败：${error.message || '请先授权目录'}`); }
  };

  const restoreRecycleItem = (item) => Modal.confirm({
    title: '确认恢复文件', content: `将恢复“${item.name}”到原位置：${item.deleted_from || '系统记录的位置'}`,
    okText: '确认恢复', cancelText: '取消', onOk: async () => {
      const response = await fetch(`${API_BASE}/recycle_bin/restore`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ session_id: sessionIdRef.current, key: item.key }) });
      const payload = await response.json();
      if (!response.ok || payload.code !== 200) throw new Error(payload.detail || payload.message);
      message.success(payload.message); await openRecycleBin(); await loadFiles();
    },
  });

  const deleteItems = (records) => {
    // 删除操作必须先确认。后端也会拒绝删除授权根目录，避免误删整块磁盘。
    if (!records.length) return;
    Modal.confirm({
      title: '确认删除',
      content: `确定要删除 ${records.map((item) => item.name).join('、')} 吗？此操作不可恢复。`,
      okText: '删除',
      okType: 'danger',
      cancelText: '取消',
      onOk: async () => {
        setLoading(true);
        try {
          for (const record of records) {
            const response = await fetch(`${API_BASE}/delete`, {
              method: 'POST',
              headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify({ session_id: sessionIdRef.current, path: record.key }),
            });
            const payload = await response.json();
            if (!response.ok || payload.code !== 200) throw new Error(payload.detail || payload.message);
            const task = payload.data?.task;
            if (!task?.task_id) throw new Error('未创建删除任务');
            await waitForRuntimeTask(task.task_id);
          }
          message.success('删除完成');
          await loadFiles();
        } catch (error) {
          message.error(`删除失败：${error.message || '未知错误'}`);
        } finally {
          setLoading(false);
        }
      },
    });
  };

  const navigateTo = (record) => {
    if (record.is_directory) loadFiles(record.key);
  };

  // currentPath 始终是相对授权根目录的路径；空字符串即为根目录。
  const navigateUp = () => {
    if (!currentPath) return;
    const parent = currentPath.split(/[\\/]/).filter(Boolean).slice(0, -1).join('/');
    loadFiles(parent);
  };

  const filteredFiles = files.filter((item) => item.name.toLowerCase().includes(searchText.toLowerCase()))
    .filter((item) => fileFilter === 'all' || getFileKind(item) === fileFilter);
  const selectedRecords = files.filter((item) => selectedFiles.includes(item.key));
  const usage = storage?.total ? Math.round((storage.used / storage.total) * 1000) / 10 : 0;
  const breadcrumbs = currentPath ? currentPath.split(/[\\/]/).filter(Boolean) : [];
  const groups = [
    { key: 'today', label: '📌 今日' },
    { key: 'week', label: '📅 本周' },
    { key: 'month', label: '📆 本月' },
    { key: 'older', label: '📂 更早' },
  ].map((group) => ({ ...group, items: filteredFiles.filter((item) => getTimeGroup(item.modified) === group.key) }));

  return (
    <div className="resource-file-manager source-file-view">
      <div className="source-files-layout">
        <aside className="source-disk-dashboard">
          <div className="source-dashboard-title"><HddOutlined /> 本机磁盘</div>
          {driveStats.map((drive) => {
            const usedPercent = drive.total ? Math.round((Number(drive.used) / Number(drive.total)) * 100) : 0;
            const tone = usedPercent >= 90 ? 'red' : usedPercent >= 75 ? 'orange' : usedPercent >= 45 ? 'yellow' : 'green';
            return <button type="button" className={`source-disk-item ${grantedRoot?.toLowerCase().startsWith(drive.path?.toLowerCase()) ? 'is-active' : ''}`} key={drive.path} onClick={() => { setRootInput(drive.path); setPermissionOpen(true); }}>
              <span className="source-disk-item__top"><b><HddOutlined /> {drive.label || drive.path}</b><strong>{formatBytes(drive.free)}</strong></span>
              <i><em className={`is-${tone}`} style={{ width: `${Math.min(100, usedPercent)}%` }} /></i>
              <span className="source-disk-item__bottom"><small className={`is-${tone}`}>● {usedPercent < 45 ? '充足' : usedPercent < 75 ? '一般' : '注意'}</small><small>{usedPercent}% 已用</small></span>
            </button>;
          })}
          <button type="button" className="source-disk-item is-recycle" onClick={openRecycleBin} disabled={!grantedRoot}><span className="source-disk-item__top"><b><RestOutlined /> 回收站</b><strong>—</strong></span><i><em style={{ width: '2%' }} /></i><span className="source-disk-item__bottom"><small>● 本会话</small><small>查看</small></span></button>
        </aside>

        <section className="source-masonry-area">
          <header className="source-masonry-toolbar">
            <label className="source-search-box"><SearchOutlined /><input placeholder="搜索当前目录..." value={searchText} onChange={(event) => setSearchText(event.target.value)} /></label>
            <div className="source-toolbar-actions">
              <Upload showUploadList={false} customRequest={uploadFile} disabled={!grantedRoot}><button type="button" disabled={!grantedRoot}><UploadOutlined /> 上传</button></Upload>
              <button type="button" onClick={() => setCreateOpen(true)} disabled={!grantedRoot}><PlusOutlined /> 新建</button>
              <button type="button" onClick={navigateUp} disabled={!currentPath || !grantedRoot}><UpOutlined /> 上一级</button>
              <button type="button" onClick={() => loadFiles()} disabled={!grantedRoot}><ReloadOutlined /> 刷新</button>
            </div>
          </header>
          {grantedRoot && storage && <div className="source-file-status">当前授权：{grantedRoot}　·　可用 {formatBytes(storage.free)}　·　已使用 {usage}%</div>}
          <nav className="source-filter-tags" aria-label="文件类别筛选">
            {[['all', '📁 全部'], ['folder', '📂 文件夹'], ['code', '💻 代码'], ['log', '📋 日志'], ['config', '⚙️ 配置'], ['image', '🖼️ 图片']].map(([key, label]) => <button key={key} type="button" className={fileFilter === key ? 'is-active' : ''} onClick={() => setFileFilter(key)}>{label}</button>)}
          </nav>
          <div className="source-file-path"><Text>授权目录：{grantedRoot || '尚未授权'}</Text>{breadcrumbs.map((part, index) => <React.Fragment key={`${part}-${index}`}><Text type="secondary">/</Text><button type="button" onClick={() => loadFiles(breadcrumbs.slice(0, index + 1).join('/'))}>{part}</button></React.Fragment>)}</div>
          {selectedFiles.length > 0 && <div className="source-selection-bar">已选择 {selectedFiles.length} 项 <Button size="small" icon={<DownloadOutlined />} disabled={selectedRecords.length !== 1 || selectedRecords[0]?.is_directory} onClick={() => downloadFile(selectedRecords[0])}>下载</Button><Button size="small" danger icon={<DeleteOutlined />} onClick={() => deleteItems(selectedRecords)}>删除</Button></div>}
          <div className="source-masonry-container" aria-busy={loading}>
            {!grantedRoot && <div className="source-file-empty">请先从左侧选择并授权一个本机目录。</div>}
            {grantedRoot && !loading && !filteredFiles.length && <div className="source-file-empty">当前目录为空，或没有匹配“{searchText}”的文件。</div>}
            {groups.filter((group) => group.items.length).map((group) => <section className="source-date-group" key={group.key}><header><b>{group.label}</b><small>{group.items.length} 项</small></header><div className="source-masonry-grid">{group.items.map((record) => {
              const selected = selectedFiles.includes(record.key);
              const kind = getFileKind(record);
              const icon = kind === 'folder' ? <FolderOutlined /> : kind === 'image' ? <FileImageOutlined /> : kind === 'code' ? <CodeOutlined /> : kind === 'log' ? <FileTextOutlined /> : kind === 'config' ? <SettingOutlined /> : <FileOutlined />;
              return <article className={`source-file-card is-${kind} ${selected ? 'is-selected' : ''}`} key={record.key}>
                <button className="source-file-card__select" aria-label={`选择 ${record.name}`} onClick={() => setSelectedFiles((current) => selected ? current.filter((key) => key !== record.key) : [...current, record.key])}>✓</button>
                <button type="button" className="source-file-card__top" onClick={() => record.is_directory ? navigateTo(record) : previewFile(record)}><span className="source-file-card__icon">{icon}</span><span className="source-file-card__info"><b title={record.name}>{record.name}</b><small><i>{kind === 'folder' ? '文件夹' : kind === 'image' ? '图片' : kind === 'code' ? '代码' : kind === 'log' ? '日志' : kind === 'config' ? '配置' : '文档'}</i>{record.is_directory ? '' : formatBytes(record.size)}</small></span></button>
                <div className="source-file-card__size"><i style={{ width: `${record.is_directory ? 22 : Math.min(100, Math.max(8, (Number(record.size) || 0) / 1024 / 1024 * 24))}%` }} /></div>
                <footer><time>{formatDate(record.modified)}</time><span>{record.is_directory ? <button type="button" onClick={() => navigateTo(record)}>打开</button> : <button type="button" onClick={() => previewFile(record)}>查看</button>}<button type="button" onClick={() => openOperation('copy', record)}>复制</button><button type="button" className="is-danger" onClick={() => deleteItems([record])}>删除</button></span></footer>
              </article>;
            })}</div></section>)}
          </div>
        </section>
      </div>

      <Modal title="授权本次会话的文件目录" open={permissionOpen} onCancel={() => setPermissionOpen(false)} onOk={grantRoot} confirmLoading={loading} okText="授权">
        <p>关闭或刷新页面后需要重新授权。授权 C 盘时，Windows、Program Files、ProgramData 等系统目录会隐藏并禁止访问。</p>
        <Space style={{ marginBottom: 12 }}><Button onClick={() => setRootInput('C:\\')}>C 盘（受保护浏览）</Button><Button onClick={() => setRootInput('D:\\')}>D 盘</Button></Space>
        <Input value={rootInput} onChange={(event) => setRootInput(event.target.value)} placeholder="例如：C:\\Users\\hegua" />
      </Modal>

      <Modal title="新建文件夹" open={createOpen} onCancel={() => { setCreateOpen(false); createForm.resetFields(); }} footer={null}>
        <Form form={createForm} layout="vertical" onFinish={createFolder}>
          <Form.Item name="name" label="文件夹名称" rules={[{ required: true, message: '请输入文件夹名称' }, { pattern: /^[^\\/:*?"<>|]+$/, message: '名称不能包含 Windows 保留字符' }]}><Input autoFocus /></Form.Item>
          <Space style={{ width: '100%', justifyContent: 'flex-end' }}><Button onClick={() => setCreateOpen(false)}>取消</Button><Button type="primary" htmlType="submit" loading={loading}>创建</Button></Space>
        </Form>
      </Modal>
      <Modal title={operation?.type === 'copy' ? '确认复制' : operation?.type === 'move' ? '确认移动' : '确认重命名'} open={Boolean(operation)} onCancel={() => setOperation(null)} footer={null}>
        <p>此操作会修改真实文件系统，请确认目标信息。</p>
        <Form form={operationForm} layout="vertical" onFinish={performOperation}>
          {operation?.type === 'rename' ? <Form.Item name="new_name" label="新名称" rules={[{ required: true, message: '请输入新名称' }, { pattern: /^[^\\/:*?"<>|]+$/, message: '名称包含 Windows 保留字符' }]}><Input /></Form.Item> : <>
            <Form.Item name="target_parent_path" label="目标目录（相对授权根目录）" rules={[{ required: true, message: '请输入目标目录' }]}><Input placeholder="例如：项目资料/备份" /></Form.Item>
            <Form.Item name="target_name" label="目标名称" rules={[{ required: true, message: '请输入目标名称' }]}><Input /></Form.Item>
          </>}
          <Space style={{ width: '100%', justifyContent: 'flex-end' }}><Button onClick={() => setOperation(null)}>取消</Button><Button danger={operation?.type === 'move'} type="primary" htmlType="submit" loading={loading}>确认{operation?.type === 'copy' ? '复制' : operation?.type === 'move' ? '移动' : '重命名'}</Button></Space>
        </Form>
      </Modal>
      <Modal title={preview?.name || '文件预览'} open={Boolean(preview)} onCancel={() => setPreview(null)} footer={null} width={760}>
        {preview?.kind === 'text' && <pre style={{ maxHeight: '60vh', overflow: 'auto', whiteSpace: 'pre-wrap' }}>{preview.content}</pre>}
        {preview?.kind === 'image' && <img alt={preview.name} style={{ width: '100%', maxHeight: '60vh', objectFit: 'contain' }} src={`${API_BASE}/download?${new URLSearchParams({ session_id: sessionIdRef.current, path: preview.path })}`} />}
        {preview?.kind === 'unsupported' && <Text type="secondary">该文件类型暂不支持内嵌预览，可使用下载按钮查看。</Text>}
      </Modal>
      <Modal title="Windows 回收站" open={recycleOpen} onCancel={() => setRecycleOpen(false)} footer={null} width={720}>
        <Table size="small" rowKey="key" dataSource={recycleItems} pagination={{ pageSize: 6 }} columns={[
          { title: '名称', dataIndex: 'name', key: 'name' },
          { title: '原位置', dataIndex: 'deleted_from', key: 'deleted_from', ellipsis: true },
          { title: '操作', key: 'action', render: (_, item) => <Button type="link" onClick={() => restoreRecycleItem(item)}>恢复</Button> },
        ]} locale={{ emptyText: '回收站为空' }} />
      </Modal>
    </div>
  );
};

export default FileManager;
