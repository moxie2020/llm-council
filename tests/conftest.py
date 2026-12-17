"""Test setup: isolated data directory and a known password, set before import."""

import os
import sys
import tempfile

_tmp = tempfile.mkdtemp(prefix="council-test-")
os.environ["DATA_DIR"] = os.path.join(_tmp, "conversations")
os.environ["SETTINGS_PATH"] = os.path.join(_tmp, "settings.json")
os.environ["COUNCIL_PASSWORD"] = "test-password"
os.environ["SESSION_SECRET"] = "test-secret"
os.environ["OPENROUTER_API_KEY"] = "test-key"
os.environ.pop("COUNCIL_MODELS", None)
os.environ.pop("CHAIRMAN_MODEL", None)

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
