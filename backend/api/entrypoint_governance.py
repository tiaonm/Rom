"""V2-only HTTP boundary. Retirement never forwards to a new executor."""
from starlette.responses import JSONResponse
from api.v2.route_policy import LOCAL_ROUTES, TRUSTED_ROUTES


def classify_entry(method, path):
    if path == '/api/v1' or path.startswith('/api/v1/'):
        return 'retired', '旧版接口已移除，请刷新界面使用 V2'
    if not path.startswith('/api/'):
        return 'system', '健康检查或框架入口'
    if (method, path) in LOCAL_ROUTES:
        return 'local-management', '本机会话鉴权、资源范围检查及审计；不代表代码执行授权'
    if (method, path) in TRUSTED_ROUTES:
        return 'trusted-v2', '任务域策略、审批、预算和验证'
    return 'denied', '该能力尚未纳入 V2 执行链路；请使用可信任务入口'


class EntryPointGovernance:
    def __init__(self, app, *, routes):
        self.app = app
        self.routes = routes

    async def __call__(self, scope, receive, send):
        if scope['type'] == 'http' and scope.get('path', '').startswith('/api/'):
            path = scope['path'].rstrip('/')
            method = scope['method']
            if path == '/api/v1' or path.startswith('/api/v1/'):
                response = JSONResponse(status_code=410, content={
                    'code': 410, 'error_code': 'API_VERSION_RETIRED',
                    'message': 'V1 接口已移除，请刷新页面或升级桌面客户端。', 'data': {'executed': False}},
                    headers={'Cache-Control': 'no-store'})
                await response(scope, receive, send)
                return
            template = None
            for route in self.routes:
                if (hasattr(route, 'path_regex') and route.path_regex.fullmatch(path)
                        and method in (getattr(route, 'methods', None) or ())):
                    template = route.path
                    break
            decision, reason = classify_entry(method, template or path)
            if method != 'OPTIONS' and (template is None or decision == 'denied'):
                response = JSONResponse(status_code=403, content={
                    'code': 403, 'error_code': 'POLICY_DENIED', 'message': reason,
                    'data': {'executed': False, 'next': '请使用已发布的 V2 可信任务入口'}})
                await response(scope, receive, send)
                return
        await self.app(scope, receive, send)


def install_entrypoint_governance(app):
    app.add_middleware(EntryPointGovernance, routes=app.routes)
