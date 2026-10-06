import asyncio
from fastapi import APIRouter, Query
from services.activity_service import ActivityService


def create_activity_router(**providers):
    router = APIRouter(tags=['activity-v2'])
    service = ActivityService(**providers)

    @router.get('/api/v2/activity')
    async def activity(limit: int = Query(100, ge=1, le=200), view: str = Query('events', pattern='^(events|tasks)$'),
                       page: int = Query(1, ge=1, le=10000)):
        if view == 'tasks':
            return {'data': await asyncio.to_thread(service.task_history, limit, page)}
        return {'data': await asyncio.to_thread(service.snapshot, limit)}

    return router
