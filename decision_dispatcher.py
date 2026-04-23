#!/usr/bin/env python3
from __future__ import annotations

import json
import os
import time
import uuid
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse, urlunparse

import websocket

from config import DOTENV_PATH, SERVICE_DIR, config_source, config_value, require_config

RUNTIME_DIR = Path(config_value('RUNTIME_DIR', str(SERVICE_DIR / 'runtime')))
QUOTE_FILE = RUNTIME_DIR / 'latest_quote.txt'
STATE_FILE = RUNTIME_DIR / 'dispatcher-state.json'
DISPATCH_LOG = RUNTIME_DIR / 'finance-master-dispatch.log'
CONTEXT_DIR = Path(config_value('FINANCE_MASTER_CONTEXT_DIR', '/app/context'))
CONTEXT_PATHS = [
    CONTEXT_DIR / 'feeds_finance.json',
    CONTEXT_DIR / 'finance_feeds.json',
    CONTEXT_DIR / 'finance_feed.json',
]
OPENCLAW_GATEWAY_URL = config_value('OPENCLAW_GATEWAY_URL', 'ws://127.0.0.1:18789')
OPENCLAW_GATEWAY_TOKEN = require_config('OPENCLAW_GATEWAY_TOKEN')
OPENCLAW_AGENT_ID = config_value('OPENCLAW_AGENT_ID', 'finance-master')
OPENCLAW_SESSION_KEY = config_value('OPENCLAW_SESSION_KEY', '').strip()
OPENCLAW_TIMEOUT_MS = int(config_value('OPENCLAW_TIMEOUT_MS', '120000'))
PREVIEW_WAIT_SECONDS = int(config_value('OPENCLAW_PREVIEW_WAIT_SECONDS', '90'))
PREVIEW_POLL_INTERVAL = float(config_value('OPENCLAW_PREVIEW_POLL_INTERVAL', '3'))
POLL_SECONDS = int(config_value('DISPATCHER_POLL_SECONDS', '15'))
TELEGRAM_CHAT_ID = config_value('TELEGRAM_CHAT_ID', '').strip()
TELEGRAM_THREAD_ID = config_value('TELEGRAM_THREAD_ID', '').strip()


def running_in_container() -> bool:
    return Path('/.dockerenv').exists() or os.environ.get('OPENCLAW_IN_DOCKER', '').lower() in {'1', 'true', 'yes'}


def normalized_gateway_url() -> str:
    parsed = urlparse(OPENCLAW_GATEWAY_URL)
    host = parsed.hostname or ''
    if running_in_container() and host in {'127.0.0.1', 'localhost'}:
        netloc = parsed.netloc.replace(host, 'host.docker.internal')
        return urlunparse(parsed._replace(netloc=netloc))
    return OPENCLAW_GATEWAY_URL


def load_state() -> dict:
    if STATE_FILE.exists():
        try:
            return json.loads(STATE_FILE.read_text(encoding='utf-8'))
        except Exception:
            pass
    return {'last_sent_block': ''}


def save_state(state: dict) -> None:
    RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding='utf-8')


def append_log(payload: dict) -> None:
    RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
    with DISPATCH_LOG.open('a', encoding='utf-8') as f:
        f.write(json.dumps(payload, ensure_ascii=False, indent=2))
        f.write('\n===\n')


def default_session_key() -> tuple[str, str]:
    if OPENCLAW_SESSION_KEY:
        return OPENCLAW_SESSION_KEY, config_source('OPENCLAW_SESSION_KEY')
    if TELEGRAM_CHAT_ID and TELEGRAM_THREAD_ID:
        return f'agent:{OPENCLAW_AGENT_ID}:telegram:group:{TELEGRAM_CHAT_ID}:topic:{TELEGRAM_THREAD_ID}', 'TELEGRAM_CHAT_ID+TELEGRAM_THREAD_ID'
    if TELEGRAM_CHAT_ID:
        return f'agent:{OPENCLAW_AGENT_ID}:telegram:group:{TELEGRAM_CHAT_ID}', 'TELEGRAM_CHAT_ID'
    return f'agent:{OPENCLAW_AGENT_ID}:main', 'fallback-main'


def collect_market_context() -> str:
    snippets = []
    for path in CONTEXT_PATHS:
        try:
            if not path.exists():
                continue
            data = json.loads(path.read_text(encoding='utf-8'))
            if isinstance(data, list):
                items = data
            elif isinstance(data, dict):
                items = data.get('items') or data.get('articles') or data.get('entries') or []
            else:
                items = []
            normalized_items = [item for item in items if isinstance(item, dict)]
            for item in normalized_items[:5]:
                title = item.get('title') or item.get('headline')
                summary = item.get('summary') or item.get('snippet') or ''
                if title:
                    snippets.append(f'- {title}' + (f' | {summary[:140]}' if summary else ''))
            if snippets:
                break
        except Exception as e:
            snippets.append(f'- market context read error: {e}')
            break
    return '\n'.join(snippets) if snippets else '- 無額外新聞摘要可用'


def latest_quote_block() -> str:
    if not QUOTE_FILE.exists():
        return ''
    return QUOTE_FILE.read_text(encoding='utf-8').strip()


def build_prompt(quote_block: str) -> str:
    market_context = collect_market_context()
    return f'''你是 finance-master。收到最新期貨報價如下：\n\n{quote_block}\n\n另外補充最近市場背景 / 重要資訊：\n{market_context}\n\n請你自己用 Shioaji 查詢當前期貨持倉、可用額度與其他必要即時資料，再做出交易建議。\n\n硬規則：\n- 大方向：絕對多頭\n- 目標：找相對低點加碼，相對高點賣出\n- 不做避險用途\n- 不主動建議開空\n- 總額度上限只有 4 口，必須納入\n- 不可依賴聊天上下文腦補口數，必須自己現查\n- 賣出代表多單減碼 / 獲利了結，不是開空\n\n請只輸出：\n1. 結論：買進 / 賣出 / 不動\n2. 理由：2-4 點\n3. 口數與 4 口限制如何影響本次判斷\n4. 風險提醒：1-2 點\n'''


class GatewaySession:
    def __init__(self, url: str, token: str):
        self.url = url
        self.token = token
        self.ws: websocket.WebSocket | None = None

    def __enter__(self) -> 'GatewaySession':
        self.ws = websocket.create_connection(self.url, timeout=30, suppress_origin=True)
        challenge = json.loads(self.ws.recv())
        nonce = challenge.get('payload', {}).get('nonce')
        if not nonce:
            raise RuntimeError(f'gateway challenge missing nonce: {challenge}')
        self.request(
            'connect',
            {
                'minProtocol': 3,
                'maxProtocol': 3,
                'client': {
                    'id': 'gateway-client',
                    'version': '2026.4.21',
                    'platform': 'linux',
                    'mode': 'backend',
                },
                'auth': {'token': self.token},
                'role': 'operator',
                'scopes': ['operator.admin'],
            },
        )
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        if self.ws is not None:
            self.ws.close()
            self.ws = None

    def request(self, method: str, params: dict) -> dict:
        if self.ws is None:
            raise RuntimeError('gateway websocket not connected')
        req_id = str(uuid.uuid4())
        frame = {'type': 'req', 'id': req_id, 'method': method, 'params': params}
        self.ws.send(json.dumps(frame, ensure_ascii=False))
        while True:
            msg = json.loads(self.ws.recv())
            if msg.get('type') == 'event':
                continue
            if msg.get('type') != 'res' or msg.get('id') != req_id:
                continue
            if not msg.get('ok'):
                err = msg.get('error') or {}
                raise RuntimeError(f"{method} failed: {err.get('code')} {err.get('message')} details={err.get('details')}")
            return msg.get('payload')


def preview_has_assistant_reply(preview_result: dict, prompt: str) -> bool:
    for preview in preview_result.get('previews', []):
        for item in preview.get('items', []):
            if item.get('role') != 'assistant':
                continue
            text = (item.get('text') or '').strip()
            if text and text != prompt.strip():
                return True
    return False


def dispatch_quote(quote: str) -> dict:
    prompt = build_prompt(quote)
    gateway_url = normalized_gateway_url()
    session_key, session_key_source = default_session_key()
    with GatewaySession(gateway_url, OPENCLAW_GATEWAY_TOKEN) as gateway:
        create_result = gateway.request('sessions.create', {'key': session_key, 'agentId': OPENCLAW_AGENT_ID})
        send_result = gateway.request(
            'sessions.send',
            {'key': session_key, 'message': prompt, 'timeoutMs': OPENCLAW_TIMEOUT_MS},
        )
        preview_result = gateway.request('sessions.preview', {'keys': [session_key], 'limit': 6, 'maxChars': 4000})
        deadline = time.time() + max(PREVIEW_WAIT_SECONDS, 0)
        while PREVIEW_WAIT_SECONDS > 0 and time.time() < deadline and not preview_has_assistant_reply(preview_result, prompt):
            time.sleep(max(PREVIEW_POLL_INTERVAL, 0.5))
            preview_result = gateway.request('sessions.preview', {'keys': [session_key], 'limit': 6, 'maxChars': 4000})
    return {
        'ts': datetime.now().astimezone().isoformat(),
        'gatewayUrl': gateway_url,
        'quote': quote,
        'sessionKey': session_key,
        'sessionKeySource': session_key_source,
        'dotenvPath': str(DOTENV_PATH),
        'create': create_result,
        'send': send_result,
        'preview': preview_result,
        'assistantReplyObserved': preview_has_assistant_reply(preview_result, prompt),
    }


def main() -> int:
    state = load_state()
    while True:
        quote = latest_quote_block()
        if quote and quote != state.get('last_sent_block'):
            try:
                result = dispatch_quote(quote)
                append_log(result)
                state['last_sent_block'] = quote
                save_state(state)
            except Exception as e:
                append_log({'ts': datetime.now().astimezone().isoformat(), 'quote': quote, 'error': str(e)})
        time.sleep(POLL_SECONDS)


if __name__ == '__main__':
    raise SystemExit(main())
