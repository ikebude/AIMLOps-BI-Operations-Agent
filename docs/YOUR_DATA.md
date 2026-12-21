# Your own data

Stage 3 of the SaaS rebuild. A workspace owner uploads Excel or CSV files, checks what each
column means, and then asks plain-English questions about their own numbers.

## 1. Upload

`PUT /v1/workspaces/{id}/datasets/{name}` with the file as the request body:

- CSV: `Content-Type: text/csv`
- Excel (first sheet): `Content-Type: application/vnd.openxmlformats-officedocument.spreadsheetml.sheet`

Owners only. Up to 20 MB, 200 columns and 1,000,000 rows; a workspace holds up to 50
datasets. Uploading again under the same name replaces that dataset.

What happens to the file:

- Column names are cleaned: `Amount (NGN)` becomes `amount_ngn`.
- A column is a **number** when 95% of its values read as numbers after removing ₦, $, £, €,
  "NGN", thousands commas and spaces; `(1,200)` reads as -1200.
- A column is a **date** when 95% of its values read as dates. Dates are read day first
  (03/04/2025 is 3 April 2025) and stored as `YYYY-MM-DD`.
- Everything else is text.

`GET /v1/workspaces/{id}/datasets` lists the datasets; `DELETE .../datasets/{name}` removes one.

### From Google Sheets

`POST /v1/workspaces/{id}/datasets/{name}/google-sheet` with `{"url": "<link to the sheet>"}`
imports one tab: the one in the link (`#gid=...`) or the first tab. Share the sheet as
"Anyone with the link can view" first; a private sheet gets a clear error, not a partial import.

`POST /v1/workspaces/{id}/datasets/{name}/refresh` fetches the same tab again. If every column
the confirmed definitions use is still there, the definitions stay confirmed (row count, latest
date and category values are updated). If columns were renamed or removed, the table goes back
to a draft for the owner to check.

The server only accepts `https://docs.google.com/spreadsheets/d/...` links, builds the CSV
export address itself, follows redirects only to Google's download hosts, and stops at 20 MB or
20 seconds. `GET .../datasets` shows each dataset's source (demo, upload or Google Sheet).

## 2. Check the draft definitions

Each upload writes a draft (`GET /v1/workspaces/{id}/definitions`):

- **date_column**: the first date column, and **latest_date**, the newest date in it.
- **measures**: number columns, added up (`sum`) or averaged (`avg` for names like price,
  rate, percent, score).
- **dimensions**: text columns with up to 100 different values, with those values listed.
- Identifier-like columns (`..._id`, `..._no`, `..._code`, phone, email) and free text are left out.

The owner can rename labels, add synonyms (for example `"synonyms": ["sales", "revenue"]` on an
amount column, so "sales" finds it), change `agg` to `sum`, `avg`, `min` or `max`, or remove
entries, then send the whole document back with `PUT .../definitions`. Every column and table
name is checked against the real data.

The draft also suggests everyday words for common columns, each word on one column only:
"sales", "revenue", "takings", "sold", "make" and "money" for the main amount; "units",
"items" and "quantity" for a quantity column; "store", "shop" and "outlet" for a branch column;
and the first word of a multi-word column name ("amount" for `amount_ngn`). Remove any that
don't fit before confirming.

## 3. Confirm

`POST /v1/workspaces/{id}/definitions/confirm`. From then on, questions in that workspace are
answered from the confirmed definitions. Until then, a workspace that still has the demo data
answers about the demo data.

## 4. Ask

Examples that work once definitions are confirmed:

- "Total sales by branch in March 2025"
- "Top 5 products by quantity last month"
- "Which branch had the highest revenue this year?"
- "How many sales in Lekki?" (counts rows when the measure is a money amount)
- "Average unit price by product", "Qty by month", "Revenue in Q1 2025"

"This month", "last month", "this year" and "last year" are measured from the latest date in
the data, not today's date. A question it can't map gets a short list of what it can answer,
never a guess. All SQL still goes through the read-only SQL guard, which only allows that
workspace's own tables.

## How well it understands

`python -m src.bi_agent.own_data_eval` runs a shop file through this exact path (automatic
draft, no manual edits) and scores three frozen question sets. CI prints all three every run.

| Set | Written | Score |
|---|---|---|
| 30 questions | before stage 4, then used while improving | 3/30 before stage 4, 30/30 now |
| 20 questions | after stage 4, unseen then; used to find round 2's fixes | 17/20 at stage 4, 20/20 now |
| 20 questions (round 3) | after round 2's changes, not used to change anything | **19/20 (95%)** |

The honest number is always the newest set, because the older ones were used to find fixes. The
one round 3 miss, "What did Drinks bring in during May 2025?", stays in the set as written. All
sets were written by the compiler's author, so questions from real users are the next honest test.

With an AI provider configured (`BI_AGENT_PROVIDER=anthropic`, `openai` or `ollama`), questions
the built-in compiler doesn't understand go to the model with this workspace's columns, words and
values; its SQL goes through the same read-only guard.

## Demo data

New workspaces start with the synthetic retail data. `DELETE /v1/workspaces/{id}/demo-data`
removes it.

## Alerts and the weekly summary

Once column meanings are confirmed, `GET /v1/kpis/anomalies` and `GET /v1/digest/weekly` run on
the workspace's own data (`"source": "your_data"`), and the "This week" page shows them.

- **Unusual days:** for each amount, the daily total for the whole business and for each value of
  its small categories (up to 12, such as branches). A day in the last 7 trading days is flagged
  when it is far from the usual level (robust z-score of 3 or more against the median and spread
  of the days before it) and at least 30% away from usual. It needs 21 trading days of history.
- **Weekly summary:** the last 7 days against the 7 before for each amount, the biggest movers in
  each category, and the week's unusual days, as plain sentences.
- **Email:** `python -m src.bi_agent.own_monitor send-digests` emails the summary to each
  workspace's owners; anyone can turn it off on "Your account". See `docs/GOING_LIVE.md`.

Without confirmed meanings and without demo data, both answer 409 with a pointer to the Column
meanings page.

## Not in this stage

- Postgres connections: they need connection passwords stored safely and outbound network
  rules, so they move to the security stage.
- Automatic scheduled refresh of Google Sheets (refresh is on request for now).
- Joining two datasets in one question.
- A screen for checking the draft (stage 5, the product interface).
