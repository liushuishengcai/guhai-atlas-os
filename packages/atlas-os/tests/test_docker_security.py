"""测试 Docker/NAS 环境变量（ATLAS_OS_TRUST_LOCAL_NETS、ATLAS_OS_ALLOWED_HOSTS）对本地网关安全的影响。"""
from atlas_os.security import host_allowed, is_local_client


def test_default_local_client_and_host(monkeypatch):
    monkeypatch.delenv("ATLAS_OS_TRUST_LOCAL_NETS", raising=False)
    monkeypatch.delenv("ATLAS_OS_ALLOWED_HOSTS", raising=False)
    assert is_local_client("127.0.0.1")
    assert is_local_client("::1")
    assert not is_local_client("172.17.0.1")
    assert host_allowed("127.0.0.1:17800", "127.0.0.1", 17800)
    assert not host_allowed("evil.example:17800", "127.0.0.1", 17800)


def test_docker_env_trust_nets_and_allowed_hosts(monkeypatch):
    monkeypatch.setenv("ATLAS_OS_TRUST_LOCAL_NETS", "172.16.0.0/12, 10.10.0.5/32")
    monkeypatch.setenv("ATLAS_OS_ALLOWED_HOSTS", "nas.local, 10.10.0.1:17800")
    assert is_local_client("172.17.0.1")
    assert is_local_client("10.10.0.5")
    assert not is_local_client("10.10.0.6")
    assert host_allowed("nas.local:17800", "172.17.0.2", 17800)
    assert host_allowed("10.10.0.1:17800", "172.17.0.2", 17800)
    assert not host_allowed("evil.example:17800", "172.17.0.2", 17800)

    monkeypatch.setenv("ATLAS_OS_ALLOWED_HOSTS", "*")
    assert host_allowed("custom-nas:17800", "172.17.0.2", 17800)
