/* Tablero en la nube: pide la clave del tablero, baja datos.enc y lo desencripta en el navegador.
   En la PC (abriendo el archivo directo) no hace nada y las páginas siguen leyendo datos.js. */
(function () {
  if (location.protocol !== 'https:') return;
  const CLAVE_GUARDADA = 'tablero_flota_clave';
  const b64 = s => Uint8Array.from(atob(s), c => c.charCodeAt(0));
  const guardar = (k, v) => { try { v == null ? localStorage.removeItem(k) : localStorage.setItem(k, v); } catch (e) {} };
  const leer = k => { try { return localStorage.getItem(k); } catch (e) { return null; } };
  let clave = leer(CLAVE_GUARDADA);
  let esperando = null;

  async function abrir(paquete, texto) {
    const base = await crypto.subtle.importKey('raw', new TextEncoder().encode(texto), 'PBKDF2', false, ['deriveKey']);
    const llave = await crypto.subtle.deriveKey(
      { name: 'PBKDF2', salt: b64(paquete.sal), iterations: paquete.iter || 200000, hash: 'SHA-256' },
      base, { name: 'AES-GCM', length: 256 }, false, ['decrypt']);
    const plano = await crypto.subtle.decrypt({ name: 'AES-GCM', iv: b64(paquete.iv) }, llave, b64(paquete.ct));
    return new TextDecoder().decode(plano);
  }

  function pedirClave(error) {
    if (esperando) return esperando;
    esperando = new Promise(resolve => {
      const fondo = document.createElement('div');
      fondo.style.cssText = 'position:fixed;inset:0;background:#0f2537;display:flex;align-items:center;justify-content:center;z-index:99999;font-family:system-ui,sans-serif';
      fondo.innerHTML = `<form style="background:#fff;padding:28px;border-radius:14px;width:min(340px,88vw);box-shadow:0 10px 40px #0006">
        <h2 style="margin:0 0 6px;font-size:20px;color:#0f2537">Tablero de Flota</h2>
        <p style="margin:0 0 16px;color:#555;font-size:14px">Ingresá la clave del tablero</p>
        <input type="password" autocomplete="current-password" style="width:100%;box-sizing:border-box;padding:12px;font-size:16px;border:1px solid #bbb;border-radius:8px">
        <p class="err" style="color:#b3261e;font-size:13px;min-height:18px;margin:8px 0">${error || ''}</p>
        <button style="width:100%;padding:12px;font-size:16px;border:0;border-radius:8px;background:#0b57d0;color:#fff">Entrar</button></form>`;
      document.body.appendChild(fondo);
      const input = fondo.querySelector('input');
      input.focus();
      fondo.querySelector('form').onsubmit = ev => {
        ev.preventDefault();
        if (!input.value) return;
        fondo.remove(); esperando = null; resolve(input.value);
      };
    });
    return esperando;
  }

  window.NUBE = {
    /* Igual que cargar datos.js: deja window.DATOS_YPF y llama a listo(); si falla, a fallo(). */
    async cargar(listo, fallo) {
      try {
        const r = await fetch('datos.enc?t=' + Date.now(), { cache: 'no-store' });
        if (!r.ok) throw new Error('sin datos');
        const paquete = await r.json();
        let error = '';
        for (;;) {
          if (!clave) clave = await pedirClave(error);
          try {
            const texto = await abrir(paquete, clave);
            window.DATOS_YPF = JSON.parse(texto.replace(/^\s*window\.DATOS_YPF\s*=\s*/, '').replace(/;\s*$/, ''));
            guardar(CLAVE_GUARDADA, clave);
            break;
          } catch (e) {
            clave = null; guardar(CLAVE_GUARDADA, null);
            error = 'Clave incorrecta';
          }
        }
        listo();
      } catch (e) {
        fallo && fallo(e);
      }
    },
    salir() { guardar(CLAVE_GUARDADA, null); location.reload(); }
  };
})();
