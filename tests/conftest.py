"""Shared pytest configuration ensuring isolated test env before app import."""

import os
import tempfile

# Configure deterministic test-only credentials before any app module is imported.
_TEST_TMPDIR = tempfile.mkdtemp(prefix="utilityhub-tests-")
os.environ.setdefault("API_KEYS", "test-api-key")
os.environ.setdefault("DATA_DIR", _TEST_TMPDIR)
os.environ.setdefault("ENABLE_AUTO_UPDATE", "false")
os.environ.setdefault("GCS_CLEAR_ON_STARTUP", "false")
os.environ.setdefault("GCS_BUCKET_NAME", "")
os.environ.setdefault("GOOGLE_CLIENT_ID", "")
os.environ.setdefault("GOOGLE_CLIENT_SECRET", "")
os.environ.setdefault("ELEVENLABS_API_KEY", "")
