import pytest

from capsoryn.sandbox import DockerSandbox, SandboxError, UnsafeLocalSandbox

pytestmark = pytest.mark.docker


@pytest.fixture
def sb(tmp_path):
    s = DockerSandbox(tmp_path, "python:3.12-slim", label="test")
    s.start()
    yield s
    s.stop()


def test_workspace_shared(sb, tmp_path):
    assert sb.exec("echo hi > out.txt").exit_code == 0
    assert (tmp_path / "out.txt").read_text() == "hi\n"


def test_no_network(sb):
    r = sb.exec("python -c \"import urllib.request;urllib.request.urlopen('http://1.1.1.1',timeout=3)\"")
    assert r.exit_code != 0


def test_timeout_kills(sb):
    r = sb.exec("sleep 30", timeout_s=2)
    assert r.timed_out and r.exit_code == 124


def test_no_capabilities(sb):
    r = sb.exec("grep CapEff /proc/self/status")
    assert r.output.split()[-1] == "0000000000000000"


def test_host_fs_not_visible(sb):
    assert sb.exec("ls /root/capsoryn").exit_code != 0


def test_allowlist_not_implemented(tmp_path):
    with pytest.raises(SandboxError):
        DockerSandbox(tmp_path, "python:3.12-slim", network=["pypi.org"])


@pytest.mark.parametrize("cmd,code", [("true", 0), ("exit 4", 4)])
def test_unsafe_local_exit_codes(tmp_path, cmd, code):
    assert UnsafeLocalSandbox(tmp_path).exec(cmd).exit_code == code
