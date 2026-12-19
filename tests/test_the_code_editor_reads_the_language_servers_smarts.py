# SPDX-License-Identifier: AGPL-3.0-or-later
"""The language smarts pass (`code-ide` P39): what the editor asks the
language server beyond hover and definition, and how the answers come back.

Driven against the small real server in `tests/helpers/fake_lsp_server.py`,
run inside a real workstation, so the frames, the capabilities and the
routes are the ones pyright or gopls would see:

  * inlay hints carry their padding, so the editor spaces them as the server meant;
  * `lens` counts the uses of each class and function, without the declaration;
  * `semantic_tokens` decodes the relative stream with the server's own legend;
  * `supertypes` and `subtypes` walk `class A(B)` both ways, and the agent's
    `lsp` tool answers the same questions;
  * code actions come back as edits the refactor preview shows before applying.
"""
import asyncio
import json

from fastapi.testclient import TestClient

import src.tool_execution as te
from src.agent_tools import ToolBlock
from tests.test_the_editor_and_the_agent_share_one_language_server import (  # noqa: F401
    _post, pytestmark, station)

ZOO = ("class Animal:\n"
       "    def speak(self):\n"
       "        return 1\n"
       "\n"
       "\n"
       "class Dog(Animal):\n"
       "    def speak(self):\n"
       "        return 2\n"
       "\n"
       "\n"
       "legs = 4\n"
       "name = 'Rex'   \n"
       "rex = Dog()\n"
       "pet: Animal = rex\n")


def _ask(c, root, action, **more):
    r = _post(c, "request", {"project": root, "path": "zoo.py", "action": action, "text": ZOO, **more})
    assert r.status_code == 200, r.text
    return r.json()


def test_the_editor_gets_hints_counts_colours_and_the_type_tree(station):
    (station.home / "proj" / "zoo.py").write_text(ZOO)
    root = station.root
    with TestClient(station.app) as c:
        hints = _ask(c, root, "inlay_hints")["hints"]
        assert [(h["position"]["line"], h["label"]) for h in hints] == [(10, ": int"), (11, ": str")]
        assert all(h["kind"] == 1 and h["pad_left"] is False and h["pad_right"] is False for h in hints)

        lenses = _ask(c, root, "lens")["lenses"]
        by = {(x["name"], x["position"]["line"]): x for x in lenses}
        assert [(x["name"], x["kind"]) for x in lenses] == [
            ("Animal", "class"), ("speak", "function"), ("Dog", "class"), ("speak", "function")]
        # The fake counts whole-word uses; the declaration itself is still one of them.
        assert by[("Animal", 0)]["references"] == 3 and by[("Dog", 5)]["references"] == 2
        assert by[("Animal", 0)]["position"] == {"line": 0, "character": 6}

        got = _ask(c, root, "semantic_tokens")
        assert got["complete"] is True
        assert got["tokens"][:3] == [[0, 6, 6, "class", ["declaration"]],
                                     [1, 8, 5, "function", ["declaration"]],
                                     [1, 14, 4, "parameter", []]]
        assert [t for t in got["tokens"] if t[3] == "class"] == [
            [0, 6, 6, "class", ["declaration"]], [5, 6, 3, "class", ["declaration"]]]

        sup = _ask(c, root, "supertypes", position={"line": 5, "character": 7})["types"]
        assert [(t["name"], t["kind"], t["path"], t["range"]["start"]["line"]) for t in sup] == [
            ("Animal", "class", "zoo.py", 0)]
        sub = _ask(c, root, "subtypes", position={"line": 0, "character": 7})["types"]
        assert [t["name"] for t in sub] == ["Dog"]
        assert _ask(c, root, "subtypes", position={"line": 5, "character": 7})["types"] == []

        # The lightbulb's question and the preview's edits: nothing is written yet.
        acts = _ask(c, root, "code_actions", position={"line": 11, "character": 2})["actions"]
        assert [(a["title"], a["preferred"], list(a["files"])) for a in acts] == [
            ("Remove trailing spaces", True, ["zoo.py"])]
        assert _ask(c, root, "code_actions", position={"line": 10, "character": 2})["actions"] == []
        assert (station.home / "proj" / "zoo.py").read_text() == ZOO

        r = _post(c, "request", {"project": root, "path": "zoo.py", "action": "lenses"})
        assert r.status_code == 400 and "semantic_tokens" in r.json()["detail"]


def test_the_agent_walks_the_type_tree(station):
    (station.home / "proj" / "zoo.py").write_text(ZOO)

    def call(content):
        return asyncio.run(te.execute_tool_block(
            ToolBlock("lsp", json.dumps(content)), session_id="s1", owner="ann", workspace=station.root,
            security_context=te.NO_TOOL_SECURITY_CONTEXT))

    _, r = call({"action": "base_classes", "path": "zoo.py", "line": 6, "column": 8})
    assert r.get("exit_code") == 0, r
    assert r["output"] == "class Animal  zoo.py:1:7  class Animal:"
    _, r = call({"action": "subtypes", "path": "zoo.py", "line": 1, "column": 8})
    assert r["output"] == "class Dog  zoo.py:6:7  class Dog(Animal):"
    _, r = call({"action": "subclasses", "path": "zoo.py", "line": 6, "column": 8})
    assert r["output"] == "Python found no subtypes for that type."


def test_the_pieces_by_themselves():
    from src import code_lsp as L
    # Relative tokens: a new line resets the column; the same line adds to it; a
    # type the legend lacks is dropped, and still moves the place on.
    rows = L.decode_tokens([1, 2, 3, 0, 1, 0, 5, 2, 1, 0, 2, 0, 1, 9, 0, 0, 1, 1, 1, 2],
                           ["class", "function"], ["declaration", "static"])
    assert rows == [[1, 2, 3, "class", ["declaration"]], [1, 7, 2, "function", []],
                    [3, 1, 1, "function", ["static"]]]
    assert len(L.decode_tokens([0, 1, 1, 0, 0] * 10, ["x"], [], most=4)) == 4
    # The client asks for every standard token type, in the relative format.
    sem = L.CLIENT_CAPABILITIES["textDocument"]["semanticTokens"]
    assert sem["formats"] == ["relative"] and "decorator" in sem["tokenTypes"]
    assert "typeHierarchy" in L.CLIENT_CAPABILITIES["textDocument"]
    # Lens symbols: only the kinds worth a count, nested ones too, in order, capped.
    syms = [{"name": "C", "kind": 5, "selectionRange": {"start": {"line": 4, "character": 6}},
             "children": [{"name": "m", "kind": 6, "selectionRange": {"start": {"line": 5, "character": 8}}},
                          {"name": "x", "kind": 13, "selectionRange": {"start": {"line": 6, "character": 4}}}]},
            {"name": "f", "kind": 12, "location": {"range": {"start": {"line": 1, "character": 4}}}}]
    assert [(s["name"], s["kind"]) for s in L.lens_symbols(syms)] == [
        ("f", "function"), ("C", "class"), ("m", "method")]
    many = [{"name": f"f{i}", "kind": 12, "selectionRange": {"start": {"line": i, "character": 0}}}
            for i in range(L.LENS_MAX + 9)]
    assert len(L.lens_symbols(many)) == L.LENS_MAX
