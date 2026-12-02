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


def custom_vendors_path() -> Path:
    base = Path(os.getenv('UPLOAD_DIR', ROOT.parent / 'tmp' / 'uploads'))
    return base / 'custom_vendors.json'


def reference_vendors():
    """Read-only demo seed data plus reviewer-approved vendors in UPLOAD_DIR."""
    directory = Path(os.getenv('REFERENCE_DATA_DIR', ROOT / 'test_fixtures'))
    vendors = json.loads((directory / 'vendor_allowlist.json').read_text())
    custom = custom_vendors_path()
    if custom.exists():
        try:
            extra = json.loads(custom.read_text())
            seen = {v['vendor_id'] for v in vendors}
            for item in extra:
                if item.get('vendor_id') not in seen:
                    vendors.append(item)
                    seen.add(item['vendor_id'])
        except (ValueError, OSError):
            pass
    return vendors


def reference_data():
    vendors = reference_vendors()
    directory = Path(os.getenv('REFERENCE_DATA_DIR', ROOT / 'test_fixtures'))
    pos = json.loads((directory / 'po_dataset.json').read_text())
    return vendors, pos
