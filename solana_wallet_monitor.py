import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, getcontext
from typing import Dict, List, Optional, Tuple


getcontext().prec = 50


# Preferred setup for GitHub + Railway:
# keep secrets and wallet list in environment variables instead of committing them.
WALLETS_TO_MONITOR = [
    wallet.strip()
    for wallet in os.getenv("WALLETS_TO_MONITOR", "").split(",")
    if wallet.strip()
]

TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "PUT_BOT_TOKEN_HERE")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "PUT_CHAT_ID_HERE")

# Public Solana RPC works for a light personal monitor. Replace if you have a private RPC.
SOLANA_RPC_URL = os.getenv("SOLANA_RPC_URL", "https://api.mainnet-beta.solana.com")

# Public RPC safe mode.
POLL_INTERVAL_SECONDS = int(os.getenv("POLL_INTERVAL_SECONDS", "60"))

# How many recent signatures to inspect per wallet on each poll.
SIGNATURE_PAGE_LIMIT = int(os.getenv("SIGNATURE_PAGE_LIMIT", "3"))

# Public RPC often rate-limits bursts. Small gaps help a lot.
PER_WALLET_DELAY_SECONDS = float(os.getenv("PER_WALLET_DELAY_SECONDS", "4"))
RATE_LIMIT_BACKOFF_SECONDS = int(os.getenv("RATE_LIMIT_BACKOFF_SECONDS", "30"))

# Skip old activity on startup; only new activity after launch triggers alerts.
SKIP_HISTORY_ON_START = os.getenv("SKIP_HISTORY_ON_START", "true").lower() == "true"

# Solscan links in alerts.
SOLSCAN_WALLET_URL = "https://solscan.io/account/{address}"
SOLSCAN_TX_URL = "https://solscan.io/tx/{signature}"


@dataclass
class AssetDelta:
    asset: str
    amount: Decimal


def rpc_request(method: str, params: List[object]) -> object:
    payload = json.dumps(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": method,
            "params": params,
        }
    ).encode("utf-8")

    request = urllib.request.Request(
        SOLANA_RPC_URL,
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )

    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            body = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if exc.code == 429:
            retry_after = exc.headers.get("Retry-After")
            if retry_after:
                raise RuntimeError(f"RATE_LIMIT:{retry_after}") from exc
            raise RuntimeError(f"RATE_LIMIT:{RATE_LIMIT_BACKOFF_SECONDS}") from exc
        raise

    if "error" in body:
        raise RuntimeError(f"RPC error for {method}: {body['error']}")

    return body["result"]


def telegram_send(message: str) -> None:
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    payload = urllib.parse.urlencode(
        {
            "chat_id": TELEGRAM_CHAT_ID,
            "text": message,
            "disable_web_page_preview": "true",
        }
    ).encode("utf-8")

    request = urllib.request.Request(url, data=payload, method="POST")
    with urllib.request.urlopen(request, timeout=20) as response:
        response.read()


def telegram_test_message() -> str:
    wallets_preview = ", ".join(short_address(wallet) for wallet in WALLETS_TO_MONITOR[:3])
    if len(WALLETS_TO_MONITOR) > 3:
        wallets_preview += f" and {len(WALLETS_TO_MONITOR) - 3} more"

    return "\n".join(
        [
            "Solana alert: test message",
            f"Wallets configured: {len(WALLETS_TO_MONITOR)}",
            f"Preview: {wallets_preview or 'none'}",
            f"RPC: {SOLANA_RPC_URL}",
        ]
    )


def get_signatures_for_wallet(wallet: str) -> List[dict]:
    return rpc_request(
        "getSignaturesForAddress",
        [
            wallet,
            {
                "limit": SIGNATURE_PAGE_LIMIT,
            },
        ],
    )


def get_transaction(signature: str) -> Optional[dict]:
    return rpc_request(
        "getTransaction",
        [
            signature,
            {
                "encoding": "jsonParsed",
                "maxSupportedTransactionVersion": 0,
                "commitment": "confirmed",
            },
        ],
    )


def short_address(value: str, prefix: int = 4, suffix: int = 4) -> str:
    if len(value) <= prefix + suffix + 3:
        return value
    return f"{value[:prefix]}...{value[-suffix:]}"


def decimal_from_any(value: object) -> Decimal:
    if value is None:
        return Decimal("0")

    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        return Decimal("0")


def normalize_token_amount(entry: dict) -> Decimal:
    ui_amount_string = entry.get("uiTokenAmount", {}).get("uiAmountString")
    amount_raw = entry.get("uiTokenAmount", {}).get("amount")
    decimals = entry.get("uiTokenAmount", {}).get("decimals", 0)

    if ui_amount_string is not None:
        return decimal_from_any(ui_amount_string)

    if amount_raw is None:
        return Decimal("0")

    divisor = Decimal(10) ** int(decimals)
    return decimal_from_any(amount_raw) / divisor


def collect_token_balances(entries: List[dict], wallet: str) -> Dict[str, Decimal]:
    balances: Dict[str, Decimal] = defaultdict(lambda: Decimal("0"))

    for entry in entries:
        owner = entry.get("owner")
        if owner != wallet:
            continue

        mint = entry.get("mint", "UNKNOWN_MINT")
        balances[mint] += normalize_token_amount(entry)

    return dict(balances)


def extract_wallet_deltas(tx: dict, wallet: str) -> Tuple[Decimal, List[AssetDelta]]:
    meta = tx.get("meta") or {}
    transaction = tx.get("transaction") or {}
    message = transaction.get("message") or {}
    account_keys = message.get("accountKeys") or []

    wallet_index = None
    for index, key_entry in enumerate(account_keys):
        pubkey = key_entry["pubkey"] if isinstance(key_entry, dict) else key_entry
        if pubkey == wallet:
            wallet_index = index
            break

    sol_delta = Decimal("0")
    if wallet_index is not None:
        pre_balances = meta.get("preBalances") or []
        post_balances = meta.get("postBalances") or []
        if wallet_index < len(pre_balances) and wallet_index < len(post_balances):
            sol_delta = (
                decimal_from_any(post_balances[wallet_index])
                - decimal_from_any(pre_balances[wallet_index])
            ) / Decimal("1000000000")

    pre_token_balances = collect_token_balances(meta.get("preTokenBalances") or [], wallet)
    post_token_balances = collect_token_balances(meta.get("postTokenBalances") or [], wallet)

    token_deltas: List[AssetDelta] = []
    all_mints = set(pre_token_balances) | set(post_token_balances)
    for mint in sorted(all_mints):
        delta = post_token_balances.get(mint, Decimal("0")) - pre_token_balances.get(
            mint, Decimal("0")
        )
        if delta != 0:
            token_deltas.append(AssetDelta(asset=mint, amount=delta))

    return sol_delta, token_deltas


def infer_activity_label(sol_delta: Decimal, token_deltas: List[AssetDelta], failed: bool) -> str:
    if failed:
        return "Failed transaction"

    positives = 1 if sol_delta > 0 else 0
    negatives = 1 if sol_delta < 0 else 0

    for delta in token_deltas:
        if delta.amount > 0:
            positives += 1
        elif delta.amount < 0:
            negatives += 1

    if positives > 0 and negatives > 0:
        return "Swap / multi-asset interaction"
    if sol_delta > 0:
        return "Incoming SOL"
    if sol_delta < 0:
        return "Outgoing SOL"
    if any(delta.amount > 0 for delta in token_deltas):
        return "Incoming token"
    if any(delta.amount < 0 for delta in token_deltas):
        return "Outgoing token"
    return "Wallet interaction"


def fmt_decimal(value: Decimal) -> str:
    normalized = value.normalize()
    text = format(normalized, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text if text else "0"


def build_alert(wallet: str, signature: str, tx: dict) -> str:
    block_time = tx.get("blockTime")
    meta = tx.get("meta") or {}
    err = meta.get("err")
    failed = err is not None

    sol_delta, token_deltas = extract_wallet_deltas(tx, wallet)
    activity_label = infer_activity_label(sol_delta, token_deltas, failed)

    lines = [
        f"Solana alert: {activity_label}",
        f"Wallet: {wallet}",
        f"Wallet link: {SOLSCAN_WALLET_URL.format(address=wallet)}",
        f"Tx: {SOLSCAN_TX_URL.format(signature=signature)}",
    ]

    if block_time:
        dt = datetime.fromtimestamp(block_time, tz=timezone.utc)
        lines.append(f"Block time: {dt.isoformat()}")

    if sol_delta != 0:
        sign = "+" if sol_delta > 0 else ""
        lines.append(f"SOL: {sign}{fmt_decimal(sol_delta)} SOL")

    if token_deltas:
        lines.append("Token changes:")
        for delta in token_deltas:
            sign = "+" if delta.amount > 0 else ""
            lines.append(f"- {sign}{fmt_decimal(delta.amount)} {short_address(delta.asset, 6, 6)}")

    if not token_deltas and sol_delta == 0:
        lines.append("Balance delta for this wallet was not obvious, but the wallet appeared in a transaction.")

    if failed:
        lines.append(f"Status: failed ({err})")
    else:
        lines.append("Status: seen")

    return "\n".join(lines)


def bootstrap_seen_signatures(wallets: List[str]) -> Dict[str, Optional[str]]:
    seen: Dict[str, Optional[str]] = {}

    for wallet in wallets:
        while True:
            try:
                signatures = get_signatures_for_wallet(wallet)
                seen[wallet] = signatures[0]["signature"] if signatures and SKIP_HISTORY_ON_START else None
                break
            except Exception as exc:  # noqa: BLE001
                backoff = parse_backoff_seconds(exc)
                if backoff is not None:
                    print(f"[bootstrap rate-limit] {wallet}: sleeping {backoff}s")
                    time.sleep(backoff)
                    continue

                print(f"[bootstrap] Failed to read {wallet}: {exc}")
                seen[wallet] = None
                break

        time.sleep(PER_WALLET_DELAY_SECONDS)

    return seen


def find_new_signatures(signatures: List[dict], last_seen_signature: Optional[str]) -> List[str]:
    fresh: List[str] = []

    for item in signatures:
        signature = item["signature"]
        if signature == last_seen_signature:
            break
        fresh.append(signature)

    fresh.reverse()
    return fresh


def validate_config() -> None:
    if not WALLETS_TO_MONITOR:
        raise ValueError("Add wallet addresses to WALLETS_TO_MONITOR before running.")

    if TELEGRAM_BOT_TOKEN == "PUT_BOT_TOKEN_HERE":
        raise ValueError("Set TELEGRAM_BOT_TOKEN before running.")

    if TELEGRAM_CHAT_ID == "PUT_CHAT_ID_HERE":
        raise ValueError("Set TELEGRAM_CHAT_ID before running.")


def validate_wallets_only() -> None:
    if not WALLETS_TO_MONITOR:
        raise ValueError("Add wallet addresses to WALLETS_TO_MONITOR before running.")


def run_test_telegram() -> None:
    validate_config()
    message = telegram_test_message()
    telegram_send(message)
    print("Telegram test message sent.")


def run_test_wallet() -> None:
    validate_wallets_only()
    wallet = WALLETS_TO_MONITOR[0]
    signatures = get_signatures_for_wallet(wallet)
    if not signatures:
        print(f"No recent signatures found for {wallet}")
        return

    signature = signatures[0]["signature"]
    tx = get_transaction(signature)
    if tx is None:
        print(f"Transaction details were empty for {signature}")
        return

    print(build_alert(wallet, signature, tx))


def print_usage() -> None:
    print("Usage:")
    print("  python solana_wallet_monitor.py")
    print("  python solana_wallet_monitor.py --test-telegram")
    print("  python solana_wallet_monitor.py --test-wallet")


def parse_backoff_seconds(exc: Exception) -> Optional[int]:
    message = str(exc)
    if not message.startswith("RATE_LIMIT:"):
        return None

    raw_value = message.split(":", 1)[1].strip()
    try:
        return max(int(float(raw_value)), RATE_LIMIT_BACKOFF_SECONDS)
    except ValueError:
        return RATE_LIMIT_BACKOFF_SECONDS


def monitor_loop() -> None:
    validate_config()
    last_seen_by_wallet = bootstrap_seen_signatures(WALLETS_TO_MONITOR)

    print("Monitoring started.")
    for wallet, signature in last_seen_by_wallet.items():
        if signature:
            print(f"- {wallet}: anchored at {signature}")
        else:
            print(f"- {wallet}: no anchor yet")

    while True:
        for wallet in WALLETS_TO_MONITOR:
            try:
                signatures = get_signatures_for_wallet(wallet)
                new_signatures = find_new_signatures(signatures, last_seen_by_wallet.get(wallet))
                for signature in new_signatures:
                    tx = get_transaction(signature)
                    if tx is None:
                        continue

                    message = build_alert(wallet, signature, tx)
                    telegram_send(message)
                    print(f"[alert] {wallet} -> {signature}")
                    last_seen_by_wallet[wallet] = signature

                if signatures:
                    last_seen_by_wallet[wallet] = signatures[0]["signature"]

            except urllib.error.HTTPError as exc:
                print(f"[http] {wallet}: {exc}")
            except urllib.error.URLError as exc:
                print(f"[network] {wallet}: {exc}")
            except Exception as exc:  # noqa: BLE001
                backoff = parse_backoff_seconds(exc)
                if backoff is not None:
                    print(f"[rate-limit] {wallet}: sleeping {backoff}s")
                    time.sleep(backoff)
                else:
                    print(f"[error] {wallet}: {exc}")

            time.sleep(PER_WALLET_DELAY_SECONDS)

        time.sleep(POLL_INTERVAL_SECONDS)


if __name__ == "__main__":
    if len(sys.argv) == 1:
        monitor_loop()
    elif sys.argv[1] == "--test-telegram":
        run_test_telegram()
    elif sys.argv[1] == "--test-wallet":
        run_test_wallet()
    else:
        print_usage()
