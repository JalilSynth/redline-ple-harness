"""Unit tests for Redline's container scripts and reply parsing (no model, no Docker)."""

import json
import pathlib
import subprocess
import sys
import zipfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
import harness  # noqa: E402


def run(script, *args):
  return subprocess.run(harness.py(script, *args), shell=True, capture_output=True, text=True,
                        executable="/bin/bash", check=True).stdout


def test_parse_json_variants():
  assert harness.parse_json('```json\n{"a": 1}\n```') == {"a": 1}
  assert harness.parse_json('Here: {"verdict": "issue"} thanks') == {"verdict": "issue"}
  assert harness.parse_json("no json") is None


def test_gate_flags_missing_empty_and_bad_formats(tmp_path):
  marker = tmp_path / "t0"
  marker.touch()
  (tmp_path / "ok.md").write_text("# memo")
  (tmp_path / "empty.txt").write_text("")
  (tmp_path / "bad.docx").write_text("not a zip")
  with zipfile.ZipFile(tmp_path / "good.docx", "w") as z:
    z.writestr("[Content_Types].xml", "<Types/>")
  (tmp_path / "m.ifc").write_text("ISO-10303-21;\nHEADER;\nEND-ISO-10303-21;\n")
  items = [{"path": str(tmp_path / n)} for n in ("ok.md", "empty.txt", "bad.docx", "good.docx", "m.ifc", "none.pdf")]
  got = {pathlib.Path(r["path"]).name: r for r in json.loads(run(harness.GATE_PY, json.dumps(items), str(marker)))}
  assert got["ok.md"]["ok"] and got["good.docx"]["ok"] and got["m.ifc"]["ok"]
  assert not got["empty.txt"]["ok"] and not got["bad.docx"]["ok"]
  assert got["none.pdf"]["why"] == "missing"


def test_digest_reads_docx_and_zip(tmp_path):
  marker = tmp_path / "t0"
  marker.touch()
  with zipfile.ZipFile(tmp_path / "memo.docx", "w") as z:
    z.writestr("[Content_Types].xml", "<Types/>")
    z.writestr("word/document.xml", "<w:document><w:p><w:t>Settlement 23 mm</w:t></w:p></w:document>")
  with zipfile.ZipFile(tmp_path / "submission.zip", "w") as z:
    z.writestr("design_basis.md", "Bearing pressure 150 kPa")
  out = run(harness.DIGEST_PY, json.dumps([str(tmp_path) + "/"]), str(marker), "20000")
  assert "Settlement 23 mm" in out and "Bearing pressure 150 kPa" in out


def test_recon_lists_files(tmp_path):
  (tmp_path / "a.csv").write_text("x\n1\n")
  out = run(harness.RECON_PY, json.dumps([str(tmp_path)]))
  assert "FILES: 1" in out and "a.csv" in out and "PYTHON" in out
