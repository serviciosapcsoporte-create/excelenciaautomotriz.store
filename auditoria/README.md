# Pipeline de auditoría — excelenciaautomotriz.store

Auditoría SEO + performance reproducible con un solo comando. No publica nada,
no hace `git push`, no modifica los HTML: solo lee el repo y consulta el sitio
en producción.

## Uso

```powershell
cd "D:\APC\Clienteess APC\Excelencia Automotriz"

.\pipeline.ps1                                  # auditoría completa (repo + live + Lighthouse)
.\pipeline.ps1 -SkipLive -SkipLighthouse        # solo repo, ~3 segundos
.\pipeline.ps1 -Pages "/","/willard.html"       # mide varias páginas en Lighthouse
.\pipeline.ps1 -Presets "mobile" -Open          # solo móvil y abre el reporte
```

Si PowerShell bloquea la ejecución:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File pipeline.ps1
```

Exit code `1` cuando hay hallazgos **críticos** (sirve para encadenar un deploy
que se bloquee si se rompió algo).

## Qué produce

| Archivo | Contenido |
|---|---|
| `auditoria/reporte.html` | Reporte visual del último run (se abre en el navegador). |
| `auditoria/reporte.md` | Mismo contenido en Markdown, para pegar en WhatsApp/Notion. |
| `auditoria/resumen.json` | Score, hallazgos top y Lighthouse en JSON. |
| `auditoria/historial.csv` | Una fila por run: score por categoría y severidades. |
| `auditoria/reportes/<fecha>/` | Run completo: `findings.json`, `metrics.json`, `lighthouse.json`, reportes. |

`auditoria/reportes/` está en `.gitignore`: son artefactos regenerables.

## Fases

1. **Estática** (`audit.py --steps static`) — recorre los 56 HTML (raíz, `blog/`,
   `localidades/`) y evalúa:
   - on-page: title, description, H1/H2, canonical, robots, Open Graph;
   - schema: JSON-LD válido, LocalBusiness completo, BlogPosting, BreadcrumbList;
   - contenido: palabras por página, thin content, duplicidad entre localidades (Jaccard 5-gramas);
   - enlazado: enlaces internos rotos, huérfanas sin enlaces entrantes, `noopener`, mixed content;
   - técnico: sitemap vs disco, robots.txt, llms.txt, NAP/teléfono, página 404;
   - performance estática: CSS inline, scripts bloqueantes, peso de imágenes y video, fuentes de terceros.
2. **Live** (`--steps live`) — pide cada URL del sitemap al dominio real: HTTP 200,
   TTFB, gzip, `Cache-Control`, HSTS, TLS, soft-404 y **deriva repo-vs-producción**
   (hash del HTML local contra el servido, normalizando fin de línea).
3. **Lighthouse** (`lighthouse.ps1`) — Core Web Vitals reales en móvil y escritorio
   (LCP, CLS, TBT, INP, peso total) más oportunidades de ahorro.
4. **Reporte** (`report.py`) — fusiona todo y calcula el score.

## Score

Puntaje por categoría con los pesos de la metodología SEO usada:

| Categoría | Peso |
|---|---|
| Técnico | 22 |
| Contenido | 23 |
| On-page | 20 |
| Schema | 10 |
| Performance | 10 |
| Visibilidad IA | 10 |
| Imágenes | 5 |

Cada hallazgo penaliza según severidad (crítico 20 · alto 9 · medio 4 · bajo 1,5)
multiplicado por su cobertura (0,4 si afecta 1 página, 1,0 si afecta a todas).
El detalle del cálculo está en `audit.py → score()`.

## Configuración

Todo lo configurable vive en `auditoria/config.json`:

- `site.base_url` / `host`
- `business.phone_digits` — número canónico para validar NAP
- `thresholds` — largo de title/description, thin content, pesos máximos, TTFB, similitud
- `scan.include` — patrones de HTML a auditar
- `weights` — pesos por categoría
- `live` (concurrencia, timeout, deriva, cabeceras) y `lighthouse` (URLs y presets)

## Añadir páginas a Lighthouse

```powershell
.\pipeline.ps1 -Pages "/","/willard.html","/localidades/suba.html" -Presets "mobile","desktop"
```

Cada medición tarda ~40-90 s. Lighthouse se lanza con `npx lighthouse` y usa el
Chrome/Edge instalado (`CHROME_PATH`). Si no hay navegador, el pipeline avisa y
sigue sin CWV.

## Notas

- El sitio vive en **GitHub Pages**, que ignora `_headers`: las cachés largas que
  declara ese archivo no se aplican (los assets salen con `max-age=600`). El
  service worker `sw.js` es el que compensa. El pipeline reporta esto como hallazgo.
- Los estáticos se sirven con gzip; el HTML del home pesa ~68 KB sin comprimir.
- `audit.py` y `report.py` son Python 3.10+ sin dependencias externas (stdlib).
