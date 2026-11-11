"""start_run rejects run IDs made only of dots (issue #64)."""

import pytest

from factory.engine import service


@pytest.mark.parametrize("bad", [".", "..", "...", "...."])
def test_dot_only_run_ids_rejected(bad):
    with pytest.raises(service.ServiceError, match="run ID"):
        service.validate_run_id(bad)


@pytest.mark.parametrize("ok", ["r1", "a.b", ".hidden", "a..b", "x-y_z+q@1"])
def test_ordinary_run_ids_accepted(ok):
    service.validate_run_id(ok)
