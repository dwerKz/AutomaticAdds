"""pytest bootstrap: runs before any project module is imported.

* puts the project root on sys.path (tests can be started from anywhere),
* isolates the SQLite DB / asset registry / audit log in a temp dir, so tests never touch real data,
* blanks real API keys that may come from a developer's `.env` (tests must never call paid APIs).
"""
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

_tmp = Path(tempfile.mkdtemp(prefix="pipeline_tests_"))
os.environ.update({
    "PIPELINE_DB": str(_tmp / "test.db"),
    "ASSET_REGISTRY_PATH": str(_tmp / "assets"),
    "ELEVENLABS_API_KEY": "",
    "OUTPUT_FORMAT": "4:5",
    "AUDIT_LOG_PATH": str(_tmp / "audit.log"),
    "PROJECT_FILES_PATH": str(_tmp / "project_files"),
    "ADMIN_USERNAME": "admin",
    "ADMIN_PASSWORD": "test-pass",
    "OPENAI_API_KEY": "",
    "GEMINI_API_KEY": "",
    "STRICT_VISUAL_QA": "0",
    "TTS_GENERATION_SPEED": "1.0",
})
