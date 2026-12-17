"""Rolling, template-preserving workbooks. Adapted from the root workbook prototype."""
import re
from collections import defaultdict
from datetime import date, datetime
from decimal import Decimal, DecimalException, ROUND_HALF_UP
from io import BytesIO
from pathlib import Path
from zipfile import BadZipFile, ZipFile
from xml.etree.ElementTree import ParseError
from zlib import error as CompressionError

from fastapi import HTTPException
from openpyxl import load_workbook
from openpyxl.workbook.properties import CalcProperties
from openpyxl.utils.cell import coordinate_to_tuple
from openpyxl.utils.exceptions import IllegalCharacterError, InvalidFileException

from app.formulas import FormulaUnavailable, StatementFormulas
from app.models import CATEGORIES
from app.schemas import TransactionInput


TEMPLATE = Path(__file__).parent / "assets" / "finance-template.xlsx"
XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
WORKBOOK_BUCKET = "bvw-finance-workbooks"
MAX_CENTS = 100_000_000_000
# Same classification/row layout as workbook.py. Bank deposits write the numeric
# Balance Sheet source so Cash Flow's existing linked formula stays intact.
DESTINATIONS = {}
for kind, sheet, first in [("revenue", "Income Statement", 4), ("expense", "Income Statement", 13),
                           ("asset", "Balance Sheet", 4), ("liability", "Balance Sheet", 13),
                           ("cash_flow", "Cash Flow Statement", 4), ("purchase_order", "Cash Flow Statement", 14)]:
    for offset, category in enumerate(CATEGORIES[kind]):
        row = first + offset
        if kind == "asset" and offset >= 1:
            row += 1  # Bank Deposits occupies row 5 in the source template.
        DESTINATIONS[(kind, category)] = (sheet, row)
DESTINATIONS[("cash_flow", "bank_deposits")] = ("Balance Sheet", 5)


def invalid(message):
    raise HTTPException(422, message)


def load(content):
    if not 0 < len(content) <= 10 * 1024 * 1024:
        invalid("Workbook must be between 1 byte and 10 MiB.")
    try:
        with ZipFile(BytesIO(content)) as archive:
            entries = archive.infolist()
            if len(entries) > 2000 or sum(e.file_size for e in entries) > 40 * 1024 * 1024:
                invalid("Workbook expanded size exceeds limit.")
            if any("vbaProject" in e.filename or e.filename.startswith("xl/externalLinks/") for e in entries):
                invalid("Use an XLSX without macros or external workbook links.")
        return load_workbook(BytesIO(content), data_only=False, keep_links=False)
    except HTTPException:
        raise
    except (BadZipFile, KeyError, ValueError, OSError, TypeError, IndexError, ParseError, InvalidFileException, CompressionError, EOFError, OverflowError):
        invalid("Invalid XLSX workbook.")


def month(header):
    if isinstance(header, (date, datetime)):
        return header.year, header.month
    if isinstance(header, str):
        try:
            parsed = datetime.strptime(header, "%b-%y")
            return parsed.year, parsed.month
        except ValueError:
            return None
    return None


def columns(wb):
    result = {}
    for name in ("Income Statement", "Balance Sheet", "Cash Flow Statement"):
        if name not in wb.sheetnames:
            invalid("Workbook requires Income Statement, Balance Sheet, and Cash Flow Statement tabs.")
        months = {}
        for cell in wb[name][1]:
            key = month(cell.value)
            if key:
                if key in months:
                    invalid(f"{name} has duplicate month headers.")
                months[key] = cell.column
        if not months:
            invalid("Workbook requires recognizable month headers.")
        result[name] = months
    return result


def cents(value):
    if value is None:
        return 0
    try:
        amount = Decimal(str(value)) * 100
        if not amount.is_finite() or amount != amount.to_integral_value() or abs(amount) > MAX_CENTS:
            invalid("Financial amounts must be finite, within limits, and have at most two decimals.")
        return int(amount)
    except DecimalException:
        invalid("Invalid financial amount.")


def validate(content, baseline=None):
    wb = load(content)
    cols = columns(wb)
    reference = load(baseline if baseline is not None else TEMPLATE.read_bytes())
    reference_cols = columns(reference)
    if wb.sheetnames != reference.sheetnames:
        invalid("Workbook tabs/order must match the current workbook.")
    for name in reference.sheetnames:
        ws, old = wb[name], reference[name]
        if ws.max_row > 1000 or ws.max_column > 200:
            invalid("Workbook exceeds the supported dimensions.")
        if cols[name] != reference_cols[name]:
            invalid("Workbook month columns must stay unchanged.")
        if [(t.name, t.ref) for t in ws.tables.values()] != [(t.name, t.ref) for t in old.tables.values()]:
            invalid("Workbook tables must stay unchanged.")
        # Trailing columns are for presentation, not transaction posting.
        for col in range(1, max(reference_cols[name].values()) + 1):
            if month(old.cell(1, col).value) is None and ws.cell(1, col).value != old.cell(1, col).value:
                invalid(f"{name} headers within the posting layout must stay unchanged.")
        for row in range(2, old.max_row + 1):
            label = old.cell(row, 1).value
            if label is not None and ws.cell(row, 1).value != label:
                invalid(f"{name} row labels must stay unchanged.")
    for sheet, row in set(DESTINATIONS.values()):
        for col in cols[sheet].values():
            cell = wb[sheet].cell(row, col)
            if cell.data_type != "f":
                cents(cell.value)
    return wb


def summary(content):
    wb = load(content)
    return operating_totals(wb, columns(wb))


def operating_totals(wb, cols, formulas=None):
    formulas = formulas or StatementFormulas(wb)
    result = defaultdict(lambda: {"revenue_cents": 0, "expense_cents": 0})
    for (kind, category), (sheet, row) in DESTINATIONS.items():
        if kind not in ("revenue", "expense"):
            continue
        for (year, mon), col in cols[sheet].items():
            ws = wb[sheet]
            cell = ws.cell(row, col)
            amount = cell.value
            if cell.data_type == "f":
                try:
                    amount = formulas.value(ws, cell)
                except FormulaUnavailable:
                    invalid(f"Cannot calculate the operating input at {sheet}!{cell.coordinate}.")
            result[f"{year:04}-{mon:02}"][kind + "_cents"] += cents(amount)
    return {"basis": "current_workbook_inputs", "monthly": [{"month": key, **value, "net_cents": value["revenue_cents"] - value["expense_cents"]} for key, value in sorted(result.items())]}


def batch_changes(wb, rows):
    cols = columns(wb)
    totals = defaultdict(int)
    for index, data in enumerate(rows, 1):
        try:
            row = TransactionInput.model_validate({**data, "review_status": "approved"})
        except ValueError:
            invalid(f"Transaction {index} has missing/invalid fields. Correct source or workbook manually; no workbook changes applied.")
        sheet, target = DESTINATIONS[(row.financial_class, row.category)]
        col = cols[sheet].get((row.date.year, row.date.month))
        if col is None:
            invalid(f"Transaction {index} falls outside workbook month columns.")
        totals[(sheet, target, col)] += row.amount_cents
    changes = []
    for (sheet, row, col), delta in sorted(totals.items()):
        cell = wb[sheet].cell(row, col)
        if not delta:
            continue
        if cell.data_type == "f":
            invalid(f"{sheet}!{cell.coordinate} contains a formula. Post this amount in the workbook manually.")
        before = cents(cell.value)
        value = before + delta
        if abs(value) > MAX_CENTS:
            invalid("Updated financial input exceeds amount limit.")
        changes.append({
            "sheet": sheet, "cell": cell.coordinate, "category": wb[sheet].cell(row, 1).value,
            "month": str(wb[sheet].cell(1, col).value), "before_cents": before,
            "delta_cents": delta, "after_cents": value,
        })
    return changes


def prepare_batch(wb, rows):
    changes = batch_changes(wb, rows)
    for change in changes:
        wb[change["sheet"]][change["cell"]].value = Decimal(change["after_cents"]) / 100
    operating_totals(wb, columns(wb))
    return changes


def edit_cells(content, edits):
    wb = load(content)
    seen = set()
    for edit in edits:
        row, col = coordinate_to_tuple(edit.address)
        if edit.sheet not in wb.sheetnames or row < 2 or col < 2:
            invalid("Choose a cell outside the statement headers and row labels.")
        ws = wb[edit.sheet]
        if row > ws.max_row or col > ws.max_column:
            invalid("Choose a cell inside the current worksheet.")
        key = edit.sheet, row, col
        if key in seen:
            invalid("Each cell can be edited once per save.")
        seen.add(key)
        cell = ws.cell(row, col)
        if cell.data_type == "f" and not isinstance(cell.value, str):
            invalid(f"{edit.sheet}!{edit.address} is part of a special Excel formula. Edit it in Excel.")
        value = edit.value.strip()
        try:
            if not value:
                cell.value = None
            elif re.fullmatch(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)", value):
                cell.value = Decimal(cents(Decimal(value))) / 100
            elif value.startswith("="):
                if value == "=":
                    invalid(f"Enter a formula at {edit.sheet}!{edit.address}.")
                cell.value = value
            else:
                cell.value = edit.value
                cell.data_type = "s"
        except (IllegalCharacterError, AttributeError):
            invalid(f"{edit.sheet}!{edit.address} cannot be edited with this value.")
    return save_workbook(wb)


def apply_batch(content, rows):
    wb = validate(content, content)
    prepare_batch(wb, rows)
    return save_workbook(wb)


def save_workbook(wb):
    wb.calculation = wb.calculation or CalcProperties()
    wb.calculation.fullCalcOnLoad = True
    wb.calculation.forceFullCalc = True
    wb.calculation.calcMode = "auto"
    output = BytesIO()
    wb.save(output)
    return output.getvalue()


def display_cents(value):
    amount = (value * 100).to_integral_value(rounding=ROUND_HALF_UP)
    return int(amount) if amount.is_finite() and abs(amount) <= 2**53 - 1 else None


def dashboard(content):
    wb = load(content)
    cash = wb["Cash Flow Statement"]
    cols = columns(wb)
    formulas = StatementFormulas(wb)
    months = operating_totals(wb, cols, formulas)["monthly"]
    computed = {name: {} for name in wb.sheetnames}
    for ws in wb:
        for row in tuple(ws.iter_rows()):
            for cell in row:
                if cell.data_type == "f":
                    try:
                        value = formulas.value(ws, cell)
                        amount = display_cents(value)
                    except (FormulaUnavailable, DecimalException):
                        continue
                    if amount is not None:
                        computed[ws.title][cell.coordinate] = amount
    for item in months:
        key = tuple(map(int, item["month"].split("-")))
        cell = cash.cell(11, cols[cash.title][key])
        item["cash_flow_cents"] = computed[cash.title].get(cell.coordinate)
        if cell.data_type == "n" and cell.value is not None:
            item["cash_flow_cents"] = display_cents(Decimal(str(cell.value)))
    return {
        "monthly": months,
        "tabs": [{"name": ws.title, "computed": computed[ws.title], "rows": [
            [cell.value if cell.value is None or isinstance(cell.value, (bool, int, float))
             else str(cell.value) for cell in row] for row in ws.rows
        ]} for ws in wb],
    }
