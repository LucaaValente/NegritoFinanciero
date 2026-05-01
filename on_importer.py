"""
Imports the Dashboard Excel workbook into SQLite.
  - Sheet 'Pagos'  → cobros_on (bond payment schedule) + salary ingreso
  - Sheet 'Gastos' → monthly budget items as ingresos (negative)

Uses openpyxl read_only mode to minimize RAM usage on the VM.
"""
import logging
from datetime import datetime
from typing import Optional

import openpyxl

import database as db

logger = logging.getLogger(__name__)

# ── Sheet names ───────────────────────────────────────────────────────────────
SHEET_BONDS = "Pagos"
SHEET_BUDGET = "Gastos"

# ── Accepted column header aliases (normalized, accent-stripped) ──────────────
HEADER_ALIASES: dict[str, set[str]] = {
    "ticker":        {"ticker", "ticket"},
    "fecha":         {"fecha", "date"},
    "renta":         {"renta", "intereses", "interest"},
    "amortizacion":  {"amortizacion", "amortization", "amort", "capital"},
    "total":         {"total"},
    "salary":        {"sueldo bruto", "sueldo", "salario", "salary"},
}

REQUIRED_BOND_COLUMNS = {"ticker", "fecha", "total"}


# ── Helpers ───────────────────────────────────────────────────────────────────

def _strip_accents(text: str) -> str:
    return (
        text.lower().strip()
        .replace("ó", "o").replace("ú", "u")
        .replace("á", "a").replace("é", "e").replace("í", "i")
    )


def _map_headers(headers: list) -> dict[str, int]:
    """Returns {semantic_key: column_index} for recognized headers."""
    mapping: dict[str, int] = {}
    for idx, header in enumerate(headers):
        if header is None:
            continue
        normalized = _strip_accents(str(header))
        for key, aliases in HEADER_ALIASES.items():
            if normalized in aliases and key not in mapping:
                mapping[key] = idx
    return mapping


def _parse_date(value) -> Optional[str]:
    """Converts cell value to ISO date string (YYYY-MM-DD), or None."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date().isoformat()
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%Y/%m/%d"):
        try:
            return datetime.strptime(str(value).strip(), fmt).date().isoformat()
        except ValueError:
            continue
    return None


def _parse_float(value) -> float:
    if value is None:
        return 0.0
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return float(str(value).strip().replace(",", ".").replace(" ", ""))
    except ValueError:
        return 0.0


# ── Sheet readers ─────────────────────────────────────────────────────────────

def read_bonds_sheet(path: str) -> list[dict]:
    """
    Reads the SHEET_BONDS sheet and returns a list of bond payment dicts.
    Raises ValueError if required columns are missing.
    """
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    sheet = wb[SHEET_BONDS] if SHEET_BONDS in wb.sheetnames else wb.active

    row_iter = sheet.iter_rows(values_only=True)
    raw_headers = list(next(row_iter, []))
    col_map = _map_headers(raw_headers)

    missing = REQUIRED_BOND_COLUMNS - set(col_map.keys())
    if missing:
        wb.close()
        raise ValueError(
            f"Missing columns in '{SHEET_BONDS}' sheet: {missing}. "
            f"Detected headers: {raw_headers}"
        )

    records = []
    for row in row_iter:
        ticker = str(row[col_map["ticker"]]).strip() if row[col_map["ticker"]] else None
        if not ticker or ticker.lower() == "none":
            continue
        date_str = _parse_date(row[col_map["fecha"]])
        if not date_str:
            continue
        records.append({
            "ticker":       ticker,
            "fecha":        date_str,
            "renta":        _parse_float(row[col_map["renta"]]) if "renta" in col_map else 0.0,
            "amortizacion": _parse_float(row[col_map["amortizacion"]]) if "amortizacion" in col_map else 0.0,
            "total":        _parse_float(row[col_map["total"]]),
        })

    wb.close()
    logger.info("Bonds sheet: %d records read from %s", len(records), path)
    return records


def read_salary(path: str) -> Optional[float]:
    """
    Reads the first numeric value from the 'salary' column in SHEET_BONDS.
    Returns None if the column is absent or has no numeric values.
    """
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    sheet = wb[SHEET_BONDS] if SHEET_BONDS in wb.sheetnames else wb.active

    row_iter = sheet.iter_rows(values_only=True)
    raw_headers = list(next(row_iter, []))
    col_map = _map_headers(raw_headers)

    salary_idx = col_map.get("salary")
    if salary_idx is None:
        wb.close()
        return None

    for row in row_iter:
        if len(row) > salary_idx and row[salary_idx] is not None:
            parsed = _parse_float(row[salary_idx])
            if parsed > 0:
                wb.close()
                return parsed

    wb.close()
    return None


def read_budget_sheet(path: str) -> list[dict]:
    """
    Reads the SHEET_BUDGET sheet as a list of monthly fixed expense categories.
    Expects: header row containing 'Gastos', then rows of (concept, amount_ARS).
    Skips rows where the amount is non-numeric (e.g. 'Joda: -').
    """
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    if SHEET_BUDGET not in wb.sheetnames:
        wb.close()
        return []

    sheet = wb[SHEET_BUDGET]
    items: list[dict] = []
    header_passed = False

    for row in sheet.iter_rows(values_only=True):
        non_null = [v for v in row if v is not None]
        if not non_null:
            continue

        if not header_passed:
            if any("gastos" in str(v).lower() for v in non_null):
                header_passed = True
            continue

        concept: Optional[str] = None
        amount: Optional[float] = None
        for cell in row:
            if cell is None:
                continue
            if isinstance(cell, str) and cell.strip() and concept is None:
                concept = cell.strip()
            elif isinstance(cell, (int, float)) and amount is None:
                amount = float(cell)

        if concept and amount and amount > 0:
            items.append({"concepto": concept, "monto": amount, "moneda": "ARS"})

    wb.close()
    logger.info("Budget sheet: %d expense categories read from %s", len(items), path)
    return items


# ── Public import entry point ─────────────────────────────────────────────────

async def import_workbook(path: str) -> dict:
    """
    Full import pipeline:
      1. Bond payments  (Pagos sheet)  → cobros_on table
      2. Salary         (Pagos col G)  → ingresos table (idempotent)
      3. Budget items   (Gastos sheet) → ingresos table as negatives (idempotent)

    Returns a result dict with 'ok', counts, and imported data for the response formatter.
    """
    try:
        bond_records = read_bonds_sheet(path)
        if not bond_records:
            return {"ok": False, "error": "No valid rows found in the Pagos sheet"}

        n_bonds = await db.upsert_cobros_on(bond_records)

        salary = read_salary(path)
        n_ingresos = 0
        if salary:
            await db.insert_ingreso_if_not_exists("Sueldo BRUTO", salary, "ARS", dia_cobro=None)
            n_ingresos += 1

        budget_items = read_budget_sheet(path)
        for item in budget_items:
            await db.insert_ingreso_if_not_exists(
                item["concepto"], -item["monto"], item["moneda"], dia_cobro=None
            )
            n_ingresos += 1

        tickers = sorted({r["ticker"] for r in bond_records})
        logger.info("Import complete: %d bonds, %d income/budget records", n_bonds, n_ingresos)
        return {
            "ok":                True,
            "filas":             n_bonds,
            "tickers":           tickers,
            "ingresos_importados": n_ingresos,
            "sueldo":            salary,
            "presupuesto":       budget_items,
        }
    except Exception as exc:
        logger.exception("import_workbook failed: %s", exc)
        return {"ok": False, "error": str(exc)}


# ── Backwards-compatible alias used by bot.py ─────────────────────────────────
async def importar_excel(path: str) -> dict:
    return await import_workbook(path)
