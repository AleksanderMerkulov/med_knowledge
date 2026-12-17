import copy, unittest
from io import BytesIO
from docx import Document
from jsonschema import Draft202012Validator
from services.typed_knowledge import (
    typed_schema,
    extract,
    verify_fragments,
    validate_typed,
    citations,
)
from services.knowledge import build_graph, normalize_graph
from services.kr_builder import build_draft, draft_schema
from services.publication import export
from services.manual_edit import edit_card

SCHEMA = typed_schema()
Q1 = "Для учебной ситуации описан метод А."
Q2 = "Условия выполнения описаны отдельно. УУР С, УДД 5. [1]"
BIB = "1. Автор А. Название публикации. 2020."
SCALE = "Шкала А. Автор Б. Название другой публикации [1]."
QUALITY = "Выполнена процедура в учебной ситуации."
ALG = "Сначала действие А. После этого действие Б."
ABSENCE = "Специальные мероприятия не предусмотрены."


def chunk(i, text):
    return {
        "chunk_id": "c" + str(i),
        "chunk": text,
        "pages": [i],
        "chunk_type": "references" if i == 3 else "text",
        "metadata": {},
        "section_path": [],
    }


def fixture():
    texts = [Q1, Q2, BIB, SCALE, QUALITY, ALG, ABSENCE]
    return dict(
        chunks=[chunk(i + 1, t) for i, t in enumerate(texts)],
        pages=[dict(page=i + 1, native_text=t) for i, t in enumerate(texts)],
    )


def f(i, quote, role="assertion"):
    return dict(chunk_id="c" + str(i), page=i, quote=quote, role=role)


def item(i, quote, typ, details, sid, **kw):
    kind = kw.pop("kind", "description")
    k = dict(
        knowledge_type=typ,
        details=details,
        kr_section=sid,
        statement=quote,
        source_quote=quote[:240],
        **kw,
    )
    return dict(statement_type=kind, knowledge=k, fragments=[f(i, quote)])


def reply(op, prompt, data):
    if op == "extract_v09":
        i = int(data["anchor"]["chunk_id"][1:])
        if i == 1:
            a = item(
                1,
                Q1,
                "treatment",
                {"intervention": "метод А"},
                "3.1",
                kind="source_recommendation",
                method="метод А",
                diagnosis="Учебная ситуация",
                patient_group="Все",
                goal="Учебная цель",
                recommendation_type="recommended",
                evidence_grade=5,
                evidence_level="С",
                comment="Условия выполнения описаны отдельно.",
                relations=[
                    {
                        "subject": {"type": "diagnosis", "label": "Учебная ситуация"},
                        "predicate": "treated_by",
                        "object": {"type": "method", "label": "метод А"},
                    }
                ],
            )
            a["fragments"].extend([f(2, Q2, "grade")])
            return dict(items=[a])
        if i == 3:
            return dict(
                items=[
                    item(
                        3,
                        BIB,
                        "bibliography_entry",
                        dict(number=1, reference=BIB),
                        "literature",
                    )
                ]
            )
        if i == 4:
            return dict(
                items=[
                    item(
                        4,
                        SCALE,
                        "assessment_scale",
                        dict(
                            name="Шкала А",
                            purpose="Учебный пример",
                            interpretation=[dict(range="0–1", meaning="Пример")],
                        ),
                        "G",
                    )
                ]
            )
        if i == 5:
            return dict(
                items=[
                    item(
                        5,
                        QUALITY,
                        "quality_criterion",
                        dict(criterion=QUALITY, phase="учебный", measurable=True),
                        "quality",
                    )
                ]
            )
        if i == 6:
            return dict(
                items=[
                    item(
                        6,
                        ALG,
                        "clinical_algorithm",
                        dict(
                            title="Учебный алгоритм",
                            nodes=[
                                dict(id="a", label="Действие А", kind="action"),
                                dict(id="b", label="Действие Б", kind="action"),
                            ],
                            edges=[dict(source="a", target="b")],
                        ),
                        "B",
                    )
                ]
            )
        if i == 7:
            return dict(
                items=[
                    item(
                        7,
                        ABSENCE,
                        "not_applicable",
                        dict(scope="мероприятия", reason=ABSENCE),
                        "4",
                    )
                ]
            )
        return dict(items=[])
    if op == "verify_v09":
        return dict(supported=True, reason="test")
    if op == "graph":
        return dict(valid=True)
    if op == "normalize_v09":
        return dict(duplicates=[], conflicts=[], aliases=[])
    if op == "design":
        return dict(study_design=None)
    if op == "citation_audit":
        return dict(
            verdicts=[
                dict(id=r["id"], possible_mismatch=True, reason="Иное название")
                for r in data["citations"]
            ]
        )
    if op == "route":
        return dict(
            routing=[
                dict(
                    evidence_id=e["id"],
                    sections=[e["knowledge"]["kr_section"]]
                    if e["knowledge"]["kr_section"] in data["sections"]
                    else [],
                )
                for e in data["evidence_units"]
            ]
        )
    if op == "synthesize":
        return dict(
            items=[
                dict(
                    kind="recommendation",
                    statement="Учебный тезис о методе А.",
                    comment="Учебное пояснение",
                    direction="positive",
                    intervention=dict(
                        action="метод А",
                        target_population="Все",
                        outcome="Учебная цель",
                    ),
                    evidence_refs=[e["id"] for e in data["evidence_units"]],
                )
            ],
            conflicts=[],
        )
    if op == "verify":
        return dict(
            verdicts=[
                dict(id=t["id"], supported=True, reason="test") for t in data["items"]
            ]
        )
    raise AssertionError(op)


def make():
    p = fixture()
    cards, st = extract(p, SCHEMA, reply)
    assert st == "COMPLETED", cards
    g, st = build_graph(cards, SCHEMA, lambda op, pr, d: dict(valid=True))
    assert st == "COMPLETED", g
    g, st = normalize_graph(g, SCHEMA, reply)
    assert st == "COMPLETED", g
    return p, g


def make_draft():
    p, g = make()
    inp = dict(
        result_id=1,
        version=1,
        status="COMPLETED",
        document=dict(
            id=1,
            filename="paper.pdf",
            metadata=dict(title="Тест", document_type="guideline"),
        ),
        payload=g,
        source_payload=p,
    )
    return build_draft(
        [inp],
        dict(
            sections=["3.1", "quality", "B", "G", "4", "literature"],
            kr_meta=dict(
                title="Учебный проект",
                year=2026,
                icd_codes=["A00"],
                age_category="adults",
            ),
        ),
        reply,
    )


class TypedTests(unittest.TestCase):
    def test_schemas(self):
        Draft202012Validator.check_schema(SCHEMA)
        Draft202012Validator.check_schema(draft_schema("0.9"))

    def test_multi_page_and_graph(self):
        p, g = make()
        card = g["cards"][0]
        self.assertEqual({m["page"] for m in card["source_matches"]}, {1, 2})
        self.assertEqual(card["review_status"], "SUPPORTED_BY_MODEL")
        self.assertTrue(
            any(
                e["type"] == "treated_by" and e["claim_ids"] == [card["id"]]
                for e in g["graph"]["edges"]
            )
        )
        self.assertTrue(
            any(
                c["knowledge"]["knowledge_type"] == "bibliography_entry"
                for c in g["cards"]
            )
        )

    def test_bad_quote_and_page(self):
        p = fixture()
        with self.assertRaises(ValueError):
            verify_fragments([f(1, "Выдуманная цитата")], "c1", p["chunks"], p["pages"])
        with self.assertRaises(ValueError):
            verify_fragments([f(2, Q2)], "c1", p["chunks"], p["pages"])

    def test_algorithm_validation(self):
        r = item(
            6,
            ALG,
            "clinical_algorithm",
            dict(
                title="x",
                nodes=[dict(id="a", label="A", kind="action")],
                edges=[dict(source="a", target="b")],
            ),
            "B",
        )
        with self.assertRaises(ValueError):
            validate_typed(r["knowledge"], r["statement_type"], SCHEMA)

    def test_manual_edit_resets_review(self):
        p, g = make()
        c = g["cards"][0]
        changes = {
            k: copy.deepcopy(c[k])
            for k in (
                "statement",
                "quote",
                "statement_type",
                "knowledge",
                "partial_knowledge",
                "review_status",
                "fragments",
            )
        }
        changes["statement"] = "Проверенная правка"
        new, changed = edit_card(g, 4, c["id"], changes, SCHEMA, p)
        self.assertTrue(changed)
        self.assertEqual(new["cards"][0]["review_status"], "UNVERIFIED")
        self.assertEqual(g["cards"][0]["statement"], Q1)

    def test_draft_and_docx(self):
        out, st = make_draft()
        self.assertEqual(st, "COMPLETED", out["issues"])
        self.assertEqual(out["schema_version"], "0.9")
        self.assertEqual(
            next(s for s in out["sections"] if s["id"] == "4")["status"],
            "NOT_APPLICABLE",
        )
        self.assertEqual(len(out["quality_criteria"]), 1)
        self.assertEqual(
            out["recommendation_theses"][0]["source_reported_grades"][0]["udd"], 5
        )
        self.assertIsNone(out["recommendation_theses"][0]["udd"])
        self.assertIn("possible_mismatch", [a["status"] for a in out["citation_audit"]])
        self.assertEqual(len(out["bibliography_entries"]), 1)
        doc = Document(BytesIO(export(out, "docx")))
        self.assertTrue(doc.tables)
        self.assertTrue(doc.inline_shapes)
        self.assertTrue(any("оглавление" in p.text.lower() for p in doc.paragraphs))
        self.assertIn("TOC", doc.element.xml)
        self.assertTrue(any("Косвенные ссылки" in p.text for p in doc.paragraphs))
        clean = Document(BytesIO(export(out, "docx_clean")))
        self.assertFalse(
            any("Происхождение данных" in p.text for p in clean.paragraphs)
        )

    def test_citation_ranges(self):
        self.assertEqual(citations([{"quote": "[1, 3–5; 8]"}]), [1, 3, 4, 5, 8])

    def test_quantity_preserves_original(self):
        from services.typed_knowledge import normalized_quantities

        d = normalized_quantities(
            {"details": {"dose": "3,0–3,5 мг", "duration": "после еды"}}
        )
        self.assertEqual(
            d,
            [
                dict(
                    field="dose",
                    raw="3,0–3,5 мг",
                    operator="range",
                    value="3",
                    upper="3.5",
                    unit="mg",
                )
            ],
        )
