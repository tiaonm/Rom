"""Project-owned V2 network authorization and public search; no V1 forwarding."""
import asyncio
from typing import Literal
from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from services.network_search_service import SearchDenied

class GrantSearch(BaseModel):
    model_config = ConfigDict(extra='forbid')
    provider: Literal['bing', 'google'] = 'bing'
    confirmed: bool = Field(False, strict=True)

class SearchRequest(GrantSearch):
    query: str = Field(min_length=1, max_length=300)
    request_id: str = Field(pattern=r'^[a-f0-9]{32}$')

def create_network_search_router(service):
    router = APIRouter(tags=['network-v2'])

    @router.get('/api/v2/permissions/network_search')
    async def search_permission(local_session: str = Header(alias='X-Local-Control-Session')):
        return {'code': 200, 'data': service.status(local_session)}

    @router.post('/api/v2/permissions/network_search/grant')
    async def grant_search(request: GrantSearch, local_session: str = Header(alias='X-Local-Control-Session')):
        try:
            return {'code': 200, 'data': service.grant(local_session, request.provider, request.confirmed)}
        except SearchDenied as exc:
            raise HTTPException(409, str(exc)) from exc

    @router.post('/api/v2/permissions/network_search/revoke')
    async def revoke_search(local_session: str = Header(alias='X-Local-Control-Session')):
        return {'code': 200, 'data': service.revoke(local_session)}

    @router.post('/api/v2/network/search')
    async def search(request: SearchRequest, local_session: str = Header(alias='X-Local-Control-Session')):
        try:
            result = await asyncio.to_thread(service.search, local_session, **request.model_dump())
            return {'code': 200, 'data': result}
        except SearchDenied as exc:
            raise HTTPException(409, str(exc)) from exc

    return router
