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

## Demo data

New workspaces start with the synthetic retail data. `DELETE /v1/workspaces/{id}/demo-data`
removes it. KPI alerts and the weekly digest still run on the demo data only, and answer 409
once it is removed; they come to uploaded data in a later stage.

## Not in this stage

- Live connections to Google Sheets or Postgres (stage 3b): they need connection secrets stored
  safely and outbound network rules.
- Joining two datasets in one question.
- A screen for checking the draft (stage 5, the product interface).
