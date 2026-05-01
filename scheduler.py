"""
APScheduler jobs: Gmail polling, TC update, alertas de cobros ON.
Se integra con la misma event loop del bot (AsyncIOScheduler).
"""
import logging
from telegram import Bot, InlineKeyboardButton, InlineKeyboardMarkup

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.interval import IntervalTrigger
from apscheduler.triggers.cron import CronTrigger

import financial_engine as fe
import gmail_poller
from config import (
    TELEGRAM_USER_ID,
    GMAIL_POLL_MINUTES,
    TC_UPDATE_MINUTES,
    ALERTA_COBRO_DIAS_ANTES,
)
import database as db

logger = logging.getLogger(__name__)


def _confirm_keyboard(gasto_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[
        InlineKeyboardButton("✅ Joda", callback_data=f"gasto_confirm:{gasto_id}:joda"),
        InlineKeyboardButton("📋 Gasto fijo", callback_data=f"gasto_confirm:{gasto_id}:fijo"),
        InlineKeyboardButton("❌ Ignorar", callback_data=f"gasto_confirm:{gasto_id}:ignorar"),
    ]])


def _fmt_monto(monto: float, moneda: str) -> str:
    if moneda == "ARS":
        return f"${monto:,.0f}".replace(",", ".")
    return f"U$S{monto:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


async def job_poll_gmail(bot: Bot) -> None:
    try:
        result = await gmail_poller.poll_gmail()
        compras = result.get("compras", [])
        if not compras:
            return

        for compra in compras:
            gasto_id = compra["id"]
            monto = compra["monto"]
            moneda = compra["moneda"]
            comercio = compra.get("comercio") or "comercio desconocido"
            monto_str = _fmt_monto(monto, moneda)

            msg = (
                f"📧 Compra detectada: *{monto_str}* en {comercio}\n"
                f"_¿A qué categoría pertenece?_"
            )
            await bot.send_message(
                chat_id=TELEGRAM_USER_ID,
                text=msg,
                parse_mode="Markdown",
                reply_markup=_confirm_keyboard(gasto_id),
            )

    except Exception as exc:
        logger.error("Error en job_poll_gmail: %s", exc)


async def job_update_tc() -> None:
    try:
        tc = await fe.fetch_tipo_cambio()
        logger.info("TC actualizado por scheduler: blue=%s", tc.get("blue"))
    except Exception as exc:
        logger.error("Error en job_update_tc: %s", exc)


async def job_cleanup_history() -> None:
    try:
        await db.cleanup_old_history()
    except Exception as exc:
        logger.error("Error en job_cleanup_history: %s", exc)


async def job_alertas_cobros(bot: Bot) -> None:
    try:
        cobros = await db.get_cobros_alertas(dias_antes=ALERTA_COBRO_DIAS_ANTES)
        if not cobros:
            return
        lines = "\n".join(
            f"• *{c['ticker']}*: U$S{c['total']:,.2f} el {c['fecha']}"
            for c in cobros
        )
        msg = (
            f"⚠️ *Alerta de cobros ON* — en {ALERTA_COBRO_DIAS_ANTES} días:\n\n"
            f"{lines}"
        )
        await bot.send_message(
            chat_id=TELEGRAM_USER_ID,
            text=msg,
            parse_mode="Markdown",
        )
    except Exception as exc:
        logger.error("Error en job_alertas_cobros: %s", exc)


def create_scheduler(bot: Bot) -> AsyncIOScheduler:
    scheduler = AsyncIOScheduler()

    scheduler.add_job(
        job_poll_gmail,
        trigger=IntervalTrigger(minutes=GMAIL_POLL_MINUTES),
        kwargs={"bot": bot},
        id="gmail_poll",
        name="Gmail Santander polling",
        replace_existing=True,
        misfire_grace_time=60,
    )

    scheduler.add_job(
        job_update_tc,
        trigger=IntervalTrigger(minutes=TC_UPDATE_MINUTES),
        id="tc_update",
        name="Actualizar tipo de cambio",
        replace_existing=True,
        misfire_grace_time=120,
    )

    scheduler.add_job(
        job_alertas_cobros,
        trigger=CronTrigger(hour=9, minute=0),
        kwargs={"bot": bot},
        id="alertas_cobros",
        name="Alertas cobros ON",
        replace_existing=True,
        misfire_grace_time=300,
    )

    scheduler.add_job(
        job_cleanup_history,
        trigger=CronTrigger(hour=3, minute=0),
        id="cleanup_history",
        name="Limpieza chat history",
        replace_existing=True,
        misfire_grace_time=600,
    )

    return scheduler
