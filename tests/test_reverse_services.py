import sqlite3
from pathlib import Path

import pytest

from kitupiikki_mcp.book import KitsasBook, KitsasError
from test_book import make_book


@pytest.fixture
def book(tmp_path: Path) -> KitsasBook:
    return KitsasBook(make_book(tmp_path), backup_dir=tmp_path / "backups")


def service_lines(code: int = 25, net: float = 100.0, pct: float = 25.5) -> list[dict]:
    return [
        {"account": 7640, "debit": net, "vat_code": code, "vat_percent": pct,
         "fully_deductible": True, "description": "Palvelu"},
        {"account": 2871, "credit": net, "description": "Ostovelka"},
    ]


@pytest.mark.parametrize(("code", "output_code", "deductible_code"), [(25, 125, 225), (29, 129, 229)])
def test_fully_deductible_service_purchase_expands(
        book: KitsasBook, code: int, output_code: int, deductible_code: int) -> None:
    r = book.create_draft("2026-03-01", "Palvelu", voucher_type="meno", lines=service_lines(code))
    rows = {line["account"]: line for line in r["lines"]}
    assert rows[7640]["debit"] == 100.0 and rows[7640]["vat_code"] == code
    assert rows[1763]["debit"] == 25.5 and rows[1763]["vat_code"] == deductible_code
    assert rows[2939]["credit"] == 25.5 and rows[2939]["vat_code"] == output_code
    assert rows[2871]["credit"] == 100.0


@pytest.mark.parametrize("code", [25, 29])
def test_vat_summary_confirms_reverse_charge_totals(book: KitsasBook, code: int) -> None:
    book.create_draft("2026-03-01", "Palvelu", voucher_type="meno", lines=service_lines(code))
    s = book.vat_summary("2026-03-01", "2026-03-31", include_drafts=True)
    assert s["output_vat"] == 25.5
    assert s["deductible_vat"] == 25.5
    assert s["vat_payable"] == 0.0
    base = next(g for g in s["by_code"] if g["vat_code"] == code)
    assert base["amount"] == 100.0 and base["vat_percent"] == 25.5


def test_helper_rows_match_domestic_vat_shape(book: KitsasBook) -> None:
    r = book.create_draft("2026-03-15", "Palvelu", voucher_type="meno", lines=service_lines(25))
    con = sqlite3.connect(book.path)
    rows = con.execute(
        "SELECT rivi, tili, tyyppi, alvkoodi, alvprosentti, pvm FROM Vienti "
        "WHERE tosite=? ORDER BY rivi", (r["created_draft_id"],)).fetchall()
    con.close()
    assert rows == [
        (1, 7640, 101, 25, 25.5, "2026-03-15"),
        (2, 1763, 103, 225, 25.5, "2026-03-15"),
        (3, 2939, 103, 125, 25.5, "2026-03-15"),
        (4, 2871, 102, 0, None, "2026-03-15"),
    ]


def test_vat_rounds_half_up(book: KitsasBook) -> None:
    r = book.create_draft("2026-03-01", "Pikkuerä", voucher_type="meno",
                          lines=service_lines(25, net=0.10, pct=25))
    rows = {line["account"]: line for line in r["lines"]}
    assert rows[1763]["debit"] == 0.03 and rows[2939]["credit"] == 0.03


def test_mixed_reverse_charge_and_domestic_lines(book: KitsasBook) -> None:
    lines = service_lines(25)
    lines.insert(1, {"account": 7640, "debit": 10, "vat_code": 21, "vat_percent": 25.5,
                     "fully_deductible": True})
    lines[-1]["credit"] = 112.55
    r = book.create_draft("2026-03-01", "Sekalainen", voucher_type="meno", lines=lines)
    helper_codes = sorted(line["vat_code"] for line in r["lines"]
                          if line["vat_code"] in (125, 221, 225))
    assert helper_codes == [125, 221, 225]


def test_duplicate_flagged_lines_expand_once_each(book: KitsasBook) -> None:
    lines = [
        {"account": 7640, "debit": 100, "vat_code": 25, "vat_percent": 25.5, "fully_deductible": True},
        {"account": 7640, "debit": 100, "vat_code": 25, "vat_percent": 25.5, "fully_deductible": True},
        {"account": 2871, "credit": 200},
    ]
    r = book.create_draft("2026-03-01", "Kaksi riviä", voucher_type="meno", lines=lines)
    voucher = book.get_voucher(r["created_draft_id"])
    assert len([line for line in voucher["lines"] if line["vat_code"] in (125, 225)]) == 4
    s = book.vat_summary("2026-03-01", "2026-03-31", include_drafts=True)
    assert s["output_vat"] == 51.0 and s["deductible_vat"] == 51.0 and s["vat_payable"] == 0.0


@pytest.mark.parametrize("code", [21, 25, 29])
def test_purchase_codes_without_flag_are_refused(book: KitsasBook, code: int) -> None:
    lines = service_lines(code)
    lines[0].pop("fully_deductible")
    with pytest.raises(KitsasError, match="needs fully_deductible=true"):
        book.create_draft("2026-03-01", "x", voucher_type="meno", lines=lines)
    assert book.list_vouchers(status="drafts") == []


def test_flag_requires_purchase_code(book: KitsasBook) -> None:
    lines = service_lines(25)
    lines[0]["vat_code"] = 11
    with pytest.raises(KitsasError, match="needs vat_code 21, 25 or 29"):
        book.create_draft("2026-03-01", "x", voucher_type="meno", lines=lines)


def test_domestic_purchase_flag_books_only_deductible_vat(book: KitsasBook) -> None:
    lines = [
        {"account": 7640, "debit": 100, "vat_code": 21, "vat_percent": 25.5,
         "fully_deductible": True},
        {"account": 2871, "credit": 125.5},
    ]
    r = book.create_draft("2026-03-01", "Osto", voucher_type="meno", lines=lines)
    rows = {line["account"]: line for line in r["lines"]}
    assert rows[7640]["debit"] == 100.0 and rows[7640]["vat_code"] == 21
    assert rows[1763]["debit"] == 25.5 and rows[1763]["vat_code"] == 221
    assert 2939 not in rows


def test_flag_requires_expense_account(book: KitsasBook) -> None:
    lines = service_lines(25)
    lines[0]["account"] = 1910
    with pytest.raises(KitsasError, match="expense account"):
        book.create_draft("2026-03-01", "x", voucher_type="meno", lines=lines)


def test_flag_rejects_gross(book: KitsasBook) -> None:
    lines = service_lines(25)
    lines[0] = {"account": 7640, "gross": 125.5, "side": "debit", "vat_code": 25,
                "vat_percent": 25.5, "fully_deductible": True}
    with pytest.raises(KitsasError, match="net amount"):
        book.create_draft("2026-03-01", "x", voucher_type="meno", lines=lines)


def test_flag_rejects_credit_base_line(book: KitsasBook) -> None:
    lines = [
        {"account": 7640, "credit": 100, "vat_code": 25, "vat_percent": 25.5, "fully_deductible": True},
        {"account": 2871, "debit": 100},
    ]
    with pytest.raises(KitsasError, match="debit net amount"):
        book.create_draft("2026-03-01", "x", voucher_type="meno", lines=lines)


def test_flag_must_be_boolean(book: KitsasBook) -> None:
    lines = service_lines(25)
    lines[0]["fully_deductible"] = 1
    with pytest.raises(KitsasError, match="must be true or false"):
        book.create_draft("2026-03-01", "x", voucher_type="meno", lines=lines)


def test_flag_needs_vat_percent(book: KitsasBook) -> None:
    lines = service_lines(25)
    lines[0].pop("vat_percent")
    with pytest.raises(KitsasError, match="needs vat_percent"):
        book.create_draft("2026-03-01", "x", voucher_type="meno", lines=lines)


@pytest.mark.parametrize("pct", [0, -1, 100.01, float("nan"), float("inf"), "NaN"])
def test_flag_needs_positive_finite_percent_at_most_100(book: KitsasBook, pct: float | str) -> None:
    with pytest.raises(KitsasError, match="positive and at most 100"):
        book.create_draft("2026-03-01", "x", voucher_type="meno", lines=service_lines(25, pct=pct))


@pytest.mark.parametrize(("number", "message"), [(1763, "VAT receivable"), (2939, "VAT payable")])
def test_missing_vat_account_is_refused(tmp_path: Path, number: int, message: str) -> None:
    book = KitsasBook(make_book(tmp_path), backup_dir=tmp_path / "backups")
    con = sqlite3.connect(book.path)
    con.execute("DELETE FROM Tili WHERE numero=?", (number,))
    con.commit()
    con.close()
    book = KitsasBook(book.path, backup_dir=tmp_path / "backups-2")
    with pytest.raises(KitsasError, match=message):
        book.create_draft("2026-03-01", "x", voucher_type="meno", lines=service_lines(25))
    assert book.list_vouchers(status="drafts") == []
