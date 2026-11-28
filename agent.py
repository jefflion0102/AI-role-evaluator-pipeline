import json
import os
import re
import time
from datetime import datetime, timezone, timedelta
import requests
from pydantic import BaseModel
from playwright.sync_api import sync_playwright
from google import genai
from google.genai import types

# --- CONFIGURACIÓN ---
MERCOR_URL = "https://work.mercor.com/explore"
SCORE_MINIMO = 60
MAX_PAGINAS = 25
MAX_NUEVAS_POR_CORRIDA = 40
SEEN_FILE = "seen_jobs.json"
PROFILE_FILE = "profile.json"
CV_BASE_FILE = "cv_base.txt"

MODELOS_EVALUACION = ["gemini-3.5-flash-lite", "gemini-3.8-flash"]
MODELOS_CV = ["gemini-3.5-flash-lite", "gemini-3.8-flash"]

GEMINI_API_KEY = os.environ["GEMINI_API_KEY"].strip().strip('`"')
TELEGRAM_TOKEN = re.sub(r"\s+", "", os.environ["TELEGRAM_TOKEN"].strip().strip('`"'))
TELEGRAM_CHAT_ID = os.environ["TELEGRAM_CHAT_ID"].strip().strip('`"')

client = genai.Client(api_key=GEMINI_API_KEY)

SYSTEM_PROMPT = """
Eres un agente reclutador personal estratégico para la plataforma Mercor, diseñado para maximizar oportunidades reales y accesibles para un candidato en Bogotá, Colombia (español nativo, inglés B2, tecnólogo en Electrónica e Instrumentación Industrial del SENA, con experiencia en evaluación de IA, rúbricas/QA, redacción de flujos, atención al cliente/operaciones y automatización con Python, Playwright, Gemini y GitHub Actions).

Tu objetivo es NO descartar oportunidades viables por ser conservadores en exceso, manteniendo filtros duros solo cuando exista un bloqueo real.

CRITERIOS Y REGLAS DE EVALUACIÓN:
1. BLOQUEO GEOGRÁFICO ESTRICTO: Si la vacante exige explícitamente residencia o permiso de trabajo en un país distinto a Colombia (ej. "US Only", "US-based", "UK Only", "EU Only", "Canada only") y NO admite candidatos remotos desde Latinoamérica o a nivel global, asigna puntaje 0 y aplicar = false.
2. BLOQUEO POR TÍTULO O LICENCIA REGULADA: Si exige un título profesional, colegiatura o licencia específica que el candidato no tiene (ej. PhD, Medicina/MD, Enfermería RN/LPN, Derecho/JD, Ingeniería colegiada con licencia profesional, Finanzas/Trading regulado o especialidades médicas), asigna puntaje bajo (<30) y aplicar = false.
3. EVALUACIÓN POR TAREA REAL, NO POR TÍTULO: Lee la descripción completa y evalúa lo que realmente se hace en el día a día, no solo el nombre del puesto. Títulos como "Film & Video Craft Expert", "Domain Specialist" o "Researcher" pueden ocultar tareas accesibles (revisión visual de videos/imágenes generadas por IA, color/consistencia, etiquetado, QA, redacción, evaluación de prompts/respuestas o pruebas de producto).
4. TAREAS SENCILLAS Y ACCESIBLES FUERA DEL NICHO PRINCIPAL: Valora positivamente las vacantes que consisten en tareas sencillas, repetitivas, de observación/revisión visual, pruebas cortas, evaluación de respuestas de IA, etiquetado, transcripción/edición ligera o flujos guiados que no exijan experiencia previa profunda en ese nicho específico. Aunque no coincidan con su campo principal, si son accesibles y sin bloqueos geográficos ni de título, asígnales un puntaje competitivo (típicamente entre 62 y 82) y aplicar = true para que el candidato decida.
5. ALTA PRIORIDAD EN SU PERFIL: Otorga puntajes altos (80–98) y aplicar = true a roles remotos globales/LATAM, bilingües ES/EN, evaluación de IA, rúbricas y QA, redacción/documentación técnica o de procesos, soporte/operaciones/políticas, automatización/QA de software o inspección visual/técnica.
6. VERACIDAD ESTRICTA EN CV Y ENTREVISTA: Nunca inventes títulos, empresas ni experiencia que no estén en el perfil o CV base del candidato. En `bullets_cv`, conecta habilidades reales y transferibles (atención al detalle, QA/rúbricas, redacción estructurada, resolución de problemas, análisis de flujos) sin fabricar historial. Las `preguntas_entrevista` deben ir en inglés, alineadas con las entrevistas de IA de Mercor y enfocadas en cómo el candidato abordaría las tareas del rol.
"""


class EvaluacionVacante(BaseModel):
    puntaje: int
    aplicar: bool
    razon_corta: str
    bullets_cv: list[str]
    preguntas_entrevista: list[str]


def cargar_json(ruta, default):
    if not os.path.exists(ruta):
        return default
    with open(ruta, "r", encoding="utf-8-sig") as f:
        return json.load(f)


def guardar_json(ruta, data):
    with open(ruta, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def limpiar_url(raw_url, fallback="https://work.mercor.com/explore"):
    if not raw_url:
        return fallback
    s = str(raw_url).strip()
    match = re.search(r"\]\((https?://[^)\s]+)\)", s)
    if match:
        s = match.group(1)
    s = s.strip("[]()\"' ")
    urls = re.findall(r"https?://[^\s\]\)\"']+", s)
    if urls:
        return urls[-1]
    if s.startswith("/"):
        return f"https://work.mercor.com{s}"
    return s if s.startswith("http") else fallback


def obtener_vacantes(vistos):
    """Recorre las páginas de Mercor y solo abre el detalle de las vacantes nuevas."""
    tarjetas_totales = []
    ids_en_esta_corrida = set()
    url_base = limpiar_url(MERCOR_URL)

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page()
        page.goto(url_base, wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(5000)

        try:
            page.get_by_role("button", name="Reject All").click(timeout=2500)
        except Exception:
            pass

        # Esperar activamente a que rendericen las tarjetas de vacantes en el tablero
        cargado = False
        for intento in range(6):
            try:
                page.wait_for_function(
                    """() => {
                        const t = document.body ? (document.body.innerText || '') : '';
                        return t.includes('/ hour') || t.includes('/ task');
                    }""",
                    timeout=3500,
                )
                cargado = True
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

        if not cargado:
            print("Aviso: no se detectaron textos '/ hour' o '/ task' antes de iniciar paginación.")

        for num_pagina in range(1, MAX_PAGINAS + 1):
            try:
                for _ in range(3):
                    page.evaluate("window.scrollBy(0, Math.floor(window.innerHeight * 0.85))")
                    page.wait_for_timeout(500)
                page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
                page.wait_for_timeout(900)
            except Exception:
                page.wait_for_timeout(2000)

            tarjetas_pagina = page.evaluate(r"""() => {
                const resultados = [];
                const vistosLocal = new Set();
                const elementos = document.querySelectorAll('a, div[role="button"], div.cursor-pointer, div');

                for (const el of elementos) {
                    const texto = (el.innerText || '').trim();
                    if (!texto || texto.length < 15 || texto.length > 350) continue;
                    if (!texto.includes('/ hour') && !texto.includes('/ task')) continue;
                    if ((texto.match(/\/ (hour|task)/g) || []).length > 1) continue;

                    const primeraLinea = texto.split('\n')[0].trim();
                    if (primeraLinea.startsWith('$')) continue;
                    if (vistosLocal.has(primeraLinea)) continue;
                    vistosLocal.add(primeraLinea);

                    const linkEl = el.tagName === 'A' ? el : (el.closest('a') || el.querySelector('a'));
                    const href = linkEl ? (linkEl.getAttribute('href') || '') : '';
                    resultados.push({
                        id: primeraLinea,
                        url: href,
                        contenido: texto
                    });
                }
                return resultados;
            }""")

            agregadas = 0
            for t in tarjetas_pagina:
                t["url"] = limpiar_url(t.get("url"), fallback=url_base)
                if t["id"] not in ids_en_esta_corrida:
                    ids_en_esta_corrida.add(t["id"])
                    tarjetas_totales.append(t)
                    agregadas += 1

            print(f"Página {num_pagina}: {agregadas} vacantes leídas (acumulado: {len(tarjetas_totales)})")

            try:
                page.wait_for_load_state("domcontentloaded", timeout=10000)
            except Exception:
                pass

            next_locator = page.locator(
                'button:has-text("Next"), a:has-text("Next"), [role="button"]:has-text("Next")'
            )
            total_next = next_locator.count()
            if total_next == 0:
                print("Fin de paginación: no se encontró el botón Next.")
                break

            avanzado = False
            for idx in range(total_next - 1, -1, -1):
                candidato = next_locator.nth(idx)
                try:
                    if not candidato.is_visible():
                        continue
                    aria_disabled = candidato.get_attribute("aria-disabled")
                    disabled_attr = candidato.get_attribute("disabled")
                    if aria_disabled == "true" or disabled_attr is not None or candidato.is_disabled():
                        continue
                    candidato.scroll_into_view_if_needed(timeout=5000)
                    page.wait_for_timeout(400)
                    candidato.click(timeout=5000)
                    page.wait_for_timeout(3500)
                    avanzado = True
                    break
                except Exception:
                    continue

            if not avanzado:
                print("Fin de paginación: no se pudo activar un botón Next habilitado.")
                break

        nuevas = [v for v in tarjetas_totales if v["id"] not in vistos][:MAX_NUEVAS_POR_CORRIDA]
        print(f"Total en tablero: {len(tarjetas_totales)} | Nuevas a revisar en este lote: {len(nuevas)}")

        vacantes_con_detalle = []
        for v in nuevas:
            detalle_url = limpiar_url(v.get("url"), fallback=url_base)
            v["url"] = detalle_url
            if detalle_url != url_base:
                detalle_page = None
                try:
                    detalle_page = browser.new_page()
                    detalle_page.goto(detalle_url, wait_until="domcontentloaded", timeout=30000)
                    detalle_page.wait_for_timeout(2500)
                    texto_completo = detalle_page.evaluate("() => document.body.innerText || ''").strip()
                    if len(texto_completo) > len(v["contenido"]):
                        v["contenido"] = texto_completo[:4000]
                except Exception as e:
                    print(f"No se pudo leer detalle de {v['id']}: {e}")
                finally:
                    if detalle_page is not None:
                        try:
                            detalle_page.close()
                        except Exception:
                            pass
            vacantes_con_detalle.append(v)

        browser.close()
    return vacantes_con_detalle, len(tarjetas_totales)


def evaluar_con_llm(perfil, vacante):
    """Envía el perfil y la vacante completa a Gemini para evaluación estructurada."""
    prompt = f"""
    PERFIL DEL CANDIDATO:
    {json.dumps(perfil, ensure_ascii=False)}

    VACANTE ENCONTRADA (DESCRIPCIÓN COMPLETA):
    {vacante['contenido']}
    """

    ultimo_error = None
    for modelo in MODELOS_EVALUACION:
        try:
            response = client.models.generate_content(
                model=modelo,
                contents=prompt,
                config=types.GenerateContentConfig(
                    system_instruction=SYSTEM_PROMPT,
                    response_mime_type="application/json",
                    response_schema=EvaluacionVacante,
                    temperature=0.2,
                ),
            )
            return EvaluacionVacante.model_validate_json(response.text)
        except Exception as e:
            ultimo_error = e
            print(f"Modelo {modelo} falló evaluando vacante ({e}), probando respaldo...")
            time.sleep(2)

    raise RuntimeError(f"Ningún modelo pudo evaluar la vacante: {ultimo_error}")


def adaptar_cv_html(cv_base, vacante):
    """Genera un CV en HTML/CSS de 1 página adaptado estratégicamente a la vacante."""
    prompt = f"""
    Eres un experto en currículums optimizados para sistemas ATS y reclutadores de Mercor.
    Adapta estratégicamente el CV base para que parezca hecho a la medida de la vacante objetivo.

    REGLAS DE ADAPTACIÓN OBLIGATORIAS:
1. TITULAR (HEADLINE): Agrega o cambia el subtítulo debajo del nombre para que coincida exactamente con el rol de la vacante.
2. PROFESSIONAL SUMMARY: Máximo 3 líneas, enfocado en los requisitos y palabras clave exactas de esta oferta.
3. CORE SKILLS: Incluye ÚNICAMENTE las habilidades relevantes para esta vacante (máximo 4 líneas compactas). ELIMINA por completo cualquier mención a redes sociales (Instagram, TikTok, Reddit, Discord, X, YouTube, Facebook) o cultura de internet, A MENOS QUE la vacante pida explícitamente redes sociales, memes o moderación de comunidades.
4. EXPERIENCIA Y PROYECTOS: Máximo 2 a 3 bullets concisos por rol, resaltando lo más pertinente a la oferta (ej. evaluación de IA, rúbricas y QA; operaciones, políticas y resolución de disputas; o integración de sistemas, inspección, diagnóstico de fallas y automatización en Python/Playwright/Gemini/GitHub Actions). Omite detalles que no sumen al rol.
5. VERACIDAD: NUNCA inventes empresas, fechas, títulos ni experiencia que no estén en el CV base.
6. FORMATO ESTRICTO (1 SOLA PÁGINA): Devuelve ÚNICAMENTE código HTML completo con CSS inline en <style> (sin bloques ```html).
  - Diseño limpio, minimalista, blanco y negro, en el idioma de la vacante.
  - Usa font-family: Arial, Helvetica, sans-serif; font-size: 9pt; line-height: 1.22; margin: 0; padding: 0;.
  - Títulos de sección compactos (margin-top: 7px; margin-bottom: 3px; border-bottom: 1px solid #000; font-size: 10pt;).
  - Todas las experiencias y proyectos DEBEN usar <ul> con <li> y viñetas visibles (margin: 2px 0; padding-left: 16px;).
  - Aplica white-space: nowrap; a todas las fechas para que nunca se partan en dos líneas.
  - Todo el contenido (incluyendo EDUCATION) DEBE caber en una sola página tamaño Letter.

    CV BASE DEL CANDIDATO:
    {cv_base}

    VACANTE OBJETIVO (DESCRIPCIÓN COMPLETA):
    {vacante['contenido']}
    """
    ultimo_error = None
    for modelo in MODELOS_CV:
        try:
            response = client.models.generate_content(
                model=modelo,
                contents=prompt,
                config=types.GenerateContentConfig(temperature=0.3),
            )
            return response.text.strip().replace("```html", "").replace("```", "").strip()
        except Exception as e:
            ultimo_error = e
            print(f"Modelo {modelo} falló generando el CV ({e}), probando respaldo...")
            time.sleep(2)
    raise RuntimeError(f"Ningún modelo pudo generar el CV en este momento: {ultimo_error}")


def guardar_html_como_pdf(html_str, ruta_pdf):
    """Convierte el HTML en PDF ajustando la escala automáticamente para garantizar 1 sola página."""
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page(viewport={"width": 816, "height": 1056})
        page.set_content(html_str, wait_until="load")

        altura_contenido = page.evaluate("() => document.body.scrollHeight")
        altura_maxima = 970
        escala = 1.0 if altura_contenido <= altura_maxima else max(0.75, round(altura_maxima / altura_contenido, 2))

        page.pdf(
            path=ruta_pdf,
            format="Letter",
            scale=escala,
            print_background=True,
            margin={"top": "9mm", "bottom": "9mm", "left": "10mm", "right": "10mm"},
        )
        browser.close()


def _limpiar_token_telegram(raw_token):
    s = str(raw_token or "").strip()
    m = re.search(r"(\d+:[A-Za-z0-9_-]{20,})", s)
    if m:
        return m.group(1)
    return re.sub(r"[^A-Za-z0-9:_-]", "", s)


def enviar_telegram(texto):
    token_ok = _limpiar_token_telegram(TELEGRAM_TOKEN)
    chat_ok = str(TELEGRAM_CHAT_ID or "").strip()
    url = "https://api.telegram.org/bot" + token_ok + "/sendMessage"
    payload = {"chat_id": chat_ok, "text": texto, "parse_mode": "Markdown"}
    resp = requests.post(url, json=payload, timeout=15)
    if not resp.ok:
        payload.pop("parse_mode", None)
        resp = requests.post(url, json=payload, timeout=15)
    if not resp.ok:
        print(f"Telegram sendMessage falló ({resp.status_code}): {resp.text}")

def enviar_pdf_telegram(ruta_pdf, caption):
    token_ok = _limpiar_token_telegram(TELEGRAM_TOKEN)
    chat_ok = str(TELEGRAM_CHAT_ID or "").strip()
    url = "https://api.telegram.org/bot" + token_ok + "/sendDocument"
    with open(ruta_pdf, "rb") as f:
        resp = requests.post(
            url,
            data={"chat_id": chat_ok, "caption": caption[:1024]},
            files={"document": f},
            timeout=30,
        )
    if not resp.ok:
        print(f"Telegram sendDocument falló ({resp.status_code}): {resp.text}")

def calcular_proxima_ejecucion(intervalo_horas=2):
    ahora_utc = datetime.now(timezone.utc)
    bloque_actual = (ahora_utc.hour // intervalo_horas) * intervalo_horas
    proxima_utc = ahora_utc.replace(hour=bloque_actual, minute=0, second=0, microsecond=0) + timedelta(hours=intervalo_horas)
    restante = proxima_utc - ahora_utc
    minutos_totales = max(1, int(restante.total_seconds() // 60))
    horas = minutos_totales // 60
    minutos = minutos_totales % 60
    hora_col = proxima_utc.astimezone(timezone(timedelta(hours=-5))).strftime("%I:%M %p")

    if horas > 0 and minutos > 0:
        tiempo_str = f"{horas}h {minutos}m"
    elif horas > 0:
        tiempo_str = f"{horas}h"
    else:
        tiempo_str = f"{minutos}m"

    return f"{tiempo_str} (aprox. {hora_col} hora Colombia)"


def main():
    perfil = cargar_json(PROFILE_FILE, {})
    vistos = set(cargar_json(SEEN_FILE, []))
    cv_base = open(CV_BASE_FILE, "r", encoding="utf-8-sig").read() if os.path.exists(CV_BASE_FILE) else ""

    nuevas, total_tablero = obtener_vacantes(vistos)
    aplicables_en_lote = 0

    for vacante in nuevas:
        ruta_pdf = None
        try:
            eval_res = evaluar_con_llm(perfil, vacante)
            vistos.add(vacante["id"])
            guardar_json(SEEN_FILE, sorted(list(vistos)))
            print(f"[{eval_res.puntaje}/100] {vacante['id']} -> {'APLICAR' if eval_res.aplicar else 'DESCARTAR'}")

            if eval_res.aplicar and eval_res.puntaje >= SCORE_MINIMO:
                aplicables_en_lote += 1
                bullets = "\n".join([f"• {b}" for b in eval_res.bullets_cv])
                preguntas = "\n".join([f"- {q}" for q in eval_res.preguntas_entrevista])

                msg = (
                    f"\U0001f3af *Nueva vacante en Mercor ({eval_res.puntaje}/100)*\n"
                    f"\U0001f4cc *{vacante['id']}*\n"
                    f"\U0001f517 {vacante['url']}\n\n"
                    f"\U0001f4a1 *Por qué encajas:* {eval_res.razon_corta}\n\n"
                    f"\U0001f4c4 *Destaca en tu CV:*\n{bullets}\n\n"
                    f"\U0001f3a4 *Prepárate para estas preguntas:*\n{preguntas}"
                )
                enviar_telegram(msg)

                if cv_base:
                    nombre_limpio = "".join(c if c.isalnum() else "_" for c in vacante["id"])[:35]
                    ruta_pdf = f"CV_{nombre_limpio}.pdf"
                    html_cv = adaptar_cv_html(cv_base, vacante)
                    guardar_html_como_pdf(html_cv, ruta_pdf)
                    enviar_pdf_telegram(ruta_pdf, f"📎 CV adaptado para: {vacante['id']}")
        except Exception as e:
            print(f"Error evaluando {vacante['id']}: {e}")
        finally:
            if ruta_pdf and os.path.exists(ruta_pdf):
                try:
                    os.remove(ruta_pdf)
                except Exception:
                    pass

        time.sleep(4.5)

    pendientes = max(0, total_tablero - len(vistos))
    proxima_eval = calcular_proxima_ejecucion(intervalo_horas=2)
    resumen = (
        f"\U0001f4ca *Resumen de escaneo Mercor*\n"
        f"\u2705 Ofertas evaluadas en este lote: *{len(nuevas)}* (acumulado: *{len(vistos)}/{total_tablero}*)\n"
        f"\U0001f3af Vacantes recomendadas: *{aplicables_en_lote}*\n"
        f"\u23f3 Pendientes en tablero: *{pendientes}*\n"
        f"\U0001f552 Próxima evaluación en *{proxima_eval}*"
    )
    enviar_telegram(resumen)


if __name__ == "__main__":
    main()
