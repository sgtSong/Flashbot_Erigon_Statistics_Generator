from __future__ import annotations

import argparse
import json
import math
import os
import statistics
import time
from pathlib import Path
from urllib import error, request

import matplotlib
import numpy

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.lines import Line2D


DATA_PATH = Path("/home/song20/DCAT_ethereum_node/sandwiches_with_prices.ndjson")
PLOTS_DIR = Path("/home/song20/DCAT_ethereum_node/plots")
PLOTS_PDF_DIR = PLOTS_DIR / "pdf"
VICTIM_INPUT_USD_OUTPUT_PATH = Path("/home/song20/DCAT_ethereum_node/plots/victim_input_usd_cdf.png")
INPUT_USD_OUTPUT_PATH = Path("/home/song20/DCAT_ethereum_node/plots/frontrun_input_usd_cdf.png")
SANDWICH_REVENUE_OUTPUT_PATH = Path("/home/song20/DCAT_ethereum_node/plots/sandwich_revenue_cdf.png")
VICTIM_LOSS_OUTPUT_PATH = Path("/home/song20/DCAT_ethereum_node/plots/victim_loss_distribution.png")
VICTIM_LOSS_CDF_OUTPUT_PATH = Path("/home/song20/DCAT_ethereum_node/plots/victim_loss_cdf.png")
VICTIM_ATTACKER_OUTPUT_PATH = Path("/home/song20/DCAT_ethereum_node/victim_attacker_pairs.ndjson")
PAIR_COUNT_HIST_OUTPUT_PATH = Path("/home/song20/DCAT_ethereum_node/plots/victim_attacker_pair_count_histogram.png")
TX_SENDER_CACHE_PATH = Path("/home/song20/DCAT_ethereum_node/tx_sender_cache.json")
RPC_URL = "http://localhost:8545"
RPC_RATE_LIMIT_PER_SEC = 50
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


def load_frontrun_input_usd(path: Path) -> list[float]:
    values: list[float] = []

    with path.open() as handle:
        for line in handle:
            if not line.strip():
                continue

            row = json.loads(line)
            for swap in row.get("swaps", []):
                frontrun = swap.get("frontrun", {})
                value = frontrun.get("input_usd")
                if value is None:
                    continue

                try:
                    values.append(float(value))
                except (TypeError, ValueError):
                    continue

    return values


def load_victim_input_usd(path: Path) -> list[float]:
    values: list[float] = []

    with path.open() as handle:
        for line in handle:
            if not line.strip():
                continue

            row = json.loads(line)
            for swap in row.get("swaps", []):
                victim = swap.get("victim", {})
                value = victim.get("input_usd")
                if value is None:
                    continue

                try:
                    values.append(float(value))
                except (TypeError, ValueError):
                    continue

    return values


def load_victim_loss(path: Path) -> list[float]:
    values: list[float] = []

    with path.open() as handle:
        for line in handle:
            if not line.strip():
                continue

            row = json.loads(line)
            value = row.get("victim_loss")
            if value is None:
                continue

            try:
                values.append(float(value))
            except (TypeError, ValueError):
                continue

    return values


def load_sandwich_revenue(path: Path) -> list[float]:
    values: list[float] = []

    with path.open() as handle:
        for line in handle:
            if not line.strip():
                continue

            row = json.loads(line)
            value = row.get("sandwich_revenue")
            if value is None:
                continue

            try:
                values.append(float(value))
            except (TypeError, ValueError):
                continue

    return values


def rpc_eth_get_transaction_receipt_sender(tx_hash: str, rpc_url: str) -> str | None:
    payload = {
        "jsonrpc": "2.0",
        "method": "eth_getTransactionReceipt",
        "params": [tx_hash],
        "id": 1,
    }
    data = json.dumps(payload).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    req = request.Request(rpc_url, data=data, headers=headers, method="POST")

    try:
        with request.urlopen(req, timeout=10) as response:
            body = response.read().decode("utf-8")
    except (error.URLError, TimeoutError):
        return None

    try:
        parsed = json.loads(body)
    except json.JSONDecodeError:
        return None

    result = parsed.get("result")
    if not result:
        return None

    sender = result.get("from")
    if isinstance(sender, str):
        return sender
    return None


class RpcRateLimiter:
    def __init__(self, requests_per_second: int) -> None:
        self.min_interval = 1.0 / requests_per_second
        self.last_call_time = 0.0

    def wait_turn(self) -> None:
        now = time.monotonic()
        elapsed = now - self.last_call_time
        if elapsed < self.min_interval:
            time.sleep(self.min_interval - elapsed)
        self.last_call_time = time.monotonic()


def load_sender_cache(path: Path) -> dict[str, str | None]:
    if not path.exists():
        return {}

    try:
        with path.open() as handle:
            cached = json.load(handle)
    except (OSError, json.JSONDecodeError):
        return {}

    if not isinstance(cached, dict):
        return {}

    normalized: dict[str, str | None] = {}
    for tx_hash, sender in cached.items():
        if isinstance(tx_hash, str) and (isinstance(sender, str) or sender is None):
            normalized[tx_hash] = sender
    return normalized


def save_sender_cache(path: Path, cache: dict[str, str | None]) -> None:
    with path.open("w") as handle:
        json.dump(cache, handle)


def save_figure_in_formats(fig: plt.Figure, png_output_path: Path) -> tuple[Path, Path]:
    png_output_path.parent.mkdir(parents=True, exist_ok=True)
    PLOTS_PDF_DIR.mkdir(parents=True, exist_ok=True)

    pdf_output_path = PLOTS_PDF_DIR / f"{png_output_path.stem}.pdf"
    fig.savefig(png_output_path, dpi=200)
    fig.savefig(pdf_output_path)
    return png_output_path, pdf_output_path


def load_processed_sandwich_ids(pairs_path: Path) -> set[str]:
    """Load sandwich IDs that have already been processed."""
    if not pairs_path.exists():
        return set()

    processed = set()
    try:
        with pairs_path.open() as handle:
            for line in handle:
                if not line.strip():
                    continue
                pair = json.loads(line)
                sandwich_id = pair.get("sandwich_id")
                if sandwich_id:
                    processed.add(str(sandwich_id))
    except (OSError, json.JSONDecodeError):
        pass
    return processed


def build_victim_attacker_pairs(
    path: Path,
    rpc_url: str,
    output_path: Path,
    cache_path: Path,
    requests_per_second: int,
    limit: int | None = None,
) -> None:
    sender_cache = load_sender_cache(cache_path)
    limiter = RpcRateLimiter(requests_per_second)
    processed_ids = load_processed_sandwich_ids(output_path)
    row_count = 0
    pair_count = 0
    appended_count = 0

    def resolve_sender(tx_hash: str) -> str | None:
        if tx_hash in sender_cache:
            return sender_cache[tx_hash]

        limiter.wait_turn()
        sender_cache[tx_hash] = rpc_eth_get_transaction_receipt_sender(tx_hash, rpc_url)
        return sender_cache[tx_hash]

    mode = "a" if output_path.exists() else "w"
    with output_path.open(mode) as output_handle:
        with path.open() as input_handle:
            for index, line in enumerate(input_handle):
                if limit is not None and index >= limit:
                    break
                if not line.strip():
                    continue

                row = json.loads(line)
                sandwich_id = row.get("sandwich_id")
                victim_tx_hash = row.get("victim_transaction_hash")
                backrun_tx_hash = row.get("backrun_transaction_hash") or row.get("backrun_attack_transaction")

                if not isinstance(victim_tx_hash, str) or not isinstance(backrun_tx_hash, str):
                    continue

                if sandwich_id in processed_ids:
                    continue

                victim_sender = resolve_sender(victim_tx_hash)
                attacker_sender = resolve_sender(backrun_tx_hash)

                pair = {
                    "sandwich_id": sandwich_id,
                    "victim_transaction_hash": victim_tx_hash,
                    "backrun_transaction_hash": backrun_tx_hash,
                    "victim": victim_sender,
                    "attacker": attacker_sender,
                }
                output_handle.write(json.dumps(pair) + "\n")
                row_count += 1
                appended_count += 1
                if victim_sender is not None and attacker_sender is not None:
                    pair_count += 1

    save_sender_cache(cache_path, sender_cache)

    print(f"Victim-attacker pairs: {output_path}")
    print(f"  Processed rows: {row_count:,} | Appended: {appended_count:,} | Non-null pairs: {pair_count:,}")
    print(f"  Previously processed: {len(processed_ids):,}")


def plot_cdf(
    values: list[float],
    output_path: Path,
    metric_label: str,
    use_log_x: bool = True,
    x_limits: tuple[float, float] | None = None,
    legend_loc: str = "upper left",
) -> tuple[Path, Path]:
    if not values:
        raise ValueError(f"No {metric_label} values found in {DATA_PATH}")

    if use_log_x:
        values = sorted(value for value in values if value > 0)
    else:
        values = sorted(value for value in values if value >= 0)

    if not values:
        qualifier = "positive" if use_log_x else "non-negative"
        raise ValueError(f"No {qualifier} {metric_label} values found in {DATA_PATH}")

    median_value = statistics.median(values)
    mean_value = statistics.mean(values)
    std_dev_value = statistics.pstdev(values)
    population_ratio = [index / len(values) for index in range(1, len(values) + 1)]

    fig, ax = plt.subplots(figsize=(10, 6))
    ax.plot(values, population_ratio, linewidth=2)
    ax.set_xlabel(metric_label)
    ax.set_ylabel("population ratio")
    if use_log_x:
        max_value = max(values)
        zoom_level = max(1, math.ceil(abs(math.log10(max_value))))
        ax.set_xscale("log")
        ax.set_xlim(10 ** -zoom_level, 10 ** zoom_level)
        exponents = list(range(-zoom_level, zoom_level + 1))
        ax.set_xticks([10 ** exponent for exponent in exponents])
        ax.set_xticklabels([f"$10^{{{exponent}}}$" if exponent % 2 == 0 else "" for exponent in exponents])
    elif x_limits is not None:
        ax.set_xlim(*x_limits)

    ax.set_ylim(-0.03, 1.03)
    ax.set_title(f"CDF of {metric_label} (n={len(values):,})")
    ax.grid(True, alpha=0.3)
    legend_handles = [
        Line2D([], [], color="none", label=f"Median: {median_value:.2f}"),
        Line2D([], [], color="none", label=f"Mean: {mean_value:.2f}"),
        Line2D([], [], color="none", label=f"Std dev: {std_dev_value:.2f}"),
    ]
    ax.legend(
        handles=legend_handles,
        loc=legend_loc,
        frameon=True,
        framealpha=0.9,
        fontsize=10,
        handlelength=0,
        handletextpad=0.35,
        borderpad=0.4,
        labelspacing=0.45,
        borderaxespad=0.45,
    )
    fig.tight_layout()
    return save_figure_in_formats(fig, output_path)


def plot_distribution(
    values: list[float],
    output_path: Path,
    metric_label: str,
    x_limits: tuple[float, float] | None = None,
    bins: int = 80,
) -> tuple[Path, Path]:
    if not values:
        raise ValueError(f"No {metric_label} values found in {DATA_PATH}")

    values = [value for value in values if value >= 0]
    if not values:
        raise ValueError(f"No non-negative {metric_label} values found in {DATA_PATH}")

    median_value = statistics.median(values)
    mean_value = statistics.mean(values)
    std_dev_value = statistics.pstdev(values)

    fig, ax = plt.subplots(figsize=(10, 6))
    counts, bin_edges = numpy.histogram(values, bins=bins, range=x_limits)
    max_count = counts.max() if len(counts) else 0
    if max_count == 0:
        raise ValueError(f"Unable to compute relative population for {metric_label}")

    relative_population = counts / max_count
    bin_widths = numpy.diff(bin_edges)
    ax.bar(
        bin_edges[:-1],
        relative_population,
        width=bin_widths,
        align="edge",
        alpha=0.75,
        edgecolor="white",
        linewidth=0.4,
    )
    ax.set_xlabel(metric_label)
    ax.set_ylabel("relative population")
    if x_limits is not None:
        ax.set_xlim(*x_limits)
        ax.set_xticks(numpy.arange(x_limits[0], x_limits[1] + 1e-9, 0.1))
    ax.set_ylim(0, 1.03)
    ax.set_title(f"Distribution of {metric_label} (n={len(values):,})")
    ax.grid(True, alpha=0.3)

    legend_handles = [
        Line2D([], [], color="none", label=f"Median: {median_value:.4f}"),
        Line2D([], [], color="none", label=f"Mean: {mean_value:.4f}"),
        Line2D([], [], color="none", label=f"Std dev: {std_dev_value:.4f}"),
    ]
    ax.legend(
        handles=legend_handles,
        loc="upper right",
        frameon=True,
        framealpha=0.9,
        fontsize=10,
        handlelength=0,
        handletextpad=0.35,
        borderpad=0.4,
        labelspacing=0.45,
        borderaxespad=0.45,
    )
    fig.tight_layout()
    return save_figure_in_formats(fig, output_path)


def load_sandwich_count_per_pair(pairs_path: Path) -> list[int]:
    pair_counts: dict[tuple[str, str], int] = {}

    if not pairs_path.exists():
        return []

    with pairs_path.open() as handle:
        for line in handle:
            if not line.strip():
                continue
            row = json.loads(line)
            victim = row.get("victim")
            attacker = row.get("attacker")
            if not isinstance(victim, str) or not isinstance(attacker, str):
                continue

            key = (victim.lower(), attacker.lower())
            pair_counts[key] = pair_counts.get(key, 0) + 1

    return list(pair_counts.values())


def plot_pair_count_histogram(counts_per_pair: list[int], output_path: Path) -> tuple[Path, Path]:
    if not counts_per_pair:
        raise ValueError(f"No valid (victim, attacker) pairs found in {VICTIM_ATTACKER_OUTPUT_PATH}")

    highest_x_value = max(counts_per_pair)
    count_100_plus = sum(1 for count in counts_per_pair if count >= 100)
    x1_count = sum(1 for count in counts_per_pair if count == 1)

    middle_labels = [str(value) for value in range(2, 10)]
    middle_counts = [sum(1 for count in counts_per_pair if count == value) for value in range(2, 10)]

    right_labels = [f"{lower}~{lower + 10}" for lower in range(10, 100, 10)]
    right_counts = [sum(1 for count in counts_per_pair if lower <= count < lower + 10) for lower in range(10, 100, 10)]
    right_labels.append("100+")
    right_counts.append(sum(1 for count in counts_per_pair if count >= 100))

    left_y_max = max(1, int(x1_count * 1.08) + 1)
    middle_y_max = max(1, int(max(middle_counts) * 1.08) + 1) if middle_counts else 1
    right_y_max = max(1, int(max(right_counts) * 1.08) + 1) if right_counts else 1

    fig, (ax_left, ax_middle, ax_right) = plt.subplots(
        1,
        3,
        figsize=(15, 6),
        gridspec_kw={"width_ratios": [1, 4, 7]},
    )
    fig.subplots_adjust(wspace=0.12)

    ax_left.bar([1], [x1_count], width=0.6, color="#4C72B0", alpha=0.85, edgecolor="black", linewidth=0.8)
    ax_left.set_xlim(0.5, 1.5)
    ax_left.set_xticks([1])
    ax_left.set_xticklabels(["1"])
    ax_left.grid(True, alpha=0.3)

    ax_middle.bar(
        range(len(middle_counts)),
        middle_counts,
        width=0.85,
        color="#4C72B0",
        alpha=0.85,
        edgecolor="black",
        linewidth=0.8,
    )
    ax_middle.set_xticks(range(len(middle_labels)))
    ax_middle.set_xticklabels(middle_labels)
    ax_middle.grid(True, alpha=0.3)

    ax_right.bar(
        range(len(right_counts)),
        right_counts,
        width=0.85,
        color="#4C72B0",
        alpha=0.85,
        edgecolor="black",
        linewidth=0.8,
    )
    ax_right.set_xticks(range(len(right_labels)))
    ax_right.set_xticklabels(right_labels)
    ax_right.grid(True, alpha=0.3)

    ax_left.set_ylabel("number of pairs")
    ax_left.set_ylim(0, left_y_max)
    ax_middle.set_ylim(0, middle_y_max)
    ax_right.set_ylim(0, right_y_max)
    fig.suptitle(f"Histogram of Sandwich Counts per (victim, attacker) Pair (n={len(counts_per_pair):,} pairs)")
    fig.supxlabel("Counts of same (victim, attacker) sandwich pair")
    legend_handles = [
        Line2D([], [], color="none", label=f"Highest x value: {highest_x_value}"),
        Line2D([], [], color="none", label=f"Count in 100+: {count_100_plus}"),
    ]
    ax_right.legend(
        handles=legend_handles,
        loc="upper right",
        frameon=True,
        framealpha=0.9,
        fontsize=10,
        handlelength=0,
        handletextpad=0.35,
        borderpad=0.4,
        labelspacing=0.45,
        borderaxespad=0.45,
    )
    for axis in (ax_left, ax_middle, ax_right):
        for spine in axis.spines.values():
            spine.set_visible(True)
            spine.set_linewidth(1.0)
    fig.tight_layout()
    return save_figure_in_formats(fig, output_path)


def main() -> None:
    parser = argparse.ArgumentParser(description="Plot sandwich metrics and resolve victim/attacker addresses.")
    parser.add_argument("--rpc-url", default=RPC_URL)
    parser.add_argument("--limit", type=int, default=None)
    args = parser.parse_args()

    victim_input_usd_values = load_victim_input_usd(DATA_PATH)
    victim_input_png, victim_input_pdf = plot_cdf(victim_input_usd_values, VICTIM_INPUT_USD_OUTPUT_PATH, "victim input_usd")
    print(f"Saved CDF plot to {victim_input_png}")
    print(f"Saved CDF PDF to {victim_input_pdf}")

    frontrun_input_usd_values = load_frontrun_input_usd(DATA_PATH)
    frontrun_input_png, frontrun_input_pdf = plot_cdf(frontrun_input_usd_values, INPUT_USD_OUTPUT_PATH, "frontrun input_usd")
    print(f"Saved CDF plot to {frontrun_input_png}")
    print(f"Saved CDF PDF to {frontrun_input_pdf}")

    sandwich_revenue_values = load_sandwich_revenue(DATA_PATH)
    sandwich_revenue_png, sandwich_revenue_pdf = plot_cdf(sandwich_revenue_values, SANDWICH_REVENUE_OUTPUT_PATH, "sandwich_revenue")
    print(f"Saved CDF plot to {sandwich_revenue_png}")
    print(f"Saved CDF PDF to {sandwich_revenue_pdf}")

    victim_loss_values = load_victim_loss(DATA_PATH)
    victim_loss_png, victim_loss_pdf = plot_distribution(victim_loss_values, VICTIM_LOSS_OUTPUT_PATH, "victim_loss", x_limits=(0, 1), bins=100)
    print(f"Saved distribution plot to {victim_loss_png}")
    print(f"Saved distribution PDF to {victim_loss_pdf}")

    victim_loss_cdf_png, victim_loss_cdf_pdf = plot_cdf(victim_loss_values, VICTIM_LOSS_CDF_OUTPUT_PATH, "victim_loss", use_log_x=False, x_limits=(0, 1), legend_loc="lower right")
    print(f"Saved CDF plot to {victim_loss_cdf_png}")
    print(f"Saved CDF PDF to {victim_loss_cdf_pdf}")

    if VICTIM_ATTACKER_OUTPUT_PATH.exists():
        counts_per_pair = load_sandwich_count_per_pair(VICTIM_ATTACKER_OUTPUT_PATH)
        pair_hist_png, pair_hist_pdf = plot_pair_count_histogram(counts_per_pair, PAIR_COUNT_HIST_OUTPUT_PATH)
        print(f"Saved pair-count histogram to {pair_hist_png}")
        print(f"Saved pair-count histogram PDF to {pair_hist_pdf}")
    else:
        print(f"Skipping pair-count histogram because {VICTIM_ATTACKER_OUTPUT_PATH} does not exist yet")


if __name__ == "__main__":
    main()