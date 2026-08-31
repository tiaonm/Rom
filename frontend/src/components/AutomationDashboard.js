/**
 * 超控项目 - 自动化控制面板组件
 * 提供自动化任务管理界面，支持任务执行、停止、历史记录查看
 * 集成后端自动化API，支持应用启动、命令执行等操作
 */
import React, { useState, useEffect } from 'react';
import { 
  Card, Row, Col, Button, List, Typography, Tag, Space, 
  Modal, Form, Input, Select, message, Progress, Statistic 
} from 'antd';
import { 
  PlayCircleOutlined, StopOutlined, 
  DesktopOutlined,
  CodeOutlined, PauseCircleOutlined, CaretRightOutlined,
  HistoryOutlined, ThunderboltOutlined, PlusOutlined, DeleteOutlined
} from '@ant-design/icons';

const { Title, Text } = Typography;
const { Option } = Select;

// 新增：定义后端接口基础地址
const API_BASE_URL = 'http://localhost:32684/api/v1/automation';
const getLocalSessionId = () => window.__ASTRA_CONTROL_SESSION_ID__ || 'local-session-unavailable';

// 后端历史字段曾与早期演示页不同；统一转换后，页面只使用标准展示字段。

const formatExecutionTime = (value) => {
  if (!value) return '—';
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? String(value) : date.toLocaleString('zh-CN', { hour12: false });
};

const formatDuration = (value) => {
  const seconds = Number(value);
  if (!Number.isFinite(seconds)) return value || '—';
  if (seconds < 1) return `${Math.round(seconds * 1000)} 毫秒`;
  return `${seconds.toFixed(seconds < 10 ? 1 : 0)} 秒`;
};

const normalizeHistoryItem = (item) => ({
  id: item.history_id ?? item.id ?? item.task_id,
  taskId: item.task_id,
  type: item.type || 'automation',
  name: item.task_name || item.name || `自动化任务 #${item.task_id ?? '—'}`,
  status: item.status || 'failed',
  timestamp: formatExecutionTime(item.created_at || item.timestamp),
  rawExecutionTime: item.execution_time ?? item.duration,
  duration: formatDuration(item.execution_time ?? item.duration),
  message: item.message || item.result_message || '',
});

const AutomationDashboard = () => {
  const [automationHistory, setAutomationHistory] = useState([]);
  const [runningAutomations, setRunningAutomations] = useState([]);
  const [todayExecutionCount, setTodayExecutionCount] = useState(0);
  const [isModalVisible, setIsModalVisible] = useState(false);
  const [form] = Form.useForm();
  const [loading, setLoading] = useState(false);
  const [stopLoading, setStopLoading] = useState({}); // 新增：停止按钮加载状态
  const [pendingPlan, setPendingPlan] = useState(null);
  const [retryLoading, setRetryLoading] = useState({});

  // 新增：从后端获取真实数据（替换模拟数据）
  const fetchAutomationData = async () => {
    try {
      // 获取运行中任务
      const runningRes = await fetch(`${API_BASE_URL}/running`);
      const runningData = await runningRes.json();
      if (!runningRes.ok || runningData.code !== 200) {
        throw new Error(runningData.detail || runningData.message || '无法读取运行任务');
      }
      setRunningAutomations(runningData.data || []);

      const countRes = await fetch(`${API_BASE_URL}/today_count`);
      const countData = await countRes.json();
      if (countRes.ok && countData.code === 200) {
        setTodayExecutionCount(countData.data?.today_count || 0);
      }

      // 获取历史任务
      const historyRes = await fetch(`${API_BASE_URL}/history`);
      const historyData = await historyRes.json();
      if (!historyRes.ok || historyData.code !== 200) {
        throw new Error(historyData.detail || historyData.message || '无法读取执行历史');
      }
      setAutomationHistory((historyData.data || []).map(normalizeHistoryItem));
    } catch (error) {
      console.error('获取自动化数据失败:', error);
      setAutomationHistory([]);
      setRunningAutomations([]);
      setTodayExecutionCount(0);
    }
  };

  // 替换原useEffect：优先获取真实数据，失败用模拟数据
  useEffect(() => {
    fetchAutomationData();
    // A 15-second refresh keeps the dashboard responsive without repeatedly
    // requesting task history while the user is only viewing the page.
    const interval = setInterval(fetchAutomationData, 15000);
    return () => clearInterval(interval);
  }, []);

  const automationTypes = [
    { value: 'application', label: '应用程序', icon: <DesktopOutlined /> },
    { value: 'command', label: '系统命令', icon: <CodeOutlined /> },
    { value: 'workflow', label: '多步骤本地任务', icon: <ThunderboltOutlined /> }
  ];

  // 新增：停止任务的点击事件
  const handleStopTask = async (taskId) => {
    setStopLoading(prev => ({ ...prev, [taskId]: true }));
    try {
      const response = await fetch(`${API_BASE_URL}/stop/${taskId}`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' }
      });
      const data = await response.json();
      if (response.ok && data.code === 200) {
        message.success('任务已停止');
        // 刷新数据
        fetchAutomationData();
      } else {
        message.error(`停止失败: ${data.message}`);
      }
    } catch (error) {
      message.error('停止任务失败，请检查后端服务');
    } finally {
      setStopLoading(prev => ({ ...prev, [taskId]: false }));
    }
  };

  // 优化：执行自动化任务（对接后端）
  const handleExecuteAutomation = async (values) => {
    setLoading(true);
    try {
      if (values.type === 'workflow') {
        const response = await fetch(`${API_BASE_URL}/plans/prepare`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            session_id: getLocalSessionId(),
            name: values.name,
            actions: values.actions || [],
          })
        });
        const data = await response.json();
        if (!response.ok || data.code !== 200) throw new Error(data.detail || data.message);
        setPendingPlan(data.data);
        return;
      }
      const response = await fetch(`${API_BASE_URL}/execute`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(values)
      });
      const data = await response.json();
      if (data.code === 200) {
        message.success('自动化任务执行成功');
        setIsModalVisible(false);
        form.resetFields();
        fetchAutomationData(); // 刷新数据
      } else {
        message.error(`执行失败: ${data.detail || data.message}`);
      }
    } catch (error) {
      message.error(`执行失败: ${error.message || '请检查后端服务'}`);
    } finally {
      setLoading(false);
    }
  };

  const handleTaskControl = async (taskId, action) => {
    setStopLoading((previous) => ({ ...previous, [`${action}-${taskId}`]: true }));
    try {
      const response = await fetch(`${API_BASE_URL}/${action}/${taskId}`, { method: 'POST' });
      const payload = await response.json();
      if (!response.ok || payload.code !== 200) throw new Error(payload.detail || payload.message);
      message.success(payload.message);
      fetchAutomationData();
    } catch (error) { message.error(`${action === 'pause' ? '暂停' : '继续'}失败：${error.message || '请重试'}`); }
    finally { setStopLoading((previous) => ({ ...previous, [`${action}-${taskId}`]: false })); }
  };

  const retryAutomation = async (item) => {
    if (!item.taskId) return;
    setRetryLoading((previous) => ({ ...previous, [item.id]: true }));
    try {
      const response = await fetch(`${API_BASE_URL}/retry/${item.taskId}`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ session_id: getLocalSessionId() }),
      });
      const payload = await response.json();
      if (!response.ok || payload.code !== 200) throw new Error(payload.detail || payload.message);
      message.success('已按原计划重新执行任务');
      fetchAutomationData();
    } catch (error) { message.error(`重试失败：${error.message || '请检查任务状态'}`); }
    finally { setRetryLoading((previous) => ({ ...previous, [item.id]: false })); }
  };

  const confirmWorkflow = async () => {
    if (!pendingPlan) return;
    setLoading(true);
    try {
      const response = await fetch(`${API_BASE_URL}/plans/confirm`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          session_id: getLocalSessionId(),
          confirmation_token: pendingPlan.confirmation_token,
        })
      });
      const data = await response.json();
      if (!response.ok || data.code !== 200) throw new Error(data.detail || data.message);
      message.success(data.message || '多步骤任务已启动，可在运行中任务中查看进度');
      setPendingPlan(null);
      setIsModalVisible(false);
      form.resetFields();
      fetchAutomationData();
    } catch (error) {
      message.error(`任务未完成：${error.message || '请查看执行记录'}`);
      setPendingPlan(null);
      fetchAutomationData();
    } finally {
      setLoading(false);
    }
  };

  const actionLabels = {
    launch_app: '启动软件', gui_focus: '聚焦窗口', gui_click: '点击控件', gui_type: '输入文本', wait: '等待',
  };

  const getStatusColor = (status) => {
    switch (status) {
      case 'success': return 'green';
      case 'running': return 'blue';
      case 'failed': return 'red';
      case 'stopped': return 'orange';
      default: return 'gray';
    }
  };

  const getTypeIcon = (type) => {
    const typeInfo = automationTypes.find(t => t.value === type);
    return typeInfo ? typeInfo.icon : <ThunderboltOutlined />;
  };

  const completedHistory = automationHistory.filter((item) =>
    ['success', 'failed', 'stopped'].includes(item.status)
  );
  const successRate = completedHistory.length
    ? Number(((completedHistory.filter((item) => item.status === 'success').length / completedHistory.length) * 100).toFixed(1))
    : 0;
  const durations = automationHistory
    .map((item) => Number(item.rawExecutionTime ?? 0))
    .filter((value) => Number.isFinite(value) && value >= 0);
  const averageDuration = durations.length
    ? durations.reduce((total, value) => total + value, 0) / durations.length
    : 0;

  return (
    <div>
      <div style={{ marginBottom: '16px', display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
        <Title level={3}>自动化控制面板</Title>
        <Button 
          type="primary" 
          icon={<PlayCircleOutlined />}
          onClick={() => setIsModalVisible(true)} // 该按钮原本就有事件，可正常点击
        >
          新建自动化任务
        </Button>
      </div>

      {/* 运行中的自动化任务 */}
      {runningAutomations.length > 0 && (
        <Card title="运行中的任务" style={{ marginBottom: '16px' }}>
          <List
            dataSource={runningAutomations}
            renderItem={(item) => (
              <List.Item>
                <List.Item.Meta
                  avatar={getTypeIcon(item.type)}
                  title={item.name}
                  description={
                    <div>
                      <Text type="secondary">开始时间: {item.startTime}</Text>
                      <div><Text type="secondary">当前步骤: {item.current_step || 0}/{item.total_steps || '—'} · {item.current_action || '执行中'}</Text></div>
                      <Progress 
                        percent={item.progress} 
                        size="small" 
                        style={{ marginTop: '8px' }}
                      />
                    </div>
                  }
                />
                <Space>
                  {item.state === 'paused' ? <Button type="text" size="small" icon={<CaretRightOutlined />} loading={stopLoading[`resume-${item.id}`]} onClick={() => handleTaskControl(item.id, 'resume')}>继续</Button> : <Button type="text" size="small" icon={<PauseCircleOutlined />} loading={stopLoading[`pause-${item.id}`]} onClick={() => handleTaskControl(item.id, 'pause')}>暂停</Button>}
                  <Button type="text" danger icon={<StopOutlined />} size="small" onClick={() => handleStopTask(item.id)} loading={stopLoading[item.id]}>取消</Button>
                </Space>
              </List.Item>
            )}
          />
        </Card>
      )}

      {/* 统计卡片 */}
      <Row gutter={16} style={{ marginBottom: '16px' }}>
        <Col span={6}>
          <Card>
            <Statistic
              title="今日执行次数"
              value={todayExecutionCount}
              prefix={<PlayCircleOutlined />}
            />
          </Card>
        </Col>
        <Col span={6}>
          <Card>
            <Statistic
              title="成功率"
              value={successRate}
              suffix="%"
              valueStyle={{ color: '#3f8600' }}
            />
          </Card>
        </Col>
        <Col span={6}>
          <Card>
            <Statistic
              title="平均执行时间"
              value={formatDuration(averageDuration)}
            />
          </Card>
        </Col>
        <Col span={6}>
          <Card>
            <Statistic
              title="运行中任务"
              value={runningAutomations.length}
              valueStyle={{ color: runningAutomations.length > 0 ? '#1890ff' : '#999' }}
            />
          </Card>
        </Col>
      </Row>

      {/* 自动化历史记录 */}
      <Card 
        title={
          <Space>
            <HistoryOutlined />
            <span>自动化历史记录</span>
          </Space>
        }
      >
        <List
          dataSource={automationHistory}
          renderItem={(item) => (
            <List.Item actions={item.status === 'failed' && item.taskId ? [<Button key="retry" size="small" type="link" loading={retryLoading[item.id]} onClick={() => retryAutomation(item)}>重试</Button>] : []}>
              <List.Item.Meta
                avatar={getTypeIcon(item.type)}
                title={
                  <Space>
                    <Text strong>{item.name}</Text>
                    <Tag color={getStatusColor(item.status)}>
                      {item.status === 'success' ? '成功' : 
                       item.status === 'running' ? '运行中' : 
                       item.status === 'failed' ? '失败' :
                       item.status === 'stopped' ? '已停止' : item.status}
                    </Tag>
                  </Space>
                }
                description={
                  <div>
                    <Text type="secondary">执行时间: {item.timestamp}</Text>
                    <div style={{ marginTop: '4px' }}>
                      <Text type="secondary">耗时: {item.duration}</Text>
                    </div>
                    {item.message && (
                      <div style={{ marginTop: '4px' }}>
                        <Text type="secondary">结果: {item.message}</Text>
                      </div>
                    )}
                  </div>
                }
              />
            </List.Item>
          )}
        />
      </Card>

      {/* 新建自动化任务模态框 */}
      <Modal
        title="新建自动化任务"
        open={isModalVisible}
        onCancel={() => {
          setIsModalVisible(false);
          form.resetFields();
        }}
        footer={null}
      >
        <Form
          form={form}
          layout="vertical"
          onFinish={handleExecuteAutomation}
        >
          <Form.Item
            name="type"
            label="自动化类型"
            rules={[{ required: true, message: '请选择自动化类型' }]}
          >
            <Select placeholder="选择自动化类型">
              {automationTypes.map(type => (
                <Option key={type.value} value={type.value}>
                  <Space>
                    {type.icon}
                    {type.label}
                  </Space>
                </Option>
              ))}
            </Select>
          </Form.Item>

          <Form.Item
            name="name"
            label="任务名称"
            rules={[{ required: true, message: '请输入任务名称' }]}
          >
            <Input placeholder="输入任务名称" />
          </Form.Item>

          <Form.Item noStyle shouldUpdate={(previous, current) => previous.type !== current.type}>
            {({ getFieldValue }) => getFieldValue('type') === 'workflow' ? (
              <>
                <Text type="secondary">
                  每个步骤都将在执行前统一展示给你确认；密码、验证码、坐标点击和任意脚本不支持自动执行。
                </Text>
                <Form.List name="actions" initialValue={[{ type: 'launch_app' }]}>
                  {(fields, { add, remove }) => (
                    <div style={{ marginTop: 12 }}>
                      {fields.map((field, index) => (
                        <Card key={field.key} size="small" title={`第 ${index + 1} 步`} style={{ marginBottom: 10 }} extra={fields.length > 1 && (
                          <Button type="text" danger icon={<DeleteOutlined />} onClick={() => remove(field.name)} />
                        )}>
                          <Form.Item name={[field.name, 'type']} rules={[{ required: true, message: '请选择步骤类型' }]}>
                            <Select placeholder="选择步骤类型">
                              <Option value="launch_app">启动软件</Option>
                              <Option value="gui_focus">聚焦窗口</Option>
                              <Option value="gui_click">点击命名控件</Option>
                              <Option value="gui_type">向命名输入框输入文本</Option>
                              <Option value="wait">等待</Option>
                            </Select>
                          </Form.Item>
                          <Form.Item name={[field.name, 'app_name']} label="软件名称（仅“启动软件”使用）">
                            <Input placeholder="例如：notepad、chrome、word" />
                          </Form.Item>
                          <Form.Item name={[field.name, 'window']} label="窗口标题（界面操作使用）">
                            <Input placeholder="例如：记事本" />
                          </Form.Item>
                          <Form.Item name={[field.name, 'control']} label="控件名称（点击/输入使用）">
                            <Input placeholder="例如：文件、编辑" />
                          </Form.Item>
                          <Form.Item name={[field.name, 'text']} label="输入内容（仅输入文本使用）">
                            <Input placeholder="不支持密码或验证码" />
                          </Form.Item>
                          <Form.Item name={[field.name, 'seconds']} label="等待秒数（仅等待使用）">
                            <Input type="number" min="0.2" max="10" placeholder="例如：2" />
                          </Form.Item>
                        </Card>
                      ))}
                      <Button type="dashed" block icon={<PlusOutlined />} onClick={() => add({ type: 'wait', seconds: 1 })}>
                        添加步骤
                      </Button>
                    </div>
                  )}
                </Form.List>
              </>
            ) : (
              <Form.Item name="parameters" label="参数配置">
                <Input.TextArea
                  placeholder={'应用示例：{"app_name":"chrome"}；命令示例：{"command":"notepad.exe"}'}
                  rows={4}
                />
              </Form.Item>
            )}
          </Form.Item>

          <Form.Item>
            <Space style={{ width: '100%', justifyContent: 'flex-end' }}>
              <Button onClick={() => setIsModalVisible(false)}>
                取消
              </Button>
              <Button 
                type="primary" 
                htmlType="submit"
                loading={loading}
                icon={<PlayCircleOutlined />}
              >
                执行任务
              </Button>
            </Space>
          </Form.Item>
        </Form>
      </Modal>
      <Modal
        title="确认执行多步骤任务"
        open={Boolean(pendingPlan)}
        okText="确认并执行"
        cancelText="取消"
        confirmLoading={loading}
        onOk={confirmWorkflow}
        onCancel={() => setPendingPlan(null)}
      >
        <p>任务“{pendingPlan?.task_name}”将按以下顺序执行；任一步失败会立即停止。</p>
        <List
          size="small"
          bordered
          dataSource={pendingPlan?.actions || []}
          renderItem={(action, index) => (
            <List.Item>
              <Text strong>第 {index + 1} 步：{actionLabels[action.type] || action.type}</Text>
              <Text type="secondary">
                {action.app_name || action.window || (action.seconds ? `${action.seconds} 秒` : '')}
              </Text>
            </List.Item>
          )}
        />
      </Modal>
    </div>
  );
};

export default AutomationDashboard;
