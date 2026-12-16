# SEO Pipeline — excelenciaautomotriz.store

Pipeline operativo para **proteger y hacer crecer** las keywords donde el sitio ya posiciona. Todo vive en esta carpeta.

## 1) Ejecución rápida (auditoría)

```powershell
# Auditoría completa (repo + live + Lighthouse móvil/desktop)
.\pipeline.ps1 -Open

# Solo repo (rápido, sin red)
.\pipeline.ps1 -SkipLive -SkipLighthouse

# Medir páginas clave
.\pipeline.ps1 -Pages "/","/willard.html","/baterias-a-domicilio.html","/puente-aranda.html" -Open
```

- Salida: `auditoria\reportes\<timestamp>\reporte.html` + `reporte.md` + `resumen.json` + `historial.csv`.
- Exit code `1` si hay críticos (útil para encadenar antes de publicar).
- Config editable: `auditoria\config.json` (umbrales, páginas, pesos, `expect_noindex`).

## 2) Keywords objetivo (proteger) — mapa intención → URL

| Intención / keyword | URL canónica | Nota |
|---|---|---|
| batería Willard a domicilio Bogotá + desde $230.000 + 30 min | `/index.html` | Head term transaccional (marca+oferta) |
| precio/cotizar batería Willard a domicilio Bogotá | `/willard.html` | Intención precio/referencia |
| batería a domicilio en Bogotá (mismo día, 8 am–5 pm) / desvare | `/baterias-a-domicilio.html` | Urgencia/servicio (NO prometer 24/7) |
| batería a domicilio Puente Aranda | `/puente-aranda.html` | Sede/local |
| batería a domicilio {localidad} Bogotá | `/localidades/<localidad>.html` (19 indexadas) | Una URL por localidad |
| batería para tu carro (Hilux/Tucson/Sportage) | `/marcas-vehiculos.html` | Por modelo |
| comparativa/confianza Willard | `/comparativas.html` | Consideración |
| Long-tail (precio 36/750, 31H/1250, taxi, cómo saber si falla, etc.) | `/blog/*.html` (18) | Soporte → enlaza a money page |

**Regla:** 1 intención primaria = 1 URL primaria. Los blogs enlazan a la money page que corresponde (precio→`/willard.html`, urgencia→`/baterias-a-domicilio.html`, localidad→su local, modelo→`/marcas-vehiculos.html`).

## 3) Reglas de negocio (NO romper)

- **Horario real:** lunes a sábado, **8:00 am – 5:00 pm**. **NO** ofrecer/decir 24/7 ni “24 horas”. (Corregido en sitio + schema `openingHoursSpecification`).
- **Cobertura:** solo **Bogotá (19 localidades)** con llegada ~30 min desde Puente Aranda. **Cundinamarca** (12 municipios) = servicio **programado 24–48 h con recargo**, páginas en `noindex,follow` (no prometer 30 min). Lista en `auditoria/config.json` → `expect_noindex`.
- **Datos reales únicamente:** no inventar testimonios, precios distintos a los publicados ni tiempos fuera de los definidos.
- **NAP consistente:** Cra. 56 #14-56, Puente Aranda, Bogotá. WhatsApp 3204420417.

## 4) Rutina de mantenimiento

**Cada cambio de contenido:**
1. Editar HTML (respetar reglas de §3). Mantener title/H1/meta/canonical/JSON-LD coherentes.
2. Actualizar `sitemap.xml` (`lastmod`) solo para URLs indexadas que cambiaron.
3. Si cambias assets compartidos, subir versión de cache en `sw.js`.
4. `.\pipeline.ps1 -SkipLighthouse` (rápido) → confirmar 0 críticos.
5. `.\pipeline.ps1 -Open` (completo) antes de cerrar un lote.
6. Commit + push a `master` (GitHub Pages despliega desde la raíz).

**Mensual:**
- Revisar GSC (consultas/páginas/CTR/canibalización) y GA4 por ciudad (Bogotá vs fuera). *Hoy bloqueado: ver §5.*
- Re-correr auditoría completa y comparar con `auditoria/reportes/*/resumen.json`.
- Revisar GBP: área de servicio Bogotá, horario 8am-5pm lun-sáb, fotos reales, reseñas.

## 5) Desbloquear medición (acción del propietario)

Para pasar de “señales on-page” a datos reales:
1. En GCP proyecto `160252449744` habilitar `analyticsadmin.googleapis.com` y `analyticsdata.googleapis.com`.
2. Dar rol **Viewer** a `analista-apc@servicios-apc-pyton.iam.gserviceaccount.com` sobre la propiedad GA4 del sitio.
3. Poner `ga4_property_id` en `C:\Users\pc\.config\claude-seo\google-api.json`.
4. Luego: extraer GSC (clics/impresiones/CTR/posición por query+URL) y GA4 por ciudad para confirmar tráfico Bogotá y detectar canibalización.

## 6) Backlog priorizado (siguiente)

- [P0] Verificar en GSC canibalización index vs `baterias-a-domicilio.html` vs `willard.html` y ajustar según datos.
- [P0] Reforzar enlaces internos desde cada blog a la money page de su intención.
- [P1] Añadir bloque “proceso real” (placa→referencia→instalación→prueba→garantía) con fotos propias cuando existan.
- [P1] Reducir TBT móvil (JS/CSS crítico) sin subir CLS.
- [P2] Contenido nuevo solo si refuerza clusters existentes (sin nuevas páginas localidad plantilla).
- [Plataforma] Headers/cache/HSTS no se pueden fijar en GitHub Pages (limitación aceptada).
