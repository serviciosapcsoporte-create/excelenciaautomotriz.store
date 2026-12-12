#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
Genera el reporte legible (HTML + Markdown + resumen JSON) a partir de
findings.json / metrics.json / lighthouse.json de un run del pipeline.

Uso:
    python auditoria/report.py --run auditoria/reportes/2026-12-10_0600

Salidas dentro del run:  reporte.html, reporte.md, resumen.json
Ademas actualiza:        auditoria/historial.csv
"""

import argparse
import csv
import html
import json
import os
import re
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
AUD = Path(__file__).resolve().parent

SEV_LABEL = {"critical": "Crítico", "high": "Alto", "medium": "Medio", "low": "Bajo", "info": "Info"}
SEV_COLOR = {"critical": "#ef4444", "high": "#f97316", "medium": "#eab308", "low": "#38bdf8", "info": "#94a3b8"}
CAT_LABEL = {
    "technical": "Técnico", "content": "Contenido", "onpage": "On-page", "schema": "Schema",
    "performance": "Performance", "ai": "Visibilidad IA", "images": "Imágenes",
}


def load(run, name):
    p = run / name
    if not p.is_file():
        return None
    with open(p, encoding="utf-8-sig") as fh:
        return json.load(fh)


def fmt_kb(v):
    return ("%s KB" % v) if v is not None else "—"


def score_color(v):
    if v >= 90:
        return "#22c55e"
    if v >= 75:
        return "#84cc16"
    if v >= 50:
        return "#eab308"
    if v >= 30:
        return "#f97316"
    return "#ef4444"


def build_summary(data, metrics, lh):
    findings = data["findings"]
    s = data["summary"]
    top = [f for f in findings if f["severity"] in ("critical", "high")][:10]
    return {
        "generated_at": metrics.get("generated_at"),
        "site": data["site"]["base_url"],
        "score": s["score"],
        "categories": s["categories"],
        "by_severity": s["by_severity"],
        "total_findings": s["total_findings"],
        "pages": metrics.get("pages_total"),
        "lighthouse": lh,
        "top_findings": [
            {"check": f["check"], "severity": f["severity"], "title": f["title"],
             "pages_affected": f["count"], "fix": f["fix"]} for f in top
        ],
        "assets_heaviest": (metrics.get("assets") or [])[:6],
        "live_urls": len(metrics.get("live") or {}),
    }


def md_report(data, metrics, lh):
    s = data["summary"]
    findings = data["findings"]
    base = data["site"]["base_url"]
    out = []
    out.append("# Auditoría SEO + performance — Excelencia Automotriz\n")
    out.append("**Sitio:** %s  " % base)
    out.append("**Fecha:** %s  " % metrics.get("generated_at"))
    out.append("**Páginas analizadas:** %s  " % metrics.get("pages_total"))
    out.append("**Score global:** **%s / 100**\n" % s["score"])

    out.append("## Puntaje por categoría\n")
    out.append("| Categoría | Puntaje |")
    out.append("|---|---|")
    for c, v in sorted(s["categories"].items(), key=lambda kv: kv[1]):
        out.append("| %s | %s |" % (CAT_LABEL.get(c, c), v))
    out.append("")

    if lh:
        out.append("## Core Web Vitals (Lighthouse)\n")
        out.append("| URL | Dispositivo | Perf | SEO | A11y | LCP | CLS | TBT | Peso |")
        out.append("|---|---|---|---|---|---|---|---|---|")
        for m in lh:
            mt = m.get("metrics", {})
            sc = m.get("scores", {})
            out.append("| %s | %s | %s | %s | %s | %s ms | %s | %s ms | %s KB |" % (
                m["url"].replace(base, "").lstrip("/") or "/", m["preset"], sc.get("performance"),
                sc.get("seo"), sc.get("accessibility"), mt.get("LCP_ms"), mt.get("CLS"),
                mt.get("TBT_ms"), m.get("weight_kb")))
        out.append("")

    bs = s["by_severity"]
    out.append("## Hallazgos (%d)\n" % s["total_findings"])
    out.append("Críticos: %s · Altos: %s · Medios: %s · Bajos: %s · Info: %s\n" % (
        bs.get("critical", 0), bs.get("high", 0), bs.get("medium", 0), bs.get("low", 0), bs.get("info", 0)))

    for sev in ("critical", "high", "medium", "low", "info"):
        group = [f for f in findings if f["severity"] == sev]
        if not group:
            continue
        out.append("### %s (%d)\n" % (SEV_LABEL[sev], len(group)))
        for f in group:
            pages = f["pages"]
            where = "todas las páginas" if pages == ["*"] else (
                pages[0] if len(pages) == 1 else "%d páginas (ej. %s)" % (len(pages), ", ".join(pages[:3])))
            out.append("- **%s** — %s" % (f["title"], where))
            if f["details"]:
                out.append("  - Evidencia: %s" % "; ".join(f["details"][:3]))
            out.append("  - Cómo se arregla: %s" % f["fix"])
        out.append("")

    if metrics.get("duplicate_pairs"):
        out.append("## Pares de páginas más parecidas\n")
        out.append("| Página A | Página B | Similitud |")
        out.append("|---|---|---|")
        for p in metrics["duplicate_pairs"][:12]:
            out.append("| %s | %s | %d%% |" % (p["a"], p["b"], round(p["similarity"] * 100)))
        out.append("")

    assets = metrics.get("assets") or []
    if assets:
        out.append("## Assets más pesados\n")
        out.append("| Archivo | Tamaño |")
        out.append("|---|---|")
        for a in assets[:10]:
            out.append("| %s | %s KB |" % (a["path"], a["kb"]))
        out.append("")

    out.append("---\n")
    out.append("Generado por `auditoria/` — pipeline local (`pipeline.ps1`).")
    return "\n".join(out)


def fill(tpl, vals):
    """Sustituye %(clave)s sin usar el operador %, para no pelear con los % del CSS."""
    def rep(m):
        v = vals.get(m.group(1), "")
        return "" if v is None else str(v)
    out = re.sub(r"%\((\w+)\)s", rep, tpl)
    return out.replace("%%", "%")


def html_report(data, metrics, lh, summary):
    s = data["summary"]
    findings = data["findings"]
    docs = metrics.get("docs") or {}
    e = html.escape

    def sev_badge(sev):
        return '<span class="badge" style="background:%s">%s</span>' % (
            SEV_COLOR.get(sev, "#64748b"), SEV_LABEL.get(sev, sev))

    cards = []
    for cat, val in sorted(s["categories"].items(), key=lambda kv: kv[1]):
        cards.append("""
        <div class="card cat">
          <div class="cat-name">%s</div>
          <div class="cat-val" style="color:%s">%s</div>
          <div class="bar"><i style="width:%s%%;background:%s"></i></div>
        </div>""" % (e(CAT_LABEL.get(cat, cat)), score_color(val), val, val, score_color(val)))

    lh_html = ""
    if lh:
        rows = []
        for m in lh:
            mt, sc = m.get("metrics", {}), m.get("scores", {})
            cls = "ok" if (mt.get("CLS") or 0) <= 0.1 else "bad"
            lcp = mt.get("LCP_ms") or 0
            lcp_cls = "ok" if lcp <= 2500 else ("mid" if lcp <= 4000 else "bad")
            tbt = mt.get("TBT_ms") or 0
            tbt_cls = "ok" if tbt <= 200 else ("mid" if tbt <= 600 else "bad")
            rows.append("""
            <tr>
              <td>%s</td><td>%s</td>
              <td><b style="color:%s">%s</b></td>
              <td>%s</td><td>%s</td>
              <td class="%s">%s ms</td><td class="%s">%s</td><td class="%s">%s ms</td>
              <td>%s KB</td>
            </tr>""" % (
                e(m["url"].replace(data["site"]["base_url"], "") or "/"), e(m["preset"]),
                score_color(sc.get("performance", 0)), sc.get("performance"),
                sc.get("seo"), sc.get("accessibility"),
                lcp_cls, lcp, cls, mt.get("CLS"), tbt_cls, tbt, m.get("weight_kb")))
        opps = []
        for m in lh:
            for o in (m.get("opportunities") or [])[:6]:
                opps.append("<li><b>%s</b> (%s) — ahorro potencial %s ms</li>" % (
                    e(str(o.get("title"))), e(m["preset"]), o.get("savings_ms")))
        lh_html = """
        <section>
          <h2>Core Web Vitals <small>Lighthouse, producción</small></h2>
          <table class="grid">
            <thead><tr><th>URL</th><th>Device</th><th>Perf</th><th>SEO</th><th>A11y</th>
            <th>LCP</th><th>CLS</th><th>TBT</th><th>Peso</th></tr></thead>
            <tbody>%s</tbody>
          </table>
          %s
        </section>""" % ("".join(rows), ("<ul class=\"opps\">%s</ul>" % "".join(opps)) if opps else "")

    blocks = []
    for sev in ("critical", "high", "medium", "low", "info"):
        group = [f for f in findings if f["severity"] == sev]
        if not group:
            continue
        items = []
        for f in group:
            pages = f["pages"]
            where = "todas las páginas" if pages == ["*"] else (
                e(pages[0]) if len(pages) == 1 else "%d páginas · %s" % (len(pages), e(", ".join(pages[:4]))))
            evid = ("<div class='evid'>%s</div>" % e("; ".join(f["details"][:3]))) if f["details"] else ""
            items.append("""
            <details class="finding" %s>
              <summary>%s <b>%s</b> <span class="where">%s</span></summary>
              %s
              <div class="fix"><span>Cómo se arregla</span>%s</div>
              <div class="chk">check: <code>%s</code> · categoría: %s</div>
            </details>""" % ("open" if sev in ("critical", "high") else "", sev_badge(sev),
                             e(f["title"]), where, evid, e(f["fix"]), e(f["check"]),
                             e(CAT_LABEL.get(f["category"], f["category"]))))
        blocks.append("<h3>%s <span class='count'>%d</span></h3>%s" % (
            SEV_LABEL[sev], len(group), "".join(items)))

    rows = []
    for rel, d in sorted(docs.items(), key=lambda kv: -(kv[1].get("words") or 0)):
        iss = d.get("issues") or {}
        total_iss = sum(iss.values())
        rows.append("""
        <tr>
          <td class="path">%s</td>
          <td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td>
          <td class="%s">%s</td>
        </tr>""" % (e(rel), d.get("title_len"), d.get("desc_len"), d.get("words"),
                     d.get("h2"), d.get("images"), d.get("kb"),
                     "warn" if total_iss > 3 else "", total_iss))

    dup = ""
    if metrics.get("duplicate_pairs"):
        dr = "".join("<tr><td class='path'>%s</td><td class='path'>%s</td><td>%d%%</td></tr>" % (
            e(p["a"]), e(p["b"]), round(p["similarity"] * 100)) for p in metrics["duplicate_pairs"][:15])
        dup = """<section><h2>Páginas más parecidas entre sí</h2>
        <table class="grid"><thead><tr><th>Página A</th><th>Página B</th><th>Similitud</th></tr></thead>
        <tbody>%s</tbody></table></section>""" % dr

    assets = "".join("<tr><td class='path'>%s</td><td>%s KB</td></tr>" % (e(a["path"]), a["kb"])
                     for a in (metrics.get("assets") or [])[:10])

    bs = s["by_severity"]
    return fill("""<!DOCTYPE html>
<html lang="es">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Auditoría SEO · Excelencia Automotriz · %(score)s/100</title>
<style>
:root{--bg:#0b0e17;--panel:#121826;--line:#1e293b;--txt:#e2e8f0;--dim:#94a3b8;--accent:#38bdf8}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--txt);font:15px/1.6 "Segoe UI",system-ui,sans-serif}
.wrap{max-width:1180px;margin:0 auto;padding:28px 20px 80px}
header.top{display:flex;flex-wrap:wrap;gap:24px;align-items:center;justify-content:space-between;
  border-bottom:1px solid var(--line);padding-bottom:22px;margin-bottom:26px}
h1{font-size:24px;margin:0 0 6px}
.sub{color:var(--dim);font-size:13px}
.gauge{width:140px;height:140px;border-radius:50%;display:grid;place-items:center;
  background:conic-gradient(%(gcolor)s %(score)s%%, #1e293b 0);position:relative;flex:0 0 auto}
.gauge::after{content:"";position:absolute;inset:12px;background:var(--panel);border-radius:50%;z-index:1}
.gauge span{position:relative;z-index:2;font-size:34px;font-weight:700}
.gauge small{position:relative;z-index:2;display:block;font-size:11px;color:var(--dim);text-align:center}
h2{font-size:18px;margin:34px 0 12px;border-left:3px solid var(--accent);padding-left:10px}
h2 small{color:var(--dim);font-weight:400;font-size:12px}
h3{font-size:15px;margin:22px 0 10px;text-transform:uppercase;letter-spacing:.06em;color:var(--dim)}
h3 .count{background:#1e293b;border-radius:10px;padding:1px 8px;font-size:12px;margin-left:6px}
.cats{display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:12px}
.card{background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:14px}
.cat-name{font-size:12px;color:var(--dim);text-transform:uppercase;letter-spacing:.05em}
.cat-val{font-size:26px;font-weight:700;margin:4px 0 8px}
.bar{height:6px;background:#1e293b;border-radius:6px;overflow:hidden}
.bar i{display:block;height:100%%}
.sev{display:flex;gap:10px;flex-wrap:wrap;margin:18px 0 4px}
.sev div{background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:8px 14px;font-size:13px}
.sev b{font-size:18px;display:block}
.badge{display:inline-block;color:#0b0e17;font-size:10px;font-weight:700;text-transform:uppercase;
  padding:2px 7px;border-radius:20px;letter-spacing:.05em}
.finding{background:var(--panel);border:1px solid var(--line);border-left:3px solid #334155;
  border-radius:8px;padding:10px 14px;margin:8px 0}
.finding[open]{border-left-color:var(--accent)}
.finding summary{cursor:pointer;display:flex;gap:10px;align-items:center;flex-wrap:wrap;list-style:none}
.finding summary::-webkit-details-marker{display:none}
.finding .where{color:var(--dim);font-size:12px;margin-left:auto}
.evid{color:var(--dim);font-size:13px;margin-top:8px;font-family:Consolas,monospace;word-break:break-word}
.fix{margin-top:8px;font-size:14px}
.fix span{display:block;font-size:11px;text-transform:uppercase;letter-spacing:.05em;color:var(--accent)}
.chk{font-size:11px;color:#64748b;margin-top:6px}
table{width:100%%;border-collapse:collapse;background:var(--panel);border:1px solid var(--line);
  border-radius:10px;overflow:hidden;font-size:13px}
th{background:#0f1522;text-align:left;padding:9px 10px;font-size:11px;text-transform:uppercase;
  letter-spacing:.05em;color:var(--dim);border-bottom:1px solid var(--line)}
td{padding:8px 10px;border-bottom:1px solid #16202f}
tr:last-child td{border-bottom:0}
.path{font-family:Consolas,monospace;font-size:12px;color:#cbd5e1}
.ok{color:#22c55e}.mid{color:#eab308}.bad{color:#ef4444}.warn{color:#f97316;font-weight:700}
.opps{margin:12px 0 0;padding-left:18px;color:var(--dim);font-size:13px}
footer{margin-top:50px;border-top:1px solid var(--line);padding-top:16px;color:#64748b;font-size:12px}
</style>
</head>
<body>
<div class="wrap">
  <header class="top">
    <div>
      <h1>Auditoría SEO + performance</h1>
      <div class="sub">%(site)s · %(date)s · %(pages)s páginas · %(findings)s hallazgos</div>
    </div>
    <div class="gauge"><span>%(score)s<small>/ 100</small></span></div>
  </header>

  <section class="cats">%(cats)s</section>

  <div class="sev">
    <div><b style="color:#ef4444">%(crit)s</b>Críticos</div>
    <div><b style="color:#f97316">%(high)s</b>Altos</div>
    <div><b style="color:#eab308">%(med)s</b>Medios</div>
    <div><b style="color:#38bdf8">%(low)s</b>Bajos</div>
    <div><b style="color:#94a3b8">%(info)s</b>Info</div>
  </div>

  %(lh)s

  <section>
    <h2>Hallazgos</h2>
    %(blocks)s
  </section>

  %(dup)s

  <section>
    <h2>Páginas <small>title / description / palabras / H2 / imágenes / peso / hallazgos</small></h2>
    <table class="grid">
      <thead><tr><th>Página</th><th>Title</th><th>Desc</th><th>Palabras</th><th>H2</th>
      <th>Imgs</th><th>KB</th><th>Issues</th></tr></thead>
      <tbody>%(rows)s</tbody>
    </table>
  </section>

  <section>
    <h2>Assets más pesados</h2>
    <table class="grid"><thead><tr><th>Archivo</th><th>Tamaño</th></tr></thead>
    <tbody>%(assets)s</tbody></table>
  </section>

  <footer>Generado por <code>pipeline.ps1</code> · run %(run)s · datos en findings.json / metrics.json</footer>
</div>
</body>
</html>""", {
        "score": s["score"], "gcolor": score_color(s["score"]),
        "site": e(data["site"]["base_url"]), "date": e(str(metrics.get("generated_at"))),
        "pages": metrics.get("pages_total"), "findings": s["total_findings"],
        "cats": "".join(cards), "lh": lh_html, "blocks": "".join(blocks), "dup": dup,
        "rows": "".join(rows), "assets": assets,
        "crit": bs.get("critical", 0), "high": bs.get("high", 0), "med": bs.get("medium", 0),
        "low": bs.get("low", 0), "info": bs.get("info", 0),
        "run": e(str(Path(metrics.get("run_dir", "")).name if metrics.get("run_dir") else "")),
    })


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--run", required=True, help="carpeta del run")
    args = ap.parse_args()
    run = Path(args.run).resolve()

    data = load(run, "findings.json")
    metrics = load(run, "metrics.json")
    lh = load(run, "lighthouse.json")
    if not data or not metrics:
        raise SystemExit("Faltan findings.json / metrics.json en %s" % run)

    metrics["run_dir"] = str(run)
    summary = build_summary(data, metrics, lh)

    with open(run / "reporte.md", "w", encoding="utf-8") as fh:
        fh.write(md_report(data, metrics, lh))
    with open(run / "reporte.html", "w", encoding="utf-8") as fh:
        fh.write(html_report(data, metrics, lh, summary))
    with open(run / "resumen.json", "w", encoding="utf-8") as fh:
        json.dump(summary, fh, ensure_ascii=False, indent=2)

    # copia "lo ultimo" para abrir rapido y alimenta el historial
    for name in ("reporte.html", "reporte.md", "resumen.json"):
        (AUD / name).write_bytes((run / name).read_bytes())

    hist = AUD / "historial.csv"
    new = not hist.exists()
    with open(hist, "a", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        if new:
            w.writerow(["fecha", "score"] + sorted(summary["categories"]) +
                       ["critical", "high", "medium", "low", "lighthouse_perf", "run"])
        bs = summary["by_severity"]
        perf = ""
        if lh:
            perf = lh[0]["scores"]["performance"]
        w.writerow([summary["generated_at"], summary["score"]] +
                   [summary["categories"][c] for c in sorted(summary["categories"])] +
                   [bs.get("critical", 0), bs.get("high", 0), bs.get("medium", 0), bs.get("low", 0),
                    perf, str(run)])

    print("Reporte: %s" % (run / "reporte.html"))
    print("Score global: %s/100 · %s hallazgos" % (summary["score"], summary["total_findings"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
