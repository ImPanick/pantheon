# SPDX-License-Identifier: AGPL-3.0-or-later
"""`code-ide` P35: the Design tab for XAML.

The plan: "a drawn preview of the common controls (Grid, StackPanel, Button,
TextBox, Label and so on) with drag, drop, Grid rows and columns and a
properties panel writing XAML", and, said plainly, "WPF can't render on
Linux, so WPF files get Pantheon's own drawing of the controls".

Driven under node against the shipped CodeMirror bundle: an Avalonia and a
WPF window are drawn, each control marked by where it starts in the file;
Grid rows and columns are read from both forms and written back in the form
the file uses; a drop into a cell names its row and column; the panel offers
the properties that fit the control and where it sits.
"""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
JS = ROOT / "static" / "js"
pytestmark = pytest.mark.skipif(not shutil.which("node"), reason="node binary not on PATH")

AVALONIA = """<Window xmlns="https://github.com/avaloniaui"
        xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml"
        x:Class="Demo.MainWindow" Title="Demo &amp; co" Width="480" Height="320">
  <Grid RowDefinitions="Auto,*,100" ColumnDefinitions="*,2*" Margin="8">
    <TextBlock Text="Hello" Grid.ColumnSpan="2" FontWeight="Bold" Foreground="#80FF0000"/>
    <StackPanel Grid.Row="1" Orientation="Horizontal" Spacing="6">
      <Button Content="{Binding Go}"/>
      <CheckBox IsChecked="True">Remember</CheckBox>
      <Fancy:Widget/>
    </StackPanel>
    <TextBox Grid.Row="2" Grid.Column="1" Watermark="Name" Margin="4,8"/>
  </Grid>
</Window>
"""

WPF = """<Window x:Class="Demo.MainWindow"
        xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation"
        xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml" Title="Old" Height="200" Width="300">
    <Grid>
        <Grid.RowDefinitions>
            <RowDefinition Height="Auto"/>
            <RowDefinition Height="*"/>
        </Grid.RowDefinitions>
        <Label Content="Top"/>
        <Button Grid.Row="1">Click</Button>
    </Grid>
</Window>
"""

PLAIN_WPF = """<UserControl xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation">
    <Grid>
        <Button Content="A"/>
    </Grid>
</UserControl>
"""

SCRIPT = r"""
import * as cm from './cm.js';
import * as E from './codeEditor.js';
import * as D from './codeDesignModel.js';
import * as X from './codeXamlModel.js';
const T = __TEXTS__;
const st = (path) => {
  const s = cm.state.EditorState.create({ doc: T[path], extensions: [E.languageFor(cm, path).extension] });
  cm.language.ensureSyntaxTree(s, s.doc.length, 4000);
  return s;
};
const apply = (s, ch) => s.update(Array.isArray(ch) || !ch.changes ? { changes: ch } : { changes: ch.changes }).state.doc.toString();
const out = {};
const a = st('MainWindow.axaml');
const w = st('Old.xaml');
const p = st('Plain.xaml');
out.designable = ['A.axaml', 'b.xaml', 'c.html'].map((f) => D.designable(f));
out.kind = D.kindOf('Main.axaml');
out.dialects = [X.dialect('MainWindow.axaml', ''), X.dialect('Old.xaml', T['Old.xaml']), X.dialect('m.xaml', '<ContentPage xmlns="http://schemas.microsoft.com/dotnet/2021/maui">')];
out.canvasA = X.canvasHtml(cm, a, 'MainWindow.axaml');
out.canvasW = X.canvasHtml(cm, w, 'Old.xaml');
const ea = D.elements(cm, a);
const ew = D.elements(cm, w);
const ep = D.elements(cm, p);
const gA = ea.find((e) => e.tag === 'grid');
const gW = ew.find((e) => e.tag === 'grid');
const gP = ep.find((e) => e.tag === 'grid');
out.defs = { aRows: X.gridDefs(ea, gA, 'Row').sizes, aCols: X.gridDefs(ea, gA, 'Column').sizes,
             wRows: X.gridDefs(ew, gW, 'Row').sizes, wCols: X.gridDefs(ew, gW, 'Column').sizes };
out.setA = apply(a, X.setGridDefs(a, ea, gA, 'Column', 'Auto, *', 'avalonia'));
out.setW = apply(w, X.setGridDefs(w, ew, gW, 'Row', ['Auto', '*', '50'], 'wpf'));
out.addW = apply(w, X.setGridDefs(w, ew, gW, 'Column', '*, *', 'wpf'));
out.addP = apply(p, X.setGridDefs(p, ep, gP, 'Row', 'Auto,*', 'wpf'));
out.offW = apply(w, X.setGridDefs(w, ew, gW, 'Row', '', 'wpf'));
out.badSizes = X.setGridDefs(w, ew, gW, 'Row', 'tall, wide', 'wpf');
out.tracks = ['Auto', '*', '2*', '100', '0.5*'].map(X.track);
out.thick = ['4', '4,8', '1,2,3,4', 'x'].map(X.thickness);
out.brushes = ['Red', '#F00', '#80FF0000', '#112233', '{StaticResource X}'].map(X.brush);
out.inCell = [X.inCell('<Button Content="B"/>', { row: 1, col: 2 }), X.inCell('<Button/>', { row: 0, col: 0 }), X.inCell('<Button/>', null)];
const tb = ea.find((e) => e.tag === 'textblock');
const btn = ea.find((e) => e.tag === 'button');
const stack = ea.find((e) => e.tag === 'stackpanel');
out.parent = { tb: X.parentOf(ea, tb).rawTag, btn: X.parentOf(ea, btn).rawTag, root: X.parentOf(ea, ea[0]) };
out.home = X.home(ea).rawTag;
out.groupsTb = X.propertyGroups(tb, X.parentOf(ea, tb), 'avalonia').map((g) => g.group);
out.groupsBtn = X.propertyGroups(btn, stack, 'wpf').map((g) => [g.group, g.props.map((x) => x.name)]);
out.groupsStack = X.propertyGroups(stack, gA, 'avalonia').map((g) => g.group);
out.words = ['textblock', 'button', 'tabitem', 'grid'].map((t) => X.wordsAttr({ tag: t }));
out.palA = X.palette('avalonia').flatMap((g) => g.items.map((i) => i.html.split('\n')[0]));
out.palW = X.palette('wpf').flatMap((g) => g.items.map((i) => i.html.split('\n')[0]));
out.proj = [X.projectFileFor(['App/App.csproj', 'App/Views/MainWindow.axaml', 'Other/O.csproj', 'x.csproj'], 'App/Views/MainWindow.axaml'),
            X.projectFileFor(['README.md'], 'MainWindow.axaml')];
// Every palette item drops into the Grid as XAML the parser reads without errors.
let bad = 0;
for (const g of X.palette('avalonia')) for (const it of g.items) {
  const put = D.insert(a, gA, 'inside', it.html);
  const s2 = a.update({ changes: put.changes }).state;
  cm.language.ensureSyntaxTree(s2, s2.doc.length, 4000);
  cm.language.syntaxTree(s2).iterate({ enter: (n) => { if (n.type.isError) bad += 1; } });
}
out.paletteErrors = bad;
console.log(JSON.stringify(out));
"""


@pytest.fixture(scope="module")
def result(tmp_path_factory):
    d = tmp_path_factory.mktemp("xaml")
    shutil.copy(ROOT / "static" / "lib" / "codemirror" / "codemirror.min.js", d / "cm.js")
    for name in ("codeEditor.js", "codeFeel.js", "codeDesignModel.js", "codeXamlModel.js"):
        shutil.copy(JS / name, d / name)
    (d / "util").mkdir()
    shutil.copy(JS / "util" / "escapeHtml.js", d / "util" / "escapeHtml.js")
    texts = {"MainWindow.axaml": AVALONIA, "Old.xaml": WPF, "Plain.xaml": PLAIN_WPF}
    (d / "run.mjs").write_text(SCRIPT.replace("__TEXTS__", json.dumps(texts)), encoding="utf-8")
    done = subprocess.run(["node", str(d / "run.mjs")], capture_output=True, text=True, timeout=120, cwd=d)
    assert done.returncode == 0, done.stderr[-3000:]
    return json.loads(done.stdout.strip().splitlines()[-1])


def test_xaml_files_open_in_the_design_tab(result):
    assert result["designable"] == [True, True, True]
    assert result["kind"] == "xaml"
    assert result["dialects"] == ["avalonia", "wpf", "maui"]


def test_the_window_is_drawn_with_its_title_and_every_control_marked(result):
    html = result["canvasA"]
    assert '<div class="xw-title">Demo &amp; co</div>' in html
    assert "width:480px" in html and "height:320px" in html
    for start in (AVALONIA.index("<Window"), AVALONIA.index("<Grid"), AVALONIA.index("<TextBlock"),
                  AVALONIA.index("<StackPanel"), AVALONIA.index("<Button"), AVALONIA.index("<TextBox")):
        assert f'data-pd="{start}"' in html, start


def test_the_grid_is_drawn_with_its_rows_columns_and_cells(result):
    html = result["canvasA"]
    assert "grid-template-rows:auto minmax(0, 1fr) 100px" in html
    assert "grid-template-columns:minmax(0, 1fr) minmax(0, 2fr)" in html
    assert "data-pd-grid" in html
    assert "grid-row:1 / span 1;grid-column:1 / span 2" in html      # the TextBlock across both
    assert "grid-row:3 / span 1;grid-column:2 / span 1" in html      # the TextBox in the last cell
    assert "margin:8px 4px 8px 4px" in html                          # Margin="4,8"


def test_controls_are_drawn_as_the_html_closest_to_them(result):
    html = result["canvasA"]
    assert "font-weight:700" in html and "color:#FF000080" in html   # Bold, #AARRGGBB
    assert 'class="xw-stack h"' in html and "gap:6px" in html
    assert '<span data-pd-expr>{Binding Go}</span>' in html          # a binding shows as itself
    assert 'type="checkbox" tabindex="-1" checked' in html and "Remember" in html
    assert 'placeholder="Name"' in html                              # Watermark
    assert 'data-pd-component="Fancy:Widget"' in html               # a control Pantheon doesn't know
    assert html.count("data-pd-leaf") >= 4                           # drops go beside a control


def test_wpf_property_element_rows_are_read_and_drawn(result):
    assert result["defs"]["wRows"] == ["Auto", "*"]
    assert result["defs"]["wCols"] == []
    assert "grid-template-rows:auto minmax(0, 1fr)" in result["canvasW"]
    assert "<RowDefinition" not in result["canvasW"]                 # not drawn as controls
    assert '<label data-pd=' in result["canvasW"] and ">Top</label>" in result["canvasW"]
    assert ">Click</button>" in result["canvasW"]


def test_grid_rows_and_columns_are_written_in_the_form_the_file_uses(result):
    assert result["defs"]["aRows"] == ["Auto", "*", "100"]
    assert result["defs"]["aCols"] == ["*", "2*"]
    assert 'ColumnDefinitions="Auto,*"' in result["setA"]
    assert ('<RowDefinition Height="Auto"/>' in result["setW"] and '<RowDefinition Height="50"/>' in result["setW"]
            and result["setW"].count("<Grid.RowDefinitions>") == 1)
    added = result["addW"]
    assert "<Grid.ColumnDefinitions>" in added and added.count('<ColumnDefinition Width="*"/>') == 2
    assert added.index("<Grid.ColumnDefinitions>") < added.index('<Label Content="Top"/>')
    assert "<Grid.RowDefinitions>" in result["addP"] and 'Height="Auto"' in result["addP"]
    assert "<Grid.RowDefinitions>" not in result["offW"] and "<RowDefinition" not in result["offW"]
    assert result["badSizes"] is None


def test_sizes_thicknesses_and_brushes(result):
    assert result["tracks"] == ["auto", "minmax(0, 1fr)", "minmax(0, 2fr)", "100px", "minmax(0, 0.5fr)"]
    assert result["thick"] == ["4px 4px 4px 4px", "8px 4px 8px 4px", "2px 3px 4px 1px", None]
    assert result["brushes"] == ["red", "#F00", "#FF000080", "#112233", None]


def test_a_drop_into_a_cell_writes_its_row_and_column(result):
    assert result["inCell"] == ['<Button Grid.Row="1" Grid.Column="2" Content="B"/>', "<Button/>", "<Button/>"]


def test_the_panel_offers_what_fits_the_control_and_where_it_sits(result):
    assert result["parent"] == {"tb": "Grid", "btn": "StackPanel", "root": None}
    assert result["home"] == "Grid"
    assert "Grid cell" in result["groupsTb"]
    groups = dict(result["groupsBtn"])
    assert "Grid cell" not in groups
    assert "Visibility" in groups["Behaviour"] and "ToolTip" in groups["Behaviour"]
    assert "Stack" in result["groupsStack"] and "Grid cell" in result["groupsStack"]
    assert result["words"] == ["Text", "Content", "Header", None]


def test_the_palette_fits_the_dialect_and_parses(result):
    assert '<Grid RowDefinitions="Auto,*" ColumnDefinitions="*,*">' in result["palA"]
    assert "<Grid>" in result["palW"]
    assert any("Spacing" in x for x in result["palA"]) and not any("Spacing" in x for x in result["palW"])
    assert any("ToggleSwitch" in x for x in result["palA"]) and not any("ToggleSwitch" in x for x in result["palW"])
    assert result["paletteErrors"] == 0


def test_run_the_app_finds_the_project_file_above_the_xaml(result):
    assert result["proj"] == ["App/App.csproj", None]


def test_the_frame_marks_leaves_and_names_a_grid_cell():
    text = (ROOT / "src" / "code_design.py").read_text()
    assert "t.hasAttribute('data-pd-leaf') ||" in text
    assert "function cellAt(t, x, y)" in text and "cell: cell" in text
    view = (JS / "codeDesign.js").read_text()
    assert "X.inCell(d.what.item.html, cell)" in view and "setCell(el0, cell)" in view
    assert "dotnet run --project" in view
    win = (JS / "codeWindow.js").read_text()
    assert "run: (cmd) => (_term ? _term.run(cmd) : false)," in win
