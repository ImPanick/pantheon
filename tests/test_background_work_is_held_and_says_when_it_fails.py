# SPDX-License-Identifier: AGPL-3.0-or-later
"""Work nobody awaits is held until it is done, and a failure of it is logged.

asyncio keeps only a weak reference to a task, and reports the exception of one
nobody awaits when it is collected, if it ever is. `spawn_tracked` is the one
way such work is started.
"""
import ast
import asyncio
import gc
import logging
from pathlib import Path

from src.background_tasks import BACKGROUND_TASKS, spawn_tracked

ROOT = Path(__file__).resolve().parent.parent


def test_it_is_held_until_it_is_done():
    done = []

    async def work():
        await asyncio.sleep(0.02)
        done.append(1)

    async def go():
        spawn_tracked(work())
        assert len(BACKGROUND_TASKS) == 1
        gc.collect()
        await asyncio.sleep(0.05)
        assert not BACKGROUND_TASKS
    asyncio.run(go())
    assert done == [1]


def test_a_failure_is_logged_once_with_its_traceback_and_a_cancel_is_not(caplog):
    async def work():
        raise ValueError("the reason")

    async def go():
        spawn_tracked(work())
        spawn_tracked(asyncio.sleep(5)).cancel()
        await asyncio.sleep(0.01)
    with caplog.at_level(logging.ERROR):
        asyncio.run(go())
        gc.collect()
    [said] = [r for r in caplog.records if r.levelno >= logging.ERROR]
    assert "work" in said.getMessage() and "the reason" in str(said.exc_info[1])


def test_no_task_is_started_and_let_go():
    """A `create_task(...)` or `ensure_future(...)` whose answer is dropped."""
    loose = []
    files = [ROOT / "app.py"]
    for folder in ("src", "routes", "services", "core", "companion", "mcp_servers"):
        files += (ROOT / folder).rglob("*.py")
    for path in files:
        for at in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if (isinstance(at, ast.Expr) and isinstance(at.value, ast.Call)
                    and isinstance(at.value.func, ast.Attribute)
                    and at.value.func.attr in ("create_task", "ensure_future")
                    and "tg" not in ast.unparse(at.value.func.value)):
                loose.append(f"{path.relative_to(ROOT)}:{at.lineno}: {ast.unparse(at)[:80]}")
    assert not loose, "start these with src.background_tasks.spawn_tracked:\n" + "\n".join(loose)
