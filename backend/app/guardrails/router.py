import json
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_db, require_role
from app.core.exceptions import NotFoundError
from app.core.security import TokenData
from app.guardrails import (
    Guardrail,
    GuardrailConfig,
    GuardrailFinding,
    GuardrailSeverity,
    GuardrailStatus,
    GuardrailType,
)
from app.repositories.base import BaseRepository

router = APIRouter()


class GuardrailCreate(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    description: str | None = Field(default=None, max_length=2000)
    guardrail_type: GuardrailType
    severity: GuardrailSeverity = GuardrailSeverity.MEDIUM
    pattern: str | None = Field(default=None, max_length=500)
    configuration: dict[str, Any] | None = None


class GuardrailConfigCreate(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    guardrail_type: GuardrailType
    enabled: bool = True
    block_on_match: bool = True
    confidence_threshold: float = Field(default=0.8, ge=0.0, le=1.0)
    configuration: dict[str, Any] | None = None


class GuardrailUpdate(BaseModel):
    name: str | None = None
    description: str | None = None
    severity: GuardrailSeverity | None = None
    pattern: str | None = None
    status: GuardrailStatus | None = None
    configuration: dict[str, Any] | None = None


@router.get("/findings")
async def list_findings(
    db: AsyncSession = Depends(get_db),
    current_user: TokenData = Depends(require_role(["admin", "safety_engineer", "viewer"])),
):
    finding_repo = BaseRepository(GuardrailFinding, db)
    findings = await finding_repo.list()
    return findings


@router.get("/config")
async def list_guardrail_configs(
    db: AsyncSession = Depends(get_db),
    current_user: TokenData = Depends(require_role(["admin", "safety_engineer", "viewer"])),
):
    config_repo = BaseRepository(GuardrailConfig, db)
    configs = await config_repo.list()
    return configs


@router.post("/config", status_code=201)
async def create_guardrail_config(
    config_data: GuardrailConfigCreate,
    db: AsyncSession = Depends(get_db),
    current_user: TokenData = Depends(require_role(["admin"])),
):
    values = config_data.model_dump()
    if values["configuration"] is not None:
        values["configuration"] = json.dumps(values["configuration"], sort_keys=True)
    config = GuardrailConfig(**values)
    config_repo = BaseRepository(GuardrailConfig, db)
    await config_repo.create(config)
    return config


@router.get("", include_in_schema=False)
@router.get("/")
async def list_guardrails(
    db: AsyncSession = Depends(get_db),
    current_user: TokenData = Depends(require_role(["admin", "safety_engineer", "viewer"])),
):
    guardrail_repo = BaseRepository(Guardrail, db)
    guardrails = await guardrail_repo.list()
    return guardrails


@router.post("", status_code=201, include_in_schema=False)
@router.post("/", status_code=201)
async def create_guardrail(
    guardrail_data: GuardrailCreate,
    db: AsyncSession = Depends(get_db),
    current_user: TokenData = Depends(require_role(["admin", "safety_engineer"])),
):
    guardrail = Guardrail(
        name=guardrail_data.name,
        description=guardrail_data.description,
        guardrail_type=guardrail_data.guardrail_type,
        severity=guardrail_data.severity,
        pattern=guardrail_data.pattern,
        configuration=(
            json.dumps(guardrail_data.configuration, sort_keys=True)
            if guardrail_data.configuration is not None
            else None
        ),
    )
    guardrail_repo = BaseRepository(Guardrail, db)
    await guardrail_repo.create(guardrail)
    return guardrail


@router.get("/{guardrail_id}")
async def get_guardrail(
    guardrail_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: TokenData = Depends(require_role(["admin", "safety_engineer", "viewer"])),
):
    guardrail_repo = BaseRepository(Guardrail, db)
    guardrail = await guardrail_repo.get(guardrail_id)
    if not guardrail:
        raise NotFoundError("Guardrail", str(guardrail_id))
    return guardrail


@router.put("/{guardrail_id}")
async def update_guardrail(
    guardrail_id: UUID,
    guardrail_data: GuardrailUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: TokenData = Depends(require_role(["admin", "safety_engineer"])),
):
    guardrail_repo = BaseRepository(Guardrail, db)
    guardrail = await guardrail_repo.get(guardrail_id)
    if not guardrail:
        raise NotFoundError("Guardrail", str(guardrail_id))

    update_data = guardrail_data.model_dump(exclude_unset=True)
    if update_data.get("configuration") is not None:
        update_data["configuration"] = json.dumps(
            update_data["configuration"], sort_keys=True
        )
    for key, value in update_data.items():
        setattr(guardrail, key, value)

    db.add(guardrail)
    await db.commit()
    await db.refresh(guardrail)
    return guardrail


@router.delete("/{guardrail_id}", status_code=204)
async def delete_guardrail(
    guardrail_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: TokenData = Depends(require_role(["admin"])),
):
    guardrail_repo = BaseRepository(Guardrail, db)
    guardrail = await guardrail_repo.get(guardrail_id)
    if not guardrail:
        raise NotFoundError("Guardrail", str(guardrail_id))
    await guardrail_repo.delete(guardrail_id)
    await db.commit()
