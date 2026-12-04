"""
User Settings and BYOK API Keys API Router.
Pure HTTP transport layer — delegates to UserSettingsService (SRP + DIP).
"""
from typing import Any
from uuid import UUID

from backend.app.api.deps import get_current_user, get_user_settings_service
from backend.app.core.exceptions import ResourceNotFoundError
from backend.app.domain.memory.schemas import (
    MemoryAuditLogResponse,
    MemoryEpisodeResponse,
    MemoryItemResponse,
    MemoryProcedureResponse,
    MemoryWorkingSetResponse,
)
from backend.app.domain.user.models import User
from backend.app.domain.user.schemas import (
    APIKeyCreate,
    APIKeyResponse,
    UserMemoryCreate,
    UserMemoryResponse,
    UserSettingsResponse,
    UserSettingsUpdate,
)
from backend.app.services.settings.service import UserSettingsService
from fastapi import APIRouter, Depends, HTTPException, Query, status

router = APIRouter(prefix="/settings", tags=["settings"])


@router.get("", response_model=UserSettingsResponse)
async def get_settings(
    current_user: User = Depends(get_current_user),
    settings_svc: UserSettingsService = Depends(get_user_settings_service),
):
    return await settings_svc.get_settings(current_user.id)


@router.put("", response_model=UserSettingsResponse)
async def update_settings(
    settings_in: UserSettingsUpdate,
    current_user: User = Depends(get_current_user),
    settings_svc: UserSettingsService = Depends(get_user_settings_service),
):
    return await settings_svc.update_settings(current_user.id, settings_in)


@router.get("/memories", response_model=list[UserMemoryResponse])
async def list_memories(
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0, le=1000000),
    current_user: User = Depends(get_current_user),
    settings_svc: UserSettingsService = Depends(get_user_settings_service),
):
    return await settings_svc.list_memories(current_user.id, limit=limit, offset=offset)


@router.post("/memories", response_model=UserMemoryResponse, status_code=status.HTTP_201_CREATED)
async def add_memory(
    mem_in: UserMemoryCreate,
    current_user: User = Depends(get_current_user),
    settings_svc: UserSettingsService = Depends(get_user_settings_service),
):
    return await settings_svc.add_memory(current_user.id, mem_in)


@router.delete("/memories/{memory_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_memory(
    memory_id: UUID,
    current_user: User = Depends(get_current_user),
    settings_svc: UserSettingsService = Depends(get_user_settings_service),
):
    try:
        await settings_svc.delete_memory(current_user.id, memory_id)
    except ResourceNotFoundError as exc:
        raise HTTPException(status_code=404, detail=exc.message)


@router.get("/memories/{memory_id}/history", response_model=list[dict[str, Any]])
async def get_memory_history(
    memory_id: UUID,
    current_user: User = Depends(get_current_user),
    settings_svc: UserSettingsService = Depends(get_user_settings_service),
):
    try:
        return await settings_svc.get_memory_history(current_user.id, memory_id)
    except ResourceNotFoundError as exc:
        raise HTTPException(status_code=404, detail=exc.message)


@router.get("/memory/items", response_model=list[MemoryItemResponse])
async def list_memory_items(
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0, le=1000000),
    include_archived: bool = Query(default=False),
    current_user: User = Depends(get_current_user),
    settings_svc: UserSettingsService = Depends(get_user_settings_service),
):
    return await settings_svc.list_memory_items(
        current_user.id,
        limit=limit,
        offset=offset,
        include_archived=include_archived,
    )


@router.get("/memory/episodes", response_model=list[MemoryEpisodeResponse])
async def list_memory_episodes(
    conversation_id: UUID | None = Query(default=None),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0, le=1000000),
    include_archived: bool = Query(default=False),
    current_user: User = Depends(get_current_user),
    settings_svc: UserSettingsService = Depends(get_user_settings_service),
):
    return await settings_svc.list_memory_episodes(
        current_user.id,
        conversation_id=conversation_id,
        limit=limit,
        offset=offset,
        include_archived=include_archived,
    )


@router.get("/memory/procedures", response_model=list[MemoryProcedureResponse])
async def list_memory_procedures(
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0, le=1000000),
    include_archived: bool = Query(default=False),
    current_user: User = Depends(get_current_user),
    settings_svc: UserSettingsService = Depends(get_user_settings_service),
):
    return await settings_svc.list_memory_procedures(
        current_user.id,
        limit=limit,
        offset=offset,
        include_archived=include_archived,
    )


@router.get("/memory/working", response_model=list[MemoryWorkingSetResponse])
async def list_memory_working_sets(
    conversation_id: UUID | None = Query(default=None),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0, le=1000000),
    include_archived: bool = Query(default=False),
    current_user: User = Depends(get_current_user),
    settings_svc: UserSettingsService = Depends(get_user_settings_service),
):
    return await settings_svc.list_memory_working_sets(
        current_user.id,
        conversation_id=conversation_id,
        limit=limit,
        offset=offset,
        include_archived=include_archived,
    )


@router.get("/memory/audit", response_model=list[MemoryAuditLogResponse])
async def list_memory_audit(
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0, le=1000000),
    current_user: User = Depends(get_current_user),
    settings_svc: UserSettingsService = Depends(get_user_settings_service),
):
    return await settings_svc.list_memory_audit(current_user.id, limit=limit, offset=offset)


@router.get("/keys", response_model=list[APIKeyResponse])
async def list_api_keys(
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0, le=1000000),
    current_user: User = Depends(get_current_user),
    settings_svc: UserSettingsService = Depends(get_user_settings_service),
):
    return await settings_svc.list_api_keys(current_user.id, limit=limit, offset=offset)


@router.post("/keys", response_model=APIKeyResponse, status_code=status.HTTP_201_CREATED)
async def save_api_key(
    key_in: APIKeyCreate,
    current_user: User = Depends(get_current_user),
    settings_svc: UserSettingsService = Depends(get_user_settings_service),
):
    return await settings_svc.save_api_key(
        current_user.id, key_in.provider, key_in.key_value, key_in.label
    )


@router.delete("/keys/{key_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_api_key(
    key_id: UUID,
    current_user: User = Depends(get_current_user),
    settings_svc: UserSettingsService = Depends(get_user_settings_service),
):
    try:
        await settings_svc.delete_api_key(current_user.id, key_id)
    except ResourceNotFoundError as exc:
        raise HTTPException(status_code=404, detail=exc.message)
