# Credit Card Data Warehouse with Integrated Fraud Detection

A Kimball-style data warehouse for a card-issuing bank, built on PostgreSQL 16. It loads five simulated source
systems incrementally, keeps full history of customers and cards, builds a three-layer analytics mart, scores every
transaction for fraud with point-in-time features, and serves a 7-page Streamlit dashboard.

> The code, logs, dashboard and SQL comments are in Vietnamese. Data is simulated (US market, USD); model results are
> only meaningful on this dataset.

## Highlights

- **Five source systems** generated from the public Sparkov dataset: card authorisations (S1, daily CSV files),
  core banking (S2), card applications (S3, Excel), billing statements and payments (S4), fraud disputes (S5).
  Errors are injected on purpose so the data-quality rules have something to catch.
- **Galaxy schema** with 6 fact tables sharing 8 conformed dimensions:
  - Facts: `fact_card_transaction` (1.85 M rows, partitioned by month), `fact_statement_monthly` (periodic snapshot),
    `fact_payment`, `fact_fraud_case` and `fact_card_application` (accumulating snapshots), `fact_fraud_score`.
  - Dimensions: date, time, customer (SCD2), customer profile (mini-dimension), card (SCD2 + SCD3 prior limit),
    merchant, category, model (SCD2 by version).
- **Batch ETL** in one database transaction per batch: stage → 11 data-quality rules (DQ01–DQ11) → 9 integration
  rules (R1–R9) → dimensions → facts → scoring → mart L1 → reconciliation → watermark. Re-running a batch with
  `--force` is idempotent; every run is logged in `audit.etl_batch_log` with per-step timings.
- **Inferred members** for facts that arrive before their dimension rows, and **late-arriving labels**: fraud labels
  come only from disputes filed 1–60 days after the transaction.
- **Three-layer mart**: daily aggregates (L1), monthly portfolio, credit risk, vintage, roll-rate and fraud marts (L2),
  quarterly KPIs (L3).
- **Fraud scoring inside the warehouse**:
  - 22 point-in-time features are computed in SQL (`ml.compute_features`).
  - Models: a HistGradientBoosting classifier (`fraud_gbm`, versions v1 and v2) and a rule baseline (`r1`).
  - Scores are written back to `fact_fraud_score`.
  - Performance is tracked monthly once labels have matured (`mart_model_performance_monthly`).
  - After v2 replaces v1 in July 2020, v1 keeps scoring in shadow mode until the end of 2020, so both versions are
    compared on the same transactions.
- **Security**: card numbers never reach `dw`, `mart`, `ml` or `audit`, only a salted SHA-256 `card_token` and a
  masked PAN. Three database roles (`ccdw_admin`, `etl_writer`, read-only `analyst`) with column-level grants.
- **11 acceptance checks (T01–T11)**: row and amount reconciliation, idempotency, SCD2 correctness, referential
  integrity, point-in-time features, data quality, billing cross-checks, security scan, application lifecycle and
  label maturity. Each check is implemented independently of the ETL code.

### Results on the simulated data

Fraud detection, measured on the same 525,489 transactions (Jul–Dec 2020), labels as of 2021-03-31:

| Model | Alerts | Precision | Recall | Missed frauds |
|---|---|---|---|---|
| `fraud_gbm` v2 (champion) | 2,790 | 0.708 | 0.983 | 35 |
| `fraud_gbm` v1 (shadow) | 2,831 | 0.693 | 0.976 | 48 |
| `rule_baseline` r1 | 3,993 | 0.242 | 0.481 | 1,043 |

Performance experiments (`python -m ccdw bench`):

| Technique | Speed-up |
|---|---|
| B-tree index on the 24-hour velocity query | 81× |
| BRIN index on the same query | 27× |
| Pre-aggregated mart instead of the detail fact | 20× |
| Monthly partition pruning | about 47× fewer buffers read |

## Tech stack

| Area | Tools |
|---|---|
| Database | PostgreSQL 16 in Docker (window functions, partitioning, BRIN, materialized views, `ON CONFLICT`) |
| ETL | Python 3.12, pandas, SQLAlchemy 2, psycopg 3 (`COPY`) |
| Machine learning | scikit-learn (HistGradientBoostingClassifier), joblib |
| Dashboard | Streamlit, Plotly |
| Quality | pytest, pytest-cov, ruff |

## Project structure

| Path | Contents |
|---|---|
| `sql/` | DDL in run order: roles, schemas, simulated OLTP `src_core`, `stg`, `audit`, `dw` (dimensions, monthly-partitioned facts, seed), `mart`, `ml.compute_features`, grants. `sql/queries/` holds sample analytical queries. |
| `src/ccdw/generate/` | Source generators S1–S5 with controlled error injection and a `manifest.json` of what was injected |
| `src/ccdw/etl/` | Batch pipeline: stage, validate, conform, dimensions, facts, aggregates |
| `src/ccdw/ml/` | Point-in-time features, rule baseline, training, tuning, scoring, monthly evaluation |
| `src/ccdw/checks.py` | Acceptance checks T01–T11 |
| `src/ccdw/perf/` | Partitioning, indexing and pre-aggregation experiments |
| `dashboard/` | Streamlit app (`Home.py` and `views/`), connects as the read-only `analyst` role |
| `tests/` | Unit tests and pytest wrappers for T01–T11 |

Generated outputs go to `data/generated/`, `models/` and `docs/results/` (test report, data dictionary, benchmark
results, model metrics). They are produced by running the pipeline and are not included in this repository.

## Setup

The steps below are for Windows 10/11 with PowerShell; on Linux/macOS replace `.venv\Scripts\python` with
`.venv/bin/python`. The first full load takes about 45–60 minutes, mostly waiting for the warehouse to load.

### 0. Requirements

| Requirement | Notes |
|---|---|
| Docker Desktop | Start it and wait for "Engine running" before step 4. |
| Python 3.12 | On Windows, tick **Add python.exe to PATH** during installation. |
| Disk | At least 6 GB free. |
| RAM | At least 8 GB. |
| Source data | The Kaggle dataset [Credit Card Transactions Fraud Detection](https://www.kaggle.com/datasets/kartik2112/fraud-detection) (Sparkov simulation). |

```powershell
python --version      # must be 3.12.x
docker --version
```

### 1. Clone the repository

```powershell
git clone https://github.com/<your-account>/credit-card-fraud-dw.git
cd credit-card-fraud-dw
```

Use a short path without spaces or non-ASCII characters. All commands below run from the repository root.

### 2. Add the source data

Download the dataset and unzip it into `data\raw\` so that the folder contains exactly:

```
data\raw\fraudTrain.csv   (~335 MB)
data\raw\fraudTest.csv    (~143 MB)
```

`data/` is ignored by git. To keep the files elsewhere, change `RAW_DIR` in `.env` (relative to the repository root,
or an absolute path).

### 3. Create the `.env` file

```powershell
copy .env.example .env
python -c "import secrets; print(secrets.token_hex(32))"
```

Open `.env` and set:

- `TOKEN_SALT`: paste the 64-character string printed above. **Do not keep the sample value.** The salt hashes card
  numbers; anyone who knows it can recover card numbers by brute force. The program prints a warning if the salt is
  still the sample value or shorter than 32 characters. Changing the salt after loading requires a full reload.
- `PG_ADMIN_PASSWORD`, `ETL_PASSWORD`, `ANALYST_PASSWORD`: any passwords (letters and digits are safest).
- Leave the other lines as they are.

Never commit or share `.env`.

### 4. Start PostgreSQL

```powershell
docker compose up -d
docker ps
```

The first run downloads the `postgres:16` image (about 150 MB). `docker ps` should show container `ccdw-imp-db` as
`Up` with port `0.0.0.0:5434->5432`.

### 5. Install the Python packages

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install --upgrade pip
.venv\Scripts\python -m pip install -r requirements-lock.txt
.venv\Scripts\python -m pip install -e .
```

`requirements-lock.txt` pins the exact versions that were tested; `requirements.txt` lists minimum versions. Calling
`.venv\Scripts\python` directly means the virtual environment does not need to be activated.

Set UTF-8 output so the Vietnamese logs print correctly (once per new PowerShell window):

```powershell
$env:PYTHONIOENCODING = "utf-8"
```

### 6. Load the whole warehouse

```powershell
.venv\Scripts\python -m ccdw run-all
```

This runs the full chain:
1. Create the database.
2. Generate the five sources.
3. Load 2019 in monthly batches.
4. Train model v1.
5. Load 2020 in daily batches with scoring, retraining v2 at mid-year.
6. Load the disputes that arrive late in 2021.
7. Refresh the marts, export the data dictionary and sample queries.
8. Run checks T01–T11.

It takes about 35–40 minutes. It succeeded when the last line reads:

```
[run-all] xong sau ... phút; kiểm thử ĐẠT
```

The detailed check report is written to `docs\results\checks.md`.

### 7. Open the dashboard

```powershell
.venv\Scripts\python -m streamlit run dashboard\Home.py
```

The browser opens `http://localhost:8501`. The seven pages cover:

| Group | Pages |
|---|---|
| Portfolio | Overview, spending and behaviour, card applications |
| Risk | Credit risk, fraud and alerts, model performance |
| Operations | ETL operations and data quality |

Stop the dashboard with `Ctrl+C`.

Next time, you only need to start Docker Desktop, run `docker compose up -d`, then step 7. The warehouse does not
need to be reloaded. To query it from a SQL client (for example DBeaver), connect to `localhost:5434`, database
`ccdw`, using the credentials from `.env`.

## Running steps individually

```bash
python -m ccdw init-db --drop
python -m ccdw generate
python -m ccdw load-history
python -m ccdw tune             # optional: choose hyper-parameters, features and alert budget on 2019 data only
python -m ccdw train --version v1
python -m ccdw run-daily --from 2020-01-01 --to 2020-06-30
python -m ccdw train --version v2
python -m ccdw run-daily --from 2020-07-01 --to 2020-12-31
python -m ccdw run-s5-tail
python -m ccdw refresh-marts
python -m ccdw test             # checks T01–T11 on the loaded warehouse
python -m ccdw bench            # performance experiments E1–E3 (add --x3 for E4)
python -m ccdw dictionary       # docs/results/data_dictionary.md
python -m ccdw queries          # docs/results/sample_queries.md, rules_before_after.md
```

To re-run a batch, add `--force`: the old batch is marked `SUPERSEDED` and no rows are duplicated.

Code checks (configuration in `pyproject.toml`):

```bash
python -m ruff check .
python -m pytest --cov          # T03 writes to the warehouse, so it only runs with: pytest -m slow
```

## Troubleshooting

| Symptom | Fix |
|---|---|
| `Thiếu biến môi trường TOKEN_SALT` (missing TOKEN_SALT) | `.env` is missing from the repository root or the line is empty. Redo step 3. |
| `docker: error during connect` / `cannot find the file specified` | Docker Desktop is not running. Start it and wait for "Engine running". |
| `port is already allocated` (port 5434) | Another service uses port 5434. Change `PGPORT` in `.env` (e.g. 5435) and run `docker compose up -d` again. |
| `password authentication failed` | Passwords in `.env` were changed after the container was first created. Recreate it with `docker compose down -v` then `docker compose up -d` (this deletes the warehouse; redo step 6). |
| `connection refused` or timeout | The container is not up yet. Check `docker ps`, wait a few seconds, try again. |
| `fraudTrain.csv` not found | The CSV files must sit directly in `data\raw\` (or wherever `RAW_DIR` points), not in a sub-folder. |
| Garbled Vietnamese text or `UnicodeEncodeError` | Set `$env:PYTHONIOENCODING = "utf-8"` in the current PowerShell window. |
| `run-all` stops halfway | Fix the cause and run `run-all` again from the start; it drops and recreates the database. |
| `running scripts is disabled` in PowerShell | Do not use `Activate.ps1`; call `.venv\Scripts\python` directly as shown. |
