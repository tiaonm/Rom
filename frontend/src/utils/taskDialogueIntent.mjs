/** 仅识别明确的任务控制短句，不能把“如何停止任务”等普通问题当成取消指令。 */
export function taskFollowup(text) {
  const value = text.trim().replace(/[。！？?!]+$/, '');
  if (/^(?:请问)?(?:如何|怎么|怎样)(?:取消|停止)(?:当前|这个|本次)?任务$/.test(value)) return 'cancel_help';
  if (/^(?:请|帮我)?(?:取消|停止)(?:当前|这个|本次)?(?:任务)?$/.test(value)) return 'cancel';
  if (/^(?:(?:当前|这个|本次)?任务)?(?:进度|结果)(?:怎么样|如何|是什么|呢)?$/.test(value) || /^(?:做完了吗|完成了吗|做到哪了)$/.test(value)) return 'status';
  if (/^(?:请|帮我)?(?:把)?(?:当前|这个|本次)?任务(?:改成|换成|修改为)/.test(value)) return 'change';
  return null;
}
