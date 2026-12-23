# SPDX-License-Identifier: AGPL-3.0-or-later
"""`code-ide` P36: the WinForms designer.

The plan: "`Form.Designer.cs`: read `InitializeComponent`, draw the form, drag
controls, set properties and anchors, write the generated code back in the
shape Visual Studio writes it, so the file still opens in Visual Studio."

Driven under node against `static/js/codeWinFormsModel.js`, with a designer
file in each of the two shapes Visual Studio writes: the classic one
(`this.okButton = new System.Windows.Forms.Button();`) and the .NET
designer's since 2022 (`button1 = new Button();`). Each change is checked
against the exact text Visual Studio would have written.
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

MODERN = """namespace WinFormsApp1
{
    partial class Form1
    {
        private System.ComponentModel.IContainer components = null;

        #region Windows Form Designer generated code

        private void InitializeComponent()
        {
            button1 = new Button();
            panel1 = new Panel();
            textBox1 = new TextBox();
            panel1.SuspendLayout();
            SuspendLayout();
            // 
            // button1
            // 
            button1.Anchor = AnchorStyles.Top | AnchorStyles.Right;
            button1.Location = new Point(12, 12);
            button1.Name = "button1";
            button1.Size = new Size(94, 29);
            button1.TabIndex = 0;
            button1.Text = "Say \\"hi\\"";
            button1.UseVisualStyleBackColor = true;
            button1.Click += button1_Click;
            // 
            // panel1
            // 
            panel1.Controls.Add(textBox1);
            panel1.Location = new Point(12, 60);
            panel1.Name = "panel1";
            panel1.Size = new Size(250, 125);
            panel1.TabIndex = 1;
            // 
            // textBox1
            // 
            textBox1.Location = new Point(8, 8);
            textBox1.Name = "textBox1";
            textBox1.Size = new Size(125, 27);
            textBox1.TabIndex = 0;
            // 
            // Form1
            // 
            AutoScaleDimensions = new SizeF(8F, 20F);
            AutoScaleMode = AutoScaleMode.Font;
            ClientSize = new Size(800, 450);
            Controls.Add(panel1);
            Controls.Add(button1);
            Name = "Form1";
            Text = "Form1";
            panel1.ResumeLayout(false);
            panel1.PerformLayout();
            ResumeLayout(false);
        }

        #endregion

        private Button button1;
        private Panel panel1;
        private TextBox textBox1;
    }
}
"""

CLASSIC = (Path(__file__).parent / "fixtures" / "winforms_classic.Designer.cs")

SCRIPT = r"""
import * as W from './codeWinFormsModel.js';
const T = __TEXTS__;
const apply = (txt, ch) => { let o = txt; for (const c of [...ch].sort((a, b) => b.from - a.from)) o = o.slice(0, c.from) + c.insert + o.slice(c.to); return o; };
const body = (t) => t.slice(t.indexOf('InitializeComponent()'));
const out = {};
const m = W.read(T.modern);
const c = W.read(T.classic);
out.read = {
  modern: { style: m.style, form: m.form.name, controls: m.controls.map((x) => [x.name, x.type, x.parent]),
            props: Object.keys(m.byName.get('button1').props), client: W.pair(m.form.props.ClientSize.expr),
            bounds: W.bounds(m.byName.get('button1')), text: W.str(m.byName.get('button1').props.Text.expr) },
  classic: { style: c.style, form: c.form.name, controls: c.controls.map((x) => [x.name, x.type, x.parent]),
             bounds: W.bounds(c.byName.get('okButton')) },
  none: W.read('class A { void Other() {} }'),
};
out.moved = body(apply(T.modern, W.setProps(m, 'button1', { Location: W.point(m, 40, 20), Size: W.size(m, 100, 30) })));
out.movedClassic = body(apply(T.classic, W.setProps(c, 'okButton', { Location: W.point(c, 10, 10) })));
out.newProp = body(apply(T.modern, W.setProp(m, 'textBox1', 'PlaceholderText', W.lit('Your name'))));
out.formProp = body(apply(T.modern, W.setProp(m, null, 'StartPosition', 'FormStartPosition.CenterScreen')));
out.formBack = body(apply(T.modern, W.setProp(m, null, 'BackColor', W.colorExpr(m, 'White'))));
out.gone = body(apply(T.modern, W.setProp(m, 'button1', 'UseVisualStyleBackColor', null)));
out.anchors = {
  modernDefault: W.anchor(m, ['Top', 'Left']), modernTwo: W.anchor(m, ['Right', 'Bottom']),
  classicOne: W.anchor(c, ['Right']), classicThree: W.anchor(c, ['Top', 'Left', 'Right']),
};
out.add = apply(T.modern, W.addControl(m, 'CheckBox', 'panel1', 10, 50).changes);
out.addForm = apply(T.modern, W.addControl(m, 'Button', null, 12, 200).changes);
out.addPicture = apply(T.classic, W.addControl(c, 'PictureBox', null, 12, 40).changes);
out.removed = apply(T.modern, W.removeControl(m, 'panel1'));
out.renamed = apply(T.classic, W.renameControl(c, 'nameBox', 'userName'));
out.badRename = [W.renameControl(c, 'nameBox', 'okButton'), W.renameControl(c, 'nameBox', '2x')];
out.controlAt = [W.controlAt(m, T.modern.indexOf('textBox1.Size')).name, W.controlAt(m, T.modern.indexOf('ClientSize')), W.controlAt(m, T.modern.indexOf('private Panel')).name];
out.values = { colors: ['Color.Red', 'SystemColors.Control', 'Color.FromArgb(10, 20, 30)', 'System.Drawing.Color.FromArgb(((int)(((byte)(255)))), ((int)(((byte)(128)))), ((int)(((byte)(0)))))'].map(W.color),
  font: W.font('new Font("Segoe UI", 12F, FontStyle.Bold, GraphicsUnit.Point)'), lit: W.lit('a "b"\\c\nd'),
  str: W.str('"a \\"b\\" c"'), names: W.nameFor(m, 'Button') };
console.log(JSON.stringify(out));
"""


@pytest.fixture(scope="module")
def result(tmp_path_factory):
    d = tmp_path_factory.mktemp("winforms")
    shutil.copy(JS / "codeWinFormsModel.js", d / "codeWinFormsModel.js")
    texts = {"modern": MODERN, "classic": CLASSIC.read_text()}
    (d / "run.mjs").write_text(SCRIPT.replace("__TEXTS__", json.dumps(texts)), encoding="utf-8")
    done = subprocess.run(["node", str(d / "run.mjs")], capture_output=True, text=True, timeout=120, cwd=d)
    assert done.returncode == 0, done.stderr[-3000:]
    return json.loads(done.stdout.strip().splitlines()[-1])


def test_both_shapes_are_read(result):
    m = result["read"]["modern"]
    assert m["style"]["self"] is False and m["style"]["qualified"] is False
    assert m["form"] == "Form1"
    assert m["controls"] == [["button1", "Button", None], ["panel1", "Panel", None], ["textBox1", "TextBox", "panel1"]]
    assert m["props"] == ["Anchor", "Location", "Name", "Size", "TabIndex", "Text", "UseVisualStyleBackColor"]
    assert m["client"] == [800, 450]
    assert m["bounds"] == {"x": 12, "y": 12, "w": 94, "h": 29, "dock": "None", "anchor": ["Top", "Right"]}
    assert m["text"] == 'Say "hi"'
    c = result["read"]["classic"]
    assert c["style"]["self"] is True and c["style"]["qualified"] is True
    assert c["form"] == "MainForm"
    assert c["controls"] == [["okButton", "Button", None], ["nameBox", "TextBox", None]]
    assert c["bounds"]["anchor"] == ["Bottom", "Right"]
    assert result["read"]["none"]["ok"] is False


def test_a_move_and_a_resize_rewrite_the_two_statements(result):
    assert "            button1.Location = new Point(40, 20);\n            button1.Name" in result["moved"]
    assert "            button1.Size = new Size(100, 30);\n" in result["moved"]
    assert "this.okButton.Location = new System.Drawing.Point(10, 10);" in result["movedClassic"]


def test_a_new_property_goes_in_alphabetical_order(result):
    assert ('            textBox1.Name = "textBox1";\n            textBox1.PlaceholderText = "Your name";\n'
            '            textBox1.Size = new Size(125, 27);') in result["newProp"]
    assert ('            Name = "Form1";\n            StartPosition = FormStartPosition.CenterScreen;\n'
            '            Text = "Form1";') in result["formProp"]
    assert ('            AutoScaleMode = AutoScaleMode.Font;\n            BackColor = Color.White;\n'
            '            ClientSize = new Size(800, 450);') in result["formBack"]
    assert "UseVisualStyleBackColor" not in result["gone"].split("// panel1")[0]


def test_anchors_are_written_in_each_shape(result):
    a = result["anchors"]
    assert a["modernDefault"] is None
    assert a["modernTwo"] == "AnchorStyles.Bottom | AnchorStyles.Right"
    assert a["classicOne"] == "((System.Windows.Forms.AnchorStyles)(System.Windows.Forms.AnchorStyles.Right))"
    assert a["classicThree"] == ("((System.Windows.Forms.AnchorStyles)(((System.Windows.Forms.AnchorStyles.Top"
                                 " | System.Windows.Forms.AnchorStyles.Left) \n            | System.Windows.Forms.AnchorStyles.Right)))")


def test_a_new_control_is_written_as_visual_studio_writes_one(result):
    got = result["add"]
    assert "            textBox1 = new TextBox();\n            checkBox1 = new CheckBox();\n            panel1.SuspendLayout();" in got
    assert "            panel1.Controls.Add(checkBox1);\n            panel1.Controls.Add(textBox1);" in got
    block = ("            // \n            // checkBox1\n            // \n"
             "            checkBox1.AutoSize = true;\n            checkBox1.Location = new Point(10, 50);\n"
             '            checkBox1.Name = "checkBox1";\n            checkBox1.Size = new Size(101, 24);\n'
             "            checkBox1.TabIndex = 1;\n"
             '            checkBox1.Text = "checkBox1";\n            checkBox1.UseVisualStyleBackColor = true;\n'
             "            // \n            // Form1\n")
    assert block in got
    assert "        private TextBox textBox1;\n        private CheckBox checkBox1;\n" in got
    form = result["addForm"]
    assert "            Controls.Add(button2);\n            Controls.Add(panel1);\n            Controls.Add(button1);" in form
    assert "            button2.Size = new Size(94, 29);" in form       # the form's 8F, 20F scale


def test_a_control_that_takes_begininit_gets_it(result):
    got = result["addPicture"]
    assert ("            this.pictureBox1 = new System.Windows.Forms.PictureBox();\n"
            "            ((System.ComponentModel.ISupportInitialize)(this.pictureBox1)).BeginInit();\n"
            "            this.SuspendLayout();") in got
    assert ("            ((System.ComponentModel.ISupportInitialize)(this.pictureBox1)).EndInit();\n"
            "            this.ResumeLayout(false);") in got
    assert "this.pictureBox1.Size = new System.Drawing.Size(100, 50);" in got   # the classic 6F, 13F scale
    assert "        private System.Windows.Forms.PictureBox pictureBox1;\n" in got


def test_removing_a_panel_takes_what_it_holds_and_nothing_else(result):
    got = result["removed"]
    for gone in ("panel1", "textBox1"):
        assert gone not in got, gone
    assert "button1.Click += button1_Click;" in got and "private Button button1;" in got
    assert "            Controls.Add(button1);\n            Name = \"Form1\";" in got
    assert "//" + " \n            // \n" not in got   # no orphaned header


def test_a_rename_reaches_every_statement_and_the_field(result):
    got = result["renamed"]
    assert "nameBox" not in got
    assert 'this.userName.Name = "userName";' in got and "private System.Windows.Forms.TextBox userName;" in got
    assert "            // userName\n" in got
    assert result["badRename"] == [None, None]


def test_the_cursor_names_the_control_it_is_in(result):
    assert result["controlAt"] == ["textBox1", None, "panel1"]


def test_values_are_read_and_written(result):
    v = result["values"]
    assert v["colors"] == ["red", "#f0f0f0", "rgb(10,20,30)", "rgb(255,128,0)"]
    assert v["font"] == {"family": "Segoe UI", "size": 12, "bold": True, "italic": False}
    assert v["lit"] == '"a \\"b\\"\\\\c\\r\\nd"'
    assert v["str"] == 'a "b" c'
    assert v["names"] == "button2"


def test_the_window_opens_the_winforms_designer_for_a_designer_file():
    model = (JS / "codeDesignModel.js").read_text()
    assert "\\.designer\\.cs" in model and "'winforms'" in model
    win = (JS / "codeWindow.js").read_text()
    assert "const make = DM.kindOf(doc.of) === 'winforms' ? winformsView : designView;" in win
    view = (JS / "codeWinForms.js").read_text()
    for what in ("startMove", "startResize", "W.addControl", "W.removeControl", "W.renameControl", "W.anchor(r,"):
        assert what in view, what
