from __future__ import annotations

import os
from pathlib import Path

SERVICE_DIR = Path(__file__).resolve().parent
DOTENV_PATH = SERVICE_DIR / '.env'


def load_dotenv(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.exists():
        return values
    for raw_line in path.read_text(encoding='utf-8').splitlines():
        line = raw_line.strip()
        if not line or line.startswith('#') or '=' not in line:
            continue
        key, value = line.split('=', 1)
        key = key.strip()
        value = value.strip()
        if not key:
            continue
        if value and value[0] == value[-1] and value[0] in {'"', "'"}:
            value = value[1:-1]
        values[key] = value
    return values


DOTENV = load_dotenv(DOTENV_PATH)


def config_value(name: str, default: str = '') -> str:
    if name in DOTENV:
        return DOTENV[name]
    return os.environ.get(name, default)


def require_config(name: str) -> str:
    value = config_value(name).strip()
    if not value:
        raise RuntimeError(f'Missing required config: {name} (set it in {DOTENV_PATH})')
    return value


def config_source(name: str) -> str:
    if name in DOTENV:
        return f'{name} (.env)'
    if name in os.environ:
        return f'{name} (process env fallback)'
    return 'derived'
