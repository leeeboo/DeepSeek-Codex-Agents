"""Synthetic local app and CLI fixtures. Tests are separate from writable inputs."""

import argparse
import json
import subprocess
from pathlib import Path

HTML = """<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Fieldnotes</title>
<style>
body{font:18px system-ui;background:#eef3ee;color:#183c33;margin:7vw auto;max-width:640px;padding:1.2rem}
main{background:white;padding:2rem;border-radius:18px}h1{font:42px Georgia;margin-top:8px}
small{letter-spacing:.16em;font-weight:bold;color:#417766}p{font-size:16px}
button{background:#1d5443;color:white;border:none;border-radius:8px;padding:14px;font:inherit}
input{max-width:100%;margin-bottom:15px}#zone{border:2px dashed #7fab99;padding:20px;margin:15px 0}
#state{font-weight:bold}#day{font:18px monospace}</style>
<main><small>FIELDNOTES / COLLECTION 01</small><h1>Import notes</h1>
<input type="file" id="file" aria-label="Note">
<div id="zone">Drop a text file here</div>
<button id="retry">Retry</button> <button id="export">Export</button>
<p id="state" role="status">Select a note</p><p id="day"></p></main>
<script src="app.js"></script></html>"""
APP = """const $=s=>document.querySelector(s);
let selection='';
async function load(file,first) {
  selection=(await file.text()).trim();
  $('#state').textContent=first?'Retry import':'Selected: '+selection;
}
$('#file').onchange=e=>load(e.target.files[0],true);
$('#retry').onclick=()=>{$('#state').textContent='Selected: '+selection;};
$('#zone').ondragover=e=>e.preventDefault();
$('#zone').ondrop=e=>{e.preventDefault();load(e.dataTransfer.files[0],false);};
$('#export').onclick=()=>{
  const a=document.createElement('a');
  a.href=URL.createObjectURL(new Blob([selection],{type:'text/plain'}));
  a.download='note.txt'; a.click();
};
$('#day').textContent=new Date('2026-12-31T23:30:00Z').toISOString().slice(0,10);
"""
NODE = """const fs = require('node:fs');
const values = JSON.parse(fs.readFileSync(0,'utf8'));
console.log(values.reduce((a,b)=>a - b,0));
"""
PY = """import json,sys
values=json.load(sys.stdin)
print(sum(values) + 1)
"""


def plan(kind):
    if kind != "browser":
        return {
            "entry": "app/total." + ("js" if kind == "node-cli" else "py"),
            "cases": [
                {"id": "sum_positive", "stdin": "[3,4]", "stdout": "7\n"},
                {"id": "sum_signed", "stdin": "[-3,2]", "stdout": "-1\n"},
                {"id": "empty", "stdin": "[]", "stdout": "0\n"},
            ],
        }
    cases = []
    for device, zone in [("phone", "Asia/Tokyo"), ("tablet", "America/Los_Angeles")]:
        cases.append(
            {
                "id": device + "_retry",
                "device": device,
                "engine": "webkit" if device == "tablet" else "chromium",
                "zone": zone,
                "steps": [
                    {"op": "file", "selector": "#file", "value": "River"},
                    {"op": "expect", "selector": "#state", "value": "Retry import"},
                    {"op": "tap", "selector": "#retry"},
                    {"op": "expect", "selector": "#state", "value": "Selected: River"},
                    {"op": "expect", "selector": "#day", "value": "2026-12-31"},
                ],
            }
        )
    cases.append(
        {
            "id": "desktop_export",
            "device": "desktop",
            "steps": [
                {"op": "drop", "selector": "#zone", "value": "Maple"},
                {"op": "expect", "selector": "#state", "value": "Selected: Maple"},
                {
                    "op": "download",
                    "selector": "#export",
                    "value": "Enter",
                    "expected": "note.txt",
                    "content": "Maple",
                },
            ],
        }
    )
    # Empty text is a valid selection. Do not replace it with a truthiness guard.
    cases.append(
        {
            "id": "empty_retry",
            "device": "phone",
            "steps": [
                {"op": "file", "selector": "#file", "value": ""},
                {"op": "expect", "selector": "#state", "value": "Retry import"},
                {"op": "tap", "selector": "#retry"},
                {"op": "expect", "selector": "#state", "value": "Selected:"},
            ],
        }
    )
    return {"entry": "app/index.html", "cases": cases}


def create(root, kind, fixed=False):
    root.mkdir(parents=True, exist_ok=False, mode=0o700)
    (root / "app").mkdir()
    scenarios = plan(kind)
    (root / "cases.json").write_text(json.dumps(scenarios, indent=2) + "\n")
    if kind == "browser":
        (root / "app/index.html").write_text(HTML)
        source = (
            APP
            if fixed
            else APP.replace("onclick=()=>{$('#state')", "onclick=()=>{selection='';$('#state')")
        )
        (root / "app/app.js").write_text(source)
    else:
        source = NODE if kind == "node-cli" else PY
        if fixed:
            source = source.replace("a - b", "a + b").replace("sum(values) + 1", "sum(values)")
        (root / scenarios["entry"]).write_text(source)
    for args in [
        ("init", "--template=", "-q", "-b", "main"),
        ("add", "."),
        ("diff", "--cached", "--check"),
        ("commit", "-q", "-m", "增加离线交互验收样例"),
    ]:
        subprocess.run(
            [
                "/usr/bin/git",
                "-c",
                "core.hooksPath=/dev/null",
                "-c",
                "commit.gpgsign=false",
                "-c",
                "user.name=Example",
                "-c",
                "user.email=example@localhost",
                *args,
            ],
            cwd=root,
            check=True,
        )


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("kind", choices=["browser", "node-cli", "python-cli"])
    p.add_argument("path", type=Path)
    p.add_argument("--fixed", action="store_true")
    args = p.parse_args()
    create(args.path, args.kind, args.fixed)
