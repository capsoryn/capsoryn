import pytest

from capsoryn.sandbox import DockerSandbox


@pytest.fixture(autouse=True)
def capsoryn_home(tmp_path, monkeypatch):
    monkeypatch.setenv("CAPSORYN_HOME", str(tmp_path / "home"))
    return tmp_path / "home"


def pytest_collection_modifyitems(config, items):
    ok, why = DockerSandbox.available()
    if ok:
        return
    skip = pytest.mark.skip(reason=f"docker unavailable: {why}")
    for item in items:
        if "docker" in item.keywords:
            item.add_marker(skip)


@pytest.fixture(autouse=True)
def python_on_path(tmp_path, monkeypatch):
    """The example runs `python`; some hosts only have `python3`. Tests run unsafe-local."""
    import os
    import sys

    b = tmp_path / "bin"
    b.mkdir()
    (b / "python").symlink_to(sys.executable)
    monkeypatch.setenv("PATH", f"{b}{os.pathsep}{os.environ['PATH']}")
