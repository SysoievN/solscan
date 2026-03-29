# Solana Wallet Monitor

Simple personal monitor for a few Solana wallets. In the current public-RPC-safe setup it checks wallets every 60 seconds and sends a Telegram alert when it sees a new transaction involving that wallet.

## What it does

- Monitors regular Solana wallet addresses.
- Alerts on any new interaction found for the wallet.
- Shows SOL delta when visible.
- Shows SPL token deltas when visible.
- Helps spot swaps by showing both negative and positive asset changes.
- Skips old history on startup by default and only alerts on new activity after launch.

## Setup

This project is now configured to read values from environment variables.

Required:

- `WALLETS_TO_MONITOR`
- `TELEGRAM_BOT_TOKEN`
- `TELEGRAM_CHAT_ID`

Optional:

- `SOLANA_RPC_URL`
- `POLL_INTERVAL_SECONDS`
- `SIGNATURE_PAGE_LIMIT`
- `PER_WALLET_DELAY_SECONDS`
- `RATE_LIMIT_BACKOFF_SECONDS`
- `SKIP_HISTORY_ON_START`

Use [.env.example](C:/Users/User/Desktop/parse_pain/.env.example) as your reference.

## Run

```powershell
set WALLETS_TO_MONITOR=wallet1,wallet2
set TELEGRAM_BOT_TOKEN=your_bot_token
set TELEGRAM_CHAT_ID=your_chat_id
python solana_wallet_monitor.py
```

## Quick tests

Test that Telegram works:

```powershell
set WALLETS_TO_MONITOR=wallet1,wallet2
set TELEGRAM_BOT_TOKEN=your_bot_token
set TELEGRAM_CHAT_ID=your_chat_id
python solana_wallet_monitor.py --test-telegram
```

Test parsing of the latest transaction for the first wallet from `WALLETS_TO_MONITOR`:

```powershell
set WALLETS_TO_MONITOR=wallet1,wallet2
python solana_wallet_monitor.py --test-wallet
```

## Railway

1. Create a new GitHub repository.
2. Upload these files to the repository.
3. In Railway, create a new project and connect that GitHub repo.
4. In the Railway service settings, set the Start Command to:

```text
python solana_wallet_monitor.py
```

5. In Railway Variables, add:
   - `WALLETS_TO_MONITOR`
   - `TELEGRAM_BOT_TOKEN`
   - `TELEGRAM_CHAT_ID`
6. Deploy.

Example Railway value for `WALLETS_TO_MONITOR`:

```text
2f9tZURSx7dmG9KSN4CTJwo5UEmJKeGk9e93eGoykdj7,7hiC4U29oVwefu37sFQ6Tb5nyaZPaP4nczecFpsBJbbC
```

## Notes

- Public RPC can be enough for low-frequency wallets, but a private RPC is usually more stable.
- If you want startup to replay recent transactions instead of ignoring history, set `SKIP_HISTORY_ON_START=false`.
- Token names are shown as shortened mint addresses because plain Solana RPC does not reliably provide symbols for every token.
