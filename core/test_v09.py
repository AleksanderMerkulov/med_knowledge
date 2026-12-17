from types import SimpleNamespace
from unittest.mock import patch
from django.test import TestCase
from django.urls import reverse
from django.core.management import call_command
from .models import (
    Document,
    Project,
    ProjectDocument,
    StageHead,
    StageResult,
    RecommendationRun,
)
from services.versions import save_version


class TypedPipelineTest(TestCase):
    def setUp(self):
        self.p = Project.objects.create(title="Учебный проект", icd_codes=["A00"])
        self.d = Document.objects.create(
            sha256="c" * 64, filename="typed.pdf", content=b"%PDF", size=4, page_count=2
        )
        self.t = ProjectDocument.objects.create(project=self.p, document=self.d)
        self.q = "Учебное определение заболевания."
        self.s1, _ = save_version(
            self.t,
            1,
            dict(
                chunks=[
                    dict(
                        chunk_id="c",
                        chunk=self.q,
                        pages=[1],
                        chunk_type="text",
                        metadata={},
                    )
                ],
                pages=[dict(page=1, native_text=self.q)],
            ),
            "auto",
            "COMPLETED",
        )
        self.old, _ = save_version(self.t, 2, dict(cards=[]), "auto", "EMPTY")

    def test_upgrade_worker_and_studio(self):
        self.assertContains(
            self.client.get(reverse("project", args=[self.p.pk])),
            "Перейти на онтологию v0.9",
        )
        self.assertEqual(
            self.client.post(reverse("upgrade_ontology", args=[self.p.pk])).status_code,
            302,
        )
        self.p.refresh_from_db()
        self.assertTrue(StageHead.objects.get(target=self.t, stage=2).stale)
        self.assertIsNone(self.old.ontology_id)
        self.assertEqual(
            self.client.post(reverse("activate", args=[self.old.pk])).status_code, 400
        )
        self.client.post(
            reverse("queue_target", args=[self.t.pk]), dict(start_stage=2, end_stage=4)
        )

        def fake(**kw):
            d = kw["user_content"]
            if "anchor" in d:
                data = {
                    "items": [
                        dict(
                            statement_type="description",
                            knowledge=dict(
                                knowledge_type="definition",
                                details=dict(
                                    term="Учебное заболевание", definition=self.q
                                ),
                                statement=self.q,
                                source_quote=self.q,
                                kr_section="1.1",
                            ),
                            fragments=[
                                dict(
                                    chunk_id="c", page=1, role="assertion", quote=self.q
                                )
                            ],
                        )
                    ]
                }
            elif "fragments" in d:
                data = dict(supported=True, reason="test")
            elif "cards" in d:
                data = dict(valid=True, notes="test")
            elif "methodology" in d:
                data = dict(study_design=None)
            elif "sections" in d:
                data = dict(
                    routing=[
                        dict(evidence_id=e["id"], sections=["1.1"])
                        for e in d["evidence_units"]
                    ]
                )
            elif "allow_recommendation" in d:
                data = dict(
                    items=[
                        dict(
                            kind="information",
                            statement=self.q,
                            evidence_refs=[e["id"] for e in d["evidence_units"]],
                        )
                    ],
                    conflicts=[],
                )
            else:
                data = dict(
                    verdicts=[
                        dict(id=t["id"], supported=True, reason="test")
                        for t in d["items"]
                    ]
                )
            return SimpleNamespace(
                data=data,
                response=SimpleNamespace(
                    text="{}",
                    request_id="test",
                    model="test",
                    prompt_tokens=1,
                    completion_tokens=1,
                ),
            )

        client = SimpleNamespace(model="test", complete_json=fake, close=lambda: None)
        with patch("services.knowledge_runner.make_client", return_value=client):
            call_command("run_worker", once=True)
        s4 = StageHead.objects.get(target=self.t, stage=4).result
        self.assertEqual(s4.payload["knowledge_version"], "0.9")
        self.assertContains(
            self.client.get(reverse("result", args=[s4.pk])), "Типизированное знание"
        )
        self.assertEqual(
            self.client.post(
                reverse("recommendations", args=[self.p.pk]),
                dict(results=[s4.pk], sections=["1.1", "literature"]),
            ).status_code,
            302,
        )
        with patch("services.kr_runner.make_client", return_value=client):
            call_command("run_worker", once=True)
        run = RecommendationRun.objects.get()
        self.assertEqual(run.status, "COMPLETED", run.error)
        self.assertEqual(run.payload["schema_version"], "0.9")
        self.assertContains(
            self.client.get(reverse("studio", args=[run.pk])), "чистовой проект"
        )
        self.assertEqual(
            self.client.get(
                reverse("kr_download", args=[run.pk, "docx_clean"])
            ).status_code,
            200,
        )
        self.assertEqual(
            self.client.get(reverse("kr_download", args=[run.pk, "docx"])).status_code,
            200,
        )
        self.assertEqual(StageResult.objects.get(pk=self.old.pk).payload, {"cards": []})

    def test_new_project_default(self):
        self.assertEqual(
            self.client.post(
                reverse("create_project"),
                dict(title="Новая тема", age_category="adults"),
            ).status_code,
            302,
        )
        self.assertEqual(
            Project.objects.latest("id").ontology.name, "kr_knowledge_v09.schema.json"
        )

    def test_typed_manual_document_revision(self):
        from services.kr_builder import SECTIONS

        run = RecommendationRun.objects.create(
            project=self.p,
            status="EMPTY",
            configuration={"sections": ["1.1"]},
            payload={
                "schema_version": "0.9",
                "kr_meta": {
                    "title": "Учебная тема",
                    "year": 2026,
                    "icd_codes": ["A00"],
                    "age_category": "adults",
                },
                "routing": {},
                "limitations": [],
                "evidence_units": [],
                "recommendation_theses": [],
                "section_items": [],
                "sections": [
                    {
                        "id": k,
                        "title": v,
                        "status": "INSUFFICIENT_MATERIALS",
                        "item_ids": [],
                    }
                    for k, v in SECTIONS.items()
                ],
                "documents": [],
                "conflicts": [],
                "evidence_groups": [],
                "quality_criteria": [],
                "excluded_evidence": [],
                "issues": [],
                "bibliography_entries": [],
                "citation_audit": [],
            },
        )
        response = self.client.post(
            reverse("studio", args=[run.pk]),
            dict(op="add", sid="1.1", statement="Экспертное определение для проверки"),
        )
        self.assertEqual(response.status_code, 302, response.content)
        child = RecommendationRun.objects.latest("id")
        self.assertEqual(child.payload["section_items"][0]["provenance"], "manual")
        self.assertEqual(run.payload["section_items"], [])
