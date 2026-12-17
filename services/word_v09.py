"""Word document renderer, deterministic citations, tables, draft and clean presentation."""

from io import BytesIO
import re, math, textwrap
from pathlib import Path
from collections import defaultdict
from docx import Document
from docx.shared import Cm, Pt
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from .kr_builder import SECTIONS


def clean(value):
    return re.sub(r"[\x00-\x08\x0b-\x0c\x0e-\x1f]", "", str(value))


def field(p, instruction, result=""):
    r = OxmlElement("w:fldSimple")
    r.set(qn("w:instr"), instruction)
    run = OxmlElement("w:r")
    t = OxmlElement("w:t")
    t.text = result
    run.append(t)
    r.append(run)
    p._p.append(r)


def table(doc, head, rows):
    t = doc.add_table(rows=1, cols=len(head))
    t.style = "Table Grid"
    for i, x in enumerate(head):
        t.rows[0].cells[i].text = clean(x)
        for r in t.rows[0].cells[i].paragraphs[0].runs:
            r.bold = True
    for row in rows:
        cells = t.add_row().cells
        for i, x in enumerate(row):
            cells[i].text = clean(x)
    return t


def diagram(data):
    """Render a compact, numbered directed graph; arrows retain explicit edge identity."""
    from PIL import Image, ImageDraw, ImageFont

    nodes = data["nodes"]
    edges = data["edges"]
    if not nodes or len(nodes) > 24 or len(edges) > 48:
        return None
    ids = {n["id"]: i for i, n in enumerate(nodes)}
    if any(e["source"] not in ids or e["target"] not in ids for e in edges):
        return None
    fonts = [
        Path("C:/Windows/Fonts/arial.ttf"),
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
    ]
    fontpath = next((str(p) for p in fonts if p.exists()), None)
    try:
        font = ImageFont.truetype(fontpath or "DejaVuSans.ttf", 24)
        small = ImageFont.truetype(fontpath or "DejaVuSans.ttf", 18)
    except OSError:
        return None
    # Numbered boxes with routed arrows. Full condition and labels remain editable in a table below.
    cols = 2 if len(nodes) > 1 else 1
    rows = math.ceil(len(nodes) / cols)
    w = 1250
    h = rows * 200 + 100
    im = Image.new("RGB", (w, h), "white")
    d = ImageDraw.Draw(im)
    boxes = {}
    for i, n in enumerate(nodes):
        r, c = divmod(i, cols)
        x = 60 + c * 640
        y = 45 + r * 200
        boxes[n["id"]] = (x, y, x + 500, y + 120)
    # Edges drawn first; edge numbers correspond to the transition table.
    for i, e in enumerate(edges):
        a, b = boxes[e["source"]], boxes[e["target"]]
        if a == b:
            x, y = a[2], a[1] + 24
            points = [(x, y), (x + 34, y), (x + 34, y + 70), (x, y + 70)]
        else:
            ax, ay = (a[0] + a[2]) // 2, a[3]
            bx, by = (b[0] + b[2]) // 2, b[1]
            mid = (ay + by) // 2 + (i % 5 - 2) * 7
            if by <= ay:
                lane = min(w - 12, max(a[2], b[2]) + 15 + (i % 4) * 8)
                points = [
                    (a[2], a[1] + 60),
                    (lane, a[1] + 60),
                    (lane, b[1] + 30),
                    (b[2], b[1] + 30),
                ]
            else:
                points = [(ax, ay), (ax, mid), (bx, mid), (bx, by)]
        d.line(points, fill="#446b86", width=3)
        (x0, y0), (x1, y1) = points[-2:]
        angle = math.atan2(y1 - y0, x1 - x0)
        d.polygon(
            [
                (x1, y1),
                (x1 - 13 * math.cos(angle - 0.45), y1 - 13 * math.sin(angle - 0.45)),
                (x1 - 13 * math.cos(angle + 0.45), y1 - 13 * math.sin(angle + 0.45)),
            ],
            fill="#446b86",
        )
        x, y = points[1]
        d.text(
            (x + 4, y - 22),
            str(i + 1),
            font=small,
            fill="#27445b",
            stroke_width=2,
            stroke_fill="white",
        )
    for i, n in enumerate(nodes):
        box = boxes[n["id"]]
        d.rounded_rectangle(
            box,
            radius=18,
            fill="#f2f6fa" if n["kind"] not in ("condition", "decision") else "#fff4da",
            outline="#385875",
            width=2,
        )
        text = f"{i + 1}. {n['label']}"
        lines = textwrap.wrap(text, 36)
        if len(lines) > 3:
            lines = lines[:3]
            lines[-1] = lines[-1][:-1] + "…"
        d.multiline_text(
            (box[0] + 14, box[1] + 15),
            "\n".join(lines),
            font=font,
            fill="#183247",
            spacing=3,
        )
    out = BytesIO()
    im.save(out, format="PNG")
    out.seek(0)
    return out


def docx(data, clean_mode=False):
    from .publication import sections, bibliography

    doc = Document()
    sec = doc.sections[0]
    sec.page_height = Cm(29.7)
    sec.page_width = Cm(21)
    sec.left_margin = Cm(2.6)
    sec.right_margin = Cm(2)
    sec.top_margin = Cm(2)
    sec.bottom_margin = Cm(2)
    normal = doc.styles["Normal"]
    normal.font.name = "Times New Roman"
    normal.font.size = Pt(12)
    normal.paragraph_format.space_after = Pt(6)
    for name in ("Title", "Heading 1", "Heading 2", "Heading 3"):
        doc.styles[name].font.name = "Times New Roman"
    footer = sec.footer.paragraphs[0]
    footer.alignment = WD_ALIGN_PARAGRAPH.CENTER
    field(footer, "PAGE", "1")
    meta = data["kr_meta"]
    p = doc.add_paragraph("КЛИНИЧЕСКИЕ РЕКОМЕНДАЦИИ")
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    title = doc.add_heading(clean(meta["title"]), 0)
    title.alignment = WD_ALIGN_PARAGRAPH.CENTER
    doc.add_paragraph(
        "Проект клинических рекомендаций. Требуется экспертная проверка и утверждение."
    )
    if clean_mode:
        doc.add_paragraph(
            "Содержание проекта может включать непроверенные положения и предварительные оценки."
        )
    for label, value in [
        ("Коды МКБ-10", ", ".join(meta.get("icd_codes", []))),
        (
            "Возрастная группа",
            {"adults": "Взрослые", "children": "Дети", "mixed": "Все"}.get(
                meta.get("age_category"), meta.get("age_category")
            ),
        ),
        ("Год подготовки", meta.get("year")),
        ("Организация-разработчик", meta.get("developer_org")),
    ]:
        doc.add_paragraph(label + " — " + clean(value or "Требует заполнения"))
    doc.add_page_break()
    doc.add_heading("Оглавление", 1)
    field(
        doc.add_paragraph(),
        'TOC \\o "1-3" \\h \\z \\u',
        "Обновите оглавление в Word (F9).",
    )
    update = OxmlElement("w:updateFields")
    update.set(qn("w:val"), "true")
    doc.settings.element.append(update)
    doc.add_page_break()
    docs = {d["id"]: d for d in data["documents"]}
    numbers = {}
    bibliography_by_id = {b["id"]: b for b in data.get("bibliography_entries", [])}
    by_evidence = defaultdict(list)
    for a in data.get("citation_audit", []):
        by_evidence[a["evidence_ref"]].append(a)
    indirect = {}

    def ref(row):
        refs = []
        for e in row["sources"]:
            p = e["provenance"]
            i = p["document_id"]
            n = numbers.setdefault(i, len(numbers) + 1)
            pages = ", ".join(
                dict.fromkeys(str(m["page"]) for m in p["pages"] if m.get("page"))
            )
            refs.append(f"[{n}" + (", с. " + pages if pages else "") + "]")
            for a in by_evidence[e["id"]]:
                if (
                    a["status"] in ("linked_unverified", "reviewed")
                    and len(a["bibliography_refs"]) == 1
                ):
                    b = bibliography_by_id[a["bibliography_refs"][0]]
                    indirect.setdefault(b["id"], b)
                    refs.append(f"[цит. по {n}, № {b['number']}]")
        return " ".join(dict.fromkeys(refs))

    views = list(sections(data))
    # Assign numbers by document order of first use, including appendices after literature.
    for s in views:
        for t in s["rows"]:
            ref(t)
    for s in views:
        sid = s["id"]
        rows = s["rows"]
        lbl = (sid + ". " if sid[0].isdigit() else "") + s["title"]
        doc.add_heading(clean(lbl), 2 if "." in sid else 1)
        if sid == "literature":
            for i, n in numbers.items():
                doc.add_paragraph(
                    f"[{n}] " + clean(docs[i].get("citation") or bibliography(docs[i]))
                )
            if not numbers:
                doc.add_paragraph("Источники не указаны.")
            if indirect:
                doc.add_heading("Публикации, процитированные в исходных документах", 2)
                doc.add_paragraph(
                    "Косвенные ссылки. Первичные публикации не проверены в отношении данного тезиса."
                )
                for b in indirect.values():
                    doc.add_paragraph(
                        f"Цит. по [{numbers[b['document_id']]}], исходная ссылка № {b['number']}. "
                        + clean(b["description"])
                    )
            continue
        if not rows:
            if sid in ("1", "2", "3") and any(
                v["id"].startswith(sid + ".") and v["rows"] for v in views
            ):
                continue
            doc.add_paragraph(
                "Раздел требует заполнения."
                if s["status"] != "NOT_SELECTED"
                else "Раздел не выбран для подготовки."
            )
            continue
        if sid == "quality":
            q = []
            for n, t in enumerate(rows, 1):
                txt = t.get("structured_data", {}).get("criterion", t["statement"])
                if not clean_mode and t["review_status"] != "EXPERT_CONFIRMED":
                    txt = "Требует проверки. " + txt
                q.append([n, txt + " " + ref(t), "Да / Нет"])
            table(doc, ["№", "Критерии качества", "Оценка"], q)
            continue
        for t in rows:
            status = t["review_status"]
            d = t.get("structured_data", {})
            typ = t.get("knowledge_type")
            refs = ref(t)
            if not clean_mode and status != "EXPERT_CONFIRMED":
                doc.add_paragraph("Требует экспертной проверки", style="Caption")
            if sid in ("A1", "A2", "A3") and t.get("provenance") == "auto":
                doc.add_paragraph(
                    "Материал исходного документа для экспертного заполнения."
                )
            p = doc.add_paragraph()
            r = p.add_run(
                clean(t["statement"] + " " + (refs or "[источник не указан]"))
            )
            if t["kind"] == "recommendation":
                r.bold = True
                doc.add_paragraph(
                    f"Уровень убедительности рекомендаций {t.get('uur') or 'не установлен'} (уровень достоверности доказательств — {t.get('udd') or 'не установлен'})"
                )
                if not clean_mode:
                    if t.get("grade_rationale"):
                        doc.add_paragraph(clean(t["grade_rationale"]))
                    if t.get("source_reported_grades"):
                        doc.add_paragraph(
                            "Уровни в источниках (отдельно от новой оценки): "
                            + clean(
                                "; ".join(
                                    f"УДД {g.get('udd')}, УУР {g.get('uur')}"
                                    for g in t["source_reported_grades"]
                                )
                            )
                        )
            if t.get("comment"):
                doc.add_paragraph("Комментарии. " + clean(t["comment"]))
            if typ == "assessment_scale":
                table(
                    doc,
                    ["Параметр", "Значение"],
                    [
                        (label, d[key])
                        for key, label in (
                            ("name", "Название"),
                            ("purpose", "Назначение"),
                            ("calculation", "Расчёт"),
                            ("unit", "Единица"),
                        )
                        if key in d
                    ],
                )
                if d.get("interpretation"):
                    table(
                        doc,
                        ["Значение", "Интерпретация"],
                        [(v["range"], v["meaning"]) for v in d["interpretation"]],
                    )
            elif typ == "clinical_algorithm":
                pic = diagram(d)
                if pic:
                    from PIL import Image

                    w, h = Image.open(pic).size
                    pic.seek(0)
                    doc.add_picture(pic, width=Cm(min(15, 21 * w / h)))
                ids = {n["id"]: i + 1 for i, n in enumerate(d["nodes"])}
                table(
                    doc,
                    ["№", "Действие / условие"],
                    [(ids[n["id"]], n["label"]) for n in d["nodes"]],
                )
                if d["edges"]:
                    table(
                        doc,
                        ["№ перехода", "Из → в", "Условие"],
                        [
                            (
                                i + 1,
                                f"{ids[e['source']]} → {ids[e['target']]}",
                                e.get("condition", ""),
                            )
                            for i, e in enumerate(d["edges"])
                        ],
                    )
    if not clean_mode:
        used_ids = {i for s in views for t in s["rows"] for i in t["evidence_refs"]}
        doc.add_heading("Приложение к экспертному черновику. Происхождение данных", 1)
        for e in data["evidence_units"]:
            if e["id"] not in used_ids:
                continue
            p = e["provenance"]
            doc.add_paragraph(clean(p["filename"] + " • " + e["id"]))
            for f in e.get("fragments") or [
                dict(
                    page=", ".join(str(m["page"]) for m in p["pages"]),
                    role="assertion",
                    quote=e["source_quote"],
                )
            ]:
                doc.add_paragraph(
                    clean(f"Стр. {f['page']} ({f['role']}). {f['quote']}")
                )
        for a in data.get("citation_audit", []):
            if a["status"] not in ("linked_unverified", "reviewed"):
                doc.add_paragraph(
                    clean(
                        f"Ссылка № {a['number']} · {a['status']} · {a.get('reason', '')} · {a['evidence_ref']}"
                    )
                )
        if data.get("conflicts") or any(
            l["kind"] == "conflict" and l["status"] != "rejected"
            for l in data.get("links", [])
        ):
            doc.add_paragraph(
                "Есть потенциальные противоречия. Проверьте отчёт стадии 5."
            )
    out = BytesIO()
    doc.save(out)
    return out.getvalue()
