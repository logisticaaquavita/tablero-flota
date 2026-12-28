"""
Bot YPF Ruta -> Tablero de comando (Aqua Vita - Logística)

Qué hace:
  1. Abre Chrome, inicia sesión en analiticaruta.com con el usuario y la clave
     guardados en el archivo config.env (en TU PC, nunca en el código).
  2. Entra a "Uso de flota" y captura los datos que el portal descarga
     (respuestas JSON de su API interna) y las tablas que se ven en pantalla.
  3. Guarda todo en datos.js, que lee el tablero (dashboard.html).
  4. Repite cada INTERVALO_MIN minutos.

Además guarda en la carpeta "captura/" las respuestas crudas del portal,
para poder ajustar el tablero a los campos reales.

Uso:
  python ypf_ruta_bot.py            -> corre en bucle
  python ypf_ruta_bot.py --una-vez  -> una sola actualización (para probar)
  python ypf_ruta_bot.py --ver      -> muestra el navegador (para ver qué pasa)
"""

import json
import os
import re
import sys
import time
from datetime import datetime
from io import StringIO
from pathlib import Path

from dotenv import load_dotenv
from selenium import webdriver
from selenium.common.exceptions import TimeoutException, WebDriverException
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait

BASE = Path(__file__).resolve().parent
load_dotenv(BASE / "config.env")

USUARIO = os.getenv("YPF_USUARIO", "").strip()
CLAVE = os.getenv("YPF_CLAVE", "").strip()
# YPF en Ruta (Suministro / Tarjetas) puede tener otro usuario o clave que el Centro de Monitoreo
RUTA_USUARIO = os.getenv("YPF_RUTA_USUARIO", "").strip() or USUARIO
RUTA_CLAVE = os.getenv("YPF_RUTA_CLAVE", "").strip() or CLAVE
INTERVALO_MIN = int(os.getenv("INTERVALO_MIN", "15"))
def limpiar_url(u):
    """Corrige errores comunes al pegar direcciones: comillas, espacios, falta de https://"""
    u = u.strip().strip('"').strip("'").replace(" ", "")
    if u and not u.lower().startswith(("http://", "https://")):
        u = "https://" + u
    return u


URL_LOGIN = limpiar_url(os.getenv("URL_LOGIN", "https://www.analiticaruta.com/"))
# Una o varias vistas del portal (uso de flota, cargas, manejo...).
# Se leen directo de config.env para aceptar direcciones en varias líneas,
# separadas por coma o espacio, aunque haya texto de más.
def leer_urls_datos():
    texto = ""
    try:
        texto = (BASE / "config.env").read_text(encoding="utf-8", errors="ignore")
    except FileNotFoundError:
        pass
    m = re.search(r"^URLS?_DATOS\s*=(.*?)(?=^[A-Z_]+\s*=|\Z)", texto, re.S | re.M)
    bloque = m.group(1) if m else ""
    urls = re.findall(r"https?://[^\s,;\"']+", bloque)
    vistos, salida = set(), []
    for u in urls:
        if u not in vistos:
            vistos.add(u)
            salida.append(u)
    return salida or ["https://www.analiticaruta.com/Dashboard/Index?view=FleetUse"]


URLS_DATOS = leer_urls_datos()
ESPERA_CARGA_SEG = int(os.getenv("ESPERA_CARGA_SEG", "15"))

DIR_CAPTURA = BASE / "captura"
ARCHIVO_DATOS = BASE / "datos.js"
ARCHIVO_LOG = BASE / "bot.log"

VER_NAVEGADOR = "--ver" in sys.argv
UNA_VEZ = "--una-vez" in sys.argv


# ----------------------------------------------------------------- utilidades
def log(msg):
    linea = f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {msg}"
    print(linea)
    with open(ARCHIVO_LOG, "a", encoding="utf-8") as f:
        f.write(linea + "\n")


def cerrar_chrome_del_bot():
    """Cierra los Chrome que hayan quedado abiertos de una corrida anterior del bot
    (solo los que usan la carpeta perfil_chrome; el Chrome personal no se toca)."""
    import subprocess
    if os.name != "nt":
        return
    ps = ("Get-CimInstance Win32_Process -Filter \"Name='chrome.exe'\" | "
          "Where-Object { $_.CommandLine -like '*perfil_chrome*' } | "
          "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }")
    try:
        subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, timeout=30)
    except Exception:
        pass
    time.sleep(2)
    for f in ("lockfile", "SingletonLock", "SingletonCookie", "SingletonSocket", "DevToolsActivePort"):
        try:
            (BASE / "perfil_chrome" / f).unlink()
        except Exception:
            pass


def crear_driver():
    for intento in range(3):
        try:
            return _crear_driver()
        except WebDriverException as e:
            log(f"Chrome no arrancó (intento {intento + 1}/3): {str(e).splitlines()[0][:120]} — cerrando Chrome viejo del bot")
            cerrar_chrome_del_bot()
            time.sleep(3)
    return _crear_driver()


def _crear_driver():
    opts = webdriver.ChromeOptions()
    if not VER_NAVEGADOR:
        opts.add_argument("--headless=new")
    opts.add_argument("--window-size=1600,1000")
    opts.add_argument("--disable-gpu")
    opts.add_argument("--lang=es-AR")
    if os.name != "nt":  # en la nube (Linux / GitHub Actions)
        opts.add_argument("--no-sandbox")
        opts.add_argument("--disable-dev-shm-usage")
        opts.add_argument("--password-store=basic")  # cookies portables entre corridas
    # Perfil propio del bot: mantiene la sesión entre corridas
    opts.add_argument(f"--user-data-dir={BASE / 'perfil_chrome'}")
    # Registro de red para capturar las respuestas de la API del portal
    opts.set_capability("goog:loggingPrefs", {"performance": "ALL"})
    driver = webdriver.Chrome(options=opts)
    driver.execute_cdp_cmd("Network.enable", {})
    return driver


def visible(el):
    try:
        return el.is_displayed() and el.is_enabled()
    except WebDriverException:
        return False


# ------------------------------------------------------------------- login
def hay_formulario_login(driver):
    return any(visible(e) for e in driver.find_elements(By.CSS_SELECTOR, "input[type=password]"))


def boton_sign_in(driver):
    """Pantalla previa de monitoreoruta.com: botón 'Sign in' que lleva al login de YPF."""
    for sel in ("#smalActionLogin", "button.signin-button"):
        for e in driver.find_elements(By.CSS_SELECTOR, sel):
            if visible(e):
                return e
    return None


def clic_boton(driver, textos):
    """Hace clic en el primer botón visible cuyo texto contenga alguna de las palabras."""
    for e in driver.find_elements(By.CSS_SELECTOR, "button, input[type=submit], a[role=button], [type=button]"):
        try:
            t = (e.text or e.get_attribute("value") or "").strip().lower()
        except WebDriverException:
            continue
        if visible(e) and any(x in t for x in textos):
            try:
                e.click()
            except WebDriverException:
                driver.execute_script("arguments[0].click();", e)
            return True
    return False


def campo_email_solo(driver):
    """Primer paso del login de YPF: solo pide email (sin campo de contraseña visible)."""
    if hay_formulario_login(driver):
        return None
    for e in driver.find_elements(By.CSS_SELECTOR, "input[type=email], input[type=text], input:not([type])"):
        if visible(e):
            return e
    return None


COMILLAS = "\"'“”"


def diagnostico_email(driver, campo, usuario):
    """Explica por qué YPF no aceptó el email, sin mostrarlo (el registro de Actions es público)."""
    forma = "parece un email" if re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", usuario) else "NO parece un email"
    log(f"  YPF_USUARIO: {forma} · arrobas: {usuario.count('@')} · con espacios: {'sí' if len(usuario.split()) > 1 else 'no'}"
        f" · con comillas: {'sí' if usuario.strip(COMILLAS) != usuario else 'no'}")
    try:
        escrito = campo.get_attribute("value") or ""
        valido = driver.execute_script("return arguments[0].validity ? arguments[0].validity.valid : null;", campo)
        log(f"  campo de email: {'igual a YPF_USUARIO' if escrito == usuario else 'distinto de YPF_USUARIO'} · válido para el navegador: {valido}")
    except WebDriverException:
        log("  el campo de email ya no está en la página")
    try:
        txt = driver.find_element(By.TAG_NAME, "body").text
        if usuario:
            txt = re.sub(re.escape(usuario), "<usuario>", txt, flags=re.I)
        txt = re.sub(r"\S+@\S+", "<email>", txt)[:300].replace("\n", " / ")
        pagina = re.sub(r"[?#].*", "", driver.current_url)
        log(f"  página: {pagina} · texto: {txt}")
    except WebDriverException:
        pass


SSO_YPF_EN_RUTA = "https://produccionypfyer.everilion.com/ilionMVC/custom/YPF/AuthServices/SignIn"


def asegurar_sesion(driver, url):
    """Si la página pide login, lo resuelve: botón 'Sign in' -> email -> Continuar -> contraseña."""
    usuario, clave = (RUTA_USUARIO, RUTA_CLAVE) if "everilion" in url else (USUARIO, CLAVE)
    # El portal YPF en Ruta (everilion) no acepta el usuario en su propio login:
    # hay que entrar por el login unificado de YPF (ssoaut.ypf.com).
    log(f"  página: {re.sub(r'[?#].*', '', driver.current_url)}")
    if "everilion.com" in driver.current_url and ("account/" in driver.current_url.lower() or hay_formulario_login(driver)):
        log("YPF en Ruta: entrando por el login unificado de YPF...")
        driver.get(SSO_YPF_EN_RUTA)
        time.sleep(4)
    btn = boton_sign_in(driver)
    if btn:
        log("Pantalla de inicio: entrando al login de YPF...")
        btn.click()
        try:  # espera el campo de email o el de contraseña
            WebDriverWait(driver, 25).until(lambda d: hay_formulario_login(d) or campo_email_solo(d))
        except TimeoutException:
            driver.save_screenshot(str(DIR_CAPTURA / "error_login_ypf.png"))
            raise RuntimeError("No apareció el login de YPF. Mirá captura/error_login_ypf.png")

    if "id.ypf.com" not in driver.current_url and not hay_formulario_login(driver):
        return False  # ya hay sesión

    # Paso 1: email + Continuar
    email = campo_email_solo(driver)
    if email:
        if not USUARIO or not CLAVE:
            raise SystemExit("Falta YPF_USUARIO o YPF_CLAVE en config.env")
        log("Login YPF paso 1: email")
        email.clear()
        email.send_keys(usuario)
        if not clic_boton(driver, ["continuar", "siguiente", "next", "continue"]):
            email.send_keys(Keys.ENTER)
        try:
            WebDriverWait(driver, 25).until(lambda d: hay_formulario_login(d))
        except TimeoutException:
            driver.save_screenshot(str(DIR_CAPTURA / "error_login_ypf.png"))
            diagnostico_email(driver, email, usuario)
            raise RuntimeError("Después del email no apareció la contraseña. Mirá captura/error_login_ypf.png")

    # Paso 2: contraseña (en YPF en Ruta la pantalla trae email y contraseña juntos y el botón dice "Continuar")
    if hay_formulario_login(driver):
        # en YPF en Ruta un solo intento: muchos intentos fallidos pueden bloquear la cuenta
        for intento in ((1,) if "everilion" in url else (1, 2)):
            log(f"Login YPF paso 2: contraseña (intento {intento})")
            clave_el = next(e for e in driver.find_elements(By.CSS_SELECTOR, "input[type=password]") if visible(e))
            for e in driver.find_elements(By.CSS_SELECTOR, "input[type=email], input[type=text], input:not([type])"):
                if visible(e) and (e.get_attribute("value") or "").strip() != usuario:
                    e.clear()
                    e.send_keys(usuario)
            clave_el.clear()
            if intento == 1:
                clave_el.send_keys(clave)
            else:   # segundo intento: tecla por tecla, como una persona
                clave_el.click()
                for ch in clave:
                    clave_el.send_keys(ch); time.sleep(0.05)
            time.sleep(0.8)
            ok_valores = driver.execute_script(
                "const p=[...document.querySelectorAll('input[type=password]')].find(e=>e.offsetParent);"
                "const u=[...document.querySelectorAll('input[type=email],input[type=text],input:not([type])')].filter(e=>e.offsetParent);"
                "return [p ? p.value.length : -1, u.map(e=>e.value===arguments[0])];", usuario)
            log(f"  largo de la clave tipeada: {ok_valores[0]} de {len(clave)} · usuario correcto: {ok_valores[1]}")
            if not clic_boton(driver, ["continuar", "iniciar", "ingresar", "entrar", "sign in", "log in", "login", "acceder"]):
                clave_el.send_keys(Keys.ENTER)
            try:
                WebDriverWait(driver, 30).until(lambda d: "id.ypf.com" not in d.current_url and "ssoaut.ypf.com" not in d.current_url and not hay_formulario_login(d))
                break
            except TimeoutException:
                driver.save_screenshot(str(DIR_CAPTURA / "error_login_ypf.png"))
                try:
                    forms = driver.execute_script(
                        "return [...document.forms].map(f=>({accion:(f.action||'').replace(/[?#].*/,''),"
                        "campos:[...f.elements].map(e=>(e.type||e.tagName)+':'+(e.name||e.id)+(e.offsetParent?'':'(oculto)'))}))")
                    txt = driver.find_element(By.TAG_NAME, "body").text.replace(usuario, "<usuario>")[:300].replace("\n", " / ")
                    log(f"  login no terminó en {re.sub(r'[?#].*', '', driver.current_url)} · formularios: {forms} · texto: {txt}")
                except Exception:
                    pass
                if intento == 2 or "everilion" in url or not hay_formulario_login(driver):
                    raise RuntimeError("El login de YPF no terminó: YPF respondió usuario o contraseña incorrectos")
        log("Sesión iniciada")
        driver.get_log("performance")
        driver.get(url)
        time.sleep(3)
        return True
    return False


def iniciar_sesion(driver):
    if not USUARIO or not CLAVE:
        raise SystemExit("Falta YPF_USUARIO o YPF_CLAVE en config.env")

    clave_el = next(e for e in driver.find_elements(By.CSS_SELECTOR, "input[type=password]") if visible(e))
    # El campo de usuario es el último input de texto/email visible antes de la clave
    candidatos = [
        e for e in driver.find_elements(
            By.CSS_SELECTOR,
            "input[type=text], input[type=email], input:not([type])",
        )
        if visible(e)
    ]
    if not candidatos:
        raise RuntimeError("No encontré el campo de usuario en la pantalla de login")
    usuario_el = candidatos[0]
    for c in candidatos:  # el más cercano por encima de la clave
        if c.location["y"] <= clave_el.location["y"]:
            usuario_el = c

    usuario_el.clear()
    usuario_el.send_keys(USUARIO)
    clave_el.clear()
    clave_el.send_keys(CLAVE)
    clave_el.send_keys(Keys.ENTER)
    log("Login enviado, esperando...")

    try:
        WebDriverWait(driver, 30).until(lambda d: not hay_formulario_login(d))
    except TimeoutException:
        driver.save_screenshot(str(DIR_CAPTURA / f"error_login_{nombre_vista(driver.current_url)[:40].replace('/', '_')}.png"))
        raise RuntimeError(
            "El login no avanzó (¿usuario/clave incorrectos o hay captcha?). "
            "Mirá captura/error_login.png"
        )
    log("Sesión iniciada")


# --------------------------------------------------------- captura de datos
def respuestas_json(driver):
    """Lee el registro de red y devuelve [(url, cuerpo_json)] de las respuestas JSON."""
    vistos, salida = set(), []
    for entrada in driver.get_log("performance"):
        try:
            m = json.loads(entrada["message"])["message"]
        except (KeyError, ValueError):
            continue
        if m.get("method") != "Network.responseReceived":
            continue
        p = m["params"]
        r = p["response"]
        tipo = (r.get("mimeType") or "").lower()
        if "json" not in tipo and p.get("type") not in ("XHR", "Fetch"):
            continue
        rid = p["requestId"]
        if rid in vistos:
            continue
        vistos.add(rid)
        try:
            body = driver.execute_cdp_cmd("Network.getResponseBody", {"requestId": rid})
            texto = body.get("body", "")
            salida.append((r["url"], json.loads(texto)))
        except Exception:
            continue  # no era JSON o el cuerpo ya no está disponible
    return salida


def listas_de_registros(obj, ruta="raiz"):
    """Busca recursivamente listas de diccionarios (filas de datos) dentro de un JSON."""
    encontrados = []
    if isinstance(obj, list) and obj and all(isinstance(x, dict) for x in obj[:20]):
        encontrados.append((ruta, obj))
    if isinstance(obj, dict):
        for k, v in obj.items():
            encontrados += listas_de_registros(v, f"{ruta}.{k}")
    elif isinstance(obj, list):
        for i, v in enumerate(obj[:5]):
            if isinstance(v, (dict, list)):
                encontrados += listas_de_registros(v, f"{ruta}[{i}]")
    return encontrados


def aplanar(fila, prefijo=""):
    plano = {}
    for k, v in fila.items():
        clave = f"{prefijo}{k}"
        if isinstance(v, dict):
            plano.update(aplanar(v, clave + "."))
        elif isinstance(v, list):
            plano[clave] = json.dumps(v, ensure_ascii=False)[:200]
        else:
            plano[clave] = v
    return plano


def nombre_fuente(url, ruta):
    camino = re.sub(r"^https?://[^/]+", "", url).split("?")[0].strip("/")
    camino = camino.replace("/", " › ") or "inicio"
    sub = ruta.replace("raiz", "").strip(".")
    return f"{camino}{' › ' + sub if sub else ''}"


JS_TABLAS = r"""
const out = [];
document.querySelectorAll('table').forEach((t, i) => {
  if (!t.offsetParent && t.getClientRects().length === 0) return;   // tabla oculta
  let heads = [...t.querySelectorAll('thead th, thead td')].map(x => x.innerText.trim());
  let rows = [...t.querySelectorAll('tbody tr')];
  if (!heads.length && rows.length) { heads = [...rows[0].children].map(x => x.innerText.trim()); rows = rows.slice(1); }
  const data = rows.map(r => [...r.children].map(c => c.innerText.trim()))
                   .filter(r => r.some(v => v));
  if (data.length) out.push({i, heads, data});
});
return out;
"""


def tablas_js(driver):
    """Lee las tablas visibles de la página como listas de diccionarios."""
    salida = {}
    try:
        tablas = driver.execute_script(JS_TABLAS) or []
    except WebDriverException:
        return salida
    for t in tablas:
        heads = [h or f"col{j+1}" for j, h in enumerate(t["heads"])]
        filas = []
        for r in t["data"]:
            fila = {}
            for j, v in enumerate(r):
                k = heads[j] if j < len(heads) else f"col{j+1}"
                if k and v != "":
                    fila[k] = v
            if fila:
                filas.append(fila)
        if filas:
            salida[f"Tabla {t['i'] + 1}"] = filas
    return salida


def pagina_actual(driver):
    try:
        txt = driver.find_element(By.TAG_NAME, "body").text
    except WebDriverException:
        return None
    m = re.search(r"P[aá]gina actual:?\s*(\d+)\s*de\s*(\d+)", txt, re.I)
    return (int(m.group(1)), int(m.group(2))) if m else None


def ir_pagina_siguiente(driver):
    """Pasa a la página siguiente de la tabla."""
    js = r"""
    if (typeof ChangeGridPage === 'function') { ChangeGridPage('NEXT'); return true; }
    const el = [...document.querySelectorAll('body *')].find(e =>
        e.children.length < 6 && /P[aá]gina actual/i.test(e.textContent) && e.textContent.length < 120);
    if (!el) return false;
    const cont = el.parentElement || el;
    const cands = [...cont.querySelectorAll('[title=Next], [onclick], a, button, svg, i')]
        .filter(x => !/P[aá]gina/i.test(x.textContent));
    const next = cands.find(x => /next|siguiente/i.test((x.getAttribute('title')||'') + (x.getAttribute('onclick')||'')))
              || cands[cands.length - 1];
    if (!next) return false;
    next.dispatchEvent(new MouseEvent('click', {bubbles: true, cancelable: true, view: window}));
    return true;"""
    try:
        return bool(driver.execute_script(js))
    except WebDriverException:
        return False


def tablas_con_paginas(driver, max_paginas=40):
    """Lee las tablas y, si hay paginado ('Página actual: 1 de 18'), recorre todas las páginas."""
    total = tablas_js(driver)
    pag = pagina_actual(driver)
    if not pag or pag[1] <= 1:
        return total
    n_tot = min(pag[1], max_paginas)
    log(f"  tabla con {pag[1]} páginas: leyendo {n_tot}...")
    vistas = {pag[0]}
    for _ in range(n_tot - 1):
        antes = pagina_actual(driver)
        if not ir_pagina_siguiente(driver):
            log("  no encontré el botón de página siguiente")
            break
        for _ in range(20):           # espera a que cambie el número de página
            time.sleep(0.75)
            ahora = pagina_actual(driver)
            if ahora and antes and ahora[0] != antes[0]:
                break
        ahora = pagina_actual(driver)
        if not ahora or ahora[0] in vistas:
            break
        vistas.add(ahora[0])
        for k, filas in tablas_js(driver).items():
            total.setdefault(k, []).extend(filas)
    return total


def tablas_html(driver):
    try:
        import pandas as pd
        tablas = pd.read_html(StringIO(driver.page_source), decimal=",", thousands=".")
    except Exception:
        return {}
    salida = {}
    for i, t in enumerate(tablas):
        if t.empty:
            continue
        t.columns = [" ".join(map(str, c)) if isinstance(c, tuple) else str(c) for c in t.columns]
        salida[f"Tabla en pantalla {i + 1}"] = json.loads(t.to_json(orient="records", force_ascii=False))
    return salida


def nombre_vista(url):
    m = re.search(r"view=([^&]+)", url)
    if m:
        return m.group(1)
    partes = [p for p in re.sub(r"^https?://[^/]+", "", url).split("?")[0].split("/") if p and len(p) > 2]
    if "everilion" in url:
        partes = [p for p in partes if p.lower() not in ("ilionmvc", "custom", "ypf", "index")]
        return ("YPF_" + "_".join(partes[:2]) if partes else "YPF_inicio")[:40]
    return (partes[0] if partes else "inicio")[:40]


def capturar_vista(driver, url, sello, espera=None, max_paginas=40):
    driver.get_log("performance")  # descarta lo anterior
    log(f"Abriendo: {url}")
    driver.get(url)
    time.sleep(3)

    asegurar_sesion(driver, url)

    vista = nombre_vista(url)
    espera = ESPERA_CARGA_SEG if espera is None else espera
    log(f"[{vista}] esperando {espera}s a que cargue...")
    time.sleep(espera)

    fuentes = {}
    crudas = respuestas_json(driver)
    for u, cuerpo in crudas:
        for ruta, filas in listas_de_registros(cuerpo):
            fuentes[f"{vista} · {nombre_fuente(u, ruta)}"] = [aplanar(f) for f in filas]
    tablas = tablas_con_paginas(driver, max_paginas) or tablas_html(driver)
    for nombre, filas in tablas.items():
        fuentes[f"{vista} · {nombre}"] = filas
    try:  # copia del HTML para poder ajustar el tablero
        (DIR_CAPTURA / f"html_{vista}.html").write_text(driver.page_source, encoding="utf-8")
    except Exception:
        pass

    # Guardar crudo para análisis
    with open(DIR_CAPTURA / f"red_{sello}_{vista}.json", "w", encoding="utf-8") as f:
        json.dump([{"url": u, "json": j} for u, j in crudas], f, ensure_ascii=False, indent=1)
    driver.save_screenshot(str(DIR_CAPTURA / f"pantalla_{sello}_{vista}.png"))
    return fuentes


def actualizar(driver):
    sello = datetime.now().strftime("%Y%m%d_%H%M%S")
    DIR_CAPTURA.mkdir(exist_ok=True)

    fuentes, fallidas = {}, []
    for url in URLS_DATOS:
        try:
            nuevas = capturar_vista(driver, url, sello)
            fuentes.update(nuevas)
            log(f"  -> {len(nuevas)} conjuntos de datos encontrados")
        except Exception as e:
            fallidas.append(url)
            log(f"  -> FALLÓ, sigo con la siguiente: {str(e).splitlines()[0]}")
    if fallidas:
        log(f"Pantallas que fallaron ({len(fallidas)}): " + ", ".join(nombre_vista(u) for u in fallidas))

    # Se conservan solo las capturas de las últimas 5 corridas
    corridas = sorted({p.name.split("_")[1] + p.name.split("_")[2] for p in DIR_CAPTURA.glob("red_*.json")})
    for viejo in corridas[:-5]:
        for p in DIR_CAPTURA.glob(f"*_{viejo[:8]}_{viejo[8:]}_*"):
            p.unlink()

    if not fuentes:
        log("ATENCIÓN: no se encontraron datos. Revisá captura/ (pantalla y red).")
        return

    paquete = {
        "actualizado": datetime.now().isoformat(timespec="seconds"),
        "intervalo_min": INTERVALO_MIN,
        "fuentes": fuentes,
    }
    tmp = ARCHIVO_DATOS.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        f.write("window.DATOS_YPF = ")
        json.dump(paquete, f, ensure_ascii=False, default=str)
        f.write(";\n")
    tmp.replace(ARCHIVO_DATOS)
    resumen = ", ".join(f"{k} ({len(v)})" for k, v in fuentes.items())
    log(f"OK: {len(fuentes)} fuentes -> {resumen}")


# ------------------------------------------------- modo Centro de Monitoreo
# monitoreoruta.com muestra el estado EN VIVO de cada vehículo. El bot lo consulta
# cada MUESTREO_SEG segundos, guarda un historial y con eso calcula km por día,
# horas de motor encendido, horas en ralentí y excesos de velocidad.
MUESTREO_SEG = int(os.getenv("MUESTREO_SEG", "60"))
VEL_LIMITE = float(os.getenv("VEL_LIMITE", "80"))
VEL_RALENTI = 3.0          # km/h: por debajo, con motor encendido, se considera ralentí
DIAS_HISTORIA = 31
DIR_HIST = BASE / "historial"
API_VIVO = "/OnlineTracking/GetOnlineDevicesInfoByUserByGroup/?groupId=-1&noCache="
CAMPOS_HIST = ["ts", "patente", "encendido", "velocidad", "odometro", "lat", "lon", "estado", "conductor", "horometro"]


def ms_a_fecha(v):
    m = re.search(r"/Date\((-?\d+)", str(v or ""))
    return datetime.fromtimestamp(int(m.group(1)) / 1000) if m else None


def consultar_vivo(driver):
    """Pide a la API del portal (con la sesión del navegador) el estado actual de los vehículos."""
    driver.set_script_timeout(40)
    txt = driver.execute_async_script(
        "const cb = arguments[arguments.length-1];"
        "fetch(arguments[0] + Date.now(), {credentials:'include', headers:{'X-Requested-With':'XMLHttpRequest'}})"
        ".then(r => r.text()).then(cb).catch(e => cb('ERR ' + e));",
        API_VIVO,
    )
    if not txt or txt.startswith("ERR") or txt.lstrip().startswith("<"):
        return None
    j = json.loads(txt)
    if not j.get("is_session_alive", True) or "devices" not in j:
        return None
    return j["devices"]


def unificar_por_patente(devs):
    """Si hay dos equipos GPS con la misma patente, se queda con el que reporta datos
    (odómetro > 0, señal ONLINE y la posición más reciente)."""
    mejor = {}
    for d in devs:
        pat = (d.get("automotor_plate") or d.get("alias") or "").strip().upper()
        if not pat:
            continue
        ts = ms_a_fecha(d.get("gps_message_time"))
        clave = (float(d.get("odometer") or 0) > 0, d.get("active") == "ONLINE", ts or datetime.min)
        if pat not in mejor or clave > mejor[pat][0]:
            mejor[pat] = (clave, d)
    return [v[1] for v in mejor.values()]


def guardar_muestra(devs, ahora):
    import csv
    DIR_HIST.mkdir(exist_ok=True)
    f = DIR_HIST / f"{ahora:%Y-%m-%d}.csv"
    nuevo = not f.exists()
    with open(f, "a", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        if nuevo:
            w.writerow(CAMPOS_HIST)
        for d in devs:
            w.writerow([
                ahora.isoformat(timespec="seconds"),
                d.get("automotor_plate") or d.get("alias"),
                1 if d.get("ignition") else 0,
                round(float(d.get("speed") or 0), 1),
                d.get("odometer") or 0,
                d.get("latitude"), d.get("longitude"),
                d.get("active"),
                (d.get("driver_name_with_key") or "").strip(),
                d.get("currentHourMeter") or "",
            ])


def leer_historial():
    import csv
    filas = []
    for f in sorted(DIR_HIST.glob("*.csv"))[-DIAS_HISTORIA:]:
        with open(f, encoding="utf-8") as fh:
            for r in csv.DictReader(fh):
                try:
                    r["_ts"] = datetime.fromisoformat(r["ts"])
                    r["_v"] = float(r["velocidad"] or 0)
                    r["_odo"] = float(r["odometro"] or 0)
                    r["_on"] = r["encendido"] == "1" or float(r["velocidad"] or 0) >= 3  # si se mueve, el motor está encendido
                    filas.append(r)
                except ValueError:
                    continue
    return filas


def resumen_diario(filas):
    """Agrupa el historial por vehículo y día: km, horas de motor, ralentí, movimiento, excesos."""
    por = {}
    for r in filas:
        por.setdefault((r["patente"], r["_ts"].date()), []).append(r)
    salida = []
    gap_max = max(MUESTREO_SEG * 3, 300)
    for (pat, dia), lista in sorted(por.items(), key=lambda x: (x[0][1], x[0][0])):
        lista.sort(key=lambda r: r["_ts"])
        odos = [r["_odo"] for r in lista if r["_odo"] > 0]
        km = max(odos) - min(odos) if len(odos) > 1 else 0
        motor = ralenti = mov = 0.0
        excesos, en_exceso, vmax = 0, False, 0.0
        for a, b in zip(lista, lista[1:]):
            dt = (b["_ts"] - a["_ts"]).total_seconds()
            if 0 < dt <= gap_max:
                if a["_on"]:
                    motor += dt
                    if a["_v"] < VEL_RALENTI:
                        ralenti += dt
                if a["_v"] >= VEL_RALENTI:
                    mov += dt
        for r in lista:
            vmax = max(vmax, r["_v"])
            if r["_v"] > VEL_LIMITE and not en_exceso:
                excesos += 1
            en_exceso = r["_v"] > VEL_LIMITE
        conductores = [r["conductor"] for r in lista if r.get("conductor")]
        salida.append({
            "Fecha": f"{dia:%d/%m/%Y}",
            "Patente": pat,
            "Conductor": max(set(conductores), key=conductores.count) if conductores else "",
            "KmRecorridos": round(km, 1),
            "Ralenti_horas": round(ralenti / 3600, 2),
            "MotorEncendido_h": round(motor / 3600, 2),
            "EnMovimiento_h": round(mov / 3600, 2),
            "VelMax_kmh": round(vmax),
            "ExcesosVelocidad": excesos,
        })
    return salida


def estado_vivo(devs, filas):
    """Lista del estado actual, con desde cuándo está en ralentí cada vehículo."""
    hoy = {}
    for r in filas:
        hoy.setdefault(r["patente"], []).append(r)
    vivo = []
    for d in devs:
        pat = d.get("automotor_plate") or d.get("alias")
        v = float(d.get("speed") or 0)
        on = bool(d.get("ignition"))
        activo = d.get("active") == "ONLINE"
        estado = "Sin señal" if not activo else ("En movimiento" if v >= VEL_RALENTI else ("Ralentí" if on else "Detenido"))
        ralenti_min = None
        if estado == "Ralentí":
            hist = sorted(hoy.get(pat, []), key=lambda r: r["_ts"])
            desde = None
            for r in reversed(hist):
                if r["_on"] and r["_v"] < VEL_RALENTI:
                    desde = r["_ts"]
                else:
                    break
            if desde:
                ralenti_min = round((datetime.now() - desde).total_seconds() / 60)
        ult = ms_a_fecha(d.get("gps_message_time"))
        vivo.append({
            "patente": pat, "estado": estado, "velocidad": round(v), "encendido": on,
            "odometro": d.get("odometer"), "horometro": d.get("currentHourMeter"),
            "conductor": (d.get("driver_name_with_key") or "").strip(),
            "ultima": ult.isoformat(timespec="seconds") if ult else None,
            "lat": d.get("latitude"), "lon": d.get("longitude"),
            "ralenti_min": ralenti_min,
        })
    return vivo


def _fecha_carga(txt):
    for fmt in ("%d/%m/%Y %H:%M:%S", "%d/%m/%Y %H:%M", "%d/%m/%Y"):
        try:
            return datetime.strptime(str(txt).strip(), fmt)
        except ValueError:
            continue
    return None


def tramos_consumo(consumos, filas_hist, vivo):
    """Calcula, para cada carga, los km recorridos desde la carga anterior con odómetro válido
    y los litros cargados en ese tramo.
    - Si hay historial GPS cerca del momento de la carga (±20 min), usa ese odómetro (el real).
    - Si no, usa el que cargó el chofer, descartando valores inventados (1234, 10000...) o
      fuera de rango respecto del odómetro GPS actual del vehículo."""
    from bisect import bisect_left
    from statistics import median
    gps = {}
    for r in filas_hist:
        if r["_odo"] > 1000:
            gps.setdefault(r["patente"], []).append((r["_ts"], r["_odo"]))
    for v in gps.values():
        v.sort()
    actual = {x["patente"]: float(x.get("odometro") or 0) for x in vivo if float(x.get("odometro") or 0) > 1000}

    def odo_gps(pat, f):
        lista = gps.get(pat)
        if not lista:
            return None
        i = bisect_left(lista, (f, 0))
        mejor = None
        for j in (i - 1, i):
            if 0 <= j < len(lista):
                dt = abs((lista[j][0] - f).total_seconds())
                if dt <= 1200 and (mejor is None or dt < mejor[0]):
                    mejor = (dt, lista[j][1])
        return mejor[1] if mejor else None

    salida = []
    por = {}
    for r in consumos:
        r = dict(r)
        r["_f"] = _fecha_carga(r.get("Fecha"))
        por.setdefault(r.get("Patente"), []).append(r)
    for pat, lista in por.items():
        lista.sort(key=lambda r: r["_f"] or datetime.min)
        declarados = [r["Odometro"] for r in lista if (r.get("Odometro") or 0) > 1000]
        ancla = actual.get(pat)
        med = median(declarados) if declarados else None
        ultimo_valido, litros_acum = None, 0.0
        for r in lista:
            og = odo_gps(pat, r["_f"]) if r["_f"] else None
            od = r.get("Odometro") or 0
            if og:
                odo, fuente = og, "GPS"
            elif ancla and ancla - 30000 <= od <= ancla + 500:
                odo, fuente = od, "chofer"
            elif not ancla and med and od > 1000 and abs(od - med) <= 15000:
                odo, fuente = od, "chofer"
            else:
                odo, fuente = None, ""
            if odo and ultimo_valido is not None and odo <= ultimo_valido:
                odo, fuente = None, ""          # retrocede: lectura no confiable
            r["OdometroUsado"] = odo
            r["FuenteOdometro"] = fuente
            if odo is None:
                litros_acum += r.get("Litros") or 0
                r["KmTramo"], r["LitrosTramo"] = None, None
            else:
                km_t = odo - ultimo_valido if ultimo_valido is not None else None
                lt_t = litros_acum + (r.get("Litros") or 0)
                if km_t and km_t < 5000 and lt_t > 0 and 1.0 <= km_t / lt_t <= 12.0:
                    r["KmTramo"] = round(km_t, 1)
                    r["LitrosTramo"] = round(lt_t, 2)
                else:
                    r["KmTramo"], r["LitrosTramo"] = None, None
                ultimo_valido, litros_acum = odo, 0.0
            r.pop("_f", None)
            salida.append(r)
    return salida


def escribir_datos(vivo, recorridos, extras=None, filas_hist=None):
    fuentes = dict(extras or {})
    if "YPF en Ruta · Consumos" in fuentes:
        fuentes["YPF en Ruta · Consumos"] = tramos_consumo(fuentes["YPF en Ruta · Consumos"], filas_hist or [], vivo)
    # Planilla de salidas: chofer y reparto por móvil y día, con nombres unificados
    salidas = _leer_json(ARCHIVO_SALIDAS, {})
    flota = _leer_json(ARCHIVO_FLOTA, {})
    consumos = fuentes.get("YPF en Ruta · Consumos", [])
    canon = nombres_canonicos(flota.get("personal", []), [c.get("Conductor", "") for c in consumos])
    for c in consumos:
        c["ChoferUnificado"] = canon(c.get("Conductor"))
    filas_sal = []
    for dia, d in sorted(salidas.items()):
        for m in d.get("moviles", []):
            filas_sal.append({"Fecha": datetime.fromisoformat(dia).strftime("%d/%m/%Y"), "Patente": m["Patente"],
                              "Chofer": canon(m["ChoferPlanilla"]), "Reparto": m.get("Reparto", "")})
    if filas_sal:
        fuentes["Planilla · Salidas diarias"] = filas_sal
    if flota.get("vehiculos"):
        fuentes["Planilla · Vehículos"] = flota["vehiculos"]
    fuentes["Centro de Monitoreo · Recorridos diarios"] = recorridos
    paquete = {
        "actualizado": datetime.now().isoformat(timespec="seconds"),
        "intervalo_min": max(MUESTREO_SEG / 60, 1),
        "vel_limite": VEL_LIMITE,
        "vivo": vivo,
        "consultas": estado_consultas(),
        "fuentes": fuentes,
    }
    tmp = ARCHIVO_DATOS.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        f.write("window.DATOS_YPF = ")
        json.dump(paquete, f, ensure_ascii=False, default=str)
        f.write(";\n")
    tmp.replace(ARCHIVO_DATOS)


def entrar_monitoreo(driver, url):
    log(f"Abriendo: {url}")
    driver.get(url)
    time.sleep(4)
    asegurar_sesion(driver, url)
    time.sleep(5)


ARCHIVO_EXTRAS = DIR_CAPTURA / "fuentes_extra.json"
DESCUBRIR_MENU = False   # solo se leen las pantallas de consulta listadas en config.env


ESPERA_YPF_SEG = int(os.getenv("ESPERA_YPF_SEG", "6"))
ARCHIVO_CONSUMOS = DIR_CAPTURA / "consumos_historial.json"
ARCHIVO_TARJETAS = DIR_CAPTURA / "tarjetas.json"
HORAS_TARJETAS = 12          # las tarjetas cambian poco: se releen 2 veces por día


# ------------------------------------------- estado de cada consulta (semáforo del tablero)
ARCHIVO_CONSULTAS = DIR_CAPTURA / "estado_consultas.json"
CONSULTAS = [  # clave, nombre que ve el usuario, cada cuántas horas como máximo debería haberse leído bien
    ("vivo", "Centro de Monitoreo · posición y estado en vivo", 1),
    ("distancia", "Centro de Monitoreo · reporte Distancia recorrida (km, motor, ralentí)", 2),
    ("manejo", "Centro de Monitoreo · Perfil de conducción (excesos, frenadas, aceleraciones, giros)", 2),
    ("alertas", "Centro de Monitoreo · Alertas del Monitor (baches, excesos, frenadas y demás eventos)", 2),
    ("planilla", "Planilla de Salidas Diarias (chofer y reparto de cada móvil)", 24),
    ("cargas", "Centro de Monitoreo · Cargas (litros, $, estación, sospechosas y desvíos)", 2),
    ("suministro", "YPF en Ruta · Suministro (respaldo: cargas de vehículos sin GPS)", 26),
    ("tarjetas", "YPF en Ruta · Tarjetas (patente de cada tarjeta)", 26),
]


def marcar(clave, ok, detalle=""):
    """Guarda el resultado de una consulta: si salió bien, cuándo fue la última vez bien y por qué falló."""
    est = _leer_json(ARCHIVO_CONSULTAS, {})
    ahora = datetime.now().isoformat(timespec="seconds")
    e = est.get(clave, {})
    e.update({"intento": ahora, "ok": bool(ok), "detalle": str(detalle)[:220]})
    if ok:
        e["ultimo_ok"] = ahora
    est[clave] = e
    try:
        ARCHIVO_CONSULTAS.write_text(json.dumps(est, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass


def estado_consultas():
    est = _leer_json(ARCHIVO_CONSULTAS, {})
    return [dict(est.get(k, {}), clave=k, nombre=nom, max_horas=h) for k, nom, h in CONSULTAS]


def _leer_json(f, defecto):
    try:
        return json.loads(f.read_text(encoding="utf-8"))
    except Exception:
        return defecto


def _num(v):
    """'46,280' -> 46.28 · '119633,8000' -> 119633.8 · '819.819,11 $' -> 819819.11"""
    t = re.sub(r"[^\d,.\-]", "", str(v or ""))
    if not t:
        return None
    if "," in t and "." in t:
        t = t.replace(".", "").replace(",", ".") if t.rfind(",") > t.rfind(".") else t.replace(",", "")
    elif "," in t:
        t = t.replace(",", ".")
    try:
        return float(t)
    except ValueError:
        return None


def _col(fila, *claves):
    """Busca un valor por nombre de columna (sin acentos, mayúsculas indistintas)."""
    import unicodedata
    norm = lambda x: unicodedata.normalize("NFD", str(x)).encode("ascii", "ignore").decode().upper().strip()
    idx = {norm(k): v for k, v in fila.items()}
    for c in claves:
        if norm(c) in idx:
            return idx[norm(c)]
    return None


def normalizar_consumo(r):
    return {
        "Fecha": _col(r, "FECHA"),
        "Patente": (_col(r, "IDENTIFICACION", "MATRICULAS") or "").strip().upper(),
        "Conductor": (_col(r, "CONDUCTOR", "NOMBRE") or "").strip(),
        "DNI": _col(r, "NRO IDENTIFICACION CONDUCTOR", "NROIDENCON"),
        "Litros": _num(_col(r, "L/U", "UNIDAD")),
        "Importe": _num(_col(r, "IMPORTE")),
        "Odometro": _num(_col(r, "ODOMETRO", "TIPOMATRICULAS")),
        "Estacion": (_col(r, "ESTABLECIMIENTO") or "").strip(),
        "Localidad": (_col(r, "LOCALIDAD") or "").strip(),
        "Producto": (_col(r, "PRODUCTO") or "").strip(),
        "Tarjeta": _col(r, "TARJETA"),
        "Origen": _col(r, "ORIGEN DE TRANSACCION"),
    }


def normalizar_tarjeta(r):
    return {
        "Tarjeta": _col(r, "NRO. DE TARJETA", "NumeroTarjeta"),
        "Tipo": _col(r, "TIPO TARJETA"),
        "Patente": (_col(r, "IDENTIFICACION", "Identificacion") or "").strip().upper(),
        "PerfilProducto": _col(r, "PERFIL PRODUCTO"),
        "SaldoDisponible": _num(_col(r, "DISPONIBLE", "Disponible")),
        "EstadoTarjeta": _col(r, "ESTADO"),
    }


# ----------------------------------------------- Reportes históricos (Centro de Monitoreo)
URL_REPORTES = "https://monitoreoruta.com/Analytics/Index/es"
ARCHIVO_DISTANCIA = DIR_CAPTURA / "reportes_distancia.json"
ARCHIVO_MANEJO = DIR_CAPTURA / "reportes_manejo.json"
DIAS_HISTORICO = int(os.getenv("DIAS_HISTORICO", "90"))
MAX_DIAS_MANEJO_POR_VUELTA = 30      # el perfil de conducción se pide día por día

JS_REPORTE = r"""
const [endpoint, d1, d2, cb] = arguments;
const call = (u, d) => new Promise((ok, ko) => __lbs.apiHistory.get(u, d, ok, e => ko('HTTP ' + (e && e.status))));
(async () => {
  try {
    const s = await call(endpoint, {filterType: 7, date1: d1, date2: d2});
    let st = {};
    for (let i = 0; i < 80; i++) {
      await new Promise(r => setTimeout(r, 2500));
      st = await call('devices/report-job-status', {jobId: s.jobId});
      if (st.Status === 'completed' || st.Status === 'failed') break;
    }
    if (st.Status !== 'completed') return cb({error: 'estado ' + st.Status});
    let filas = [];
    try {
      let k = 0, mas = true;
      while (mas && k < 100) {
        const r = await fetch('/Analytics/GetHistoryJobResult?jobId=' + encodeURIComponent(s.jobId) + '&chunkIndex=' + k).then(x => x.json());
        if (!r || !r.result) break;
        filas = filas.concat(r.result.data || []); mas = r.result.hasMore; k++;
      }
    } catch (e) {}
    if (!filas.length && st.Total > 0) {
      const r = await call('devices/report-job-result', {jobId: s.jobId});
      filas = r.data || [];
    }
    cb({filas});
  } catch (e) { cb({error: String(e)}); }
})();
"""


def _arr(d, fin=False):
    return [d.year, d.month, d.day, 23 if fin else 0, 59 if fin else 0, 0]


def pedir_reporte(driver, endpoint, desde, hasta, intentos=3):
    """El servidor de reportes de YPF a veces responde 404 o no termina: se reintenta."""
    driver.set_script_timeout(300)
    for i in range(intentos):
        r = driver.execute_async_script(JS_REPORTE, endpoint, _arr(desde), _arr(hasta, True))
        if r and not r.get("error"):
            return r["filas"]
        err = r.get("error") if r else "sin respuesta"
        if i < intentos - 1:
            log(f"  reporte {endpoint}: {err} — reintento {i + 2}/{intentos}")
            time.sleep(6 * (i + 1))
    raise RuntimeError(f"reporte {endpoint}: {err} (después de {intentos} intentos)")


JS_ENDPOINTS = r"""
const cb = arguments[arguments.length-1];
(async () => {
  const urls = [...document.scripts].map(s => s.src).filter(Boolean);
  const enc = new Set();
  const txts = [document.documentElement.innerHTML];
  for (const u of urls) { try { txts.push(await fetch(u).then(r => r.text())); } catch (e) {} }
  for (const e of performance.getEntriesByType('resource')) if (/\.js(\?|$)/.test(e.name) && !urls.includes(e.name)) { try { txts.push(await fetch(e.name).then(r => r.text())); } catch (x) {} }
  for (const t of txts) for (const m of t.matchAll(/[A-Za-z0-9_\/]*[a-z0-9]-start\b/g)) enc.add(m[0]);
  const menu = [...document.querySelectorAll('a, li, button, [data-report], option')].map(e => (e.innerText || '').trim()).filter(t => t && t.length < 50);
  enc.add('MENU: ' + [...new Set(menu)].slice(0, 120).join(' | '));
  cb([...enc].sort());
})();
"""


def diagnostico_reportes(driver):
    """Escribe en el registro los tipos de reporte y los NOMBRES de los campos (sin valores)."""
    from datetime import date, timedelta
    try:
        driver.set_script_timeout(120)
        eps = driver.execute_async_script(JS_ENDPOINTS) or []
        log("DIAG endpoints: " + " ".join(eps))
    except Exception as e:
        log(f"DIAG endpoints: falló {e}")
        eps = []
    diag_analitica(driver)


def _estructura(obj, ruta="", out=None, prof=0):
    """Describe un JSON: rutas de campos y ejemplos SOLO de campos de tipo/alerta/velocidad (el registro es público)."""
    if out is None:
        out = {}
    if prof > 6:
        return out
    if isinstance(obj, dict):
        for k, v in obj.items():
            _estructura(v, f"{ruta}.{k}" if ruta else k, out, prof + 1)
    elif isinstance(obj, list):
        out.setdefault(ruta + "[]", set()).add(f"lista de {len(obj)}")
        for v in obj[:200]:
            _estructura(v, ruta + "[]", out, prof + 1)
    else:
        ej = out.setdefault(ruta, set())
        hoja = ruta.split(".")[-1]
        if re.search(r"type|tipo|alert|event|rule|regla|name|nombre|desc|speed|veloc|limit|range|rango|level|nivel|categ|label|serie|prior", hoja, re.I) \
                and not re.search(r"driver|conductor|user|email|address|direc|plate|placa|alias|client|contact|phone", hoja, re.I) and len(ej) < 40:
            ej.add(str(obj)[:60])
    return out


def _log_json(etiqueta, url, cuerpo):
    est = _estructura(cuerpo)
    log(f"DIAG [{etiqueta}] {re.sub(r'^https?://[^/]+', '', url)[:100]} campos: {', '.join(sorted(est))[:1500]}")
    for k, v in sorted(est.items()):
        if v and not k.endswith("[]"):
            log(f"DIAG [{etiqueta}]   {k}: {' | '.join(sorted(v))[:900]}")


def diag_monitoreo(driver):
    """Segunda pasada: alertas por tipo, reglas de alertas y análisis de velocidad (sin datos sensibles)."""
    paginas = [("Monitor", "https://monitoreoruta.com/Gates/Index/es?code=2", 25),
               ("Eventos", "https://monitoreoruta.com/Gates/Index/es?code=3", 20),
               ("Dashboard", "https://monitoreoruta.com/Gates/Index/es?code=1", 20)]
    for etq, url, espera in paginas:
        try:
            driver.get_log("performance"); driver.get(url); time.sleep(espera)
            for u, cuerpo in respuestas_json(driver):
                if re.search(r"Zones|Markers|Landmarks|CustomSettings|GetSound|KeepSession", u):
                    continue
                _log_json(etq, u, cuerpo)
        except Exception as e:
            log(f"DIAG [{etq}]: falló {str(e)[:150]}")
    # configuración de alertas y reglas: nombres de las reglas (texto de la página)
    try:
        driver.get("https://monitoreoruta.com/Settings/Devices/es"); time.sleep(6)
        links = [(a.text.strip(), a.get_attribute("href")) for a in driver.find_elements(By.CSS_SELECTOR, "a[href]")
                 if a.text and re.search(r"Reglas|alertas|Notificaciones|Analítica|Conductores", a.text)]
        log("DIAG settings links: " + " | ".join(f"{t} -> {re.sub(r'^https?://[^/]+', '', h or '')}" for t, h in links))
        for t, h in links:
            if not h or not re.search(r"Reglas|alertas", t):
                continue
            driver.get_log("performance"); driver.get(h); time.sleep(10)
            txt = re.sub(r"\s+", " ", driver.find_element(By.TAG_NAME, "body").text)
            txt = txt.split("Configuraciones", 1)[-1][:2500]
            log(f"DIAG [{t}] texto: {txt}")
            for u, cuerpo in respuestas_json(driver):
                if not re.search(r"Zones|Markers|Landmarks|KeepSession", u):
                    _log_json(t, u, cuerpo)
    except Exception as e:
        log(f"DIAG settings: falló {str(e)[:150]}")


def diag_analitica(driver):
    base = "https://www.analiticaruta.com/Dashboard/Index?view=FleetUse"
    try:
        driver.get(base); time.sleep(5)
        txt = re.sub(r"\s+", " ", driver.find_element(By.TAG_NAME, "body").text)[:400]
        bots = [((e.text or e.get_attribute("value") or "").strip(), e.get_attribute("href") or "") for e in driver.find_elements(By.CSS_SELECTOR, "a, button, input[type=submit]") if visible(e)]
        log(f"DIAG analítica inicio: {txt} · botones: {bots[:20]}")
        if not clic_boton(driver, ["ingresar", "iniciar", "sign in", "login", "acceder", "entrar"]):
            for e in driver.find_elements(By.CSS_SELECTOR, "a"):
                if visible(e) and re.search(r"login|signin|account", e.get_attribute("href") or "", re.I):
                    e.click(); break
        time.sleep(5)
        try:
            WebDriverWait(driver, 20).until(lambda d: hay_formulario_login(d) or campo_email_solo(d) or "Dashboard" in d.current_url)
        except TimeoutException:
            pass
        asegurar_sesion(driver, base); time.sleep(5)
        driver.get(base); time.sleep(12)
        log(f"DIAG analítica: página {re.sub(r'[?#].*', '', driver.current_url)}")
        vistas = []
        for a in driver.find_elements(By.CSS_SELECTOR, "a[href]"):
            h = a.get_attribute("href") or ""
            if "analiticaruta" in h and "logout" not in h.lower() and h not in vistas:
                vistas.append(h)
        menu = [t for t in dict.fromkeys((e.text or "").strip() for e in driver.find_elements(By.CSS_SELECTOR, "a, li, button")) if t and len(t) < 40]
        log("DIAG analítica links: " + " ".join(re.sub(r"^https?://[^/]+", "", v) for v in vistas[:40]))
        log("DIAG analítica menú: " + " | ".join(menu[:80]))
    except Exception as e:
        log(f"DIAG analítica: falló {str(e)[:200]}"); return
    for v in [x for x in vistas if "view=" in x][:12]:
        try:
            driver.get_log("performance"); driver.get(v); time.sleep(15)
            for u, cuerpo in respuestas_json(driver):
                for ruta, filas in listas_de_registros(cuerpo):
                    pl = [aplanar(f) for f in filas]
                    claves = sorted({k for f in pl[:30] for k in f})
                    log(f"DIAG {nombre_vista(v)} · {nombre_fuente(u, ruta)[:80]}: {len(pl)} filas · {', '.join(claves)[:900]}")
                    for k in claves:
                        if re.search(r"event|tipo|type|desc|categ|nombre|name|rango|range|label|serie", k, re.I) and not re.search(r"driver|conductor|plate|patente", k, re.I):
                            vals = list(dict.fromkeys(str(f.get(k))[:40] for f in pl if f.get(k) not in (None, "")))
                            if vals:
                                log(f"DIAG   valores {k}: {' | '.join(vals[:30])}")
            txt = re.sub(r"\s+", " ", driver.find_element(By.TAG_NAME, "body").text)[:700]
            log(f"DIAG {nombre_vista(v)} texto: {txt}")
        except Exception as e:
            log(f"DIAG {v}: falló {str(e)[:150]}")


def actualizar_reportes(driver):
    """Baja del Centro de Monitoreo los reportes de Distancia recorrida (km, motor, ralentí por día)
    y Perfil de conducción por vehículo (aceleraciones, frenadas, excesos por día)."""
    from datetime import date, timedelta
    hoy = date.today()
    dist = _leer_json(ARCHIVO_DISTANCIA, {})
    man = _leer_json(ARCHIVO_MANEJO, {})
    driver.get(URL_REPORTES)
    asegurar_sesion(driver, URL_REPORTES)
    for _ in range(30):
        time.sleep(1)
        if driver.execute_script("return !!(window.__lbs && __lbs.apiHistory && __lbs.getContext && __lbs.getContext().apiHistoryTokenResponse)"):
            break
    t0 = time.time()
    if os.getenv("DIAGNOSTICO_REPORTES"):
        diag_monitoreo(driver)
        driver.get(URL_REPORTES); time.sleep(6)
    # 1) Distancia: si no hay historial, 90 días; si hay, desde ayer
    dias_guardados = {k.split("|")[0] for k in dist}
    desde = hoy - timedelta(days=DIAS_HISTORICO - 1) if not dias_guardados else hoy - timedelta(days=1)
    # completar huecos (por ejemplo si la PC estuvo apagada varios días)
    if dias_guardados:
        ultimo = max(dias_guardados)
        desde = min(desde, date.fromisoformat(ultimo))
    # el reporte se pide por tramos de 31 días
    ini = desde
    while ini <= hoy:
        fin = min(ini + timedelta(days=30), hoy)
        for f in pedir_reporte(driver, "devices/distance-start", ini, fin):
            dia = (f.get("date") or "")[:10]
            pat = (f.get("plate") or f.get("unit_alias") or "").strip().upper()
            if dia and pat:
                dist[f"{dia}|{pat}"] = {
                    "Fecha": f.get("date_str"), "Patente": pat,
                    "KmRecorridos": round(float(f.get("distance") or 0), 2),
                    "MotorEncendido_h": round(float(f.get("elapsed_time_in_hours") or 0), 2),
                    "Ralenti_horas": round(float(f.get("idle_time") or 0), 2),
                    "Conduccion_h": round(float(f.get("daily_route_time") or 0), 2),
                    "Viajes": int(float(f.get("number_trips") or 0)),
                    "OdoInicio": f.get("start_odometer"), "OdoFin": f.get("end_odometer"),
                    "PuntajeGPS": f.get("driving_score"),
                }
        ini = fin + timedelta(days=1)
    ARCHIVO_DISTANCIA.write_text(json.dumps(dist, ensure_ascii=False), encoding="utf-8")
    hoy_iso = hoy.isoformat()
    marcar("distancia", True, f"{sum(1 for k in dist if k.startswith(hoy_iso))} vehículos con datos hoy · {len(dist)} días-vehículo guardados")
    # 2) Perfil de conducción: día por día (hoy y ayer siempre; el resto solo si falta)
    con_manejo = {k.split("|")[0] for k in man}
    faltan = [hoy - timedelta(days=i) for i in range(DIAS_HISTORICO)]
    # se vuelven a pedir los días guardados con la versión vieja (sin TotalEventos)
    viejos = {k.split("|")[0] for k, v in man.items() if v.get("Patente") != "-" and v.get("v") != 2}
    faltan = [d for d in faltan if d >= hoy - timedelta(days=1) or d.isoformat() not in con_manejo or d.isoformat() in viejos]
    for d in faltan[:MAX_DIAS_MANEJO_POR_VUELTA]:
        for f in pedir_reporte(driver, "devices/drivingscore-start", d, d):
            pat = (f.get("plate") or f.get("device_plate") or "").strip().upper()
            if not pat:
                continue
            man[f"{d.isoformat()}|{pat}"] = {
                "Fecha": f"{d:%d/%m/%Y}", "Patente": pat,
                "Puntaje": f.get("score"), "KmManejo": f.get("distance"),
                "AceleracionesBruscas": f.get("harsh_acceleration"), "FrenadasBruscas": f.get("sudden_braking"),
                "ExcesosVelocidad": (f.get("over_speed") or 0) + (f.get("overspeeds_by_segment") or 0),
                # harsh_turn es lo mismo que harsh_braking_over_turn (frenada en curva): se cuenta una vez, como YPF
                "GirosBruscos": f.get("harsh_turn") or 0,
                "Eventos100km": f.get("events_100_km"), "TiempoExceso": f.get("segment_over_speed_time"),
                "TotalEventos": f.get("total_events"), "Viajes": f.get("trips"), "VelPromedio": f.get("average_speed"),
                "AcelRecta": f.get("harsh_acceleration_over_straightway"), "AcelCurva": f.get("harsh_acceleration_over_turn"),
                "FrenadaRecta": f.get("harsh_braking_over_straightway"), "FrenadaCurva": f.get("harsh_braking_over_turn"),
                "v": 2,
            }
        if not any(k.startswith(d.isoformat() + "|") for k in man):
            man[f"{d.isoformat()}|-"] = {"Fecha": f"{d:%d/%m/%Y}", "Patente": "-"}   # día sin datos: no se vuelve a pedir
    ARCHIVO_MANEJO.write_text(json.dumps(man, ensure_ascii=False), encoding="utf-8")
    marcar("manejo", True, f"{sum(1 for k in man if k.startswith(hoy_iso) and not k.endswith('|-'))} vehículos con datos hoy · {len(man)} días-vehículo guardados")
    log(f"Reportes: {len(dist)} días-vehículo de distancia · {len(man)} de manejo ({time.time() - t0:.0f}s)")
    return dist, man


# ------------------------------------------------- Alertas del Centro de Monitoreo (pantalla Monitor)
URL_MONITOR = "https://monitoreoruta.com/Gates/Index/es?code=2"
ARCHIVO_ALERTAS = DIR_CAPTURA / "alertas.json"
DIAS_ALERTAS = 90

JS_ALERTAS = r"""
const [base, headers, metodo, cuerpo, cb] = arguments;
(async () => {
  try {
    let items = [], total = null, pagina = 0;
    while (pagina < 60) {
      const u = base.replace(/page=\d+/, 'page=' + pagina).replace(/pageSize=\d+/, 'pageSize=100');
      let body = cuerpo || undefined;
      if (body) { try { const j = JSON.parse(body); for (const k of Object.keys(j)) { if (/^page$/i.test(k)) j[k] = pagina; if (/pagesize/i.test(k)) j[k] = 100; } body = JSON.stringify(j); } catch (e) {} }
      const resp = await fetch(u, {method: metodo || 'GET', headers, body});
      const txt = await resp.text();
      let r = null; try { r = JSON.parse(txt); } catch (e) {}
      if (!r || !r.value) return cb({error: 'HTTP ' + resp.status + ' · claves: ' + (r ? Object.keys(r).join(',') : 'no es JSON') + ' · error: ' + String(JSON.stringify(r && r.error)).slice(0, 200) + ' · estado: ' + String(JSON.stringify(r && r.requestStatus)).slice(0, 100)});
      const v = r.value;
      const it = v.items || [];
      total = v.total;
      items = items.concat(it);
      if (!it.length || items.length >= (total || 0)) break;
      pagina++;
    }
    cb({items, total});
  } catch (e) { cb({error: String(e)}); }
})();
"""


def _txt_idioma(v):
    return (v.get("es") or v.get("en") or "") if isinstance(v, dict) else str(v or "")


def leer_alertas(driver):
    """Lee las alertas de la pantalla Monitor (tipo, vehículo, hora, velocidad) y las suma al historial."""
    driver.get_log("performance")
    driver.get(URL_MONITOR)
    asegurar_sesion(driver, URL_MONITOR)
    base, headers, vistos, metodo, cuerpo = None, {}, [], "GET", None
    t0 = time.time()
    while not base and time.time() - t0 < 50:      # la pantalla tarda en pedir las alertas
        time.sleep(3)
        for ent in driver.get_log("performance"):
            m = json.loads(ent["message"])["message"]
            met = m.get("method", "")
            if met in ("Network.requestWillBeSent", "Network.responseReceived"):
                rq = m["params"].get("request") or m["params"].get("response") or {}
                u = rq.get("url", "")
                vistos.append(re.sub(r"\?.*", "", re.sub(r"^https?://", "", u))[:80])
                if "alerts-with-alias" in u and met == "Network.requestWillBeSent" and rq.get("method") != "OPTIONS":
                    base, metodo, cuerpo = u, rq.get("method", "GET"), rq.get("postData")
                    headers.update({k: v for k, v in (rq.get("headers") or {}).items() if k.lower() in ("authorization", "accept", "content-type") or k.lower().startswith("x-")})
    if not base:
        log("  Alertas: pedidos vistos: " + " | ".join(list(dict.fromkeys(v for v in vistos if not re.search(r"\.(js|css|png|svg|html|woff2?|mp3)$", v)))[:30]))
        raise RuntimeError("la pantalla Monitor no pidió las alertas")
    log(f"  Alertas: pedido encontrado ({metodo} {re.sub(r'[?].*', '', base)}) · encabezados: {sorted(headers)} · cuerpo: {sorted(json.loads(cuerpo)) if cuerpo and cuerpo.startswith('{') else bool(cuerpo)}")
    driver.set_script_timeout(180)
    r = driver.execute_async_script(JS_ALERTAS, base, headers, metodo, cuerpo)
    if not r or r.get("error"):
        raise RuntimeError(f"alertas: {r.get('error') if r else 'sin respuesta'}")
    hist = _leer_json(ARCHIVO_ALERTAS, {})
    nuevas = 0
    for a in r["items"]:
        f = a.get("generate_time") or a.get("gps_message_time") or ""
        clave = f"{a.get('unit_imei')}|{a.get('alert_id')}|{f}|{a.get('sequence')}"
        if clave in hist:
            continue
        hist[clave] = {
            "Fecha": f, "Patente": (a.get("automotor_plate") or a.get("unit_alias") or "").strip().upper(),
            "AlertaId": a.get("alert_id"), "Tipo": _txt_idioma(a.get("alert_type_string")) or a.get("alert_alias") or "",
            "Mensaje": _txt_idioma(a.get("message"))[:160], "Velocidad": a.get("speed"),
            "Prioridad": a.get("priority"), "Conductor": (a.get("driver_full_name") or "").strip(),
            "Lat": a.get("latitude"), "Lon": a.get("longitude"), "Zona": a.get("zone_name"),
        }
        nuevas += 1
    # se guardan los últimos DIAS_ALERTAS días
    from datetime import timedelta
    limite = (datetime.now() - timedelta(days=DIAS_ALERTAS)).isoformat()
    hist = {k: v for k, v in hist.items() if str(v.get("Fecha", ""))[:19] >= limite[:19] or not v.get("Fecha")}
    ARCHIVO_ALERTAS.write_text(json.dumps(hist, ensure_ascii=False), encoding="utf-8")
    from collections import Counter
    tipos = Counter(v["Tipo"] for v in hist.values())
    log(f"  Alertas: {len(r['items'])} en pantalla (total {r.get('total')}) · {nuevas} nuevas · {len(hist)} guardadas · tipos: "
        + ", ".join(f"{t} ({n})" for t, n in tipos.most_common(25)))
    vel = {}
    for v in hist.values():
        if v.get("Velocidad") not in (None, ""):
            vel.setdefault(v["Tipo"], []).append(float(v["Velocidad"]))
    for t, l in vel.items():
        log(f"  Alertas · {t}: velocidades {min(l):.0f}–{max(l):.0f} km/h")
    marcar("alertas", True, f"{len(r['items'])} alertas leídas · {nuevas} nuevas · {len(hist)} guardadas")
    return hist


# ------------------------------------------------- Planilla de Salidas Diarias (Google Sheets)
PLANILLA_CSV = os.getenv(
    "PLANILLA_SALIDAS_CSV",
    "https://docs.google.com/spreadsheets/d/1pnB9WKFMaL5ipP-FpSegs1c9GyvD4z9LPr-iwH6FRDU/export?format=csv&gid=346911239")
ARCHIVO_SALIDAS = DIR_CAPTURA / "salidas_diarias.json"
ARCHIVO_FLOTA = DIR_CAPTURA / "flota_planilla.json"
HORA_PLANILLA = 9          # desde las 9:00 se toma la salida del día
HORA_CIERRE_PLANILLA = 12  # hasta las 12:00 se vuelve a leer por si la corrigen


def _sin_acentos(t):
    import unicodedata
    return unicodedata.normalize("NFD", str(t or "")).encode("ascii", "ignore").decode().lower().strip()


def leer_planilla():
    """Descarga la hoja del día y devuelve (fecha, salidas, vehiculos, personal)."""
    import csv
    import urllib.request
    req = urllib.request.Request(PLANILLA_CSV, headers={"User-Agent": "Mozilla/5.0"})
    texto = urllib.request.urlopen(req, timeout=30).read().decode("utf-8", "ignore")
    filas = list(csv.reader(texto.splitlines()))
    fecha, salidas, vehiculos, personal = None, [], [], []
    # fecha de la planilla
    for r in filas:
        for i, c in enumerate(r):
            if _sin_acentos(c) == "fecha" and i + 1 < len(r) and r[i + 1].strip():
                try:
                    fecha = datetime.strptime(r[i + 1].strip(), "%d/%m/%Y").date()
                except ValueError:
                    pass
        if fecha:
            break
    # cabeceras
    ic = id_ = ir = None
    ini = None
    for n, r in enumerate(filas):
        cols = [_sin_acentos(c) for c in r]
        if "chofer" in cols and "dominio" in cols:
            ic, id_ = cols.index("chofer"), cols.index("dominio")
            ir = next((i for i, c in enumerate(cols) if "reparto" in c), None)
            ini = n + 1
            break
    if ini is not None:
        for r in filas[ini:]:
            g = lambda i: r[i].strip() if i is not None and i < len(r) else ""
            chofer, pat, rep = g(ic), g(id_).upper().replace(" ", ""), g(ir)
            if chofer and pat:
                salidas.append({"Patente": pat, "ChoferPlanilla": chofer, "Reparto": rep})
    # maestro de vehículos y personal (tabla de la derecha)
    cab = next((n for n, r in enumerate(filas) if any(_sin_acentos(c) == "patente" for c in r)), None)
    if cab is not None:
        cols = [_sin_acentos(c) for c in filas[cab]]
        idx = lambda nombre: next((i for i, c in enumerate(cols) if c.startswith(nombre)), None)
        ip, im, imo, ifl, iv, ipe = idx("patente"), idx("marca"), idx("modelo"), idx("n° flota") or idx("n flota"), idx("version"), idx("personal")
        for r in filas[cab + 1:]:
            g = lambda i: r[i].strip() if i is not None and i < len(r) else ""
            if g(ip):
                vehiculos.append({"Patente": g(ip).upper().replace(" ", ""), "Marca": g(im), "Modelo": g(imo),
                                  "NroFlota": g(ifl), "Version": g(iv)})
            if g(ipe):
                personal.append(g(ipe))
    return fecha, salidas, vehiculos, personal


def nombres_canonicos(personal, otros):
    """Arma un nombre único por chofer ('Apellido Nombre'), uniendo por apellido + inicial:
    'CACERES J.' (planilla) = 'CACERES, JAVIER IVAN' (YPF) = 'Cáceres Javier' (personal)."""
    def clave(nombre):
        t = _sin_acentos(nombre).replace(".", " ")
        if "," in t:
            ap, no = t.split(",", 1)
            ap, no = ap.split(), no.split()
        else:
            ws = t.split()
            ap, no = ws[:1], ws[1:]
        if not ap:
            return None
        return (ap[0], no[0][0] if no and no[0] else "")
    def lindo(nombre):
        if "," in nombre:
            ap, no = nombre.split(",", 1)
            nombre = f"{ap.split()[0]} {no.split()[0] if no.split() else ''}"
        return " ".join(w.capitalize() for w in nombre.replace(".", ". ").split()).strip()
    from difflib import SequenceMatcher
    reg = {}
    def buscar(k):
        """Clave exacta o, si no, mismo inicial y apellido parecido (errores de tipeo: NUEZ/NUÑEZ)."""
        if k in reg:
            return k
        if not k or not k[1]:
            return None
        cand = [(SequenceMatcher(None, k[0], ap).ratio(), (ap, ini)) for (ap, ini) in reg if ini == k[1]]
        cand = [c for c in cand if c[0] >= 0.8]
        return max(cand)[1] if cand else None
    for n in personal:                                   # prioridad 1: lista de personal
        k = clave(n)
        if k and k not in reg:
            reg[k] = " ".join(w.capitalize() for w in n.split())
    for n in otros:                                      # prioridad 2: nombre completo de YPF
        k = clave(n)
        if k and "," in n and not buscar(k):
            reg[k] = lindo(n)
    def canon(n):
        if not n or not str(n).strip():
            return ""
        k = clave(n)
        kk = buscar(k)
        if kk:
            return reg[kk]
        if k and not k[1]:                              # solo un nombre ('OSCAR'): buscar por nombre o apellido único
            c = [v for (ap, ini), v in reg.items() if ap == k[0] or _sin_acentos(v).split()[-1:] == [k[0]]]
            if len(c) == 1:
                return c[0]
        return lindo(str(n))
    return canon


def actualizar_planilla():
    """Guarda la salida de cada día (chofer y reparto por móvil) con la fecha que dice la planilla.
    La planilla se completa el día anterior (ej.: el jueves a la tarde ya tiene la del viernes), así que se lee
    en cada corrida y se guarda bajo SU fecha, si es de los últimos 3 días o de mañana. Se sigue actualizando
    hasta las 12:00 de ese día por si la corrigen; después queda fija."""
    from datetime import date, timedelta
    hoy, ahora = date.today(), datetime.now()
    salidas = _leer_json(ARCHIVO_SALIDAS, {})
    fecha, sal, veh, per = leer_planilla()
    flota = {"vehiculos": veh, "personal": per, "leido": ahora.isoformat(timespec="seconds")}
    ARCHIVO_FLOTA.write_text(json.dumps(flota, ensure_ascii=False), encoding="utf-8")
    if not fecha:
        log("  Planilla de salidas: no encontré la fecha, se reintenta más tarde")
        return salidas, flota
    if not (hoy - timedelta(days=3) <= fecha <= hoy + timedelta(days=1)):
        log(f"  Planilla de salidas: tiene fecha {fecha:%d/%m/%Y}, fuera de rango; no se guarda")
        return salidas, flota
    clave = fecha.isoformat()
    cerrada = fecha < hoy or (fecha == hoy and ahora.hour >= HORA_CIERRE_PLANILLA)
    if clave in salidas and cerrada:
        return salidas, flota
    if not sal:
        return salidas, flota
    nuevo = clave not in salidas or salidas[clave].get("moviles") != sal
    salidas[clave] = {"leido": ahora.isoformat(timespec="seconds"), "moviles": sal}
    ARCHIVO_SALIDAS.write_text(json.dumps(salidas, ensure_ascii=False), encoding="utf-8")
    if nuevo:
        log(f"  Planilla de salidas {fecha:%d/%m}: {len(sal)} móviles con chofer y reparto")
    return salidas, flota


# ------------------------------------------------- Cargas (Centro de Monitoreo nuevo)
# nuevo.monitoreoruta.com -> Analítica -> Proyección Consumo Combustible. La pantalla pide todo a una API
# con el token de la sesión: cada carga con litros, precio, estación, clasificación y desvío de rendimiento.
URL_MONITOREO_NUEVO = "https://nuevo.monitoreoruta.com/Home/Analytics"
URL_LOGIN_NUEVO = "https://nuevo.monitoreoruta.com/Auth/Login?returnUrl=%2FHome%2FAnalytics"
API_CARGAS = "https://api.trackiot.io/analytics/api/dashboards/pipeline-8ecd4e6dd743/data"
ARCHIVO_CARGAS = DIR_CAPTURA / "cargas_monitoreo.json"
ARCHIVO_PROYECCION = DIR_CAPTURA / "proyeccion_combustible.json"
MIN_ENTRE_CARGAS = 30        # minutos entre lecturas
HORAS_PAUSA_SUMINISTRO = 24  # si YPF en Ruta rechaza el login (para no bloquear la cuenta)

JS_CARGAS = r"""
const [api, desde, hasta, cb] = arguments;
(async () => {
  try {
    const t = await fetch('/Auth/Token', {credentials: 'include'});
    if (!t.ok) return cb({error: 'token HTTP ' + t.status});
    const token = (await t.json()).accessToken;
    if (!token) return cb({error: 'el portal no entregó el token'});
    const q = new URLSearchParams({desde, hasta, timezone: 'America/Argentina/Buenos_Aires', comparativo: 'true', granularidad: 'week'});
    const r = await fetch(api + '?' + q, {headers: {Authorization: 'Bearer ' + token}});
    if (!r.ok) return cb({error: 'cargas HTTP ' + r.status});
    const d = await r.json();
    if (!d.tabla_cargas || d.tabla_cargas.error || !Array.isArray(d.tabla_cargas.data)) return cb({error: 'la respuesta no trajo la tabla de cargas'});
    cb({cargas: d.tabla_cargas.data, proyeccion: (d.forecast_por_vehiculo || {}).data || []});
  } catch (e) { cb({error: String(e)}); }
})();
"""


def normalizar_carga(r):
    """Una carga del Centro de Monitoreo, con los mismos campos que las de Suministro. La hora viene en UTC."""
    from datetime import timezone
    f = datetime.fromisoformat(str(r["transactionDate"]).replace("Z", "+00:00"))
    if f.tzinfo is None:
        f = f.replace(tzinfo=timezone.utc)
    f = f.astimezone()
    conductor = str(r.get("driverName") or "").strip()
    pct = r.get("desvio_rendimiento_pct")
    con_desvio = r.get("desvio_rendimiento") == "Con desvío"
    monto = float(r.get("monto_ars") or 0)
    return {
        "Fecha": f"{f:%d/%m/%Y %H:%M:%S}", "Patente": str(r.get("plate") or "").strip().upper(),
        "Conductor": "" if conductor.lower() in ("none", "null", "-") else conductor,
        "Litros": round(float(r.get("litersFuelLoad") or 0), 3), "Importe": round(monto, 2),
        "PrecioLitro": r.get("unitPrice"), "Estacion": str(r.get("stationName") or "").strip(),
        "Producto": str(r.get("productDescription") or "").strip(),
        "Clasificacion": r.get("nivel_alerta") or "", "Incidente": r.get("tipo_incidente") or "",
        "Desvio": (r.get("nivel_desvio_rendimiento") or "Con desvío") if con_desvio else "",
        "DesvioPct": pct,
        # combustible consumido de más, igual que lo calcula YPF (solo si gastó más de lo esperado)
        "CostoDesvio": round(monto * (1 - 1 / (1 + pct / 100)), 0) if con_desvio and pct and pct > 0 else 0,
        "KmYPF": r.get("km_delta"), "Lat": r.get("transactionLat"), "Lon": r.get("trnsactionLon"),
        "Fuente": "Centro de Monitoreo",
    }


def fuentes_de_cargas(consumos):
    """Cargas (Suministro + Centro de Monitoreo) y proyección, como las lee el tablero."""
    out = {}
    cargas = unir_cargas(consumos, list(_leer_json(ARCHIVO_CARGAS, {}).values()))
    if cargas:
        out["YPF en Ruta · Consumos"] = cargas
    proy = _leer_json(ARCHIVO_PROYECCION, [])
    if proy:
        out["Centro de Monitoreo · Proyección"] = proy
    return out


def leer_cargas_monitoreo(driver):
    """Lee las cargas y la proyección de combustible, y las suma al historial guardado."""
    from datetime import date, timedelta
    est = _leer_json(ARCHIVO_CONSULTAS, {}).get("cargas", {})
    hist = _leer_json(ARCHIVO_CARGAS, {})
    if hist and est.get("ok") and est.get("ultimo_ok") and \
            (datetime.now() - datetime.fromisoformat(est["ultimo_ok"])).total_seconds() < MIN_ENTRE_CARGAS * 60:
        return
    driver.get(URL_LOGIN_NUEVO)       # si ya hay sesión de YPF pasa de largo; si no, lleva al login
    time.sleep(6)
    asegurar_sesion(driver, URL_MONITOREO_NUEVO)
    if "nuevo.monitoreoruta.com/home" not in driver.current_url.lower():
        driver.get(URL_MONITOREO_NUEVO)
        time.sleep(4)
    if "nuevo.monitoreoruta.com/home" not in driver.current_url.lower():
        raise RuntimeError(f"no se pudo entrar a la Analítica nueva ({re.sub(r'[?#].*', '', driver.current_url)})")
    hoy = date.today()
    desde = hoy - timedelta(days=60 if hist else 180)
    driver.set_script_timeout(120)
    r = driver.execute_async_script(JS_CARGAS, API_CARGAS, desde.isoformat(), hoy.isoformat())
    if not r or r.get("error"):
        raise RuntimeError(r.get("error") if r else "sin respuesta")
    antes = len(hist)
    for fila in r["cargas"]:
        c = normalizar_carga(fila)
        if c["Patente"] and c["Litros"]:
            hist[f"{fila['transactionDate']}|{c['Patente']}|{c['Litros']}"] = c   # se pisa: YPF puede reclasificarla
    ARCHIVO_CARGAS.write_text(json.dumps(hist, ensure_ascii=False), encoding="utf-8")
    if r["proyeccion"]:
        ARCHIVO_PROYECCION.write_text(json.dumps([
            {"Patente": str(x.get("plate") or "").upper(), "Semana": str(x.get("semana") or "")[:10],
             "Litros": x.get("litros_forecast"), "Importe": x.get("gasto_forecast")} for x in r["proyeccion"]], ensure_ascii=False), encoding="utf-8")
    ultima = max((_fecha_carga(c["Fecha"]) for c in hist.values()), default=None)
    log(f"  Cargas del Centro de Monitoreo: {len(r['cargas'])} leídas · {len(hist) - antes} nuevas · {len(hist)} guardadas")
    marcar("cargas", bool(hist), f"{len(hist)} cargas guardadas · {len(hist) - antes} nuevas · última carga: {ultima:%d/%m/%Y %H:%M}"
           if ultima else "la consulta anduvo pero no trajo cargas")


def unir_cargas(suministro, monitoreo):
    """Junta las cargas de Suministro y del Centro de Monitoreo sin contar dos veces la misma.
    Es la misma carga si coinciden los litros y la patente (hasta 4 h de diferencia), o los litros y la
    hora casi exacta (hasta 10 min) aunque la patente de la tarjeta sea otra."""
    salida = [dict(c) for c in suministro]
    por_litros = {}
    for c in salida:
        por_litros.setdefault(round((c.get("Litros") or 0) * 10), []).append((_fecha_carga(c.get("Fecha")), c))
    usadas = set()
    for m in sorted(monitoreo, key=lambda c: _fecha_carga(c["Fecha"])):
        f, base, mejor = _fecha_carga(m["Fecha"]), round(m["Litros"] * 10), None
        for k in (base - 1, base, base + 1):
            for fs, c in por_litros.get(k, []):
                if fs is None or id(c) in usadas or abs((c.get("Litros") or 0) - m["Litros"]) > 0.02:
                    continue
                dt = abs((fs - f).total_seconds())
                if dt <= (4 * 3600 if c.get("Patente") == m["Patente"] else 600) and (mejor is None or dt < mejor[0]):
                    mejor = (dt, c)
        if mejor:
            c = mejor[1]
            usadas.add(id(c))
            for k, v in m.items():
                if k not in ("Fecha", "Patente", "Litros", "Importe", "Fuente") and not (k in ("Conductor", "Estacion", "Producto") and c.get(k)):
                    c[k] = v
        else:
            salida.append(dict(m))
    return salida


def capturar_extras(driver, url_vivo):
    """Lee de YPF en Ruta solo lo necesario:
       - Consumos: la primera vez todas las páginas; después solo las 2 primeras (cargas nuevas)
         y se suman al historial guardado sin duplicar.
       - Tarjetas (patente de cada tarjeta): cada 12 horas."""
    urls = [u for u in URLS_DATOS if "monitoreoruta" not in u]
    sello = datetime.now().strftime("%Y%m%d_%H%M%S")
    reportes = None
    try:
        reportes = actualizar_reportes(driver)
    except Exception as e:
        err = str(e).splitlines()[0][:150]
        log(f"  Reportes del Centro de Monitoreo: FALLÓ ({err})")
        est = _leer_json(ARCHIVO_CONSULTAS, {})
        for k in ("distancia", "manejo"):
            if est.get(k, {}).get("intento", "") < datetime.now().isoformat(timespec="seconds")[:16]:
                marcar(k, False, err)
    try:
        leer_alertas(driver)
    except Exception as e:
        log(f"  Alertas del Monitor: FALLÓ ({str(e).splitlines()[0][:150]})")
        marcar("alertas", False, str(e).splitlines()[0][:150])
    try:
        leer_cargas_monitoreo(driver)
    except Exception as e:
        log(f"  Cargas del Centro de Monitoreo: FALLÓ ({str(e).splitlines()[0][:150]})")
        marcar("cargas", False, str(e).splitlines()[0][:150])
    try:
        salidas, _ = actualizar_planilla()
        from datetime import date
        ult = max(salidas) if salidas else None
        hoy_p = date.today().isoformat()
        marcar("planilla", bool(ult and ult >= hoy_p), f"última planilla guardada: {datetime.fromisoformat(ult):%d/%m/%Y}" if ult else "no hay ninguna planilla guardada"
               + ("" if ult and ult >= hoy_p else " (falta la de hoy)"))
    except Exception as e:
        log(f"  Planilla de salidas: FALLÓ ({str(e).splitlines()[0][:150]})")
        marcar("planilla", False, str(e).splitlines()[0][:150])
    consumos = _leer_json(ARCHIVO_CONSUMOS, [])
    tarjetas = _leer_json(ARCHIVO_TARJETAS, {"fecha": "", "filas": []})
    extras = {}
    t0 = time.time()
    # Si YPF en Ruta rechazó el login, se reintenta recién después de un día (para no bloquear la cuenta)
    est = _leer_json(ARCHIVO_CONSULTAS, {}).get("suministro", {})
    pausa = (not est.get("ok", True) and "incorrect" in est.get("detalle", "")
             and (datetime.now() - datetime.fromisoformat(est["intento"])).total_seconds() < HORAS_PAUSA_SUMINISTRO * 3600)
    login_ruta_fallo = False
    for url in urls:
        u = url.lower()
        if "everilion" in u and (pausa or login_ruta_fallo):
            log(f"  {nombre_vista(url)}: en pausa (YPF rechazó el login hace menos de {HORAS_PAUSA_SUMINISTRO} h)")
            continue
        try:
            if "authservices/signin" in u:
                # solo inicia sesión si hace falta
                driver.get(url); time.sleep(3)
                asegurar_sesion(driver, url)
                continue
            if "/tarjeta" in u:
                edad = (datetime.now() - datetime.fromisoformat(tarjetas["fecha"])).total_seconds() / 3600 \
                    if tarjetas.get("fecha") else 999
                if edad < HORAS_TARJETAS and tarjetas["filas"]:
                    marcar("tarjetas", True, f"{len(tarjetas['filas'])} tarjetas · se releen cada {HORAS_TARJETAS} h")
                    continue
                nuevas = capturar_vista(driver, url, sello, espera=ESPERA_YPF_SEG, max_paginas=10)
                filas = [normalizar_tarjeta(r) for r in (max(nuevas.values(), key=len) if nuevas else [])]
                filas = [r for r in filas if r["Tarjeta"]]
                if filas:
                    tarjetas = {"fecha": datetime.now().isoformat(timespec="seconds"), "filas": filas}
                    ARCHIVO_TARJETAS.write_text(json.dumps(tarjetas, ensure_ascii=False), encoding="utf-8")
                log(f"  Tarjetas: {len(filas)}")
                marcar("tarjetas", bool(filas), f"{len(filas)} tarjetas leídas" if filas else "la pantalla abrió pero no trajo tarjetas")
            elif "/suministro" in u:
                paginas = 2 if consumos else 40
                nuevas = capturar_vista(driver, url, sello, espera=ESPERA_YPF_SEG, max_paginas=paginas)
                filas = [normalizar_consumo(r) for r in (max(nuevas.values(), key=len) if nuevas else [])]
                filas = [r for r in filas if r["Fecha"] and r["Litros"]]
                clave = lambda r: f"{r['Fecha']}|{r['Tarjeta']}|{r['Litros']}"
                vistos = {clave(r) for r in consumos}
                agregadas = 0
                for r in filas:
                    k = clave(r)
                    if k not in vistos:
                        consumos.append(r); vistos.add(k); agregadas += 1
                if agregadas:
                    ARCHIVO_CONSUMOS.write_text(json.dumps(consumos, ensure_ascii=False), encoding="utf-8")
                log(f"  Consumos: {agregadas} cargas nuevas · {len(consumos)} en total")
                marcar("suministro", bool(filas), f"{len(filas)} cargas leídas · {agregadas} nuevas · {len(consumos)} guardadas" if filas else "la pantalla abrió pero no trajo cargas")
            else:
                nuevas = capturar_vista(driver, url, sello, espera=ESPERA_YPF_SEG, max_paginas=5)
                extras.update(nuevas)
        except Exception as e:
            log(f"  {nombre_vista(url)}: FALLÓ ({str(e).splitlines()[0][:120]})")
            if "incorrect" in str(e):
                login_ruta_fallo = True
            if "/suministro" in u:
                marcar("suministro", False, str(e).splitlines()[0][:150])
            elif "/tarjeta" in u:
                marcar("tarjetas", False, str(e).splitlines()[0][:150])
    dist, man = reportes or (_leer_json(ARCHIVO_DISTANCIA, {}), _leer_json(ARCHIVO_MANEJO, {}))
    if dist:
        extras["Reportes · Distancia diaria"] = list(dist.values())
    if man:
        extras["Reportes · Manejo diario"] = [v for v in man.values() if v.get("Patente") != "-"]
    al = _leer_json(ARCHIVO_ALERTAS, {})
    if al:
        extras["Centro de Monitoreo · Alertas"] = list(al.values())
    extras.update(fuentes_de_cargas(consumos))
    if tarjetas.get("filas"):
        extras["YPF en Ruta · Tarjetas"] = tarjetas["filas"]
    log(f"YPF en Ruta leído en {time.time() - t0:.0f}s")
    entrar_monitoreo(driver, url_vivo)  # vuelve al Centro de Monitoreo
    return extras


def secciones_ypf_en_ruta(driver):
    """Links del menú de YPF en Ruta (/ilionMVC/custom/YPF/...), sin salir/logout."""
    malos = ("logout", "logoff", "salir", "/account/", "cerrar", ".css", ".js", ".png", ".pdf", "javascript:", "#",
             "/edit", "/create", "/delete", "descargar", "carga", "asignar", "activar", "nuevo", "baja")
    urls = []
    for a in driver.find_elements(By.CSS_SELECTOR, "a[href]"):
        try:
            h = a.get_attribute("href") or ""
        except WebDriverException:
            continue
        hl = h.lower()
        if "/ilionmvc/custom/ypf/" in hl and not any(m in hl for m in malos):
            h = h.split("#")[0]
            if h not in urls:
                urls.append(h)
    if urls:
        log(f"  YPF en Ruta: {len(urls)} secciones encontradas en el menú")
    return urls[:30]


def cargar_extras_guardados():
    extras = {}
    c = _leer_json(ARCHIVO_CONSUMOS, [])
    t = _leer_json(ARCHIVO_TARJETAS, {}).get("filas", [])
    d = _leer_json(ARCHIVO_DISTANCIA, {})
    m = _leer_json(ARCHIVO_MANEJO, {})
    if d:
        extras["Reportes · Distancia diaria"] = list(d.values())
    if m:
        extras["Reportes · Manejo diario"] = [v for v in m.values() if v.get("Patente") != "-"]
    al = _leer_json(ARCHIVO_ALERTAS, {})
    if al:
        extras["Centro de Monitoreo · Alertas"] = list(al.values())
    extras.update(fuentes_de_cargas(c))
    if t:
        extras["YPF en Ruta · Tarjetas"] = t
    return extras


def main_monitoreo():
    url = URLS_DATOS[0]
    cerrar_chrome_del_bot()
    log(f"Modo Centro de Monitoreo: consulta cada {MUESTREO_SEG}s (límite velocidad {VEL_LIMITE:.0f} km/h)")
    driver = crear_driver()
    ultimo_log = 0
    try:
        for intento in range(3):
            try:
                entrar_monitoreo(driver, url)
                break
            except Exception as e:
                log(f"ERROR al iniciar sesión (intento {intento + 1}/3): {str(e).splitlines()[0]}")
                if intento == 2:
                    log("No se pudo iniciar sesión. Revisá usuario y clave en config.env "
                        "y probá entrar a mano a monitoreoruta.com.")
                    return
                time.sleep(60)
        extras = cargar_extras_guardados()
        try:
            extras = capturar_extras(driver, url) or extras
        except Exception as e:
            log(f"ERROR leyendo pantallas adicionales: {str(e).splitlines()[0]}")
        ultimo_extra = time.time()
        fallos = 0
        while True:
            try:
                if time.time() - ultimo_extra > INTERVALO_MIN * 60:
                    ultimo_extra = time.time()
                    try:
                        extras = capturar_extras(driver, url) or extras
                    except Exception as e:
                        log(f"ERROR leyendo pantallas adicionales: {str(e).splitlines()[0]}")
                devs = consultar_vivo(driver)
                if devs is None:
                    raise RuntimeError("la sesión venció o el portal no respondió")
                devs = unificar_por_patente(devs)
                marcar("vivo", True, f"{len(devs)} vehículos")
                ahora = datetime.now()
                guardar_muestra(devs, ahora)
                filas = leer_historial()
                hoy = [r for r in filas if r["_ts"].date() == ahora.date()]
                escribir_datos(estado_vivo(devs, hoy), resumen_diario(filas), extras, filas)
                fallos = 0
                if time.time() - ultimo_log > 600 or UNA_VEZ:  # resumen en pantalla cada 10 min
                    mov = sum(1 for d in devs if float(d.get("speed") or 0) >= VEL_RALENTI)
                    ral = sum(1 for d in devs if d.get("ignition") and float(d.get("speed") or 0) < VEL_RALENTI)
                    log(f"OK: {len(devs)} vehículos · {mov} en movimiento · {ral} en ralentí")
                    ultimo_log = time.time()
            except Exception as e:
                fallos += 1
                log(f"ERROR: {str(e).splitlines()[0]} — reintentando")
                marcar("vivo", False, str(e).splitlines()[0][:150])
                try:
                    if fallos >= 3:
                        driver.quit()
                        driver = crear_driver()
                    entrar_monitoreo(driver, url)
                except Exception as e2:
                    log(f"ERROR al volver a entrar: {str(e2).splitlines()[0]}")
                    time.sleep(60)
            if UNA_VEZ:
                break
            time.sleep(MUESTREO_SEG)
    finally:
        driver.quit()


# ---------------------------------------------------------------------- main
def main():
    DIR_CAPTURA.mkdir(exist_ok=True)
    log(f"Bot YPF Ruta iniciado (cada {INTERVALO_MIN} min)")
    driver = crear_driver()
    log("Direcciones configuradas:")
    log(f"  login: {URL_LOGIN}")
    for u in URLS_DATOS:
        log(f"  datos: {u}")
    try:
        try:
            log(f"Abriendo: {URL_LOGIN}")
            driver.get(URL_LOGIN)
            time.sleep(3)
        except WebDriverException as e:
            log(f"ERROR al abrir la página de login: {str(e).splitlines()[0]}")
            log("  -> Revisá URL_LOGIN en config.env y la conexión a internet.")
        while True:
            try:
                actualizar(driver)
            except Exception as e:
                msg = str(e).split("\n")[0].replace("Message: ", "")
                log(f"ERROR: {msg}")
                if "ERR_NAME_NOT_RESOLVED" in msg or "ERR_INTERNET_DISCONNECTED" in msg:
                    log("  -> No se pudo encontrar el sitio. Revisá que la dirección en config.env esté bien "
                        "escrita (ver arriba cuál falló) y que esta PC tenga internet.")
                try:  # reinicia el navegador ante fallas
                    driver.quit()
                except Exception:
                    pass
                driver = crear_driver()
            if UNA_VEZ:
                break
            time.sleep(INTERVALO_MIN * 60)
    finally:
        driver.quit()


if __name__ == "__main__":
    if URLS_DATOS and "monitoreoruta" in URLS_DATOS[0]:
        main_monitoreo()
    else:
        main()
