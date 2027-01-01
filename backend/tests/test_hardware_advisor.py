from app.hardware import GIB, classify_model


def test_candidate_model_is_rejected_when_disk_is_insufficient():
    result = classify_model(8 * GIB, 24 * GIB, 16 * GIB, 8, 2 * GIB)
    assert result["status"] == "incompatible"


def test_candidate_model_reserves_memory_for_other_services():
    result = classify_model(10 * GIB, 24 * GIB, 12 * GIB, 8, 100 * GIB, reserve_ram_bytes=6 * GIB)
    assert result["status"] in {"not_recommended", "limited"}
    assert result["reserved_ram_bytes"] == 6 * GIB


def test_context_length_increases_memory_estimate():
    short = classify_model(4 * GIB, 32 * GIB, 28 * GIB, 8, 100 * GIB, context_length=4096)
    long = classify_model(4 * GIB, 32 * GIB, 28 * GIB, 8, 100 * GIB, context_length=32768)
    assert long["estimated_runtime_ram_bytes"] > short["estimated_runtime_ram_bytes"]
