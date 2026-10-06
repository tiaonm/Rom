"""大白话到两种固定工具：澄清和预览不持有执行授权，确认才写入任务锚点。"""
import hashlib
import re
import time
import uuid

from services.pdf_organizer_service import PdfOrganizerService, canonical


class ActionDialogueService:
    MAX_TURNS = 8

    def __init__(self, orchestrator_provider, registry, secret):
        self.provider = orchestrator_provider
        self.registry = registry
        # 使用独立用途的签名密钥；草案票据不能拿到 PDF 确认或审批接口使用。
        self.tickets = PdfOrganizerService(secret + ':action-dialogue-v1')
        self.pdf = PdfOrganizerService(secret)

    @staticmethod
    def classify(text):
        lower = text.lower().strip()
        # 解释概念仍交给普通对话；仅明确要求分析/汇总本地对象才进入执行澄清。
        if re.match(r'^(?:请|帮我|麻烦|给我|先|\s)*(?:总结|汇总|分析|检查|阅读|梳理)', lower):
            if re.search(r'项目|代码|仓库', lower):
                return 'project.inspect'
            if re.search(r'资料|文档|文件|目录|报告', lower):
                return 'materials.digest'
        if re.search(r'(整理|归档|分类|收拾|organize|archive)', lower) and re.search(r'pdf|文件|资料|文档', lower):
            return 'file.organize'
        if re.match(r'^(?:请|帮我|麻烦|可以|能不能|帮忙|给我|一下|\s)*(?:打开|启动|运行|launch|open)\s*', lower):
            # 网页仍属于原有网页入口；不要把网址当可执行程序。
            if not re.search(r'https?://|网站|网页', lower):
                return 'application.launch'
        return None

    def applications(self, query):
        query = query.casefold().strip()
        prefs = self.registry.load_preferences()
        aliases = prefs.get('aliases', {})
        rows = []
        for name, path in self.registry.get_index().items():
            label = str(aliases.get(name) or name)
            if query and query not in name.casefold() and query not in label.casefold():
                continue
            identity = self.registry.application_id(name, path)
            rows.append({'application_id': identity, 'name': name, 'label': label, 'path': path,
                         'whitelisted': self.registry.get_allowed(identity) is not None})
            if len(rows) >= 30:
                break
        return rows

    def turn(self, text, token=None, selections=None):
        selections = selections or {}
        if token:
            draft = self.tickets.verify(token)
            if draft.get('type') != 'dialogue' or time.time() - draft['created_at'] > 1800:
                raise ValueError('对话草案已过期，请重新提出任务')
            draft.pop('preview', None)
            # 用户可在确认前纠正“资料/项目”类型；切换不能复用旧读取许可。
            selected = selections.get('template_id')
            reports = {'materials.digest', 'project.inspect'}
            if selected and selected != draft['template_id']:
                if selected not in reports or draft['template_id'] not in reports:
                    raise ValueError('此草案不能切换到另一执行能力，请重新提出任务')
                draft['template_id'] = selected
                draft['slots'].pop('allow_read', None)
        else:
            kind = selections.get('template_id') or self.classify(text)
            if not kind:
                return {'handled': False}
            draft = {'type': 'dialogue', 'id': str(uuid.uuid4()), 'goal': text[:4000],
                     'template_id': kind, 'turns': 0, 'created_at': time.time(), 'slots': {}}
        draft['turns'] += 1
        if text.strip() in {'取消', '算了', '停止', '不做了', 'cancel'}:
            return {'handled': True, 'status': 'cancelled', 'message': '已取消这份草案，没有执行任何操作。'}
        if draft['turns'] > self.MAX_TURNS:
            return {'handled': True, 'status': 'budget_exhausted', 'message': '本次澄清已达到 8 轮，请重新简要描述任务。尚未执行。'}
        slots = draft['slots']
        # 明显越出固定场景的要求必须说明不支持，不能静默忽略后执行部分指令。
        scope_text = re.sub(r'不要覆盖|不覆盖|禁止覆盖|不递归|不要删除|不删除', '', text)
        if re.search(r'删除|覆盖|递归|所有子目录|管理员|跳过审批|无需审批|不需要审批|自动批准|执行代码|powershell|cmd\.exe', scope_text, re.I):
            return self.reply(draft, 'needs_clarification', '本阶段支持启动一个已授信应用，或整理当前目录 PDF（不覆盖、不递归）。请重新描述符合这些范围的任务。', blocked=True)
        if draft['template_id'] in {'materials.digest', 'project.inspect'}:
            # 路径只是待确认资源，提供路径不等于允许读取文件正文。
            paths = re.findall(r'["“]([A-Za-z]:[\\/][^"”\n]+)["”]', text)
            if not paths and re.fullmatch(r'[A-Za-z]:[\\/][^\n]+', text.strip()):
                paths = [text.strip()]
            root = selections.get('root_path') or (paths[0] if len(paths) == 1 else None)
            if root and root != slots.get('root_path'):
                slots['root_path'] = root
                slots.pop('allow_read', None)
            if not slots.get('root_path'):
                return self.reply(draft, 'needs_clarification', '请提供要读取的本机目录完整路径；不会修改文件，读取前还需你明确确认。', field='root_path')
            if selections.get('allow_read') is True:
                slots['allow_read'] = True
            if not slots.get('allow_read'):
                return self.reply(draft, 'needs_clarification', '请确认允许读取此目录并在本机保存来源摘要。此步骤不发送资料到云端。', field='allow_read')
            intent = self.provider()._validate_intent(draft['template_id'], {'root_path': slots['root_path'], 'allow_read': True})
            draft['preview'] = {'intent': intent,
                'summary': ('只读分析项目：' if draft['template_id'] == 'project.inspect' else '只读汇总资料：') + intent['root_path'],
                'acceptance': ['报告来源通过独立验证', '用户确认报告覆盖所需资料；不把技术验证等同于语义正确']}
        elif draft['template_id'] == 'application.launch':
            query = re.sub(r'^(?:请|帮我|麻烦|可以|能不能|帮忙|给我|一下|\s)*(?:打开|启动|运行|launch|open)\s*', '', text, flags=re.I)
            query = re.sub(r'(一下|吧|好吗|可以吗|。|！|？|\?)$', '', query).strip()
            if query and query not in {'确认', '继续'}:
                slots['query'] = query
                slots.pop('application_id', None)
            choices = self.applications(slots.get('query', ''))
            identity = selections.get('application_id') or slots.get('application_id')
            # 下拉框选择必须来自服务端当前索引；扫描发现不等于持久授信。
            if selections.get('application_id'):
                choices = self.applications('')
                entry = self.registry.get_allowed(identity)
                chosen = next((c for c in choices if c['application_id'] == identity), None)
                if chosen is None and entry:
                    chosen = {'application_id': identity, 'name': entry['name'], 'label': entry['name'], 'path': entry['path'], 'whitelisted': True}
            else:
                chosen = next((c for c in choices if c['application_id'] == identity), None)
                if chosen is None and len(choices) == 1:
                    chosen = choices[0]
            if not chosen:
                return self.reply(draft, 'needs_clarification', '请选择要启动的软件。没有匹配结果时请补充软件名称，或先到资源中心扫描。', applications=choices, field='application_id')
            if not chosen['whitelisted']:
                return self.reply(draft, 'needs_clarification', f"已找到 {chosen['label']}，但尚未授信。请在资源中心核对授信后重试。", applications=choices, field='application_id')
            slots['application_id'] = chosen['application_id']
            draft['preview'] = {'intent': {'application_id': chosen['application_id'], 'arguments': []},
                'summary': f"启动 {chosen['label']}，不附加命令参数。", 'application': chosen,
                'acceptance': ['目标应用启动通过独立验证', '用户确认打开的是所需应用']}
        else:
            paths = re.findall(r'["“]([A-Za-z]:[\\/][^"”\n]+)["”]', text)
            if not paths and re.fullmatch(r'[A-Za-z]:[\\/][^\n]+', text.strip()):
                paths = [text.strip()]
            if not paths:
                paths = re.findall(r'([A-Za-z]:[\\/][^\s"“”，,。]+)', text)
            if len(paths) == 1:
                slots['root_path'] = paths[0]
            if '文件名' in text:
                slots['date_source'] = 'filename'
            elif '修改时间' in text or '最后修改' in text:
                slots['date_source'] = 'modified_time'
            for key in ('root_path', 'date_source', 'missing_policy', 'conflict_policy'):
                if key in selections:
                    slots[key] = selections[key]
            if not slots.get('root_path'):
                return self.reply(draft, 'needs_clarification', '要整理哪个文件夹里的 PDF？请选择目录，或直接发送完整路径。只处理该目录，不包含子文件夹。', field='root_path')
            if not slots.get('date_source'):
                return self.reply(draft, 'needs_clarification', '按什么日期分月份：文件名里的年月，还是文件最后修改时间？日期不明确或同名时默认保持原位，并列出原因。', field='date_source')
            preview = self.pdf.preview(draft['id'], 1, slots, anchor_binding=None)
            if preview['status'] != 'ready':
                return self.reply(draft, preview['status'], '当前没有可执行的整理方案，请查看跳过原因或调整目录和规则。', rows=preview['proposal']['organizer_metadata']['rows'])
            draft['preview'] = {**preview['proposal'], 'summary': f"整理 {preview['planned']} 个 PDF，{preview['skipped']} 个保持原位。",
                'acceptance': ['确认清单中的文件移动通过独立验证', '跳过文件保持原位', '用户确认整理结果符合要求']}
        return self.reply(draft, 'preview_ready', '请核对下面的方案和验收条件。确认方案后会安全预演，真实操作仍会单独请求审批。', preview=draft['preview'])

    def reply(self, draft, status, message, **details):
        return {'handled': True, 'status': status, 'message': message, 'token': self.tickets.sign(draft),
                'draft_id': draft['id'], 'turns_remaining': max(0, self.MAX_TURNS-draft['turns']),
                'template_id': draft['template_id'], 'slots': draft['slots'], **details}

    def confirm(self, token, actor):
        from infrastructure.orchestration_store import OrchestrationNotFoundError
        draft = self.tickets.verify(token)
        preview = draft.get('preview')
        if draft.get('type') != 'dialogue' or not preview:
            raise ValueError('请先完成澄清并生成预览')
        service = self.provider()
        if service is None:
            raise ValueError('任务服务尚未初始化')
        # 同一草案只对应一个任务。重复点击或网络回放不会启动第二个任务。
        key = 'dialogue-' + draft['id']
        created = service.tasks.create_task(goal=draft['goal'], idempotency_key=key,
            correlation_id=key, actor_id=actor)
        task = created.task
        # 相同目录/方案可以属于不同用户任务；全局幂等键必须包含草案身份。
        # 仅哈希 preview 会让第二次提出相同需求与第一次任务冲突。
        spec_key = 'dialogue-plan-' + hashlib.sha256(canonical({'draft_id': draft['id'], 'preview': preview})).hexdigest()[:32]
        legacy_key = 'dialogue-plan-' + hashlib.sha256(canonical(preview)).hexdigest()[:32]
        try:
            existing = service.store.get_for_task(task.task_id)
        except OrchestrationNotFoundError:
            existing = None
        if existing is not None:
            if existing.idempotency_key not in {spec_key, legacy_key}:
                raise ValueError('此草案已经确认了另一份方案，请创建新任务')
            if service.tasks.list_steps(task.task_id):
                return service.snapshot(task.task_id)
        if existing is None:
            if draft['template_id'] == 'file.organize':
                self.pdf.recheck(preview)
            elif draft['template_id'] == 'application.launch' and not self.registry.get_allowed(preview['intent']['application_id']):
                raise ValueError('应用授信或文件已变化，请重新选择')
            service.anchors.revise(task.task_id, expected_version=0,
                frame={'current_understanding': preview['summary'],
                       'confirmed_decisions': [preview['summary']],
                       # 使用已有契约编译器能执行的约束，不能把普通描述伪装成已检查的硬约束。
                       'hard_constraints': (['不覆盖', 'runtime<=600', 'root=' + preview['intent']['root_path']]
                           if draft['template_id'] == 'file.organize' else
                           ['read_only=true', 'runtime<=600', 'root=' + preview['intent']['root_path']]
                           if draft['template_id'] in {'materials.digest', 'project.inspect'} else
                           ['allowlist=true', 'shell=false', 'arguments<=0', 'application=' + preview['intent']['application_id']]),
                       'prohibitions': ['不得扩大资源范围或自动批准'],
                       'entities': [{'entity_id': 'target', 'label': '本次操作目标', 'entity_type': draft['template_id'],
                                     'value': preview['intent'].get('root_path') or preview['application']['path'],
                                     'source': 'user_confirmed_dialogue', 'confidence': 1.0}]},
                contract={'acceptance_conditions': preview['acceptance'], 'completion_definition': '机器验证通过且用户确认结果'},
                idempotency_key=spec_key, correlation_id=key, actor_id=actor)
        return service.start_for_task(task.task_id, expected_version=service.tasks.get_task(task.task_id).version,
            template_id=draft['template_id'], intent=preview['intent'],
            organizer_metadata=preview.get('organizer_metadata'), max_runtime_seconds=600,
            idempotency_key=spec_key, correlation_id=key, actor_id=actor)
