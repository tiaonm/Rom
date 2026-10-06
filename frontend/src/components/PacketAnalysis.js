import React from 'react';
import { Alert, Button, Space } from 'antd';

// Explicit unavailable screen also protects stale navigation state/deep links.
export default function PacketAnalysis({ onOpenSecurity, onOpenSystem }) {
  return <section aria-label="网络态势（待开放）">
    <Alert showIcon type="info" message="网络采集与抓包尚未开放"
      description="当前 V2 没有发布网络采集执行接口。本页不会扫描网络、启动程序或将空数据当成检测通过。" />
    <Space><Button disabled>开始抓包（待开放）</Button>
      {onOpenSecurity && <Button onClick={onOpenSecurity}>安全事件与审计</Button>}
      {onOpenSystem && <Button onClick={onOpenSystem}>系统监控</Button>}</Space>
  </section>;
}
