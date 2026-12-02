import json
import os
from dataclasses import dataclass
from pathlib import Path
from runtime_secrets import load_secret_environment

load_secret_environment()

ROOT = Path(__file__).resolve().parent


@dataclass(frozen=True)
class Settings:
    max_pdf_bytes: int = 20 * 1024 * 1024
    max_pages: int = 100
    max_ocr_pixels: int = 40_000_000
    ocr_timeout: float = 20.0
    render_timeout: float = 20.0
    llm_timeout: float = 5.0
    digital_threshold: float = 0.70
    ocr_threshold: float = 0.75


def reference_data():
    """Read-only demo seed data; production mounts its own reference directory."""
    directory = Path(os.getenv('REFERENCE_DATA_DIR', ROOT / 'test_fixtures'))
    vendors = json.loads((directory / 'vendor_allowlist.json').read_text())
    pos = json.loads((directory / 'po_dataset.json').read_text())
    return vendors, pos
