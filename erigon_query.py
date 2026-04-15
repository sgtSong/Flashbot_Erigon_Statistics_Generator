import json
import os
import argparse
import time
import socket
from pathlib import Path
from urllib import request
from urllib.error import HTTPError, URLError
from decimal import Decimal
from datetime import datetime, timezone

import psycopg2
import requests

DB_CONFIG_INSPECT_PY = {
    "host": "localhost",
    "port": 34141,
    "dbname": "mev_inspect_py",
    "user": "mev_inspect_py",
}

RPC_URL = "http://localhost:8545"
DECIMALS_SELECTOR = "0x313ce567"
OUTPUT_NDJSON_PATH = "sandwiches.ndjson"
OUTPUT_WITH_PRICES_NDJSON_PATH = "sandwiches_with_prices.ndjson"
PAIR_OUTPUT_NDJSON_PATH = "victim_attacker_pairs.ndjson"
PRICE_CACHE_PATH = "coingecko_price_cache.json"
DEX_PRICE_CACHE_PATH = "coingecko_dex_price_cache.json"
PAIR_SENDER_CACHE_PATH = "victim_attacker_sender_cache.json"
COIN_LIST_NDJSON_PATH = "coingecko_coins_list.ndjson"
DEX_BEFORE_TIMESTAMP_OFFSET_SECONDS = 300
RPC_TIMEOUT_SECONDS = 10
RPC_MAX_RETRIES = 3
COINGECKO_TIMEOUT_SECONDS = 20
COINGECKO_MAX_RETRIES = 3
COINGECKO_MAX_REQUESTS_PER_MIN = 500
COINGECKO_MIN_REQUEST_INTERVAL_SECONDS = 60.0 / COINGECKO_MAX_REQUESTS_PER_MIN

ENV_PATH = Path(__file__).resolve().parent / ".env"


def _load_env_file(path: Path) -> None:
    if not path.exists():
        return

    try:
        with path.open("r", encoding="utf-8") as env_file:
            for raw_line in env_file:
                line = raw_line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue

                key, value = line.split("=", 1)
                key = key.strip()
                value = value.strip().strip('"').strip("'")
                if key and key not in os.environ:
                    os.environ[key] = value
    except OSError:
        return


_load_env_file(ENV_PATH)

COINGECKO_API_KEY = os.getenv("COINGECKO_API_KEY", "")
COINGECKO_BASE_URL = "https://pro-api.coingecko.com/api/v3"
CANONICAL_COIN_ID_BY_ETH_ADDRESS = {
    # WETH
    "0xc02aaa39b223fe8d0a0e5c4f27ead9083c756cc2": "weth",
    # USDT
    "0xdac17f958d2ee523a2206206994597c13d831ec7": "tether",
    # USDC
    "0xa0b86991c6218b36c1d19d4a2e9eb0ce3606eb48": "usd-coin",
}
FREQUENT_TOKEN_ADDRESSES = set(CANONICAL_COIN_ID_BY_ETH_ADDRESS.keys())
COINGECKO_HEADERS = {
    "accept": "application/json",
    "user-agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "accept-language": "en-US,en;q=0.9",
    "cache-control": "no-cache",
    "pragma": "no-cache",
}
if COINGECKO_API_KEY:
    COINGECKO_HEADERS["x-cg-pro-api-key"] = COINGECKO_API_KEY
_COINGECKO_LAST_REQUEST_AT = 0.0

FIRST_FIVE_SANDWICH_IDS_QUERY = """
SELECT DISTINCT ss.sandwich_id
FROM (
    SELECT sandwich_id, created_at, block_number, transaction_hash, trace_address
    FROM sandwiched_swaps
    ORDER BY created_at, block_number, transaction_hash, trace_address
    LIMIT 5
) ss
ORDER BY ss.sandwich_id
"""

SANDWICH_VICTIM_ROWS_QUERY = """
SELECT
    si.id AS sandwich_id,
    si.block_number,
    si.frontrun_swap_transaction_hash,
    si.backrun_swap_transaction_hash,
    ss.transaction_hash AS victim_transaction_hash,
    sw.contract_address,
    sw.token_in_address,
    sw.token_in_amount,
    sw.token_out_address,
    sw.token_out_amount,
    sw_fr.token_in_address AS frontrun_token_in_address,
    sw_fr.token_in_amount AS frontrun_token_in_amount,
    sw_fr.token_out_address AS frontrun_token_out_address,
    sw_fr.token_out_amount AS frontrun_token_out_amount,
    sw_br.token_in_address AS backrun_token_in_address,
    sw_br.token_in_amount AS backrun_token_in_amount,
    sw_br.token_out_address AS backrun_token_out_address,
    sw_br.token_out_amount AS backrun_token_out_amount
FROM sandwiches si
JOIN sandwiched_swaps ss
    ON ss.sandwich_id = si.id
JOIN swaps sw
    ON sw.block_number = ss.block_number
   AND sw.transaction_hash = ss.transaction_hash
   AND sw.trace_address = ss.trace_address
JOIN swaps sw_fr
    ON sw_fr.block_number = si.block_number
   AND sw_fr.transaction_hash = si.frontrun_swap_transaction_hash
   AND sw_fr.trace_address = si.frontrun_swap_trace_address
JOIN swaps sw_br
    ON sw_br.block_number = si.block_number
   AND sw_br.transaction_hash = si.backrun_swap_transaction_hash
   AND sw_br.trace_address = si.backrun_swap_trace_address
WHERE si.id = ANY(%s)
ORDER BY si.id, ss.block_number, ss.transaction_hash, ss.trace_address
"""


def _to_json_value(value):
    if isinstance(value, Decimal):
        return str(value)
    return value


def _log(message: str) -> None:
    ts = datetime.now(timezone.utc).isoformat(timespec="seconds")
    print(f"[{ts}] {message}", flush=True)


def _amount_usd(amount, price_usd, decimals) -> str | None:
    if amount is None or price_usd is None or decimals is None:
        return None

    try:
        amount_dec = Decimal(str(amount))
        price_dec = Decimal(str(price_usd))
        decimals_int = int(decimals)
        usd_value = (amount_dec * price_dec) / (Decimal(10) ** decimals_int)
        return str(usd_value)
    except Exception:
        return None


def _safe_decimal(value) -> Decimal | None:
    if value is None:
        return None
    try:
        return Decimal(str(value))
    except Exception:
        return None


def _victim_loss(input_usd, output_usd) -> str | None:
    input_dec = _safe_decimal(input_usd)
    output_dec = _safe_decimal(output_usd)
    if input_dec is None or output_dec is None or input_dec == 0:
        return None

    loss = Decimal("1") - (output_dec / input_dec)
    return str(loss)


def _sandwich_revenue(
    frontrun_input_usd,
    frontrun_output_usd,
    backrun_input_usd,
    backrun_output_usd,
) -> str | None:
    fi = _safe_decimal(frontrun_input_usd)
    fo = _safe_decimal(frontrun_output_usd)
    bi = _safe_decimal(backrun_input_usd)
    bo = _safe_decimal(backrun_output_usd)
    if None in (fi, fo, bi, bo):
        return None

    revenue = (fo + bo) - (fi + bi)
    return str(revenue)


def _rpc_call(method: str, params):
    payload = json.dumps(
        {
            "jsonrpc": "2.0",
            "method": method,
            "params": params,
            "id": 1,
        }
    ).encode("utf-8")

    req = request.Request(
        RPC_URL,
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    for attempt in range(1, RPC_MAX_RETRIES + 1):
        try:
            with request.urlopen(req, timeout=RPC_TIMEOUT_SECONDS) as resp:
                body = json.loads(resp.read().decode("utf-8"))
            break
        except (
            TimeoutError,
            socket.timeout,
            ConnectionResetError,
            BrokenPipeError,
            ConnectionAbortedError,
            URLError,
            OSError,
        ) as e:
            if attempt == RPC_MAX_RETRIES:
                raise RuntimeError(
                    f"RPC request failed for {method} after {RPC_MAX_RETRIES} attempts: {e}"
                ) from e
            backoff = min(0.5 * (2 ** (attempt - 1)), 2.0)
            _log(
                f"RPC retry {attempt}/{RPC_MAX_RETRIES - 1} for {method} after error: {e}"
            )
            time.sleep(backoff)

    if "error" in body:
        raise RuntimeError(f"RPC error on {method}: {body['error']}")

    return body.get("result")


def _load_price_cache() -> dict:
    if not os.path.exists(PRICE_CACHE_PATH):
        return {}

    try:
        with open(PRICE_CACHE_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    except (json.JSONDecodeError, OSError):
        return {}


def _save_price_cache(cache: dict) -> None:
    with open(PRICE_CACHE_PATH, "w", encoding="utf-8") as f:
        json.dump(cache, f, indent=2, sort_keys=True)
        f.write("\n")


def _load_dex_price_cache() -> dict:
    if not os.path.exists(DEX_PRICE_CACHE_PATH):
        return {}

    try:
        with open(DEX_PRICE_CACHE_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    except (json.JSONDecodeError, OSError):
        return {}


def _save_dex_price_cache(cache: dict) -> None:
    with open(DEX_PRICE_CACHE_PATH, "w", encoding="utf-8") as f:
        json.dump(cache, f, indent=2, sort_keys=True)
        f.write("\n")


def _load_completed_sandwich_ids(output_path: str) -> set[str]:
    if not os.path.exists(output_path):
        return set()

    completed_ids = set()
    with open(output_path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                item = json.loads(line)
            except json.JSONDecodeError:
                continue

            sandwich_id = item.get("sandwich_id")
            if sandwich_id:
                completed_ids.add(str(sandwich_id))

    return completed_ids


def _load_sender_cache(cache_path: str) -> dict[str, str | None]:
    if not os.path.exists(cache_path):
        return {}

    try:
        with open(cache_path, "r", encoding="utf-8") as f:
            cached = json.load(f)
    except (json.JSONDecodeError, OSError):
        return {}

    if not isinstance(cached, dict):
        return {}

    normalized: dict[str, str | None] = {}
    for tx_hash, sender in cached.items():
        if isinstance(tx_hash, str) and (isinstance(sender, str) or sender is None):
            normalized[tx_hash] = sender
    return normalized


def _save_sender_cache(cache_path: str, cache: dict[str, str | None]) -> None:
    with open(cache_path, "w", encoding="utf-8") as f:
        json.dump(cache, f, indent=2, sort_keys=True)
        f.write("\n")


def _sender_from_tx_hash(tx_hash: str, cache: dict[str, str | None]) -> str | None:
    if tx_hash in cache:
        return cache[tx_hash]

    try:
        receipt = _rpc_call("eth_getTransactionReceipt", [tx_hash])
        sender = receipt.get("from") if receipt else None
        if isinstance(sender, str):
            cache[tx_hash] = sender
            return sender
    except Exception as e:
        _log(f"Failed to resolve sender for tx {tx_hash}: {e}")

    cache[tx_hash] = None
    return None


def _append_victim_attacker_pair(
    pair_handle,
    sandwich_id: str | None,
    victim_tx_hash: str,
    backrun_tx_hash: str,
    sender_cache: dict[str, str | None],
) -> None:
    victim_sender = _sender_from_tx_hash(victim_tx_hash, sender_cache)
    attacker_sender = _sender_from_tx_hash(backrun_tx_hash, sender_cache)
    pair_handle.write(
        json.dumps(
            {
                "sandwich_id": sandwich_id,
                "victim_transaction_hash": victim_tx_hash,
                "backrun_transaction_hash": backrun_tx_hash,
                "victim": victim_sender,
                "attacker": attacker_sender,
            }
        )
    )
    pair_handle.write("\n")


def _load_coin_list() -> list[dict]:
    if not os.path.exists(COIN_LIST_NDJSON_PATH):
        url = f"{COINGECKO_BASE_URL}/coins/list?include_platform=true"
        response = _coingecko_get(url, timeout=60)
        response.raise_for_status()
        coin_list = response.json()

        with open(COIN_LIST_NDJSON_PATH, "w", encoding="utf-8") as f:
            for coin in coin_list:
                f.write(json.dumps(coin))
                f.write("\n")

        return coin_list

    coin_list = []
    with open(COIN_LIST_NDJSON_PATH, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            coin_list.append(json.loads(line))

    return coin_list


def _build_ethereum_coin_id_map(coin_list: list[dict]) -> dict:
    by_address = {}
    for coin in coin_list:
        coin_id = coin.get("id")
        symbol = (coin.get("symbol") or "").lower()
        platforms = coin.get("platforms") or {}
        ethereum_address = platforms.get("ethereum")
        if not coin_id or not ethereum_address:
            continue

        normalized_address = ethereum_address.lower()
        by_address.setdefault(normalized_address, []).append(
            {
                "id": coin_id,
                "symbol": symbol,
            }
        )

    coin_id_map = {}
    for address, candidates in by_address.items():
        canonical = CANONICAL_COIN_ID_BY_ETH_ADDRESS.get(address)
        if canonical:
            coin_id_map[address] = canonical
            continue

        if len(candidates) == 1:
            coin_id_map[address] = candidates[0]["id"]
            continue

        # Prefer an id that exactly matches symbol for popular canonical naming.
        symbol_matched = [c for c in candidates if c["id"] == c["symbol"] and c["symbol"]]
        if symbol_matched:
            coin_id_map[address] = symbol_matched[0]["id"]
            continue

        # Deterministic fallback to keep cache behavior stable.
        sorted_candidates = sorted(candidates, key=lambda c: (len(c["id"]), c["id"]))
        coin_id_map[address] = sorted_candidates[0]["id"]

    return coin_id_map


def _month_range_for_ts(ts: int) -> tuple[int, int]:
    dt = datetime.fromtimestamp(ts, tz=timezone.utc)
    start = datetime(dt.year, dt.month, 1, tzinfo=timezone.utc)

    if dt.month == 12:
        next_month = datetime(dt.year + 1, 1, 1, tzinfo=timezone.utc)
    else:
        next_month = datetime(dt.year, dt.month + 1, 1, tzinfo=timezone.utc)

    return int(start.timestamp()), int(next_month.timestamp())


def _coingecko_throttle() -> None:
    global _COINGECKO_LAST_REQUEST_AT

    now = time.monotonic()
    wait_s = COINGECKO_MIN_REQUEST_INTERVAL_SECONDS - (now - _COINGECKO_LAST_REQUEST_AT)
    if wait_s > 0:
        time.sleep(wait_s)
    _COINGECKO_LAST_REQUEST_AT = time.monotonic()


def _coingecko_get(
    url: str,
    *,
    timeout: float = COINGECKO_TIMEOUT_SECONDS,
    max_retries: int = COINGECKO_MAX_RETRIES,
) -> requests.Response:
    last_error = None
    for attempt in range(1, max_retries + 1):
        _coingecko_throttle()
        try:
            response = requests.get(url, headers=COINGECKO_HEADERS, timeout=timeout)
        except requests.RequestException as e:
            last_error = e
            if attempt == max_retries:
                raise
            backoff = min(0.5 * (2 ** (attempt - 1)), 5.0)
            _log(
                f"CoinGecko retry {attempt}/{max_retries - 1} for network error: {e}"
            )
            time.sleep(backoff)
            continue

        status = response.status_code
        if status in (429, 500, 502, 503, 504):
            if attempt == max_retries:
                return response

            retry_after = response.headers.get("Retry-After")
            if retry_after and retry_after.isdigit():
                backoff = float(retry_after)
            else:
                backoff = min(1.0 * (2 ** (attempt - 1)), 15.0)
            _log(
                "CoinGecko retry "
                f"{attempt}/{max_retries - 1} for HTTP {status}; backing off {backoff:.1f}s"
            )
            time.sleep(backoff)
            continue

        return response

    if last_error is not None:
        raise last_error
    raise RuntimeError("CoinGecko request failed unexpectedly")


def _coingecko_token_range_prices(coin_id: str, from_ts: int, to_ts: int) -> list:
    url = (
        f"{COINGECKO_BASE_URL}/coins/{coin_id}"
        f"/market_chart/range?vs_currency=usd&from={from_ts}&to={to_ts}"
    )
    try:
        response = _coingecko_get(url)
    except requests.RequestException as e:
        print(f"CoinGecko request error for {coin_id} [{from_ts}, {to_ts}]: {e}")
        raise

    if response.status_code >= 400:
        print(f"CoinGecko HTTP error for {coin_id} [{from_ts}, {to_ts}]: {response.status_code}")
        print(response.text)
        response.raise_for_status()

    print(f"CoinGecko response for {coin_id} [{from_ts}, {to_ts}]:")
    # print(response.text)
    body = response.json()

    return body.get("prices", [])


def _is_frequent_token(token_address: str) -> bool:
    return token_address.lower() in FREQUENT_TOKEN_ADDRESSES


def _extract_address_from_token_id(token_id: str | None) -> str | None:
    if not token_id:
        return None
    if "_" not in token_id:
        return None
    return token_id.split("_", 1)[1].lower()


def _coingecko_pool_metadata(pool_address: str) -> dict:
    url = f"{COINGECKO_BASE_URL}/onchain/networks/eth/pools/{pool_address}"
    response = _coingecko_get(url)
    if response.status_code >= 400:
        print(f"CoinGecko pool metadata HTTP error for {pool_address}: {response.status_code}")
        print(response.text)
        response.raise_for_status()
    return response.json()


def _coingecko_pool_ohlcv(
    pool_address: str,
    token_side: str,
    before_timestamp: int,
    time_unit: str = "minute",
    currency: str = "usd",
    aggregate: int = 1,
) -> dict:
    url = (
        f"{COINGECKO_BASE_URL}/onchain/networks/eth/pools/{pool_address}"
        f"/ohlcv/{time_unit}?token={token_side}&aggregate={aggregate}"
        f"&before_timestamp={before_timestamp}&currency={currency}"
    )
    response = _coingecko_get(url)
    if response.status_code >= 400:
        print(
            "CoinGecko pool OHLCV HTTP error "
            f"for {pool_address} token={token_side} before={before_timestamp} "
            f"unit={time_unit}: {response.status_code}"
        )
        print(response.text)
        response.raise_for_status()
    return response.json()


def _coingecko_pool_ohlcv_with_fallback(
    pool_address: str,
    token_side: str,
    before_timestamp: int,
    currency: str = "usd",
    aggregate: int = 1,
) -> dict:
    try:
        return _coingecko_pool_ohlcv(
            pool_address,
            token_side,
            before_timestamp,
            time_unit="minute",
            currency=currency,
            aggregate=aggregate,
        )
    except requests.HTTPError as e:
        response = e.response
        response_text = (response.text if response is not None else "").lower()
        should_try_second = (
            response is not None
            and response.status_code == 404
            and ("time period" in response_text or "doesn't exist" in response_text)
        )
        if not should_try_second:
            raise

        _log(
            "CoinGecko OHLCV minute period unavailable; retrying with second granularity "
            f"for pool={pool_address} token={token_side} before={before_timestamp}"
        )
        return _coingecko_pool_ohlcv(
            pool_address,
            token_side,
            before_timestamp,
            time_unit="second",
            currency=currency,
            aggregate=aggregate,
        )


def _nearest_ohlcv_price(ohlcv_list: list, target_ts: int) -> float | None:
    if not ohlcv_list:
        return None

    # OHLCV tuple format: [timestamp, open, high, low, close, volume]
    nearest_candle = min(ohlcv_list, key=lambda item: abs(int(item[0]) - target_ts))
    candle_ts = int(nearest_candle[0])
    open_price = float(nearest_candle[1])
    close_price = float(nearest_candle[4])

    # Pick open/close depending on which candle edge is closer to target timestamp.
    if abs(target_ts - candle_ts) <= abs(target_ts - (candle_ts + 60)):
        return open_price
    return close_price


def _pool_token_prices_usd_near_timestamp(
    pool_address: str,
    ts: int,
    runtime_cache: dict,
    persisted_cache: dict,
) -> dict:
    pool = pool_address.lower()
    before_ts = ts + DEX_BEFORE_TIMESTAMP_OFFSET_SECONDS

    meta_cache_key = f"pool_meta:{pool}"
    meta = runtime_cache.get(meta_cache_key)
    if meta is None:
        meta = persisted_cache.get(meta_cache_key)
    if meta is None:
        try:
            meta = _coingecko_pool_metadata(pool)
        except Exception as e:
            print(f"CoinGecko pool metadata fetch failed for {pool}: {e}")
            meta = {}
        runtime_cache[meta_cache_key] = meta
        persisted_cache[meta_cache_key] = meta

    if not (meta.get("data") or {}):
        return {
            "base_address": None,
            "quote_address": None,
            "base_usd": None,
            "quote_usd": None,
            "base_in_quote": None,
            "quote_in_base": None,
        }

    relationships = (meta.get("data") or {}).get("relationships") or {}
    attributes = (meta.get("data") or {}).get("attributes") or {}
    base_token_id = (((relationships.get("base_token") or {}).get("data") or {}).get("id"))
    quote_token_id = (((relationships.get("quote_token") or {}).get("data") or {}).get("id"))
    base_address = _extract_address_from_token_id(base_token_id)
    quote_address = _extract_address_from_token_id(quote_token_id)
    base_usd = attributes.get("base_token_price_usd")
    quote_usd = attributes.get("quote_token_price_usd")

    try:
        base_usd = float(base_usd) if base_usd is not None else None
    except (TypeError, ValueError):
        base_usd = None

    try:
        quote_usd = float(quote_usd) if quote_usd is not None else None
    except (TypeError, ValueError):
        quote_usd = None

    def get_ohlcv_prices(token_side: str) -> list:
        cache_key = f"pool_ohlcv:{pool}:{token_side}:{before_ts}:token"
        if cache_key in runtime_cache:
            return runtime_cache[cache_key]
        if cache_key in persisted_cache:
            runtime_cache[cache_key] = persisted_cache[cache_key]
            return runtime_cache[cache_key]

        try:
            # token=base -> price of base in quote token, token=quote -> quote in base.
            ohlcv_resp = _coingecko_pool_ohlcv_with_fallback(
                pool,
                token_side,
                before_ts,
                currency="token",
            )
            prices = (((ohlcv_resp.get("data") or {}).get("attributes") or {}).get("ohlcv_list")) or []
        except Exception as e:
            print(f"CoinGecko pool OHLCV fetch failed for {pool} token={token_side}: {e}")
            prices = []

        runtime_cache[cache_key] = prices
        persisted_cache[cache_key] = prices
        return prices

    base_ohlcv = get_ohlcv_prices("base")
    quote_ohlcv = get_ohlcv_prices("quote")

    return {
        "base_address": base_address,
        "quote_address": quote_address,
        "base_usd": base_usd,
        "quote_usd": quote_usd,
        "base_in_quote": _nearest_ohlcv_price(base_ohlcv, ts),
        "quote_in_base": _nearest_ohlcv_price(quote_ohlcv, ts),
    }


def _apply_pool_cross_rate_fallback(pool_cross: dict, token_prices_usd: dict) -> None:
    base = pool_cross.get("base_address")
    quote = pool_cross.get("quote_address")
    base_usd_meta = pool_cross.get("base_usd")
    quote_usd_meta = pool_cross.get("quote_usd")
    base_in_quote = pool_cross.get("base_in_quote")
    quote_in_base = pool_cross.get("quote_in_base")

    if not base or not quote:
        return

    # Run a few passes so one derived side can unlock the other side if needed.
    for _ in range(2):
        base_usd = token_prices_usd.get(base)
        quote_usd = token_prices_usd.get(quote)

        if base_usd is None and quote_usd is not None:
            if base_in_quote is not None:
                token_prices_usd[base] = quote_usd * base_in_quote
            elif quote_in_base not in (None, 0):
                token_prices_usd[base] = quote_usd / quote_in_base

        base_usd = token_prices_usd.get(base)
        quote_usd = token_prices_usd.get(quote)

        if quote_usd is None and base_usd is not None:
            if quote_in_base is not None:
                token_prices_usd[quote] = base_usd * quote_in_base
            elif base_in_quote not in (None, 0):
                token_prices_usd[quote] = base_usd / base_in_quote

    # Last resort: if cross-rate derivation could not fill a side, use pool metadata snapshot.
    if token_prices_usd.get(base) is None and base_usd_meta is not None:
        token_prices_usd[base] = base_usd_meta
    if token_prices_usd.get(quote) is None and quote_usd_meta is not None:
        token_prices_usd[quote] = quote_usd_meta


def _nearest_price(prices: list, ts: int) -> float | None:
    if not prices:
        return None

    target_ms = ts * 1000
    nearest = min(prices, key=lambda item: abs(item[0] - target_ms))
    return float(nearest[1])


def _token_price_usd_near_timestamp(
    token_address: str,
    ts: int,
    coin_id_map: dict,
    runtime_cache: dict,
    persisted_cache: dict,
) -> float | None:
    coin_id = coin_id_map.get(token_address.lower())
    if not coin_id:
        return None

    from_ts, to_ts = _month_range_for_ts(ts)
    cache_key = f"{coin_id}:{from_ts}:{to_ts}"

    if cache_key in runtime_cache:
        return _nearest_price(runtime_cache[cache_key], ts)

    cached_prices = persisted_cache.get(cache_key)
    if cached_prices is not None:
        runtime_cache[cache_key] = cached_prices
        return _nearest_price(cached_prices, ts)

    try:
        fetched_prices = _coingecko_token_range_prices(coin_id, from_ts, to_ts)
    except Exception as e:
        print(f"CoinGecko fetch failed for {coin_id} in range [{from_ts}, {to_ts}]: {e}")
        fetched_prices = []

    runtime_cache[cache_key] = fetched_prices
    persisted_cache[cache_key] = fetched_prices
    return _nearest_price(fetched_prices, ts)


def _display_price_for_token(
    token_address: str,
    usd_price: float | None,
    pool_cross: dict | None,
) -> tuple[float | None, bool | None]:
    if usd_price is not None and _is_frequent_token(token_address):
        return usd_price, True

    if pool_cross:
        token_lower = token_address.lower()
        base_address = pool_cross.get("base_address")
        quote_address = pool_cross.get("quote_address")
        base_in_quote = pool_cross.get("base_in_quote")
        quote_in_base = pool_cross.get("quote_in_base")

        if token_lower == base_address and base_in_quote is not None:
            return base_in_quote, False
        if token_lower == quote_address and quote_in_base is not None:
            return quote_in_base, False

    if usd_price is not None:
        return usd_price, True

    return None, None


def _timestamp_from_victim_tx(victim_tx_hash: str, cache: dict) -> str | None:
    if victim_tx_hash in cache:
        return cache[victim_tx_hash]

    try:
        receipt = _rpc_call("eth_getTransactionReceipt", [victim_tx_hash])
        if not receipt or not receipt.get("blockNumber"):
            cache[victim_tx_hash] = None
            return None

        block_number_hex = receipt["blockNumber"]
        block = _rpc_call("eth_getBlockByNumber", [block_number_hex, False])
        if not block or not block.get("timestamp"):
            cache[victim_tx_hash] = None
            return None

        ts = str(int(block["timestamp"], 16))
        cache[victim_tx_hash] = ts
        return ts
    except Exception as e:
        _log(f"Failed to resolve timestamp for victim tx {victim_tx_hash}: {e}")
        cache[victim_tx_hash] = None
        return None


def _token_decimals(token_address: str, cache: dict) -> int | None:
    if token_address in cache:
        return cache[token_address]

    try:
        result = _rpc_call(
            "eth_call",
            [{"to": token_address, "data": DECIMALS_SELECTOR}, "latest"],
        )
    except Exception:
        cache[token_address] = None
        return None

    if not result or result == "0x":
        cache[token_address] = None
        return None

    try:
        decimals = int(result, 16)
    except ValueError:
        cache[token_address] = None
        return None

    cache[token_address] = decimals
    return decimals


def query_sandwich_report(
    limit_rows: int | None = 5,
    output_paths: tuple[str, str] | None = None,
    pair_output_path: str | None = PAIR_OUTPUT_NDJSON_PATH,
):
    started_at = time.perf_counter()
    limit_label = "all" if limit_rows is None else str(limit_rows)
    _log(f"Starting report generation (limit={limit_label})")

    with psycopg2.connect(**DB_CONFIG_INSPECT_PY) as conn:
        with conn.cursor() as cur:
            _log("Fetching sandwich ids from database")
            if limit_rows is None:
                cur.execute(
                    """
                    SELECT DISTINCT sandwich_id
                    FROM sandwiched_swaps
                    ORDER BY sandwich_id
                    """
                )
            else:
                cur.execute(
                    """
                    SELECT DISTINCT sandwich_id
                    FROM (
                        SELECT sandwich_id, created_at, block_number, transaction_hash, trace_address
                        FROM sandwiched_swaps
                        ORDER BY created_at, block_number, transaction_hash, trace_address
                        LIMIT %s
                    ) ss
                    ORDER BY sandwich_id
                    """,
                    (limit_rows,),
                )
            sandwich_ids = [row[0] for row in cur.fetchall()]
            _log(f"Loaded {len(sandwich_ids)} sandwich ids")

            if not sandwich_ids:
                _log("No sandwich ids found, nothing to process")
                return {"sandwiches": [], "written_rows": 0}

            _log("Fetching sandwich victim rows for selected ids")
            cur.execute(SANDWICH_VICTIM_ROWS_QUERY, (sandwich_ids,))
            rows = cur.fetchall()
            _log(f"Loaded {len(rows)} swap rows for enrichment")

    tx_timestamp_cache = {}
    token_decimals_cache = {}
    token_prices_runtime_cache = {}
    token_prices_persisted_cache = _load_price_cache()
    token_dex_prices_runtime_cache = {}
    token_dex_prices_persisted_cache = _load_dex_price_cache()
    _log("Loading coin list and building coin id map")
    coin_list = _load_coin_list()
    coin_id_map = _build_ethereum_coin_id_map(coin_list)

    total_rows = len(rows)
    progress_step = max(100, total_rows // 100) if total_rows else 100
    _log(f"Processing {total_rows} rows (progress every {progress_step} rows)")

    sandwiches = []
    out_primary = None
    out_enriched = None
    out_pairs = None
    rows_written = 0
    rows_skipped = 0
    completed_ids = set()
    pair_completed_ids = set()
    sender_cache = _load_sender_cache(PAIR_SENDER_CACHE_PATH)

    if output_paths is not None:
        completed_ids = _load_completed_sandwich_ids(output_paths[0])
        if pair_output_path is not None:
            pair_completed_ids = _load_completed_sandwich_ids(pair_output_path)
        out_primary = open(output_paths[0], "a", encoding="utf-8")
        out_enriched = open(output_paths[1], "a", encoding="utf-8")
        if pair_output_path is not None:
            out_pairs = open(pair_output_path, "a", encoding="utf-8")
        _log(
            f"Streaming output to {output_paths[0]} and {output_paths[1]} "
            f"(resume with {len(completed_ids)} existing sandwich ids)"
        )
        if out_pairs is not None:
            _log(
                f"Appending victim-attacker pairs to {pair_output_path} "
                f"(resume with {len(pair_completed_ids)} existing sandwich ids)"
            )

    try:
        for idx, (
            sandwich_id,
            block_number,
            frontrun_tx,
            backrun_tx,
            victim_tx,
            contract_address,
            token_in_address,
            token_in_amount,
            token_out_address,
            token_out_amount,
            frontrun_token_in_address,
            frontrun_token_in_amount,
            frontrun_token_out_address,
            frontrun_token_out_amount,
            backrun_token_in_address,
            backrun_token_in_amount,
            backrun_token_out_address,
            backrun_token_out_amount,
        ) in enumerate(rows, start=1):
            if idx == 1 or idx % progress_step == 0 or idx == total_rows:
                _log(f"Processed {idx}/{total_rows} rows")

            if str(sandwich_id) in completed_ids:
                rows_skipped += 1
                continue

            timestamp = _timestamp_from_victim_tx(victim_tx, tx_timestamp_cache)
            timestamp_int = int(timestamp) if timestamp is not None else None
            victim_input_token_decimals = _token_decimals(token_in_address, token_decimals_cache)
            victim_output_token_decimals = _token_decimals(token_out_address, token_decimals_cache)
            frontrun_input_token_decimals = _token_decimals(
                frontrun_token_in_address,
                token_decimals_cache,
            )
            frontrun_output_token_decimals = _token_decimals(
                frontrun_token_out_address,
                token_decimals_cache,
            )
            backrun_input_token_decimals = _token_decimals(
                backrun_token_in_address,
                token_decimals_cache,
            )
            backrun_output_token_decimals = _token_decimals(
                backrun_token_out_address,
                token_decimals_cache,
            )

            victim_input_token_price_usd = None
            victim_output_token_price_usd = None
            frontrun_input_token_price_usd = None
            frontrun_output_token_price_usd = None
            backrun_input_token_price_usd = None
            backrun_output_token_price_usd = None
            pool_cross = None

            if timestamp_int is not None:
                if _is_frequent_token(token_in_address):
                    victim_input_token_price_usd = _token_price_usd_near_timestamp(
                        token_in_address,
                        timestamp_int,
                        coin_id_map,
                        token_prices_runtime_cache,
                        token_prices_persisted_cache,
                    )
                if _is_frequent_token(token_out_address):
                    victim_output_token_price_usd = _token_price_usd_near_timestamp(
                        token_out_address,
                        timestamp_int,
                        coin_id_map,
                        token_prices_runtime_cache,
                        token_prices_persisted_cache,
                    )
                if _is_frequent_token(frontrun_token_in_address):
                    frontrun_input_token_price_usd = _token_price_usd_near_timestamp(
                        frontrun_token_in_address,
                        timestamp_int,
                        coin_id_map,
                        token_prices_runtime_cache,
                        token_prices_persisted_cache,
                    )
                if _is_frequent_token(frontrun_token_out_address):
                    frontrun_output_token_price_usd = _token_price_usd_near_timestamp(
                        frontrun_token_out_address,
                        timestamp_int,
                        coin_id_map,
                        token_prices_runtime_cache,
                        token_prices_persisted_cache,
                    )
                if _is_frequent_token(backrun_token_in_address):
                    backrun_input_token_price_usd = _token_price_usd_near_timestamp(
                        backrun_token_in_address,
                        timestamp_int,
                        coin_id_map,
                        token_prices_runtime_cache,
                        token_prices_persisted_cache,
                    )
                if _is_frequent_token(backrun_token_out_address):
                    backrun_output_token_price_usd = _token_price_usd_near_timestamp(
                        backrun_token_out_address,
                        timestamp_int,
                        coin_id_map,
                        token_prices_runtime_cache,
                        token_prices_persisted_cache,
                    )

                # Fallback: use DEX OHLCV by pool address when token-level price is missing.
                needs_fallback = any(
                    price is None
                    for price in [
                        victim_input_token_price_usd,
                        victim_output_token_price_usd,
                        frontrun_input_token_price_usd,
                        frontrun_output_token_price_usd,
                        backrun_input_token_price_usd,
                        backrun_output_token_price_usd,
                    ]
                )
                if needs_fallback and contract_address:
                    pool_cross = _pool_token_prices_usd_near_timestamp(
                        contract_address,
                        timestamp_int,
                        token_dex_prices_runtime_cache,
                        token_dex_prices_persisted_cache,
                    )

                    token_prices_usd = {
                        token_in_address.lower(): victim_input_token_price_usd,
                        token_out_address.lower(): victim_output_token_price_usd,
                        frontrun_token_in_address.lower(): frontrun_input_token_price_usd,
                        frontrun_token_out_address.lower(): frontrun_output_token_price_usd,
                        backrun_token_in_address.lower(): backrun_input_token_price_usd,
                        backrun_token_out_address.lower(): backrun_output_token_price_usd,
                    }

                    _apply_pool_cross_rate_fallback(pool_cross, token_prices_usd)

                    if victim_input_token_price_usd is None:
                        victim_input_token_price_usd = token_prices_usd.get(token_in_address.lower())
                    if victim_output_token_price_usd is None:
                        victim_output_token_price_usd = token_prices_usd.get(token_out_address.lower())
                    if frontrun_input_token_price_usd is None:
                        frontrun_input_token_price_usd = token_prices_usd.get(
                            frontrun_token_in_address.lower()
                        )
                    if frontrun_output_token_price_usd is None:
                        frontrun_output_token_price_usd = token_prices_usd.get(
                            frontrun_token_out_address.lower()
                        )
                    if backrun_input_token_price_usd is None:
                        backrun_input_token_price_usd = token_prices_usd.get(
                            backrun_token_in_address.lower()
                        )
                    if backrun_output_token_price_usd is None:
                        backrun_output_token_price_usd = token_prices_usd.get(
                            backrun_token_out_address.lower()
                        )

            victim_input_token_price, victim_input_token_price_in_usd = _display_price_for_token(
                token_in_address,
                victim_input_token_price_usd,
                pool_cross,
            )
            victim_output_token_price, victim_output_token_price_in_usd = _display_price_for_token(
                token_out_address,
                victim_output_token_price_usd,
                pool_cross,
            )
            frontrun_input_token_price, frontrun_input_token_price_in_usd = _display_price_for_token(
                frontrun_token_in_address,
                frontrun_input_token_price_usd,
                pool_cross,
            )
            frontrun_output_token_price, frontrun_output_token_price_in_usd = _display_price_for_token(
                frontrun_token_out_address,
                frontrun_output_token_price_usd,
                pool_cross,
            )
            backrun_input_token_price, backrun_input_token_price_in_usd = _display_price_for_token(
                backrun_token_in_address,
                backrun_input_token_price_usd,
                pool_cross,
            )
            backrun_output_token_price, backrun_output_token_price_in_usd = _display_price_for_token(
                backrun_token_out_address,
                backrun_output_token_price_usd,
                pool_cross,
            )

            victim_input_usd = _amount_usd(
                token_in_amount,
                victim_input_token_price_usd,
                victim_input_token_decimals,
            )
            victim_output_usd = _amount_usd(
                token_out_amount,
                victim_output_token_price_usd,
                victim_output_token_decimals,
            )
            frontrun_input_usd = _amount_usd(
                frontrun_token_in_amount,
                frontrun_input_token_price_usd,
                frontrun_input_token_decimals,
            )
            frontrun_output_usd = _amount_usd(
                frontrun_token_out_amount,
                frontrun_output_token_price_usd,
                frontrun_output_token_decimals,
            )
            backrun_input_usd = _amount_usd(
                backrun_token_in_amount,
                backrun_input_token_price_usd,
                backrun_input_token_decimals,
            )
            backrun_output_usd = _amount_usd(
                backrun_token_out_amount,
                backrun_output_token_price_usd,
                backrun_output_token_decimals,
            )

            # If neither victim-side token price is USD-denominated, skip aggregate USD metrics.
            victim_pair_is_non_usd = (
                victim_input_token_price_in_usd is False
                and victim_output_token_price_in_usd is False
            )
            if victim_pair_is_non_usd:
                victim_loss = None
                sandwich_revenue = None
            else:
                victim_loss = _victim_loss(victim_input_usd, victim_output_usd)
                sandwich_revenue = _sandwich_revenue(
                    frontrun_input_usd,
                    frontrun_output_usd,
                    backrun_input_usd,
                    backrun_output_usd,
                )

            sandwich_item = {
                "sandwich_id": sandwich_id,
                "block_number": _to_json_value(block_number),
                "timestamp": timestamp,
                "pool_address": contract_address,
                "victim_transaction_hash": victim_tx,
                "frontrun_attack_transaction": frontrun_tx,
                "backrun_attack_transaction": backrun_tx,
                "victim_loss": victim_loss,
                "sandwich_revenue": sandwich_revenue,
                "swaps": [
                    {
                        "victim": {
                            "input_token_hash": token_in_address,
                            "input_token_decimal": victim_input_token_decimals,
                            "input_token_amount": _to_json_value(token_in_amount),
                            "input_token_price": victim_input_token_price,
                            "input_token_price_in_usd": victim_input_token_price_in_usd,
                            "input_usd": victim_input_usd,
                            "output_token_hash": token_out_address,
                            "output_token_decimal": victim_output_token_decimals,
                            "output_token_amount": _to_json_value(token_out_amount),
                            "output_token_price": victim_output_token_price,
                            "output_token_price_in_usd": victim_output_token_price_in_usd,
                            "output_usd": victim_output_usd,
                        },
                        "frontrun": {
                            "input_token_hash": frontrun_token_in_address,
                            "input_token_amount": _to_json_value(frontrun_token_in_amount),
                            "input_token_price": frontrun_input_token_price,
                            "input_token_price_in_usd": frontrun_input_token_price_in_usd,
                            "input_usd": frontrun_input_usd,
                            "output_token_hash": frontrun_token_out_address,
                            "output_token_amount": _to_json_value(frontrun_token_out_amount),
                            "output_token_price": frontrun_output_token_price,
                            "output_token_price_in_usd": frontrun_output_token_price_in_usd,
                            "output_usd": frontrun_output_usd,
                        },
                        "backrun": {
                            "input_token_hash": backrun_token_in_address,
                            "input_token_amount": _to_json_value(backrun_token_in_amount),
                            "input_token_price": backrun_input_token_price,
                            "input_token_price_in_usd": backrun_input_token_price_in_usd,
                            "input_usd": backrun_input_usd,
                            "output_token_hash": backrun_token_out_address,
                            "output_token_amount": _to_json_value(backrun_token_out_amount),
                            "output_token_price": backrun_output_token_price,
                            "output_token_price_in_usd": backrun_output_token_price_in_usd,
                            "output_usd": backrun_output_usd,
                        },
                    }
                ],
            }

            if out_primary is not None and out_enriched is not None:
                line = json.dumps(sandwich_item)
                out_primary.write(line)
                out_primary.write("\n")
                out_enriched.write(line)
                out_enriched.write("\n")
                out_primary.flush()
                out_enriched.flush()
                if out_pairs is not None and str(sandwich_id) not in pair_completed_ids:
                    _append_victim_attacker_pair(
                        out_pairs,
                        str(sandwich_id),
                        victim_tx,
                        backrun_tx,
                        sender_cache,
                    )
                    out_pairs.flush()
                rows_written += 1
            else:
                sandwiches.append(sandwich_item)
    finally:
        if out_primary is not None:
            out_primary.close()
        if out_enriched is not None:
            out_enriched.close()
        if out_pairs is not None:
            out_pairs.close()

    _log("Saving price caches")
    _save_price_cache(token_prices_persisted_cache)
    _save_dex_price_cache(token_dex_prices_persisted_cache)
    _save_sender_cache(PAIR_SENDER_CACHE_PATH, sender_cache)
    elapsed = time.perf_counter() - started_at
    _log(
        f"Report generation completed in {elapsed:.2f}s "
        f"(written={rows_written}, skipped={rows_skipped})"
    )
    if output_paths is not None:
        return {
            "sandwiches": [],
            "written_rows": rows_written,
            "skipped_rows": rows_skipped,
        }
    return {
        "sandwiches": sandwiches,
        "written_rows": len(sandwiches),
        "skipped_rows": rows_skipped,
    }


def main() -> None:
    started_at = time.perf_counter()
    parser = argparse.ArgumentParser(description="Generate sandwich report")
    parser.add_argument(
        "--limit",
        default="all",
        help="Number of victim rows to process (default: all)",
    )
    args = parser.parse_args()

    limit_arg = str(args.limit).strip().lower()
    if limit_arg in {"all", "none", ""}:
        limit_rows = None
    else:
        limit_rows = int(limit_arg)
        if limit_rows <= 0:
            raise ValueError("--limit must be a positive integer or 'all'")

    _log("Running report job")
    report = query_sandwich_report(
        limit_rows=limit_rows,
        output_paths=(OUTPUT_NDJSON_PATH, OUTPUT_WITH_PRICES_NDJSON_PATH),
    )
    _log(f"Finished writing output files ({report.get('written_rows', 0)} rows)")

    print(f"Saved NDJSON to {OUTPUT_NDJSON_PATH}")
    print(f"Saved enriched NDJSON to {OUTPUT_WITH_PRICES_NDJSON_PATH}")
    print(f"Saved victim-attacker pairs to {PAIR_OUTPUT_NDJSON_PATH}")
    print(f"Saved CoinGecko coin list to {COIN_LIST_NDJSON_PATH}")
    print(f"Saved CoinGecko cache to {PRICE_CACHE_PATH}")
    print(f"Saved CoinGecko DEX cache to {DEX_PRICE_CACHE_PATH}")
    print(f"Saved victim-attacker sender cache to {PAIR_SENDER_CACHE_PATH}")
    _log(f"Job finished in {time.perf_counter() - started_at:.2f}s")
    # print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()