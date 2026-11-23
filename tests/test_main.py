import socket

import pytest

import main as entry
from tests.conftest import free_port


def test_bind_socket_free_port():
    port = free_port()
    sock = entry.bind_socket("127.0.0.1", port)
    try:
        assert sock.getsockname() == ("127.0.0.1", port)
    finally:
        sock.close()


def test_port_in_use_fails_without_fallback():
    with socket.socket() as other:
        other.bind(("127.0.0.1", 0))
        other.listen()
        port = other.getsockname()[1]
        with pytest.raises(entry.PortInUseError):
            entry.bind_socket("127.0.0.1", port)


def test_port_in_use_on_ipv6_localhost_detected():
    """Something on [::1]:port would capture browser traffic to localhost:port."""
    if not socket.has_ipv6:
        pytest.skip("no IPv6")
    with socket.socket(socket.AF_INET6) as other:
        try:
            other.bind(("::1", 0))
        except OSError:
            pytest.skip("::1 unavailable")
        other.listen()
        port = other.getsockname()[1]
        with pytest.raises(entry.PortInUseError):
            entry.bind_socket("127.0.0.1", port)


def test_main_exits_clearly_when_port_busy(tmp_path, monkeypatch, caplog):
    monkeypatch.setenv("MATHSNAP_DATA_DIR", str(tmp_path))
    with socket.socket() as other:
        other.bind(("127.0.0.1", 0))
        other.listen()
        port = other.getsockname()[1]
        rc = entry.main(["--dev", "--port", str(port), "--no-hotkey"])
    assert rc == 3
    assert f"Port {port} is already in use" in caplog.text


def test_main_bad_config(tmp_path, capsys):
    cfg = tmp_path / "c.json"
    cfg.write_text('{"openBrowser": true}')
    assert entry.main(["--config", str(cfg)]) == 2
    assert "never opens a browser" in capsys.readouterr().err
