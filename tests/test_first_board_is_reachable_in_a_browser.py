# SPDX-License-Identifier: AGPL-3.0-or-later
"""New board recovers in place and returns focus after cancellation and creation."""

import os
from pathlib import Path
import subprocess

import pytest

from test_the_command_palette_in_a_browser import NODE, _SKIP, app_url  # noqa: F401

if NODE is None and os.environ.get("PANTHEON_REQUIRE_BROWSER") == "1":
    raise RuntimeError(_SKIP)

pytestmark = pytest.mark.skipif(NODE is None, reason=_SKIP or "")


_SCRIPT = r"""
const { chromium } = require('playwright');
const assert = require('node:assert/strict');
const base = process.argv[2];
(async () => {
  const browser = await chromium.launch();
  try {
    const context = await browser.newContext({
      viewport:{width:320,height:660}, hasTouch:true, isMobile:true,
      serviceWorkers:'block', reducedMotion:'reduce', colorScheme:'light',
    });
    await context.route('**/*', r=>new URL(r.request().url()).origin===base ? r.continue() : r.abort());
    await context.addInitScript(()=>{
      if (window===window.top) localStorage.setItem('pantheon-ui-visibility', JSON.stringify({'first-run-tours':false}));
    });
    const p = await context.newPage();
    const errors = [];
    p.on('pageerror',e=>errors.push(e.message));
    const user = {username:'boardentry',password:'Invented-StudioDesk-47'};
    assert.ok((await p.request.post(base+'/api/auth/setup',{data:user})).ok());
    assert.ok((await p.request.post(base+'/api/auth/login',{data:{...user,remember:true}})).ok());
    const ready = () => p.waitForFunction(()=>window.__pantheonAppStarted===true,null,{timeout:60000});
    const load = async (path='/') => {
      await p.goto(base+path, {waitUntil:'domcontentloaded',timeout:60000});
      await ready();
      await p.evaluate(()=>document.fonts.ready);
    };
    const at = s=>p.locator(s);

    await load();
    await at('#hamburger-btn').tap();
    // A delayed list is neither a board nor a confirmed empty state.
    let release, arrived;
    const held=new Promise(resolve=>{ release=resolve; });
    const firstRead=new Promise(resolve=>{ arrived=resolve; });
    const holdList=async route=>{ arrived(route.request().method()); await held; await route.continue(); };
    await p.route('**/api/boards',holdList);
    await at('#tool-boards-btn').tap();
    const board=at('#boards-page');
    const newBoard=board.getByRole('button',{name:'New board',exact:true});
    await board.locator('.bd-name').waitFor({state:'attached'});
    assert.equal(await firstRead,'GET');
    const beforeList = {
      loading: await board.locator('.bd-status[role=status]').isVisible(),
      create: await newBoard.isVisible(),
      close: await board.getByRole('button',{name:'Close Boards'}).isVisible(),
      empty: await board.locator('.bd-empty').isVisible(),
      actions: await board.getByRole('button',{name:/^(Repository issues|Board settings|New card)$/}).count(),
      status: await board.locator('.bd-status[role=status]').textContent(),
    };
    release();
    await board.locator('.bd-empty').waitFor();
    await p.unroute('**/api/boards',holdList);
    assert.deepEqual(beforeList,{
      loading:true,create:true,close:true,empty:false,actions:0,status:'Loading boards…',
    });
    assert.equal(await newBoard.count(),1);
    assert.equal(await board.getByRole('button',{name:'Repository issues'}).count(),0);
    await newBoard.tap();
    const dlg=p.getByRole('dialog',{name:'New board'});
    await dlg.waitFor();
    await p.keyboard.press('Escape');
    assert.equal(await newBoard.evaluate(e=>e===document.activeElement),true);
    await newBoard.press('Enter');
    await dlg.getByPlaceholder('Pantheon',{exact:true}).fill('Studio move');
    await dlg.getByPlaceholder('PAN',{exact:true}).fill('MOVE');
    assert.match(await dlg.locator('#bd-start-hint').innerText(),/you start each card/);
    await dlg.locator('select').last().selectOption('off');
    assert.match(await dlg.locator('#bd-start-hint').innerText(),/People start/);
    let count=0;
    const reads=['list','detail'];
    await p.route('**/api/boards',route=>{
      const method=route.request().method();
      if (method==='POST' && ++count===1) {
        return route.fulfill({status:503,json:{detail:'Offline for this test.'}});
      }
      if (method==='GET' && count===2 && reads[0]==='list') {
        reads.shift();
        return route.fulfill({status:503,json:{detail:'List unavailable.'}});
      }
      return route.continue();
    });
    await p.route('**/api/boards/*',route=>{
      if (route.request().method()==='GET' && count===2 && reads[0]==='detail') {
        reads.shift();
        return route.fulfill({status:503,json:{detail:'Details unavailable.'}});
      }
      return route.continue();
    });
    const submit=dlg.getByRole('button',{name:'Create board'});
    await submit.tap();
    await dlg.getByRole('alert').waitFor();
    assert.equal(await dlg.getByPlaceholder('PAN',{exact:true}).inputValue(),'MOVE');
    await submit.tap();
    // Two failed reads follow one committed create. Retrying either read
    // must never post another board or claim the board is already open.
    const again=dlg.getByRole('button',{name:'Open board',exact:true});
    for (const remaining of [1,0]) {
      await again.waitFor();
      assert.equal(reads.length,remaining);
      assert.equal(count,2);
      assert.match(await dlg.innerText(),/Studio move was created/);
      assert.match(await dlg.getByRole('alert').innerText(),/Could not open/);
      await again.tap();
    }
    await dlg.waitFor({state:'hidden'});
    await board.getByRole('heading',{name:'Studio move'}).waitFor();
    assert.equal(count,2);
    assert.ok(await board.locator('.bd-name:focus').count());
    assert.ok(await board.getByRole('button',{name:'Repository issues'}).isVisible());
    await p.keyboard.press('Escape');
    await board.waitFor({state:'hidden'});
    await at('#hamburger-btn:focus').waitFor();
    assert.deepEqual(errors,[]);
  } finally {await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1});
"""


def test_first_board_is_reachable(app_url):  # noqa: F811
    result = subprocess.run(
        [NODE, "-", app_url], input=_SCRIPT, cwd=Path(__file__).resolve().parents[1],
        capture_output=True, text=True, timeout=240,
    )
    assert result.returncode == 0, result.stderr[-4000:]
