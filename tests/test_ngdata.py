"""The shared Nigerian spreadsheet reader: phones, amounts, dates and where the table starts."""

from datetime import date

import pytest

from src.bi_agent.ngdata import amount, date_order, find_header_row, id_key, nigerian_mobile, parse_amount, parse_date, parse_dates


@pytest.mark.parametrize("raw", ["08031234567", "+2348031234567", "2348031234567", "0803 123 4567",
                                 "8031234567", "(0803) 123-4567", "002348031234567", "+234 803 123 4567"])
def test_one_phone_many_spellings(raw):
    assert nigerian_mobile(raw) == "+2348031234567"


@pytest.mark.parametrize("raw", ["", "12345", "CUST-001", "0201234567", "+447700900123", None])
def test_not_a_nigerian_mobile(raw):
    assert nigerian_mobile(raw) == ""


def test_id_key_merges_phones_and_keeps_other_ids():
    assert id_key("0803 123 4567") == id_key("+2348031234567")
    assert id_key("  CUST  001 ") == "CUST 001"


@pytest.mark.parametrize("raw,value", [
    ("2,500", 2500.0), ("N2,500", 2500.0), ("₦ 2,500.50", 2500.5), ("NGN 1,500", 1500.0),
    ("1 500", 1500.0), ("-3,000", -3000.0), ("(4,000)", -4000.0), ("₦-2,000", -2000.0),
    ("15k", 15000.0), ("1.5m", 1_500_000.0), ("2B", 2_000_000_000.0), ("1500 NGN", 1500.0), (1200, 1200.0),
])
def test_amounts(raw, value):
    assert amount(raw) == value


@pytest.mark.parametrize("raw", ["", "15 bags", "abc", "12/03/2026", "nan", None, "1,2,3x"])
def test_not_amounts(raw):
    assert amount(raw) is None


def test_cr_dr_side():
    assert parse_amount("2,500.00 CR") == (2500.0, "cr")
    assert parse_amount("1,000.00 DR") == (1000.0, "dr")
    assert parse_amount("NGN5,400.00 DR") == (5400.0, "dr")


@pytest.mark.parametrize("raw,expected", [
    ("2026-12-03", date(2026, 12, 3)), ("2026-12-03 14:22:10", date(2026, 12, 3)),
    ("2026-12-03T14:22:10+01:00", date(2026, 12, 3)), ("2026/12/03", date(2026, 12, 3)),
    ("03/12/2026", date(2026, 12, 3)), ("03/12/2026 14:22", date(2026, 12, 3)), ("3-Dec-2026", date(2026, 12, 3)),
    ("03-DEC-26", date(2026, 12, 3)), ("Dec 3, 2026", date(2026, 12, 3)), ("3rd Dec 2026", date(2026, 12, 3)),
    ("03 Dec 2026, 14:22", date(2026, 12, 3)), ("13-March-2022 16:09", date(2022, 3, 13)),
    ("11-Mar-2022 16:48", date(2022, 3, 11)), ("46024", date(2026, 1, 2)), (46024, date(2026, 1, 2)),
    ("03.12.2026", date(2026, 12, 3)),
])
def test_dates(raw, expected):
    assert parse_date(raw) == expected


@pytest.mark.parametrize("raw", ["", "yesterday", "31/02/2026", "2026-13-01", "12345", "1/1/1970"])
def test_not_dates(raw):
    assert parse_date(raw) is None


def test_iso_is_never_read_day_first():
    assert parse_date("2026-12-01", "dmy") == date(2026, 12, 1)
    assert parse_date("2026-12-01", "mdy") == date(2026, 12, 1)


def test_order_is_decided_for_the_whole_column():
    us = ["12/29/2026", "03/04/2026"]
    dates, order, sure = parse_dates(us)
    assert order == "mdy" and sure
    assert dates == [date(2026, 12, 29), date(2026, 3, 4)]
    ng = ["29/12/2026", "03/04/2026"]
    dates, order, sure = parse_dates(ng)
    assert order == "dmy" and sure and dates[1] == date(2026, 4, 3)


def test_ambiguous_column_reads_day_first_and_says_so():
    order, sure = date_order(["03/04/2026", "05/06/2026"])
    assert (order, sure) == ("dmy", False)
    assert date_order(["2026-01-02", "3-Dec-2026"]) == ("dmy", True)


def test_header_row_under_account_details():
    rows = [
        ["Moniepoint Business Statement", "", "", ""],
        ["Account Name:", "ADA STORES", "", ""],
        ["Account Number:", "0123456789", "", ""],
        ["Period: 01/12/2026 - 28/12/2026", "", "", ""],
        [],
        ["Date", "Description", "Amount", "Terminal"],
        ["2026-12-03", "POS SALE", "15000", "T1"],
        ["2026-12-04", "POS SALE", "25000", "T2"],
    ]
    assert find_header_row(rows) == 5


def test_header_row_at_the_top():
    rows = [["Phone", "Date", "Amount"], ["08031234567", "01/12/2026", "5000"]]
    assert find_header_row(rows) == 0


def test_header_row_with_wide_preamble_line():
    rows = [
        ["GTBank", "Statement of Account", "", "", ""],
        ["Trans. Date", "Value Date", "Narration", "Debit", "Credit", "Balance"],
        ["03-Dec-2026", "03-Dec-2026", "POS PURCHASE", "15,000.00", "", "85,000.00"],
    ]
    assert find_header_row(rows) == 1


def test_no_header_gives_zero():
    assert find_header_row([]) == 0
    assert find_header_row([["only one cell"]]) == 0
