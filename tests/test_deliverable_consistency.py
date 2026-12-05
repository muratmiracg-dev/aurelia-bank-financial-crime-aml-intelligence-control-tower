"""The committed workbook, deck and PDF must show the committed case and alert evidence.

They are static snapshots built outside the pipeline, so a change to case or alert logic can
leave them quoting an earlier run. These checks read the files with the standard library and
compare the case-operations figures with ``artifacts/results``.
"""

from __future__ import annotations

import csv
import json
import posixpath
import re
import zipfile
import zlib
from collections import Counter
from pathlib import Path
from xml.etree import ElementTree

ROOT = Path(__file__).resolve().parents[1]
RESULTS = ROOT / "artifacts/results"
WORKBOOK = ROOT / "excel/Aurelia_Bank_AML_Investigation_Workbench.xlsx"
DECK = ROOT / "presentation/Aurelia_Bank_AML_Executive_Deck_EN.pptx"
REPORT = ROOT / "report/Aurelia_Bank_AML_Executive_Report.pdf"

SHEET = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
REL = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
PKG = "{http://schemas.openxmlformats.org/package/2006/relationships}"
DRAWING = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
CHART = "{http://schemas.openxmlformats.org/drawingml/2006/chart}"


def _rows(name: str) -> list[dict[str, str]]:
    with (RESULTS / name).open(encoding="utf-8", newline="") as stream:
        return list(csv.DictReader(stream))


def _case_ops() -> dict:
    summary = json.loads((RESULTS / "executive_summary.json").read_text(encoding="utf-8"))
    return summary["case_operations"]


def _sheet(name: str) -> dict[str, str]:
    with zipfile.ZipFile(WORKBOOK) as archive:
        book = ElementTree.fromstring(archive.read("xl/workbook.xml"))
        rels = ElementTree.fromstring(archive.read("xl/_rels/workbook.xml.rels"))
        targets = {rel.get("Id"): rel.get("Target") for rel in rels.iter(f"{PKG}Relationship")}
        sheet = next(s for s in book.iter(f"{SHEET}sheet") if s.get("name") == name)
        target = targets[sheet.get(f"{REL}id")]
        part = target.lstrip("/") if target.startswith("/") else posixpath.join("xl", target)
        root = ElementTree.fromstring(archive.read(part))
    cells = {}
    for cell in root.iter(f"{SHEET}c"):
        value = cell.find(f"{SHEET}v")
        if value is not None and value.text is not None:
            cells[cell.get("r")] = value.text
    return cells


def _column(cells: dict[str, str], column: str, first_row: int = 5) -> list[str]:
    values = []
    row = first_row
    while f"A{row}" in cells:
        values.append(cells.get(f"{column}{row}", ""))
        row += 1
    return values


def test_workbook_cases_match_results() -> None:
    cases = _rows("cases.csv")
    cells = _sheet("Cases")
    assert _column(cells, "A") == [case["case_id"] for case in cases]
    assert _column(cells, "M") == [case["case_status"] for case in cases]
    assert _column(cells, "P") == [case["sla_status"] for case in cases]
    assert _column(cells, "L") == [case["case_created_at"] for case in cases]


def test_workbook_transaction_evidence_matches_alert_sources() -> None:
    sources = {
        transaction
        for alert in _rows("alerts.csv")
        for transaction in alert["source_transaction_ids"].split("|")
        if transaction
    }
    listed = _column(_sheet("Transaction Evidence"), "A")
    assert len(listed) == len(set(listed))
    assert set(listed) == sources


def test_workbook_controls_match_results() -> None:
    ops = _case_ops()
    controls = {row["control_id"]: row for row in _rows("operational_controls.csv")}
    cells = _sheet("Controls")
    for row in range(22, 29):
        control = controls[cells[f"A{row}"]]
        assert float(cells[f"C{row}"]) == float(control["actual"]), control["control_id"]
        assert cells[f"F{row}"] == control["status"], control["control_id"]
    active = ops["open"] + ops["in_review"]
    assert float(_sheet("Executive Dashboard")["G5"]) == active


def _slides() -> tuple[list[str], dict[str, list[str]]]:
    with zipfile.ZipFile(DECK) as archive:
        names = sorted(
            (n for n in archive.namelist() if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)),
            key=lambda n: int(re.search(r"\d+", n).group()),
        )
        texts = []
        for name in names:
            root = ElementTree.fromstring(archive.read(name))
            texts.append(" | ".join(t.text or "" for t in root.iter(f"{DRAWING}t")))
        charts = {}
        for name in archive.namelist():
            if re.fullmatch(r"ppt/slides/charts/chart\d+\.xml", name):
                root = ElementTree.fromstring(archive.read(name))
                charts[name] = [v.text for v in root.iter(f"{CHART}v")]
    return texts, charts


def test_deck_case_figures_match_results() -> None:
    ops = _case_ops()
    texts, charts = _slides()
    active = ops["open"] + ops["in_review"]
    assert f"| {active} | Active |" in texts[8]
    assert f"{ops['closed']} closed" in texts[8]
    assert f"{ops['in_review']} in review" in texts[8]
    status_chart = next(v for v in charts.values() if v[1:4] == ["Closed", "In review", "Open"])
    assert status_chart[4:] == [str(ops["closed"]), str(ops["in_review"]), str(ops["open"])]


def _pdf_text() -> bytes:
    data = REPORT.read_bytes()
    chunks = []
    for match in re.finditer(rb"stream\r?\n(.*?)\r?\nendstream", data, re.S):
        try:
            chunks.append(zlib.decompress(match.group(1)))
        except zlib.error:
            continue
    return b"\n".join(chunks)


def test_report_case_table_matches_results() -> None:
    ops = _case_ops()
    text = _pdf_text()
    shown = {}
    for label in (b"Closed", b"In review", b"Open"):
        match = re.search(
            rb"\(" + label + rb"\) Tj\s+T\*\s+ET(?:(?!Tj).)*?\((\d+)\) Tj", text, re.S
        )
        assert match, label
        shown[label] = int(match.group(1))
    assert shown == {
        b"Closed": ops["closed"],
        b"In review": ops["in_review"],
        b"Open": ops["open"],
    }
    assert Counter(re.findall(rb"\((\d+) active cases?\) Tj", text)) == Counter(
        [str(ops["open"] + ops["in_review"]).encode()]
    )
