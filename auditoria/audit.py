#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
Auditoria SEO + performance de excelenciaautomotriz.store.

Fase 1 (estatica):  recorre los HTML del repo y evalua on-page, schema,
                    contenido, enlazado interno, sitemap, robots y peso de assets.
Fase 2 (live):      pide cada URL del sitemap al dominio real y compara cabeceras,
                    tiempos, certificado TLS y deriva repo-vs-produccion.

Uso:
    python auditoria/audit.py --out auditoria/reportes/2026-12-10_0600
    python auditoria/audit.py --steps static            # sin red
    python auditoria/audit.py --steps live --no-drift

Salida: findings.json + metrics.json en la carpeta de salida.
El reporte legible lo genera auditoria/report.py a partir de esos dos archivos.
"""

import argparse
import gzip
import hashlib
import http.client
import json
import os
import posixpath
import re
import socket
import ssl
import sys
import time
import unicodedata
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urljoin, urlparse

ROOT = Path(__file__).resolve().parent.parent
CFG_PATH = Path(__file__).resolve().parent / "config.json"

# ----------------------------------------------------------------------------
# utilidades
# ----------------------------------------------------------------------------

def strip_accents(s):
    return "".join(c for c in unicodedata.normalize("NFD", s) if unicodedata.category(c) != "Mn")


def norm(text):
    return re.sub(r"\s+", " ", (text or "")).strip()


def kb(nbytes):
    return round(nbytes / 1024.0, 1)


def words(text):
    return len(re.findall(r"[0-9A-Za-zÁÉÍÓÚÜÑáéíóúüñ]+", text or ""))


def load_config():
    with open(CFG_PATH, encoding="utf-8") as fh:
        return json.load(fh)


SEV_W = {"critical": 20.0, "high": 9.0, "medium": 4.0, "low": 1.5, "info": 0.0}
SEV_ORDER = {"critical": 0, "high": 1, "medium": 2, "low": 3, "info": 4}

# ----------------------------------------------------------------------------
# parser HTML sin dependencias externas
# ----------------------------------------------------------------------------

VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link",
        "meta", "param", "source", "track", "wbr"}
NO_TEXT = {"script", "style", "noscript", "template", "svg", "head"}
AUX = {"nav", "footer", "header", "aside"}


class Scan(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.lang = None
        self.metas = []          # (name-or-property, content)
        self.meta_names = {}
        self.links = []          # dicts rel/href/as/type/hreflang/media
        self.scripts = []        # dicts src/defer/async/type/inline_len
        self.inline_js_bytes = 0
        self.style_blocks = []   # css strings
        self.imgs = []
        self.anchors = []        # dicts href/rel/target/text
        self.videos = []
        self.sources = []
        self.iframes = []
        self.headings = []       # (level, text)
        self.jsonld_raw = []
        self.title = None
        self.text_main = []
        self.text_aux = []
        self._capture = None
        self._buf = []
        self._skip = 0
        self._opaque = []        # noscript / template / svg: no se registran tags ni texto
        self._aux_depth = 0
        self._script = None
        self._style = None
        self._a = None

    # -- helpers
    def _flush(self):
        txt = norm("".join(self._buf))
        self._buf = []
        return txt

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        t = tag.lower()
        if self._opaque:
            if t in ("noscript", "template", "svg"):
                self._opaque.append(t)
            return
        if t in ("noscript", "template", "svg"):
            self._opaque.append(t)
            self._skip += 1
            return
        if t == "html" and a.get("lang"):
            self.lang = a["lang"]
        elif t == "meta":
            name = (a.get("name") or a.get("property") or a.get("http-equiv") or "").lower()
            content = a.get("content")
            if name:
                self.meta_names.setdefault(name, content)
                self.metas.append((name, content))
        elif t == "link":
            self.links.append({"rel": (a.get("rel") or "").lower(), "href": a.get("href") or "",
                               "as": a.get("as"), "type": a.get("type"),
                               "hreflang": a.get("hreflang"), "media": a.get("media") or "",
                               "raw": self.get_starttag_text() or ""})
        elif t == "script":
            self._script = {"src": a.get("src"), "defer": "defer" in a, "async": "async" in a,
                            "type": (a.get("type") or "").lower(), "buf": []}
            self.scripts.append(self._script)
            self._skip += 1
        elif t == "style":
            self._style = []
            self._skip += 1
        elif t == "img":
            self.imgs.append({"src": a.get("src") or "", "alt": a.get("alt"),
                              "width": a.get("width"), "height": a.get("height"),
                              "loading": (a.get("loading") or "").lower(),
                              "srcset": a.get("srcset"), "raw": self.get_starttag_text() or ""})
        elif t == "a":
            self._a = {"href": a.get("href"), "rel": (a.get("rel") or "").lower(),
                       "target": a.get("target"), "buf": []}
            self.anchors.append(self._a)
        elif t == "video":
            self.videos.append({"poster": a.get("poster"), "preload": (a.get("preload") or "").lower(),
                                "autoplay": "autoplay" in a, "muted": "muted" in a,
                                "loop": "loop" in a, "src": a.get("src"),
                                "raw": self.get_starttag_text() or ""})
        elif t == "source":
            self.sources.append({"src": a.get("src"), "type": a.get("type"), "parent": None})
        elif t == "iframe":
            self.iframes.append({"src": a.get("src"), "loading": (a.get("loading") or "").lower()})
        elif t in ("h1", "h2", "h3", "h4", "h5", "h6"):
            self._capture = (t, [])
        elif t == "title":
            self._capture = ("title", [])
        if t in AUX and tag.lower() != "head":
            self._aux_depth += 1

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag.lower() in ("script", "style"):
            self.handle_endtag(tag)

    def handle_data(self, data):
        if self._opaque:
            return
        if self._style is not None:
            self._style.append(data)
            return
        if self._script is not None:
            self._script["buf"].append(data)
            return
        if self._capture:
            self._capture[1].append(data)
            return
        if self._a is not None:
            self._a["buf"].append(data)
        if self._skip:
            return
        (self.text_aux if self._aux_depth else self.text_main).append(data)

    def handle_endtag(self, tag):
        t = tag.lower()
        if self._opaque:
            if t == self._opaque[-1]:
                self._opaque.pop()
                self._skip = max(0, self._skip - 1)
            return
        if t == "script" and self._script is not None:
            s = self._script
            body = "".join(s.pop("buf", []))
            if "ld+json" in (s["type"] or ""):
                self.jsonld_raw.append(body)
            elif not s.get("src"):
                self.inline_js_bytes += len(body.encode("utf-8"))
            self._script = None
            self._skip = max(0, self._skip - 1)
        elif t == "style" and self._style is not None:
            self.style_blocks.append("".join(self._style))
            self._style = None
            self._skip = max(0, self._skip - 1)
        elif t == "a" and self._a is not None:
            self._a["text"] = norm("".join(self._a.pop("buf", [])))[:80]
            self._a = None
        elif self._capture and t == self._capture[0]:
            txt = norm("".join(self._capture[1]))
            if t == "title":
                self.title = txt
            else:
                self.headings.append((int(t[1]), txt))
            self._capture = None
        if t in AUX and t != "head":
            self._aux_depth = max(0, self._aux_depth - 1)


# ----------------------------------------------------------------------------
# recolector de hallazgos
# ----------------------------------------------------------------------------

class Collector:
    def __init__(self):
        self.raw = []

    def add(self, check, category, severity, title, page="*", detail="", fix="", evidence=""):
        self.raw.append({"check": check, "category": category, "severity": severity,
                         "title": title, "page": page or "*", "detail": detail,
                         "fix": fix, "evidence": evidence})

    def findings(self):
        """Agrupa por check: un hallazgo con la lista de paginas afectadas."""
        groups = {}
        for r in self.raw:
            g = groups.setdefault(r["check"], {
                "check": r["check"], "category": r["category"], "severity": r["severity"],
                "title": r["title"], "fix": r["fix"], "pages": [], "details": [],
                "evidence": r["evidence"]})
            if r["page"] not in g["pages"]:
                g["pages"].append(r["page"])
            if r["detail"] and r["detail"] not in g["details"]:
                g["details"].append(r["detail"])
        out = []
        for g in groups.values():
            g["pages"].sort()
            g["count"] = len(g["pages"]) if g["pages"] != ["*"] else -1
            out.append(g)
        out.sort(key=lambda f: (SEV_ORDER.get(f["severity"], 9), -abs(f["count"]), f["check"]))
        return out


# ----------------------------------------------------------------------------
# fase 1: auditoria estatica
# ----------------------------------------------------------------------------

def discover(cfg):
    include = cfg["scan"]["include"]
    files = []
    for pattern in include:
        files.extend(sorted(ROOT.glob(pattern)))
    skip = set(cfg["scan"].get("skip_urls", []))
    pages = []
    for f in files:
        rel = f.relative_to(ROOT).as_posix()
        if rel in skip or rel.startswith("auditoria/") or rel.startswith("node_modules/"):
            continue
        pages.append(f)
    return pages


def expected_url(base, rel):
    if rel == "index.html":
        return base + "/"
    return base + "/" + rel


def local_target_exists(rel_page, href):
    if not href or href.startswith(("#", "mailto:", "tel:", "javascript:", "data:")):
        return None
    p = urlparse(href)
    if p.scheme in ("http", "https"):
        return None  # externo
    path = p.path
    if not path:
        return None
    base_dir = (ROOT / rel_page).parent
    target = (base_dir / path).resolve()
    try:
        target.relative_to(ROOT.resolve())
    except ValueError:
        return None
    if target.is_dir():
        target = target / "index.html"
    return target.exists()


def audit_static(cfg):
    col = Collector()
    pages = discover(cfg)
    base = cfg["site"]["base_url"].rstrip("/")
    th = cfg["thresholds"]
    biz = cfg["business"]
    docs = {}
    graph = defaultdict(set)      # pagina -> paginas destino
    inbound = defaultdict(set)

    for path in pages:
        rel = path.relative_to(ROOT).as_posix()
        raw = path.read_bytes()
        html = raw.decode("utf-8", "replace")
        sc = Scan()
        try:
            sc.feed(html)
            sc.close()
        except Exception as exc:  # HTML muy roto
            col.add("html-parse", "technical", "medium", "HTML no parseable",
                    rel, str(exc), "Revisar el marcado de la pagina.", "")
            continue
        docs[rel] = {"scan": sc, "raw": raw, "html": html, "bytes": len(raw),
                     "url": expected_url(base, rel)}

        # ---------- documento ----------
        if not html.lstrip().lower().startswith("<!doctype html"):
            col.add("doctype", "technical", "medium", "Falta DOCTYPE html", rel,
                    "", "Añadir <!DOCTYPE html> como primera linea.")
        if not sc.lang:
            col.add("lang", "technical", "medium", "Falta atributo lang en <html>", rel,
                    "", 'Añadir <html lang="es">.')
        elif not sc.lang.lower().startswith("es"):
            col.add("lang", "technical", "low", "lang distinto de es", rel, sc.lang, "Revisar idioma declarado.")
        if "viewport" not in sc.meta_names:
            col.add("viewport", "technical", "high", "Falta meta viewport", rel,
                    "", 'Añadir <meta name="viewport" content="width=device-width, initial-scale=1">.')
        if "charset" not in html[:2048].lower():
            col.add("charset", "technical", "high", "Falta declaracion de charset", rel,
                    "", 'Añadir <meta charset="UTF-8"> al inicio del head.')

        # ---------- title / description ----------
        if not sc.title:
            col.add("title-missing", "onpage", "critical", "Pagina sin <title>", rel,
                    "", "Escribir un title unico de 30-65 caracteres.")
        else:
            n = len(sc.title)
            if n < th["title_min"] or n > th["title_max"]:
                col.add("title-length", "onpage", "medium", "Title fuera de rango",
                        rel, "%d caracteres" % n,
                        "Ajustar a %d-%d caracteres." % (th["title_min"], th["title_max"]),
                        sc.title)
        desc = sc.meta_names.get("description")
        if not desc:
            col.add("desc-missing", "onpage", "high", "Falta meta description", rel,
                    "", "Escribir una description de 110-165 caracteres con precio y CTA.")
        else:
            n = len(desc)
            if n < th["description_min"] or n > th["description_max"]:
                col.add("desc-length", "onpage", "medium", "Description fuera de rango",
                        rel, "%d caracteres" % n,
                        "Ajustar a %d-%d caracteres." % (th["description_min"], th["description_max"]),
                        desc[:120])

        # ---------- canonical ----------
        canon = next((l["href"] for l in sc.links if "canonical" in l["rel"]), None)
        if not canon:
            col.add("canonical-missing", "technical", "high", "Falta canonical", rel,
                    "", "Declarar <link rel=\"canonical\"> absoluto y autocanonico.")
        else:
            if not canon.startswith("http"):
                col.add("canonical-relative", "technical", "high", "Canonical no absoluta", rel, canon,
                        "Usar URL absoluta con https y sin parametros.")
            elif urlparse(canon).netloc != cfg["site"]["host"]:
                col.add("canonical-host", "technical", "critical", "Canonical apunta a otro dominio",
                        rel, canon, "Corregir el host del canonical.")
            elif canon.rstrip("/") != docs[rel]["url"].rstrip("/") and rel != "index.html":
                col.add("canonical-mismatch", "technical", "high", "Canonical no coincide con la URL",
                        rel, canon, "Hacer el canonical autocanonico en cada pagina.")

        # ---------- indexabilidad ----------
        rob = (sc.meta_names.get("robots") or "").lower()
        expect_noindex = set(cfg["scan"].get("expect_noindex") or [])
        if "noindex" in rob and rel != "404.html" and rel not in expect_noindex:
            col.add("noindex", "technical", "critical", "Pagina indexable marcada noindex", rel, rob,
                    "Quitar noindex de paginas comerciales.")

        # ---------- headings ----------
        h1s = [h for h in sc.headings if h[0] == 1]
        if not h1s:
            col.add("h1-missing", "onpage", "high", "Sin H1", rel, "",
                    "Añadir un H1 unico con la keyword principal.")
        elif len(h1s) > 1:
            col.add("h1-multiple", "onpage", "medium", "Multiples H1", rel,
                    " | ".join(h[1][:60] for h in h1s[:3]),
                    "Dejar un solo H1 por pagina.")
        levels = [h[0] for h in sc.headings]
        prev = 0
        for lv in levels:
            if prev and lv - prev > 1:
                col.add("heading-skip", "onpage", "low", "Salto de nivel en encabezados", rel,
                        "h%d despues de h%d" % (lv, prev),
                        "Mantener jerarquia H1 > H2 > H3 sin saltos.")
                break
            prev = lv

        # ---------- open graph / twitter ----------
        for prop in ("og:title", "og:description", "og:image", "og:url"):
            if prop not in sc.meta_names:
                col.add("og-missing", "onpage", "medium", "Falta %s" % prop, rel, "",
                        "Completar Open Graph para compartir en WhatsApp y redes.")
                break
        if "twitter:card" not in sc.meta_names:
            col.add("twitter-card", "onpage", "low", "Falta twitter:card", rel, "",
                    'Añadir <meta name="twitter:card" content="summary_large_image">.')

        # ---------- imagenes ----------
        for img in sc.imgs:
            src = img["src"]
            if img["alt"] is None:
                col.add("img-alt", "images", "high", "Imagen sin atributo alt", rel, src,
                        "Describir la imagen con alt comercial (bateria Willard + contexto).")
            elif not img["alt"].strip():
                col.add("img-alt-empty", "images", "medium", "Imagen con alt vacio", rel, src,
                        "Escribir alt descriptivo.")
            if not (img["width"] and img["height"]):
                col.add("img-dims", "images", "medium", "Imagen sin width/height", rel, src,
                        "Declarar width y height para evitar CLS.")
            if not img["srcset"]:
                col.add("img-srcset", "images", "low", "Imagen sin srcset responsive", rel, src,
                        "Servir 2 tamanos con srcset y sizes.")
            if src and not re.search(r"\.(webp|avif|svg)(\?|$)", src.lower()):
                col.add("img-format", "images", "medium", "Imagen en formato no moderno", rel, src,
                        "Convertir a WebP/AVIF con fallback.")
            f = (ROOT / rel).parent / urlparse(src).path if src and not src.startswith("http") else None
            if f and f.is_file():
                size = f.stat().st_size
                if kb(size) > th["image_weight_kb"]:
                    col.add("img-weight", "images", "high", "Imagen pesada", rel,
                            "%s (%s KB)" % (src, kb(size)), "Comprimir hasta <%d KB." % th["image_weight_kb"])

        # ---------- video ----------
        for v in sc.videos:
            if not v["poster"]:
                col.add("video-poster", "performance", "medium", "Video sin poster", rel,
                        v["raw"][:100], "Añadir poster WebP: evita layout shift y primer frame vacio.")
            if v["preload"] not in ("none", "metadata"):
                col.add("video-preload", "performance", "medium", "Video con preload agresivo", rel,
                        v["preload"] or "(auto por defecto)",
                        'Usar preload="none" o "metadata" y cargar por JS.')
            if v["autoplay"] and not v["muted"]:
                col.add("video-autoplay", "performance", "low", "Autoplay sin muted", rel, "",
                        "Anadir muted para que el autoplay funcione y no bloquee.")
        for s in sc.sources:
            src = s["src"] or ""
            f = (ROOT / rel).parent / urlparse(src).path if src and not src.startswith("http") else None
            if f and f.is_file() and kb(f.stat().st_size) > th["video_weight_kb"]:
                col.add("video-weight", "performance", "high", "Video pesado", rel,
                        "%s (%s KB)" % (src, kb(f.stat().st_size)),
                        "Recomprimir a H.264 CRF 28-30 o bajar a 720p; objetivo < %d KB." % th["video_weight_kb"])

        # ---------- scripts ----------
        for s in sc.scripts:
            if s["type"] and "ld+json" in s["type"]:
                continue
            if s["src"] and not (s["defer"] or s["async"]):
                col.add("script-blocking", "performance", "high", "Script bloqueante", rel, s["src"],
                        "Añadir defer (o async si es independiente).")
        if sc.inline_js_bytes > 4000 and rel == "index.html":
            col.add("inline-js", "performance", "low", "JS inline grande en el documento", rel,
                    "%s KB" % kb(sc.inline_js_bytes), "Mover a js/*.js con defer.")

        # ---------- CSS ----------
        inline_css = sum(len(b.encode("utf-8")) for b in sc.style_blocks)
        if kb(inline_css) > th["inline_css_kb"]:
            col.add("css-inline-heavy", "performance", "medium", "CSS inline pesado y duplicado", rel,
                    "%s KB por pagina" % kb(inline_css),
                    "Servir CSS externo cacheado con hash en el nombre y preload del bloque critico.")
        for l in sc.links:
            if "stylesheet" in l["rel"]:
                ext = l["href"].startswith("http")
                async_media = 'media="print"' in (l["raw"] or "") or l["media"] == "print"
                if ext and not async_media:
                    col.add("css-external-blocking", "performance", "high",
                            "Hoja de estilos de terceros bloqueante", rel, l["href"],
                            "Autoalojar la fuente y cargar CSS con media=print + onload, o preload.")
                if ext and "fonts.googleapis.com" in l["href"]:
                    col.add("font-third-party", "performance", "medium",
                            "Tipografia servida por Google Fonts", rel, l["href"],
                            "Autoalojar woff2 con font-display: swap y preload del peso critico.")
                if not ext and not async_media:
                    col.add("css-internal-blocking", "performance", "medium",
                            "CSS propio render-blocking", rel, l["href"],
                            "Mantener solo el CSS critico inline y diferir el resto.")

        # ---------- enlaces ----------
        for a in sc.anchors:
            href = (a["href"] or "").strip()
            if href in ("#", "", "javascript:void(0)"):
                col.add("link-empty", "technical", "low", "Enlace vacio o placeholder", rel,
                        a["text"][:40], "Reemplazar por una URL real.")
                continue
            if href.startswith("http://"):
                col.add("mixed-content", "technical", "high", "Enlace http:// sin TLS", rel, href,
                        "Cambiar a https://.")
            exists = local_target_exists(rel, href)
            if exists is False:
                col.add("link-broken", "technical", "critical", "Enlace interno roto", rel, href,
                        "Corregir la ruta o crear la pagina destino.")
            p = urlparse(href)
            if not p.scheme and href and not href.startswith(("#", "mailto:", "tel:", "javascript:")):
                tgt_path = p.path
                if tgt_path:
                    tgt = posixpath.normpath(posixpath.join(posixpath.dirname(rel), tgt_path))
                    if tgt in (".", ""):
                        tgt = "index.html"
                    graph[rel].add(tgt)
                    inbound[tgt].add(rel)
            if p.scheme in ("http", "https") and a["target"] == "_blank" and "noopener" not in a["rel"]:
                col.add("link-noopener", "technical", "low", "Enlace externo _blank sin rel=noopener",
                        rel, href, 'Añadir rel="noopener".')

        # ---------- schema ----------
        types = []
        for blob in sc.jsonld_raw:
            try:
                data = json.loads(blob)
            except Exception as exc:
                col.add("jsonld-invalid", "schema", "critical", "JSON-LD invalido", rel,
                        str(exc)[:120], "Corregir el JSON (comillas, comas finales).")
                continue
            stack = data if isinstance(data, list) else [data]
            while stack:
                node = stack.pop()
                if isinstance(node, dict):
                    t = node.get("@type")
                    if isinstance(t, list):
                        types.extend(t)
                    elif t:
                        types.append(t)
                    for v in node.values():
                        if isinstance(v, (dict, list)):
                            stack.append(v)
                elif isinstance(node, list):
                    stack.extend(node)
        if not sc.jsonld_raw:
            col.add("jsonld-missing", "schema", "high", "Pagina sin datos estructurados", rel, "",
                    "Añadir LocalBusiness + Service (y BreadcrumbList en subpaginas).")
        if "LocalBusiness" in types:
            # el LocalBusiness puede venir anidado (provider, @graph, lista): se
            # recogen todos los nodos y se exige la propiedad en al menos uno
            lbs = []
            for blob in sc.jsonld_raw:
                try:
                    data = json.loads(blob)
                except Exception:
                    continue
                stack = [data]
                while stack:
                    node = stack.pop()
                    if isinstance(node, dict):
                        if node.get("@type") == "LocalBusiness":
                            lbs.append(node)
                        stack.extend(v for v in node.values() if isinstance(v, (dict, list)))
                    elif isinstance(node, list):
                        stack.extend(node)
            for prop in ("name", "telephone", "address", "geo", "url", "openingHoursSpecification"):
                if not any(prop in lb for lb in lbs):
                    col.add("jsonld-localbusiness-" + prop, "schema", "medium",
                            "LocalBusiness sin %s" % prop, rel, "",
                            "Completar %s en el schema LocalBusiness." % prop)
            tels = {re.sub(r"\D", "", str(lb.get("telephone", ""))) for lb in lbs if lb.get("telephone")}
            for tel in tels:
                if tel and tel != biz["phone_digits"] and tel != biz["whatsapp_digits"]:
                    col.add("jsonld-phone", "schema", "high", "Telefono del schema no coincide", rel,
                            tel, "Unificar el NAP con el numero real.")
        if "FAQPage" in types:
            col.add("schema-faq", "schema", "info",
                    "FAQPage presente (sin rich result en Google desde mayo 2026)", rel, "",
                    "Conservar por citabilidad en IA; no esperar estrellas en SERP.")
        if "BreadcrumbList" not in types and rel.count("/"):
            col.add("schema-breadcrumb", "schema", "low", "Subpagina sin BreadcrumbList", rel, "",
                    "Añadir BreadcrumbList para migas y contexto en SERP.")
        if "Product" in types or "Offer" in types:
            pass

        # ---------- contenido ----------
        main_words = words(" ".join(sc.text_main))
        if main_words < th["thin_content_words"]:
            col.add("thin-content", "content", "medium", "Contenido corto", rel,
                    "%d palabras" % main_words,
                    "Ampliar a 600+ palabras con precios, compatibilidad y cobertura.")

        # NAP en texto visible
        phones = set(re.findall(r"\b3\d{9}\b", html))
        for p in phones:
            if p != biz["phone_digits"]:
                col.add("nap-phone", "technical", "high", "Telefono distinto en la pagina", rel, p,
                        "Unificar a %s en todo el sitio." % biz["phone_digits"])

        # ---------- E-E-A-T y estructura ----------
        if rel.startswith("blog/") and not ({"BlogPosting", "Article", "NewsArticle"} & set(types)):
            col.add("schema-article", "content", "medium", "Articulo sin schema BlogPosting", rel, "",
                    "Añadir BlogPosting con author, datePublished y publisher.")
        for prop in ("datePublished", "author"):
            if rel.startswith("blog/") and prop not in html:
                col.add("article-" + prop, "content", "medium", "Articulo sin %s" % prop, rel, "",
                        "Declarar %s visible y en el schema: señal E-E-A-T." % prop)
        if "<main" not in html.lower():
            col.add("landmark-main", "technical", "low", "Pagina sin landmark <main>", rel, "",
                    "Envolver el contenido en <main> (accesibilidad y extraccion IA).")
        if rel.startswith("localidades/"):
            slug = strip_accents(Path(rel).stem.replace("-", " ")).lower()
            tokens = [w for w in slug.split() if len(w) > 2]
            h1txt = next((h[1] for h in sc.headings if h[0] == 1), "")
            hay = strip_accents(((sc.title or "") + " " + h1txt)).lower()
            if tokens and not any(t in hay for t in tokens):
                col.add("locality-keyword", "onpage", "medium",
                        "Title y H1 sin el nombre de la localidad", rel, sc.title or "",
                        "Incluir la localidad en title y H1 (bateria a domicilio en <zona>).")

    # ---------- agregados multi-pagina ----------
    total = len(docs)

    titles = Counter(d["scan"].title for d in docs.values() if d["scan"].title)
    for t, n in titles.items():
        if n > 1:
            pgs = [r for r, d in docs.items() if d["scan"].title == t]
            for r in pgs:
                col.add("title-duplicate", "onpage", "high", "Title duplicado entre paginas", r, t[:80],
                        "Un title unico por pagina (la localidad en el title).")
    descs = Counter(d["scan"].meta_names.get("description") for d in docs.values()
                    if d["scan"].meta_names.get("description"))
    for t, n in descs.items():
        if n > 1:
            for r, d in docs.items():
                if d["scan"].meta_names.get("description") == t:
                    col.add("desc-duplicate", "onpage", "medium", "Description duplicada", r, t[:80],
                            "Description propia por pagina con la zona y el precio.")

    expect_noindex = set(cfg["scan"].get("expect_noindex") or [])

    # huerfanas: paginas sin enlaces entrantes (una noindex se desenlaza a proposito)
    for rel in docs:
        if rel == "index.html":
            continue
        if rel in expect_noindex:
            continue
        if "noindex" in (docs[rel]["scan"].meta_names.get("robots") or "").lower():
            continue
        if not inbound.get(rel):
            col.add("orphan", "technical", "high", "Pagina huerfana (sin enlaces internos)", rel, "",
                    "Enlazar desde el blog, el footer o la pagina de localidades.")

    # duplicidad de contenido entre subpaginas (las noindex no compiten: se excluyen)
    shingles = {}
    for rel, d in docs.items():
        if not rel.count("/"):
            continue
        if rel in expect_noindex:
            continue
        txt = norm(" ".join(d["scan"].text_main)).lower()
        ws = re.findall(r"[a-z0-9ñ]+", strip_accents(txt).lower())
        shingles[rel] = {" ".join(ws[i:i + 5]) for i in range(max(0, len(ws) - 5))}
    keys = sorted(shingles)
    pairs = []
    for i in range(len(keys)):
        for j in range(i + 1, len(keys)):
            a_set, b_set = shingles[keys[i]], shingles[keys[j]]
            if not a_set or not b_set:
                continue
            inter = len(a_set & b_set)
            if not inter:
                continue
            sim = inter / float(min(len(a_set), len(b_set)))
            if sim > 0.70:
                pairs.append((sim, keys[i], keys[j]))
    pairs.sort(reverse=True)
    for sim, a, b in pairs[:15]:
        col.add("content-duplicate", "content", "high", "Paginas casi duplicadas", a,
                "%d%% de similitud con %s" % (round(sim * 100), b),
                "Diferenciar el texto por zona (barrios, tiempos, precios y casos reales).")

    # ---------- peso de documento ----------
    for rel, d in docs.items():
        w = kb(d["bytes"])
        if w > th["html_weight_kb"]:
            col.add("html-weight", "performance", "medium", "HTML pesado", rel, "%s KB" % w,
                    "Reducir markup y sacar el CSS inline a un archivo cacheado.")

    # ---------- sitemap ----------
    sm_path = ROOT / "sitemap.xml"
    sm_urls = []
    if not sm_path.is_file():
        col.add("sitemap-missing", "technical", "critical", "No existe sitemap.xml", "", "",
                "Generar sitemap.xml con todas las URLs canonicas.")
    else:
        try:
            tree = ET.parse(sm_path)
            ns = {"sm": "http://www.sitemaps.org/schemas/sitemap/0.9"}
            for u in tree.getroot().findall("sm:url", ns):
                loc = (u.findtext("sm:loc", "", ns) or "").strip()
                lm = (u.findtext("sm:lastmod", "", ns) or "").strip()
                sm_urls.append(loc)
                if lm:
                    try:
                        if datetime.fromisoformat(lm).date() > datetime.now(timezone.utc).date():
                            col.add("sitemap-future-lastmod", "technical", "low", "lastmod en el futuro",
                                    "", lm, "Usar la fecha real del ultimo cambio.")
                    except ValueError:
                        col.add("sitemap-lastmod-format", "technical", "low", "lastmod con formato invalido",
                                "", lm, "Usar YYYY-MM-DD.")
        except ET.ParseError as exc:
            col.add("sitemap-invalid", "technical", "critical", "sitemap.xml mal formado", "", str(exc),
                    "Validar el XML del sitemap.")
    if sm_urls:
        sm_paths = {urlparse(u).path.lstrip("/") or "index.html" for u in sm_urls}
        local = set(docs)
        for rel in sorted(local - sm_paths):
            # una pagina noindex queda fuera del sitemap a proposito: no es un hallazgo
            rob = (docs[rel]["scan"].meta_names.get("robots") or "").lower()
            if "noindex" in rob:
                continue
            col.add("sitemap-missing-url", "technical", "high", "Pagina fuera del sitemap", rel, "",
                    "Añadir la URL al sitemap o marcarla noindex.")
        for p in sorted(sm_paths - local):
            if p not in ("", "index.html"):
                col.add("sitemap-ghost", "technical", "high", "Sitemap declara una URL inexistente", p, "",
                        "Quitar la URL del sitemap.")
        dups = [u for u, n in Counter(sm_urls).items() if n > 1]
        if dups:
            col.add("sitemap-dup", "technical", "medium", "URLs repetidas en el sitemap", "", dups[0],
                    "Dejar una sola entrada por URL.")

    # ---------- robots / llms ----------
    rob_path = ROOT / "robots.txt"
    if not rob_path.is_file():
        col.add("robots-missing", "technical", "critical", "No existe robots.txt", "", "",
                "Crear robots.txt con Allow y Sitemap.")
    else:
        rob_txt = rob_path.read_text(encoding="utf-8", errors="replace")
        if "sitemap:" not in rob_txt.lower():
            col.add("robots-sitemap", "technical", "high", "robots.txt sin linea Sitemap", "", "",
                    "Añadir Sitemap: %s/sitemap.xml." % base)
        for bot in ("GPTBot", "PerplexityBot", "ClaudeBot", "OAI-SearchBot"):
            if bot not in rob_txt:
                col.add("robots-ai-bot", "ai", "low", "Bot de IA no declarado en robots.txt",
                        "", bot, "Permitir explicitamente los crawlers de IA.")

    llm_path = ROOT / "llms.txt"
    if not llm_path.is_file():
        col.add("llms-missing", "ai", "medium", "No existe llms.txt", "", "",
                "Publicar llms.txt con paginas, precios y datos clave.")
    else:
        raw = llm_path.read_bytes()
        try:
            txt = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            col.add("llms-encoding", "ai", "high", "llms.txt no es UTF-8 valido", "", str(exc)[:80],
                    "Reescribir en UTF-8 sin BOM.")
            txt = raw.decode("utf-8", "replace")
        if "\ufffd" in txt:
            col.add("llms-mojibake", "ai", "high", "llms.txt con caracteres corruptos", "",
                    "Se detectaron caracteres de reemplazo (U+FFFD).",
                    "Regenerar el archivo en UTF-8: hoy los acentos y la ñ estan roto s.")
        for u in re.findall(r"\((https://[^)]+)\)", txt):
            p = urlparse(u).path.lstrip("/") or "index.html"
            if p not in docs and not p.endswith(".xml"):
                col.add("llms-dead-link", "ai", "medium", "llms.txt apunta a una URL que no existe",
                        "", u, "Corregir o quitar la URL del llms.txt.")

    # ---------- 404 ----------
    p404 = ROOT / "404.html"
    if p404.is_file():
        sc404 = Scan()
        sc404.feed(p404.read_text(encoding="utf-8", errors="replace"))
        rob404 = (sc404.meta_names.get("robots") or "").lower()
        if "noindex" not in rob404:
            col.add("404-noindex", "technical", "medium", "404.html sin noindex", "404.html", rob404 or "(vacio)",
                    'Añadir <meta name="robots" content="noindex"> a la pagina 404.')

    # ---------- efectividad de _headers ----------
    if (ROOT / "_headers").is_file():
        col.add("headers-inert", "performance", "high",
                "_headers no tiene efecto en GitHub Pages", "",
                "El archivo declara cache de 1 año pero GitHub Pages ignora _headers.",
                "Migrar a Cloudflare (Pages/Workers) para aplicar cabeceras reales, o seguir usando sw.js.")

    findings = col.findings()
    metrics = {
        "pages_total": total,
        "generated_at": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
        "duplicate_pairs": [{"a": a, "b": b, "similarity": round(sim, 3)} for sim, a, b in pairs[:60]],
        "docs": {rel: {
            "url": d["url"],
            "title": d["scan"].title,
            "title_len": len(d["scan"].title or ""),
            "desc_len": len(d["scan"].meta_names.get("description") or ""),
            "h1": next((h[1] for h in d["scan"].headings if h[0] == 1), None),
            "h2": sum(1 for h in d["scan"].headings if h[0] == 2),
            "words": words(" ".join(d["scan"].text_main)),
            "images": len(d["scan"].imgs),
            "links": len(d["scan"].anchors),
            "kb": kb(d["bytes"]),
            "inline_css_kb": kb(sum(len(b.encode("utf-8")) for b in d["scan"].style_blocks)),
            "jsonld_types": sorted({t for b in d["scan"].jsonld_raw for t in re.findall(r'"@type"\s*:\s*"([^"]+)"', b)}),
        } for rel, d in docs.items()},
        "assets": asset_inventory(),
        "sitemap_urls": sm_urls,
    }
    for f in findings:
        for p in f["pages"]:
            if p in metrics["docs"]:
                issues = metrics["docs"][p].setdefault("issues", {})
                issues[f["severity"]] = issues.get(f["severity"], 0) + 1
    return findings, metrics


# ----------------------------------------------------------------------------
# inventario de assets
# ----------------------------------------------------------------------------

def asset_inventory():
    rows = []
    for pat in ("css/*", "js/*", "img/*"):
        for f in sorted(ROOT.glob(pat)):
            if f.is_file():
                rows.append({"path": f.relative_to(ROOT).as_posix(), "kb": kb(f.stat().st_size)})
    rows.sort(key=lambda r: -r["kb"])
    return rows


# ----------------------------------------------------------------------------
# fase 2: live
# ----------------------------------------------------------------------------

def http_get(host, path, timeout=25, want_body=True):
    ctx = ssl.create_default_context()
    t0 = time.perf_counter()
    conn = http.client.HTTPSConnection(host, timeout=timeout, context=ctx)
    try:
        conn.request("GET", path, headers={
            "User-Agent": "APC-Audit/1.0 (+https://dogweb.lat)",
            "Accept-Encoding": "gzip",
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        })
        resp = conn.getresponse()
        ttfb = (time.perf_counter() - t0) * 1000
        body = resp.read() if want_body else b""
        total = (time.perf_counter() - t0) * 1000
        hdrs = {k.lower(): v for k, v in resp.getheaders()}
        if hdrs.get("content-encoding") == "gzip" and body:
            try:
                body = gzip.decompress(body)
            except Exception:
                pass
        return {"status": resp.status, "headers": hdrs, "body": body,
                "ttfb_ms": round(ttfb, 1), "total_ms": round(total, 1), "bytes": len(body)}
    except Exception as exc:
        return {"error": "%s: %s" % (type(exc).__name__, exc), "status": None, "headers": {},
                "body": b"", "ttfb_ms": None, "total_ms": None, "bytes": 0}
    finally:
        try:
            conn.close()
        except Exception:
            pass


def tls_info(host):
    ctx = ssl.create_default_context()
    try:
        with socket.create_connection((host, 443), timeout=15) as sock:
            with ctx.wrap_socket(sock, server_hostname=host) as ssock:
                cert = ssock.getpeercert()
                exp = datetime.strptime(cert["notAfter"], "%b %d %H:%M:%S %Y %Z").replace(tzinfo=timezone.utc)
                days = (exp - datetime.now(timezone.utc)).days
                return {"expires": exp.date().isoformat(), "days_left": days,
                        "issuer": dict(x[0] for x in cert["issuer"]).get("organizationName"),
                        "tls": ssock.version()}
    except Exception as exc:
        return {"error": str(exc)}
    return {}


def audit_live(cfg, metrics):
    col = Collector()
    base = cfg["site"]["base_url"].rstrip("/")
    host = cfg["site"]["host"]
    live = cfg["live"]
    urls = metrics.get("sitemap_urls") or [base + "/"]
    paths = [urlparse(u).path or "/" for u in urls]
    paths.append("/esta-pagina-no-existe-audit")

    results = {}
    with ThreadPoolExecutor(max_workers=live["concurrency"]) as pool:
        futs = {pool.submit(http_get, host, p, live["timeout_s"]): p for p in paths}
        for fut, p in futs.items():
            results[p] = fut.result()

    for p, r in results.items():
        if r.get("error"):
            col.add("live-error", "technical", "critical", "URL no responde", p, r["error"],
                    "Revisar DNS/hosting/deploy.")
            continue
        if p.endswith("no-existe-audit"):
            if r["status"] != 404:
                col.add("soft-404", "technical", "high", "URL inexistente no devuelve 404", p,
                        "HTTP %s" % r["status"], "Configurar 404 real (GitHub Pages devuelve 404.html).")
            continue
        if r["status"] != 200:
            col.add("live-status", "technical", "critical", "URL del sitemap no devuelve 200", p,
                    "HTTP %s" % r["status"], "Corregir la URL o quitarla del sitemap.")
            continue
        if r["ttfb_ms"] and r["ttfb_ms"] > cfg["thresholds"]["ttfb_ms"]:
            col.add("live-ttfb", "performance", "medium", "TTFB alto", p,
                    "%d ms" % r["ttfb_ms"], "Cachear HTML en el borde (Cloudflare) o reducir HTML.")

    # cabeceras del documento y de un asset
    for p in ["/"]:
        r = results.get(p) or http_get(host, p, live["timeout_s"])
        if r.get("headers"):
            h = r["headers"]
            if "strict-transport-security" not in h:
                col.add("hsts", "technical", "medium", "Sin HSTS", p, "",
                        "Añadir Strict-Transport-Security en el borde (no posible en GitHub Pages).")
            if h.get("content-encoding") not in ("gzip", "br", "zstd"):
                col.add("no-compression", "performance", "high", "HTML sin compresion", p,
                        h.get("content-encoding") or "sin Content-Encoding",
                        "Activar Brotli/gzip en el CDN.")
            cc = h.get("cache-control", "")
            if "max-age=600" in cc:
                col.add("html-cache", "performance", "low", "Cache de HTML corta (10 min)", p, cc,
                        "Aceptable con service worker; en Cloudflare se puede subir y purgar por deploy.")
            break

    asset = http_get(host, "/js/script.js", live["timeout_s"], want_body=False)
    if asset.get("headers"):
        cc = asset["headers"].get("cache-control", "")
        if "immutable" not in cc and "31536000" not in cc:
            col.add("asset-cache", "performance", "high",
                    "Assets estaticos sin cache larga", "/js/script.js", cc or "(sin cache-control)",
                    "GitHub Pages fija max-age=600: mover a Cloudflare o versionar el nombre del archivo.")

    # deriva repo vs produccion
    if live.get("check_drift"):
        for u, p in zip(urls, [urlparse(u).path or "/" for u in urls]):
            r = results.get(p)
            if not r or r.get("error") or not r.get("body"):
                continue
            rel = p.lstrip("/") or "index.html"
            local_file = ROOT / rel
            if not local_file.is_file():
                continue
            a = r["body"].replace(b"\r\n", b"\n")
            b = local_file.read_bytes().replace(b"\r\n", b"\n")
            if hashlib.sha256(a).digest() != hashlib.sha256(b).digest():
                col.add("live-drift", "technical", "high",
                        "Produccion no coincide con el repo", rel,
                        "local %s KB vs live %s KB" % (kb(len(b)), kb(len(a))),
                        "Verificar deploy de GitHub Pages (workflow pages.yml).")

    if live.get("check_tls"):
        t = tls_info(host)
        if t.get("error"):
            col.add("tls", "technical", "critical", "Error de certificado TLS", host, t["error"],
                    "Renovar certificado.")
        elif t.get("days_left") is not None and t["days_left"] < 20:
            col.add("tls-expiry", "technical", "high", "Certificado TLS por vencer", host,
                    "%s dias" % t["days_left"], "Renovar antes del vencimiento.")

    return col.findings(), {"live": {p: {k: v for k, v in r.items() if k != "body"}
                                     for p, r in results.items()},
                            "tls": tls_info(host)}


# ----------------------------------------------------------------------------
# puntajes
# ----------------------------------------------------------------------------

def score(findings, total_pages, weights):
    pen = defaultdict(float)
    for f in findings:
        cov = 1.0 if f["pages"] == ["*"] else min(1.0, len(f["pages"]) / float(max(total_pages, 1)))
        pen[f["category"]] += SEV_W[f["severity"]] * (0.4 + 0.6 * cov)
    cats = {}
    for cat, w in weights.items():
        cats[cat] = max(0.0, round(100 - min(100.0, pen.get(cat, 0.0)), 1))
    # categorias con hallazgos pero sin peso asignado (ej. technical ya esta)
    total_w = sum(weights.values())
    glob = round(sum(cats[c] * weights[c] for c in weights) / total_w, 1) if total_w else 0.0
    return cats, glob


def main():
    ap = argparse.ArgumentParser(description="Auditoria SEO + performance de excelenciaautomotriz.store")
    ap.add_argument("--steps", default="static,live", help="static, live (coma separado)")
    ap.add_argument("--out", required=True, help="carpeta de salida del run")
    ap.add_argument("--no-drift", action="store_true")
    ap.add_argument("--no-live", action="store_true")
    args = ap.parse_args()

    cfg = load_config()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    steps = {s.strip() for s in args.steps.split(",") if s.strip()}
    if args.no_live:
        cfg["live"]["enabled"] = False
    if args.no_drift:
        cfg["live"]["check_drift"] = False

    t0 = time.perf_counter()
    findings, metrics = audit_static(cfg)
    print("[static] %d paginas, %d hallazgos (%.1fs)" % (
        metrics["pages_total"], len(findings), time.perf_counter() - t0))

    if "live" in steps and cfg["live"]["enabled"]:
        t1 = time.perf_counter()
        lf, lm = audit_live(cfg, metrics)
        findings.extend(lf)
        metrics.update(lm)
        print("[live]   %d URLs verificadas, %d hallazgos (%.1fs)" % (
            len(lm.get("live", {})), len(lf), time.perf_counter() - t1))

    # dedupe por (check, page) manteniendo orden de severidad
    cats, glob = score(findings, metrics["pages_total"], cfg["weights"])
    summary = {
        "score": glob,
        "categories": cats,
        "by_severity": dict(Counter(f["severity"] for f in findings)),
        "total_findings": len(findings),
        "duration_s": round(time.perf_counter() - t0, 1),
    }

    with open(out / "findings.json", "w", encoding="utf-8") as fh:
        json.dump({"site": cfg["site"], "summary": summary, "findings": findings}, fh,
                  ensure_ascii=False, indent=2)
    with open(out / "metrics.json", "w", encoding="utf-8") as fh:
        json.dump(metrics, fh, ensure_ascii=False, indent=2)

    print("\nScore global: %s / 100" % glob)
    for c, v in sorted(cats.items(), key=lambda kv: kv[1]):
        print("  %-12s %5s" % (c, v))
    print("\nHallazgos: %d" % len(findings))
    for sev in ("critical", "high", "medium", "low", "info"):
        n = sum(1 for f in findings if f["severity"] == sev)
        if n:
            print("  %-9s %d" % (sev, n))
    crit = [f for f in findings if f["severity"] == "critical"]
    if crit:
        print("\nCRITICOS:")
        for f in crit[:8]:
            print("  - [%s] %s (%s)" % (f["check"], f["title"], f["pages"][0]))
    return 1 if crit else 0


if __name__ == "__main__":
    sys.exit(main())
