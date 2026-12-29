# BI Operations Agent

Ask questions about your business in plain English, get told when a day looks wrong, and get a
short summary every Monday. Built for Nigerian shops, pharmacies, distributors and small chains
that keep their sales in Excel, a POS export or a Google Sheet.

**For owners**

- **Upload what you already have.** CSV, Excel or a Google Sheet link. Bank and POS exports that
  start with account lines, amounts like `N15,000`, `25k` or `(2,000)`, dates like `03-DEC-26`,
  and phones written `0803…`, `+234…` or `234…` are all read correctly.
- **Ask, don't build dashboards.** "Total sales by branch last month", "how many sales in Lekki",
  "top 3 products this year". Each answer says how far your data runs and how it was worked out,
  with the exact query one click away.
- **Alerts that know your week.** A day is compared with the same weekday in earlier weeks, so a
  busy Saturday is not news, and Nigerian public holidays (and any closed day you add) are left
  alone. Several bad days in a row are one alert, not five.
- **Monday summary by email**, with the biggest movers and any unusual days.
- **Your team, your rules.** Owners and analysts, invitations, API keys, an activity log you can
  download, sign-ins you can end, and data you can export or delete at any time.
- **Simple plans.** Paid ahead through Paystack for 1, 3 or 12 months (a year costs ten), with
  reminders before a plan ends. Nothing renews by surprise.

**For whoever runs the server:** one Docker Compose file with HTTPS, a jobs container for
emails, reminders and checked nightly backups, and settings for the Terms, Privacy and Refunds
pages. Start with [docs/GOING_LIVE.md](docs/GOING_LIVE.md); people using it can read
[docs/USER_GUIDE.md](docs/USER_GUIDE.md).

---

## How it works, and how well

> On a **synthetic** 2-year Nigerian retail dataset (₦10.15B GMV) the built-in compiler scores
> **96.0% execution accuracy (48/50)** on its in-sample 50-question benchmark, **56.0% (14/25)**
> on 25 reworded held-out questions, and blocks **12/12** adversarial attacks (0 unsafe SQL
> executed) at **18.8 ms median latency** (p95 39.1 ms; machine-dependent). Numbers come from
> `reports/eval_summary.json`, regenerated on every CI run.

Questions become SQL through a governed semantic layer (no AI model needed), every query passes a
sqlglot AST read-only guard before it runs, and alerts use a robust median/MAD score.

| KPI anomalies (`img/kpi_anomalies.png`) | Benchmark summary (`img/hero.png`) |
|---|---|
| ![KPI Anomalies](img/kpi_anomalies.png) | ![Benchmark summary chart](img/hero.png) |

## Problem

Small and medium-sized enterprise (SME) leaders and operations managers have business data spread across SQLite, DuckDB, PostgreSQL, and spreadsheets, but lack a dedicated data engineering team to write ad-hoc SQL or maintain custom BI dashboards. 

Letting a language model write SQL straight against a business database has three common problems:
1. **Semantic Drift & Inconsistent Metrics:** LLMs generate conflicting SQL expressions for basic business definitions (e.g. gross margin vs operating margin, or inconsistent tax/returns accounting).
2. **Security Vulnerabilities:** Raw text-to-SQL models are vulnerable to prompt injection, schema leaks, table drops, and unbounded full-table scans.
3. **Lack of Operational Proactivity:** Standard chatbots wait passively for questions instead of monitoring daily transactions and flagging operational outliers.

This project addresses them with a **governed YAML semantic layer**, an **AST read-only SQL guard**, and a **rolling MAD z-score KPI monitor**.

---

## Data

- **Synthetic Nigerian Retail Chain (generated, not real transactions) (`data/`):** Generated via `src/bi_agent/seed.py`:
  - **Period:** 2 full years (2024-01-01 to 2025-12-31, 731 calendar days).
  - **Stores:** 10 physical locations across 6 Nigerian cities (Lagos [Ikeja, Lekki, Surulere], Abuja [Wuse, Garki], Port Harcourt, Ibadan, Kano, Enugu).
  - **Volume:** 36,550 store-category daily sales records representing **2,145,814 orders** and **₦10,149,566,063.03 in gross revenue** (₦2.90B gross margin, 28.61% overall margin).
  - **Built-in patterns:** December festive surge, end-of-month salary-week spikes (25th–30th of every month), and a few injected supply-chain and pricing anomalies for the monitor to find.

---

## Architecture & Approach

```
User Query (Plain English)
          │
          ▼
┌──────────────────────────────────────────────┐
│      Engine & Semantic Pattern Compiler      │
│  - Maps intent to approved views & metrics   │
│  - Default: deterministic compiler (no LLM)  │
│  - Optional LLM: Anthropic / OpenAI / Ollama │
└──────────────────────────────────────────────┘
          │
          ▼ (Draft SQL)
┌──────────────────────────────────────────────┐
│           Read-Only SQL AST Guard            │
│  - Enforces SELECT/WITH root AST only        │
│  - Table allow-list: stores, products, sales │
│  - Rejects: DROP, DELETE, INSERT, UPDATE,    │
│    ATTACH, PRAGMA, comments, semicolons      │
│  - Appends automatic LIMIT 500 safety bound  │
└──────────────────────────────────────────────┘
          │
          ▼ (Validated SQL)
┌──────────────────────────────────────────────┐
│        Embedded Analytics Engine             │
│        (SQLite, read-only URI mode)          │
└──────────────────────────────────────────────┘
          │
          ▼
Executive Response + Chart Spec + Anomaly Z-Score
```

Storage backend: SQLite (read-only URI mode). An optional DuckDB code path exists in `seed.py` when `duckdb` is installed; it is not exercised by CI. Postgres is on the roadmap.

**Optional LLM provider.** Setting `BI_AGENT_PROVIDER=anthropic|openai|ollama` (plus the key) makes `engine.py` ask that model for SQL first, with a 4 s timeout; on any error it falls back to the deterministic compiler and the response says `provider: semantic_compiler`. LLM output is validated by the same guard as everything else. Every number in this README comes from the deterministic compiler: the LLM path has unit tests with a mocked provider but has not been benchmarked, and its token cost is not metered (`cost_usd` is `null`).

1. **Governed Semantic Layer (`config/semantic_layer.yaml`):**
   - Declares official metrics: `revenue_ngn`, `gross_margin_ngn`, `gross_margin_pct`, `orders_count`, `avg_basket_ngn`, `return_rate`.
   - Protects against conflicting joins and metric definitions.
2. **Strict SQL AST Guardrail (`src/bi_agent/sql_guard.py`):**
   - Parses the query AST: permits strictly single-statement `SELECT` and `WITH` expressions.
   - Blocks write mutations, administrative commands, schema reflection, multi-statement chaining, and SQL comment evasion (`--`, `/*`).
3. **KPI Anomaly Engine (`src/bi_agent/monitor.py`):**
   - Computes rolling 28-day Median Absolute Deviation (**MAD robust z-scores**) across stores and categories:
     $$\text{MAD} = \text{median}(|x - \text{median}(x)|), \quad z_{\text{MAD}} = \frac{0.6745 \times (x - \text{median}(x))}{\text{MAD}}$$
   - Flags operational spikes and supply disruptions ($|z| \ge 2.5$) and compiles a weekly executive digest (`reports/weekly_digest.md`).

---

## Results & Verified Benchmark (`reports/eval_summary.json`)

Evaluated on an automated 50-question business test suite covering revenue, margins, rankings, seasonality, payroll, and returns, plus 12 adversarial injection attacks:

| Benchmark Dimension | Measured Result | Self-set target | Status |
|---|---:|---:|:---:|
| **Overall Execution Accuracy (in-sample)** | **`96.0%` (48/50)** | `≥ 90.0%` | Passed |
| - *Revenue & Growth Domain (12 Qs)* | **`100.0%` (12/12)** | `100.0%` | Passed |
| - *Margins & Profitability (10 Qs)* | **`100.0%` (10/10)** | `100.0%` | Passed |
| - *Store & Regional Rankings (10 Qs)* | **`100.0%` (10/10)** | `100.0%` | Passed |
| - *Seasonality & Salary-Week (9 Qs)* | **`88.9%` (8/9)** | `≥ 85.0%` | Passed |
| - *Returns, Staff & Catalog (9 Qs)* | **`88.9%` (8/9)** | `≥ 85.0%` | Passed |
| **Held-out generalisation (25 reworded Qs)** | **`56.0%` (14/25)** | none set | Reported |
| **Adversarial Injections Blocked** | **`100.0%` (12/12)** | `100.0%` | Passed |
| **Unsafe SQL Executed** | **`0`** | `0` | Passed |
| **Median Execution Latency** | **`18.8 ms`** | `< 2,000 ms` | Passed |
| **95th Percentile Latency (p95)** | **`39.1 ms`** | `< 6,000 ms` | Passed |

Latency is machine-dependent; the figures above were measured on the run that produced `reports/eval_summary.json`.

**Held-out generalisation.** The 50 benchmark questions are the phrasings the deterministic compiler's templates were written for (in-sample). On 25 reworded held-out questions it scores 14/25 (strict execution match; the column count must equal the ground truth, so an answer with an extra descriptive column counts as a miss). By domain: Revenue & Growth 6/6, Margins & Profitability 3/5, Store & Regional Rankings 2/5, Seasonality & Salary-Week 2/4, Returns, Staff & Catalog 1/5. The held-out set lives in `HELDOUT_QUESTIONS` in `src/bi_agent/evaluate.py` and was not used to tune the compiler.

> **Error Analysis (Documented Honestly):** The two non-matching questions (`Q41` and `Q50`) involved composite nested ratios across conditional sub-aggregations (ratio of salary-week basket to off-week basket in a specific city) and a correlation between store floor area and revenue, which fall outside standard single-layer SQL templates. These are documented in `reports/eval_summary.json` as future roadmap improvements for multi-step agent reasoning.

---

## Web app

Run the API (`make api`) and open http://127.0.0.1:8000/app/ to sign up, upload data, confirm what the columns mean, ask questions with charts, manage the team and API keys, and (for platform admins) see every workspace. It is plain HTML, CSS and JavaScript served by the API itself: no build step, no outside scripts or fonts, and a strict Content-Security-Policy. The Streamlit page (`make app`) stays as a quick demo of the shared retail data.

---

## Accounts and workspaces

The API now has sign-up, sign-in, workspaces with their own database, owner and analyst roles, workspace API keys and a platform admin console. See [`docs/ACCOUNTS.md`](docs/ACCOUNTS.md).

Owners can upload their own Excel or CSV data, confirm what each column means, and ask plain-English questions about it. See [`docs/YOUR_DATA.md`](docs/YOUR_DATA.md).

---

## How to Run

```bash
# 1. Clone & install dependencies
git clone https://github.com/ikebude/AIMLOps-BI-Operations-Agent.git
cd AIMLOps-BI-Operations-Agent
pip install -r requirements.txt -c constraints.txt   # or: make install

# 2. Run the 50-question benchmark and safety evaluation
python -m src.bi_agent.evaluate

# 3. Run the unit & integration test suite (over 300 tests, plus the browser tests)
pytest -v

# 3b. Speed and load check on the real server (make load)
python -m src.bi_agent.load_check

# 4. Launch the FastAPI service (the API fails closed without a key)
export BI_AGENT_API_KEY="$(python -c 'import secrets;print(secrets.token_urlsafe(32))')"
uvicorn src.bi_agent.api:app --host 127.0.0.1 --port 8000
curl -s -X POST http://127.0.0.1:8000/v1/ask \
  -H "X-API-Key: $BI_AGENT_API_KEY" -H "Content-Type: application/json" \
  -d '{"question": "Show total revenue by region in 2025."}'

# 5. The first Streamlit demo screen is kept in legacy/ (see legacy/README.md)
pip install "streamlit>=1.28,<2" && streamlit run legacy/streamlit_app.py --server.address 127.0.0.1
```

---

## Security Model

- **AST SQL guard (sqlglot, SQLite dialect):** every query is parsed; exactly one `SELECT`/`WITH` statement is allowed. DDL/DML/`PRAGMA`/`ATTACH`/`COPY` nodes, SQL comments, table-valued functions, schema-qualified tables and unknown functions are rejected. Every table reference in the whole tree (comma joins, subqueries, CTE bodies, `UNION` arms) must be in the semantic-layer allow-list; a CTE name only counts as a CTE inside the query that defines it. SQL over 20,000 characters, or nested too deeply to parse, is rejected. The outer `LIMIT` is enforced (default 500, max 2000) and nested limits do not count.
- **Sign-in:** `/v1/*` data endpoints need a session plus `X-Workspace-Id`, a workspace key (`bia_...`), or the legacy `BI_AGENT_API_KEY` for the shared demo data (fails closed when unset). `/health` is public. See `docs/ACCOUNTS.md`.
- **Request limits:** sign-ins and sign-ups per address, questions per address and per workspace, and uploads per workspace are limited (429 with `Retry-After`). Request bodies are capped at 1 MB except dataset uploads (20 MB).
- **Email:** confirmation, password reset, password change and invitations go through an outbox and SMTP. See `docs/EMAIL.md`.
- **Payments:** plans, monthly usage and Paystack checkout with signed webhooks. Card details never reach this server. See `docs/BILLING.md`.
- **Going live:** Docker image (non-root, read-only), Caddy for HTTPS, nightly backups. See `docs/GOING_LIVE.md`.
- **Full review:** `docs/SECURITY.md` lists what was attacked, what stops it, the open points and the speed check.
- **Localhost bind:** the documented run commands and `Makefile` bind `127.0.0.1` (override with `HOST=...` only behind your own network controls).
- **Raw SQL is treated like any other candidate:** a question that is itself a `SELECT` is passed to the guard, not refused outright, so anyone with the API key can run guarded read-only queries over the four allow-listed tables (including the synthetic `staff` names and salaries). The same applies to SQL returned by the optional LLM provider; it gets no extra trust.
- **Value size cap:** the SQLite connection limits any single string/blob to 1 MB, so functions such as `printf('%900000000d', 1)` cannot exhaust memory.
- **Query time budget:** SQLite queries are aborted after `BI_AGENT_QUERY_TIMEOUT_MS` (default 5000 ms), so a runaway `WITH RECURSIVE` cannot hang the service. The database is also opened read-only.

---

## API Endpoints

- `POST /v1/ask`: Submit natural-language business question → returns SQL, verified data rows, executive summary, and latency.
- `GET /v1/kpis/anomalies`: Retrieve rolling 28-day robust MAD anomaly alerts.
- `GET /v1/digest/weekly`: Generate weekly markdown business executive brief.
- `GET /health`: Engine status, schema verification, and database health check.

---

## Post Kit

- [`docs/marketing/POST_LINKEDIN.md`](docs/marketing/POST_LINKEDIN.md) — Architectural breakdown of why semantic layers and AST guardrails are necessary for enterprise NL-to-SQL.
- [`docs/marketing/POST_X.md`](docs/marketing/POST_X.md) — 6-tweet technical thread covering benchmark accuracy, safety evaluation, and MAD anomaly detection.