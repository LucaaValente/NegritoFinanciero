"""
Motor financiero: cálculos de balance, resumen mensual, tipo de cambio.
Todas las funciones son async y trabajan sobre la DB + DolarAPI.
"""
import calendar
import logging
from datetime import date, datetime
from typing import Optional

import httpx

import database as db
from config import DOLAR_API_URL

logger = logging.getLogger(__name__)


# ── Tipo de cambio ────────────────────────────────────────────────────────────

async def fetch_tipo_cambio() -> dict:
    """Llama a DolarAPI, guarda en cache y devuelve dict con blue, mep, oficial."""
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            resp = await client.get(DOLAR_API_URL)
            resp.raise_for_status()
            datos = resp.json()

        tc = {}
        for item in datos:
            nombre = item.get("nombre", "").lower()
            venta = item.get("venta") or item.get("compra") or 0
            if "blue" in nombre:
                tc["blue"] = float(venta)
            elif "bolsa" in nombre or "mep" in nombre:
                tc["mep"] = float(venta)
            elif "oficial" in nombre:
                tc["oficial"] = float(venta)

        now = datetime.now().isoformat(timespec="seconds")
        await db.config_set("tc_blue", str(tc.get("blue", 0)))
        await db.config_set("tc_mep", str(tc.get("mep", 0)))
        await db.config_set("tc_oficial", str(tc.get("oficial", 0)))
        await db.config_set("tc_updated_at", now)

        logger.info("TC actualizado: %s", tc)
        return tc

    except Exception as exc:
        logger.error("Error fetcheando TC: %s", exc)
        return await get_tipo_cambio_cache()


async def get_tipo_cambio_cache() -> dict:
    return {
        "blue": float(await db.config_get("tc_blue") or 0),
        "mep": float(await db.config_get("tc_mep") or 0),
        "oficial": float(await db.config_get("tc_oficial") or 0),
        "updated_at": await db.config_get("tc_updated_at") or "desconocido",
    }


async def get_tipo_cambio() -> dict:
    """TC desde cache, o refresh si está vacío."""
    cached = await get_tipo_cambio_cache()
    if cached["blue"] == 0:
        return await fetch_tipo_cambio()
    return cached


def convertir_a_ars(monto: float, moneda: str, tc: dict) -> float:
    if moneda == "ARS":
        return monto
    if moneda == "USD":
        return monto * tc.get("blue", 0)
    return monto


def convertir_a_usd(monto: float, moneda: str, tc: dict) -> float:
    if moneda == "USD":
        return monto
    if moneda == "ARS":
        blue = tc.get("blue", 0)
        return monto / blue if blue > 0 else 0
    return monto


# ── Resumen mensual ───────────────────────────────────────────────────────────

async def get_resumen_mensual(year: Optional[int] = None, month: Optional[int] = None) -> dict:
    hoy = date.today()
    year = year or hoy.year
    month = month or hoy.month

    tc = await get_tipo_cambio()

    # Gastos variables del mes (tarjeta, manual)
    gastos = await db.get_gastos_mes(year, month)
    gastos_ars = sum(g["monto"] for g in gastos if g["moneda"] == "ARS")
    gastos_usd = sum(g["monto"] for g in gastos if g["moneda"] == "USD")
    gastos_ars_total = gastos_ars + gastos_usd * tc.get("blue", 0)

    # Ingresos mensuales activos
    ingresos = await db.get_ingresos_activos()
    ingresos_ars = sum(i["monto"] for i in ingresos if i["moneda"] == "ARS")
    ingresos_usd = sum(i["monto"] for i in ingresos if i["moneda"] == "USD")
    ingresos_ars_total = ingresos_ars + ingresos_usd * tc.get("blue", 0)

    # Gastos fijos del presupuesto (Facultad, Psiquiatra, etc.) — se restan del balance
    budget_items = await db.get_budget_items()
    fijos_ars = sum(abs(convertir_a_ars(i["monto"], i["moneda"], tc)) for i in budget_items)

    # Saldo en mano
    saldo_mano_data = await db.get_saldo_mano()

    # Cobros de ONs ese mes — renta y amortización por separado
    last_day = calendar.monthrange(year, month)[1]
    fecha_desde = f"{year:04d}-{month:02d}-01"
    fecha_hasta = f"{year:04d}-{month:02d}-{last_day:02d}"
    cobros = await db.get_cobros_rango(fecha_desde, fecha_hasta)
    cobros_renta_usd = sum(c["renta"] for c in cobros)
    cobros_amort_usd = sum(c["amortizacion"] for c in cobros)

    # Gastos por categoría (solo variables)
    por_categoria = {}
    for g in gastos:
        cat = g.get("categoria") or "Sin categoría"
        monto_ars = convertir_a_ars(g["monto"], g["moneda"], tc)
        por_categoria[cat] = por_categoria.get(cat, 0) + monto_ars

    # Balance real: ingresos - fijos comprometidos - gastos variables
    balance_ars = ingresos_ars_total - fijos_ars - gastos_ars_total

    return {
        "year": year,
        "month": month,
        "gastos_ars": gastos_ars,
        "gastos_usd": gastos_usd,
        "gastos_ars_total": gastos_ars_total,
        "ingresos_ars": ingresos_ars,
        "ingresos_usd": ingresos_usd,
        "ingresos_ars_total": ingresos_ars_total,
        "fijos_ars": fijos_ars,
        "budget_items": budget_items,
        "cobros_on_renta_usd": cobros_renta_usd,
        "cobros_on_amort_usd": cobros_amort_usd,
        "cobros_on_usd": cobros_renta_usd + cobros_amort_usd,
        "cobros_on": cobros,
        "balance_ars": balance_ars,
        "por_categoria": por_categoria,
        "saldo_mano": saldo_mano_data,
        "tc": tc,
        "cantidad_gastos": len(gastos),
    }


# ── Cálculo de balance disponible ─────────────────────────────────────────────

async def calcular_puedo_gastar(monto: float, moneda: str) -> dict:
    """
    ¿Puede gastar `monto` en `moneda`?
    Lógica:
      Ingresos mensuales
      + Saldo en mano
      + Renta de ONs próximos 30 días (disponible)
      - Gastos fijos del presupuesto (Facultad, Psiquiatra, etc.)
      - Gastos variables ya registrados este mes
      = saldo disponible
    Amortización: solo se menciona como última opción con advertencia.
    """
    tc = await get_tipo_cambio()
    hoy = date.today()

    # Ingresos mensuales
    ingresos = await db.get_ingresos_activos()
    ingresos_ars = sum(convertir_a_ars(i["monto"], i["moneda"], tc) for i in ingresos)

    # Gastos fijos del presupuesto (comprometidos, se restan siempre)
    budget_items = await db.get_budget_items()
    fijos_ars = sum(abs(convertir_a_ars(i["monto"], i["moneda"], tc)) for i in budget_items)

    # Saldo en mano
    saldo_mano_data = await db.get_saldo_mano()
    saldo_mano = saldo_mano_data.get("monto", 0)

    # Gastos variables del mes actual
    gastos = await db.get_gastos_mes(hoy.year, hoy.month)
    gastos_ars = sum(convertir_a_ars(g["monto"], g["moneda"], tc) for g in gastos)

    # Cobros ON próximos 30 días — solo renta
    cobros = await db.get_cobros_proximos(dias=30)
    cobros_renta_usd = sum(c["renta"] for c in cobros)
    cobros_amort_usd = sum(c["amortizacion"] for c in cobros)
    cobros_renta_ars = cobros_renta_usd * tc.get("blue", 0)
    cobros_amort_ars = cobros_amort_usd * tc.get("blue", 0)

    # Disponible = ingresos + saldo_mano + renta_ons - fijos - gastos_variables
    saldo_ars = ingresos_ars + saldo_mano + cobros_renta_ars - fijos_ars - gastos_ars

    monto_ars = convertir_a_ars(monto, moneda, tc)
    monto_usd = convertir_a_usd(monto, moneda, tc)

    puede = saldo_ars >= monto_ars
    puede_con_amort = (not puede) and (saldo_ars + cobros_amort_ars >= monto_ars)

    return {
        "puede": puede,
        "puede_con_amort": puede_con_amort,
        "monto_consultado": monto,
        "moneda_consultada": moneda,
        "monto_ars": monto_ars,
        "monto_usd": monto_usd,
        "saldo_disponible_ars": saldo_ars,
        "saldo_disponible_usd": saldo_ars / tc.get("blue", 1) if tc.get("blue") else 0,
        "detalle": {
            "ingresos_mensuales_ars": ingresos_ars,
            "fijos_ars": fijos_ars,
            "saldo_mano_ars": saldo_mano,
            "gastos_variables_mes_ars": gastos_ars,
            "cobros_on_renta_30d_usd": cobros_renta_usd,
            "cobros_on_amort_30d_usd": cobros_amort_usd,
            "cobros_on_renta_30d_ars": cobros_renta_ars,
            "cobros_on_amort_30d_ars": cobros_amort_ars,
        },
        "tc": tc,
        "cobros_on_proximos": cobros,
        "saldo_mano": saldo_mano_data,
    }


# ── Necesidad de ONs para un monto de joda ────────────────────────────────────

async def calcular_necesidad_ons(monto_deseado: float, mes_str: Optional[str] = None) -> dict:
    """
    Calcula si `monto_deseado` ARS puede cubrirse sin tocar ONs,
    o cuánta renta/amortización necesita.
    mes_str: "YYYY-MM" (default: mes actual)
    """
    tc = await get_tipo_cambio()
    hoy = date.today()

    if mes_str:
        try:
            year = int(mes_str[:4])
            month = int(mes_str[5:7])
        except (ValueError, IndexError):
            year, month = hoy.year, hoy.month
    else:
        year, month = hoy.year, hoy.month

    # Sueldo
    ingresos = await db.get_ingresos_activos()
    sueldo_ars = sum(convertir_a_ars(i["monto"], i["moneda"], tc) for i in ingresos)

    # Fijos
    budget_items = await db.get_budget_items()
    fijos_ars = sum(abs(convertir_a_ars(i["monto"], i["moneda"], tc)) for i in budget_items)

    sobrante = sueldo_ars - fijos_ars

    # Saldo en mano
    saldo_mano_data = await db.get_saldo_mano()
    saldo_mano = saldo_mano_data.get("monto", 0)

    disponible_sin_ons = sobrante + saldo_mano
    deficit = monto_deseado - disponible_sin_ons

    # Cobros ONs del mes solicitado
    last_day = calendar.monthrange(year, month)[1]
    fecha_desde = f"{year:04d}-{month:02d}-01"
    fecha_hasta = f"{year:04d}-{month:02d}-{last_day:02d}"
    cobros = await db.get_cobros_rango(fecha_desde, fecha_hasta)
    renta_usd = sum(c["renta"] for c in cobros)
    amort_usd = sum(c["amortizacion"] for c in cobros)
    renta_ars = renta_usd * tc.get("blue", 0)
    amort_ars = amort_usd * tc.get("blue", 0)

    return {
        "monto_deseado": monto_deseado,
        "sueldo_ars": sueldo_ars,
        "fijos_ars": fijos_ars,
        "sobrante_ars": sobrante,
        "saldo_mano_ars": saldo_mano,
        "disponible_sin_ons": disponible_sin_ons,
        "deficit_ars": deficit,
        "necesita_ons": deficit > 0,
        "cobros_on_mes": {
            "mes": f"{year:04d}-{month:02d}",
            "renta_usd": renta_usd,
            "amort_usd": amort_usd,
            "renta_ars": renta_ars,
            "amort_ars": amort_ars,
            "detalle": cobros,
        },
        "tc": tc,
        "saldo_mano": saldo_mano_data,
    }


# ── Joda status ──────────────────────────────────────────────────────────────

async def get_joda_status() -> dict:
    """Estado actual del presupuesto de Joda."""
    from datetime import timedelta
    salary_day = await db.get_salary_day()
    budget = await db.get_joda_budget()
    fecha_desde, fecha_hasta = db.get_joda_period(salary_day)
    spent = await db.get_joda_spent(fecha_desde, fecha_hasta)

    remaining = budget - spent
    pct_used = (spent / budget * 100) if budget > 0 else 0

    today = date.today()
    day = salary_day or 1

    def next_reset(ref: date) -> date:
        max_day = calendar.monthrange(ref.year, ref.month)[1]
        reset_this_month = date(ref.year, ref.month, min(day, max_day))
        if reset_this_month > ref:
            return reset_this_month
        if ref.month == 12:
            nm_year, nm_month = ref.year + 1, 1
        else:
            nm_year, nm_month = ref.year, ref.month + 1
        return date(nm_year, nm_month, min(day, calendar.monthrange(nm_year, nm_month)[1]))

    reset_date = next_reset(today)
    days_left = (reset_date - today).days

    return {
        "budget": budget,
        "spent": spent,
        "remaining": remaining,
        "pct_used": round(pct_used, 1),
        "days_left": days_left,
        "reset_date": reset_date.isoformat(),
        "period_from": fecha_desde,
        "period_to": fecha_hasta,
        "over_budget": remaining < 0,
        "low_budget": budget > 0 and pct_used >= 80,
    }


# ── Proyección de cobros ON ───────────────────────────────────────────────────

async def get_proyeccion_cobros(dias: int = 90) -> dict:
    cobros = await db.get_cobros_proximos(dias=dias)
    tc = await get_tipo_cambio()

    total_renta_usd = sum(c["renta"] for c in cobros)
    total_amort_usd = sum(c["amortizacion"] for c in cobros)
    total_usd = total_renta_usd + total_amort_usd

    por_mes = {}
    for c in cobros:
        mes = c["fecha"][:7]
        if mes not in por_mes:
            por_mes[mes] = {"renta_usd": 0.0, "amort_usd": 0.0}
        por_mes[mes]["renta_usd"] += c["renta"]
        por_mes[mes]["amort_usd"] += c["amortizacion"]

    return {
        "dias": dias,
        "cobros": cobros,
        "total_renta_usd": total_renta_usd,
        "total_amort_usd": total_amort_usd,
        "total_usd": total_usd,
        "total_ars": total_usd * tc.get("blue", 0),
        "por_mes": por_mes,
        "tc": tc,
    }
