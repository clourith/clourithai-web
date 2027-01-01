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
