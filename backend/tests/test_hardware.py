from app.hardware import GIB, classify_model, read_cgroup_limits


def test_cgroup_v2_limits_are_read_and_cpu_quota_is_applied(monkeypatch):
    values = {
        "/sys/fs/cgroup/memory.max": str(8 * GIB),
        "/sys/fs/cgroup/memory.current": str(3 * GIB),
        "/sys/fs/cgroup/cpu.max": "150000 100000",
    }
    monkeypatch.setattr("app.hardware._read_text", lambda path: values.get(path))
    limits = read_cgroup_limits()
    assert limits["memory_limit_bytes"] == 8 * GIB
    assert limits["memory_current_bytes"] == 3 * GIB
    assert limits["cpu_quota_cores"] == 1.5


def test_cgroup_unlimited_memory_and_cpu_returns_none(monkeypatch):
    values = {
        "/sys/fs/cgroup/memory.max": "max",
        "/sys/fs/cgroup/memory.current": str(2 * GIB),
        "/sys/fs/cgroup/cpu.max": "max 100000",
    }
    monkeypatch.setattr("app.hardware._read_text", lambda path: values.get(path))
    limits = read_cgroup_limits()
    assert limits["memory_limit_bytes"] is None
    assert limits["cpu_quota_cores"] is None


def test_model_advisor_keeps_approximate_estimate_and_blocks_insufficient_disk():
    result = classify_model(
        model_size_bytes=5 * GIB,
        total_ram_bytes=16 * GIB,
        available_ram_bytes=12 * GIB,
        cpu_cores=8,
        disk_free_bytes=2 * GIB,
    )
    assert result["status"] == "incompatible"
    assert result["estimate_is_approximate"] is True


def test_hardware_endpoints_require_admin():
    from app.hardware import router

    protected = {
        "/api/v1/system/hardware",
        "/api/v1/system/services",
        "/api/v1/models/advisor",
        "/api/v1/models/advisor/evaluate",
        "/api/v1/models/advisor/simulate",
    }
    for route in router.routes:
        if route.path in protected:
            assert any(
                getattr(dependency.dependency, "__name__", "") == "require_admin"
                for dependency in route.dependencies
            )


def test_system_service_probe_reports_unconfigured_and_unavailable(monkeypatch):
    import asyncio
    import httpx
    from app.hardware import _probe_service

    not_configured = asyncio.run(_probe_service("n8n", ""))
    assert not_configured["status"] == "not_configured"

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            return False
        async def get(self, url):
            raise httpx.ConnectError("unavailable")

    monkeypatch.setattr("app.hardware.httpx.AsyncClient", FakeClient)
    unavailable = asyncio.run(_probe_service("ollama", "http://ollama:11434", "/api/tags"))
    assert unavailable["status"] == "unavailable"


def test_cgroup_v1_fractional_cpu_quota_is_preserved(monkeypatch):
    values = {
        "/sys/fs/cgroup/memory/memory.limit_in_bytes": str(6 * GIB),
        "/sys/fs/cgroup/memory/memory.usage_in_bytes": str(2 * GIB),
        "/sys/fs/cgroup/cpu/cpu.cfs_quota_us": "250000",
        "/sys/fs/cgroup/cpu/cpu.cfs_period_us": "100000",
    }
    monkeypatch.setattr("app.hardware._read_text", lambda path: values.get(path))
    limits = read_cgroup_limits()
    assert limits["memory_limit_bytes"] == 6 * GIB
    assert limits["memory_current_bytes"] == 2 * GIB
    assert limits["cpu_quota_cores"] == 2.5



def test_current_hardware_preserves_fractional_cpu_quota(monkeypatch):
    from types import SimpleNamespace
    from app.hardware import current_hardware

    monkeypatch.setattr("app.hardware.read_memory_info", lambda: {
        "MemTotal": 16 * GIB, "MemAvailable": 12 * GIB
    })
    monkeypatch.setattr("app.hardware.shutil.disk_usage", lambda _: SimpleNamespace(
        total=100 * GIB, free=80 * GIB
    ))
    monkeypatch.setattr("app.hardware.read_cgroup_limits", lambda: {
        "memory_limit_bytes": None,
        "memory_current_bytes": None,
        "cpu_quota_cores": 1.5,
    })
    monkeypatch.setattr("app.hardware.os.cpu_count", lambda: 8)
    monkeypatch.setattr("app.hardware._read_text", lambda _: None)

    hardware = current_hardware()
    assert hardware["cpu_cores"] == 1.5
    assert hardware["cgroup_cpu_quota_cores"] == 1.5
