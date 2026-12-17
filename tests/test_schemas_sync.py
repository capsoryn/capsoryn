from pathlib import Path

import pytest

PKG = Path(__file__).parent.parent / "src" / "capsoryn" / "schemas"
SPEC = Path(__file__).parent.parent.parent / "capsule-spec" / "schemas"


@pytest.mark.skipif(not SPEC.exists(), reason="capsule-spec checkout not alongside")
def test_bundled_schemas_match_spec():
    for f in SPEC.glob("*.schema.json"):
        assert (PKG / f.name).read_text() == f.read_text(), f.name
