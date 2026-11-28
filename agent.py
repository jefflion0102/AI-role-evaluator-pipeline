import json
import os
import re
import time
from datetime import datetime, timedelta, timezone
from typing import List, Optional, Tuple

import requests
from fpdf import FPDF
from fpdf.enums import XPos, YPos
from google import genai
from google.genai import types
from playwright.sync_api import sync_playwright
from pydantic import BaseModel, Field

GEMINI_API_KEY = os.environ["GEMINI_API_KEY"].strip().strip('`"\'')
TELEGRAM_TOKEN = re.sub(r"\s+", "", os.environ["TELEGRAM_TOKEN"].strip().strip('`"\''))
TELEGRAM_CHAT_ID = os.environ["TELEGRAM_CHAT_ID"].strip().strip('`"\'')

SCORE_MINIMO = 60
MAX_EVALUACIONES_POR_CORRIDA = 45
SEEN_JOBS_FILE = "seen_jobs.json"
MODELO_EVALUACION = "gemini-3.5-flash-lite"
MODELO_RESPALDO = "gemini-4-hydrogen"

PATRONES_DESCARTE_RAPIDO = [
    r"\bus only\b",
    r"\bunited states only\b",
    r"\bus parents\b",
    r"\buk only\b",
    r"\beu only\b",
    r"\bcanada only\b",
    r"\baustralia only\b",
    r"\bmust own macbook\b",
]

client = genai.Client(api_key=GEMINI_API_KEY)

SYSTEM_PROMPT = """
Eres un agente reclutador personal estratégico para la plataforma Mercor.
Tu objetivo es filtrar y priorizar vacantes remotas realistas, accesibles y de alto encaje para un candidato en Colombia con experiencia en:
- Evaluación de modelos de IA, redacción con rúbricas, revisión de calidad, pruebas/inspección visual o de datos, y demostración de flujos de trabajo.
- Soporte técnico y atención al cliente bilingüe (Español nativo / Inglés B2).
- Tecnología electrónica e instrumentación industrial, automatización/scripts en Python y flujos en GitHub Actions.
- Producción/mezcla de música electrónica y control de calidad de audio.

Reglas de evaluación:
1. Descarta (puntaje 0 a 20) vacantes restringidas exclusivamente a EE. UU./Canadá/Reino Unido/UE si no aplican remoto global o desde Colombia, vacantes que exijan licencias médicas/legales reguladas o títulos/especialidades médicas o de ingeniería muy específicas sin encaje, o encuestas/estudios restringidos por país o edad.
2. Da buen puntaje (60 a 95) a roles remotos de evaluación de IA, QA/testing, anotación/revisión de datos o visión, redacción técnica/rúbricas, soporte, flujos digitales o tareas donde su perfil práctico y bilingüe (ES/EN) encaje con claridad.
3. Sé conciso y directo: máximo 2 oraciones en razon_corta y resumen_perfil_adaptado, y viñetas cortas (máximo 15 palabras cada una) en bullets_cv y preguntas_entrevista.
"""


class EvaluacionVacante(BaseModel):
    puntaje: int = Field(ge=0, le=100, description="Puntaje de encaje de 0 a 100")
    razon_corta: str = Field(description="Motivo principal del puntaje en 1 o 2 oraciones breves")
    bullets_cv: List[str] = Field(default_factory=list, description="3 a 5 viñetas breves para destacar en el CV")
    preguntas_entrevista: List[str] = Field(default_factory=list, description="2 a 4 preguntas breves para preparar")
    resumen_perfil_adaptado: str = Field(description="Párrafo breve de perfil profesional adaptado a la vacante")


def _limpiar_token_telegram(raw_token: str) -> str:
    s = str(raw_token or "").strip()
    m = re.search(r"(\d+:[A-Za-z0-9_-]{20,})", s)
    if m:
        return m.group(1)
    return re.sub(r"[^A-Za-z0-9:_-]", "", s)


def enviar_telegram(texto: str) -> bool:
    token_ok = _limpiar_token_telegram(TELEGRAM_TOKEN)
    chat_ok = str(TELEGRAM_CHAT_ID or "").strip()
    if not token_ok or not chat_ok:
        print("Aviso: TELEGRAM_TOKEN o TELEGRAM_CHAT_ID vacío.")
        return False

    url = "https://api.telegram.org/bot" + token_ok + "/sendMessage"
    payload = {"chat_id": chat_ok, "text": texto, "parse_mode": "Markdown"}
    try:
        resp = requests.post(url, json=payload, timeout=15)
        if not resp.ok:
            payload.pop("parse_mode", None)
            resp = requests.post(url, json=payload, timeout=15)
        if not resp.ok:
            print(f"Telegram sendMessage falló ({resp.status_code}): {resp.text}")
            return False
        return True
    except Exception as e:
        print(f"Error enviando mensaje a Telegram: {e}")
        return False


def enviar_pdf_telegram(ruta_pdf: str, caption: str) -> bool:
    token_ok = _limpiar_token_telegram(TELEGRAM_TOKEN)
    chat_ok = str(TELEGRAM_CHAT_ID or "").strip()
    if not token_ok or not chat_ok:
        print("Aviso: TELEGRAM_TOKEN o TELEGRAM_CHAT_ID vacío para enviar PDF.")
        return False

    if not ruta_pdf or not os.path.exists(ruta_pdf) or os.path.getsize(ruta_pdf) == 0:
        print(f"Aviso: archivo PDF no encontrado o vacío: {ruta_pdf}")
        return False

    url = "https://api.telegram.org/bot" + token_ok + "/sendDocument"
    try:
        with open(ruta_pdf, "rb") as f:
            resp = requests.post(
                url,
                data={"chat_id": chat_ok, "caption": str(caption or "CV adaptado")[:1024]},
                files={"document": (os.path.basename(ruta_pdf), f, "application/pdf")},
                timeout=30,
            )
        if not resp.ok:
            print(f"Telegram sendDocument falló ({resp.status_code}): {resp.text}")
            return False
        print(f"PDF enviado a Telegram: {os.path.basename(ruta_pdf)}")
        return True
    except Exception as e:
        print(f"Error enviando PDF a Telegram: {e}")
        return False


def _texto_pdf_seguro(texto: str) -> str:
    limpio = str(texto or "")
    reemplazos = {
        "—": "-",
        "–": "-",
        "“": '"',
        "”": '"',
        "‘": "'",
        "’": "'",
        "•": "-",
        "…": "...",
    }
    for k, v in reemplazos.items():
        limpio = limpio.replace(k, v)
    limpio = limpio.encode("latin-1", errors="replace").decode("latin-1")
    return re.sub(r"(\S{40})", r"\1 ", limpio)


def _escribir_bloque_pdf(pdf: FPDF, texto: str, h: float = 6.0) -> None:
    pdf.set_x(pdf.l_margin)
    pdf.multi_cell(pdf.epw, h, _texto_pdf_seguro(texto), new_x=XPos.LMARGIN, new_y=YPos.NEXT)


def generar_pdf_cv(vacante: dict, evaluacion: EvaluacionVacante) -> str:
    slug = re.sub(r"[^A-Za-z0-9_-]+", "_", vacante.get("id", "vacante")).strip("_")[:40] or "vacante"
    ruta_pdf = f"CV_{slug}.pdf"

    pdf = FPDF()
    pdf.set_margins(15, 15, 15)
    pdf.set_auto_page_break(auto=True, margin=15)
    pdf.add_page()

    pdf.set_font("Helvetica", "B", 15)
    _escribir_bloque_pdf(pdf, "Perfil Profesional Adaptado", h=9.0)

    pdf.set_font("Helvetica", "B", 11)
    _escribir_bloque_pdf(pdf, f"Vacante: {vacante.get('id', '')} ({evaluacion.puntaje}/100)", h=7.0)

    if vacante.get("url"):
        pdf.set_font("Helvetica", "", 9)
        _escribir_bloque_pdf(pdf, f"URL: {vacante['url']}", h=6.0)

    pdf.ln(3)
    pdf.set_font("Helvetica", "B", 12)
    _escribir_bloque_pdf(pdf, "Resumen Ejecutivo", h=7.5)
    pdf.set_font("Helvetica", "", 10)
    _escribir_bloque_pdf(pdf, evaluacion.resumen_perfil_adaptado or evaluacion.razon_corta, h=6.0)

    pdf.ln(3)
    pdf.set_font("Helvetica", "B", 12)
    _escribir_bloque_pdf(pdf, "Puntos Clave a Destacar", h=7.5)
    pdf.set_font("Helvetica", "", 10)
    for b in evaluacion.bullets_cv[:6]:
        _escribir_bloque_pdf(pdf, f"- {b}", h=6.0)

    pdf.ln(3)
    pdf.set_font("Helvetica", "B", 12)
    _escribir_bloque_pdf(pdf, "Temas y Preguntas Sugeridas", h=7.5)
    pdf.set_font("Helvetica", "", 10)
    for q in evaluacion.preguntas_entrevista[:5]:
        _escribir_bloque_pdf(pdf, f"- {q}", h=6.0)

    pdf.output(ruta_pdf)
    if not os.path.exists(ruta_pdf) or os.path.getsize(ruta_pdf) == 0:
        raise RuntimeError(f"El PDF '{ruta_pdf}' no se generó o quedó vacío.")
    print(f"PDF generado correctamente: {ruta_pdf} ({os.path.getsize(ruta_pdf)} bytes)")
    return ruta_pdf


def cargar_vistos() -> set:
    if not os.path.exists(SEEN_JOBS_FILE):
        return set()
    try:
        with open(SEEN_JOBS_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, list):
            return set(str(x) for x in data)
        if isinstance(data, dict):
            return set(str(k) for k in data.keys())
    except Exception as e:
        print(f"Aviso cargando {SEEN_JOBS_FILE}: {e}")
    return set()


def guardar_vistos(vistos: set) -> None:
    try:
        with open(SEEN_JOBS_FILE, "w", encoding="utf-8") as f:
            json.dump(sorted(vistos), f, ensure_ascii=False, indent=2)
    except Exception as e:
        print(f"Aviso guardando {SEEN_JOBS_FILE}: {e}")


def prefiltro_local(vacante: dict) -> Optional[str]:
    texto = f"{vacante.get('id', '')} {vacante.get('descripcion', '')}".lower()
    for patron in PATRONES_DESCARTE_RAPIDO:
        if re.search(patron, texto):
            return patron
    return None


def obtener_vacantes() -> List[dict]:
    url_tablero = "https://work.mercor.com/explore"
    tarjetas_totales: List[dict] = []
    claves_vistas_en_corrida = set()
    textos_vistos_en_corrida = set()

    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=True,
            args=["--disable-blink-features=AutomationControlled", "--no-sandbox"],
        )
        context = browser.new_context(
            user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/131.0.0.0 Safari/537.36"
            ),
            locale="en-US",
            viewport={"width": 1366, "height": 900},
        )
        page = context.new_page()

        try:
            page.goto(url_tablero, wait_until="domcontentloaded", timeout=60000)
        except Exception as e:
            print(f"Aviso al abrir {url_tablero}: {e}")

        try:
            page.get_by_role("button", name="Reject All").click(timeout=2500)
        except Exception:
            pass

        for intento in range(6):
            try:
                page.wait_for_function(
                    """() => {
                        const t = document.body ? (document.body.innerText || '') : '';
                        return t.includes('/ hour') || t.includes('/ task') || t.includes('/hr') || t.includes('/ hr');
                    }""",
                    timeout=3500,
                )
                break
            except Exception:
                if intento == 2:
                    print("Tablero aún cargando, recargando página una vez...")
                    try:
                        page.reload(wait_until="domcontentloaded", timeout=45000)
                        page.wait_for_timeout(3000)
                        page.get_by_role("button", name="Reject All").click(timeout=2000)
                    except Exception:
                        pass
                else:
                    page.wait_for_timeout(1500)

        num_pagina = 1
        while True:
            page.wait_for_timeout(1500)
            extraidas = page.evaluate(
                """() => {
                    const resultados = [];
                    const candidatos = Array.from(document.querySelectorAll('a, div, article, section, li'));
                    for (const el of candidatos) {
                        const texto = (el.innerText || '').trim();
                        if (!texto || texto.length < 15 || texto.length > 600) continue;
                        const tieneTarifa =
                            texto.includes('/ hour') ||
                            texto.includes('/ task') ||
                            texto.includes('/hr') ||
                            texto.includes('/ hr');
                        if (!tieneTarifa) continue;
                        if ((texto.match(/\\/\\s*(hour|task|hr)/g) || []).length > 1) continue;

                        const lineas = texto.split('\\n').map(l => l.trim()).filter(Boolean);
                        let titulo = lineas[0] || texto.slice(0, 80);
                        if (/^\\$?\\d[\\d.,\\s$-]*\\/?\\s*(hour|task|hr)$/i.test(titulo) && lineas.length > 1) {
                            const candidata = lineas.find(l => !/^\\$?\\d[\\d.,\\s$-]*\\/?\\s*(hour|task|hr)$/i.test(l) && l.length > 4);
                            if (candidata) titulo = candidata;
                        }

                        let href = '';
                        const link = el.tagName === 'A' ? el : el.querySelector('a[href]');
                        if (link && link.getAttribute('href')) {
                            href = link.getAttribute('href');
                        }
                        if (href && href.startsWith('/')) {
                            href = 'https://work.mercor.com' + href;
                        }
                        if (!href) {
                            href = window.location.href;
                        }

                        resultados.push({
                            id: titulo,
                            url: href,
                            descripcion: texto
                        });
                    }
                    return resultados;
                }"""
            )

            agregadas = 0
            for item in extraidas:
                desc_norm = re.sub(r"\s+", " ", item.get("descripcion", "").strip().lower())
                clave = f"{item.get('id', '').strip()}|{item.get('url', '').strip()}"
                if not clave or clave in claves_vistas_en_corrida or (desc_norm and desc_norm in textos_vistos_en_corrida):
                    continue
                claves_vistas_en_corrida.add(clave)
                if desc_norm:
                    textos_vistos_en_corrida.add(desc_norm)
                tarjetas_totales.append(item)
                agregadas += 1

            print(f"Página {num_pagina}: {agregadas} vacantes leídas (acumulado: {len(tarjetas_totales)})")

            if num_pagina == 1 and agregadas == 0:
                try:
                    muestra = page.evaluate(
                        "() => (document.body ? (document.body.innerText || '') : '').replace(/\\s+/g, ' ').trim().slice(0, 300)"
                    )
                    print(f"Diagnóstico P1 | URL: {page.url} | Title: {page.title()} | Texto: {muestra}")
                except Exception as e:
                    print(f"Diagnóstico P1 error: {e}")

            avanzado = False
            for selector in [
                "button:has-text('Next'):not([disabled])",
                "a:has-text('Next')",
                "button[aria-label*='Next' i]:not([disabled])",
            ]:
                try:
                    btn = page.locator(selector).first
                    if btn.count() > 0 and btn.is_visible() and btn.is_enabled():
                        btn.click(timeout=4000)
                        page.wait_for_timeout(2000)
                        avanzado = True
                        break
                except Exception:
                    continue

            if not avanzado:
                print("Fin de paginación: no se encontró el botón Next.")
                break

            num_pagina += 1
            if num_pagina > 40:
                print("Límite de seguridad de 40 páginas alcanzado.")
                break

        browser.close()

    return tarjetas_totales


def evaluar_vacante(vacante: dict) -> Tuple[EvaluacionVacante, bool]:
    prompt_usuario = (
        f"Título / ID: {vacante.get('id', '')}\n"
        f"URL: {vacante.get('url', '')}\n"
        f"Contenido detectado:\n{str(vacante.get('descripcion', ''))[:1500]}"
    )

    for modelo in (MODELO_EVALUACION, MODELO_RESPALDO):
        try:
            resp = client.models.generate_content(
                model=modelo,
                contents=prompt_usuario,
                config=types.GenerateContentConfig(
                    system_instruction=SYSTEM_PROMPT,
                    response_mime_type="application/json",
                    response_schema=EvaluacionVacante,
                    temperature=0.2,
                ),
            )
            if resp.parsed:
                return resp.parsed, True
            if resp.text:
                return EvaluacionVacante.model_validate_json(resp.text), True
        except Exception as e:
            msg_err = str(e)
            print(f"Aviso con modelo {modelo} en '{vacante.get('id', '')}': {msg_err[:220]}")
            if "429" in msg_err or "RESOURCE_EXHAUSTED" in msg_err:
                return EvaluacionVacante(
                    puntaje=0,
                    razon_corta="Cuota diaria de Gemini agotada; se reintentará en la próxima corrida.",
                    bullets_cv=[],
                    preguntas_entrevista=[],
                    resumen_perfil_adaptado="",
                ), False

    raise RuntimeError(f"No se pudo evaluar la vacante '{vacante.get('id', '')}' con Gemini.")


def calcular_proxima_ejecucion(intervalo_horas: int = 2) -> str:
    tz_col = timezone(timedelta(hours=-5))
    ahora_col = datetime.now(tz_col)
    proxima_col = ahora_col + timedelta(hours=intervalo_horas)
    delta = proxima_col - ahora_col
    total_mins = max(1, int(delta.total_seconds() // 60))
    horas = total_mins // 60
    minutos = total_mins % 60
    hora_str = proxima_col.strftime("%I:%M %p").lstrip("0")
    if horas > 0:
        return f"{horas}h {minutos:02d}m (aprox. {hora_str} hora Colombia)"
    return f"{minutos}m (aprox. {hora_str} hora Colombia)"


def main() -> None:
    vistos = cargar_vistos()
    tarjetas = obtener_vacantes()
    total_tablero = len(tarjetas)

    nuevas = []
    for t in tarjetas:
        clave = f"{t.get('id', '').strip()}|{t.get('url', '').strip()}"
        if clave not in vistos:
            nuevas.append(t)

    print(f"Total en tablero: {total_tablero} | Nuevas a revisar en este lote: {len(nuevas)}")

    aplicables_en_lote = 0
    evaluadas_llm = 0
    cuota_agotada = False

    for vacante in nuevas:
        clave = f"{vacante.get('id', '').strip()}|{vacante.get('url', '').strip()}"
        motivo_descarte = prefiltro_local(vacante)
        if motivo_descarte:
            print(f"[0/100] {vacante.get('id', '')} -> DESCARTAR (prefiltro: {motivo_descarte})")
            vistos.add(clave)
            continue

        if evaluadas_llm >= MAX_EVALUACIONES_POR_CORRIDA:
            print(f"Límite de {MAX_EVALUACIONES_POR_CORRIDA} evaluaciones por corrida alcanzado; quedan para la próxima.")
            break

        try:
            eval_res, exitosa = evaluar_vacante(vacante)
            if not exitosa:
                cuota_agotada = True
                print("Deteniendo llamadas a Gemini por cuota 429 agotada.")
                break

            evaluadas_llm += 1
            decision = "APLICAR" if eval_res.puntaje >= SCORE_MINIMO else "DESCARTAR"
            print(f"[{eval_res.puntaje}/100] {vacante.get('id', '')} -> {decision}")

            vistos.add(clave)

            if eval_res.puntaje >= SCORE_MINIMO:
                aplicables_en_lote += 1
                bullets = "\n".join(f"• {b}" for b in eval_res.bullets_cv[:5]) or "• Perfil adaptable al rol"
                preguntas = "\n".join(f"• {q}" for q in eval_res.preguntas_entrevista[:4]) or "• Disponibilidad y experiencia práctica"
                msg = (
                    f"\U0001f3af *Nueva vacante en Mercor ({eval_res.puntaje}/100)*\n"
                    f"\U0001f4cc *{vacante['id']}*\n"
                    f"\U0001f517 {vacante['url']}\n\n"
                    f"\U0001f4a1 *Por qué encajas:* {eval_res.razon_corta}\n\n"
                    f"\U0001f4c4 *Destaca en tu CV:*\n{bullets}\n\n"
                    f"\U0001f3a4 *Prepárate para estas preguntas:*\n{preguntas}"
                )
                enviar_telegram(msg)

                ruta_pdf = None
                try:
                    ruta_pdf = generar_pdf_cv(vacante, eval_res)
                    enviar_pdf_telegram(ruta_pdf, f"\U0001f4ce CV adaptado para: {vacante['id']}")
                except Exception as e_pdf:
                    print(f"Error generando/enviando PDF para '{vacante.get('id', '')}': {e_pdf}")
                finally:
                    if ruta_pdf and os.path.exists(ruta_pdf):
                        try:
                            os.remove(ruta_pdf)
                        except Exception:
                            pass

            time.sleep(6.0)
        except Exception as e:
            print(f"Error evaluando {vacante.get('id', '')}: {e}")

    guardar_vistos(vistos)
    proxima_eval = calcular_proxima_ejecucion(intervalo_horas=2)

    if total_tablero == 0:
        resumen = (
            f"\U0001f4ca *Resumen de escaneo Mercor*\n"
            f"\u2705 Ofertas evaluadas en este lote: *{evaluadas_llm}* (acumulado vistos: *{len(vistos)}* | tablero sin cargar en esta corrida)\n"
            f"\U0001f3af Vacantes recomendadas: *{aplicables_en_lote}*\n"
            f"\u23f3 Pendientes en tablero: *no disponible*\n"
            f"\U0001f552 Próxima evaluación en *{proxima_eval}*"
        )
    else:
        pendientes = max(0, total_tablero - len(vistos))
        resumen = (
            f"\U0001f4ca *Resumen de escaneo Mercor*\n"
            f"\u2705 Ofertas evaluadas en este lote: *{evaluadas_llm}* (acumulado: *{len(vistos)}/{total_tablero}*)\n"
            f"\U0001f3af Vacantes recomendadas: *{aplicables_en_lote}*\n"
            f"\u23f3 Pendientes en tablero: *{pendientes}*\n"
            f"\U0001f552 Próxima evaluación en *{proxima_eval}*"
        )

    if cuota_agotada:
        resumen += "\n\u26a0\ufe0f *Nota:* Se alcanzó el límite diario de cuota de Gemini; se retomará cuando se reinicie."

    enviar_telegram(resumen)


if __name__ == "__main__":
    main()
