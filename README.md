
---

````md
# Flashbot Erigon Statistics Generator

## Overview
This project analyzes Ethereum blockchain data using an Erigon node and Flashbots MEV-Inspect results. It processes transaction-level data to generate statistics and visualizations related to MEV behavior (e.g., sandwich attacks, frontrunning, etc.).

---

## Installation

### 1. Install Python
Make sure you have Python 3.8+ installed.

### 2. Install dependencies
From the project root directory:

```bash
pip install -r requirements.txt
````

---

## Configuration

### CoinGecko API Key

You need a CoinGecko Pro API key.

Set it in your environment (recommended):

```bash
export COINGECKO_API_KEY="YOUR_API_KEY"
```

Or define it in your code:

```python
COINGECKO_API_KEY = "YOUR_API_KEY"
```

⚠️ Do NOT commit your API key to GitHub.

---

## Requirements / Assumptions

This project assumes the following setup:

1. **Ethereum Node**
   You are running an archive execution node (e.g., Erigon)

   * RPC endpoint: `http://localhost:8545`

2. **MEV Data Source**
   You are running Flashbots MEV Inspect:
   [https://github.com/flashbots/mev-inspect-py](https://github.com/flashbots/mev-inspect-py)

3. **Database**
   MEV-Inspect results are stored in PostgreSQL

   * Endpoint: `localhost:34141`

---

## Usage

Run the main analysis scripts:

```bash
python erigon_query.py
python erigon_plot.py
```

---

## Project Structure

* `erigon_query.py` — extracts and processes blockchain data
* `erigon_plot.py` — generates plots and statistics
* `schema.py` — database schema definitions
* `plots/` — generated visualizations
* `*.ndjson` / `*.json` — intermediate datasets and caches

---

## Notes

* You may need to adjust RPC endpoints, database ports, and file paths depending on your environment.
* Large dataset files are included for convenience but may be excluded via `.gitignore` if needed.
* Ensure your node is fully synced for accurate results.

---

## Disclaimer

This project is for research and analysis purposes only. Use at your own risk.

