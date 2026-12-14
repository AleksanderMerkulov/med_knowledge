from pathlib import Path

import pymupdf

from scipdf_chunks.augment import _table_from_pdf
from scipdf_chunks.models import PaddleAsset, PaddlePage


def _make_six_column_table_pdf(path: Path):
    doc = pymupdf.open()
    page = doc.new_page(width=600, height=800)
    # Caption and two-level header.
    page.insert_text((310, 80), "Table I. Range of movement (percentage) compared with the uninjured", fontsize=8)
    page.insert_text((310, 90), "side in 17 patients", fontsize=8)
    page.insert_text((382, 103), "Range of movement", fontsize=8)
    xs = [387, 413, 449, 485, 521]
    headers = ["100", "90 to 99", "80 to 89", "70 to 79", "60 to 69"]
    for x, text in zip(xs, headers):
        page.insert_text((x, 116), text, fontsize=8)
    rows = [
        ("Dorsiflexion", ["9", "4", "2", "2", ""]),
        ("Palmar flexion", ["4", "4", "3", "5", "1"]),
        ("Ulnar deviation", ["13", "3", "1", "", ""]),
        ("Radial deviation", ["10", "1", "1", "5", ""]),
        ("Supination", ["5", "3", "6", "2", "1"]),
        ("Pronation", ["13", "3", "", "", "1"]),
    ]
    y = 129
    for label, vals in rows:
        page.insert_text((311, y), label, fontsize=8)
        for x, v in zip(xs, vals):
            if v:
                page.insert_text((x, y), v, fontsize=8)
        y += 13
    doc.save(path)
    doc.close()


def test_native_geometry_repairs_merged_numeric_columns(tmp_path: Path):
    pdf = tmp_path / "table.pdf"
    _make_six_column_table_pdf(pdf)
    doc = pymupdf.open(pdf)
    page = doc[0]

    # Simulate PP-Structure's exact failure from 588.pdf: five columns, with the last two
    # range headers merged and some row values merged into the same cell.
    cells = [
        "side in 17 patients", "Range of movement",
        "100", "90 to 99", "80 to 89", "70 to 79 60 to 69",
        "Dorsiflexion", "9", "4", "2", "2",
        "Palmar flexion", "4", "4 3", "5", "1",
        "Ulnar deviation", "13", "3", "1", "",
        "Radial deviation", "10", "1", "1 5", "",
        "Supination", "5", "3", "6 2", "1",
        "Pronation", "13", "3", "", "1",
    ]
    row_lengths = [2, 4, 5, 5, 5, 5, 5, 5]
    asset = PaddleAsset(
        asset_id="table1", page=1, kind="table", bbox_px=[305, 65, 565, 185],
        metadata={
            "table_row_lengths": row_lengths,
            "table_cells_ocr": cells,
            "table_has_header": False,
            "cell_box_list": [],
        },
    )
    pp = PaddlePage(page=1, width_px=600, height_px=800)
    md, diag = _table_from_pdf(asset, pp, page, list(page.get_text("words", sort=True)))

    assert diag["paddle_column_count"] == 5
    assert diag["native_inferred_column_count"] == 6
    assert diag["schema_conflict"] is True
    assert diag["verification_status"] == "auto_repaired_schema_conflict"
    assert diag["table_data"]["column_count"] == 6
    assert diag["table_data"]["caption"].startswith("Table I. Range of movement")
    assert diag["table_data"]["rows"][0] == [
        "Movement", "100", "90 to 99", "80 to 89", "70 to 79", "60 to 69"
    ]
    assert diag["table_data"]["rows"][2] == ["Palmar flexion", "4", "4", "3", "5", "1"]
    assert diag["table_data"]["rows"][-1] == ["Pronation", "13", "3", "", "", "1"]
    assert "70 to 79 60 to 69" not in md
    assert "| 70 to 79 | 60 to 69 |" in md
    doc.close()
