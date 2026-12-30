"""
Corrida en la nube (GitHub Actions) del tablero de flota YPF Ruta.

Modo TURNO (el que usa GitHub, desde el 10/12/2026):  python nube.py --turno
  1. Recupera el estado guardado (historial GPS, consumos, reportes, planilla, alertas, cookies)
     desde publicado/estado.enc, encriptado con CLAVE_ESTADO.
  2. Arranca el bot en modo continuo: entra UNA vez a YPF y consulta en un bucle
     (en vivo cada 2 min; reportes, alertas, planilla y cargas cada 5 min).
  3. Cada 5 minutos guarda el estado encriptado y publica datos.enc (encriptado con WEB_CLAVE).
  4. Un vigilante reinicia el bot si se cae o si deja de producir datos.
  5. A las 5 h 40 min (GitHub corta los trabajos a las 6 h), o si se subió código nuevo,
     publica por última vez y termina; el próximo turno ya está esperando en la cola.

Modo de una sola corrida (el anterior):  python nube.py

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
PAGINAS = ["index.html", "gestion.html", "gestion-anterior.html", "dashboard.html", "nube.js",
           "indicadores.html", "indicadores-sw.js", "indicadores.webmanifest", "indicadores-panel.enc",
           "indicadores-180.png", "indicadores-512.png"]
# Archivo de Drive, ya encriptado, que alimenta indicadores.html. Vacío = todavía no hay.
INDICADORES_ID = "1a6rHBIp0_upHETj6KsPiHCVrf1MbK2qt"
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


_ULTIMO_BUENO = {}   # último contenido válido de cada JSON (por si el bot lo está escribiendo justo ahora)


def _contenido_seguro(f: Path) -> bytes:
    """Lee un archivo del estado. Si es un JSON a medio escribir, reintenta y si no, usa la última versión buena."""
    import time
    for _ in range(3):
        datos = f.read_bytes()
        if f.suffix != ".json":
            return datos
        try:
            json.loads(datos)
            _ULTIMO_BUENO[f] = datos
            return datos
        except Exception:
            time.sleep(0.5)
    return _ULTIMO_BUENO.get(f, datos)


def empaquetar(carpeta: Path) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for f in archivos_de_estado(carpeta):
            try:
                datos = _contenido_seguro(f)
            except OSError:
                continue
            info = tarfile.TarInfo(f.relative_to(carpeta).as_posix()); info.size = len(datos)
            tar.addfile(info, io.BytesIO(datos))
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
"""


def completar_config():
    import re
    f = BASE / "config.env"
    texto = f.read_text(encoding="utf-8", errors="ignore") if f.exists() else ""
    if not re.search(r"^URLS?_DATOS\s*=", texto, re.M):
        f.write_text(texto.rstrip("\n") + "\n" + URLS_POR_DEFECTO, encoding="utf-8")
        print("config.env: sin URLS_DATOS, uso la dirección del Centro de Monitoreo", flush=True)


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


# ------------------------------------------------------------- turno continuo
TURNO_MIN = float(os.getenv("TURNO_MIN", "340"))        # 5 h 40 min (GitHub corta a las 6 h)
PUBLICAR_CADA_SEG = int(os.getenv("PUBLICAR_CADA_SEG", "300"))
SIN_DATOS_MAX_MIN = 20                                   # si datos.js no cambia en 20 min, se reinicia el bot


def _hora():
    from datetime import datetime
    return datetime.now().strftime("%H:%M:%S")


def recuperar_estado(clave_estado):
    for origen in (PUBLICADO / "estado.enc", BASE / "estado_inicial.enc"):
        if origen.exists():
            try:
                desempaquetar(desencriptar(origen.read_bytes(), clave_estado), BASE)
                print(f"Estado recuperado de {origen.name}", flush=True)
                return
            except Exception as e:
                print(f"No se pudo abrir {origen.name}: {e}", flush=True)


_ULTIMO_DATOS = {"bytes": None}


# Clave PÚBLICA de la Sala de mando: con ella se puede encriptar para la Sala, pero no abrir. La privada no está acá.
SALA_PUBLICA = int(
    "b17ccff667562e687e8b3bd1e94855839d91b4da652187c1149c8adf572d44d4dc7393db1a3c7bd0adc3ea05f6aacae79c789f9ac9bcba2dfe4e1dfe05a874eb5ec23e23f40d1906b1998d70eb5706f6f490ec438c7c859a6939eceb8ddfd06fffa87f8e3acfb31c03566c25b39f8374b0f81bc2ca670317d7d789ec976f0d22"
    "841f6dda5f76e8a7004ec97217830399f7dba1f18896b51b2fd78560fa3f603eec028bb8124fe2c5ba345f724a92295b10d7064af71196cb9fe43403e83e7f15004048cf6dda739c3cd0f5d65156e08f448a9e9fc0e0acb6cc38450ad06d0cde04d2ea1e8534315db7209b0a99100e614ee3e870f6934df189410bdd5d3d1da1", 16)
CAMPOS_SALA = ("Fecha", "Patente", "KmRecorridos", "MotorEncendido_h", "Ralenti_horas", "Viajes", "PuntajeGPS")
FUENTES_SALA = ("Reportes · Distancia diaria", "Centro de Monitoreo · Recorridos diarios")


def flota_para_sala(datos_js: bytes) -> bytes:
    """Recorridos por día para la Sala de mando, encriptados con su clave pública (RSA-KEM + AES-256-GCM)."""
    import hashlib
    texto = datos_js.decode("utf-8").strip()
    bot = json.loads(texto[texto.index("=") + 1:].rstrip(";"))
    fuentes = bot.get("fuentes") or {}
    plano = json.dumps({"actualizado": bot.get("actualizado"), "fuentes": {
        f: [{c: r.get(c) for c in CAMPOS_SALA} for r in fuentes.get(f) or []] for f in FUENTES_SALA}}, ensure_ascii=False)
    r = int.from_bytes(os.urandom(272), "big") % SALA_PUBLICA
    iv = os.urandom(12)
    ct = AESGCM(hashlib.sha256(r.to_bytes(256, "big")).digest()).encrypt(iv, plano.encode("utf-8"), None)
    b = lambda x: base64.b64encode(x).decode()
    return json.dumps({"v": 1, "k": pow(r, 65537, SALA_PUBLICA).to_bytes(256, "big").hex(), "iv": b(iv), "ct": b(ct)}).encode()


# Comparación de combustible entre meses (temporal). Se encripta con una clave PÚBLICA: con ella no se puede abrir.
COMPARACION_PUBLICA = b"""-----BEGIN PUBLIC KEY-----
MIIBojANBgkqhkiG9w0BAQEFAAOCAY8AMIIBigKCAYEAqlduSBRLhjKQf0+HdMHc
HZ9+0WUQyRSyVmzsnJs5mspkFuoIZyoiRwSxK7pW5tK1QFj0+MitbfdeX1LtG0pD
Mjlqu6nh7xi6qZzRyTq8z2AVn6eCs8Wrk42iZDrM2jZVmAsjbXEYXSKgQP9P9/7h
DKpi/zD/LVAOG0t7C9xfV8lAwQTM6ZOu+0tKw25qO5+MaYrM4BVoPo6PahmkPP6u
br0PNLwEbrkzWumqfghD/fU2YRtWbFDqICAfaAc2nK/PvZ96fsM4CPuEScvQVG4Q
fLJL7SQzRxsHMXUXbUdRGV7rYRiiv/LLFkQ66RvtFDLdT0zEtOym+2PrbRrlsJYE
AJsS7USV5uuqWiasz8fzi5As+sAnVYASDJzPUKPzMc/DlkfkfHaoUJH9GxI2vhot
nV5rwXCFN/HpZZrv65kj3HW9t8scdaG3SUhimuLlWNb6icJtD/j9zAKjxVSHSAEw
3Tl9TW/2cqer1ko7lj6IrXK1sePSVXnX10mq+qaAakkzAgMBAAE=
-----END PUBLIC KEY-----"""
CAMPOS_COMPARACION = {
    "YPF en Ruta · Consumos": ("Fecha", "Patente", "Litros", "Importe", "Producto", "Conductor", "ChoferUnificado", "Fuente", "Clasificacion", "Incidente"),
    "Reportes · Distancia diaria": ("Fecha", "Patente", "KmRecorridos", "MotorEncendido_h", "Ralenti_horas"),
    "Reportes · Manejo diario": ("Fecha", "Patente", "ExcesosVelocidad", "FrenadasBruscas", "AceleracionesBruscas", "Puntaje"),
    "Planilla · Salidas diarias": ("Fecha", "Patente", "Chofer"),
}


def comparacion_encriptada(datos_js: bytes) -> bytes:
    """Cargas y recorridos de noviembre y diciembre de 2026, encriptados (RSA-OAEP + AES-256-GCM)."""
    from cryptography.hazmat.primitives.asymmetric import padding
    from cryptography.hazmat.primitives.serialization import load_pem_public_key
    texto = datos_js.decode("utf-8").strip()
    bot = json.loads(texto[texto.index("=") + 1:].rstrip(";"))
    fuentes = bot.get("fuentes") or {}
    meses = ("/11/2026", "/12/2026")
    plano = json.dumps({"actualizado": bot.get("actualizado"), "consultas": bot.get("consultas"), "fuentes": {
        f: [{c: r.get(c) for c in campos} for r in fuentes.get(f) or [] if any(m in str(r.get("Fecha")) for m in meses)]
        for f, campos in CAMPOS_COMPARACION.items()}}, ensure_ascii=False, default=str)
    clave, iv = AESGCM.generate_key(bit_length=256), os.urandom(12)
    k = load_pem_public_key(COMPARACION_PUBLICA).encrypt(
        clave, padding.OAEP(mgf=padding.MGF1(hashes.SHA256()), algorithm=hashes.SHA256(), label=None))
    b = lambda x: base64.b64encode(x).decode()
    return json.dumps({"v": 1, "k": b(k), "iv": b(iv), "ct": b(AESGCM(clave).encrypt(iv, plano.encode("utf-8"), None))}).encode()


def traer_indicadores():
    """Copia a publicado/ los datos de la app de indicadores. Vienen encriptados y este bot no tiene la clave.
    Si algo falla queda la copia anterior: nunca frena la publicación de la flota."""
    if not INDICADORES_ID:
        return
    import json
    import urllib.request
    try:
        url = f"https://drive.google.com/uc?export=download&id={INDICADORES_ID}"
        with urllib.request.urlopen(url, timeout=20) as r:
            crudo = r.read(5_000_000)
        sobre = json.loads(crudo)
        if set(sobre) != {"v", "iter", "sal", "iv", "ct"}:   # solo se publica un archivo encriptado
            raise ValueError("formato inesperado")
        (PUBLICADO / "indicadores.enc").write_bytes(crudo)
    except Exception as e:
        print(f"[{_hora()}] Indicadores: queda la copia anterior ({type(e).__name__}: {e})", flush=True)


def preparar_publicacion(clave_estado, clave_web):
    """Deja en publicado/ el estado y los datos encriptados y las páginas. Devuelve False si no hay datos válidos."""
    (PUBLICADO / "estado.enc").write_bytes(encriptar(empaquetar(BASE), clave_estado))
    datos_js = BASE / "datos.js"
    ok = False
    if datos_js.exists():
        d = datos_js.read_bytes()
        if d.startswith(b"window.DATOS_YPF") and d.rstrip().endswith(b";"):   # completo, no a medio escribir
            _ULTIMO_DATOS["bytes"] = d
        if _ULTIMO_DATOS["bytes"]:
            (PUBLICADO / "datos.enc").write_bytes(encriptar(_ULTIMO_DATOS["bytes"], clave_web))
            try:
                (PUBLICADO / "flota-sala.enc").write_bytes(flota_para_sala(_ULTIMO_DATOS["bytes"]))
            except Exception as e:      # nunca frena la publicación del tablero
                print(f"[{_hora()}] Flota para la Sala: queda la copia anterior ({type(e).__name__}: {e})", flush=True)
            try:
                (PUBLICADO / "comparacion.enc").write_bytes(comparacion_encriptada(_ULTIMO_DATOS["bytes"]))
            except Exception as e:      # nunca frena la publicación del tablero
                print(f"[{_hora()}] Comparación de meses: no se generó ({type(e).__name__})", flush=True)
            ok = True
    for p in PAGINAS:
        shutil.copy(BASE / p, PUBLICADO / p)
    traer_indicadores()
    (PUBLICADO / ".nojekyll").write_text("")
    for viejo in ("datos.js", "config.env"):  # nunca publicar sin encriptar
        (PUBLICADO / viejo).unlink(missing_ok=True)
    return ok


def subir_a_github():
    """Publica publicado/ en la rama gh-pages (un solo commit, se reemplaza cada vez)."""
    token, repo = os.getenv("GH_PUSH_TOKEN", ""), os.getenv("GITHUB_REPOSITORY", "")
    if not token or not repo:
        print("Sin GH_PUSH_TOKEN/GITHUB_REPOSITORY: no se sube", flush=True)
        return False
    g = lambda *a: subprocess.run(["git", *a], cwd=PUBLICADO, capture_output=True, text=True, timeout=120)
    shutil.rmtree(PUBLICADO / ".git", ignore_errors=True)
    g("init", "-q", "-b", "gh-pages")
    g("config", "user.name", "bot-tablero"); g("config", "user.email", "bot-tablero@users.noreply.github.com")
    g("add", "-A")
    g("commit", "-q", "-m", "Actualización " + _hora())
    for intento in range(3):
        r = g("push", "-q", "--force", f"https://x-access-token:{token}@github.com/{repo}.git", "gh-pages")
        if r.returncode == 0:
            return True
        print(f"[{_hora()}] No se pudo subir (intento {intento + 1}): {r.stderr.replace(token, '***')[:200]}", flush=True)
        import time; time.sleep(10)
    return False


def hay_codigo_nuevo():
    """True si en main hay un commit distinto al que está corriendo (para tomar los cambios enseguida)."""
    sha, repo, token = os.getenv("GITHUB_SHA", ""), os.getenv("GITHUB_REPOSITORY", ""), os.getenv("GH_PUSH_TOKEN", "")
    if not sha or not repo:
        return False
    try:
        r = subprocess.run(["git", "ls-remote", f"https://x-access-token:{token}@github.com/{repo}.git", "refs/heads/main"],
                           capture_output=True, text=True, timeout=60)
        remoto = r.stdout.split()[0] if r.returncode == 0 and r.stdout else ""
        return bool(remoto) and remoto != sha
    except Exception:
        return False


def pedir_proximo_turno():
    """Deja pedido el próximo turno: queda en cola (mismo grupo de concurrencia) y arranca apenas termina este,
    aunque este se corte de golpe sin llegar a pedirlo al final."""
    import urllib.request
    token, repo = os.getenv("GH_PUSH_TOKEN", ""), os.getenv("GITHUB_REPOSITORY", "")
    if not token or not repo:
        return False
    req = urllib.request.Request(f"https://api.github.com/repos/{repo}/actions/workflows/actualizar.yml/dispatches",
                                 data=b'{"ref":"main"}', method="POST",
                                 headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status == 204
    except Exception as e:
        print(f"[{_hora()}] No se pudo pedir el próximo turno: {e}", flush=True)
        return False


def turno():
    import signal
    import time
    completar_config()
    load_dotenv(BASE / "config.env")
    diagnostico_config()
    clave_estado = requerido("CLAVE_ESTADO")
    clave_web = requerido("WEB_CLAVE")
    if len(clave_web) < 10:
        sys.exit("WEB_CLAVE tiene que tener al menos 10 caracteres")
    PUBLICADO.mkdir(exist_ok=True)
    recuperar_estado(clave_estado)
    (BASE / "captura").mkdir(exist_ok=True)

    env = dict(os.environ, MUESTREO_SEG=os.getenv("MUESTREO_SEG", "120"), INTERVALO_MIN=os.getenv("INTERVALO_MIN", "5"),
               PYTHONUNBUFFERED="1")
    inicio = time.time()
    bot, arranques = None, 0

    def arrancar():
        nonlocal bot, arranques
        arranques += 1
        print(f"[{_hora()}] Arrancando el bot (vez {arranques})", flush=True)
        bot = subprocess.Popen([sys.executable, str(BASE / "ypf_ruta_bot.py")], env=env, cwd=BASE)

    def detener():
        if bot and bot.poll() is None:
            bot.send_signal(signal.SIGINT)        # que cierre Chrome y termine prolijo
            try:
                bot.wait(timeout=40)
            except subprocess.TimeoutExpired:
                bot.kill(); bot.wait()

    arrancar()
    ultima_pub, ultimo_cambio_datos, firma_datos = 0, time.time(), None
    proximo_pedido = False
    motivo = "fin del turno"
    try:
        while True:
            time.sleep(15)
            ahora = time.time()
            # vigilante 1: el bot se cayó
            if bot.poll() is not None:
                print(f"[{_hora()}] El bot terminó (código {bot.returncode}); se reinicia en 30 s", flush=True)
                time.sleep(30)
                arrancar()
            # vigilante 2: el bot sigue vivo pero no produce datos
            dj = BASE / "datos.js"
            firma = dj.stat().st_mtime if dj.exists() else None
            if firma != firma_datos:
                firma_datos, ultimo_cambio_datos = firma, ahora
            elif ahora - ultimo_cambio_datos > SIN_DATOS_MAX_MIN * 60:
                print(f"[{_hora()}] {SIN_DATOS_MAX_MIN} min sin datos nuevos: se reinicia el bot", flush=True)
                detener(); arrancar(); ultimo_cambio_datos = ahora
            # publicar
            if ahora - ultima_pub >= PUBLICAR_CADA_SEG:
                ultima_pub = ahora
                try:
                    if preparar_publicacion(clave_estado, clave_web) and subir_a_github():
                        print(f"[{_hora()}] Publicado", flush=True)
                        if not proximo_pedido and pedir_proximo_turno():
                            proximo_pedido = True
                            print(f"[{_hora()}] Próximo turno pedido: queda en cola hasta que termine este", flush=True)
                except Exception as e:
                    print(f"[{_hora()}] Error al publicar: {e}", flush=True)
                if hay_codigo_nuevo():
                    motivo = "hay código nuevo en main"
                    break
            if ahora - inicio > TURNO_MIN * 60:
                break
    finally:
        print(f"[{_hora()}] Terminando el turno ({motivo})", flush=True)
        detener()
        try:
            preparar_publicacion(clave_estado, clave_web)
            subir_a_github()
            print(f"[{_hora()}] Publicación final hecha", flush=True)
        except Exception as e:
            print(f"[{_hora()}] Error en la publicación final: {e}", flush=True)


def empaquetar_inicial(carpeta_bot):
    """Genera estado_inicial.enc con el historial de la PC (se corre una sola vez)."""
    clave = requerido("CLAVE_ESTADO")
    datos = empaquetar(Path(carpeta_bot))
    (BASE / "estado_inicial.enc").write_bytes(encriptar(datos, clave))
    print(f"estado_inicial.enc listo ({len(datos) // 1024} KB comprimido)")


if __name__ == "__main__":
    if len(sys.argv) > 2 and sys.argv[1] == "--empaquetar-inicial":
        empaquetar_inicial(sys.argv[2])
    elif "--turno" in sys.argv:
        turno()
    else:
        corrida()
