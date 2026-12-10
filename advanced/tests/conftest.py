import sys
from pathlib import Path

# Cho phép `import advanced.case_review...` khi chạy `pytest advanced/tests` từ gốc repo.
ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
