"""Redline: a check-before-you-stamp agent harness for PLE.

Engineering offices do not issue a drawing or a calculation package straight
from the designer's desk: a checker marks it up in red against the brief first,
and only then is it stamped. Redline runs the same workflow around a single
tool-calling model:

  0. recon     deterministic, no model call: inventory the task files and the
               tools installed in the container
  1. register  one model call: turn the brief into a requirements register
               (deliverables with paths and formats, constraints flagged hard
               or soft, how each one can be verified)
  2. work      the tool-calling loop from `engine.py`, primed with the recon
               report and the register, under a turn budget
  3. gate      deterministic, no model call: every registered deliverable
               exists, is non-empty and opens as the format it claims to be
  4. check     one model call with a fresh context (no worker history): an
               independent checker reads the deliverables' extracted text
               against the register and returns redlines
  5. fix       redlines go back to the worker; steps 2 to 4 repeat while the
               budget allows
  6. stamp     the final message lists every deliverable and the register's
               status, because rubric graders read it beside the files

Every model call is tagged with its phase, so token use per phase is logged at
the end of each task (`redline-telemetry {...}` in the run log) and the
score-vs-cost analysis in `analysis/` can attribute cost to each phase.

The budget is set with `REDLINE_PROFILE` (`lean`, `standard`, `deep`) and can
be overridden piece by piece (`REDLINE_MAX_TURNS`, `REDLINE_CHECK_ROUNDS`,
`REDLINE_RECON`, `REDLINE_REGISTER`, `REDLINE_GATE`) for ablations.
"""

from __future__ import annotations

import base64
import json
import os
import re
import posixpath
import shlex
import time
from typing import Any

import engine
import taskbridge

# an absolute output path the brief names, e.g. /filesystem/<task>/output/submission.zip
OUTPUT_RE = re.compile(r"(/[^\s`'\"()<>]+?)/output/([^\s`'\"()<>]*[^\s`'\"()<>.,;:])")


def brief_outputs(text: str) -> tuple[str, list[str]]:
  """The task folder and the output files that the brief names.

  The kit's working folder can be a parent of the task folder, so a relative
  `output/submission.zip` written from there lands outside the graded place.
  """
  roots, outs = [], []
  for m in OUTPUT_RE.finditer(text or ""):
    roots.append(m.group(1))
    outs.append(m.group(1) + "/output/" + m.group(2))
  root = max(set(roots), key=roots.count) if roots else ""
  return root, list(dict.fromkeys(o for o in outs if not o.endswith("/")))

# a number as written in a document or a command: 1980, 1,980, 32.6, -0.21
NUM_RE = re.compile(r"(?<![A-Za-z0-9_.])-?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?![0-9])")


def canon(value: Any) -> str:
  """One spelling per number: 1,980 / 1980.0 / -1980 all become '1980'."""
  try:
    return "%.6g" % abs(float(str(value).replace(",", "")))
  except ValueError:
    return ""


def numbers_in(text: str) -> set[str]:
  return {canon(m.group(0)) for m in NUM_RE.finditer(text or "")} - {""}


PROFILES = {
    # turns: tool-calling turns of the worker across all rounds
    # rounds: checker rounds (0 = no checker, gate only)
    "lean": {"turns": 80, "rounds": 0},
    "standard": {"turns": 400, "rounds": 1},
    "deep": {"turns": 400, "rounds": 2},
}
PROFILE = os.environ.get("REDLINE_PROFILE", "standard").strip().lower()
_P = PROFILES.get(PROFILE, PROFILES["standard"])


def _flag(name: str, default: bool) -> bool:
  value = os.environ.get(name)
  if value is None or value.strip() == "":
    return default
  return value.strip().lower() not in ("0", "false", "no", "off")


MAX_TURNS = int(os.environ.get("REDLINE_MAX_TURNS") or _P["turns"])
CHECK_ROUNDS = int(os.environ.get("REDLINE_CHECK_ROUNDS") or _P["rounds"])
USE_RECON = _flag("REDLINE_RECON", True)
USE_REGISTER = _flag("REDLINE_REGISTER", True)
USE_GATE = _flag("REDLINE_GATE", True)
# extra gate-only fix rounds when the checker is off or out of rounds
GATE_ROUNDS = int(os.environ.get("REDLINE_GATE_ROUNDS") or 1)
# do not start a checker round with less time than this left
CHECK_MIN_SEC = 900
DIGEST_CHARS = int(os.environ.get("REDLINE_DIGEST_CHARS") or 60_000)
MARKER = "/tmp/.redline_t0"
FACTS = "/tmp/redline_facts.md"
# with this share of the time left after a round, the checker gets another round
EXTRA_ROUND_SHARE = float(os.environ.get("REDLINE_EXTRA_ROUND_SHARE") or 0.35)
MAX_CHECK_ROUNDS = int(os.environ.get("REDLINE_MAX_CHECK_ROUNDS") or 4)

# ---------------------------------------------------------------- prompts --

SYSTEM = engine.SYSTEM + """

You work like a design engineer whose package goes to an independent checker before it is issued:
- A requirements register for this task is below. Treat every hard constraint as a pass/fail safety or \
feasibility check: a deliverable that breaks one is rejected outright, however good the rest is.
- Satisfy as many constraints as you can, and then improve the design objective (cost, size, margin) only \
while every hard constraint still holds.
- Show your engineering: state the code clause, formula, inputs and units behind each key number in the \
deliverable itself, and compute with python rather than by hand.
- Never invent input data. If a value is missing, say what you assumed and why in the deliverable.
- Write every deliverable early at the exact path and format required, then improve it.
- Every code, section, product or deck type you put in a deliverable must be copied from a project catalogue or \
schedule, and every clause you cite must appear word for word in the document you name. A row you cannot back up \
is worse than no row: registers are scored on precision. If you cannot trace a code, clause or value to a project \
document or to your own calculation, do not fill the gap: leave it out, and list it under "Unresolved" in your \
summary and in the narrative deliverable, with what you searched.
- Never leave placeholder numbers (round guesses, one value repeated down a column). Compute each value, and check \
its order of magnitude against a hand estimate (for example total load = pressure x area) before you write it.
- Keep a facts file at {facts}: append each input value you extract (value, units, file, page or clause) and each \
design decision as you go. Earlier turns get removed when the context fills up; this file is how you keep them.
- Use the whole time you have. Finishing early with unverified numbers scores worse than checking them.
"""

REGISTER_PROMPT = """You are the lead engineer opening a new job. Read the task brief and the recon report of the \
project files, then write the job's requirements register.

Answer with one JSON object and nothing else, in this shape:
{
  "deliverables": [{"path": "<absolute container path, or a folder ending in />", "format": "<docx|xlsx|pdf|md|\
csv|json|zip|ifc|py|txt|...>", "contents": "<what it must contain, in one line>"}],
  "constraints": [{"id": "C1", "text": "<one checkable requirement>", "hard": true, "verify": "<how a checker \
can confirm it from the deliverable>"}],
  "inputs": ["<project files that must be read before designing>"],
  "plan": ["<short ordered steps>"]
}

Rules: use only paths and facts present in the brief or the recon report; mark a constraint hard when breaking \
it makes the design unsafe, infeasible, non-compliant with a cited code or rejects the submission (wrong path, \
wrong format, missing item); list at most 30 constraints, most important first; keep every string short."""

CHECK_SYSTEM = """You are the independent checking engineer. You did not do this work, and your job is to find \
what is wrong with it before it is issued. You receive the task brief, the requirements register and the text \
extracted from the deliverables (long files are cut). Be concrete and strict, but report only problems you can \
point to in the text: missing deliverables or sections, numbers that contradict inputs or each other, unit \
errors, unjustified assumptions, code checks that were skipped, broken hard constraints.
Also hunt for placeholder work: codes or types that do not look like they come from a catalogue, round or repeated \
numbers, a single row where many are expected, and results whose order of magnitude is impossible (estimate the \
expected size of key results from the inputs, for example pressure x area for a total load, and redline anything off \
by more than a factor of 3). Mark a constraint "met" only when the extracted text shows the evidence; otherwise \
"unverified".

Answer with one JSON object and nothing else:
{
  "verdict": "issue" | "revise",
  "redlines": [{"id": "R1", "constraint": "<register id or ->", "severity": "hard" | "major" | "minor", \
"issue": "<what is wrong, citing the file>", "fix": "<what the designer must change>"}],
  "compliance": [{"id": "<register id>", "status": "met" | "not_met" | "unverified", "evidence": "<short>"}]
}
Use "issue" only when there is no hard or major redline. List at most 15 redlines, most severe first."""

PACKAGE_PROMPT = """The required deliverable is still missing:
{paths}
Write it now at exactly that absolute path, from the files and results you already have.
Do not add new numbers, codes or clauses to fill gaps: anything you could not trace to a
project document or your own calculation goes under "Unresolved". Then check the file
exists with `ls -l` on that absolute path and stop."""

FIX_PROMPT = """The checker returned the package with these redlines (gate = automatic file checks, checker = \
independent engineering review):

{redlines}

Fix every hard and major redline in the deliverables themselves, re-verify the numbers you change, and check the \
files open. Read your facts file ({facts}) first. For a provenance redline, replace the value with one you can \
trace to a project document or a calculation; if there is none, remove it and list it as unresolved. Never swap \
one guess for another. Do not rewrite parts that were not marked. When you are done, answer without calling a tool with your \
summary of the deliverables."""

# ------------------------------------------------------ container scripts --

RECON_PY = r'''
import os, sys, json, shutil, importlib.util
roots = [r for r in json.loads(sys.argv[1]) if os.path.isdir(r)]
seen, files = set(), []
for root in roots:
    for d, dirs, names in os.walk(root):
        dirs[:] = [x for x in dirs if not x.startswith('.') and x not in ('node_modules', '__pycache__', 'venv')]
        if d.count(os.sep) - root.count(os.sep) > 6:
            dirs[:] = []
        for n in names:
            p = os.path.join(d, n)
            rp = os.path.realpath(p)
            if rp in seen or n.startswith('.'):
                continue
            seen.add(rp)
            try:
                files.append((p, os.path.getsize(p)))
            except OSError:
                pass
        if len(files) > 4000:
            break
ext = {}
for p, s in files:
    e = os.path.splitext(p)[1].lower() or '(none)'
    ext[e] = ext.get(e, 0) + 1
print('FILES: %d under %s' % (len(files), ', '.join(roots)))
print('BY EXTENSION: ' + ', '.join('%s %d' % kv for kv in sorted(ext.items(), key=lambda kv: -kv[1])[:25]))
for p, s in sorted(files)[:250]:
    print('  %9d  %s' % (s, p))
if len(files) > 250:
    print('  ... %d more files' % (len(files) - 250))
mods = ['numpy', 'scipy', 'pandas', 'openpyxl', 'docx', 'pptx', 'pypdf', 'pdfplumber', 'fitz', 'reportlab',
        'matplotlib', 'ifcopenshell', 'ezdxf', 'shapely', 'networkx', 'sympy', 'pint', 'xlsxwriter', 'fpdf']
print('PYTHON %s; modules: %s' % (sys.version.split()[0],
      ', '.join(m for m in mods if importlib.util.find_spec(m)) or 'none of the usual'))
tools = ['pdftotext', 'libreoffice', 'soffice', 'pandoc', 'unzip', 'zip', 'node', 'git', 'convert']
print('CLI: ' + (', '.join(t for t in tools if shutil.which(t)) or 'none of the usual'))
'''

GATE_PY = r'''
import os, sys, json, zipfile
marker = sys.argv[2]
t0 = os.path.getmtime(marker) if os.path.exists(marker) else 0
out = []
for item in json.loads(sys.argv[1]):
    p, fmt = item['path'], (item.get('format') or '').lower().strip('.')
    r = {'path': p, 'ok': False, 'why': ''}
    try:
        if p.endswith('/'):
            new = []
            for d, _, names in os.walk(p):
                for n in names:
                    q = os.path.join(d, n)
                    if os.path.getmtime(q) >= t0:
                        new.append(q)
            r['ok'] = bool(new)
            r['why'] = '%d new or changed files' % len(new) if new else 'no file was created or changed in this folder'
            out.append(r); continue
        if not os.path.exists(p):
            r['why'] = 'missing'; out.append(r); continue
        size = os.path.getsize(p)
        if size == 0:
            r['why'] = 'empty file'; out.append(r); continue
        e = (os.path.splitext(p)[1].lower().strip('.') or fmt)
        with open(p, 'rb') as f:
            head = f.read(4096)
        if e in ('docx', 'xlsx', 'pptx'):
            z = zipfile.ZipFile(p); bad = z.testzip()
            r['ok'] = '[Content_Types].xml' in z.namelist() and bad is None
            r['why'] = 'valid Office file' if r['ok'] else 'not a valid Office (OOXML) file'
        elif e == 'zip':
            z = zipfile.ZipFile(p); bad = z.testzip(); names = z.namelist()
            r['ok'] = bad is None and bool(names)
            r['why'] = 'zip with %d entries: %s' % (len(names), ', '.join(names[:40]))
        elif e == 'pdf':
            r['ok'] = head.startswith(b'%PDF'); r['why'] = 'PDF header' if r['ok'] else 'not a PDF'
        elif e == 'json':
            json.load(open(p)); r['ok'] = True; r['why'] = 'valid JSON'
        elif e == 'py':
            compile(open(p).read(), p, 'exec'); r['ok'] = True; r['why'] = 'compiles'
        elif e == 'ifc':
            text = open(p, errors='replace').read()
            r['ok'] = 'ISO-10303-21' in text[:200] and 'END-ISO-10303-21' in text[-400:]
            r['why'] = 'IFC STEP file' if r['ok'] else 'not a complete IFC STEP file (header or END-ISO-10303-21 missing)'
        else:
            r['ok'] = True; r['why'] = '%d bytes' % size
    except Exception as exc:
        r['why'] = '%s: %s' % (type(exc).__name__, str(exc)[:200])
    out.append(r)
print(json.dumps(out))
'''

DIGEST_PY = r'''
import os, sys, json, re, zipfile, io, shutil, subprocess
paths, marker, budget = json.loads(sys.argv[1]), sys.argv[2], int(sys.argv[3])
t0 = os.path.getmtime(marker) if os.path.exists(marker) else 0
TEXT = ('.md', '.txt', '.csv', '.json', '.yaml', '.yml', '.py', '.html', '.xml', '.tex', '.ifc', '.log')
def ooxml(data, ext):
    z = zipfile.ZipFile(io.BytesIO(data)); parts = []
    if ext == '.docx':
        names = [n for n in z.namelist() if n.startswith('word/') and n.endswith('.xml') and ('document' in n or 'table' in n)]
    elif ext == '.pptx':
        names = sorted(n for n in z.namelist() if n.startswith('ppt/slides/slide'))
    else:
        try:
            import openpyxl
            wb = openpyxl.load_workbook(io.BytesIO(data), data_only=False, read_only=True)
            for ws in wb.worksheets:
                parts.append('[sheet %s]' % ws.title)
                for i, row in enumerate(ws.iter_rows(values_only=True)):
                    if i > 300: parts.append('...'); break
                    vals = ['' if v is None else str(v) for v in row]
                    if any(vals): parts.append(' | '.join(vals).rstrip(' |'))
            return '\n'.join(parts)
        except Exception:
            names = [n for n in z.namelist() if n.startswith('xl/') and n.endswith('.xml')]
    for n in names:
        s = z.read(n).decode('utf-8', 'replace')
        s = re.sub(r'</(w:p|a:p|row)>', '\n', s)
        s = re.sub(r'<[^>]+>', '', s)
        parts.append(re.sub(r'[ \t]+', ' ', s))
    return '\n'.join(parts)
def text_of(name, data):
    ext = os.path.splitext(name)[1].lower()
    try:
        if ext in ('.docx', '.xlsx', '.pptx'):
            return ooxml(data, ext)
        if ext == '.pdf':
            if shutil.which('pdftotext'):
                return subprocess.run(['pdftotext', '-layout', '-', '-'], input=data, capture_output=True, timeout=60).stdout.decode('utf-8', 'replace')
            try:
                import pypdf
                return '\n'.join((p.extract_text() or '') for p in pypdf.PdfReader(io.BytesIO(data)).pages)
            except Exception:
                return '(PDF, no text extractor in the container)'
        if ext == '.zip':
            z = zipfile.ZipFile(io.BytesIO(data)); out = ['(zip: %s)' % ', '.join(z.namelist()[:60])]
            for n in z.namelist()[:40]:
                if not n.endswith('/'):
                    out.append('--- %s :: %s ---\n%s' % (name, n, text_of(n, z.read(n))[:6000]))
            return '\n'.join(out)
        if ext in TEXT or b'\0' not in data[:4096]:
            return data.decode('utf-8', 'replace')
        return '(binary file, %d bytes)' % len(data)
    except Exception as exc:
        return '(could not read: %s)' % exc
files = []
for p in paths:
    if p.endswith('/') and os.path.isdir(p):
        for d, _, names in os.walk(p):
            for n in sorted(names):
                q = os.path.join(d, n)
                if os.path.getmtime(q) >= t0: files.append(q)
    elif os.path.isfile(p):
        files.append(p)
per = max(2000, budget // max(1, len(files)))
out = []
for q in files[:40]:
    try:
        data = open(q, 'rb').read()
    except OSError as exc:
        out.append('=== %s ===\n(unreadable: %s)' % (q, exc)); continue
    t = re.sub(r'\n{3,}', '\n\n', text_of(q, data))
    if len(t) > per:
        t = t[:per * 3 // 4] + '\n[... cut ...]\n' + t[-per // 4:]
    out.append('=== %s (%d bytes) ===\n%s' % (q, len(data), t))
print('\n\n'.join(out)[:budget] if out else '(no deliverable files found)')
'''

PROVENANCE_PY = r'''
import os, sys, json, re, zipfile, io, shutil, subprocess
deliv, roots, skip = json.loads(sys.argv[1]), json.loads(sys.argv[2]), json.loads(sys.argv[3])
# numbers the model typed (in a script, a file or an edit) before any tool printed them
typed = set(json.loads(sys.argv[4])) if len(sys.argv) > 4 else set()
NUM_RE = re.compile(r"(?<![A-Za-z0-9_.])-?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?![0-9])")
def canon(v):
    try:
        return '%.6g' % abs(float(str(v).replace(',', '')))
    except ValueError:
        return ''
def nums(text):
    return {canon(m.group(0)) for m in NUM_RE.finditer(text or '')} - {''}
def trivial(c):
    f = float(c)
    return f == int(f) and f < 13
skip = [os.path.realpath(s).rstrip('/') + '/' for s in skip]
def pdf_text(data):
    if shutil.which('pdftotext'):
        import tempfile
        try:
            # a file path, not stdin: not every pdftotext reads a PDF from '-'
            with tempfile.NamedTemporaryFile(suffix='.pdf', delete=False) as f:
                f.write(data)
            out = subprocess.run(['pdftotext', '-layout', f.name, '-'], capture_output=True, timeout=60).stdout.decode('utf-8', 'replace')
            os.unlink(f.name)
            if out.strip():
                return out
        except Exception:
            pass
    try:
        import pypdf
        return '\n'.join((p.extract_text() or '') for p in pypdf.PdfReader(io.BytesIO(data)).pages)
    except Exception:
        return None
def xlsx_rows(data):
    import openpyxl
    wb = openpyxl.load_workbook(io.BytesIO(data), data_only=True, read_only=True)
    return {ws.title: [list(r) for r in ws.iter_rows(values_only=True)] for ws in wb.worksheets}
def text_of(name, data):
    ext = os.path.splitext(name)[1].lower()
    if ext == '.pdf':
        return pdf_text(data)
    if ext == '.xlsx':
        try:
            return '\n'.join(' | '.join('' if v is None else str(v) for v in r) for rows in xlsx_rows(data).values() for r in rows)
        except Exception:
            return None
    if ext in ('.docx', '.pptx'):
        try:
            z = zipfile.ZipFile(io.BytesIO(data))
            return '\n'.join(re.sub(r'<[^>]+>', ' ', z.read(n).decode('utf-8', 'replace')) for n in z.namelist() if n.endswith('.xml'))
        except Exception:
            return None
    if b'\0' in data[:4096]:
        return None
    return data.decode('utf-8', 'replace')
# corpus: every project file outside the output folders, by basename
docs = {}
for root in roots:
    if not os.path.isdir(root):
        continue
    for d, dirs, names in os.walk(root):
        dirs[:] = [x for x in dirs if not x.startswith('.')]
        if any((os.path.realpath(d).rstrip('/') + '/').startswith(s) for s in skip):
            dirs[:] = []; continue
        for n in names:
            p = os.path.join(d, n)
            try:
                if os.path.getsize(p) > 20_000_000 or n in docs:
                    continue
                t = text_of(n, open(p, 'rb').read())
            except Exception:
                t = None
            docs[n] = t
corpus = '\n'.join(t for t in docs.values() if t)
low = corpus.lower()
# tables in the deliverables, zips opened
tables, issues = [], []
def add(name, data):
    ext = os.path.splitext(name)[1].lower()
    if ext == '.zip':
        z = zipfile.ZipFile(io.BytesIO(data))
        names = [n for n in z.namelist() if not n.endswith('/')]
        top = {n for n in names if '/' not in n}
        stale = sorted(n for n in names if '/' in n and n.rsplit('/', 1)[1] in top)
        if stale:
            issues.append('%s holds second copies in subfolders (%s): rebuild it from inside the output folder with only the final files at its root' % (os.path.basename(name), ', '.join(stale[:4])))
        for n in names:
            if n not in stale:
                add(name + '::' + n, z.read(n))
    elif ext == '.xlsx':
        for sheet, rows in xlsx_rows(data).items():
            tables.append((name.split('::')[-1] + '/' + sheet, rows))
    elif ext == '.csv':
        import csv
        tables.append((name.split('::')[-1], list(csv.reader(io.StringIO(data.decode('utf-8', 'replace'))))))
    elif ext == '.json':
        try:
            leaves = []
            def walk(v, key):
                if isinstance(v, dict):
                    for k, x in v.items(): walk(x, k)
                elif isinstance(v, list):
                    for x in v: walk(x, key)
                elif isinstance(v, (int, float)) and not isinstance(v, bool):
                    leaves.append([key, v])
            walk(json.loads(data.decode('utf-8', 'replace')), '')
            if leaves:
                tables.append((name.split('::')[-1], [['key', 'value']] + leaves))
        except ValueError:
            pass
for p in deliv:
    try:
        if os.path.isfile(p):
            add(p, open(p, 'rb').read())
    except ImportError:
        pass  # no openpyxl in the container: nothing to check in workbooks
    except Exception as exc:
        print(json.dumps(['%s: could not read tables (%s)' % (p, exc)])); sys.exit()
def norm(v):
    return str(v).strip() if v is not None else ''
CODE = re.compile(r'(^|_)(code|section|type|catalog|catalogue|model|product|sku|mark)($|_)')
lines = [l for l in corpus.splitlines() if l.strip()]
def number(v):
    if isinstance(v, bool) or v is None:
        return ''
    if isinstance(v, (int, float)):
        return canon(v)
    t = norm(v)
    return canon(t) if NUM_RE.fullmatch(t) else ''
def shape(code):
    # B36-20 -> a pattern for its catalogue siblings (B36-18, B24-20, ...)
    return re.compile(r'(?<![A-Za-z0-9])' + re.sub(r'\d+', r'\\d+', re.escape(code)) + r'(?![A-Za-z0-9])')
unsourced = []
def key(name):
    return re.sub(r'[\s_]+', '-', os.path.splitext(name)[0].lower())
def find_doc(doc, missing):
    # 'UFC 3-220-01' names UFC_3-220-01_Geotechnical_Engineering_2012_c3.pdf
    if doc in docs:
        return docs[doc]
    k = key(doc)
    return next((t for n, t in docs.items() if key(n) == k or key(n).startswith(k + '-')), missing)
for name, rows in tables:
    rows = [r for r in rows if r and any(v not in (None, '') for v in r)]
    if len(rows) < 2:
        continue
    head = [norm(h).lower() for h in rows[0]]
    body = rows[1:]
    col = lambda i: [r[i] for r in body if i < len(r) and r[i] not in (None, '')]
    # codes that appear nowhere in the project documents
    for i, h in enumerate(head):
        if CODE.search(h):
            missing = sorted({norm(v) for v in col(i) if isinstance(v, str) and norm(v)
                              and not re.search(r'(?<![a-z0-9])' + re.escape(norm(v).lower()) + r'(?![a-z0-9])', low)})
            if missing:
                issues.append('%s column %s: %s not found in any project document (made-up code? use one from the catalogue/schedule)' % (name, h, ', '.join(missing[:6])))
    # register rows: document must exist, clause must appear in it
    if 'document' in head and 'clause' in head:
        di, ci = head.index('document'), head.index('clause')
        for r in body:
            doc = norm(r[di]) if di < len(r) else ''
            cl = norm(r[ci]) if ci < len(r) else ''
            if not doc:
                continue
            hit = find_doc(doc, False)
            if hit is False:
                issues.append('%s: cites %r, which is not a project document' % (name, doc))
            elif hit and cl and not re.search(r'(?<![\w.])' + re.escape(cl) + r'(?![\w])', hit):
                issues.append('%s: clause %r does not appear in %s (cite only clauses you can quote)' % (name, cl, doc))
    # numbers typed by hand that no document has and no calculation printed
    if typed:
        for r in body:
            for i, v in enumerate(r):
                c = number(v)
                # typed before any tool printed it: the model did not read it anywhere,
                # even if the same digits happen to sit in some document
                if c and c in typed and not trivial(c):
                    h = head[i] if i < len(head) else 'column %d' % (i + 1)
                    unsourced.append('%s %s = %s' % (name, h, norm(v)))
    # a catalogue row: its numbers must come from that code's own line
    for i, h in enumerate(head):
        if not CODE.search(h):
            continue
        for r in body:
            code = norm(r[i]) if i < len(r) else ''
            if not code or not re.search(r'\d', code):
                continue
            own = [l for l in lines if re.search(r'(?<![A-Za-z0-9])' + re.escape(code) + r'(?![A-Za-z0-9])', l)]
            if not own:
                continue
            mine, sib = nums('\n'.join(own)), shape(code)
            for j, v in enumerate(r):
                c = number(v)
                if j == i or not c or c in mine or trivial(c):
                    continue
                other = next((m.group(0) for l in lines if c in nums(l) for m in sib.finditer(l) if m.group(0) != code), None)
                if other:
                    hj = head[j] if j < len(head) else 'column %d' % (j + 1)
                    issues.append('%s: row %s has %s = %s, which the catalogue gives for %s, not for %s (copy the whole row of the code you chose)' % (name, code, hj, norm(v), other, code))
                    break
    # register values must appear in the document they cite
    if 'document' in head and 'value' in head:
        di, vi = head.index('document'), head.index('value')
        for r in body:
            doc = norm(r[di]) if di < len(r) else ''
            want = nums(norm(r[vi])) if vi < len(r) else set()
            hit = find_doc(doc, None) if doc else None
            if hit and want and not (want & nums(hit)):
                src = [n for n, t in docs.items() if t and want <= nums(t)]
                issues.append('%s: value %s is not in %s%s (cite the document that states it)' % (
                    name, norm(r[vi]), doc, '; the same number appears in ' + ', '.join(src[:3]) if src else ''))
    # numeric columns that are one repeated value
    for i, h in enumerate(head):
        vals = [v for v in col(i) if isinstance(v, (int, float)) and not isinstance(v, bool)]
        if len(vals) >= 4 and len(vals) == len(col(i)) and len(set(vals)) == 1 and vals[0] not in (0, 1):
            issues.append('%s column %s: all %d rows are %g (placeholder, or not computed per row?)' % (name, h, len(vals), vals[0]))
if unsourced:
    issues.insert(0, 'numbers typed by hand before any document or calculation printed them: %s. Take each from the document row that states it, or compute it in a script that reads its inputs from the documents and prints the result; if neither is possible, leave it out and list it under Unresolved' % '; '.join(unsourced[:12]))
print(json.dumps(issues[:15]))
'''

PATH_RE = re.compile(r"(/(?:app|filesystem|output|workspace|data|home)[\w./\-]*)")


def py(script: str, *args: str) -> str:
  """Builds a bash command that runs `script` with python3 and `args`."""
  quoted = " ".join("'" + a.replace("'", "'\"'\"'") + "'" for a in args)
  payload = base64.b64encode(script.encode()).decode()
  return (
      f"python3 -c \"import base64,sys;exec(base64.b64decode('{payload}'))\""
      f" {quoted}"
  )


def parse_json(text: str) -> dict[str, Any] | None:
  """Extracts the first JSON object from a model reply."""
  text = engine.visible(text or "")
  fence = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.S)
  candidates = [fence.group(1)] if fence else []
  start = text.find("{")
  if start >= 0:
    candidates.append(text[start : text.rfind("}") + 1])
  for c in candidates:
    try:
      value = json.loads(c)
      if isinstance(value, dict):
        return value
    except json.JSONDecodeError:
      continue
  return None


class Redline(engine.Agent):
  """`engine.Agent` with recon, register, gate, checker and a turn budget."""

  def __init__(self, session: taskbridge.Session):
    super().__init__(session)
    self.phase = "setup"
    self.usage: dict[str, dict[str, int]] = {}
    self.turns = 0
    self.register: dict[str, Any] = {}
    self.compliance: list[dict[str, Any]] = []
    self.gate_log: list[dict[str, Any]] = []
    self.events: list[str] = []
    self.t0 = time.monotonic()
    self.fixed_after_check = False
    self.total_time: float | None = None
    self.extra_turns = 0
    # number provenance: what a tool printed (documents read, calculations run)
    # before the model wrote it, versus what the model typed first
    self.seen: set[str] = numbers_in(session.instruction)
    self.typed: set[str] = set()
    root, self.required = brief_outputs(session.instruction)
    if root and root != session.workdir.rstrip("/"):
      # every command, relative path and prompt now starts in the task folder
      session.workdir = root

  async def bash(self, command: str, timeout_sec: int = 120) -> str:
    # each command is a fresh shell in the kit's folder: start it in the task's
    return await super().bash(
        f"cd {shlex.quote(self.session.workdir)} 2>/dev/null; {command}",
        timeout_sec,
    )

  async def run_tool(self, name: str, args: dict[str, Any]) -> str:
    if isinstance(args, dict):
      written = " ".join(
          str(args.get(k) or "") for k in ("content", "new_text", "new_string", "text")
      )
      command = str(args.get("command") or "")
      if name == "bash" and any(t in command for t in ("<<", "python", "print", "echo", ">")):
        written += " " + command
      self.typed |= numbers_in(written) - self.seen
    out = await super().run_tool(name, args)
    self.seen |= numbers_in(out) - self.typed
    return out

  # ----------------------------------------------------------- telemetry --

  async def report(self, reply: engine.Reply) -> None:
    await super().report(reply)
    u = reply.usage
    if u is None:
      return
    slot = self.usage.setdefault(
        self.phase, {"calls": 0, "input": 0, "output": 0, "cached": 0}
    )
    slot["calls"] += 1
    slot["input"] += u.prompt_tokens or 0
    slot["output"] += u.completion_tokens or 0
    slot["cached"] += (
        getattr(getattr(u, "prompt_tokens_details", None), "cached_tokens", 0)
        or 0
    )

  async def note(self, text: str) -> None:
    self.events.append(text)
    await self.session.log(f"redline: {text}")

  async def telemetry(self) -> None:
    await self.session.log(
        "redline-telemetry "
        + json.dumps({
            "profile": PROFILE,
            "model": engine.MODEL,
            "turns": self.turns,
            "max_turns": MAX_TURNS,
            "check_rounds": CHECK_ROUNDS,
            "recon": USE_RECON,
            "register": USE_REGISTER,
            "gate": USE_GATE,
            "seconds": round(time.monotonic() - self.t0),
            "usage": self.usage,
            "gate_failures": [g for g in self.gate_log if not g.get("ok")],
            "events": self.events[-40:],
        })
    )

  # ------------------------------------------------------------- helpers --

  def time_ample(self, checks_done: int) -> bool:
    """Whether enough of the task's time is left for another checker round."""
    left = self.session.time_left()
    return (
        CHECK_ROUNDS > 0 and checks_done < MAX_CHECK_ROUNDS
        and left is not None and self.total_time
        and left / self.total_time >= EXTRA_ROUND_SHARE
    )

  async def compact(self, force: bool = False) -> bool:
    """`engine.Agent.compact`, with the facts file added to the notes."""
    before = len(self.messages)
    done = await super().compact(force)
    if done and len(self.messages) < before and self.messages[2]["role"] == "user":
      facts = await self.sh(f"tail -c 6000 {FACTS} 2>/dev/null", 30)
      if facts.strip():
        self.messages[2]["content"] += (
            f"\n\nYour facts file {FACTS} (last part):\n" + facts[-6000:]
        )
    return done

  def time_ok(self, need: float) -> bool:
    left = self.session.time_left()
    return left is None or left - self.finish_margin > need

  async def sh(self, command: str, timeout: int = 120) -> str:
    try:
      result = await self.session.exec(command, timeout)
    except taskbridge.TaskError as exc:
      return f"(error: {exc})"
    return result.get("output") or ""

  async def side_call(self, messages: list[dict[str, Any]]) -> str:
    """One model call outside the worker's conversation, without tools."""
    saved, saved_tokens = self.messages, self.prompt_tokens
    self.messages = messages
    try:
      reply = await self.complete(tool_choice="none", head="")
      return engine.visible(reply.text)
    except (engine.OutOfTime, engine.CutOff, engine.StreamCut) as exc:
      await self.note(f"side call failed: {type(exc).__name__}")
      return ""
    except engine.openai.OpenAIError as exc:
      await self.note(f"side call failed: {str(exc)[:200]}")
      return ""
    finally:
      self.messages, self.prompt_tokens = saved, saved_tokens

  def roots(self) -> list[str]:
    roots = [self.session.workdir, "/app", "/filesystem", "/data", "/workspace"]
    return list(dict.fromkeys(r for r in roots if r))

  def deliverables(self) -> list[dict[str, str]]:
    items = []
    for d in self.register.get("deliverables") or []:
      if isinstance(d, dict) and isinstance(d.get("path"), str):
        p = d["path"].strip()
        if p and not p.startswith("/"):
          # a path relative to the working folder, as briefs often give them
          p = posixpath.normpath(posixpath.join(self.session.workdir, p)) + (
              "/" if p.endswith("/") else ""
          )
        if p.startswith("/"):
          items.append({"path": p, "format": str(d.get("format") or ""),
                        "given": d["path"].strip()})
    return items[:20]

  # -------------------------------------------------------------- phases --

  async def recon(self) -> str:
    self.phase = "recon"
    await self.sh(f"touch {MARKER}", 30)
    out = await self.sh(py(RECON_PY, json.dumps(self.roots())), 120)
    if "FILES:" not in out:  # no python3 in the container
      out = await self.sh(
          "find " + " ".join(self.roots()) + " -maxdepth 5 -type f -not"
          " -path '*/.*' -printf '%10s  %p\\n' 2>/dev/null | head -300",
          120,
      )
    hints = sorted(set(PATH_RE.findall(self.session.instruction)))
    if hints:
      out += "\nPATHS NAMED IN THE BRIEF: " + ", ".join(hints[:40])
    await self.note(f"recon {len(out)} chars, {len(hints)} paths in brief")
    return engine.clip(out, 12_000)

  async def build_register(self, recon: str) -> None:
    self.phase = "register"
    text = await self.side_call([
        {"role": "system", "content": REGISTER_PROMPT},
        {
            "role": "user",
            "content": (
                f"TASK BRIEF:\n{self.session.instruction}\n\nRECON REPORT:\n"
                f"{recon or '(none)'}"
            ),
        },
    ])
    self.register = parse_json(text) or {}
    if not self.register:
      await self.note("register: no JSON in the reply, working without it")
      return
    await self.note(
        f"register: {len(self.deliverables())} deliverables,"
        f" {len(self.register.get('constraints') or [])} constraints"
    )

  def register_text(self) -> str:
    if not self.register:
      return "(no register: read the brief carefully and list the requirements yourself first)"
    lines = ["Deliverables:"]
    for d in self.register.get("deliverables") or []:
      if isinstance(d, dict):
        lines.append(
            f"- {d.get('path')} [{d.get('format', '')}]: {d.get('contents', '')}"
        )
    lines.append("Constraints:")
    for c in (self.register.get("constraints") or [])[:30]:
      if isinstance(c, dict):
        tag = "HARD" if c.get("hard") else "soft"
        lines.append(
            f"- {c.get('id')} ({tag}) {c.get('text')} | verify: {c.get('verify', '')}"
        )
    if self.register.get("inputs"):
      lines.append("Read first: " + ", ".join(map(str, self.register["inputs"][:20])))
    if self.register.get("plan"):
      lines.append("Plan: " + " -> ".join(map(str, self.register["plan"][:12])))
    return "\n".join(lines)

  async def gate(self) -> list[str]:
    self.phase = "gate"
    # only paths the brief itself names: a path the register made up must not
    # send the worker off to create files nobody asked for
    brief = self.session.instruction
    items = [
        d for d in self.deliverables()
        if d["path"].rstrip("/") in brief or d["given"].rstrip("/") in brief
    ]
    # the exact files the brief names are always checked, wherever the
    # register put them: a zip written one folder off is not graded
    have = {d["path"] for d in items}
    items += [{"path": p, "format": posixpath.splitext(p)[1].strip("."),
               "given": p} for p in self.required if p not in have]
    if not items:
      await self.note("gate: no deliverable path from the brief to check")
      return []
    raw = await self.sh(py(GATE_PY, json.dumps(items), MARKER), 120)
    try:
      results = json.loads(raw.strip().splitlines()[-1])
    except (json.JSONDecodeError, IndexError):
      await self.note(f"gate: unreadable output {raw[:200]!r}")
      return []
    self.gate_log = results
    bad = [r for r in results if not r.get("ok")]
    await self.note(f"gate: {len(results) - len(bad)}/{len(results)} pass")
    lines = [f"[gate, hard] {r['path']}: {r['why']}" for r in bad]
    files = [r["path"] for r in results if r.get("ok") and not r["path"].endswith("/")]
    if files:
      outs = sorted({posixpath.dirname(f) for f in files})
      raw = await self.sh(
          py(PROVENANCE_PY, json.dumps(files), json.dumps(self.roots()),
             json.dumps(outs + ["/tmp", "/logs"]),
             json.dumps(sorted(c for c in self.typed if float(c) >= 13
                               or float(c) != int(float(c)))[:6000])),
          300,
      )
      try:
        issues = json.loads(raw.strip().splitlines()[-1])
      except (json.JSONDecodeError, IndexError):
        await self.note(f"provenance: unreadable output {raw[:200]!r}")
        issues = []
      self.gate_log += [{"path": "provenance", "ok": False, "why": i} for i in issues]
      await self.note(f"provenance: {len(issues)} issues")
      lines += [f"[gate, hard] provenance: {i}" for i in issues]
    return lines

  async def check(self) -> list[str]:
    self.phase = "check"
    paths = [d["path"] for d in self.deliverables()]
    if not paths:
      paths = [self.session.workdir.rstrip("/") + "/"]
    digest = await self.sh(
        py(DIGEST_PY, json.dumps(paths), MARKER, str(DIGEST_CHARS)), 300
    )
    text = await self.side_call([
        {"role": "system", "content": CHECK_SYSTEM},
        {
            "role": "user",
            "content": (
                f"TASK BRIEF:\n{self.session.instruction}\n\nREQUIREMENTS"
                f" REGISTER:\n{self.register_text()}\n\nDESIGNER'S SUMMARY:\n"
                f"{self.session.final_message[:4000]}\n\nDELIVERABLES (extracted"
                f" text):\n{digest}"
            ),
        },
    ])
    verdict = parse_json(text)
    if not verdict:
      await self.note("check: no JSON in the reply")
      return []
    if isinstance(verdict.get("compliance"), list):
      self.compliance = [c for c in verdict["compliance"] if isinstance(c, dict)]
    lines = []
    for r in verdict.get("redlines") or []:
      if not isinstance(r, dict):
        continue
      sev = str(r.get("severity", "minor")).lower()
      if sev in ("hard", "major"):
        lines.append(
            f"[checker, {sev}] {r.get('constraint', '-')}: {r.get('issue', '')}"
            f" -> fix: {r.get('fix', '')}"
        )
    hard = {str(c.get("id")) for c in (self.register.get("constraints") or [])
            if isinstance(c, dict) and c.get("hard")}
    for c in self.compliance:
      if str(c.get("id")) in hard and c.get("status") == "unverified":
        lines.append(
            f"[checker, major] {c.get('id')}: not verifiable from the files"
            f" ({c.get('evidence', '')}) -> fix: check it with code and state"
            " the evidence in the deliverable"
        )
    await self.note(
        f"check: verdict {verdict.get('verdict')}, {len(lines)} hard/major"
        " redlines"
    )
    return lines

  async def work(self) -> str:
    """The worker loop of `engine.Agent.run`, stopped by the turn budget."""
    self.phase = "work"
    nudges, head = 0, ""
    while True:
      if not self.time_ok(0):
        return await self.finish("Time is almost up.")
      if self.turns >= MAX_TURNS + self.extra_turns:
        await self.note(f"turn budget of {MAX_TURNS + self.extra_turns} reached")
        return await self.finish("The turn budget for this task is used up.")
      try:
        reply = await self.complete(head=head)
      except engine.OutOfTime:
        return await self.finish("Time is almost up, and the model is not answering.")
      except engine.CutOff:
        return await self.finish("Time is almost up.")
      arguments = [engine.parse_arguments(c) for c in reply.calls.values()]
      if reply.text or reply.calls:
        self.messages.append(reply.message())
      text = engine.visible(head + reply.text)
      if text:
        self.session.final_message = text
      if not reply.calls:
        if engine.visible(reply.text) and reply.finish == "length":
          nudges, head = 0, head + reply.text
          self.messages.append({
              "role": "user",
              "content": (
                  f"Your reply was cut off at the {self.max_output}-token output"
                  " limit. Continue where it stopped, and put long content in"
                  " files with write_file rather than in a reply."
              ),
          })
          continue
        if engine.visible(reply.text) or nudges >= 2:
          return text or self.session.final_message
        nudges += 1
        self.messages.append({
            "role": "user",
            "content": "Continue the task; when it is done, answer with your summary of the deliverables.",
        })
        continue
      nudges, head = 0, ""
      self.turns += 1
      for call, args in zip(reply.calls.values(), arguments):
        result = (
            await self.run_tool(call["name"], args)
            if isinstance(args, dict)
            else args
        )
        self.messages.append(
            {"role": "tool", "tool_call_id": call["id"], "content": result}
        )
      left = self.session.time_left()
      if left is not None:
        self.messages[-1]["content"] += f"\n[{int(left // 60)} minutes left]"
      if self.prompt_tokens > self.compact_at():
        await self.compact()

  async def missing_outputs(self) -> list[str]:
    """Required output files (named in the brief) that are absent or empty."""
    if not self.required:
      return []
    raw = await self.sh(
        "for p in " + " ".join(shlex.quote(p) for p in self.required)
        + '; do [ -s "$p" ] || echo "$p"; done', 60)
    return [l.strip() for l in raw.splitlines() if l.strip().startswith("/")]

  def stamp(self, summary: str) -> str:
    """The final message: the worker's summary plus the register's status."""
    parts = [summary.strip() or "Summary unavailable."]
    status = {str(c.get("id")): c for c in self.compliance}
    constraints = [c for c in (self.register.get("constraints") or []) if isinstance(c, dict)]
    if constraints:
      title = "## Requirements register"
      if self.compliance:
        title += " (independent check" + (", before the last fixes)" if self.fixed_after_check else ")")
      rows = ["", title, "",
              "| ID | Requirement | Type | Status | Evidence |", "|---|---|---|---|---|"]
      for c in constraints[:30]:
        s = status.get(str(c.get("id")), {})
        rows.append(
            "| {} | {} | {} | {} | {} |".format(
                c.get("id"),
                str(c.get("text", "")).replace("|", "/")[:160],
                "hard" if c.get("hard") else "soft",
                s.get("status", "unverified"),
                str(s.get("evidence", "")).replace("|", "/")[:120],
            )
        )
      parts.append("\n".join(rows))
    return "\n".join(parts)

  async def run(self) -> str:
    mcp = await self.connect_mcp()
    left = self.session.time_left()
    self.finish_margin = (
        engine.FINISH_MARGIN_SEC if left is None
        else min(engine.FINISH_MARGIN_SEC, max(left, 0) / 4)
    )
    self.total_time = left
    recon = await self.recon() if USE_RECON else ""
    self.seen |= numbers_in(recon)
    if USE_REGISTER:
      await self.build_register(recon)
    self.messages = [
        {
            "role": "system",
            "content": SYSTEM.format(
                workdir=self.session.workdir,
                mcp=mcp,
                minutes=int(left / 60) if left else "unlimited",
                facts=FACTS,
            )
            + ("\nREQUIREMENTS REGISTER\n" + self.register_text() if USE_REGISTER else ""),
        },
        {
            "role": "user",
            "content": self.session.instruction
            + (f"\n\n[Recon report of the project files]\n{recon}" if recon else ""),
        },
    ]
    summary = await self.work()
    checks_done, gate_fixes = 0, 0
    while self.time_ok(CHECK_MIN_SEC / 3) and self.turns < MAX_TURNS:
      redlines = await self.gate() if USE_GATE else []
      if (checks_done < CHECK_ROUNDS or self.time_ample(checks_done)) and self.time_ok(CHECK_MIN_SEC):
        redlines += await self.check()
        checks_done += 1
      elif not redlines or gate_fixes >= GATE_ROUNDS:
        break
      else:
        gate_fixes += 1
      if not redlines:
        break
      self.fixed_after_check = bool(self.compliance)
      self.seen |= numbers_in("\n".join(redlines)) - self.typed
      self.messages.append({"role": "user", "content": FIX_PROMPT.format(redlines="\n".join(redlines), facts=FACTS)})
      summary = await self.work()
    missing = await self.missing_outputs()
    if missing and self.time_ok(CHECK_MIN_SEC / 6):
      # one last round only to package what exists, never to invent more
      self.extra_turns = self.turns - MAX_TURNS + 40 if self.turns >= MAX_TURNS else 0
      self.messages.append({"role": "user", "content": PACKAGE_PROMPT.format(
          paths="\n".join(missing))})
      summary = await self.work()
      missing = await self.missing_outputs()
    if missing:
      # never let the summary claim files that are not there
      summary = (
          "NOT DELIVERED. These required files do not exist: "
          + ", ".join(missing)
          + ". Nothing below was submitted; treat it as unfinished notes, not results.\n\n"
          + summary
      )
    if USE_GATE and not missing and self.time_ok(60):
      # the last fix round is checked too: whatever still has no source is
      # named in the summary, never passed off as verified
      left = [l.split("provenance: ", 1)[1] for l in await self.gate() if "provenance: " in l]
      if left:
        summary += (
            "\n\n## Values without a source (NOT verified, do not rely on them)\n"
            + "\n".join(f"- {l}" for l in left)
        )
    final = self.stamp(summary)
    self.session.final_message = final
    await self.telemetry()
    return final


async def solve(session: taskbridge.Session) -> str:
  return await Redline(session).run()
