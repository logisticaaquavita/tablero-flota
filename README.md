# Tablero de Flota (Aqua Vita · Logística)

Bot que lee YPF Ruta (Centro de Monitoreo y YPF en Ruta) y la Planilla de Salidas Diarias,
y publica el tablero de gestión de flota.

## Cómo funciona en la nube
- GitHub Actions corre `nube.py` **cada 10 minutos** (y cada vez que se publica un cambio).
- El tablero se publica en GitHub Pages (rama `gh-pages`).
- **Todo dato de la flota se publica encriptado** (`datos.enc`, `estado.enc`): sin la clave del
  tablero no se puede ver nada. Las claves de YPF están solo en los secretos de GitHub.

## Secretos (Settings → Secrets and variables → Actions)
| Nombre | Qué es |
|---|---|
| `CONFIG_ENV` | Usuario y clave de YPF (`YPF_USUARIO=...`, `YPF_CLAVE=...`). Si no trae `URLS_DATOS`, se usan Centro de Monitoreo + Suministro + Tarjeta. |
| `WEB_CLAVE` | Clave para abrir el tablero (mínimo 10 caracteres). |
| `CLAVE_ESTADO` | Clave interna para guardar el historial encriptado. No cambiarla: se pierde el historial. |

## Hacer un cambio
1. Editar los archivos en esta carpeta.
2. En GitHub Desktop: escribir un resumen → **Commit to main** → **Push origin**.
3. En 2–3 minutos el tablero en la nube tiene el cambio.

## Nunca subir
`config.env`, `captura/`, `historial/`, `datos.js`, `perfil_chrome/` (ya están en `.gitignore`).
