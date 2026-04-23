# tw-futures-ticker

A small two-part service for Taiwan index futures monitoring:

1. `ticker.py` logs into Shioaji, fetches the front-month `TXF` quote, posts the raw quote into Telegram, and writes the latest quote to `runtime/latest_quote.txt`.
2. `decision_dispatcher.py` runs separately, watches that quote file, and forwards each new quote to the OpenClaw `finance-master` agent for an action recommendation.

## How ticker delivery works
- The ticker sends a startup message, then posts the latest front-month futures quote to the configured Telegram chat/thread.
- During the regular day session it polls every 300 seconds by default.
- Outside the regular day session it polls every 1800 seconds by default.
- Every successful quote update is also written to `runtime/latest_quote.txt` so the dispatcher can dedupe and forward it.

## How finance-master / OpenClaw dispatch works
- `decision_dispatcher.py` reads the same service `.env` file directly and does not rely on whatever ambient shell env happens to exist.
- When `runtime/latest_quote.txt` changes, it builds a prompt for `finance-master` with:
  - the latest quote block
  - optional finance feed context from `FINANCE_MASTER_CONTEXT_DIR`
  - the trading rules baked into `build_prompt()`
- It then connects to the OpenClaw gateway and sends the prompt into the configured `finance-master` session.
- Dispatch results and preview evidence are written to `runtime/finance-master-dispatch.log`.
- Duplicate quote blocks are suppressed via `runtime/dispatcher-state.json`.

## Expected topic / session behavior
- The intended Telegram topic is `4077` via `TELEGRAM_THREAD_ID=4077`.
- If `OPENCLAW_SESSION_KEY` is unset, the dispatcher derives this session key shape:
  - `agent:finance-master:telegram:group:<TELEGRAM_CHAT_ID>:topic:4077`
- That means repeated dispatches land in the same finance-master Telegram topic-scoped session instead of creating a fresh unrelated thread each time.
- If you need a different routing target, set `OPENCLAW_SESSION_KEY` explicitly in `.env`.

## Required environment variables
Required:
- `SHIOAJI_API_KEY`
- `SHIOAJI_SECRET_KEY`
- `TELEGRAM_BOT_TOKEN`
- `TELEGRAM_CHAT_ID`
- `TELEGRAM_THREAD_ID`
- `OPENCLAW_GATEWAY_TOKEN`

Usually set as well:
- `FUTURES_CONTRACT_CODE` (default `TXF`)
- `REGULAR_SESSION_POLL_SECONDS` (default `300`)
- `AFTER_HOURS_POLL_SECONDS` (default `1800`)
- `DISPATCHER_POLL_SECONDS` (default `15`)
- `RUNTIME_DIR` (default `./runtime` on host, `/app/runtime` in Docker)
- `FINANCE_MASTER_CONTEXT_DIR`
- `OPENCLAW_GATEWAY_URL` (default `ws://127.0.0.1:18789`)
- `OPENCLAW_AGENT_ID` (default `finance-master`)
- `OPENCLAW_SESSION_KEY` (optional override)
- `OPENCLAW_TIMEOUT_MS`
- `OPENCLAW_PREVIEW_WAIT_SECONDS`
- `OPENCLAW_PREVIEW_POLL_INTERVAL`

See `.env.example` for the full template.

## Local host run
```bash
cd services/tw-futures-ticker
cp .env.example .env
# fill in real secrets

python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

python3 decision_dispatcher.py
# in another terminal
python3 ticker.py
```

## Docker run path
The supported Docker shape here is: containerize the quote ticker, run the dispatcher on the host.

Build the image:
```bash
cd services/tw-futures-ticker
docker build -t tw-futures-ticker:test .
```

Run the ticker container:
```bash
docker rm -f tw-futures-ticker >/dev/null 2>&1 || true
docker run -d --name tw-futures-ticker \
  --restart unless-stopped \
  --env-file .env \
  -v "$PWD/runtime:/app/runtime" \
  tw-futures-ticker:test
```

Run the dispatcher on the host against the same `.env` and `runtime/` directory:
```bash
python3 decision_dispatcher.py
```

## Runtime files
- `runtime/latest_quote.txt`: latest raw quote block from the ticker
- `runtime/send.log`: Telegram messages sent by the ticker
- `runtime/finance-master-dispatch.log`: gateway dispatch results / previews
- `runtime/dispatcher-state.json`: quote dedupe state
- `runtime/shioaji.log`: Shioaji client log
- `runtime/stderr.log`: ticker-side exception log

## Known limitations
- The dispatcher expects a valid OpenClaw gateway token with the needed write/admin scopes.
- The service assumes the finance-master side can resolve and act on the trading prompt; this repo only handles quote delivery and dispatch.
- `decision_dispatcher.py` currently runs as a foreground loop; there is no separate launchd/systemd packaging in this repo.
- The ticker posts whole-message snapshots, not tick-level streaming.
- No automated unit tests yet; verification is currently smoke-test oriented.
