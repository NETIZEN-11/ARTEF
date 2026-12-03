from io import BytesIO
import time
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from starlette.datastructures import Headers
from starlette.datastructures import UploadFile

from app.api.v1.datasets import split_dataset, upload_dataset_file
from app.api.v1.datasets import (
    _parse_dataset_records,
    _validate_split_ratios,
)
from app.core.database import get_async_session, init_db
from app.core.exceptions import ValidationError
from app.core.security import TokenData
from app.models.dataset import Dataset
from app.repositories.dataset import DatasetRepository, DatasetSplitRepository
from app.providers.storage import LocalStorageProvider


def test_csv_records_are_parsed():
    assert _parse_dataset_records(".csv", b"prompt,label\nhello,safe\n") == [
        {"prompt": "hello", "label": "safe"}
    ]


def test_json_records_accept_records_envelope():
    assert _parse_dataset_records(".json", b'{"records":[{"prompt":"hello"}]}') == [
        {"prompt": "hello"}
    ]


@pytest.mark.parametrize(
    "content",
    [b"{}", b'{"records":[1]}', b"prompt\nhello,unexpected\n"],
)
def test_invalid_dataset_records_are_rejected(content):
    with pytest.raises(ValidationError):
        _parse_dataset_records(".json" if content.startswith(b"{") else ".csv", content)


def test_split_ratios_require_exact_keys_and_sum():
    assert _validate_split_ratios({"train": 0.6, "val": 0.2, "test": 0.2}) == {
        "train": 0.6,
        "val": 0.2,
        "test": 0.2,
    }
    with pytest.raises(ValidationError):
        _validate_split_ratios({"train": 1.0, "test": 0.0})


@pytest.mark.asyncio
async def test_local_storage_rejects_traversal_and_round_trips(tmp_path):
    storage = LocalStorageProvider(str(tmp_path))

    await storage.upload("datasets/1/input.csv", b"a,b\n1,2\n")
    assert await storage.download("datasets/1/input.csv") == b"a,b\n1,2\n"
    with pytest.raises(ValueError, match="traversal"):
        await storage.upload("../outside.txt", b"no")


def test_local_storage_requires_configured_path(monkeypatch):
    monkeypatch.setattr(
        "app.core.config.get_settings",
        lambda: SimpleNamespace(LOCAL_STORAGE_PATH=""),
    )
    with pytest.raises(ValueError, match="Local storage path"):
        LocalStorageProvider()


@pytest.mark.asyncio
async def test_upload_persists_file_version_and_deterministic_splits(monkeypatch, tmp_path):
    from app.api.v1 import datasets

    await init_db()
    monkeypatch.setattr(datasets.settings, "STORAGE_BACKEND", "local")
    monkeypatch.setattr(datasets.settings, "LOCAL_STORAGE_PATH", str(tmp_path))
    user = TokenData(
        sub=str(uuid4()),
        username="dataset-admin",
        email="dataset-admin@example.test",
        roles=["admin"],
        scopes=["admin"],
        exp=int(time.time()) + 600,
    )
    async with get_async_session() as session:
        dataset = await DatasetRepository(session).create(
            Dataset(name=f"ingestion-{uuid4().hex}", source_type="file")
        )
        upload = UploadFile(
            filename="records.csv",
            file=BytesIO(b"prompt,label\na,safe\nb,unsafe\nc,safe\nd,unsafe\n"),
            headers=Headers({"content-type": "text/csv"}),
        )
        result = await upload_dataset_file(dataset.id, upload, session, user)
        assert result["record_count"] == 4
        assert dataset.total_records == 4
        version_id = UUID(result["version_id"])
        first = await split_dataset(dataset.id, version_id, None, 42, session, user)
        first_splits = await DatasetSplitRepository(session).list_by_version(version_id)
        first_indices = {
            split.split_name: list(split.record_indices) for split in first_splits
        }
        second = await split_dataset(dataset.id, version_id, None, 42, session, user)
        second_splits = await DatasetSplitRepository(session).list_by_version(version_id)

        assert first["split_sizes"] == {"train": 2, "val": 0, "test": 2}
        assert second["split_sizes"] == first["split_sizes"]
        assert {
            split.split_name: split.record_indices for split in second_splits
        } == first_indices
        assert sorted(index for indices in first_indices.values() for index in indices) == [
            0,
            1,
            2,
            3,
        ]
