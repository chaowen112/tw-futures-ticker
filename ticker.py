#!/usr/bin/env python3
from __future__ import annotations

import json
import os
import time
from datetime import datetime, time as dt_time, timezone
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from config import SERVICE_DIR, config_value, require_config

RUNTIME_DIR = Path(config_value('RUNTIME_DIR', str(SERVICE_DIR / 'runtime')))
RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
os.environ.setdefault('SJ_LOG_PATH', str(RUNTIME_DIR / 'shioaji.log'))

import shioaji as sj

CHAT_ID = require_config('TELEGRAM_CHAT_ID')
MESSAGE_THREAD_ID = int(require_config('TELEGRAM_THREAD_ID'))
REGULAR_SESSION_POLL_SECONDS = int(config_value('REGULAR_SESSION_POLL_SECONDS', '300'))
AFTER_HOURS_POLL_SECONDS = int(config_value('AFTER_HOURS_POLL_SECONDS', '1800'))
CONTRACT_CODE = config_value('FUTURES_CONTRACT_CODE', 'TXF')
TELEGRAM_BOT_TOKEN = require_config('TELEGRAM_BOT_TOKEN')
SHIOAJI_API_KEY = require_config('SHIOAJI_API_KEY')
SHIOAJI_SECRET_KEY = require_config('SHIOAJI_SECRET_KEY')
QUOTE_FILE = RUNTIME_DIR / 'latest_quote.txt'


def append_runtime_log(filename: str, text: str) -> None:
    RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
    with (RUNTIME_DIR / filename).open('a', encoding='utf-8') as f:
        f.write(text)


def tg_send(text: str) -> None:
    url = f'https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage'
    body = {
        'chat_id': CHAT_ID,
        'message_thread_id': MESSAGE_THREAD_ID,
        'text': text,
    }
    req = Request(url, data=urlencode(body).encode(), method='POST')
    with urlopen(req, timeout=20) as resp:
        raw = resp.read().decode('utf-8')
        data = json.loads(raw)
        if not data.get('ok'):
            raise RuntimeError(f'Telegram send failed: {raw}')
    append_runtime_log('send.log', text + '\n---\n')


def write_latest_quote(text: str) -> None:
    RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
    QUOTE_FILE.write_text(text, encoding='utf-8')


def resolve_front_contract(api: sj.Shioaji):
    contracts = getattr(api.Contracts.Futures, CONTRACT_CODE)
    candidates = []
    for name in dir(contracts):
        if name.startswith('_'):
            continue
        try:
            c = getattr(contracts, name)
        except Exception:
            continue
        code = getattr(c, 'code', None)
        delivery_month = getattr(c, 'delivery_month', None)
        if code and delivery_month:
            candidates.append(c)
    if not candidates:
        raise RuntimeError(f'No futures contracts found for {CONTRACT_CODE}')
    candidates.sort(key=lambda c: getattr(c, 'delivery_month'))
    return candidates[0]


def fetch_price_payload(api: sj.Shioaji) -> dict:
    contract = resolve_front_contract(api)
    snapshot = api.snapshots([contract])[0]
    snap = snapshot if isinstance(snapshot, dict) else snapshot.__dict__
    dt = datetime.now(timezone.utc).astimezone().strftime('%Y-%m-%d %H:%M:%S %Z')
    return {
        'contract_code': getattr(contract, 'code', CONTRACT_CODE),
        'delivery_month': getattr(contract, 'delivery_month', ''),
        'close': snap.get('close'),
        'ts': dt,
    }


def format_message(p: dict) -> str:
    return (
        f"台指期 {p['contract_code']} {p['delivery_month']} 成交價：{p['close']}\n"
        f"時間：{p['ts']}"
    )


def is_regular_session(now: datetime | None = None) -> bool:
    now = now or datetime.now().astimezone()
    if now.weekday() >= 5:
        return False
    current = now.timetz().replace(tzinfo=None)
    return dt_time(8, 45) <= current < dt_time(13, 45)


def current_poll_seconds(now: datetime | None = None) -> int:
    return REGULAR_SESSION_POLL_SECONDS if is_regular_session(now) else AFTER_HOURS_POLL_SECONDS


def main() -> int:
    api = sj.Shioaji(simulation=False)
    api.login(api_key=SHIOAJI_API_KEY, secret_key=SHIOAJI_SECRET_KEY)
    tg_send('台指期報價 service 已啟動（盤中 5 分鐘／盤後 30 分鐘）')
    while True:
        try:
            payload = fetch_price_payload(api)
            quote_text = format_message(payload)
            tg_send(quote_text)
            write_latest_quote(quote_text)
        except Exception as e:
            tg_send(f'台指期報價 service 錯誤: {e}')
            append_runtime_log('stderr.log', f'{datetime.now().astimezone().isoformat()} {e}\n')
        time.sleep(current_poll_seconds())


if __name__ == '__main__':
    raise SystemExit(main())
