"""Evaluate the arithmetic and internal references used by the finance statements."""
import re
from decimal import Decimal, DecimalException
from operator import add, mul, sub, truediv

from openpyxl.formula import Tokenizer
from openpyxl.formula.tokenizer import TokenizerError
from openpyxl.utils.cell import range_boundaries

OPERATORS = {"+": (1, add), "-": (1, sub), "*": (2, mul), "/": (2, truediv)}
CELL_RANGE = re.compile(r"\$?[A-Za-z]{1,3}\$?[1-9][0-9]{0,3}(?::\$?[A-Za-z]{1,3}\$?[1-9][0-9]{0,3})?")
TABLE_ROW = re.compile(r"([^\[]+)\[\[#This Row\],\[([^\]]+)\]\]", re.IGNORECASE)


class FormulaUnavailable(ValueError):
    pass


class StatementFormulas:
    def __init__(self, workbook):
        self.workbook = workbook
        self.tables = {table.name.casefold(): (ws, table) for ws in workbook for table in ws.tables.values()}
        self.results = {}
        self.dimensions = {ws.title: (ws.max_row, ws.max_column) for ws in workbook}

    def value(self, ws, cell):
        if cell.data_type != "f":
            if isinstance(cell.value, (int, float, Decimal)) and not isinstance(cell.value, bool):
                return Decimal(str(cell.value))
            if cell.data_type == "e":
                raise FormulaUnavailable
            return None
        key = ws.title, cell.coordinate
        if key not in self.results:
            self.results[key] = None  # Also marks an in-progress cell for cycle detection.
            try:
                if not isinstance(cell.value, str) or len(cell.value) > 2048:
                    raise FormulaUnavailable
                tokens = [token for token in Tokenizer(cell.value).items if token.type != "WHITE-SPACE"]
                if len(tokens) > 128:
                    raise FormulaUnavailable
                parser = Expression(tokens, lambda ref, summing: self.references(ws, cell.row, ref, summing))
                result = parser.expression()
                if parser.peek() or not result.is_finite() or abs(result) > Decimal("1e15"):
                    raise FormulaUnavailable
                self.results[key] = result
            except (FormulaUnavailable, TokenizerError, DecimalException, RecursionError):
                pass
        result = self.results[key]
        if result is None:
            raise FormulaUnavailable
        return result

    def referenced_value(self, ws, row, col, *, summing):
        height, width = self.dimensions[ws.title]
        if row > height or col > width:
            return None
        cell = ws.cell(row, col)
        result = self.value(ws, cell)
        if result is None and cell.value is not None and not summing:
            raise FormulaUnavailable
        return result

    def references(self, ws, row, reference, summing):
        table_ref = TABLE_ROW.fullmatch(reference)
        if table_ref:
            target = self.tables.get(table_ref[1].casefold())
            if target is None:
                raise FormulaUnavailable
            ws, table = target
            left, top, right, bottom = range_boundaries(table.ref)
            for col in range(left, right + 1):
                if top < row <= bottom and str(ws.cell(top, col).value).casefold() == table_ref[2].casefold():
                    return [self.referenced_value(ws, row, col, summing=summing)]
            raise FormulaUnavailable

        if "!" in reference:
            sheet, reference = reference.rsplit("!", 1)
            if sheet.startswith("'") and sheet.endswith("'"):
                sheet = sheet[1:-1].replace("''", "'")
            name = next((name for name in self.workbook.sheetnames if name.casefold() == sheet.casefold()), None)
            if name is None:
                raise FormulaUnavailable
            ws = self.workbook[name]
        if not CELL_RANGE.fullmatch(reference):
            raise FormulaUnavailable
        left, top, right, bottom = range_boundaries(reference.upper())
        if left > right or top > bottom or right > 200 or bottom > 1000 or (right - left + 1) * (bottom - top + 1) > 1000:
            raise FormulaUnavailable
        return [self.referenced_value(ws, r, c, summing=summing) for r in range(top, bottom + 1) for c in range(left, right + 1)]


class Expression:
    def __init__(self, tokens, references):
        self.tokens = tokens
        self.index = 0
        self.references = references

    def peek(self, offset=0):
        index = self.index + offset
        return self.tokens[index] if index < len(self.tokens) else None

    def take(self):
        token = self.peek()
        if token is None:
            raise FormulaUnavailable
        self.index += 1
        return token

    def close(self, kind):
        token = self.take()
        if (token.type, token.subtype) != (kind, "CLOSE"):
            raise FormulaUnavailable

    def expression(self, minimum=0):
        token = self.take()
        match token.type, token.subtype:
            case "OPERAND", "NUMBER":
                result = Decimal(token.value)
            case "OPERAND", "RANGE":
                values = self.references(token.value, False)
                if len(values) != 1 or ":" in token.value.rsplit("!", 1)[-1]:
                    raise FormulaUnavailable
                result = values[0] or Decimal(0)
            case "OPERATOR-PREFIX", _ if token.value in ("+", "-"):
                result = self.expression(3)
                if token.value == "-":
                    result = -result
            case "PAREN", "OPEN":
                result = self.expression()
                self.close("PAREN")
            case "FUNC", "OPEN" if token.value.upper() == "SUM(":
                result = self.sum_arguments()
            case _:
                raise FormulaUnavailable
        while (token := self.peek()) and token.type == "OPERATOR-INFIX":
            operator = OPERATORS.get(token.value)
            if operator is None:
                raise FormulaUnavailable
            precedence, calculate = operator
            if precedence < minimum:
                break
            self.take()
            result = calculate(result, self.expression(precedence + 1))
        return result

    def sum_arguments(self):
        result = Decimal(0)
        while True:
            token = self.peek()
            if token is None:
                raise FormulaUnavailable
            following = self.peek(1)
            if (
                (token.type, token.subtype) == ("OPERAND", "RANGE")
                and following and (following.type, following.subtype) in {("FUNC", "CLOSE"), ("SEP", "ARG")}
            ):
                self.take()
                result += sum(value for value in self.references(token.value, True) if value is not None)
            else:
                result += self.expression()
            following = self.peek()
            if following and (following.type, following.subtype) == ("SEP", "ARG"):
                self.take()
            else:
                self.close("FUNC")
                return result
