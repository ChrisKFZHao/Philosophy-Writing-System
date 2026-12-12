#!/usr/bin/env python3
"""Serve reader pages locally and save annotations straight into user-notes.json.

``reader-serve.py STEM [STEM ...]`` (or ``--all``) binds ``127.0.0.1`` only,
rebuilds a page on each page request, and lets each page read and write its
annotations through a small JSON API:

* ``GET  /STEM/api/notes`` -> ``{"etag": <sha256 of the file bytes or "">, "items": [...]}``
* ``PUT  /STEM/api/notes`` -> stores the AnnotationCollection the export button
  produces, guarded by ``X-Phil-Reader``, ``Content-Type``, ``If-Match``.

The site root ``/`` is a minimal serif *Library Portal*: it rescans INDEX.md,
projects, notes, figures, and analyses on every request, offers project
filter pills and search/sort, and links every served stem to ``/STEM/``.
Read-only project reading guides are mounted at
``/projects/<topic>/reading/``; with ``--all`` newly added Reader directories
are discovered without restarting the server. Only the Python standard
library is required.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import re
import socket
import sys
import tempfile
import threading
import webbrowser
from html import escape as html_escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlsplit


SCRIPT_DIR = Path(__file__).resolve().parent
STEM_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
ANNO_CONTEXT = "http://www.w3.org/ns/anno.jsonld"
MAX_BODY = 2 * 1024 * 1024
READER_HEADER = "X-Phil-Reader"
ASSET_MIME = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".svg": "image/svg+xml",
    ".gif": "image/gif",
}
PORTAL_TITLE = "文献阅读书架 · Philosophical Writing"
PROJECT_READING_MIME = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".png": "image/png",
    ".svg": "image/svg+xml",
}
KATEX_REL = "Framework/Workflow/Templates/Reader/vendor/katex"
KATEX_ROUTE = "/vendor/katex/"
KATEX_MIME = {
    ".js": "application/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".woff2": "font/woff2",
    ".woff": "font/woff",
    ".ttf": "font/ttf",
}
KATEX_CACHE_CONTROL = "public, max-age=86400"
LEGACY_LOCAL_ORIGIN = re.compile(
    r"http://(?:127\.0\.0\.1|localhost):(?:8411|8412)")


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------

def load_reader_build():
    """Load ``reader-build.py`` from this directory as a module."""
    path = SCRIPT_DIR / "reader-build.py"
    spec = importlib.util.spec_from_file_location("reader_build_serve", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def validate_stem(stem: str) -> str | None:
    """Return an error message for an unsafe stem, else ``None``."""
    if not stem or len(stem) > 200:
        return "empty or too long"
    if "/" in stem or "\\" in stem:
        return "contains a path separator"
    if ".." in stem:
        return "contains a parent reference"
    if not STEM_RE.match(stem):
        return "contains unexpected characters"
    return None


def etag_of(path: Path) -> str:
    """SHA-256 of the file bytes, or ``""`` when the file is absent."""
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except FileNotFoundError:
        return ""


def load_items(path: Path, reader_build) -> list:
    """Read the on-disk notes in either accepted shape."""
    if not path.is_file():
        return []
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return reader_build.user_notes_of(raw)


def validate_items(items) -> str | None:
    """Return an error message for an invalid ``items`` list, else ``None``."""
    if not isinstance(items, list):
        return "items must be a list"
    for index, item in enumerate(items):
        if not isinstance(item, dict):
            return f"item {index} is not an object"
        if item.get("type") != "Annotation":
            return f"item {index} has no Annotation type"
        if not isinstance(item.get("id"), str) or not item["id"]:
            return f"item {index} has no string id"
        target = item.get("target")
        if not isinstance(target, dict):
            return f"item {index} has no target object"
        if not isinstance(target.get("source"), str) or not target["source"]:
            return f"item {index} has no target source"
    return None


def store_items(path: Path, items: list, source: str) -> str:
    """Atomically write the notes and return the new etag."""
    payload = {
        "@context": ANNO_CONTEXT,
        "type": "AnnotationCollection",
        "source": source,
        "items": items,
    }
    data = (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    fd, temp_name = tempfile.mkstemp(prefix=".user-notes-", suffix=".tmp",
                                     dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        os.replace(temp_name, path)
    except BaseException:
        try:
            os.unlink(temp_name)
        except OSError:
            pass
        raise
    return hashlib.sha256(data).hexdigest()


# ---------------------------------------------------------------------------
# Library portal scan
# ---------------------------------------------------------------------------

def read_json_safe(path: Path):
    """Return parsed JSON, or ``None`` when missing/invalid."""
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return None


def read_text_safe(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return ""


def scan_projects(root: Path) -> list[dict]:
    """Scan ``Private/Projects/*`` for refs.md keys and reading guides."""
    projects_dir = root / "Private/Projects"
    projects: list[dict] = []
    try:
        entries = sorted(projects_dir.iterdir(), key=lambda item: item.name)
    except OSError:
        return projects
    for project_dir in entries:
        if not project_dir.is_dir():
            continue
        topic = project_dir.name
        if validate_stem(topic) is not None:
            continue
        keys: set[str] = set()
        refs_text = read_text_safe(project_dir / "refs.md")
        for line in refs_text.splitlines():
            line = line.strip()
            if not line.startswith("|"):
                continue
            cells = [cell.strip() for cell in line.strip("|").split("|")]
            if not cells:
                continue
            key = cells[0].strip().strip("`").strip()
            if key.upper() == "KEY":
                continue
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", key):
                continue
            keys.add(key)
        reading_index = project_dir / "reading" / "index.html"
        has_reading = reading_index.is_file()
        projects.append({
            "topic": topic,
            "keys": sorted(keys),
            "has_reading": has_reading,
            "reading_route": (
                f"/projects/{topic}/reading/index.html" if has_reading else ""),
            "reading_href": (
                f"/projects/{topic}/reading/" if has_reading else ""),
        })
    return projects


def portal_snapshot(root: Path, reader_build, stems) -> dict:
    """Build the portal model from disk; called fresh for every ``/`` request."""
    project_defs = scan_projects(root)
    key_to_projects: dict[str, list[str]] = {}
    for project in project_defs:
        for key in project["keys"]:
            ownership = key_to_projects.setdefault(key, [])
            if project["topic"] not in ownership:
                ownership.append(project["topic"])
    documents: list[dict] = []
    for stem in sorted({stem for stem in stems if validate_stem(stem) is None}):
        reader_dir = root / "Private/Bibliography/Reader" / stem
        raw_overrides = read_json_safe(reader_dir / "reader.json")
        overrides = raw_overrides if isinstance(raw_overrides, dict) else {}
        try:
            row = reader_build.index_row(root, stem) or {}
        except Exception:  # noqa: BLE001 - portal must survive a bad INDEX row
            row = {}
        title = author = ""
        if row:
            try:
                title = reader_build.extract_title(reader_build.cell(row, 2))
            except (KeyError, IndexError, TypeError):
                title = ""
            try:
                author = reader_build.display_author(reader_build.cell(row, 1))
            except (KeyError, IndexError, TypeError):
                author = ""
        key = str(overrides.get("key") or row.get("key") or stem)
        year = reader_build.year_of(stem)
        title_zh = overrides.get("title_zh")
        author_zh = overrides.get("author_zh")
        title_zh = title_zh if isinstance(title_zh, str) else ""
        author_zh = author_zh if isinstance(author_zh, str) else ""
        raw_notes = read_json_safe(reader_dir / "user-notes.json")
        try:
            notes_count = len(reader_build.user_notes_of(raw_notes))
        except (TypeError, KeyError):
            notes_count = 0
        raw_figures = read_json_safe(reader_dir / "figures.json")
        figures_count = len(raw_figures) if isinstance(raw_figures, list) else 0
        analysis = (root / "Private/Bibliography/Analysis"
                    / f"{stem}.analysis.md").is_file()
        documents.append({
            "stem": stem,
            "key": key,
            "title": title or stem,
            "title_zh": title_zh,
            "author": author,
            "author_zh": author_zh,
            "year": year,
            "projects": list(key_to_projects.get(key, [])),
            "notes": notes_count,
            "figures": figures_count,
            "has_analysis": analysis,
        })
    project_view = []
    for project in project_defs:
        topic = project["topic"]
        entry = dict(project)
        entry["count"] = sum(1 for doc in documents if topic in doc["projects"])
        project_view.append(entry)
    other_count = sum(1 for doc in documents if not doc["projects"])
    total_notes = sum(doc["notes"] for doc in documents)
    return {
        "title": PORTAL_TITLE,
        "documents": documents,
        "projects": project_view,
        "other_count": other_count,
        "total_documents": len(documents),
        "total_notes": total_notes,
    }


def rewrite_legacy_origins(text: str, port: int) -> str:
    """Point old 8411/8412 links at the actually bound port."""
    return LEGACY_LOCAL_ORIGIN.sub(f"http://127.0.0.1:{port}", text)


# ---------------------------------------------------------------------------
# Portal markup
# ---------------------------------------------------------------------------

PORTAL_CSS = r"""
:root {
  color-scheme: light dark;
  --bg: #fcfbf8; --ink: #1e1d1b; --soft: #6e6961; --faint: #a49e95;
  --hair: #e6e2da; --wash: #f3efe8; --accent: #8c5a43; --mine: #4b5f78;
  --serif: "Noto Serif SC", "Source Han Serif SC", "Noto Serif CJK SC",
           "Songti SC", "STSong", Georgia, serif;
  --latin: Georgia, "Noto Serif", "Times New Roman", serif;
  --mono: "SFMono-Regular", Consolas, "Liberation Mono", monospace;
}
:root[data-theme="dark"] {
  color-scheme: dark;
  --bg: #161514; --ink: #dcd7cf; --soft: #9a948a; --faint: #6c665e;
  --hair: #2c2a27; --wash: #201e1c; --accent: #c49a80; --mine: #9db3cf;
}
* { box-sizing: border-box; }
[hidden] { display: none !important; }
html { background: var(--bg); }
body {
  margin: 0; background: var(--bg); color: var(--ink);
  font: 400 17px/1.85 var(--serif);
  font-variant-numeric: oldstyle-nums proportional-nums;
  -webkit-font-smoothing: antialiased;
}
::selection { background: var(--wash); }
a { color: var(--ink); text-decoration: underline 1px var(--hair);
  text-underline-offset: .25em; }
a:hover, a:focus-visible { color: var(--accent);
  text-decoration-color: var(--accent); outline: none; }
.page { width: min(100%, 62em); margin: 0 auto; padding: 0 2rem 7rem; }
header.mast { position: relative; padding: 5rem 0 2.4rem; }
.kicker { font: 12px/1.6 var(--latin); letter-spacing: .22em;
  text-transform: uppercase; color: var(--faint); }
h1 { margin: 1rem 0 .5rem; font-size: clamp(1.7rem, 4vw, 2.5rem);
  line-height: 1.3; font-weight: 500; letter-spacing: .04em; }
.sub { margin: 0; color: var(--soft); font-size: .92rem; letter-spacing: .04em; }
.stats { display: flex; flex-wrap: wrap; gap: .2rem 1.4rem; margin-top: 1.1rem;
  font-size: .84rem; color: var(--soft); letter-spacing: .06em; }
.stats b { font-weight: 500; color: var(--accent); }
.theme-toggle {
  position: absolute; top: 4.6rem; right: 0; border: 1px solid var(--hair);
  background: transparent; color: var(--soft); border-radius: 999px;
  padding: .38rem .85rem; font: 13px/1.4 var(--latin); letter-spacing: .08em;
  cursor: pointer;
}
.theme-toggle:hover, .theme-toggle:focus-visible {
  color: var(--accent); border-color: var(--accent); outline: none;
}
.portal-section { margin-top: 2.2rem; }
.controls { display: flex; flex-wrap: wrap; align-items: center; gap: .7rem 1rem;
  margin-top: 1.4rem; }
.search-wrap { flex: 1 1 18rem; min-width: 12rem; }
input[type="search"], select {
  width: 100%; border: 1px solid var(--hair); border-radius: 0;
  background: transparent; color: var(--ink); padding: .55rem .7rem;
  font: 15px/1.5 var(--serif); letter-spacing: .02em;
}
select { width: auto; min-width: 8.2rem; cursor: pointer; }
input[type="search"]:focus, select:focus {
  border-color: var(--accent); outline: none;
}
input[type="search"]::placeholder { color: var(--faint); }
.pills { display: flex; flex-wrap: wrap; gap: .45rem; margin-top: 1.2rem; }
.pill {
  display: inline-flex; align-items: baseline; gap: .4rem;
  border: 1px solid var(--hair); background: transparent; color: var(--soft);
  padding: .38rem .78rem; border-radius: 999px; cursor: pointer;
  font: 14px/1.45 var(--serif); letter-spacing: .03em;
}
.pill:hover, .pill:focus-visible { color: var(--accent);
  border-color: var(--accent); outline: none; }
.pill.is-active { color: var(--ink); border-color: var(--accent);
  background: var(--wash); }
.pill-count { font: 11px/1 var(--latin); color: var(--faint);
  letter-spacing: .04em; }
.pill.is-active .pill-count { color: var(--accent); }
.project-nav { margin-top: 2rem; }
.project-callout {
  margin: 0 0 1.2rem; padding: 1.15rem 1.3rem 1.05rem;
  background: var(--wash); border-left: 3px solid var(--accent);
}
.project-callout h2 { margin: 0 0 .35rem; font-size: 1.05rem;
  font-weight: 500; letter-spacing: .06em; }
.project-callout p { margin: 0 0 .75rem; color: var(--soft);
  font-size: .88rem; }
.project-link {
  display: inline-block; padding: .46rem .9rem; border: 1px solid var(--accent);
  color: var(--accent); text-decoration: none; font-size: .86rem;
  letter-spacing: .04em;
}
.project-link:hover, .project-link:focus-visible {
  background: var(--accent); color: var(--bg);
}
.route-note { margin: .65rem 0 0 !important; font: 11px/1.5 var(--mono);
  color: var(--faint); letter-spacing: 0; }
.library-head { display: flex; align-items: baseline;
  justify-content: space-between; gap: 1rem; margin: 2.7rem 0 1rem;
  padding-top: 1.1rem; border-top: 1px solid var(--hair); }
.library-head h2 { margin: 0; font-size: 1.05rem; font-weight: 500;
  letter-spacing: .08em; }
.library-head .hint { font-size: .78rem; color: var(--faint);
  letter-spacing: .04em; }
.library { list-style: none; margin: 0; padding: 0; }
.work-card { border-bottom: 1px solid var(--hair); }
.work-card:first-child { border-top: 1px solid var(--hair); }
.card-link { display: block; padding: 1.15rem .25rem 1.05rem;
  text-decoration: none; color: inherit; }
.card-link:hover, .card-link:focus-visible { color: var(--ink); }
.card-link:hover .work-title, .card-link:focus-visible .work-title {
  color: var(--accent);
}
.work-meta { display: flex; flex-wrap: wrap; align-items: baseline;
  gap: .35rem .7rem; font: 12px/1.6 var(--latin); letter-spacing: .1em;
  color: var(--faint); }
.work-author { color: var(--soft); letter-spacing: .06em; }
.work-title { margin: .4rem 0 .15rem; font-size: 1.15rem; font-weight: 500;
  line-height: 1.55; letter-spacing: .035em; transition: color .15s ease; }
.work-title-en { margin: 0; color: var(--soft); font: 14px/1.6 var(--latin);
  letter-spacing: .01em; }
.work-footer { display: flex; flex-wrap: wrap; align-items: center;
  gap: .4rem .65rem; margin-top: .65rem; }
.tag { font-size: .75rem; line-height: 1.6; color: var(--mine);
  border: 1px solid var(--hair); padding: .08rem .5rem; border-radius: 999px;
}
.tag-other { color: var(--soft); }
.badge { font-size: .72rem; line-height: 1.6; color: var(--soft);
  letter-spacing: .04em; }
.badge b { font: 500 .78rem var(--latin); color: var(--accent); }
.work-key { margin-left: auto; font: 11px/1.6 var(--mono); color: var(--faint);
  letter-spacing: 0; }
.empty-state { padding: 3.5rem 0; color: var(--faint); text-align: center;
  letter-spacing: .08em; }
footer { margin-top: 4.5rem; padding-top: 1.1rem; border-top: 1px solid var(--hair);
  font-size: .78rem; color: var(--faint); letter-spacing: .04em; }
@media (max-width: 700px) {
  body { font-size: 16px; }
  .page { padding: 0 1.15rem 5rem; }
  header.mast { padding-top: 4rem; }
  .theme-toggle { top: 3.2rem; }
  .work-key { margin-left: 0; }
}
"""

PORTAL_JS = r"""
(function () {
  "use strict";
  var root = document.documentElement;
  var toggle = document.getElementById("theme-toggle");
  function applyTheme(theme) {
    root.dataset.theme = theme;
    if (toggle) {
      toggle.textContent = theme === "dark" ? "☀ 浅色" : "☾ 深色";
      toggle.setAttribute("aria-pressed", theme === "dark" ? "true" : "false");
    }
    try { localStorage.setItem("phil-reader-theme", theme); } catch (e) {}
  }
  var savedTheme = null;
  try { savedTheme = localStorage.getItem("phil-reader-theme"); } catch (e) {}
  if (savedTheme !== "light" && savedTheme !== "dark") {
    savedTheme = (window.matchMedia &&
      window.matchMedia("(prefers-color-scheme: dark)").matches) ? "dark" : "light";
  }
  applyTheme(savedTheme);
  if (toggle) {
    toggle.addEventListener("click", function () {
      applyTheme(root.dataset.theme === "dark" ? "light" : "dark");
    });
  }

  var list = document.getElementById("library-list");
  var cards = list ? Array.prototype.slice.call(list.querySelectorAll(".work-card")) : [];
  var pills = Array.prototype.slice.call(document.querySelectorAll("[data-project]"));
  var navCards = Array.prototype.slice.call(document.querySelectorAll("[data-nav-project]"));
  var nav = document.getElementById("project-nav");
  var search = document.getElementById("search");
  var sort = document.getElementById("sort");
  var empty = document.getElementById("empty-state");
  var validProjects = {};
  pills.forEach(function (pill) { validProjects[pill.dataset.project] = true; });

  function readProject() {
    var raw = location.hash.replace(/^#/, "");
    var params = new URLSearchParams(raw);
    var project = params.get("project") || "all";
    return validProjects[project] ? project : "all";
  }
  function rememberProject(project) {
    var suffix = project === "all" ? "" : "#project=" + encodeURIComponent(project);
    if (history.replaceState) {
      history.replaceState(null, "", location.pathname + location.search + suffix);
    } else {
      location.hash = suffix;
    }
  }
  function cardMatches(card, project, query) {
    var projects = (card.dataset.projects || "").split(/\s+/).filter(Boolean);
    if (project === "other") {
      if (projects.length) return false;
    } else if (project !== "all" && projects.indexOf(project) === -1) {
      return false;
    }
    if (!query) return true;
    var haystack = card.dataset.search || "";
    return query.split(/\s+/).every(function (token) {
      return haystack.indexOf(token) !== -1;
    });
  }
  function sortCards(visible) {
    var mode = sort ? sort.value : "year";
    visible.sort(function (a, b) {
      if (mode === "author") {
        return (a.dataset.author || "").localeCompare(b.dataset.author || "", "zh-Hans-CN");
      }
      if (mode === "notes") {
        return Number(b.dataset.notes || 0) - Number(a.dataset.notes || 0)
          || Number(b.dataset.year || 0) - Number(a.dataset.year || 0);
      }
      if (mode === "title") {
        return (a.dataset.title || "").localeCompare(b.dataset.title || "", "zh-Hans-CN");
      }
      return Number(b.dataset.year || 0) - Number(a.dataset.year || 0);
    });
    visible.forEach(function (card) { list.appendChild(card); });
  }
  function apply(project, updateHash) {
    if (updateHash) rememberProject(project);
    pills.forEach(function (pill) {
      var active = pill.dataset.project === project;
      pill.classList.toggle("is-active", active);
      pill.setAttribute("aria-pressed", active ? "true" : "false");
    });
    var query = search ? search.value.trim().toLowerCase() : "";
    var visible = [];
    cards.forEach(function (card) {
      var show = cardMatches(card, project, query);
      card.hidden = !show;
      if (show) visible.push(card);
    });
    sortCards(visible);
    var shownNav = false;
    navCards.forEach(function (card) {
      var show = project !== "all" && card.dataset.navProject === project;
      card.hidden = !show;
      if (show) shownNav = true;
    });
    if (nav) nav.hidden = !shownNav;
    if (empty) empty.hidden = visible.length !== 0;
  }
  pills.forEach(function (pill) {
    pill.addEventListener("click", function () {
      apply(pill.dataset.project, true);
    });
  });
  if (search) search.addEventListener("input", function () {
    apply(readProject(), false);
  });
  if (sort) sort.addEventListener("change", function () {
    apply(readProject(), false);
  });
  window.addEventListener("hashchange", function () {
    apply(readProject(), false);
  });
  apply(readProject(), false);
})();
"""


def _portal_document_html(doc: dict) -> str:
    def esc(value) -> str:
        return html_escape(str(value), quote=True)

    title_primary = doc["title_zh"] or doc["title"]
    title_secondary = doc["title"] if doc["title_zh"] else ""
    authors = []
    if doc["author_zh"]:
        authors.append(doc["author_zh"])
    if doc["author"] and doc["author"] != doc["author_zh"]:
        authors.append(doc["author"])
    author_text = " / ".join(authors) if authors else "Author unknown"
    tags = []
    if doc["projects"]:
        for topic in doc["projects"]:
            tags.append(f'<span class="tag">{esc(topic)}</span>')
    else:
        tags.append('<span class="tag tag-other">其他 / 共享库</span>')
    badges = [
        f'<span class="badge badge-notes">批注 <b>{doc["notes"]}</b></span>'
    ]
    if doc["figures"]:
        badges.append(
            f'<span class="badge badge-figures">插图 <b>{doc["figures"]}</b></span>')
    if doc["has_analysis"]:
        badges.append('<span class="badge badge-analysis">分析</span>')
    search_text = " ".join(str(part) for part in (
        doc["title"], doc["title_zh"], doc["author"], doc["author_zh"],
        doc["year"], doc["key"], doc["stem"], " ".join(doc["projects"]),
    )).lower()
    project_attr = " ".join(doc["projects"])
    return (
        f'<li class="work-card" data-stem="{esc(doc["stem"])}" '
        f'data-projects="{esc(project_attr)}" '
        f'data-title="{esc(title_primary)}" '
        f'data-author="{esc(author_text)}" '
        f'data-year="{esc(doc["year"])}" '
        f'data-notes="{doc["notes"]}" '
        f'data-key="{esc(doc["key"])}" '
        f'data-search="{esc(search_text)}">'
        f'<a class="card-link" href="/{esc(doc["stem"])}/">'
        f'<div class="work-meta"><span class="work-author">{esc(author_text)}</span>'
        f'<span class="work-year">{esc(doc["year"] or "n.d.")}</span>'
        f'<span class="work-key">{esc(doc["key"])}</span></div>'
        f'<h2 class="work-title">{esc(title_primary)}</h2>'
        + (f'<p class="work-title-en">{esc(title_secondary)}</p>'
           if title_secondary else "")
        + f'<div class="work-footer">{"".join(tags)}{"".join(badges)}</div>'
        f'</a></li>'
    )


def _portal_nav_html(project: dict) -> str:
    topic = html_escape(project["topic"], quote=True)
    href = html_escape(project["reading_href"], quote=True)
    route = html_escape(project["reading_route"], quote=True)
    label = (f"项目按思路阅读导航 ({project['reading_href']})")
    return (
        f'<div class="project-callout" data-nav-project="{topic}" hidden>'
        f'<div class="kicker">Project Reading Guide</div>'
        f'<h2>{topic} · 项目专属阅读导航</h2>'
        f'<p>该项目已配置按思路排布的阅读导航页，可作为论文阅读路线的入口。</p>'
        f'<a class="project-link" href="{href}" title="{html_escape(label, quote=True)}">'
        f'项目按思路阅读导航 → {href}</a>'
        f'<p class="route-note">内部路由 · {route}</p>'
        f'</div>'
    )


def render_portal(snapshot: dict) -> str:
    """Return the self-contained portal HTML document."""
    esc = lambda value: html_escape(str(value), quote=True)  # noqa: E731
    documents = snapshot["documents"]
    project_options = snapshot["projects"]
    pills = [
        f'<button class="pill is-active" type="button" data-project="all" '
        f'aria-pressed="true">全部文献 '
        f'<span class="pill-count">{snapshot["total_documents"]}</span></button>'
    ]
    for project in project_options:
        topic = project["topic"]
        pills.append(
            f'<button class="pill" type="button" data-project="{esc(topic)}" '
            f'aria-pressed="false">{esc(topic)} '
            f'<span class="pill-count">{project["count"]}</span></button>')
    if snapshot["other_count"]:
        pills.append(
            f'<button class="pill" type="button" data-project="other" '
            f'aria-pressed="false">其他 / 共享库 '
            f'<span class="pill-count">{snapshot["other_count"]}</span></button>')
    nav_html = "".join(
        _portal_nav_html(project) for project in project_options
        if project["has_reading"])
    cards_html = "".join(_portal_document_html(doc) for doc in documents)
    empty_hidden = "" if not documents else " hidden"
    return (
        "<!doctype html>\n"
        '<html lang="zh-CN">\n<head>\n<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f"<title>{esc(PORTAL_TITLE)}</title>\n"
        '<script>try{var t=localStorage.getItem("phil-reader-theme");'
        'if(t!=="light"&&t!=="dark"){t=(window.matchMedia&&'
        'window.matchMedia("(prefers-color-scheme: dark)").matches)?'
        '"dark":"light";}document.documentElement.dataset.theme=t;}'
        'catch(e){}</script>\n'
        f"<style>{PORTAL_CSS}</style>\n</head>\n<body>\n"
        '<main class="page">\n'
        '<header class="mast">\n'
        '<button id="theme-toggle" class="theme-toggle" type="button" '
        'aria-label="切换浅色/深色主题">☾ 深色</button>\n'
        '<div class="kicker">Library Portal · Philosophical Writing</div>\n'
        f"<h1>{esc(PORTAL_TITLE)}</h1>\n"
        '<p class="sub">极简衬线书架 · 按项目切换 · 批注自动保存</p>\n'
        '<div class="stats">'
        f'<span>文献 <b id="stat-documents">{snapshot["total_documents"]}</b> 篇</span>'
        f'<span>批注 <b id="stat-notes">{snapshot["total_notes"]}</b> 条</span>'
        f'<span>项目 <b id="stat-projects">{len(project_options)}</b> 个</span>'
        '</div>\n</header>\n'
        '<section class="portal-section" aria-label="图书馆书架">\n'
        '<div class="controls">'
        '<div class="search-wrap"><input id="search" type="search" '
        'placeholder="搜索标题、作者、年份或 KEY" '
        'aria-label="搜索标题、作者、年份或 KEY"></div>'
        '<select id="sort" aria-label="排序方式">'
        '<option value="year">按年份（新→旧）</option>'
        '<option value="author">按作者</option>'
        '<option value="notes">按批注数</option>'
        '<option value="title">按标题</option>'
        '</select></div>\n'
        f'<div class="pills" role="group" aria-label="项目筛选">{"".join(pills)}</div>\n'
        f'<section id="project-nav" class="project-nav" hidden>{nav_html}</section>\n'
        '<div class="library-head"><h2>文献列表</h2>'
        '<span class="hint">点击卡片进入双语阅读页；URL #project=… 会记住项目筛选</span>'
        '</div>\n'
        f'<ul id="library-list" class="library">{cards_html}</ul>\n'
        f'<p id="empty-state" class="empty-state"{empty_hidden}>'
        '没有匹配的文献，请更换项目或搜索词。</p>\n'
        '</section>\n'
        '<footer>本地阅读服务 · 根目录自动扫描 · 批注写入 user-notes.json</footer>\n'
        '</main>\n'
        f"<script>{PORTAL_JS}</script>\n"
        "</body>\n</html>\n"
    )


# ---------------------------------------------------------------------------
# HTTP server
# ---------------------------------------------------------------------------

class ReaderSession:
    """One served reader: its page, notes file, and rebuild lock."""

    def __init__(self, stem: str, out_path: Path, notes_path: Path,
                 build_lock: threading.Lock | None = None):
        self.stem = stem
        self.out_path = out_path
        self.notes_path = notes_path
        self.build_lock = build_lock or threading.Lock()


class ReaderServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address, root: Path, stem: str, reader_build, out_path: Path,
                 notes_path: Path, sessions: dict[str, ReaderSession] | None = None,
                 *, dynamic: bool = False):
        super().__init__(address, ReaderHandler)
        self.root = root
        self.stem = stem
        self.reader_build = reader_build
        self.out_path = out_path
        self.notes_path = notes_path
        self.build_lock = threading.Lock()
        self.sessions = sessions or {
            stem: ReaderSession(stem, out_path, notes_path, self.build_lock)
        }
        self.dynamic = dynamic
        self.sessions_lock = threading.Lock()

    def session_for(self, stem: str) -> ReaderSession | None:
        """Return the session for ``stem``; in dynamic mode discover it on disk."""
        with self.sessions_lock:
            session = self.sessions.get(stem)
            if session is not None:
                return session
            if not self.dynamic or validate_stem(stem) is not None:
                return None
            reader_dir = self.root / "Private/Bibliography/Reader" / stem
            if not reader_dir.is_dir():
                return None
            session = ReaderSession(stem, reader_dir / "reader.html",
                                    reader_dir / "user-notes.json")
            self.sessions[stem] = session
            return session

    def refresh_all(self) -> None:
        """Pick up new Reader directories while running with ``--all``."""
        if not self.dynamic:
            return
        reader_root = self.root / "Private/Bibliography/Reader"
        try:
            entries = list(reader_root.iterdir()) if reader_root.is_dir() else []
        except OSError:
            return
        for entry in sorted(entries, key=lambda item: item.name):
            if entry.is_dir() and validate_stem(entry.name) is None:
                self.session_for(entry.name)

    def known_stems(self) -> list[str]:
        self.refresh_all()
        with self.sessions_lock:
            return sorted(self.sessions)

    def sole_session(self) -> ReaderSession | None:
        with self.sessions_lock:
            return next(iter(self.sessions.values())) if len(self.sessions) == 1 else None

    def lookup(self, path: str) -> tuple[str | None, ReaderSession | None]:
        """Resolve a URL path to (kind, session); kind is page, notes, or index."""
        parts = [part for part in path.split("/") if part]
        if not parts:
            return ("index", None)
        if parts == ["api", "notes"]:
            sole = self.sole_session()
            return ("notes", sole) if sole is not None else (None, None)
        session = self.session_for(parts[0])
        if session is None:
            return (None, None)
        rest = parts[1:]
        if not rest:
            return ("page", session)
        if rest == ["reader.html"]:
            # Convenience alias: the page is the generated reader.html file.
            return ("page", session)
        if rest == ["api", "notes"]:
            return ("notes", session)
        return (None, None)

    def asset_lookup(
        self, path: str
    ) -> tuple[ReaderSession | None, str | None] | None:
        """Resolve an assets URL; ``None`` means it is not an asset route."""
        parts = [part for part in path.split("/") if part]
        if len(parts) == 2 and parts[0] == "assets":
            sole = self.sole_session()
            return (sole, unquote(parts[1]))
        if len(parts) == 3 and parts[1] == "assets":
            session = self.session_for(parts[0])
            return (session, unquote(parts[2]))
        return None


class ReaderHandler(BaseHTTPRequestHandler):
    server_version = "PhilReader/1.1"
    protocol_version = "HTTP/1.1"

    # -- responses ---------------------------------------------------------
    def _send(self, code: int, body: bytes = b"",
              content_type: str = "application/json; charset=utf-8",
              close: bool = False,
              cache_control: str = "no-store") -> None:
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache_control)
        if close:
            self.send_header("Connection", "close")
            self.close_connection = True
        self.end_headers()
        if body:
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

    def _json(self, code: int, obj, close: bool = False) -> None:
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self._send(code, body, "application/json; charset=utf-8", close=close)

    # -- guards ------------------------------------------------------------
    def _host_ok(self) -> bool:
        port = self.server.server_port
        return self.headers.get("Host", "") in (f"127.0.0.1:{port}",
                                                f"localhost:{port}")

    def _origin_ok(self) -> bool:
        origin = self.headers.get("Origin")
        if origin is None:
            return True
        port = self.server.server_port
        return origin in (f"http://127.0.0.1:{port}",
                          f"http://localhost:{port}")

    def log_message(self, fmt: str, *args) -> None:  # quiet by default
        pass

    def _content_length(self) -> int | None:
        raw = self.headers.get("Content-Length")
        try:
            length = int(raw) if raw is not None else -1
        except ValueError:
            return None
        return length if length >= 0 else None

    def _drain(self, length: int | None) -> None:
        """Read and discard a request body so closing the socket is graceful."""
        if not length or length <= 0:
            return
        remaining = min(length, 8 * 1024 * 1024)
        while remaining > 0:
            chunk = self.rfile.read(min(remaining, 65536))
            if not chunk:
                break
            remaining -= len(chunk)

    # -- methods -----------------------------------------------------------
    def do_GET(self) -> None:
        if not self._host_ok():
            return self._json(403, {"error": "unexpected Host header"})
        path = urlsplit(self.path).path
        if path == "/projects" or path.startswith("/projects/"):
            return self._serve_project(path)
        if path.startswith("/vendor/katex"):
            return self._serve_katex(path)
        asset = self.server.asset_lookup(path)
        if asset is not None:
            session, filename = asset
            if session is None or filename is None:
                return self._json(404, {"error": "not found"})
            return self._serve_asset(session, filename)
        kind, session = self.server.lookup(path)
        if kind == "notes" and session is not None:
            notes = session.notes_path
            return self._json(200, {"etag": etag_of(notes),
                                    "items": load_items(notes, self.server.reader_build)})
        if kind == "index":
            return self._serve_index()
        if kind == "page" and session is not None:
            if path == f"/{session.stem}":
                return self._redirect(f"/{session.stem}/")
            return self._serve_page(session)
        return self._json(404, {"error": "not found"})

    def _redirect(self, location: str) -> None:
        self.send_response(302)
        self.send_header("Location", location)
        self.send_header("Content-Length", "0")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()

    def _serve_index(self) -> None:
        snapshot = portal_snapshot(self.server.root, self.server.reader_build,
                                   self.server.known_stems())
        body = render_portal(snapshot).encode("utf-8")
        self._send(200, body, "text/html; charset=utf-8")

    def do_OPTIONS(self) -> None:
        if not self._host_ok():
            return self._json(403, {"error": "unexpected Host header"})
        self._json(405, {"error": "method not allowed"})

    def do_PUT(self) -> None:
        if not self._host_ok():
            return self._json(403, {"error": "unexpected Host header"}, close=True)
        length = self._content_length()
        if not self._origin_ok():
            self._drain(length)
            return self._json(403, {"error": "unexpected Origin header"}, close=True)
        kind, session = self.server.lookup(urlsplit(self.path).path)
        if kind != "notes" or session is None:
            self._drain(length)
            return self._json(404, {"error": "not found"}, close=True)
        if self.headers.get(READER_HEADER) != "1":
            self._drain(length)
            return self._json(403, {"error": f"missing {READER_HEADER} header"}, close=True)
        content_type = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if content_type != "application/json":
            self._drain(length)
            return self._json(415, {"error": "Content-Type must be application/json"}, close=True)
        if length is None:
            return self._json(411, {"error": "Content-Length required"}, close=True)
        if length > MAX_BODY:
            self._drain(length)
            return self._json(413, {"error": "body too large"}, close=True)

        body = self.rfile.read(length)
        if len(body) != length:
            return self._json(400, {"error": "incomplete body"}, close=True)
        try:
            payload = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return self._json(400, {"error": "invalid JSON"})
        items = payload.get("items") if isinstance(payload, dict) else None
        error = validate_items(items)
        if error:
            return self._json(400, {"error": error})

        notes = session.notes_path
        current = etag_of(notes)
        if_match = self.headers.get("If-Match")
        if if_match is None:
            return self._json(428, {"error": "If-Match required"})
        if if_match != current:
            return self._json(409, {"etag": current,
                                    "items": load_items(notes, self.server.reader_build)})

        source = payload.get("source")
        if not isinstance(source, str) or not source:
            source = session.stem
        try:
            new_etag = store_items(notes, items, source)
        except OSError as exc:
            return self._json(500, {"error": f"cannot write notes: {exc}"})

        print(f"PUT /api/notes {len(items)} items -> {new_etag[:12]}", file=sys.stderr)
        self._json(200, {"etag": new_etag})

    # -- project reading pages --------------------------------------------
    def _serve_project(self, raw_path: str) -> None:
        decoded = unquote(raw_path)
        if "\x00" in decoded or "\\" in decoded or ":" in decoded:
            return self._json(404, {"error": "not found"})
        parts = [part for part in decoded.split("/") if part]
        if len(parts) < 3 or parts[0] != "projects":
            return self._json(404, {"error": "not found"})
        if any(part in (".", "..") for part in parts):
            return self._json(404, {"error": "not found"})
        topic = parts[1]
        if validate_stem(topic) is not None:
            return self._json(404, {"error": "not found"})
        projects_root = (self.server.root / "Private/Projects").resolve()
        project_dir = (projects_root / topic).resolve()
        try:
            project_dir.relative_to(projects_root)
        except ValueError:
            return self._json(404, {"error": "not found"})
        if project_dir.parent != projects_root or not project_dir.is_dir():
            return self._json(404, {"error": "not found"})
        if parts[2] == "reading":
            if len(parts) == 3 and not decoded.endswith("/"):
                return self._redirect(f"/projects/{topic}/reading/")
            reading_dir = (project_dir / "reading").resolve()
            try:
                reading_dir.relative_to(project_dir)
            except ValueError:
                return self._json(404, {"error": "not found"})
            if not reading_dir.is_dir():
                return self._json(404, {"error": "not found"})
            rel_parts = parts[3:]
            if rel_parts:
                target = (reading_dir.joinpath(*rel_parts)).resolve()
            else:
                target = (reading_dir / "index.html").resolve()
            try:
                target.relative_to(reading_dir)
            except ValueError:
                return self._json(404, {"error": "not found"})
            if target.is_dir():
                target = (target / "index.html").resolve()
                try:
                    target.relative_to(reading_dir)
                except ValueError:
                    return self._json(404, {"error": "not found"})
            content_type = PROJECT_READING_MIME.get(target.suffix.lower())
            if content_type is None or not target.is_file():
                return self._json(404, {"error": "not found"})
            return self._serve_project_file(target, content_type,
                                            rewrite_html=target.suffix.lower() == ".html")
        if len(parts) == 3 and parts[2].lower().endswith(".md"):
            target = (project_dir / parts[2]).resolve()
            if target.parent != project_dir or not target.is_file():
                return self._json(404, {"error": "not found"})
            return self._serve_project_file(target, "text/plain; charset=utf-8")
        return self._json(404, {"error": "not found"})

    def _serve_project_file(self, target: Path, content_type: str,
                            rewrite_html: bool = False) -> None:
        try:
            body = target.read_bytes()
        except OSError:
            return self._json(404, {"error": "not found"})
        if rewrite_html:
            text = body.decode("utf-8", errors="replace")
            body = rewrite_legacy_origins(text, self.server.server_port).encode("utf-8")
        self._send(200, body, content_type)

    # -- vendored KaTeX ----------------------------------------------------
    def _serve_katex(self, raw_path: str) -> None:
        """Serve only the local KaTeX files under /vendor/katex/ (read-only)."""
        decoded = unquote(raw_path)
        if (
            not decoded.startswith(KATEX_ROUTE)
            or "\x00" in decoded
            or "\\" in decoded
            or ":" in decoded
        ):
            return self._json(404, {"error": "not found"})
        subpath = decoded[len(KATEX_ROUTE):]
        parts = subpath.split("/")
        if not subpath or any(part in ("", ".", "..") for part in parts):
            return self._json(404, {"error": "not found"})
        content_type = KATEX_MIME.get(Path(subpath).suffix.lower())
        if content_type is None:
            return self._json(404, {"error": "not found"})
        katex_dir = (self.server.root / KATEX_REL).resolve()
        target = (katex_dir.joinpath(*parts)).resolve()
        if katex_dir not in target.parents or not target.is_file():
            return self._json(404, {"error": "not found"})
        try:
            body = target.read_bytes()
        except OSError:
            return self._json(404, {"error": "not found"})
        return self._send(200, body, content_type,
                          cache_control=KATEX_CACHE_CONTROL)

    # -- assets ------------------------------------------------------------
    def _serve_asset(self, session: ReaderSession, filename: str) -> None:
        if (
            not filename
            or filename in (".", "..")
            or "/" in filename
            or "\\" in filename
            or "\x00" in filename
        ):
            return self._json(404, {"error": "not found"})
        assets_dir = (session.out_path.parent / "assets").resolve()
        target = (assets_dir / filename).resolve()
        if assets_dir not in target.parents:
            return self._json(404, {"error": "not found"})
        content_type = ASSET_MIME.get(target.suffix.lower())
        if content_type is None or not target.is_file():
            return self._json(404, {"error": "not found"})
        try:
            body = target.read_bytes()
        except OSError:
            return self._json(404, {"error": "not found"})
        self._send(200, body, content_type)

    # -- page --------------------------------------------------------------
    def _serve_page(self, session: ReaderSession) -> None:
        server = self.server
        try:
            with session.build_lock:
                report, html = server.reader_build.build(server.root, session.stem,
                                                         session.out_path)
                if html is None:
                    raise RuntimeError("; ".join(report.get("errors") or ["build failed"]))
                session.out_path.write_text(html, encoding="utf-8")
            body = html.encode("utf-8")
        except Exception as exc:  # noqa: BLE001 - fall back to the last build
            print(f"reader rebuild failed: {exc}", file=sys.stderr)
            try:
                body = session.out_path.read_bytes()
            except OSError:
                return self._json(500, {"error": "no reader page available"})
        self._send(200, body, "text/html; charset=utf-8")


# ---------------------------------------------------------------------------
# Command
# ---------------------------------------------------------------------------

DEFAULT_PORT_START = 8411
DEFAULT_PORT_TRIES = 10


def port_in_use(port: int) -> bool:
    """Whether a local server already answers on ``port``.

    Windows honours SO_REUSEADDR by letting a second server bind a port that
    is already listening, so ``make(port)`` alone cannot detect a live reader
    on 8411; probe with a connection first.
    """
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.settimeout(0.2)
        return probe.connect_ex(("127.0.0.1", port)) == 0


def open_server(forced_port: int | None, make, ports=None):
    """Bind through ``make(port)``; a forced port is exact, else try each candidate."""
    if forced_port is not None:
        if port_in_use(forced_port):
            raise OSError(f"port {forced_port} is already in use")
        return make(forced_port)
    candidates = list(ports if ports is not None else
                      range(DEFAULT_PORT_START, DEFAULT_PORT_START + DEFAULT_PORT_TRIES))
    last_error: OSError | None = None
    for port in candidates:
        if port_in_use(port):
            last_error = OSError(f"port {port} is already in use")
            continue
        try:
            return make(port)
        except OSError as exc:
            last_error = exc
    raise OSError(f"no free port among {candidates[0]}-{candidates[-1]}: {last_error}")


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass

    parser = argparse.ArgumentParser(
        description="Serve reader pages and save annotations to user-notes.json.")
    parser.add_argument("stems", nargs="*",
                        help="bibliography stem(s), e.g. Author_2018_Title")
    parser.add_argument("--all", action="store_true",
                        help="serve every directory under Private/Bibliography/Reader")
    parser.add_argument("--root", type=Path, help="repository root")
    parser.add_argument("--port", type=int, default=None,
                        help="port to bind (default: first free of 8411-8420)")
    parser.add_argument("--no-browser", action="store_true",
                        help="do not open the page in a browser")
    args = parser.parse_args(argv)

    reader_build = load_reader_build()
    root = (args.root or reader_build.find_root(SCRIPT_DIR) or Path.cwd()).resolve()
    reader_root = root / "Private/Bibliography/Reader"
    if args.all:
        stems = sorted(path.name for path in reader_root.iterdir() if path.is_dir()) \
            if reader_root.is_dir() else []
        stems = [stem for stem in stems if validate_stem(stem) is None]
    else:
        stems = args.stems
    if not stems:
        print("no reader stems: pass one or more STEM arguments, or --all",
              file=sys.stderr)
        return 2

    sessions: dict[str, ReaderSession] = {}
    for stem in stems:
        error = validate_stem(stem)
        if error:
            print(f"invalid stem {stem!r}: {error}", file=sys.stderr)
            return 2
        reader_dir = reader_root / stem
        if not reader_dir.is_dir():
            print(f"reader directory not found: {reader_dir}", file=sys.stderr)
            return 2
        sessions[stem] = ReaderSession(stem, reader_dir / "reader.html",
                                       reader_dir / "user-notes.json")

    first = next(iter(sessions.values()))
    make = lambda port: ReaderServer(("127.0.0.1", port), root, first.stem, reader_build,
                                     first.out_path, first.notes_path,
                                     sessions=sessions, dynamic=args.all)
    try:
        server = open_server(args.port, make)
    except OSError as exc:
        print(f"cannot bind server: {exc}", file=sys.stderr)
        return 1

    url = f"http://127.0.0.1:{server.server_port}/"
    print(f"reader: {url}", flush=True)
    if len(sessions) > 1:
        for stem in sorted(sessions):
            print(f"  {url}{stem}/", flush=True)
    if not args.no_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
