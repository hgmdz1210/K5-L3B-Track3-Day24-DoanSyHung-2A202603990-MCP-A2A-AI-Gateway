import sys
from pathlib import Path

import pytest

# Cho phép `import advanced...` khi chạy `pytest advanced/tests` từ gốc repo.
ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"
