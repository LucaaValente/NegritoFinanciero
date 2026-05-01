# FinBot — Convenciones del Proyecto

## Descripción
Bot de Telegram financiero personal. Conversacional vía GPT-4o-mini. Deploy en Oracle Cloud VM (Oracle Linux 9, 1GB RAM).

## Stack
- **Runtime**: Python 3.9 (sin f-strings con `=`, sin match/case)
- **Bot**: python-telegram-bot 22.5 (async, ApplicationBuilder)
- **LLM**: openai 2.31.0 → GPT-4o-mini (2 llamadas por interacción)
- **DB**: SQLite via aiosqlite 0.22.1 (todo async)
- **Excel**: openpyxl 3.1.5
- **Scheduler**: APScheduler 3.x (AsyncIOScheduler)
- **HTTP**: httpx (async) para DolarAPI

## Estructura de archivos
```
finbot/
├── bot.py              # Entry point: Application, handlers, main()
├── config.py           # Variables de entorno y constantes
├── database.py         # init_db(), queries async
├── financial_engine.py # Cálculos: puedo_gastar, resumen, cobros
├── gmail_poller.py     # Gmail API + parser emails Santander
├── intent_handler.py   # GPT-4o-mini: parse_intent() + format_response()
├── on_importer.py      # openpyxl → SQLite para ONs
├── scheduler.py        # APScheduler: Gmail poll, TC update, alertas
├── requirements.txt
└── CLAUDE.md
```

## Variables de entorno (archivo .env en la VM)
```
TELEGRAM_TOKEN=         # BotFather token
OPENAI_API_KEY=         # OpenAI key
TELEGRAM_USER_ID=       # Tu user ID numérico (bot es privado, 1 usuario)
DB_PATH=finbot.db
GMAIL_CREDENTIALS_FILE=gmail_credentials.json
GMAIL_TOKEN_FILE=gmail_token.json
EXCEL_PATH=ONs_test.xlsx
```

## Convenciones de código
- Todo I/O de DB es async/await con aiosqlite
- Un solo usuario (TELEGRAM_USER_ID); el bot rechaza otros user_ids
- Fechas siempre como `str` en formato `YYYY-MM-DD` en SQLite
- Monedas: `"ARS"` o `"USD"`, nunca "$" ni "U$S" en la DB
- Logging con `logging.getLogger(__name__)`, nivel INFO en prod
- No usar `print()` en producción, solo logging
- Errores de GPT → respuesta amigable al usuario, log del error

## Flujo conversacional (2 llamadas GPT)
1. **parse_intent(texto_usuario)** → JSON con `{intent, entities}`
2. El motor financiero ejecuta la lógica según el intent
3. **format_response(intent, data)** → texto natural en español para el usuario

## Intents definidos
- `CONSULTA_TC` — tipo de cambio (blue, MEP, oficial)
- `PUEDO_GASTAR` — ¿puedo gastar X? entities: `{monto, moneda}`
- `COBROS_ON` — proyección de cobros de ONs
- `RESUMEN_MENSUAL` — resumen del mes actual o pasado
- `AGREGAR_GASTO` — carga manual de gasto entities: `{monto, moneda, comercio, categoria}`
- `AGREGAR_INGRESO` — carga ingreso recurrente
- `LISTAR_GASTOS` — ver gastos recientes
- `LISTAR_INGRESOS` — ver ingresos configurados
- `REFRESH_ONS` — reimportar Excel (el user manda el archivo)
- `HELP` — ayuda
- `UNKNOWN` — no entendido

## Deploy workflow (Windows → VM)
```bash
# Subir archivos con scp
scp -i C:\Users\lucav\.ssh\oracle <archivo> opc@168.75.70.3:/home/opc/finbot/

# Subir carpeta entera
scp -i C:\Users\lucav\.ssh\oracle -r C:\Users\lucav\Desktop\finbot\* opc@168.75.70.3:/home/opc/finbot/

# En la VM: correr el bot
ssh -i C:\Users\lucav\.ssh\oracle opc@168.75.70.3
cd /home/opc/finbot
nohup python3 bot.py > bot.log 2>&1 &

# Ver logs
tail -f /home/opc/finbot/bot.log

# Matar y reiniciar
pkill -f bot.py && nohup python3 bot.py > bot.log 2>&1 &
```

## Tablas SQLite
```sql
cobros_on  (id, ticker, fecha, renta, amortizacion, total)
gastos     (id, fecha, monto, moneda, comercio, categoria, fuente)
ingresos   (id, concepto, monto, moneda, dia_cobro, activo)
config     (key, value)          -- TC cache, last_gmail_check, etc.
```

## Gmail — parser Santander
- From: `mensajesyavisos@mails.santander.com.ar`
- Subject regex ARS: `Pagaste \$([0-9.,]+)` → extraer monto
- Subject regex USD: `Pagaste U\$S([0-9.,]+)` → extraer monto
- Fuente en DB: `"gmail_santander"`
- Polling cada 5 min, guarda `last_gmail_check` en config

## DolarAPI
- Base URL: `https://dolarapi.com/v1/dolares`
- Tipos: `blue`, `bolsa` (MEP), `oficial`
- Cache en tabla config: `tc_blue`, `tc_mep`, `tc_oficial`, `tc_updated_at`
- Refresh cada 30 min via scheduler

## Notas de performance (VM 1GB RAM)
- No cargar el Excel en memoria, parsear fila a fila con openpyxl `read_only=True`
- APScheduler con `AsyncIOScheduler`, misma event loop que el bot
- aiosqlite con `check_same_thread=False` ya manejado por la lib
- Evitar polling agresivo; Gmail cada 5 min es suficiente
