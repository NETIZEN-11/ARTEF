import csv
import hashlib
import io
import json
import math
import random
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, File, Query, UploadFile
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_db, require_role
from app.core.config import get_settings
from app.core.exceptions import NotFoundError, ValidationError
from app.core.logging import get_logger
from app.core.security import TokenData
from app.domain.enums import DatasetStatus as DatasetStatusEnum
from app.models.dataset import Dataset, DatasetVersion
from app.providers.storage import StorageProviderFactory
from app.repositories.dataset import (
    DatasetRepository,
    DatasetSplitRepository,
    DatasetVersionRepository,
)

settings = get_settings()
logger = get_logger(__name__)

router = APIRouter()

MAX_UPLOAD_SIZE = 10 * 1024 * 1024  # 10MB
MAX_DATASET_RECORDS = 100_000
ALLOWED_UPLOAD_TYPES = {
    ".csv": {"text/csv", "application/csv", "application/octet-stream"},
    ".json": {"application/json", "application/octet-stream"},
}


def _parse_dataset_records(file_format: str, content: bytes) -> list[dict[str, Any]]:
    try:
        if file_format == ".csv":
            text = content.decode("utf-8-sig")
            reader = csv.DictReader(io.StringIO(text, newline=""))
            headers = reader.fieldnames or []
            if not headers or any(not name for name in headers) or len(headers) != len(set(headers)):
                raise ValidationError("CSV must contain unique, non-empty column headers")
            records = []
            for row in reader:
                if None in row:
                    raise ValidationError("CSV rows must not contain more columns than the header")
                records.append(row)
        elif file_format == ".json":
            payload = json.loads(content)
            records = payload.get("records") if isinstance(payload, dict) else payload
            if not isinstance(records, list) or any(not isinstance(row, dict) for row in records):
                raise ValidationError("JSON dataset must be an array of objects or an object with a records array")
        else:
            raise ValidationError("Only CSV and JSON dataset files are supported")
    except (UnicodeDecodeError, json.JSONDecodeError, csv.Error) as error:
        raise ValidationError(f"Dataset file is not valid {file_format[1:].upper()}") from error

    if not records:
        raise ValidationError("Dataset must contain at least one record")
    if len(records) > MAX_DATASET_RECORDS:
        raise ValidationError(f"Dataset exceeds the {MAX_DATASET_RECORDS}-record limit")
    return records


def _validate_split_ratios(split_ratios: dict[str, float]) -> dict[str, float]:
    if set(split_ratios) != {"train", "val", "test"}:
        raise ValidationError("Split ratios must define exactly train, val, and test")
    if any(
        isinstance(ratio, bool) or not isinstance(ratio, (int, float))
        or not math.isfinite(ratio) or ratio < 0
        for ratio in split_ratios.values()
    ):
        raise ValidationError("Split ratios must be finite non-negative numbers")
    if not math.isclose(sum(split_ratios.values()), 1.0, rel_tol=0.0, abs_tol=1e-8):
        raise ValidationError("Split ratios must sum to 1.0")
    return split_ratios


@router.post("/", status_code=201)
async def create_dataset(
    name: str,
    description: str | None = None,
    source_type: str = "file",
    source_config: dict[str, Any] = None,
    schema: dict[str, Any] = None,
    split_config: dict[str, Any] = None,
    status: DatasetStatusEnum = DatasetStatusEnum.DRAFT,
    session: AsyncSession = Depends(get_db),
    current_user: TokenData = Depends(require_role(["admin", "safety_engineer", "ml_engineer"])),
):
    """Create a new dataset."""
    if len(name) > 200:
        raise ValidationError("Dataset name too long (max 200 chars)")
    dataset_repo = DatasetRepository(session)
    existing = await dataset_repo.get_active_by_name(name)
    if existing:
        raise ValidationError(f"Dataset with name '{name}' already exists")
    dataset = Dataset(
        name=name,
        description=description,
        source_type=source_type,
        source_config=source_config or {},
        schema=schema or {},
        split_config=split_config or {"train": 0.7, "val": 0.15, "test": 0.15},
        status=status,
    )
    dataset = await dataset_repo.create(dataset)
    await session.flush()
    logger.info("dataset_created", dataset_id=str(dataset.id), name=name, user=current_user.username)
    return {"id": str(dataset.id), "name": dataset.name, "status": dataset.status.value}


@router.get("/")
async def list_datasets(
    status: DatasetStatusEnum | None = None,
    skip: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=100),
    session: AsyncSession = Depends(get_db),
    current_user: TokenData = Depends(require_role(["admin", "safety_engineer", "ml_engineer", "qa_engineer", "viewer"])),
):
    """List datasets."""
    dataset_repo = DatasetRepository(session)
    filters = {}
    if status:
        # The column stores the enum member name ("DRAFT"), not its value
        # ("draft"), so the enum member must be passed through unchanged.
        filters["status"] = status
    datasets = await dataset_repo.list(filters=filters, skip=skip, limit=limit)
    return [
        {
            "id": str(d.id),
            "name": d.name,
            "description": d.description,
            "status": d.status.value,
            "source_type": d.source_type,
            "total_records": d.total_records,
            "current_version": d.current_version,
            "created_at": d.created_at.isoformat() if d.created_at else None,
        }
        for d in datasets
    ]


@router.get("/{dataset_id}")
async def get_dataset(
    dataset_id: UUID,
    session: AsyncSession = Depends(get_db),
    current_user: TokenData = Depends(require_role(["admin", "safety_engineer", "ml_engineer", "qa_engineer", "viewer"])),
):
    """Get dataset with versions."""
    dataset_repo = DatasetRepository(session)
    dataset = await dataset_repo.get_with_versions(dataset_id)
    if not dataset:
        raise NotFoundError("Dataset", str(dataset_id))
    return {
        "id": str(dataset.id),
        "name": dataset.name,
        "description": dataset.description,
        "status": dataset.status.value,
        "source_type": dataset.source_type,
        "source_config": dataset.source_config,
        "schema": dataset.schema,
        "split_config": dataset.split_config,
        "total_records": dataset.total_records,
        "current_version": dataset.current_version,
        "versions": [
            {
                "id": str(v.id),
                "version": v.version,
                "total_records": v.total_records,
                "checksum": v.checksum,
                "created_at": v.created_at.isoformat() if v.created_at else None,
            }
            for v in dataset.versions
        ],
        "created_at": dataset.created_at.isoformat() if dataset.created_at else None,
    }


@router.post("/{dataset_id}/versions")
async def create_dataset_version(
    dataset_id: UUID,
    changelog: str | None = None,
    session: AsyncSession = Depends(get_db),
    current_user: TokenData = Depends(require_role(["admin", "safety_engineer", "ml_engineer"])),
):
    """Create a new version of a dataset."""
    dataset_repo = DatasetRepository(session)
    version_repo = DatasetVersionRepository(session)
    dataset = await dataset_repo.get(dataset_id)
    if not dataset:
        raise NotFoundError("Dataset", str(dataset_id))
    version_number = await version_repo.get_next_version_number(dataset_id)
    snapshot = {
        "name": dataset.name,
        "description": dataset.description,
        "source_type": dataset.source_type,
        "source_config": dataset.source_config,
        "schema": dataset.schema,
        "split_config": dataset.split_config,
    }
    version = DatasetVersion(
        dataset_id=dataset_id,
        version=version_number,
        snapshot=snapshot,
        changelog=changelog,
        total_records=0,
        checksum="",
    )
    version = await version_repo.create(version)
    dataset.current_version = version.version
    dataset.updated_at = datetime.utcnow()
    await session.flush()
    logger.info("dataset_version_created", dataset_id=str(dataset_id), version=version.version, user=current_user.username)
    return {
        "id": str(version.id),
        "version": version.version,
        "checksum": version.checksum,
        "created_at": version.created_at.isoformat() if version.created_at else None,
    }


@router.get("/{dataset_id}/versions")
async def list_dataset_versions(
    dataset_id: UUID,
    skip: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=100),
    session: AsyncSession = Depends(get_db),
    current_user: TokenData = Depends(require_role(["admin", "safety_engineer", "ml_engineer", "qa_engineer", "viewer"])),
):
    """List dataset versions."""
    dataset_repo = DatasetRepository(session)
    version_repo = DatasetVersionRepository(session)
    dataset = await dataset_repo.get(dataset_id)
    if not dataset:
        raise NotFoundError("Dataset", str(dataset_id))
    versions = await version_repo.list_by_dataset(dataset_id, skip=skip, limit=limit)
    return [
        {
            "id": str(v.id),
            "version": v.version,
            "changelog": v.changelog,
            "total_records": v.total_records,
            "checksum": v.checksum,
            "created_at": v.created_at.isoformat() if v.created_at else None,
        }
        for v in versions
    ]


@router.get("/{dataset_id}/versions/{version_id}")
async def get_dataset_version(
    dataset_id: UUID,
    version_id: UUID,
    session: AsyncSession = Depends(get_db),
    current_user: TokenData = Depends(require_role(["admin", "safety_engineer", "ml_engineer", "qa_engineer", "viewer"])),
):
    """Get dataset version details."""
    version_repo = DatasetVersionRepository(session)
    version = await version_repo.get(version_id)
    if not version or version.dataset_id != dataset_id:
        raise NotFoundError("DatasetVersion", str(version_id))
    return {
        "id": str(version.id),
        "dataset_id": str(version.dataset_id),
        "version": version.version,
        "snapshot": version.snapshot,
        "changelog": version.changelog,
        "split_sizes": version.split_sizes,
        "total_records": version.total_records,
        "checksum": version.checksum,
        "created_at": version.created_at.isoformat() if version.created_at else None,
    }


@router.get("/{dataset_id}/versions/{version_id}/splits")
async def list_dataset_splits(
    dataset_id: UUID,
    version_id: UUID,
    session: AsyncSession = Depends(get_db),
    current_user: TokenData = Depends(require_role(["admin", "safety_engineer", "ml_engineer", "qa_engineer", "viewer"])),
):
    """List splits for a dataset version."""
    version = await DatasetVersionRepository(session).get(version_id)
    if not version or version.dataset_id != dataset_id:
        raise NotFoundError("DatasetVersion", str(version_id))
    split_repo = DatasetSplitRepository(session)
    splits = await split_repo.list_by_version(version_id)
    return [
        {
            "id": str(s.id),
            "split_name": s.split_name,
            "record_count": len(s.records),
            "created_at": s.created_at.isoformat() if s.created_at else None,
        }
        for s in splits
    ]


@router.get("/{dataset_id}/versions/{version_id}/splits/{split_name}")
async def get_dataset_split(
    dataset_id: UUID,
    version_id: UUID,
    split_name: str,
    session: AsyncSession = Depends(get_db),
    current_user: TokenData = Depends(require_role(["admin", "safety_engineer", "ml_engineer", "qa_engineer", "viewer"])),
):
    """Get a specific split."""
    if len(split_name) > 100:
        raise ValidationError("Invalid split name")
    version = await DatasetVersionRepository(session).get(version_id)
    if not version or version.dataset_id != dataset_id:
        raise NotFoundError("DatasetVersion", str(version_id))
    split_repo = DatasetSplitRepository(session)
    split = await split_repo.get_by_version_and_name(version_id, split_name)
    if not split:
        raise NotFoundError("DatasetSplit", split_name)
    return {
        "id": str(split.id),
        "split_name": split.split_name,
        "records": split.records,
        "record_indices": split.record_indices,
        "created_at": split.created_at.isoformat() if split.created_at else None,
    }


@router.post("/{dataset_id}/upload")
async def upload_dataset_file(
    dataset_id: UUID,
    file: UploadFile = File(...),
    session: AsyncSession = Depends(get_db),
    current_user: TokenData = Depends(require_role(["admin", "safety_engineer", "ml_engineer"])),
):
    """Upload a dataset file (CSV, JSON, Parquet)."""
    if file.size and file.size > MAX_UPLOAD_SIZE:
        raise ValidationError(f"File too large (max {MAX_UPLOAD_SIZE} bytes)")
    if file.content_type and file.content_type not in ALLOWED_UPLOAD_TYPES and not file.filename.endswith((".csv", ".json", ".parquet")):
        raise ValidationError("Unsupported file type")
    dataset_repo = DatasetRepository(session)
    dataset = await dataset_repo.get(dataset_id)
    if not dataset:
        raise NotFoundError("Dataset", str(dataset_id))
    content = await file.read()
    if len(content) > MAX_UPLOAD_SIZE:
        raise ValidationError(f"File too large (max {MAX_UPLOAD_SIZE} bytes)")
    filename = file.filename or ""
    file_format = Path(filename).suffix.lower()
    content_type = (file.content_type or "application/octet-stream").split(";", 1)[0].strip().lower()
    if file_format not in ALLOWED_UPLOAD_TYPES:
        raise ValidationError("Unsupported file type; upload a CSV or JSON file")
    if content_type not in ALLOWED_UPLOAD_TYPES[file_format]:
        raise ValidationError("File extension and content type do not match")
    records = _parse_dataset_records(file_format, content)

    version_repo = DatasetVersionRepository(session)
    version_number = await version_repo.get_next_version_number(dataset_id)
    storage_key = f"datasets/{dataset_id}/versions/{version_number}/{uuid4().hex}{file_format}"
    storage = StorageProviderFactory.create_provider(settings.STORAGE_BACKEND)
    await storage.upload(storage_key, content, content_type)

    checksum = hashlib.sha256(content).hexdigest()
    dataset.source_config = {
        "storage_key": storage_key,
        "filename": Path(filename.replace("\\", "/")).name,
        "content_type": content_type,
        "file_format": file_format,
    }
    dataset.total_records = len(records)
    dataset.total_size_bytes = len(content)
    dataset.checksum = checksum
    dataset.current_version = version_number
    dataset.updated_at = datetime.utcnow()
    version = DatasetVersion(
        dataset_id=dataset_id,
        version=version_number,
        snapshot={
            "name": dataset.name,
            "description": dataset.description,
            "source_type": dataset.source_type,
            "source_config": dataset.source_config,
            "schema": dataset.schema,
            "split_config": dataset.split_config,
        },
        total_records=len(records),
        checksum=checksum,
    )
    await version_repo.create(version)
    await session.flush()
    logger.info(
        "dataset_uploaded",
        dataset_id=str(dataset_id),
        version=version_number,
        records=len(records),
        size=len(content),
        user=current_user.username,
    )
    return {
        "message": "File uploaded successfully",
        "dataset_id": str(dataset_id),
        "version_id": str(version.id),
        "version": version_number,
        "record_count": len(records),
        "size_bytes": len(content),
        "checksum": checksum,
    }


@router.post("/{dataset_id}/split")
async def split_dataset(
    dataset_id: UUID,
    version_id: UUID,
    split_ratios: dict[str, float] = None,
    seed: int = 42,
    session: AsyncSession = Depends(get_db),
    current_user: TokenData = Depends(require_role(["admin", "safety_engineer", "ml_engineer"])),
):
    """Split dataset into train/val/test splits."""
    dataset = await DatasetRepository(session).get(dataset_id)
    if not dataset:
        raise NotFoundError("Dataset", str(dataset_id))
    version = await DatasetVersionRepository(session).get(version_id)
    if not version or version.dataset_id != dataset_id:
        raise NotFoundError("DatasetVersion", str(version_id))
    ratios = _validate_split_ratios(
        split_ratios or version.snapshot.get("split_config") or {"train": 0.7, "val": 0.15, "test": 0.15}
    )
    source_config = version.snapshot.get("source_config") or {}
    storage_key = source_config.get("storage_key")
    file_format = source_config.get("file_format")
    if not storage_key or file_format not in ALLOWED_UPLOAD_TYPES:
        raise ValidationError("Dataset version does not reference an uploaded CSV or JSON file")

    storage = StorageProviderFactory.create_provider(settings.STORAGE_BACKEND)
    content = await storage.download(storage_key)
    records = _parse_dataset_records(file_format, content)
    indices = list(range(len(records)))
    random.Random(seed).shuffle(indices)
    train_count = int(len(indices) * ratios["train"])
    val_count = int(len(indices) * ratios["val"])
    index_groups = {
        "train": indices[:train_count],
        "val": indices[train_count : train_count + val_count],
        "test": indices[train_count + val_count :],
    }
    split_repo = DatasetSplitRepository(session)
    existing_splits = {split.split_name: split for split in await split_repo.list_by_version(version_id)}
    for split_name, record_indices in index_groups.items():
        split = existing_splits.get(split_name)
        if split is None:
            split = split_repo.model(
                dataset_version_id=version_id,
                split_name=split_name,
                record_indices=record_indices,
                records=[records[index] for index in record_indices],
            )
            await split_repo.create(split)
        else:
            split.record_indices = record_indices
            split.records = [records[index] for index in record_indices]

    version.split_sizes = {name: len(group) for name, group in index_groups.items()}
    dataset.split_seed = seed
    dataset.split_config = ratios
    await session.flush()
    return {
        "message": "Dataset split created",
        "dataset_id": str(dataset_id),
        "version_id": str(version_id),
        "split_ratios": ratios,
        "seed": seed,
        "split_sizes": {name: len(group) for name, group in index_groups.items()},
    }


@router.delete("/{dataset_id}")
async def delete_dataset(
    dataset_id: UUID,
    session: AsyncSession = Depends(get_db),
    current_user: TokenData = Depends(require_role(["admin"])),
):
    """Delete a dataset."""
    dataset_repo = DatasetRepository(session)
    dataset = await dataset_repo.get(dataset_id)
    if not dataset:
        raise NotFoundError("Dataset", str(dataset_id))
    await dataset_repo.delete(dataset)
    logger.info("dataset_deleted", dataset_id=str(dataset_id), user=current_user.username)
    return {"message": "Dataset deleted"}
