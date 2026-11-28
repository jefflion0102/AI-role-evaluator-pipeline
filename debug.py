from playwright.sync_api import sync_playwright

with sync_playwright() as p:
    browser = p.chromium.launch(headless=True)
    page = browser.new_page()
    page.goto("https://work.mercor.com/explore", wait_until="networkidle", timeout=60000)
    page.wait_for_timeout(4000)

    print("URL final:", page.url)
    print("Título:", page.title())

    # Guarda una foto de lo que ve el agente
    page.screenshot(path="debug.png", full_page=False)

    # Muestra los primeros 15 enlaces que existen en la página
    enlaces = page.locator("a").all()
    print(f"Total de enlaces <a> encontrados: {len(enlaces)}")
    for el in enlaces[:15]:
        print(" ->", el.get_attribute("href"), "|", el.inner_text().strip()[:40])

    browser.close()
    