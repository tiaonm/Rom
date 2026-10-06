"""统一有限能力计划；目录、应用和移动清单必须由宿主确认，不接受嵌套执行。"""
import re

CAPABILITIES = {
    'materials.digest': '资料汇总',
    'project.inspect': '项目只读分析',
    'application.launch': '已授信应用启动',
    'file.organize': '精确清单文件整理',
}


def draft_sequence(goal):
    """有限意图草案，不读文件、不调用模型、不把文字中的路径变成权限。"""
    if not isinstance(goal, str) or not goal.strip() or len(goal) > 2000:
        return {'status': 'needs_clarification', 'questions': ['请说明目标及先后顺序。'], 'execution_authorized': False}
    if any(word in goal for word in ('删除', '执行命令', '安装', '修改代码', '编写代码')):
        return {'status': 'needs_clarification', 'questions': ['包含未发布能力；目前仅支持资料汇总、项目只读分析、已授信应用启动和清单整理。'], 'execution_authorized': False}
    parts = [p.strip() for p in re.split(r'然后|接着|再|→', goal) if p.strip()]
    actions = []
    for part in parts:
        candidates = []
        for tool, words in (
            ('file.organize', ('整理', '移动', '归档')),
            ('materials.digest', ('汇总', '总结', '摘要')),
            ('project.inspect', ('分析项目', '分析代码', '检查项目', '检查代码')),
            ('application.launch', ('打开', '启动')),
        ):
            if any(word in part for word in words):
                candidates.append(tool)
        if len(candidates) != 1 or len(actions) >= 3:
            return {'status': 'needs_clarification', 'questions': ['请使用“先……然后……”明确至多三项能力，或在表单中手动选择。'], 'execution_authorized': False}
        actions.append({'tool_id': candidates[0]})
    return {'status': 'draft', 'actions': actions, 'questions': ['请逐项填写并确认目录、应用或移动清单；草案没有执行授权。'], 'execution_authorized': False}


def validate_actions(intent, validate_single):
    if not isinstance(intent, dict) or set(intent) != {'actions'}:
        raise ValueError('组合计划仅接受 actions')
    actions = intent['actions']
    if not isinstance(actions, list) or not 1 <= len(actions) <= 3:
        raise ValueError('一次计划限 1 到 3 项能力，信息不足请先澄清')
    normalized = []
    for item in actions:
        if (not isinstance(item, dict) or set(item) != {'tool_id', 'intent'}
                or not isinstance(item.get('tool_id'), str) or item['tool_id'] not in CAPABILITIES):
            raise ValueError('未知能力或非法计划字段；不能传入命令、审批或嵌套计划')
        expected = ({'application_id', 'arguments'} if item['tool_id'] == 'application.launch' else
                    {'root_path', 'moves'} if item['tool_id'] == 'file.organize' else {'root_path', 'allow_read'})
        if not isinstance(item['intent'], dict) or set(item['intent']) != expected:
            raise ValueError('能力输入缺少确认参数或含有未支持字段')
        normalized.append({'tool_id': item['tool_id'], 'intent': validate_single(item['tool_id'], item['intent'])})
    return {'actions': normalized}
