import aiosqlite
import logging
from datetime import date, datetime, timezone
from typing import Optional

from config import DB_PATH

logger = logging.getLogger(__name__)


async def init_db() -> None:
    """Crea las tablas si no existen."""
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
            CREATE TABLE IF NOT EXISTS cobros_on (
                id            INTEGER PRIMARY KEY AUTOINCREMENT,
                ticker        TEXT    NOT NULL,
                fecha         TEXT    NOT NULL,
                renta         REAL    DEFAULT 0,
                amortizacion  REAL    DEFAULT 0,
                total         REAL    DEFAULT 0
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS gastos (
                id         INTEGER PRIMARY KEY AUTOINCREMENT,
                fecha      TEXT NOT NULL,
                monto      REAL NOT NULL,
                moneda     TEXT NOT NULL,
                comercio   TEXT,
                categoria  TEXT,
                fuente     TEXT DEFAULT 'manual'
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS gastos_pendientes (
                id         INTEGER PRIMARY KEY AUTOINCREMENT,
                fecha      TEXT NOT NULL,
                monto      REAL NOT NULL,
                moneda     TEXT NOT NULL,
                comercio   TEXT,
                fuente     TEXT DEFAULT 'gmail_santander',
                created_at TEXT NOT NULL
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS ingresos (
                id         INTEGER PRIMARY KEY AUTOINCREMENT,
                concepto   TEXT    NOT NULL,
                monto      REAL    NOT NULL,
                moneda     TEXT    NOT NULL,
                dia_cobro  INTEGER,
                activo     INTEGER DEFAULT 1
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS config (
                key   TEXT PRIMARY KEY,
                value TEXT
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS chat_history (
                id        INTEGER PRIMARY KEY AUTOINCREMENT,
                role      TEXT NOT NULL,
                content   TEXT NOT NULL,
                timestamp TEXT NOT NULL
            )
        """)
        await db.commit()
    logger.info("DB inicializada en %s", DB_PATH)


# ── Config key/value ──────────────────────────────────────────────────────────

async def config_get(key: str) -> Optional[str]:
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute("SELECT value FROM config WHERE key = ?", (key,)) as cur:
            row = await cur.fetchone()
            return row[0] if row else None


async def config_set(key: str, value: str) -> None:
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "INSERT INTO config (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )
        await db.commit()


# ── Saldo en mano ─────────────────────────────────────────────────────────────

async def get_saldo_mano() -> dict:
    """Devuelve {monto: float, updated_at: str}."""
    monto_str = await config_get("saldo_mano") or "0"
    updated = await config_get("saldo_mano_updated") or ""
    return {"monto": float(monto_str), "updated_at": updated}


async def set_saldo_mano(monto: float) -> None:
    now = datetime.now().isoformat(timespec="seconds")
    await config_set("saldo_mano", str(monto))
    await config_set("saldo_mano_updated", now)


# ── Gastos ────────────────────────────────────────────────────────────────────

async def insert_gasto(
    fecha: str, monto: float, moneda: str,
    comercio: str = "", categoria: str = "", fuente: str = "manual"
) -> int:
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(
            "INSERT INTO gastos (fecha, monto, moneda, comercio, categoria, fuente) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (fecha, monto, moneda, comercio, categoria, fuente),
        )
        await db.commit()
        return cur.lastrowid


async def get_gastos_mes(year: int, month: int, fuente: Optional[str] = None) -> list:
    mes_str = f"{year:04d}-{month:02d}"
    query = "SELECT * FROM gastos WHERE fecha LIKE ?"
    params = [f"{mes_str}%"]
    if fuente:
        query += " AND fuente = ?"
        params.append(fuente)
    query += " ORDER BY fecha DESC"
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(query, params) as cur:
            rows = await cur.fetchall()
            return [dict(r) for r in rows]


async def get_gastos_recientes(limit: int = 10) -> list:
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT * FROM gastos ORDER BY fecha DESC LIMIT ?", (limit,)
        ) as cur:
            rows = await cur.fetchall()
            return [dict(r) for r in rows]


async def gasto_duplicado(fecha: str, monto: float, moneda: str, fuente: str) -> bool:
    """Evita insertar el mismo gasto de Gmail dos veces."""
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT id FROM gastos WHERE fecha=? AND monto=? AND moneda=? AND fuente=?",
            (fecha, monto, moneda, fuente),
        ) as cur:
            return await cur.fetchone() is not None


# ── Gastos pendientes de confirmación ─────────────────────────────────────────

async def insert_gasto_pendiente(
    fecha: str, monto: float, moneda: str,
    comercio: str = "", fuente: str = "gmail_santander"
) -> int:
    """Guarda una compra de Gmail pendiente de confirmación. Devuelve el id."""
    now = datetime.now().isoformat(timespec="seconds")
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(
            "INSERT INTO gastos_pendientes (fecha, monto, moneda, comercio, fuente, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (fecha, monto, moneda, comercio, fuente, now),
        )
        await db.commit()
        return cur.lastrowid


async def gasto_pendiente_duplicado(fecha: str, monto: float, moneda: str) -> bool:
    """Evita insertar duplicados en gastos_pendientes."""
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT id FROM gastos_pendientes WHERE fecha=? AND monto=? AND moneda=?",
            (fecha, monto, moneda),
        ) as cur:
            return await cur.fetchone() is not None


async def get_gasto_pendiente(gasto_id: int) -> Optional[dict]:
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT * FROM gastos_pendientes WHERE id = ?", (gasto_id,)
        ) as cur:
            row = await cur.fetchone()
            return dict(row) if row else None


async def confirm_gasto_pendiente(gasto_id: int, categoria: str) -> bool:
    """Mueve el gasto de gastos_pendientes a gastos con la categoría elegida."""
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT * FROM gastos_pendientes WHERE id = ?", (gasto_id,)
        ) as cur:
            row = await cur.fetchone()
        if not row:
            return False
        gasto = dict(row)
        await db.execute(
            "INSERT INTO gastos (fecha, monto, moneda, comercio, categoria, fuente) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (gasto["fecha"], gasto["monto"], gasto["moneda"],
             gasto["comercio"], categoria, gasto["fuente"]),
        )
        await db.execute("DELETE FROM gastos_pendientes WHERE id = ?", (gasto_id,))
        await db.commit()
        return True


async def discard_gasto_pendiente(gasto_id: int) -> bool:
    """Descarta un gasto pendiente sin agregarlo a gastos."""
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(
            "DELETE FROM gastos_pendientes WHERE id = ?", (gasto_id,)
        )
        await db.commit()
        return cur.rowcount > 0


# ── Ingresos ──────────────────────────────────────────────────────────────────

async def insert_ingreso_if_not_exists(
    concepto: str, monto: float, moneda: str,
    dia_cobro: Optional[int] = None
) -> Optional[int]:
    """Inserta el ingreso solo si no existe ya uno con el mismo concepto."""
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT id FROM ingresos WHERE concepto = ?", (concepto,)
        ) as cur:
            if await cur.fetchone():
                return None
        result = await db.execute(
            "INSERT INTO ingresos (concepto, monto, moneda, dia_cobro) VALUES (?, ?, ?, ?)",
            (concepto, monto, moneda, dia_cobro),
        )
        await db.commit()
        return result.lastrowid


async def insert_ingreso(
    concepto: str, monto: float, moneda: str,
    dia_cobro: Optional[int] = None
) -> int:
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(
            "INSERT INTO ingresos (concepto, monto, moneda, dia_cobro) VALUES (?, ?, ?, ?)",
            (concepto, monto, moneda, dia_cobro),
        )
        await db.commit()
        return cur.lastrowid


async def get_ingresos_activos() -> list:
    """Devuelve ingresos activos con monto positivo (fuentes de ingreso reales)."""
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT * FROM ingresos WHERE activo = 1 AND monto > 0 ORDER BY concepto"
        ) as cur:
            rows = await cur.fetchall()
            return [dict(r) for r in rows]


async def get_budget_items() -> list:
    """
    Devuelve ítems de gasto fijo mensual (monto negativo en ingresos).
    Excluye el presupuesto de Joda (que se trackea por separado).
    """
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT * FROM ingresos "
            "WHERE activo = 1 AND monto < 0 AND LOWER(concepto) NOT LIKE '%joda%' "
            "ORDER BY concepto"
        ) as cur:
            rows = await cur.fetchall()
            return [dict(r) for r in rows]


async def upsert_budget_item(concepto: str, monto: float, moneda: str) -> None:
    """Crea o actualiza un ítem de gasto fijo mensual (se guarda con monto negativo)."""
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "INSERT INTO ingresos (concepto, monto, moneda, dia_cobro, activo) "
            "VALUES (?, ?, ?, NULL, 1) "
            "ON CONFLICT DO NOTHING",
            (concepto, -abs(monto), moneda),
        )
        await db.execute(
            "UPDATE ingresos SET monto = ?, moneda = ? WHERE concepto = ?",
            (-abs(monto), moneda, concepto),
        )
        await db.commit()


async def update_ingreso_concepto(concepto_partial: str, monto: float, moneda: str) -> bool:
    """Actualiza monto/moneda de un ingreso (positivo) por coincidencia parcial de concepto."""
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(
            "UPDATE ingresos SET monto = ?, moneda = ? "
            "WHERE LOWER(concepto) LIKE ? AND activo = 1 AND monto > 0",
            (monto, moneda, f"%{concepto_partial.lower()}%"),
        )
        await db.commit()
        return cur.rowcount > 0


# ── Cobros ON ─────────────────────────────────────────────────────────────────

async def upsert_cobros_on(filas: list) -> int:
    """Reemplaza todos los cobros ON con los datos del Excel."""
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("DELETE FROM cobros_on")
        await db.executemany(
            "INSERT INTO cobros_on (ticker, fecha, renta, amortizacion, total) "
            "VALUES (:ticker, :fecha, :renta, :amortizacion, :total)",
            filas,
        )
        await db.commit()
        return len(filas)


async def get_cobros_proximos(dias: int = 60) -> list:
    hoy = date.today().isoformat()
    from datetime import timedelta
    limite = (date.today() + timedelta(days=dias)).isoformat()
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT * FROM cobros_on WHERE fecha >= ? AND fecha <= ? ORDER BY fecha",
            (hoy, limite),
        ) as cur:
            rows = await cur.fetchall()
            return [dict(r) for r in rows]


async def get_cobros_rango(fecha_desde: str, fecha_hasta: str) -> list:
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT * FROM cobros_on WHERE fecha >= ? AND fecha <= ? ORDER BY fecha",
            (fecha_desde, fecha_hasta),
        ) as cur:
            rows = await cur.fetchall()
            return [dict(r) for r in rows]


async def get_cobros_alertas(dias_antes: int = 2) -> list:
    """Cobros que ocurren exactamente en `dias_antes` días."""
    from datetime import timedelta
    target = (date.today() + timedelta(days=dias_antes)).isoformat()
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT * FROM cobros_on WHERE fecha = ?", (target,)
        ) as cur:
            rows = await cur.fetchall()
            return [dict(r) for r in rows]


# ── Joda budget tracking ─────────────────────────────────────────────────────

async def get_joda_budget() -> float:
    """Devuelve el presupuesto mensual de Joda (valor positivo). 0 si no está configurado."""
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT monto FROM ingresos "
            "WHERE LOWER(concepto) LIKE '%joda%' AND activo=1 AND monto < 0 LIMIT 1"
        ) as cur:
            row = await cur.fetchone()
            return abs(row[0]) if row else 0.0


async def get_salary_day() -> Optional[int]:
    """Devuelve dia_cobro del ingreso de sueldo, o None si no está configurado."""
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT dia_cobro FROM ingresos "
            "WHERE LOWER(concepto) LIKE '%sueldo%' AND activo=1 AND monto > 0 LIMIT 1"
        ) as cur:
            row = await cur.fetchone()
            return row[0] if row else None


def get_joda_period(salary_day: Optional[int]) -> tuple:
    """
    Devuelve (fecha_desde, fecha_hasta) para el período de Joda actual.
    El período se reinicia el día de cobro del sueldo. Default: día 1 del mes.
    """
    from datetime import timedelta
    today = date.today()
    day = salary_day or 1

    import calendar
    def safe_date(y: int, m: int, d: int) -> date:
        max_day = calendar.monthrange(y, m)[1]
        return date(y, m, min(d, max_day))

    if today.day >= day:
        period_start = safe_date(today.year, today.month, day)
    else:
        if today.month == 1:
            period_start = safe_date(today.year - 1, 12, day)
        else:
            period_start = safe_date(today.year, today.month - 1, day)

    return period_start.isoformat(), today.isoformat()


async def get_joda_spent(fecha_desde: str, fecha_hasta: str) -> float:
    """
    Total ARS gastado en Joda en el período.
    Cuenta: gastos con categoria='Joda'.
    """
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT COALESCE(SUM(monto), 0.0) FROM gastos "
            "WHERE moneda = 'ARS' "
            "AND fecha >= ? AND fecha <= ? "
            "AND categoria = 'Joda'",
            (fecha_desde, fecha_hasta),
        ) as cur:
            row = await cur.fetchone()
            return float(row[0]) if row else 0.0


# ── Chat history ──────────────────────────────────────────────────────────────

async def insert_chat_message(role: str, content: str) -> None:
    ts = datetime.now(timezone.utc).isoformat(timespec="seconds")
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "INSERT INTO chat_history (role, content, timestamp) VALUES (?, ?, ?)",
            (role, content, ts),
        )
        await db.commit()


async def get_recent_history(limit: int = 10) -> list:
    """Devuelve los últimos `limit` mensajes ordenados más-viejo-primero para el array de GPT."""
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT role, content FROM chat_history "
            "ORDER BY id DESC LIMIT ?",
            (limit,),
        ) as cur:
            rows = await cur.fetchall()
    return [{"role": r["role"], "content": r["content"]} for r in reversed(rows)]


async def cleanup_old_history() -> int:
    """Borra mensajes de más de 24 horas. Devuelve cantidad borrada."""
    from datetime import timedelta
    cutoff = (datetime.now(timezone.utc) - timedelta(hours=24)).isoformat(timespec="seconds")
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(
            "DELETE FROM chat_history WHERE timestamp < ?", (cutoff,)
        )
        await db.commit()
        deleted = cur.rowcount
    if deleted:
        logger.info("chat_history: %d mensajes viejos borrados", deleted)
    return deleted
