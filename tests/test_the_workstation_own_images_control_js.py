# SPDX-License-Identifier: AGPL-3.0-or-later
"""Images of your own, in Settings → Workstation — driven under node against
the real module and the panel's own markup (the harness of
`tests/test_the_workstation_panel_js.py`).

The owner, 2026-12-10: *"Direct image upload, and the link. For admin
controls, admin only. Admins provide the image to the backend."* What is
pinned:

  * the admin sees the library (each image, its size, who runs it), one
    select per person, and the cap, only when the workstation has a library;
    a workstation without one says why and shows no controls;
  * a person's select writes the whole `workstation_own_image_people` map, so
    choosing for one person never drops another's, and Pantheon's desktop
    drops theirs; then the library is read again;
  * an upload is the file itself, `PUT` with its name in the query, and its
    progress shows; a link is `POST`ed and a running job says how far it is;
  * removing an image is asked first, and says who goes back to Pantheon's
    desktop;
  * someone who is not an admin never asks for the library.
"""
from __future__ import annotations

import json

from test_the_workstation_panel_js import ADMIN_UP, UP, _panel, sandbox  # noqa: F401

DEBIAN, ALPINE = "img-0123456789ab", "img-ba9876543210"
IMAGES = [
    {"id": DEBIAN, "name": "Debian 12", "format": "iso", "bytes": 650_000_000,
     "sha256": "a" * 64, "added": 1765000000, "people": ["bob"]},
    {"id": ALPINE, "name": "Alpine", "format": "qcow2", "bytes": 120_000_000,
     "sha256": "b" * 64, "added": 1765000001, "people": []},
]
VIEW = {"available": True, "why": "", "images": IMAGES, "jobs": [],
        "people": {"bob": DEBIAN}, "everyone": ["ann", "bob", "cy"], "max_gib": 16,
        "max_bytes": 16 * 1024 ** 3, "free_bytes": 50_000_000_000, "upload_busy": False,
        "assign_error": None}
NOT_HERE = {"available": False, "why": "This workstation takes no images of its own.",
            "images": [], "jobs": [], "people": {}, "everyone": [], "max_gib": 16}

READ = """
const t = (id) => (byId(id) ? byId(id).textContent : null);
const shown = (id) => !!byId(id) && !byId(id).hidden;
const own = {
  shown: shown('ws-own-images'), body: shown('ws-own-images-body'), why: t('ws-own-images-why'),
  list: byId('ws-own-images-list').children.map((row) => ({
    image: row.dataset.image || null, job: row.dataset.job || null,
    text: row.children.length ? row.children.map((c) => c.textContent).join(' | ') : row.textContent })),
  people: byId('ws-own-image-people').children.map((line) => ({
    name: line.children[0].textContent, value: line.children[1].value,
    options: line.children[1].children.map((o) => [o.value, o.textContent]) })),
  cap: byId('ws-own-image-max').value,
  caps: byId('ws-own-image-max').children.map((o) => o.value),
  capEffect: t('ws-own-image-max-effect'),
  uploadResult: shown('ws-own-image-upload-result') ? t('ws-own-image-upload-result') : null,
  linkResult: shown('ws-own-image-link-result') ? t('ws-own-image-link-result') : null,
  result: shown('ws-own-images-result') ? t('ws-own-images-result') : null,
};
"""

# A stand-in for the browser's XMLHttpRequest: records what was sent, plays
# the upload's progress, and answers with `globalThis.__xhrAnswer`.
XHR = """
globalThis.__xhr = [];
globalThis.XMLHttpRequest = class {
  constructor() { this.headers = {}; this.upload = {}; globalThis.__xhr.push(this); }
  open(method, url) { this.method = method; this.url = url; }
  setRequestHeader(k, v) { this.headers[k] = v; }
  send(body) {
    this.body = body;
    this.upload.onprogress && this.upload.onprogress({ lengthComputable: true, loaded: 5, total: 10 });
    this.progressSeen = byId('ws-own-image-progress').value;
    const [status, answer] = globalThis.__xhrAnswer;
    setTimeout(() => { this.status = status; this.responseText = JSON.stringify(answer); this.onload(); }, 0);
  }
};
"""


def _open(sandbox, status, view, then: str = "", *, own_status: int = 200) -> dict:
    serve = f"""
const view = {json.dumps(view)};
respond((call) => {{
  if (call.url === '/api/workstation/own-images')
    return {{ status: {own_status}, body: {own_status} === 200 ? view : {{ detail: 'Admin only' }} }};
  if (call.url === '/api/workstation/own-images/link')
    return {{ status: 200, body: {{ ok: true, sentence: 'Fetching the image. This page shows how far it has got.' }} }};
  if (call.method === 'DELETE')
    return {{ status: 200, body: {{ ok: true, removed: true, people: ['bob'],
                                   sentence: "Removed. Back on Pantheon's desktop: bob." }} }};
  if (call.url === '/api/workstation/status' || call.url === '/api/workstation/check')
    return {{ status: 200, body: st }};
  return {{ status: 200, body: {{}} }};
}});
"""
    return _panel(sandbox, XHR + serve + """
        await mod.open();
        await settle();
        calls.length = 0;
    """ + then + READ + """
        console.log(JSON.stringify({ own, after: read(), xhr: globalThis.__xhr.map((x) => ({
          method: x.method, url: x.url, body: x.body, headers: x.headers, progress: x.progressSeen,
          withCredentials: x.withCredentials })) }));
    """, st=status)


def test_the_admin_sees_the_library_who_runs_each_and_the_cap(sandbox):
    own = _open(sandbox, ADMIN_UP, VIEW)["own"]
    assert own["shown"] and own["body"]
    assert "throwaway disk" in own["why"]
    assert own["list"][0]["image"] == DEBIAN
    assert own["list"][0]["text"] == "Debian 12 | ISO, 0.7 GB — runs for bob | Remove"
    assert own["list"][1]["text"] == "Alpine | QCOW2, 0.1 GB — nobody runs it yet | Remove"
    assert [(p["name"], p["value"]) for p in own["people"]] == [
        ("ann", ""), ("bob", DEBIAN), ("cy", "")]
    assert own["people"][0]["options"] == [
        ["", "Pantheon’s desktop"], [DEBIAN, "Debian 12"], [ALPINE, "Alpine"]]
    assert own["cap"] == "16" and own["caps"] == ["4", "8", "16", "32", "64", "128"]
    assert "50.0 GB free" in own["capEffect"]


def test_a_persons_select_writes_everyones_image_and_reads_again(sandbox):
    out = _open(sandbox, ADMIN_UP, VIEW, then="""
        const annLine = byId('ws-own-image-people').children[0];
        annLine.children[1].value = 'img-ba9876543210';
        annLine.children[1].dispatchEvent({ type: 'change' });
        await settle();
    """)["after"]
    posts = [c for c in out["calls"] if c["method"] == "POST"]
    assert posts[0]["url"] == "/api/auth/settings"
    assert posts[0]["body"] == {"workstation_own_image_people": {"ann": ALPINE, "bob": DEBIAN}}
    assert out["calls"][-1]["url"] == "/api/workstation/own-images", "read again after saving"


def test_pantheons_desktop_drops_that_persons_image(sandbox):
    out = _open(sandbox, ADMIN_UP, VIEW, then="""
        const bobLine = byId('ws-own-image-people').children[1];
        bobLine.children[1].value = '';
        bobLine.children[1].dispatchEvent({ type: 'change' });
        await settle();
    """)["after"]
    posts = [c for c in out["calls"] if c["method"] == "POST"]
    assert posts[0]["body"] == {"workstation_own_image_people": {}}


def test_the_cap_writes_its_key(sandbox):
    out = _open(sandbox, ADMIN_UP, VIEW, then="""
        byId('ws-own-image-max').value = '64';
        byId('ws-own-image-max').dispatchEvent({ type: 'change' });
        await settle();
    """)["after"]
    posts = [c for c in out["calls"] if c["method"] == "POST"]
    assert posts[0] == {"url": "/api/auth/settings", "method": "POST",
                        "body": {"workstation_own_image_max_gib": 64}}


def test_an_upload_is_the_file_itself_with_its_name_and_progress(sandbox):
    out = _open(sandbox, ADMIN_UP, VIEW, then="""
        globalThis.__xhrAnswer = [200, { ok: true, sentence: 'Added Debian 12.' }];
        byId('ws-own-image-file').files = [{ name: 'debian-12.iso', size: 10, isFile: true }];
        byId('ws-own-image-sha').value = 'A'.repeat(64);
        byId('ws-own-image-upload').click();
        await settle();
    """)
    [xhr] = out["xhr"]
    assert xhr["method"] == "PUT"
    assert xhr["url"] == ("/api/workstation/own-images/upload?name=debian-12&sha256="
                          + "A" * 64)
    assert xhr["body"] == {"name": "debian-12.iso", "size": 10, "isFile": True}, "the file, not a form"
    assert xhr["headers"] == {"Content-Type": "application/octet-stream"}
    assert xhr["withCredentials"] is True
    assert xhr["progress"] == 50
    assert out["own"]["uploadResult"] == "Added Debian 12."
    assert out["after"]["calls"][-1]["url"] == "/api/workstation/own-images"


def test_a_refused_upload_says_the_servers_sentence(sandbox):
    out = _open(sandbox, ADMIN_UP, VIEW, then="""
        globalThis.__xhrAnswer = [413, { detail: 'The image is 20.0 GiB, over the 16.0 GiB limit set for images.' }];
        byId('ws-own-image-file').files = [{ name: 'big.iso', size: 10 }];
        byId('ws-own-image-upload').click();
        await settle();
    """)
    assert out["own"]["uploadResult"] == ("The image is 20.0 GiB, over the 16.0 GiB limit set "
                                          "for images.")


def test_no_file_chosen_sends_nothing(sandbox):
    out = _open(sandbox, ADMIN_UP, VIEW, then="""
        byId('ws-own-image-upload').click();
        await settle();
    """)
    assert out["xhr"] == [] and out["own"]["uploadResult"] == "Choose the image file first."


def test_a_link_is_posted_and_a_running_job_says_how_far(sandbox):
    running = {**VIEW, "jobs": [{"id": "abc", "name": "Fedora", "source": "example.org/…/f.iso",
                                 "state": "fetching", "bytes": 1_000_000_000,
                                 "total": 2_000_000_000, "sent": 0, "sentence": "",
                                 "image": None, "started": 1, "ended": None}]}
    out = _open(sandbox, ADMIN_UP, running, then="""
        byId('ws-own-image-url').value = ' https://example.org/f.iso ';
        byId('ws-own-image-link-name').value = 'Fedora';
        byId('ws-own-image-fetch').click();
        await settle();
    """)
    posts = [c for c in out["after"]["calls"] if c["method"] == "POST"]
    assert posts == [{"url": "/api/workstation/own-images/link", "method": "POST",
                      "body": {"url": "https://example.org/f.iso", "name": "Fedora"}}]
    line = "Fedora: fetching from example.org/…/f.iso — 1.0 GB of 2.0 GB."
    assert out["own"]["linkResult"] == line
    assert any(row["job"] == "abc" and row["text"] == line for row in out["own"]["list"])


def test_removing_an_image_is_asked_first_and_says_who_goes_back(sandbox):
    out = _open(sandbox, ADMIN_UP, VIEW, then="""
        byId('ws-own-images-list').children[0].children[2].click();
        await settle();
    """)
    after = out["after"]
    [confirm] = after["confirms"]
    assert confirm["opts"]["danger"] is True
    assert "bob goes back to Pantheon’s desktop" in confirm["message"]
    deletes = [c for c in after["calls"] if c["method"] == "DELETE"]
    assert deletes == [{"url": f"/api/workstation/own-images/{DEBIAN}", "method": "DELETE",
                        "body": None}]
    assert after["invalidated"] >= 1
    assert out["own"]["result"] == "Removed. Back on Pantheon's desktop: bob."


def test_a_declined_remove_removes_nothing(sandbox):
    out = _open(sandbox, ADMIN_UP, VIEW, then="""
        globalThis.__confirmAnswer = false;
        byId('ws-own-images-list').children[0].children[2].click();
        await settle();
        globalThis.__confirmAnswer = true;
    """)
    assert not [c for c in out["after"]["calls"] if c["method"] == "DELETE"]


def test_a_workstation_without_a_library_says_why_and_offers_nothing(sandbox):
    own = _open(sandbox, ADMIN_UP, NOT_HERE)["own"]
    assert own["shown"] and not own["body"]
    assert own["why"] == NOT_HERE["why"]


def test_a_refused_library_read_hides_the_section(sandbox):
    own = _open(sandbox, ADMIN_UP, VIEW, own_status=403)["own"]
    assert not own["shown"]


def test_someone_who_is_not_an_admin_never_asks_for_the_library(sandbox):
    out = _panel(sandbox, """
        respond((call) => {
          if (call.url === '/api/workstation/status' || call.url === '/api/workstation/check')
            return { status: 200, body: st };
          return { status: 200, body: {} };
        });
        await mod.open();
        await settle();
        console.log(JSON.stringify({ urls: calls.map((c) => c.url),
                                     shown: !byId('ws-own-images').hidden }));
    """, st=UP)
    assert "/api/workstation/own-images" not in out["urls"]
    assert out["shown"] is False

