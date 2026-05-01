"""
Generates an Excel workbook from SQLite data and returns the file path.
The bot sends this file to the user via Telegram.

Sheets:
  - Pagos    : bond payment schedule (cobros_on)
  - Gastos   : actual transactions (gastos table)
  - Presupuesto : monthly fixed budget (ingresos with negative monto)
  - Ingresos : recurring income sources
  - Resumen  : current-month summary
"""
import logging
from datetime import date, datetime
from typing import Optional

import openpyxl
from openpyxl.styles import Font, PatternFill, Alignment
from openpyxl.utils import get_column_letter

import database as db
from financial_engine import get_tipo_cambio

logger = logging.getLogger(__name__)

# ── Style constants ───────────────────────────────────────────────────────────
COLOR_HEADER_BONDS    = "1F4E79"   # dark blue
COLOR_HEADER_EXPENSES = "843C0C"   # dark red
COLOR_HEADER_BUDGET   = "375623"   # dark green
COLOR_HEADER_INCOME   = "4A235A"   # dark purple
COLOR_HEADER_SUMMARY  = "1C3D5A"   # dark teal
FONT_WHITE = Font(color="FFFFFF", bold=True)


def _header_row(ws, headers: list[str], color: str) -> None:
    fill = PatternFill("solid", fgColor=color)
    for col_idx, label in enumerate(headers, start=1):
        cell = ws.cell(row=1, column=col_idx, value=label)
        cell.font = FONT_WHITE
        cell.fill = fill
        cell.alignment = Alignment(horizontal="center")


def _autofit(ws) -> None:
    for col_cells in ws.columns:
        max_len = max((len(str(c.value or "")) for c in col_cells), default=8)
        ws.column_dimensions[get_column_letter(col_cells[0].column)].width = min(max_len + 2, 40)


# ── Sheet builders ─────────────────────────────────────────────────────────────

async def _build_bonds_sheet(ws) -> None:
    headers = ["Ticker", "Fecha", "Renta (USD)", "Amortización (USD)", "Total (USD)"]
    _header_row(ws, headers, COLOR_HEADER_BONDS)

    bonds = await db.get_cobros_rango("2000-01-01", "2100-12-31")
    for r, bond in enumerate(bonds, start=2):
        ws.cell(r, 1, bond["ticker"])
        ws.cell(r, 2, bond["fecha"])
        ws.cell(r, 3, bond["renta"])
        ws.cell(r, 4, bond["amortizacion"])
        ws.cell(r, 5, bond["total"])

    _autofit(ws)


async def _build_expenses_sheet(ws, year: int, month: int) -> None:
    headers = ["Fecha", "Monto", "Moneda", "Comercio", "Categoría", "Fuente"]
    _header_row(ws, headers, COLOR_HEADER_EXPENSES)

    gastos = await db.get_gastos_mes(year, month)
    for r, g in enumerate(gastos, start=2):
        ws.cell(r, 1, g["fecha"])
        ws.cell(r, 2, g["monto"])
        ws.cell(r, 3, g["moneda"])
        ws.cell(r, 4, g.get("comercio", ""))
        ws.cell(r, 5, g.get("categoria", ""))
        ws.cell(r, 6, g.get("fuente", ""))

    _autofit(ws)


async def _build_budget_sheet(ws) -> None:
    headers = ["Concepto", "Monto Mensual (ARS)", "Moneda"]
    _header_row(ws, headers, COLOR_HEADER_BUDGET)

    budget_items = await db.get_budget_items()
    for r, item in enumerate(budget_items, start=2):
        ws.cell(r, 1, item["concepto"])
        ws.cell(r, 2, abs(item["monto"]))   # stored as negative, display positive
        ws.cell(r, 3, item["moneda"])

    _autofit(ws)


async def _build_income_sheet(ws) -> None:
    headers = ["Concepto", "Monto", "Moneda", "Día de Cobro", "Activo"]
    _header_row(ws, headers, COLOR_HEADER_INCOME)

    income = await db.get_ingresos_activos()
    for r, item in enumerate(income, start=2):
        ws.cell(r, 1, item["concepto"])
        ws.cell(r, 2, item["monto"])
        ws.cell(r, 3, item["moneda"])
        ws.cell(r, 4, item.get("dia_cobro", ""))
        ws.cell(r, 5, "Sí" if item.get("activo") else "No")

    _autofit(ws)


async def _build_summary_sheet(ws, year: int, month: int) -> None:
    from financial_engine import get_resumen_mensual
    summary = await get_resumen_mensual(year, month)
    tc = summary["tc"]

    _header_row(ws, ["Concepto", "Valor"], COLOR_HEADER_SUMMARY)

    rows = [
        ("Mes",                      f"{month:02d}/{year}"),
        ("Ingresos ARS",             summary["ingresos_ars"]),
        ("Ingresos USD (en ARS blue)", summary["ingresos_ars"] - summary["ingresos_ars"]),  # placeholder
        ("Gastos ARS",               summary["gastos_ars"]),
        ("Gastos USD (en ARS blue)", summary["gastos_usd"] * tc.get("blue", 0)),
        ("Gastos TOTAL (ARS)",       summary["gastos_ars_total"]),
        ("Cobros ONs (USD)",         summary["cobros_on_usd"]),
        ("Balance (ARS)",            summary["balance_ars"]),
        ("TC Blue",                  tc.get("blue", 0)),
        ("TC MEP",                   tc.get("mep", 0)),
        ("TC Oficial",               tc.get("oficial", 0)),
        ("Actualizado",              tc.get("updated_at", "")),
    ]

    for r, (label, value) in enumerate(rows, start=2):
        ws.cell(r, 1, label)
        ws.cell(r, 2, value)

    # Category breakdown
    ws.cell(len(rows) + 3, 1, "Gastos por categoría").font = Font(bold=True)
    for r, (cat, amount) in enumerate(
        sorted(summary["por_categoria"].items(), key=lambda x: -x[1]),
        start=len(rows) + 4
    ):
        ws.cell(r, 1, cat)
        ws.cell(r, 2, round(amount, 2))

    _autofit(ws)


# ── Public entry point ────────────────────────────────────────────────────────

async def export_workbook(output_path: Optional[str] = None) -> str:
    """
    Builds the Excel file from current DB state and saves it to output_path.
    Returns the path of the written file.
    """
    today = date.today()
    if output_path is None:
        output_path = f"/tmp/finbot_export_{today.isoformat()}.xlsx"

    wb = openpyxl.Workbook()

    # Remove default sheet
    wb.remove(wb.active)

    ws_bonds = wb.create_sheet("Pagos")
    ws_expenses = wb.create_sheet("Gastos")
    ws_budget = wb.create_sheet("Presupuesto")
    ws_income = wb.create_sheet("Ingresos")
    ws_summary = wb.create_sheet("Resumen")

    await _build_bonds_sheet(ws_bonds)
    await _build_expenses_sheet(ws_expenses, today.year, today.month)
    await _build_budget_sheet(ws_budget)
    await _build_income_sheet(ws_income)
    await _build_summary_sheet(ws_summary, today.year, today.month)

    wb.save(output_path)
    logger.info("Workbook exported to %s", output_path)
    return output_path
