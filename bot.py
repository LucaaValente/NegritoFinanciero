"""
Entry point del bot de Telegram.
Inicializa DB, importa Excel si existe, arranca scheduler y handlers.
"""
import calendar
import logging
import os
from datetime import date
from functools import wraps

from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    Application,
    ApplicationBuilder,
    CommandHandler,
    MessageHandler,
    CallbackQueryHandler,
    ContextTypes,
    filters,
)

import database as db
import excel_exporter
import financial_engine as fe
import intent_handler as ih
import on_importer
import scheduler as sched_module
from config import (
    TELEGRAM_TOKEN,
    TELEGRAM_USER_ID,
    EXCEL_PATH,
    validate_config,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)


# ── Guard: solo el owner puede usar el bot ────────────────────────────────────

def only_owner(func):
    @wraps(func)
    async def wrapper(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
        user_id = update.effective_user.id if update.effective_user else 0
        if user_id != TELEGRAM_USER_ID:
            logger.warning("Acceso denegado a user_id=%s", user_id)
            if update.message:
                await update.message.reply_text("No tenés acceso a este bot.")
            return
        return await func(update, ctx)
    return wrapper


# ── Keyboard helpers ──────────────────────────────────────────────────────────

def main_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("💵 Tipo de cambio", callback_data="tc"),
            InlineKeyboardButton("📊 Resumen mes", callback_data="resumen"),
        ],
        [
            InlineKeyboardButton("📅 Cobros ONs", callback_data="cobros"),
            InlineKeyboardButton("💸 Últimos gastos", callback_data="gastos"),
        ],
        [
            InlineKeyboardButton("📋 Presupuesto", callback_data="presupuesto"),
            InlineKeyboardButton("📥 Exportar Excel", callback_data="export"),
        ],
    ])


def confirm_gasto_keyboard(gasto_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[
        InlineKeyboardButton("✅ Joda", callback_data=f"gasto_confirm:{gasto_id}:joda"),
        InlineKeyboardButton("📋 Gasto fijo", callback_data=f"gasto_confirm:{gasto_id}:fijo"),
        InlineKeyboardButton("❌ Ignorar", callback_data=f"gasto_confirm:{gasto_id}:ignorar"),
    ]])


# ── Context Builder ───────────────────────────────────────────────────────────

async def context_builder(datos_requeridos: list, parametros: dict) -> dict:
    """
    Carga los datos financieros necesarios para ANALISIS_FINANCIERO.
    Siempre carga tc y saldo_mano (set mínimo garantizado).
    """
    context = {}

    # Set mínimo garantizado
    context["tc"] = await fe.get_tipo_cambio()
    context["saldo_mano"] = await db.get_saldo_mano()

    # Periodo para cobros de ONs
    periodo = parametros.get("periodo") or date.today().strftime("%Y-%m")
    try:
        year = int(periodo[:4])
        month = int(periodo[5:7])
    except (ValueError, IndexError):
        hoy = date.today()
        year, month = hoy.year, hoy.month

    for dato in datos_requeridos:

        if dato == "sueldo":
            context["sueldo"] = await db.get_ingresos_activos()

        elif dato == "gastos_fijos":
            context["gastos_fijos"] = await db.get_budget_items()

        elif dato == "cobros_on_mes":
            last_day = calendar.monthrange(year, month)[1]
            fecha_desde = f"{year:04d}-{month:02d}-01"
            fecha_hasta = f"{year:04d}-{month:02d}-{last_day:02d}"
            cobros = await db.get_cobros_rango(fecha_desde, fecha_hasta)
            renta_usd = sum(c["renta"] for c in cobros)
            amort_usd = sum(c["amortizacion"] for c in cobros)
            context["cobros_on_mes"] = {
                "mes": periodo,
                "renta_usd": renta_usd,
                "amort_usd": amort_usd,
                "renta_ars": renta_usd * context["tc"].get("blue", 0),
                "amort_ars": amort_usd * context["tc"].get("blue", 0),
                "detalle": cobros,
            }

        elif dato == "cobros_on_proximo":
            cobros = await db.get_cobros_proximos(dias=30)
            renta_usd = sum(c["renta"] for c in cobros)
            amort_usd = sum(c["amortizacion"] for c in cobros)
            # Agrupar por mes
            por_mes = {}
            for c in cobros:
                mes = c["fecha"][:7]
                if mes not in por_mes:
                    por_mes[mes] = {"renta_usd": 0.0, "amort_usd": 0.0}
                por_mes[mes]["renta_usd"] += c["renta"]
                por_mes[mes]["amort_usd"] += c["amortizacion"]
            context["cobros_on_proximo"] = {
                "renta_usd": renta_usd,
                "amort_usd": amort_usd,
                "renta_ars": renta_usd * context["tc"].get("blue", 0),
                "detalle": cobros,
                "por_mes": por_mes,
            }

        elif dato == "joda_status":
            context["joda_status"] = await fe.get_joda_status()

        elif dato == "gastos_tarjeta_mes":
            hoy = date.today()
            context["gastos_tarjeta_mes"] = await db.get_gastos_mes(
                hoy.year, hoy.month, fuente="gmail_santander"
            )

        elif dato == "resumen_mes":
            context["resumen_mes"] = await fe.get_resumen_mensual(year, month)

        elif dato == "cobros_on_mes_siguiente":
            if month == 12:
                next_year, next_month = year + 1, 1
            else:
                next_year, next_month = year, month + 1
            last_day_next = calendar.monthrange(next_year, next_month)[1]
            fecha_desde_next = f"{next_year:04d}-{next_month:02d}-01"
            fecha_hasta_next = f"{next_year:04d}-{next_month:02d}-{last_day_next:02d}"
            cobros_next = await db.get_cobros_rango(fecha_desde_next, fecha_hasta_next)
            renta_next = sum(c["renta"] for c in cobros_next)
            amort_next = sum(c["amortizacion"] for c in cobros_next)
            context["cobros_on_mes_siguiente"] = {
                "mes": f"{next_year:04d}-{next_month:02d}",
                "renta_usd": renta_next,
                "amort_usd": amort_next,
                "renta_ars": renta_next * context["tc"].get("blue", 0),
                "amort_ars": amort_next * context["tc"].get("blue", 0),
                "detalle": cobros_next,
            }

        elif dato == "gastos_recientes":
            context["gastos_recientes"] = await db.get_gastos_recientes(10)

    # Preservar pregunta y parámetros para el prompt de formato
    context["pregunta_original"] = parametros.get("pregunta_original", "")
    context["parametros"] = parametros

    # ── Aplicar overrides para hipotéticos ──
    overrides = parametros.get("overrides") or {}
    if "saldo_mano" in overrides:
        context["saldo_mano"] = {"monto": overrides["saldo_mano"], "updated_at": "simulación"}

    # ── Pre-cálculos ──
    calc = {}
    if "sueldo" in context:
        calc["sueldo_ars"] = sum(
            i["monto"] for i in context["sueldo"] if i["moneda"] == "ARS" and i["monto"] > 0
        )
    if "gastos_fijos" in context:
        calc["fijos_ars"] = sum(abs(f["monto"]) for f in context["gastos_fijos"])
    if "sueldo_ars" in calc and "fijos_ars" in calc:
        calc["sobrante_ars"] = calc["sueldo_ars"] - calc["fijos_ars"]

    sm = context.get("saldo_mano", {})
    calc["saldo_mano_ars"] = sm.get("monto", 0)

    if "sobrante_ars" in calc:
        calc["disponible_sin_ons"] = calc["sobrante_ars"] + calc["saldo_mano_ars"]

    if "cobros_on_mes" in context:
        calc["renta_mes_ars"] = context["cobros_on_mes"]["renta_ars"]
        calc["disponible_con_renta"] = calc.get("disponible_sin_ons", 0) + calc["renta_mes_ars"]

    if "cobros_on_proximo" in context:
        calc["renta_prox_ars"] = context["cobros_on_proximo"]["renta_ars"]
        calc["disponible_con_renta_prox"] = calc.get("disponible_sin_ons", 0) + calc["renta_prox_ars"]

    if "cobros_on_mes_siguiente" in context:
        calc["renta_mes_sig_ars"] = context["cobros_on_mes_siguiente"]["renta_ars"]
        calc["mes_siguiente"] = context["cobros_on_mes_siguiente"]["mes"]
        calc["mes_sig_tiene_renta"] = context["cobros_on_mes_siguiente"]["renta_usd"] > 0

    # Monto pedido con conversión de moneda
    monto_pedido = parametros.get("monto_pedido")
    moneda_pedido = parametros.get("moneda_pedido", "ARS")
    if monto_pedido and "disponible_sin_ons" in calc:
        if moneda_pedido == "USD":
            monto_pedido_ars = monto_pedido * context["tc"].get("blue", 0)
        else:
            monto_pedido_ars = monto_pedido
        calc["monto_pedido"] = monto_pedido
        calc["moneda_pedido"] = moneda_pedido
        calc["monto_pedido_ars"] = monto_pedido_ars
        calc["alcanza_sin_ons"] = calc["disponible_sin_ons"] >= monto_pedido_ars
        calc["alcanza_con_renta"] = (
            calc.get("disponible_con_renta", calc.get("disponible_con_renta_prox", 0))
            >= monto_pedido_ars
        )
        if not calc["alcanza_sin_ons"]:
            calc["deficit"] = monto_pedido_ars - calc["disponible_sin_ons"]

    monto_joda = parametros.get("monto_joda")
    if monto_joda and "disponible_sin_ons" in calc:
        calc["monto_joda"] = monto_joda
        calc["joda_alcanza_sin_ons"] = calc["disponible_sin_ons"] >= monto_joda
        if not calc["joda_alcanza_sin_ons"]:
            calc["joda_deficit"] = monto_joda - calc["disponible_sin_ons"]

    context["_calc"] = calc

    return context


# ── Handlers de comandos ──────────────────────────────────────────────────────

@only_owner
async def cmd_start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    texto = (
        "Hola! Soy tu bot financiero personal.\n\n"
        "Podés hablarme en lenguaje natural o usar los botones de abajo.\n\n"
        "Ejemplos:\n"
        "• _¿Necesito usar ONs para tener 200k de joda en mayo?_\n"
        "• _¿Cómo vengo financieramente este mes?_\n"
        "• _Gasté $15.000 en el super_\n"
        "• _Tengo 80k en mano_\n"
    )
    await update.message.reply_text(
        texto, parse_mode="Markdown", reply_markup=main_keyboard()
    )


@only_owner
async def cmd_puedo(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """/puedo <monto> [ARS|USD]"""
    args = ctx.args
    if not args:
        await update.message.reply_text("Uso: `/puedo <monto> [ARS|USD]`", parse_mode="Markdown")
        return
    try:
        monto = float(args[0].replace(",", "."))
    except ValueError:
        await update.message.reply_text("El monto no es válido.")
        return
    moneda = "ARS"
    if len(args) > 1 and args[1].upper() in ("USD", "DOLARES", "DÓLARES"):
        moneda = "USD"
    parametros = {
        "pregunta_original": f"¿puedo gastar {monto:,.0f} {moneda}?",
        "monto_pedido": monto,
        "moneda_pedido": moneda,
    }
    datos_req = ["sueldo", "gastos_fijos", "cobros_on_proximo", "cobros_on_mes_siguiente"]
    data = await context_builder(datos_req, parametros)
    history = await db.get_recent_history(limit=6)
    respuesta = await ih.format_response("ANALISIS_FINANCIERO", data, history=history)
    await db.insert_chat_message("assistant", respuesta)
    await update.message.reply_text(respuesta, parse_mode="Markdown")


@only_owner
async def cmd_tc(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    tc = await fe.get_tipo_cambio()
    history = await db.get_recent_history(limit=6)
    respuesta = await ih.format_response("CONSULTA_TC", {"tc": tc}, history=history)
    await db.insert_chat_message("assistant", respuesta)
    await update.message.reply_text(respuesta, parse_mode="Markdown")


@only_owner
async def cmd_cobros(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    args = ctx.args
    dias = 90
    if args:
        try:
            dias = int(args[0])
        except ValueError:
            pass
    parametros = {
        "pregunta_original": f"cobros de ONs próximos {dias} días",
    }
    datos_req = ["cobros_on_proximo", "cobros_on_mes_siguiente"]
    data = await context_builder(datos_req, parametros)
    history = await db.get_recent_history(limit=6)
    respuesta = await ih.format_response("ANALISIS_FINANCIERO", data, history=history)
    await db.insert_chat_message("assistant", respuesta)
    await update.message.reply_text(respuesta, parse_mode="Markdown")


@only_owner
async def cmd_resumen(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    hoy = date.today()
    parametros = {
        "pregunta_original": f"resumen financiero {hoy.month:02d}/{hoy.year}",
        "periodo": hoy.strftime("%Y-%m"),
    }
    datos_req = ["sueldo", "gastos_fijos", "resumen_mes", "joda_status", "cobros_on_mes_siguiente"]
    data = await context_builder(datos_req, parametros)
    history = await db.get_recent_history(limit=6)
    respuesta = await ih.format_response("ANALISIS_FINANCIERO", data, history=history)
    await db.insert_chat_message("assistant", respuesta)
    await update.message.reply_text(respuesta, parse_mode="Markdown")


@only_owner
async def cmd_gastos(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    parametros = {"pregunta_original": "últimos gastos registrados"}
    datos_req = ["gastos_recientes"]
    data = await context_builder(datos_req, parametros)
    history = await db.get_recent_history(limit=6)
    respuesta = await ih.format_response("ANALISIS_FINANCIERO", data, history=history)
    await db.insert_chat_message("assistant", respuesta)
    await update.message.reply_text(respuesta, parse_mode="Markdown")


@only_owner
async def cmd_ingresos(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    parametros = {"pregunta_original": "ingresos configurados"}
    datos_req = ["sueldo"]
    data = await context_builder(datos_req, parametros)
    history = await db.get_recent_history(limit=6)
    respuesta = await ih.format_response("ANALISIS_FINANCIERO", data, history=history)
    await db.insert_chat_message("assistant", respuesta)
    await update.message.reply_text(respuesta, parse_mode="Markdown")


@only_owner
async def cmd_presupuesto(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    parametros = {"pregunta_original": "presupuesto mensual fijo"}
    datos_req = ["gastos_fijos", "sueldo", "cobros_on_mes_siguiente"]
    data = await context_builder(datos_req, parametros)
    history = await db.get_recent_history(limit=6)
    respuesta = await ih.format_response("ANALISIS_FINANCIERO", data, history=history)
    await db.insert_chat_message("assistant", respuesta)
    await update.message.reply_text(respuesta, parse_mode="Markdown")


@only_owner
async def cmd_export(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("Generando Excel...")
    try:
        file_path = await excel_exporter.export_workbook()
        with open(file_path, "rb") as f:
            await update.message.reply_document(
                document=f,
                filename=f"finbot_{date.today().isoformat()}.xlsx",
                caption="Excel actualizado con todos tus datos.",
            )
        os.remove(file_path)
    except Exception as exc:
        logger.error("Error en cmd_export: %s", exc)
        await update.message.reply_text("Error generando el Excel. Revisá los logs.")


@only_owner
async def cmd_help(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    tc = await fe.get_tipo_cambio()
    saldo_mano = await db.get_saldo_mano()
    data = {
        "tc": tc,
        "saldo_mano": saldo_mano,
        "pregunta_original": "ayuda — qué puedo hacer con este bot",
        "parametros": {},
    }
    history = await db.get_recent_history(limit=6)
    respuesta = await ih.format_response("ANALISIS_FINANCIERO", data, history=history)
    await db.insert_chat_message("assistant", respuesta)
    await update.message.reply_text(
        respuesta, parse_mode="Markdown", reply_markup=main_keyboard()
    )


# ── Handler conversacional (texto libre) ─────────────────────────────────────

@only_owner
async def handle_message(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    texto = update.message.text.strip()
    if not texto:
        return

    await ctx.bot.send_chat_action(
        chat_id=update.effective_chat.id, action="typing"
    )

    history = await db.get_recent_history(limit=10)
    await db.insert_chat_message("user", texto)

    parsed = await ih.parse_intent(texto, history=history)
    intent = parsed["intent"]
    entities = parsed.get("entities", {})
    datos_req = parsed.get("datos_requeridos", [])
    parametros = parsed.get("parametros", {})

    # Asegurar que pregunta_original siempre esté en parametros
    if not parametros.get("pregunta_original"):
        parametros["pregunta_original"] = texto

    data = {}
    respuesta = ""

    # ── CONSULTA_TC ───────────────────────────────────────────────────────────
    if intent == "CONSULTA_TC":
        data["tc"] = await fe.get_tipo_cambio()
        respuesta = await ih.format_response("CONSULTA_TC", data, history=history)

    # ── GASTO_MANUAL ─────────────────────────────────────────────────────────
    elif intent == "GASTO_MANUAL":
        monto = float(entities.get("monto", 0))
        moneda = entities.get("moneda", "ARS")
        comercio = entities.get("comercio", "")
        categoria = entities.get("categoria", "")
        fecha = entities.get("fecha") or date.today().isoformat()

        if monto <= 0:
            await update.message.reply_text(
                "No pude detectar el monto. Decime algo como 'gasté $15.000 en el super'."
            )
            return

        await db.insert_gasto(fecha, monto, moneda, comercio, categoria, fuente="manual")
        data = {
            "monto": monto,
            "moneda": moneda,
            "comercio": comercio,
            "categoria": categoria,
            "fecha": fecha,
            "joda_status": await fe.get_joda_status(),
        }
        respuesta = await ih.format_response("GASTO_MANUAL", data, history=history)

    # ── MODIFICAR_CONFIG ──────────────────────────────────────────────────────
    elif intent == "MODIFICAR_CONFIG":
        tipo = entities.get("tipo", "")
        monto = float(entities.get("monto", 0))
        moneda = entities.get("moneda", "ARS")
        concepto = entities.get("concepto") or ""

        if tipo == "saldo_mano" and monto >= 0:
            await db.set_saldo_mano(monto)
            data = {"tipo": "saldo_mano", "monto": monto, "moneda": moneda, "ok": True}

        elif tipo == "joda_budget" and monto > 0:
            await db.upsert_budget_item("Joda", monto, moneda)
            data = {"tipo": "joda_budget", "monto": monto, "moneda": moneda, "ok": True}

        elif tipo == "sueldo" and monto > 0:
            ok = await db.update_ingreso_concepto("sueldo", monto, moneda)
            if not ok:
                # Si no existe, crearlo
                await db.insert_ingreso("Sueldo", monto, moneda, dia_cobro=1)
            data = {"tipo": "sueldo", "monto": monto, "moneda": moneda, "ok": True}

        elif tipo == "presupuesto_item" and concepto and monto > 0:
            await db.upsert_budget_item(concepto, monto, moneda)
            data = {
                "tipo": "presupuesto_item",
                "concepto": concepto,
                "monto": monto,
                "moneda": moneda,
                "ok": True,
            }

        else:
            await update.message.reply_text(
                "No entendí qué querés modificar. Intentá:\n"
                "• _Tengo 80k en mano_\n"
                "• _Cambiá joda a 200k_\n"
                "• _Mi sueldo ahora es 950k_\n"
                "• _Cambiá Facultad a 350k_",
                parse_mode="Markdown",
            )
            return

        respuesta = await ih.format_response("MODIFICAR_CONFIG", data, history=history)

    # ── EXPORT ────────────────────────────────────────────────────────────────
    elif intent == "EXPORT":
        await update.message.reply_text("Generando el Excel, un momento...")
        try:
            file_path = await excel_exporter.export_workbook()
            with open(file_path, "rb") as f:
                await update.message.reply_document(
                    document=f,
                    filename=f"finbot_{date.today().isoformat()}.xlsx",
                    caption="Excel actualizado con todos tus datos.",
                )
            os.remove(file_path)
        except Exception as exc:
            logger.error("Error exportando Excel: %s", exc)
            await update.message.reply_text("No pude generar el Excel. Revisá los logs.")
        return  # No hay respuesta GPT para EXPORT

    # ── REFRESH_ONS ───────────────────────────────────────────────────────────
    elif intent == "REFRESH_ONS":
        await update.message.reply_text(
            "Mandame el archivo Excel (.xlsx) y lo importo."
        )
        return

    # ── ANALISIS_FINANCIERO ───────────────────────────────────────────────────
    else:  # ANALISIS_FINANCIERO (default)
        data = await context_builder(datos_req, parametros)
        respuesta = await ih.format_response("ANALISIS_FINANCIERO", data, history=history)

    await db.insert_chat_message("assistant", respuesta)
    await update.message.reply_text(respuesta, parse_mode="Markdown")


# ── Handler de documentos (Excel de ONs) ─────────────────────────────────────

@only_owner
async def handle_document(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    doc = update.message.document
    if not doc:
        return

    nombre = doc.file_name or ""
    if not nombre.endswith((".xlsx", ".xls")):
        await update.message.reply_text("Solo acepto archivos Excel (.xlsx).")
        return

    await update.message.reply_text("Recibido, importando ONs...")
    file = await doc.get_file()
    tmp_path = f"/tmp/ons_upload_{update.effective_user.id}.xlsx"
    await file.download_to_drive(tmp_path)

    result = await on_importer.importar_excel(tmp_path)

    if result["ok"]:
        filas = result.get("filas", 0)
        tickers = result.get("tickers", [])
        msg = (
            f"✅ Excel de ONs importado correctamente.\n"
            f"• {filas} filas importadas\n"
            f"• Tickers: {', '.join(tickers) if tickers else 'ninguno'}"
        )
    else:
        error = result.get("error", "error desconocido")
        msg = f"❌ Error importando el Excel: {error}"

    await update.message.reply_text(msg)

    try:
        os.remove(tmp_path)
    except OSError:
        pass


# ── Callback query handler (inline keyboards) ─────────────────────────────────

@only_owner
async def handle_callback(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    data_key = query.data

    await ctx.bot.send_chat_action(
        chat_id=query.message.chat_id, action="typing"
    )

    # ── Confirmación de gastos Gmail ──────────────────────────────────────────
    if data_key.startswith("gasto_confirm:"):
        parts = data_key.split(":")
        if len(parts) != 3:
            await query.edit_message_text("Acción no válida.")
            return

        try:
            gasto_id = int(parts[1])
        except ValueError:
            await query.edit_message_text("ID de gasto inválido.")
            return

        accion = parts[2]  # "joda", "fijo", "ignorar"

        if accion == "ignorar":
            await db.discard_gasto_pendiente(gasto_id)
            texto_original = query.message.text or ""
            await query.edit_message_text(
                texto_original + "\n\n❌ _Ignorado_",
                parse_mode="Markdown",
            )
            return

        categoria = "Joda" if accion == "joda" else "Fijo"
        ok = await db.confirm_gasto_pendiente(gasto_id, categoria)

        if not ok:
            await query.edit_message_text("No encontré ese gasto pendiente (quizás ya fue procesado).")
            return

        texto_original = query.message.text or ""
        suffix = f"\n\n✅ Confirmado como *{categoria}*"

        if categoria == "Joda":
            js = await fe.get_joda_status()
            if js["over_budget"]:
                suffix += f"\n🚫 Joda: te pasaste ${abs(js['remaining']):,.0f}"
            elif js["low_budget"]:
                suffix += (
                    f"\n⚠️ Joda: quedan ${js['remaining']:,.0f} "
                    f"({100 - js['pct_used']:.0f}%) — {js['days_left']} días para reset"
                )
            else:
                suffix += f"\n✅ Joda: quedan ${js['remaining']:,.0f} ({100 - js['pct_used']:.0f}%)"

        await query.edit_message_text(
            texto_original + suffix, parse_mode="Markdown"
        )
        return

    # ── Botones del menú principal ────────────────────────────────────────────
    history = await db.get_recent_history(limit=6)

    if data_key == "tc":
        tc = await fe.get_tipo_cambio()
        respuesta = await ih.format_response("CONSULTA_TC", {"tc": tc}, history=history)

    elif data_key == "resumen":
        hoy = date.today()
        resumen = await fe.get_resumen_mensual(hoy.year, hoy.month)
        saldo_mano = await db.get_saldo_mano()
        data = {
            "tc": resumen.get("tc", {}),
            "saldo_mano": saldo_mano,
            "resumen_mes": resumen,
            "joda_status": await fe.get_joda_status(),
            "pregunta_original": f"resumen financiero {hoy.month:02d}/{hoy.year}",
            "parametros": {},
        }
        respuesta = await ih.format_response("ANALISIS_FINANCIERO", data, history=history)

    elif data_key == "cobros":
        tc = await fe.get_tipo_cambio()
        saldo_mano = await db.get_saldo_mano()
        cobros = await db.get_cobros_proximos(dias=90)
        renta_usd = sum(c["renta"] for c in cobros)
        amort_usd = sum(c["amortizacion"] for c in cobros)
        por_mes = {}
        for c in cobros:
            mes = c["fecha"][:7]
            if mes not in por_mes:
                por_mes[mes] = {"renta_usd": 0.0, "amort_usd": 0.0}
            por_mes[mes]["renta_usd"] += c["renta"]
            por_mes[mes]["amort_usd"] += c["amortizacion"]
        data = {
            "tc": tc,
            "saldo_mano": saldo_mano,
            "cobros_on_proximo": {
                "renta_usd": renta_usd,
                "amort_usd": amort_usd,
                "renta_ars": renta_usd * tc.get("blue", 0),
                "detalle": cobros,
                "por_mes": por_mes,
            },
            "pregunta_original": "cobros de ONs próximos 90 días",
            "parametros": {},
        }
        respuesta = await ih.format_response("ANALISIS_FINANCIERO", data, history=history)

    elif data_key == "gastos":
        gastos = await db.get_gastos_recientes(10)
        tc = await fe.get_tipo_cambio()
        saldo_mano = await db.get_saldo_mano()
        data = {
            "tc": tc,
            "saldo_mano": saldo_mano,
            "gastos_recientes": gastos,
            "pregunta_original": "últimos gastos registrados",
            "parametros": {},
        }
        respuesta = await ih.format_response("ANALISIS_FINANCIERO", data, history=history)

    elif data_key == "presupuesto":
        items = await db.get_budget_items()
        ingresos = await db.get_ingresos_activos()
        tc = await fe.get_tipo_cambio()
        saldo_mano = await db.get_saldo_mano()
        data = {
            "tc": tc,
            "saldo_mano": saldo_mano,
            "gastos_fijos": items,
            "sueldo": ingresos,
            "pregunta_original": "presupuesto mensual fijo",
            "parametros": {},
        }
        respuesta = await ih.format_response("ANALISIS_FINANCIERO", data, history=history)

    elif data_key == "export":
        await query.edit_message_text("Generando Excel...")
        try:
            file_path = await excel_exporter.export_workbook()
            with open(file_path, "rb") as f:
                await ctx.bot.send_document(
                    chat_id=query.message.chat_id,
                    document=f,
                    filename=f"finbot_{date.today().isoformat()}.xlsx",
                    caption="Excel actualizado con todos tus datos.",
                )
            os.remove(file_path)
        except Exception as exc:
            logger.error("Error exportando Excel desde callback: %s", exc)
            await ctx.bot.send_message(
                chat_id=query.message.chat_id,
                text="Error generando el Excel.",
            )
        return

    else:
        respuesta = "Acción no reconocida."

    await db.insert_chat_message("assistant", respuesta)
    await query.edit_message_text(
        respuesta, parse_mode="Markdown", reply_markup=main_keyboard()
    )


# ── Startup / Shutdown ────────────────────────────────────────────────────────

async def on_startup(app: Application) -> None:
    await db.init_db()
    await db.cleanup_old_history()
    logger.info("DB inicializada")

    if os.path.exists(EXCEL_PATH):
        result = await on_importer.importar_excel(EXCEL_PATH)
        if result["ok"]:
            logger.info("Excel ONs importado: %d filas", result["filas"])
        else:
            logger.warning("Error importando Excel: %s", result.get("error"))

    try:
        await fe.fetch_tipo_cambio()
    except Exception as exc:
        logger.warning("No se pudo actualizar TC al arrancar: %s", exc)

    scheduler = sched_module.create_scheduler(app.bot)
    scheduler.start()
    app.bot_data["scheduler"] = scheduler
    logger.info("Scheduler iniciado")

    try:
        await app.bot.send_message(
            chat_id=TELEGRAM_USER_ID,
            text="Bot iniciado correctamente.",
        )
    except Exception:
        pass


async def on_shutdown(app: Application) -> None:
    scheduler = app.bot_data.get("scheduler")
    if scheduler and scheduler.running:
        scheduler.shutdown(wait=False)
        logger.info("Scheduler detenido")


# ── Main ──────────────────────────────────────────────────────────────────────

def main():
    validate_config()

    app = (
        ApplicationBuilder()
        .token(TELEGRAM_TOKEN)
        .post_init(on_startup)
        .post_shutdown(on_shutdown)
        .build()
    )

    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("help", cmd_help))
    app.add_handler(CommandHandler("puedo", cmd_puedo))
    app.add_handler(CommandHandler("tc", cmd_tc))
    app.add_handler(CommandHandler("cobros", cmd_cobros))
    app.add_handler(CommandHandler("resumen", cmd_resumen))
    app.add_handler(CommandHandler("gastos", cmd_gastos))
    app.add_handler(CommandHandler("ingresos", cmd_ingresos))
    app.add_handler(CommandHandler("presupuesto", cmd_presupuesto))
    app.add_handler(CommandHandler("export", cmd_export))

    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))
    app.add_handler(MessageHandler(filters.Document.ALL, handle_document))
    app.add_handler(CallbackQueryHandler(handle_callback))

    logger.info("Bot arrancando...")
    app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()
