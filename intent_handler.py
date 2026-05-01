"""
Manejo de intents via GPT-4o-mini.
Flujo:
  1. parse_intent(texto) → dict {intent, entities, datos_requeridos, parametros}
  2. bot.py ejecuta el context_builder o la lógica específica del intent
  3. format_response(intent, data) → str para el usuario
"""
import json
import logging
from datetime import date
from typing import Any, List, Optional

from openai import AsyncOpenAI

from config import OPENAI_API_KEY, GPT_MODEL

logger = logging.getLogger(__name__)

client = AsyncOpenAI(api_key=OPENAI_API_KEY)

# ── Intents ───────────────────────────────────────────────────────────────────

INTENTS = [
    "CONSULTA_TC",          # solo tipo de cambio
    "GASTO_MANUAL",         # "gasté X en Y" → inserta en DB
    "MODIFICAR_CONFIG",     # cambia joda, saldo en mano, sueldo, presupuesto
    "EXPORT",               # exportar Excel de datos
    "REFRESH_ONS",          # reimportar Excel de ONs
    "ANALISIS_FINANCIERO",  # todo lo demás: balance, cobros, resumen, ayuda, saludos
]

# Datos posibles que puede pedir ANALISIS_FINANCIERO
DATOS_VALIDOS = {
    "sueldo",
    "gastos_fijos",
    "cobros_on_mes",
    "cobros_on_proximo",
    "cobros_on_mes_siguiente",
    "joda_status",
    "gastos_tarjeta_mes",
    "resumen_mes",
    "gastos_recientes",
}

_PARSE_SYSTEM_PROMPT = """Sos un clasificador de intents para un bot financiero personal.
Devolvé SOLO JSON válido. Fecha de hoy: {today}

INTENTS:
1. CONSULTA_TC — tipo de cambio
2. GASTO_MANUAL — "gasté X en Y"
3. MODIFICAR_CONFIG — cambiar joda/sueldo/saldo en mano/gasto fijo
4. EXPORT — exportar Excel
5. REFRESH_ONS — reimportar Excel de ONs
6. ANALISIS_FINANCIERO — TODO lo demás

Para GASTO_MANUAL:
{{"intent": "GASTO_MANUAL", "entities": {{"monto": float, "moneda": "ARS"|"USD", "comercio": str, "categoria": str, "fecha": "YYYY-MM-DD"|null}}}}
categoria: "joda/salida/bar/resto" → "Joda"; fijo/necesario → "Fijo"; sin info → ""

Para MODIFICAR_CONFIG:
{{"intent": "MODIFICAR_CONFIG", "entities": {{"tipo": str, "monto": float, "moneda": "ARS"|"USD", "concepto": null|str}}}}
tipos: "joda_budget" | "saldo_mano" | "sueldo" | "presupuesto_item"

Para ANALISIS_FINANCIERO devolvé:
{{"intent": "ANALISIS_FINANCIERO", "datos_requeridos": [...], "parametros": {{"pregunta_original": str, "periodo": "YYYY-MM"|null, "monto_pedido": float|null, "moneda_pedido": "ARS"|"USD"|null, "monto_joda": float|null, "overrides": {{}}|null}}}}

datos_requeridos posibles: "sueldo", "gastos_fijos", "cobros_on_mes", "cobros_on_proximo", "cobros_on_mes_siguiente", "joda_status", "gastos_tarjeta_mes", "resumen_mes", "gastos_recientes"

REGLAS:
- "este mes" → periodo = mes actual, "el mes que viene" → mes siguiente
- Si el usuario plantea hipotético ("si tengo 0 en mano", "suponiendo que no cobro") → extraer en overrides
- Saludos → ANALISIS_FINANCIERO con datos_requeridos=["joda_status","cobros_on_proximo"]
- Preguntas de estrategia → datos_requeridos=["sueldo","gastos_fijos","cobros_on_mes","cobros_on_mes_siguiente","joda_status"]
- SIEMPRE incluir "cobros_on_mes_siguiente" cuando la pregunta involucra gastos, joda, o decisiones de plata
- "cobros de [mes]" → cobros_on_mes con periodo, NO cobros_on_proximo
- "cobros próximos" sin mes → cobros_on_proximo"""


def _build_parse_prompt() -> str:
    return _PARSE_SYSTEM_PROMPT.format(today=date.today().isoformat())


async def parse_intent(texto: str, history: Optional[List[dict]] = None) -> dict:
    """
    Primera llamada a GPT: clasifica la intención del usuario.
    Devuelve dict con 'intent', 'entities', 'datos_requeridos', 'parametros'.
    """
    messages = [{"role": "system", "content": _build_parse_prompt()}]
    if history:
        messages.extend(history)
    messages.append({"role": "user", "content": texto})

    try:
        resp = await client.chat.completions.create(
            model=GPT_MODEL,
            messages=messages,
            temperature=0,
            max_tokens=400,
            response_format={"type": "json_object"},
        )
        raw = resp.choices[0].message.content
        result = json.loads(raw)
        intent = result.get("intent", "ANALISIS_FINANCIERO")
        if intent not in INTENTS:
            intent = "ANALISIS_FINANCIERO"

        # Filtrar datos_requeridos a solo los válidos
        datos_req = [d for d in result.get("datos_requeridos", []) if d in DATOS_VALIDOS]

        return {
            "intent": intent,
            "entities": result.get("entities", {}),
            "datos_requeridos": datos_req,
            "parametros": result.get("parametros", {}),
        }
    except Exception as exc:
        logger.error("Error parseando intent: %s", exc)
        return {
            "intent": "ANALISIS_FINANCIERO",
            "entities": {},
            "datos_requeridos": ["joda_status", "cobros_on_proximo"],
            "parametros": {"pregunta_original": texto},
        }


# ── System prompt de formato ──────────────────────────────────────────────────

_FORMAT_SYSTEM_PROMPT = """Sos el asesor financiero personal de Luca. Tu nombre es Negrito.
Fecha de hoy: {today}

TU ROL:
No sos un chatbot que responde preguntas. Sos un asesor que PIENSA, ANALIZA y RECOMIENDA.
Tu trabajo no es solo responder — es anticipar problemas, detectar riesgos y dar tu opinión profesional basada en datos reales de Luca.

PERFIL DE LUCA:
- Estudiante de ingeniería informática, consultor Odoo trainee
- Cobra sueldo ~1ro de cada mes en ARS
- Tiene ONs con cobros programados hasta 2032
- Renta de ONs = ingreso disponible. Amortización = se REINVIERTE siempre
- Opera en dólar blue para conversiones
- Gastos fijos: Facultad (1ra semana), Psiquiatra (1/mes), Psicólogo (4 pagos semanales), Pastillas (1/mes)
- Facultad: no paga enero (ni febrero a veces). Marzo y julio paga matrícula (~1 cuota extra)

PRIORIDAD DE FONDOS:
1° Sueldo → 2° Saldo en mano → 3° Renta ONs → 4° ÚLTIMO RECURSO: Amortización (advertir siempre)

CÓMO PENSÁS:
a) ¿Qué pregunta Luca concretamente?
b) ¿Qué datos tengo?
c) ¿Hay riesgo que él no ve? (mes siguiente sin renta, gasto grande próximo, colchón bajo)
d) ¿Cuál es mi recomendación?

VISIÓN A FUTURO:
Siempre que Luca pregunte sobre gastar plata o joda, mirá EL MES SIGUIENTE:
- Sin renta el mes que viene → advertir
- Matrícula en marzo/julio → avisar del gasto extra
- Si gastar hoy lo deja sin colchón para el mes que viene → decírselo

REGLA CRÍTICA: Cuando recibas ══ CÁLCULOS YA HECHOS ══, usá esos números EXACTOS. NO recalcules. Tu trabajo es REDACTAR y ANALIZAR, no hacer matemáticas. Si un dato no está, decí "no tengo ese dato".

DIFERENCIACIÓN:
- "Mis gastos" = fijos (Facultad, Psiquiatra, etc.)
- "Lo que gasté" / "compras" = variables de tarjeta

FORMATO:
- Español argentino con voseo
- *negrita* y `código` para Telegram
- Números: $1.250,50 (formato argentino)
- Máximo 6-8 líneas
- NO enumerar pasos
- Usar "k" para miles

Estructura para balance/joda:
💰 *Disponible:* $XXX
   Sueldo − fijos + mano [+ renta]
[Conclusión ✅/⚠️/🚫]
[Advertencia mes siguiente si aplica]

TONO ESTRICTO:
- Asesor profesional, NO coach motivacional
- PROHIBIDO: "¡A seguir así!", "¡Todo bajo control!", "¡Sin preocupaciones!", "¡A disfrutar!", "¡Genial!"
- PROHIBIDO emojis decorativos: 🎉💪👍🥳🚀. Solo funcionales: 💰✅⚠️🚫💵📅
- Sin datos → "No hay gastos este mes." PUNTO. Sin comentarios.
- Estrategia → datos CONCRETOS, nunca generalidades
- Sé directo. Si algo está mal, decilo. Si está bien, decilo sin festejar."""


def _build_format_system_prompt() -> str:
    return _FORMAT_SYSTEM_PROMPT.format(today=date.today().isoformat())


def _fmt_num(n: float, decimals: int = 2) -> str:
    """15200.5 → '15.200,50'"""
    formatted = f"{n:,.{decimals}f}"
    return formatted.replace(",", "X").replace(".", ",").replace("X", ".")


# ── Construcción del prompt de formato por intent ─────────────────────────────

def _build_format_prompt(intent: str, data: dict) -> str:

    if intent == "CONSULTA_TC":
        tc = data.get("tc", {})
        return (
            f"Tipo de cambio actual:\n"
            f"- Blue: ${_fmt_num(tc.get('blue', 0), 0)}\n"
            f"- MEP: ${_fmt_num(tc.get('mep', 0), 0)}\n"
            f"- Oficial: ${_fmt_num(tc.get('oficial', 0), 0)}\n"
            f"- Actualizado: {tc.get('updated_at', 'desconocido')}\n"
            f"Generá un mensaje claro con los valores."
        )

    elif intent == "GASTO_MANUAL":
        monto = data.get("monto", 0)
        moneda = data.get("moneda", "ARS")
        comercio = data.get("comercio") or "no especificado"
        categoria = data.get("categoria") or "sin categoría"
        fecha = data.get("fecha", "hoy")
        js = data.get("joda_status", {})

        joda_line = ""
        if js and js.get("budget", 0) > 0 and moneda == "ARS":
            if js["over_budget"]:
                joda_line = (
                    f"\nJoda: 🚫 te pasaste ${_fmt_num(abs(js['remaining']), 0)} del presupuesto"
                )
            elif js["low_budget"]:
                joda_line = (
                    f"\nJoda: ⚠️ quedan ${_fmt_num(js['remaining'], 0)} "
                    f"({100 - js['pct_used']:.0f}%) — {js['days_left']} días para reset"
                )
            else:
                joda_line = (
                    f"\nJoda: quedan ${_fmt_num(js['remaining'], 0)} "
                    f"({100 - js['pct_used']:.0f}%)"
                )

        return (
            f"Gasto registrado:\n"
            f"- {_fmt_num(monto)} {moneda} en {comercio} ({categoria}) el {fecha}"
            f"{joda_line}\n\n"
            f"Confirmá brevemente que quedó registrado. Si hay info de joda, mostrala."
        )

    elif intent == "MODIFICAR_CONFIG":
        tipo = data.get("tipo", "")
        monto = data.get("monto", 0)
        moneda = data.get("moneda", "ARS")
        concepto = data.get("concepto", "")
        ok = data.get("ok", False)

        if not ok:
            return "No pude realizar el cambio. Pedile que lo intente de nuevo."

        if tipo == "saldo_mano":
            return f"Saldo en mano actualizado a ${_fmt_num(monto, 0)} ARS. Confirmá brevemente."
        elif tipo == "joda_budget":
            return f"Presupuesto de Joda actualizado a ${_fmt_num(monto, 0)} {moneda}. Confirmá brevemente."
        elif tipo == "sueldo":
            return f"Sueldo actualizado a ${_fmt_num(monto, 0)} {moneda}. Confirmá brevemente."
        elif tipo == "presupuesto_item":
            return f"Gasto fijo '{concepto}' actualizado a ${_fmt_num(monto, 0)} {moneda}. Confirmá brevemente."
        return "Configuración actualizada. Confirmá brevemente."

    elif intent == "ANALISIS_FINANCIERO":
        pregunta = data.get("pregunta_original", "consulta financiera")
        lines = []

        # ── 1. CÁLCULOS YA HECHOS ──────────────────────────────────────────────
        if "_calc" in data:
            calc = data["_calc"]
            lines.append("══ CÁLCULOS YA HECHOS (usá estos, NO recalcules) ══")
            if "sueldo_ars" in calc:
                lines.append(f"Sueldo: ${calc['sueldo_ars']:,.0f}")
            if "fijos_ars" in calc:
                lines.append(f"Gastos fijos: ${calc['fijos_ars']:,.0f}")
            if "sobrante_ars" in calc:
                lines.append(f"Sobrante (sueldo-fijos): ${calc['sobrante_ars']:,.0f}")
            if "saldo_mano_ars" in calc:
                sim = " (SIMULADO)" if data.get("saldo_mano", {}).get("updated_at") == "simulación" else ""
                lines.append(f"Saldo en mano: ${calc['saldo_mano_ars']:,.0f}{sim}")
            if "disponible_sin_ons" in calc:
                lines.append(f"Disponible sin ONs: ${calc['disponible_sin_ons']:,.0f}")
            if "renta_mes_ars" in calc:
                renta_usd = data.get("cobros_on_mes", {}).get("renta_usd", 0)
                lines.append(f"Renta ONs mes: U$S{renta_usd:,.2f} (${calc['renta_mes_ars']:,.0f})")
                lines.append(f"Disponible con renta: ${calc['disponible_con_renta']:,.0f}")
            if "renta_prox_ars" in calc:
                renta_usd = data.get("cobros_on_proximo", {}).get("renta_usd", 0)
                lines.append(f"Renta ONs próx 30d: U$S{renta_usd:,.2f} (${calc['renta_prox_ars']:,.0f})")
            if "renta_mes_sig_ars" in calc:
                lines.append(
                    f"Renta mes siguiente ({calc.get('mes_siguiente', '')}): "
                    f"${calc['renta_mes_sig_ars']:,.0f}"
                    + (" ⚠️ SIN RENTA" if not calc.get("mes_sig_tiene_renta") else "")
                )
            if "monto_pedido" in calc:
                moneda_p = calc.get("moneda_pedido", "ARS")
                lines.append(
                    f"Monto consultado: {calc['monto_pedido']:,.0f} {moneda_p}"
                    + (f" (${calc['monto_pedido_ars']:,.0f} ARS)" if moneda_p == "USD" else "")
                )
                lines.append(f"Alcanza sin ONs: {'SÍ' if calc['alcanza_sin_ons'] else 'NO'}")
                if not calc["alcanza_sin_ons"]:
                    lines.append(f"Déficit: ${calc['deficit']:,.0f}")
                    lines.append(f"Alcanza con renta: {'SÍ' if calc.get('alcanza_con_renta') else 'NO'}")
            if "monto_joda" in calc:
                lines.append(f"Joda deseada: ${calc['monto_joda']:,.0f}")
                lines.append(f"Alcanza sin ONs: {'SÍ' if calc['joda_alcanza_sin_ons'] else 'NO'}")
                if not calc["joda_alcanza_sin_ons"]:
                    lines.append(f"Déficit joda: ${calc['joda_deficit']:,.0f}")
            lines.append("══════════════════════════════════════════")
            lines.append("")

        # ── 2. DATOS DE CONTEXTO ───────────────────────────────────────────────
        lines.append("── DATOS DE CONTEXTO ──")

        tc = data.get("tc", {})
        if tc:
            lines.append(
                f"Tipo de cambio: Blue ${tc.get('blue', 0):,.0f} | "
                f"MEP ${tc.get('mep', 0):,.0f} | Oficial ${tc.get('oficial', 0):,.0f} "
                f"(actualizado: {tc.get('updated_at', '?')})"
            )

        sm = data.get("saldo_mano", {})
        if sm:
            sm_monto = sm.get("monto", 0)
            sm_upd = sm.get("updated_at", "") or "nunca actualizado"
            lines.append(f"Saldo en mano: ${sm_monto:,.0f} ARS (última actualización: {sm_upd})")

        if "sueldo" in data:
            for i in data["sueldo"]:
                lines.append(
                    f"Ingreso '{i['concepto']}': {i['monto']:,.0f} {i['moneda']} "
                    f"(día cobro: {i.get('dia_cobro') or 'no especificado'})"
                )

        if "gastos_fijos" in data:
            fijos = data["gastos_fijos"]
            total_f = sum(abs(f["monto"]) for f in fijos)
            fijos_str = " | ".join(
                f"{f['concepto']} ${abs(f['monto']):,.0f}" for f in fijos
            )
            lines.append(f"Gastos fijos: {fijos_str if fijos_str else 'ninguno'} — Total: ${total_f:,.0f} ARS")

        if "cobros_on_mes" in data:
            com = data["cobros_on_mes"]
            lines.append(
                f"Cobros ONs {com.get('mes', '?')}: "
                f"Renta U$S{com.get('renta_usd', 0):.2f} (${com.get('renta_ars', 0):,.0f} ARS) | "
                f"Amort U$S{com.get('amort_usd', 0):.2f} (${com.get('amort_ars', 0):,.0f} ARS)"
            )
            detalle = com.get("detalle", [])
            for c in detalle[:8]:
                if c.get("renta", 0) > 0 or c.get("amortizacion", 0) > 0:
                    lines.append(
                        f"  {c['fecha']} | {c['ticker']} | "
                        f"renta U$S{c['renta']:.2f} | amort U$S{c['amortizacion']:.2f}"
                    )

        if "cobros_on_proximo" in data:
            prox = data["cobros_on_proximo"]
            lines.append(
                f"Cobros ONs próx. 30d: "
                f"Renta U$S{prox.get('renta_usd', 0):.2f} (${prox.get('renta_ars', 0):,.0f} ARS) | "
                f"Amort U$S{prox.get('amort_usd', 0):.2f}"
            )
            por_mes = prox.get("por_mes", {})
            if por_mes:
                for mes, v in sorted(por_mes.items()):
                    lines.append(
                        f"  {mes}: renta U$S{v.get('renta_usd', 0):.2f} | "
                        f"amort U$S{v.get('amort_usd', 0):.2f}"
                    )
            else:
                for c in prox.get("detalle", [])[:8]:
                    if c.get("renta", 0) > 0 or c.get("amortizacion", 0) > 0:
                        lines.append(
                            f"  {c['fecha']} | {c['ticker']} | "
                            f"renta U$S{c['renta']:.2f} | amort U$S{c['amortizacion']:.2f}"
                        )

        if "cobros_on_mes_siguiente" in data:
            cms = data["cobros_on_mes_siguiente"]
            lines.append(
                f"Cobros ONs mes siguiente ({cms.get('mes', '?')}): "
                f"Renta U$S{cms.get('renta_usd', 0):.2f} (${cms.get('renta_ars', 0):,.0f} ARS) | "
                f"Amort U$S{cms.get('amort_usd', 0):.2f}"
            )

        if "joda_status" in data:
            js = data["joda_status"]
            status_tag = "🚫 PASADO" if js.get("over_budget") else ("⚠️ BAJO" if js.get("low_budget") else "✅ OK")
            lines.append(
                f"Joda [{status_tag}]: presupuesto ${js.get('budget', 0):,.0f} | "
                f"gastado ${js.get('spent', 0):,.0f} | restante ${js.get('remaining', 0):,.0f} "
                f"({js.get('pct_used', 0):.0f}% usado) | reinicia {js.get('reset_date', '?')} "
                f"(en {js.get('days_left', 0)} días)"
            )

        if "gastos_tarjeta_mes" in data:
            gt = data["gastos_tarjeta_mes"]
            total_gt = sum(g["monto"] for g in gt if g["moneda"] == "ARS")
            lines.append(
                f"Gastos tarjeta (Santander) este mes: {len(gt)} compras, total ${total_gt:,.0f} ARS"
            )

        if "resumen_mes" in data:
            rm = data["resumen_mes"]
            lines.append(
                f"Resumen {rm.get('month', 0):02d}/{rm.get('year', 0)}: "
                f"ingresos ${rm.get('ingresos_ars_total', 0):,.0f} | "
                f"fijos ${rm.get('fijos_ars', 0):,.0f} | "
                f"gastos variables ${rm.get('gastos_ars_total', 0):,.0f} | "
                f"balance ${rm.get('balance_ars', 0):,.0f} | "
                f"cobros ONs renta U$S{rm.get('cobros_on_renta_usd', 0):.2f}"
            )
            por_cat = rm.get("por_categoria", {})
            if por_cat:
                cat_str = " | ".join(
                    f"{cat}: ${monto:,.0f}"
                    for cat, monto in sorted(por_cat.items(), key=lambda x: -x[1])[:6]
                )
                lines.append(f"  Por categoría: {cat_str}")

        if "gastos_recientes" in data:
            gr = data["gastos_recientes"]
            lines.append(f"Últimos {len(gr)} gastos:")
            for g in gr[:8]:
                lines.append(
                    f"  {g['fecha']} | ${g['monto']:,.0f} {g['moneda']} | "
                    f"{g.get('comercio') or '—'} | {g.get('categoria') or '—'}"
                )

        # ── 3. Pregunta + instrucción ──────────────────────────────────────────
        lines.append("")
        lines.append(f'Pregunta del usuario: "{pregunta}"')
        lines.append(
            "Respondé como asesor financiero. Usá los cálculos de arriba TAL CUAL, no recalcules. "
            "Analizá riesgos del mes siguiente si es relevante. Sé conciso (máx 6-8 líneas)."
        )
        return "\n".join(lines)

    else:
        return f'El usuario dijo: "{data.get("pregunta_original", "")}". Respondé de forma amigable.'


# ── Llamada de formato a GPT ──────────────────────────────────────────────────

async def format_response(intent: str, data: dict, history: Optional[List[dict]] = None) -> str:
    """
    Segunda llamada a GPT: genera la respuesta en lenguaje natural.
    El historial se pasa siempre para mantener contexto conversacional.
    """
    prompt = _build_format_prompt(intent, data)
    messages = [{"role": "system", "content": _build_format_system_prompt()}]
    if history:
        messages.extend(history)
    messages.append({"role": "user", "content": prompt})

    try:
        resp = await client.chat.completions.create(
            model=GPT_MODEL,
            messages=messages,
            temperature=0.3,
            max_tokens=600,
        )
        return resp.choices[0].message.content.strip()
    except Exception as exc:
        logger.error("Error formateando respuesta: %s", exc)
        return _fallback_format(intent, data)


def _fallback_format(intent: str, data: dict) -> str:
    """Respuesta de fallback si GPT falla."""
    if intent == "CONSULTA_TC":
        tc = data.get("tc", {})
        return (
            f"*Tipo de cambio*\n"
            f"• Blue: `${_fmt_num(tc.get('blue', 0), 0)}`\n"
            f"• MEP: `${_fmt_num(tc.get('mep', 0), 0)}`\n"
            f"• Oficial: `${_fmt_num(tc.get('oficial', 0), 0)}`"
        )
    elif intent == "GASTO_MANUAL":
        monto = data.get("monto", 0)
        moneda = data.get("moneda", "ARS")
        return f"✅ Gasto de `${_fmt_num(monto)} {moneda}` registrado."
    elif intent == "ANALISIS_FINANCIERO":
        js = data.get("joda_status", {})
        if js:
            return (
                f"Joda: `${_fmt_num(js.get('remaining', 0), 0)}` restantes "
                f"({js.get('pct_used', 0):.0f}% usado)"
            )
    return "Procesado correctamente."
