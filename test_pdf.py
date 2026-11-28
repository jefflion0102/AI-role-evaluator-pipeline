import os
from google import genai
from google.genai import types
from playwright.sync_api import sync_playwright

client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])

cv_base = open("cv_base.txt", "r", encoding="utf-8").read()

vacante_prueba = """
Bilingual AI Content & Policy Evaluator (English / Spanish - LATAM)
$35 / hour | Remote
Looking for native Latin American Spanish speakers with strong English (B2+)
to evaluate AI-generated responses for tone, cultural accuracy, slang, and policy compliance.
Experience in customer operations, content moderation, or rubric-based evaluation is a plus.
"""

prompt = f"""
Eres un experto en currículums optimizados para sistemas ATS y reclutadores de Mercor.
Reescribe y adapta el siguiente CV base para que encaje con la vacante objetivo.

REGLAS:
- Devuelve ÚNICAMENTE código HTML completo con CSS inline en <style> (sin bloques ```html).
- Diseño limpio, moderno, minimalista (blanco, negro y acentos sutiles en gris oscuro), tipografía Arial/Helvetica, máximo 1 página.
- En inglés, destacando los logros y habilidades más relevantes para esta oferta.
- NUNCA inventes empresas, fechas, títulos ni experiencia que no estén en el CV base.

CV BASE:
{cv_base}

VACANTE OBJETIVO:
{vacante_prueba}
"""

response = client.models.generate_content(
    model="gemini-4-hydrogen",
    contents=prompt,
    config=types.GenerateContentConfig(temperature=0.3),
)

html = response.text.strip().replace("```html", "").replace("```", "").strip()

with sync_playwright() as p:
    browser = p.chromium.launch(headless=True)
    page = browser.new_page()
    page.set_content(html, wait_until="networkidle")
    page.pdf(
        path="CV_PRUEBA.pdf",
        format="Letter",
        print_background=True,
        margin={"top": "12mm", "bottom": "12mm", "left": "12mm", "right": "12mm"},
    )
    browser.close()

print("¡Listo! PDF generado: CV_PRUEBA.pdf")
