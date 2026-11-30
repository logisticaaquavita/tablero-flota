"""
Corrida en la nube (GitHub Actions) del tablero de flota YPF Ruta.

Cada 10 minutos GitHub ejecuta este script, que:
  1. Recupera el estado guardado (historial GPS, consumos, reportes, planilla, cookies)
     desde publicado/estado.enc, encriptado con CLAVE_ESTADO.
  2. Corre una vez el bot (ypf_ruta_bot.py --una-vez).
  3. Vuelve a guardar el estado encriptado y publica los datos del tablero
     encriptados con WEB_CLAVE (datos.enc), junto con las páginas.

El repositorio es público: nada se publica sin encriptar.

Uso local (para generar el estado inicial a partir de la PC):
  python nube.py --empaquetar-inicial <carpeta_del_bot>
"""

import base64
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
from dotenv import load_dotenv

BASE = Path(__file__).resolve().parent
PUBLICADO = BASE / "publicado"           # contenido de la rama gh-pages (la página)
ITERACIONES = 200_000
PAGINAS = ["index.html", "gestion.html", "dashboard.html", "nube.js"]
LINEAS_LOG = 400


# ------------------------------------------------------------- encriptación
def _clave(texto, sal):
    kdf = PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=sal, iterations=ITERACIONES)
    return kdf.derive(texto.encode("utf-8"))


def encriptar(datos: bytes, texto_clave: str) -> bytes:
    sal, iv = os.urandom(16), os.urandom(12)
    ct = AESGCM(_clave(texto_clave, sal)).encrypt(iv, datos, None)
    b = lambda x: base64.b64encode(x).decode()
    return json.dumps({"v": 1, "iter": ITERACIONES, "sal": b(sal), "iv": b(iv), "ct": b(ct)}).encode()


def desencriptar(paquete: bytes, texto_clave: str) -> bytes:
    p = json.loads(paquete)
    d = lambda k: base64.b64decode(p[k])
    kdf = PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=d("sal"), iterations=p.get("iter", ITERACIONES))
    return AESGCM(kdf.derive(texto_clave.encode("utf-8"))).decrypt(d("iv"), d("ct"), None)


# ------------------------------------------------------------- estado
def archivos_de_estado(carpeta: Path):
    """Lo que hay que conservar entre corridas (sin capturas de pantalla ni HTML crudo)."""
    for f in sorted((carpeta / "captura").glob("*.json")):
        if not f.name.startswith("red_"):
            yield f
    yield from sorted((carpeta / "historial").glob("*.csv"))[-35:]
    for f in ("perfil_chrome/Local State", "perfil_chrome/Default/Cookies"):
        if (carpeta / f).exists():
            yield carpeta / f


def empaquetar(carpeta: Path) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for f in archivos_de_estado(carpeta):
            tar.add(f, arcname=f.relative_to(carpeta).as_posix())
        log = carpeta / "bot.log"
        if log.exists():
            lineas = log.read_text(encoding="utf-8", errors="ignore").splitlines()[-LINEAS_LOG:]
            datos = ("\n".join(lineas) + "\n").encode("utf-8")
            info = tarfile.TarInfo("bot.log"); info.size = len(datos)
            tar.addfile(info, io.BytesIO(datos))
    return buf.getvalue()


def desempaquetar(datos: bytes, carpeta: Path):
    with tarfile.open(fileobj=io.BytesIO(datos), mode="r:gz") as tar:
        for m in tar.getmembers():
            destino = (carpeta / m.name).resolve()
            if not m.isfile() or carpeta.resolve() not in destino.parents:
                continue  # solo archivos comunes y dentro de la carpeta
            destino.parent.mkdir(parents=True, exist_ok=True)
            destino.write_bytes(tar.extractfile(m).read())


# ------------------------------------------------------------- corrida
def _del_config(nombre):
    """Lee NOMBRE=valor de config.env aunque el archivo tenga líneas que dotenv no entiende."""
    import re
    try:
        texto = (BASE / "config.env").read_text(encoding="utf-8", errors="ignore")
    except FileNotFoundError:
        return ""
    m = re.search(rf"^\s*(?:export\s+)?{nombre}\s*[=:]\s*(.+?)\s*$", texto, re.M | re.I)
    return m.group(1).strip().strip('"').strip("'") if m else ""


def diagnostico_config():
    import re
    try:
        texto = (BASE / "config.env").read_text(encoding="utf-8", errors="ignore")
    except FileNotFoundError:
        print("config.env: no existe (falta el secreto CONFIG_ENV)")
        return
    claves = sorted(set(re.findall(r"^\s*([A-Z_][A-Z0-9_]*)\s*=", texto, re.M)))
    print(f"config.env: {len(texto.splitlines())} líneas · datos encontrados: {', '.join(claves) or 'ninguno'}", flush=True)
    # Forma de cada línea, sin mostrar valores (el registro de Actions es público)
    formas = []
    for linea in texto.splitlines():
        l = linea.strip()
        if not l:
            formas.append("vacía")
        elif l.startswith("#"):
            formas.append("comentario")
        elif re.match(r"https?://", l):
            formas.append("url")
        elif "=" in l:
            k = l.split("=", 1)[0].strip()
            formas.append(f"{k}=…" if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_ ]*", k) else "otro=…")
        else:
            formas.append("texto")
    print("config.env, línea por línea: " + " | ".join(formas), flush=True)


def requerido(nombre):
    v = os.getenv(nombre, "").strip() or _del_config(nombre)
    if not v:
        sys.exit(f"Falta el secreto {nombre} (GitHub → Settings → Secrets and variables → Actions)")
    return v


URLS_POR_DEFECTO = """
# Agregado automáticamente en la nube (el secreto CONFIG_ENV no traía URLS_DATOS)
URL_LOGIN=https://monitoreoruta.com/OnlineTracking/Index/es
URLS_DATOS=https://monitoreoruta.com/OnlineTracking/Index/es
  https://produccionypfyer.everilion.com/ilionMVC/custom/YPF/Suministro/Index
  https://produccionypfyer.everilion.com/ilionMVC/custom/YPF/Tarjeta/Index
"""


def completar_config():
    import re
    f = BASE / "config.env"
    texto = f.read_text(encoding="utf-8", errors="ignore") if f.exists() else ""
    if not re.search(r"^URLS?_DATOS\s*=", texto, re.M):
        f.write_text(texto.rstrip("\n") + "\n" + URLS_POR_DEFECTO, encoding="utf-8")
        print("config.env: sin URLS_DATOS, uso las direcciones del Centro de Monitoreo y YPF en Ruta", flush=True)


def corrida():
    completar_config()
    load_dotenv(BASE / "config.env")
    diagnostico_config()
    clave_estado = requerido("CLAVE_ESTADO")
    clave_web = requerido("WEB_CLAVE")
    if len(clave_web) < 10:
        sys.exit("WEB_CLAVE tiene que tener al menos 10 caracteres")
    PUBLICADO.mkdir(exist_ok=True)

    # 1) Recuperar estado: el de la última corrida o, la primera vez, el inicial del repositorio
    for origen in (PUBLICADO / "estado.enc", BASE / "estado_inicial.enc"):
        if origen.exists():
            try:
                desempaquetar(desencriptar(origen.read_bytes(), clave_estado), BASE)
                print(f"Estado recuperado de {origen.name}")
                break
            except Exception as e:
                print(f"No se pudo abrir {origen.name}: {e}")
    (BASE / "captura").mkdir(exist_ok=True)

    # 2) Una corrida del bot
    env = dict(os.environ, MUESTREO_SEG=os.getenv("MUESTREO_SEG", "600"))
    r = subprocess.run([sys.executable, str(BASE / "ypf_ruta_bot.py"), "--una-vez"], env=env, cwd=BASE)
    print(f"El bot terminó con código {r.returncode}")

    # 3) Guardar estado y publicar
    (PUBLICADO / "estado.enc").write_bytes(encriptar(empaquetar(BASE), clave_estado))
    datos_js = BASE / "datos.js"
    if datos_js.exists():
        (PUBLICADO / "datos.enc").write_bytes(encriptar(datos_js.read_bytes(), clave_web))
    for p in PAGINAS:
        shutil.copy(BASE / p, PUBLICADO / p)
    (PUBLICADO / ".nojekyll").write_text("")
    for viejo in ("datos.js", "config.env"):  # nunca publicar sin encriptar
        (PUBLICADO / viejo).unlink(missing_ok=True)


def empaquetar_inicial(carpeta_bot):
    """Genera estado_inicial.enc con el historial de la PC (se corre una sola vez)."""
    clave = requerido("CLAVE_ESTADO")
    datos = empaquetar(Path(carpeta_bot))
    (BASE / "estado_inicial.enc").write_bytes(encriptar(datos, clave))
    print(f"estado_inicial.enc listo ({len(datos) // 1024} KB comprimido)")


if __name__ == "__main__":
    if len(sys.argv) > 2 and sys.argv[1] == "--empaquetar-inicial":
        empaquetar_inicial(sys.argv[2])
    else:
        corrida()
