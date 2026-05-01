"""
Gmail API polling + parser de emails de Santander.
Detecta gastos en sujetos como:
  "Pagaste $15.200,00 en MERCADOPAGO"
  "Pagaste U$S200,00 en AMAZON"

Las compras detectadas se guardan en gastos_pendientes (sin categoría) y
se envían al usuario con botones de confirmación [✅ Joda] [📋 Gasto fijo] [❌ Ignorar].

Requiere:
  - gmail_credentials.json (OAuth2 client secret de Google Cloud Console)
  - gmail_token.json (se genera en el primer run interactivo)
"""
import logging
import re
from datetime import datetime, timezone
from typing import Optional

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build

import database as db
from config import GMAIL_CREDENTIALS_FILE, GMAIL_TOKEN_FILE, SANTANDER_FROM

logger = logging.getLogger(__name__)

SCOPES = ["https://www.googleapis.com/auth/gmail.readonly"]

RE_ARS = re.compile(r"Pagaste\s+\$([0-9.,]+)", re.IGNORECASE)
RE_USD = re.compile(r"Pagaste\s+U\$S([0-9.,]+)", re.IGNORECASE)
RE_COMERCIO = re.compile(r"en\s+(.+?)(?:\s+con|\s+Visa|\s+Mastercard|$)", re.IGNORECASE)


def _get_credentials() -> Optional[Credentials]:
    import os
    creds = None
    if os.path.exists(GMAIL_TOKEN_FILE):
        creds = Credentials.from_authorized_user_file(GMAIL_TOKEN_FILE, SCOPES)
    if creds and creds.valid:
        return creds
    if creds and creds.expired and creds.refresh_token:
        try:
            creds.refresh(Request())
            _save_token(creds)
            return creds
        except Exception as exc:
            logger.error("Error refresh token Gmail: %s", exc)
            return None
    return None


def _save_token(creds: Credentials) -> None:
    with open(GMAIL_TOKEN_FILE, "w") as f:
        f.write(creds.to_json())


def authorize_gmail_interactive() -> bool:
    """
    Ejecutar UNA VEZ de forma interactiva para generar gmail_token.json.
    No se llama desde el bot, sino desde la línea de comandos.
    """
    import os
    if not os.path.exists(GMAIL_CREDENTIALS_FILE):
        logger.error("No existe %s", GMAIL_CREDENTIALS_FILE)
        return False
    flow = InstalledAppFlow.from_client_secrets_file(GMAIL_CREDENTIALS_FILE, SCOPES)
    creds = flow.run_local_server(port=0)
    _save_token(creds)
    logger.info("gmail_token.json generado")
    return True


def _parse_monto_ars(s: str) -> float:
    """'15.200,00' → 15200.0"""
    s = s.strip().replace(".", "").replace(",", ".")
    try:
        return float(s)
    except ValueError:
        return 0.0


def _parse_subject(subject: str) -> Optional[dict]:
    """
    Parsea el subject del email de Santander.
    Devuelve dict con monto, moneda, comercio o None si no matchea.
    """
    m_usd = RE_USD.search(subject)
    if m_usd:
        monto = _parse_monto_ars(m_usd.group(1))
        moneda = "USD"
    else:
        m_ars = RE_ARS.search(subject)
        if not m_ars:
            return None
        monto = _parse_monto_ars(m_ars.group(1))
        moneda = "ARS"

    comercio = ""
    m_com = RE_COMERCIO.search(subject)
    if m_com:
        comercio = m_com.group(1).strip()

    return {"monto": monto, "moneda": moneda, "comercio": comercio}


async def poll_gmail() -> dict:
    """
    Busca emails nuevos de Santander desde last_gmail_check.
    Guarda las compras en gastos_pendientes (sin categoría asignada).
    El scheduler envía los botones de confirmación al usuario.
    Devuelve dict con 'insertados' y 'compras' (lista con id, monto, moneda, comercio, fecha).
    """
    creds = _get_credentials()
    if not creds:
        logger.warning("Gmail: no hay credenciales válidas, skip poll")
        return {"insertados": 0, "compras": []}

    last_check = await db.config_get("last_gmail_check")

    try:
        service = build("gmail", "v1", credentials=creds, cache_discovery=False)

        query_parts = [f"from:{SANTANDER_FROM}", "subject:Pagaste"]
        if last_check:
            try:
                dt = datetime.fromisoformat(last_check)
                ts = int(dt.timestamp())
                query_parts.append(f"after:{ts}")
            except Exception:
                pass

        query = " ".join(query_parts)
        result = service.users().messages().list(
            userId="me", q=query, maxResults=50
        ).execute()
        messages = result.get("messages", [])

        insertados = 0
        compras = []

        for msg_ref in messages:
            msg = service.users().messages().get(
                userId="me", id=msg_ref["id"], format="metadata",
                metadataHeaders=["Subject", "Date", "From"]
            ).execute()

            headers = {h["name"]: h["value"] for h in msg.get("payload", {}).get("headers", [])}
            subject = headers.get("Subject", "")
            date_str = headers.get("Date", "")
            sender = headers.get("From", "")

            if SANTANDER_FROM not in sender:
                continue

            parsed = _parse_subject(subject)
            if not parsed or parsed["monto"] == 0:
                continue

            try:
                fecha_dt = datetime.strptime(date_str[:25].strip(), "%a, %d %b %Y %H:%M:%S")
                fecha = fecha_dt.date().isoformat()
            except Exception:
                fecha = datetime.now().date().isoformat()

            # Evitar duplicados en gastos_pendientes
            if await db.gasto_pendiente_duplicado(fecha, parsed["monto"], parsed["moneda"]):
                continue
            # También evitar duplicados si ya fue confirmado y está en gastos
            if await db.gasto_duplicado(fecha, parsed["monto"], parsed["moneda"], "gmail_santander"):
                continue

            gasto_id = await db.insert_gasto_pendiente(
                fecha=fecha,
                monto=parsed["monto"],
                moneda=parsed["moneda"],
                comercio=parsed["comercio"],
                fuente="gmail_santander",
            )
            insertados += 1
            compras.append({
                "id": gasto_id,
                "monto": parsed["monto"],
                "moneda": parsed["moneda"],
                "comercio": parsed["comercio"],
                "fecha": fecha,
            })
            logger.info(
                "Compra pendiente #%d: %s %s en %s (%s)",
                gasto_id, parsed["monto"], parsed["moneda"], parsed["comercio"], fecha
            )

        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        await db.config_set("last_gmail_check", now)
        if insertados:
            logger.info("Gmail poll: %d compras nuevas pendientes de confirmación", insertados)
        return {"insertados": insertados, "compras": compras}

    except Exception as exc:
        logger.error("Error en poll_gmail: %s", exc)
        return {"insertados": 0, "compras": []}
