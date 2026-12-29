# Using BI Operations Agent

A short guide for the people who use the app. Owners can do everything here; analysts can ask
questions, see the week and see the data.

## 1. Bring your data

Go to **Data** and upload a CSV or Excel file, or paste a Google Sheet link shared as "Anyone with
the link can view". Exports from banks, POS terminals and accounting apps work as they come:

- account details above the table are skipped, and the app tells you which line the table starts on;
- amounts like `₦15,000`, `N15,000`, `NGN 15000`, `25k`, `1.5m`, `(2,000)` and `2,000 DR` are read
  as numbers (brackets and DR are negative);
- dates like `03/12/2026`, `2026-12-03`, `03-DEC-26`, `Dec 3, 2026` and Excel date numbers are read,
  and when a column could be day-first or month-first the app says which it chose;
- phone numbers written `0803…`, `+234 803…` or `234803…` become one number.

## 2. Confirm what the columns mean

**Column meanings** shows a draft: which columns are amounts, which are categories (branch,
product, staff) and which is the date. Change labels, add the words your team uses ("takings",
"outlet"), and pick the **order or receipt number** column if there is one, so "how many sales"
counts receipts and not lines. Then press **Confirm and use these**.

## 3. Ask

Type questions the way you'd ask a colleague: "sales by branch in March", "top 3 products this
year", "how many sales in Ikeja last month". Each answer shows:

- the result, as a figure, table or chart;
- **Your data runs up to …**, the newest date in your data, so "this month" isn't mistaken for today;
- how it was worked out, and **Show the query behind this** for the exact query.

If the app can't understand a question, it says so instead of guessing.

## 4. This week

**This week** compares the last 7 days with the 7 before and lists unusual days. A day is compared
with the same weekday in earlier weeks, so a normal busy Saturday doesn't raise an alert. Public
holidays and the day either side are skipped. Owners can add other days (stocktaking, a strike, a
power cut) under **Holidays and closed days**. Owners also get this summary by email on Mondays;
turn it off on **Your account**.

## 5. Team and keys

- **Team**: add people as owners or analysts. People without an account get an invitation email.
- **API keys**: for your own scripts. Each key shows when it was last used; revoke ones you don't use.
- **Activity**: who did what, when, and from where. **Download as CSV** keeps a copy.

## 6. Your plan

**Plan and billing** shows usage and lets owners pay through Paystack for 1, 3 or 12 months (a year
costs ten months). Plans don't renew by themselves: owners get an email 7, 3 and 1 days before the
end. When a plan ends the workspace moves to the free plan and nothing is deleted.

## 7. Your data, your choice

- **Your account → Where you're signed in**: end a sign-in on a lost phone or shared computer.
  Sign-ins also end after an hour without use.
- **Team → Download everything**: a zip with each of your tables as CSV, the column meanings, the
  people and the activity log.
- **Team → Close this workspace**: deletes it and its data (type its name to confirm).
- **Your account → Delete your account**: deletes your account and any workspace where you are the
  only person.

The Terms, Privacy and Refunds pages are linked at the bottom of the menu.
