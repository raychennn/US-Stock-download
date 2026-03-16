# USS — US Stocks OHLCV Data Warehouse

Local Parquet-based data warehouse for US stock daily OHLCV data from Yahoo Finance.

## Features

- **12,000+ symbols** from NASDAQ FTP (stocks, ETFs, ADRs, etc.)
- **Per-symbol parquet files** as source of truth
- **Consolidated cross-sectional snapshot** for screening
- **Query-time filters**: price, ADV5, security type, exchange
- **Incremental daily updates** + monthly full refresh
- **Data quality checks** (10 rules) with reporting
- **Crash-resumable** downloads with per-symbol state tracking
- **Atomic writes** — no corrupt files on interruption
- **Benchmarks**: QQQ and S&P 500 (^GSPC)

## Quick Start

```bash
pip install -e ".[dev]"

python -m uss init                          # Initialize directories
python -m uss universe                      # Download NASDAQ listings
python -m uss bootstrap --start 2000-01-01  # Full historical download
python -m uss benchmarks                    # Download QQQ + ^GSPC
python -m uss consolidate                   # Build cross-sectional snapshot
python -m uss validate                      # Run quality checks
python -m uss status                        # Show warehouse status
```

## Daily Operations

```bash
python -m uss update    # Incremental update + rebuild consolidated
python -m uss refresh   # Monthly full refresh (split/dividend corrections)
python -m uss retry     # Retry failed/truncated symbols
```

## Configuration

All parameters in `uss/config.py`:

| Parameter | Default | Description |
|-----------|---------|-------------|
| `history_start` | `2000-01-01` | Download start date |
| `max_workers` | `8` | Parallel download threads |
| `batch_size` | `50` | Symbols per download batch |
| `min_price` | `15.0` | Price filter threshold (USD) |
| `min_adv5_dollar` | `10,000,000` | 5-day avg dollar volume filter |
| `exclude_security_types` | ETF, ADR, Warrant, ... | Security type exclusions |

## Query-Time Filtering

```python
from uss.filters import apply_all_filters
from uss.consolidator import load_consolidated
from uss.universe import load as load_universe

ohlcv = load_consolidated().collect()
universe = load_universe()
filtered = apply_all_filters(ohlcv, universe)
```

## Architecture

```
data/
├── ohlcv/          # Per-symbol parquet (source of truth)
├── consolidated/   # Cross-sectional snapshot
├── benchmarks/     # QQQ, GSPC
├── universe/       # NASDAQ listings + security types
├── state/          # Download state (crash-resumable)
├── quality/        # Validation reports
└── tmp/            # Atomic write staging
```

## Tech Stack

- Python 3.12+
- Polars (DataFrame engine)
- Parquet (storage format, zstd compression)
- yfinance (data source)

## Tests

```bash
pytest tests/ -v
```

## License

MIT
