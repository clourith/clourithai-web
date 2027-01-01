from fastapi import HTTPException
import pytest

from app.model_manager import BACKUP_MODEL, validate_model_ref


def test_accepts_common_ollama_model_names():
    assert validate_model_ref("qwen2.5:3b") == "qwen2.5:3b"
    assert validate_model_ref("hf.co/library/model:Q4_K_M") == "hf.co/library/model:Q4_K_M"


@pytest.mark.parametrize("value", ["", "../etc/passwd", "/tmp/model", "-bad", "model name", "https://example.com/x"])
def test_rejects_invalid_model_references(value):
    with pytest.raises(HTTPException) as error:
        validate_model_ref(value)
    assert error.value.status_code == 422


def test_recovery_model_is_explicitly_defined():
    assert BACKUP_MODEL == "qwen2.5:3b"


def test_model_pull_jobs_have_persistent_progress_and_recovery_fields():
    from app.db import Base

    table = Base.metadata.tables["model_pull_jobs"]
    assert {
        "id", "model_name", "status", "phase", "progress_percent",
        "total_bytes", "completed_bytes", "error", "created_at",
        "started_at", "finished_at", "updated_at",
    }.issubset(set(table.columns.keys()))


def test_model_pull_job_response_keeps_terminal_status_and_progress():
    from datetime import datetime, timezone
    from app.db import ModelPullJob
    from app.model_manager import job_to_response

    now = datetime.now(timezone.utc)
    job = ModelPullJob(
        id="job-123",
        model_name="qwen2.5:7b",
        status="interrupted",
        phase="backend_restarted",
        progress_percent=42.5,
        total_bytes=1000,
        completed_bytes=425,
        error="Backend restarted.",
        created_at=now,
        started_at=now,
        finished_at=now,
        updated_at=now,
    )
    result = job_to_response(job)
    assert result["job_id"] == "job-123"
    assert result["status"] == "interrupted"
    assert result["progress_percent"] == 42.5
    assert result["completed_bytes"] == 425
