from io import BytesIO
from unittest.mock import patch
from django.test import TestCase
from django.urls import reverse
from docx import Document
from . import test_v05
from .models import RecommendationRun
from services.cross_kr import compare, network
from services.kr_runner import run_recommendation
from copy import deepcopy
from types import SimpleNamespace


class StudioTest(TestCase):
    def setUp(self):
        test_v05.V05IntegrationTests.setUp(self)
        self.client.post(
            reverse("recommendations", args=[self.p.pk]),
            {"results": [self.s4.pk], "sections": ["3.1", "literature"]},
        )
        self.run = RecommendationRun.objects.get()
        self.process(self.run)

    def process(self, run):
        def answer(**kw):
            d = kw["user_content"]
            ids = [e["id"] for e in d.get("evidence_units", [])]
            if "methodology" in d:
                data = {"study_design": None}
            elif "sections" in d:
                data = {
                    "routing": [{"evidence_id": i, "sections": ["3.1"]} for i in ids]
                }
            elif "allow_recommendation" in d:
                data = {
                    "items": [
                        {
                            "kind": "information",
                            "statement": "Тестовый информационный тезис.",
                            "evidence_refs": ids,
                        }
                    ]
                }
            else:
                data = {
                    "verdicts": [
                        {"id": i["id"], "supported": True, "reason": "test"}
                        for i in d["items"]
                    ]
                }
            return SimpleNamespace(
                data=data,
                response=SimpleNamespace(
                    text="{}",
                    request_id="x",
                    model="test",
                    prompt_tokens=1,
                    completion_tokens=1,
                ),
            )

        with patch(
            "services.kr_runner.make_client",
            return_value=SimpleNamespace(
                model="test", complete_json=answer, close=lambda: None
            ),
        ):
            run_recommendation(run)
        run.refresh_from_db()
        self.assertEqual(run.status, "COMPLETED", run.error)

    def edit(self, **kw):
        r = self.client.post(reverse("studio", args=[self.run.pk]), kw)
        self.assertEqual(r.status_code, 302, r.content)
        self.run = RecommendationRun.objects.latest("id")

    def test_edit_export(self):
        old = self.run
        self.edit(
            op="add",
            sid="quality",
            statement="Проверен критерий",
            refs=[old.payload["evidence_units"][0]["id"]],
        )
        old.refresh_from_db()
        self.assertEqual(len(old.payload["section_items"]), 1)
        self.assertContains(
            self.client.get(reverse("studio", args=[self.run.pk])), "Проверен критерий"
        )

        def get(fmt):
            return self.client.get(reverse("kr_download", args=[self.run.pk, fmt]))

        doc = Document(BytesIO(get("docx").content))
        content = " ".join(p.text for p in doc.paragraphs) + " " + " ".join(c.text for t in doc.tables for r in t.rows for c in r.cells)
        for t in ("Проверен критерий", "[1, с. 1]", "[1] paper.pdf"):
            self.assertIn(t, content)
        self.assertContains(get("md"), "Проверен критерий")
        self.assertEqual(get("strict").status_code, 400)
        self.edit(op="regenerate", sid="3.1")
        self.process(self.run)
        self.assertIn(
            "Проверен критерий",
            [t["statement"] for t in self.run.payload["section_items"]],
        )

    def test_bad_refs(self):
        self.assertEqual(
            self.client.post(
                reverse("studio", args=[self.run.pk]),
                dict(op="add", sid="B", statement="Алгоритм", refs=["bad"]),
            ).status_code,
            400,
        )

    def test_pairs(self):
        data = self.run.payload
        e = deepcopy(data["evidence_units"][0])
        e["id"] = "ev_test"
        e["provenance"]["document_id"] = 99
        e["knowledge"]["method"] = "Другое название"
        data["documents"].append(dict(id=99, filename="2.pdf"))
        data["evidence_units"].append(e)

        def ask(*args):
            return dict(
                links=[
                    dict(
                        left=data["evidence_units"][0]["id"],
                        right=e["id"],
                        kind="synonym",
                        field="method",
                        reason="test",
                    )
                ]
            )

        data["links"] = compare(data["evidence_units"], ask, 10000, lambda x: None)
        self.assertIn("synonym", [x["type"] for x in network(data)["edges"]])
        data["links"][0]["status"] = "rejected"
        self.assertNotIn("synonym", [x["type"] for x in network(data)["edges"]])
        with self.assertRaises(ValueError):
            compare(
                data["evidence_units"],
                lambda *a: dict(
                    links=[dict(left="bad", right=e["id"], kind="conflict", reason="x")]
                ),
                10000,
                lambda x: None,
            )

    def test_strict_export(self):
        data = self.run.payload
        data["kr_meta"].update(icd_codes=["A00"], title="Проект тестирования")
        e = data["evidence_units"][0]
        t = data["section_items"].pop()
        data["recommendation_theses"] = [t]
        next(s for s in data["sections"] if s["id"] == "3.1")["item_ids"] = ["rec_demo"]
        t.update(
            id="rec_demo",
            kind="recommendation",
            direction="positive",
            intervention={"type": "therapeutic", "scale_ref": "udd_treatment"},
        )
        self.run.save()
        self.edit(
            op="source",
            eid=e["id"],
            design="rct",
            level="2",
            title="Тестовый источник",
            note="Тест",
        )
        self.edit(
            op="save",
            item="rec_demo",
            sid="3.1",
            refs=[e["id"]],
            statement=t["statement"],
            confirm="on",
            udd="2",
            uur="B",
            reason="Тестовое обоснование",
        )
        r = self.client.get(reverse("kr_download", args=[self.run.pk, "strict"]))
        self.assertEqual(r.status_code, 200, r.content.decode())
