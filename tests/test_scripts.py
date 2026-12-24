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


def test_provenance_flags_made_up_codes_clauses_and_repeats(tmp_path):
  openpyxl = __import__("pytest").importorskip("openpyxl")
  if subprocess.run(["python3", "-c", "import openpyxl"], capture_output=True).returncode:
    __import__("pytest").skip("the container-side python3 has no openpyxl")
  proj, out = tmp_path / "project", tmp_path / "output"
  proj.mkdir(); out.mkdir()
  (proj / "catalogue.csv").write_text("deck_code,capacity\nB36-20,450\nB36-18,600\n")
  (proj / "criteria.md").write_text("Section 4.2: use 0.6W for ASD.\n")
  wb = openpyxl.Workbook()
  ws = wb.active; ws.title = "Deck"
  for row in (["zone", "deck_code", "shear_plf"], ["Z1", "B36-20", 50.0], ["Z2", "D1", 50.0],
              ["Z3", "B36-18", 50.0], ["Z4", "B36-20", 50.0]):
    ws.append(row)
  reg = wb.create_sheet("Register")
  for row in (["document", "clause", "requirement"], ["criteria.md", "4.2", "ASD"],
              ["criteria.md", "9.9", "made up"], ["nowhere.pdf", "1", "made up"]):
    reg.append(row)
  wb.save(out / "schedule.xlsx")
  with zipfile.ZipFile(out / "submission.zip", "w") as z:
    z.write(out / "schedule.xlsx", "schedule.xlsx")
  got = json.loads(run(harness.PROVENANCE_PY, json.dumps([str(out / "submission.zip")]),
                       json.dumps([str(tmp_path)]), json.dumps([str(out)])))
  text = "\n".join(got)
  assert "D1 not found" in text and "B36-20" not in text.split("D1")[0]
  assert "'9.9' does not appear" in text and "'4.2'" not in text
  assert "'nowhere.pdf', which is not a project document" in text
  assert "shear_plf: all 4 rows are 50" in text


def test_brief_outputs_finds_task_folder_and_exact_zip():
  brief = (
      "You are working in `/filesystem/dc_x__blind`. Write the final deliverable to "
      "`/filesystem/dc_x__blind/output/submission.zip`.\n"
      "write your deliverable to `/filesystem/dc_x__blind/output/submission.zip`."
  )
  root, outs = harness.brief_outputs(brief)
  assert root == "/filesystem/dc_x__blind"
  assert outs == ["/filesystem/dc_x__blind/output/submission.zip"]
  assert harness.brief_outputs("no paths here") == ("", [])


def test_numbers_in_one_spelling_per_number():
  assert harness.numbers_in("cap 1,980 plf, G' 32.60, D20-36/9-4, -0.21") >= {"1980", "32.6", "0.21"}
  assert harness.canon("1980.0") == harness.canon(1980) == "1980"


def test_provenance_flags_typed_numbers_mixed_rows_wrong_citations_and_stale_copies(tmp_path):
  openpyxl = __import__("pytest").importorskip("openpyxl")
  if subprocess.run(["python3", "-c", "import openpyxl"], capture_output=True).returncode:
    __import__("pytest").skip("the container-side python3 has no openpyxl")
  proj, out = tmp_path / "project", tmp_path / "output"
  proj.mkdir(); out.mkdir()
  (proj / "deck_catalogue.csv").write_text(
      "deck_code,capacity_plf,unit_cost\nD22-36/7-4,1980,3.95\nD20-36/9-4,2980,4.77\n")
  (proj / "AHJ_Letter.md").write_text("Basic wind speed V: 115 mph.\n")
  (proj / "TS-2026-02_Topo_Study.md").write_text("1. Setting: the ground rises 190 ft.\n")
  wb = openpyxl.Workbook()
  ws = wb.active; ws.title = "DeckZones"
  for row in (["zone", "deck_code", "capacity_plf", "cost_usd"],
              ["Z1", "D20-36/9-4", 1980, 15000], ["Z2", "D22-36/7-4", 1980, 7821]):
    ws.append(row)
  reg = wb.create_sheet("Register")
  for row in (["document", "clause", "requirement", "value"],
              ["TS 2026 02", "1", "wind speed", 115], ["AHJ_Letter.md", "", "wind speed", "115 mph"]):
    reg.append(row)
  wb.save(out / "schedule.xlsx")
  with zipfile.ZipFile(out / "submission.zip", "w") as z:
    z.write(out / "schedule.xlsx", "schedule.xlsx")
    z.write(out / "schedule.xlsx", "filesystem/task/output/schedule.xlsx")
  # 15000 was typed by the model before any tool printed it; 7821 came out of a calculation
  got = json.loads(run(harness.PROVENANCE_PY, json.dumps([str(out / "submission.zip")]),
                       json.dumps([str(tmp_path)]), json.dumps([str(out)]), json.dumps(["15000"])))
  text = "\n".join(got)
  assert "typed by hand" in text and "cost_usd = 15000" in text and "7821" not in text
  assert "row D20-36/9-4 has capacity_plf = 1980, which the catalogue gives for D22-36/7-4" in text
  assert "row D22-36/7-4" not in text
  assert "value 115 is not in TS 2026 02; the same number appears in AHJ_Letter.md" in text
  assert "value 115 mph is not in AHJ_Letter.md" not in text
  assert "second copies in subfolders (filesystem/task/output/schedule.xlsx)" in text
