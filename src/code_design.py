# SPDX-License-Identifier: AGPL-3.0-or-later
"""`code-ide` P32: the Code page's Design tab, the server's half.

The canvas is the editor's own text, marked with where each element starts
(`static/js/codeDesignModel.js` `canvasHtml`), drawn in a sandboxed frame. The
frame fetches nothing (`core/middleware.py`, the same policy as the Design
window's preview, `Law 16`), so its local stylesheets, scripts and small
images are read from the project here and put inline, as `design_files`
does for a design. The page is kept briefly under a token for its owner and
served once the frame asks for it; the bridge script below is the only thing
added, and the only way the frame talks to the window.
"""
from __future__ import annotations

import base64
import mimetypes
import posixpath
import re
import secrets
import time
from typing import Awaitable, Callable, Dict, List, Optional, Tuple

from src.design_files import INLINE_ASSET_MAX, _HREF, _IMG, _LINK, _SCRIPT

#: How long a drawn page is kept for its frame to load, and how many at once.
KEEP_SECONDS = 600
KEEP_MOST = 64
#: What one page may bring in from the project.
REFS_MOST = 40
REFS_BYTES = 8_000_000

_kept: Dict[str, Tuple[str, float, str]] = {}   # token -> (owner, at, html)


def resolve(base_dir: str, ref: str) -> Optional[str]:
    """A local reference in a page at `base_dir` (project-relative), as a
    project-relative path; None for a URL, a data: or fragment reference, or
    one that leaves the project."""
    ref = (ref or "").strip()
    if not ref or re.match(r"^[a-z][a-z0-9+.-]*:|^//|^#", ref, re.I):
        return None
    ref = ref.split("?", 1)[0].split("#", 1)[0]
    if not ref:
        return None
    p = posixpath.normpath(ref.lstrip("/") if ref.startswith("/") else posixpath.join(base_dir or ".", ref))
    if p.startswith("..") or p.startswith("/") or p == ".":
        return None
    return p


def local_refs(html: str, base_dir: str) -> List[str]:
    """Every stylesheet, script and image the page names in the project, once."""
    out: List[str] = []
    for m in _LINK.finditer(html):
        h = _HREF.search(m.group(0))
        if h:
            out.append(h.group(1))
    out += [m.group(2) for m in _SCRIPT.finditer(html)]
    out += [m.group(2) for m in _IMG.finditer(html)]
    seen: List[str] = []
    for ref in out:
        p = resolve(base_dir, ref)
        if p and p not in seen:
            seen.append(p)
    return seen[:REFS_MOST]


def inline(html: str, base_dir: str, files: Dict[str, bytes]) -> Tuple[str, List[str]]:
    """The page with the project files it names put inline; and what it named
    that is not there."""
    missing: List[str] = []

    def text(ref):
        p = resolve(base_dir, ref)
        if p is None:
            return None
        if p not in files:
            missing.append(p)
            return None
        return files[p].decode("utf-8", "replace")

    def link(m):
        h = _HREF.search(m.group(0))
        body = text(h.group(1)) if h else None
        return m.group(0) if body is None else f'<style data-from="{h.group(1)}">\n{body}\n</style>'

    def script(m):
        body = text(m.group(2))
        if body is None:
            return m.group(0)
        safe = body.replace("</script", "<\\/script")
        return f"<script{m.group(1)}{m.group(3)}>\n{safe}\n</script>"

    def img(m):
        p = resolve(base_dir, m.group(2))
        if p is None or p not in files or len(files[p]) > INLINE_ASSET_MAX:
            if p is not None and p not in files:
                missing.append(p)
            return m.group(0)
        mime = mimetypes.guess_type(p)[0] or "application/octet-stream"
        return f"{m.group(1)}data:{mime};base64,{base64.b64encode(files[p]).decode()}{m.group(3)}"

    html = _LINK.sub(link, html)
    html = _SCRIPT.sub(script, html)
    html = _IMG.sub(img, html)
    return html, sorted(set(missing))


# The frame's half. Runs in the sandboxed page: outlines what the pointer is
# over and what is selected, posts the element a click picks (by where it
# starts in the file, `data-pd`), answers where a drop at a point would land,
# and takes a fresh drawing of the page without reloading, so the scroll
# holds. It believes only its own parent window.
BRIDGE = """<script data-pantheon-design>(function () {
  var hover = mk('1px dashed Highlight'), sel = mk('2px solid Highlight'), guide = mk('');
  guide.style.background = 'Highlight'; guide.style.outline = 'none';
  var picking = true, chosen = '';
  function mk(line) {
    var b = document.createElement('div');
    b.setAttribute('data-pd-ui', '');
    b.style.cssText = 'position:fixed;pointer-events:none;z-index:2147483647;display:none;outline:' + line + ';outline-offset:-1px';
    document.documentElement.appendChild(b);
    return b;
  }
  function owner(el) {
    while (el && el.nodeType === 1) { if (el.hasAttribute('data-pd')) return el; el = el.parentElement; }
    return null;
  }
  function place(b, r) {
    if (!r) { b.style.display = 'none'; return; }
    b.style.display = 'block'; b.style.left = r.left + 'px'; b.style.top = r.top + 'px';
    b.style.width = Math.max(1, r.width) + 'px'; b.style.height = Math.max(1, r.height) + 'px';
  }
  // The row and column of a CSS grid (a XAML Grid drawn) under a point.
  function cellAt(t, x, y) {
    var cs = getComputedStyle(t), r = t.getBoundingClientRect();
    function index(list, gap, from, at) {
      var sizes = String(list).split(' ').map(parseFloat).filter(function (n) { return n >= 0; });
      var edge = from;
      for (var i = 0; i < sizes.length; i++) { edge += sizes[i]; if (at < edge + gap / 2) return i; edge += gap; }
      return Math.max(0, sizes.length - 1);
    }
    return { row: index(cs.gridTemplateRows, parseFloat(cs.rowGap) || 0, r.top + (parseFloat(cs.paddingTop) || 0), y),
             col: index(cs.gridTemplateColumns, parseFloat(cs.columnGap) || 0, r.left + (parseFloat(cs.paddingLeft) || 0), x) };
  }
  function byAt(at) { return at ? document.querySelector('[data-pd="' + String(at).replace(/[^0-9]/g, '') + '"]') : null; }
  function redraw() { var el = byAt(chosen); place(sel, el ? el.getBoundingClientRect() : null); }
  function post(m) { parent.postMessage(Object.assign({ pantheonDesign: 1 }, m), '*'); }
  addEventListener('mousemove', function (e) {
    if (!picking) return;
    var el = owner(e.target);
    place(hover, el ? el.getBoundingClientRect() : null);
  }, true);
  addEventListener('mouseleave', function () { place(hover, null); });
  function pick(el) {
    if (!el) return;
    chosen = el.getAttribute('data-pd'); redraw();
    post({ type: 'pick', at: +chosen, tag: el.tagName.toLowerCase() });
  }
  // Replacing the body between down and up can cost a XAML control its
  // click. Only bridge that gap for the same leaf at the same source offset.
  var press = null, replaced = false;
  function cancelPress() { press = null; }
  addEventListener('pointerdown', function (e) {
    if (!e.isTrusted) return;
    cancelPress(); replaced = false;
    if (!picking || !e.isPrimary || e.button !== 0) return;
    var el = owner(e.target);
    if (el && el.hasAttribute('data-pd-leaf') && el.closest('.xw-window')) {
      press = { id: e.pointerId, el: el };
    }
  }, true);
  addEventListener('pointercancel', cancelPress, true);
  addEventListener('dragstart', cancelPress, true);
  addEventListener('contextmenu', cancelPress, true);
  addEventListener('blur', cancelPress);
  addEventListener('pointerup', function (e) {
    if (!press || !e.isTrusted || press.id !== e.pointerId) return;
    var el = press.el;
    cancelPress();
    if (replaced && picking && e.button === 0 && owner(e.target) === el &&
        owner(document.elementFromPoint(e.clientX, e.clientY)) === el) pick(el);
  }, true);
  addEventListener('click', function (e) {
    if (!picking) return;
    e.preventDefault(); e.stopPropagation();
    // A browser may still deliver a click after the replacement. Keyboard
    // clicks have no press and always follow the ordinary path.
    if (!replaced || !e.detail || !e.isTrusted) pick(owner(e.target));
  }, true);
  addEventListener('submit', function (e) { e.preventDefault(); }, true);
  addEventListener('scroll', function () { redraw(); place(hover, null); }, true);
  addEventListener('resize', redraw);
  addEventListener('message', function (ev) {
    if (ev.source !== parent) return;
    var d = ev.data || {};
    if (d.type === 'show') {
      chosen = d.at == null ? '' : String(d.at); redraw();
      var el = byAt(chosen);
      if (el && d.scroll) el.scrollIntoView({ block: 'nearest', inline: 'nearest' });
    } else if (d.type === 'pick-mode') {
      picking = !!d.on; place(hover, null);
      if (!picking) cancelPress();
    } else if (d.type === 'draw' && typeof d.html === 'string') {
      var doc = new DOMParser().parseFromString(d.html, 'text/html');
      var x = scrollX, y = scrollY;
      document.head.innerHTML = doc.head.innerHTML;
      var keep = Array.prototype.slice.call(document.documentElement.querySelectorAll('[data-pd-ui]'));
      document.body.replaceWith(document.adoptNode(doc.body));
      if (press) {
        replaced = true;
        var next = byAt(press.el.getAttribute('data-pd'));
        if (next && next.closest('.xw-window') && next.isEqualNode(press.el)) press.el = next;
        else cancelPress();
      }
      keep.forEach(function (k) { document.documentElement.appendChild(k); });
      scrollTo(x, y); redraw();
      post({ type: 'drawn' });
    } else if (d.type === 'where') {
      var t = owner(document.elementFromPoint(d.x, d.y));
      if (!t || t === document.documentElement) { place(guide, null); post({ type: 'where', id: d.id, at: null }); return; }
      var r = t.getBoundingClientRect(), tag = t.tagName.toLowerCase();
      // `code-ide` P35: a XAML control that holds nothing more says so.
      var leaf = t.hasAttribute('data-pd-leaf') || /^(img|input|br|hr|video|audio|iframe|canvas|svg|textarea|select|button|a|h[1-6]|p|span|label|b|i|em|strong|small|li)$/.test(tag);
      var where = leaf ? (d.y < r.top + r.height / 2 ? 'before' : 'after')
        : (d.y < r.top + Math.min(12, r.height / 4) ? 'before' : d.y > r.bottom - Math.min(12, r.height / 4) ? 'after' : 'inside');
      if (tag === 'body' || tag === 'html') where = 'inside';
      var g = where === 'inside' ? { left: r.left, top: r.top, width: r.width, height: r.height }
        : { left: r.left, top: (where === 'before' ? r.top : r.bottom) - 1, width: r.width, height: 2 };
      if (where === 'inside') { guide.style.background = 'transparent'; guide.style.outline = '2px dashed Highlight'; }
      else { guide.style.background = 'Highlight'; guide.style.outline = 'none'; }
      place(guide, g);
      // `code-ide` P35: a drop inside a XAML Grid names the cell it lands in.
      var cell = where === 'inside' && t.hasAttribute('data-pd-grid') ? cellAt(t, d.x, d.y) : null;
      post({ type: 'where', id: d.id, at: +t.getAttribute('data-pd'), place: where, tag: tag, cell: cell });
    } else if (d.type === 'where-off') {
      place(guide, null);
    }
  });
  post({ type: 'ready' });
})();</script>"""


def with_bridge(html: str) -> str:
    """The page with the bridge added before </body> (or at its end)."""
    m = re.search(r"</body\s*>", html, re.I)
    return html[:m.start()] + BRIDGE + html[m.start():] if m else html + BRIDGE


def _prune(now: float) -> None:
    for t in [t for t, (_, at, _) in _kept.items() if now - at > KEEP_SECONDS]:
        _kept.pop(t, None)
    while len(_kept) > KEEP_MOST:
        _kept.pop(min(_kept, key=lambda t: _kept[t][1]), None)


async def draw(owner: str, path: str, html: str,
               read: Callable[[str], Awaitable[Optional[bytes]]]) -> Dict[str, object]:
    """Keep the page for the frame: the project files it names read with
    `read` (project-relative path to bytes, or None) and put inline, and the
    bridge added. `{token, page, missing}`: `page` is the same drawing without
    the bridge, which an open frame takes in place (`draw`), so its scroll
    holds while the person edits."""
    base_dir = posixpath.dirname(path or "")
    files: Dict[str, bytes] = {}
    total = 0
    for p in local_refs(html, base_dir):
        data = await read(p)
        if data is None:
            continue
        total += len(data)
        if total > REFS_BYTES:
            break
        files[p] = data
    page, missing = inline(html, base_dir, files)
    now = time.time()
    _prune(now)
    token = secrets.token_urlsafe(18)
    _kept[token] = (owner, now, with_bridge(page))
    return {"token": token, "page": page, "missing": missing}


def kept(owner: str, token: str) -> Optional[str]:
    """The page kept under `token` for `owner`, or None."""
    got = _kept.get(token or "")
    if not got or got[0] != owner or time.time() - got[1] > KEEP_SECONDS:
        return None
    return got[2]


# ── a project's Tailwind config, for the panel's colours and sizes ──

TAILWIND_NAMES = ("tailwind.config.js", "tailwind.config.cjs", "tailwind.config.mjs", "tailwind.config.ts")
TAILWIND_BYTES = 200_000
TAILWIND_SECONDS = 60
_tailwind: Dict[Tuple[str, str], Tuple[float, str]] = {}


async def tailwind(owner: str, project: str, read: Callable[[str], Awaitable[Optional[bytes]]]) -> str:
    """The text of the project's Tailwind config at its root, or "": read at
    most once a minute per person and project, since the canvas draws again
    on every pause in typing."""
    key = (owner, project or "")
    now = time.time()
    got = _tailwind.get(key)
    if got and now - got[0] < TAILWIND_SECONDS:
        return got[1]
    text = ""
    for name in TAILWIND_NAMES:
        data = await read(name)
        if data is not None and len(data) <= TAILWIND_BYTES:
            text = data.decode("utf-8", "replace")
            break
    if len(_tailwind) > 256:
        _tailwind.clear()
    _tailwind[key] = (now, text)
    return text


# ── a picture drafted as markup, by the model that can see ──

SKETCH_BYTES = 8 * 1024 * 1024
SKETCH_MARKUP_MOST = 60_000
_SKETCH_TYPES = {"image/png", "image/jpeg", "image/gif", "image/webp"}
_SKETCH_PROMPT = (
    "Write this picture as HTML markup for a web page: a screenshot to rebuild, or a sketch of a "
    "layout to make real. Reply with the markup alone, no words before or after it. "
    "One root element holding everything shown; plain HTML elements; inline style attributes for "
    "layout, spacing, colours and type; real text where the picture shows text, short placeholder "
    "text where it only shows lines; an img with an empty src and a fitting alt where it shows a "
    "picture. No script, no style element, no event handlers, no html, head or body tags."
)


class SketchRefused(Exception):
    """No model can see, or the one asked gave nothing usable: said to the person."""


def picture(data_url: object) -> Tuple[bytes, str]:
    """A `data:image/…;base64,…` URL as its bytes and media type; ValueError
    for anything else, or one over `SKETCH_BYTES`."""
    if not isinstance(data_url, str):
        raise ValueError("Send the picture.")
    m = re.match(r"^data:(image/[a-z0-9.+-]+);base64,([A-Za-z0-9+/=\s]+)$", data_url, re.I)
    if not m:
        raise ValueError("Send the picture as a PNG, JPEG, GIF or WebP.")
    if len(m.group(2)) > SKETCH_BYTES * 4 // 3 + 16:
        raise ValueError("That picture is over 8 MB.")
    try:
        raw = base64.b64decode(m.group(2), validate=False)
    except Exception as err:  # noqa: BLE001 — any bad base64 is "not a picture"
        raise ValueError("That picture could not be read.") from err
    from src.document_processor import image_media_type
    media = image_media_type(raw, declared=m.group(1))
    if media not in _SKETCH_TYPES or len(raw) > SKETCH_BYTES:
        raise ValueError("Send the picture as a PNG, JPEG, GIF or WebP under 8 MB.")
    return raw, media


_FENCE = re.compile(r"```[a-zA-Z]*\s*\n([\s\S]*?)```")
_STRIP_BLOCKS = re.compile(r"<(script|style|iframe|object|embed)\b[\s\S]*?</\1\s*>|<(script|style|iframe|object|embed)\b[^>]*/?>", re.I)
_WRAPPERS = re.compile(r"<!doctype[^>]*>|</?(html|head|body)\b[^>]*>|<meta\b[^>]*>|<title>[\s\S]*?</title>", re.I)
_HANDLERS = re.compile(r"(?<!\s)\s++on[a-z]+\s*=\s*(\"[^\"]*\"|'[^']*'|[^\s>]+)", re.I)
_JS_URLS = re.compile(r"""((?:href|src|action|formaction)\s*=\s*+["']?)\s*javascript:[^"'\s>]*""", re.I)


def clean_markup(text: str) -> str:
    """A model's answer as markup to put in a file: its fenced block if it
    wrote one, without scripts, styles, frames, event handlers, javascript:
    links or page wrappers, and only from its first tag to its last."""
    t = str(text or "")
    m = _FENCE.search(t)
    if m:
        t = m.group(1)
    # Again until nothing changes: one cut can join two halves into a new tag.
    prev = None
    while prev != t:
        prev = t
        t = _STRIP_BLOCKS.sub("", t)
        t = _WRAPPERS.sub("", t)
        t = _HANDLERS.sub("", t)
        t = _JS_URLS.sub(r"\1#", t)
    a, b = t.find("<"), t.rfind(">")
    if a < 0 or b < a:
        return ""
    return t[a:b + 1].strip()[:SKETCH_MARKUP_MOST]


def _seeing_models(owner: str) -> List[Tuple[str, str, Optional[dict]]]:
    """Settings → Vision's model, then its fallbacks, as (url, model, headers)."""
    from src.settings import load_settings
    settings = load_settings() or {}
    if not settings.get("vision_enabled", True):
        raise SketchRefused("Vision is switched off in Settings → Vision, so no model can read the picture.")
    found: List[Tuple[str, str, Optional[dict]]] = []
    try:
        from src.document_processor import _resolve_vl_model
        found.append(_resolve_vl_model(settings.get("vision_model", "") or "", owner=owner))
    except Exception:  # noqa: BLE001 — none set and none found: the fallbacks may still have one
        pass
    try:
        from src.endpoint_resolver import resolve_vision_fallback_candidates
        found += [c for c in resolve_vision_fallback_candidates(owner=owner) if c]
    except Exception:  # noqa: BLE001 — no fallbacks to read: the model above still counts
        pass
    return [c for c in found if c and c[0] and c[1]]


def sketch(raw: bytes, media: str, owner: str) -> Dict[str, str]:
    """The picture drafted as markup by the first model that can see and
    answers: `{markup, model}`. SketchRefused when none is set up, or none
    answered with markup. Blocking: run it off the event loop."""
    from src.llm_core import llm_call
    models = _seeing_models(owner)
    if not models:
        raise SketchRefused("No model that can see is set up. Set one in Settings → Vision.")
    data = base64.b64encode(raw).decode("ascii")
    messages = [{"role": "user", "content": [
        {"type": "text", "text": _SKETCH_PROMPT},
        {"type": "image_url", "image_url": {"url": f"data:{media};base64,{data}"}},
    ]}]
    tried = []
    for url, model, headers in models:
        try:
            answer = llm_call(url, model, messages, headers=headers, timeout=180, thinking=False)
        except Exception as err:  # noqa: BLE001 — a model that fails hands on to the next
            tried.append(f"{model} ({type(err).__name__})")
            continue
        markup = clean_markup(answer)
        if markup:
            return {"markup": markup, "model": model}
        tried.append(f"{model} (no markup)")
    raise SketchRefused("No model that can see drafted the picture: " + ", ".join(tried) + ".")
