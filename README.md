# Tablero de Flota (Aqua Vita · Logística)

Bot que lee YPF Ruta (Centro de Monitoreo y YPF en Ruta) y la Planilla de Salidas Diarias,
y publica el tablero de gestión de flota.

## Cómo funciona en la nube
- GitHub Actions corre `nube.py` **cada 5 minutos** (y cada vez que se publica un cambio).
- El tablero se publica en GitHub Pages (rama `gh-pages`).
- **Todo dato de la flota se publica encriptado** (`datos.enc`, `estado.enc`): sin la clave del
  tablero no se puede ver nada. Las claves de YPF están solo en los secretos de GitHub.

## Cargas de combustible
- Salen de `nuevo.monitoreoruta.com` → Analítica → Proyección Consumo Combustible, con el mismo usuario
  del Centro de Monitoreo. Se leen cada 30 minutos (`leer_cargas_monitoreo`).
- Esa pantalla solo trae los vehículos con GPS, desde que lo tienen. Las cargas viejas de Suministro (YPF en Ruta)
  se conservan y se juntan sin duplicar (`unir_cargas`). Suministro y Tarjetas ya no se consultan.

## Secretos (Settings → Secrets and variables → Actions)
| Nombre | Qué es |
|---|---|
| `CONFIG_ENV` | Usuario y clave de YPF (`YPF_USUARIO=...`, `YPF_CLAVE=...`). Si no trae `URLS_DATOS`, se usa el Centro de Monitoreo. |
| `WEB_CLAVE` | Clave para abrir el tablero (mínimo 10 caracteres). |
| `CLAVE_ESTADO` | Clave interna para guardar el historial encriptado. No cambiarla: se pierde el historial. |

## App de indicadores (`indicadores.html`)
- Página aparte que se instala en el celular y abre sin internet con la última copia guardada.
- `indicadores.enc` llega ya encriptado desde Drive (`INDICADORES_ID` en `nube.py`); el bot solo lo copia y no tiene la clave.
- `indicadores-panel.enc` es la pantalla, también encriptada: no se edita a mano.

## Hacer un cambio
1. Editar los archivos en esta carpeta.
2. En GitHub Desktop: escribir un resumen → **Commit to main** → **Push origin**.
3. En 2–3 minutos el tablero en la nube tiene el cambio.

## Nunca subir
`config.env`, `captura/`, `historial/`, `datos.js`, `perfil_chrome/` (ya están en `.gitignore`).
