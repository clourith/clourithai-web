import hashlib
import io
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from PIL import Image

from app.image_worker import (
    _private_output_path,
    _validate_png,
    build_server_workflow,
    checkpoint_path,
    verify_checkpoint,
)


def test_checkpoint_requires_safe_installed_file_and_matching_sha(tmp_path):
    payload = b"reviewed-checkpoint"
    target = tmp_path / "sd15.safetensors"
    target.write_bytes(payload)
    model = SimpleNamespace(checkpoint_file=target.name, sha256=hashlib.sha256(payload).hexdigest())
    assert verify_checkpoint(model, tmp_path) == target

    model.sha256 = "0" * 64
    with pytest.raises(ValueError, match="checksum"):
        verify_checkpoint(model, tmp_path)


def test_checkpoint_rejects_traversal_and_symlinks(tmp_path):
    outside = tmp_path.parent / "outside.safetensors"
    outside.write_bytes(b"not-a-model")
    model = SimpleNamespace(checkpoint_file="../outside.safetensors", sha256="0" * 64)
    with pytest.raises(ValueError, match="unsafe"):
        checkpoint_path(model, tmp_path)

    (tmp_path / "link.safetensors").symlink_to(outside)
    model.checkpoint_file = "link.safetensors"
    with pytest.raises(ValueError, match="symlink"):
        checkpoint_path(model, tmp_path)


def test_workflow_is_server_owned_and_limits_to_one_image():
    job = SimpleNamespace(
        prompt="A lighthouse on a cliff", negative_prompt="blurry",
        width=512, height=512, steps=20, seed=123,
    )
    workflow = build_server_workflow(job, "sd15.safetensors")
    assert workflow["4"]["inputs"]["ckpt_name"] == "sd15.safetensors"
    assert workflow["5"]["inputs"]["batch_size"] == 1
    assert workflow["3"]["inputs"]["seed"] == 123
    assert workflow["3"]["inputs"]["denoise"] == 1.0
    assert workflow["6"]["inputs"]["text"] == job.prompt
    with pytest.raises(ValueError, match="unsafe"):
        build_server_workflow(job, "../../outside.safetensors")


def test_png_validation_checks_signature_integrity_and_dimensions():
    buffer = io.BytesIO()
    Image.new("RGB", (512, 512), "white").save(buffer, format="PNG")
    png_data = buffer.getvalue()
    _validate_png(png_data, 512, 512)
    with pytest.raises(ValueError, match="dimensions"):
        _validate_png(png_data, 256, 256)
    with pytest.raises(ValueError, match="invalid_png"):
        _validate_png(b"not a png", 512, 512)


def test_output_path_is_private_and_owner_scoped(tmp_path):
    owner_id, job_id = str(uuid4()), str(uuid4())
    target, key = _private_output_path(tmp_path, owner_id, job_id)
    assert key == f"images/{owner_id}/{job_id}.png"
    assert target.parent == tmp_path / "images" / owner_id
    with pytest.raises(ValueError):
        _private_output_path(tmp_path, "../escape", job_id)
