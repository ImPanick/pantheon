# SPDX-License-Identifier: AGPL-3.0-or-later
import re
from pathlib import Path

import pytest

from tests.helpers.js_source import js_block_end, js_code, js_function


@pytest.fixture(scope="module")
def stream_blocks():
    """Match the submit handler's try/catch/finally, including preflight.

    Comments, strings and nested handlers must not define the test's scope.
    js_code has already blanked the non-code spans before the brace walk.
    """
    source = Path("static/js/chat.js").read_text(encoding="utf-8")
    submit = js_code(js_function(source, "export async function handleChatSubmit("))
    handler = re.compile(r"\}\s*catch\s*\(\s*\w+\s*\)\s*\{")
    cleanup = re.compile(r"\}\s*finally\s*\{")
    for start in re.finditer(r"\btry\s*\{", submit):
        end = js_block_end(submit, start.end(), spans=[])
        catch = handler.match(submit, end)
        if not catch:
            continue
        close = js_block_end(submit, catch.end(), spans=[])
        if (cleanup.match(submit, close)
                and js_block_end(submit, close + 1, spans=[]) == len(submit) - 1):
            return submit[:start.start()], submit[start.end():end], submit[catch.end():close]
    pytest.fail("No outer try/catch/finally in handleChatSubmit")


def _assert_shared_binding(outer_scope, try_body, catch_body, name):
    declaration = re.search(rf"\blet\s+{name}\b", outer_scope)
    assert declaration, f"{name} must be declared before the stream starts"
    # A declaration in an earlier, already closed block cannot reach catch.
    assert js_block_end(outer_scope, declaration.end(), spans=[]) == len(outer_scope)
    assert not re.search(rf"\b(?:let|const|var|function)\s+{name}\b", try_body + catch_body)


def test_stream_render_helpers_are_visible_to_catch_block(stream_blocks):
    outer_scope, try_body, catch_body = stream_blocks

    for name in ("_renderStream", "_cancelThinkingTimer", "_removeThinkingSpinner"):
        _assert_shared_binding(*stream_blocks, name)
    assert "let _renderStream = () => {};" in outer_scope
    assert "let _cancelThinkingTimer = () => {};" in outer_scope
    assert "let _removeThinkingSpinner = () => {};" in outer_scope

    assert re.search(r"(?m)^\s*_renderStream\s*=", try_body)
    assert "_cancelThinkingTimer = () => {" in try_body
    assert "_removeThinkingSpinner = () => {" in try_body
    assert "function _renderStream()" not in try_body
    assert "_cancelThinkingTimer();" in catch_body
    assert "_removeThinkingSpinner();" in catch_body


def test_timeout_and_terminal_reply_use_the_current_sends_values(stream_blocks):
    _, try_body, catch_body = stream_blocks
    for name in ("timeoutMsg", "roundHolder"):
        _assert_shared_binding(*stream_blocks, name)
    assert re.search(r"timeoutMsg\s*=\s*_isAgent\s*\?", try_body)
    assert "roundHolder = holder;" in try_body
    assert "_isAgent" not in catch_body
    assert "timeoutMsg" in catch_body
    assert "roundHolder?.querySelector(" in catch_body
