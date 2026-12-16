import uuid, json
from django.http import HttpResponse, HttpResponseBadRequest
from django.shortcuts import render, redirect, get_object_or_404
from django.db import IntegrityError, transaction
from django.utils import timezone
from django.views.decorators.http import require_http_methods, require_safe
from .models import RecommendationRun, RecommendationInput, RecommendationLog, StageHead
from services.kr_builder import ROUTABLE, SECTIONS
from services.publication import inspect, sections, bibliography, export, DESIGNS
from services.cross_kr import network


def finished(pk):
    return get_object_or_404(
        RecommendationRun, pk=pk, status__in=["COMPLETED", "PARTIAL", "EMPTY"]
    )


def update(data, p):
    op = p.get("op")
    sid = p.get("sid")
    if op == "source":
        e = next(e for e in data["evidence_units"] if e["id"] == p["eid"])
        if (
            p["design"] not in DESIGNS
            or p["level"] not in list("12345")
            or not p["title"].strip()
            or not p["note"].strip()
        ):
            raise ValueError("Укажите название, дизайн, уровень и обоснование.")
        e["source"].update(title=p["title"].strip(), study_design=p["design"])
        e.update(udd_source=int(p["level"]), expert_note=p["note"].strip())
        for t in data["recommendation_theses"]:
            if e["id"] in t["evidence_refs"]:
                t.update(
                    review_status="REVIEW_REQUIRED",
                    udd=None,
                    uur=None,
                    grade_rationale="",
                    grade_evidence_refs=[],
                )
        return
    if op == "cite":
        d = next(d for d in data["documents"] if str(d["id"]) == p["doc"])
        d["citation"] = p["citation"].strip()
        return
    if op == "review":
        link = next(l for l in data["links"] if l["id"] == p["link"])
        if p["status"] not in ("accepted", "rejected", "pending"):
            raise ValueError
        link["status"] = p["status"]
        return
    s = next(s for s in data["sections"] if s["id"] == sid and sid != "literature")
    if op == "add":
        row = dict(
            id="info_" + uuid.uuid4().hex,
            kind="information",
            kr_section=sid,
            provenance="manual",
            statement="",
            evidence_refs=[],
        )
        data["section_items"].append(row)
        s["item_ids"].append(row["id"])
    else:
        row = next(
            t
            for t in data["section_items"] + data["recommendation_theses"]
            if t["id"] == p["item"] and t["kr_section"] == sid
        )
    s["status"] = "EDITED"
    if op == "delete":
        s["item_ids"].remove(row["id"])
        data[
            "recommendation_theses"
            if row["kind"] == "recommendation"
            else "section_items"
        ].remove(row)
        return
    text = p["statement"].strip()
    refs = list(dict.fromkeys(p.getlist("refs")))
    if (
        op not in ("add", "save")
        or not text
        or not set(refs) <= {e["id"] for e in data["evidence_units"]}
        or (not refs and row["kind"] == "recommendation")
    ):
        raise ValueError
    changed = text != row["statement"] or refs != row["evidence_refs"]
    if sid == "quality":
        row.update(phase=p.get("phase", ""), measurable=bool(p.get("measurable")))
    if changed:
        row.update(
            verification_reason="После правки проверка модели не переносится.",
            provenance="manual",
        )
        if row["kind"] == "recommendation":
            row.update(
                udd=None,
                uur=None,
                grade_rationale="",
                grade_evidence_refs=[],
                review_flags=["EXPERT_REVIEW_REQUIRED"],
            )
    row.update(
        statement=text,
        evidence_refs=refs,
        comment=p.get("comment", "").strip(),
        review_status="EXPERT_CONFIRMED" if p.get("confirm") else "REVIEW_REQUIRED",
    )
    if row["kind"] == "recommendation":
        if (
            p.get("direction") in ("positive", "negative")
            and p["direction"] != row["direction"]
        ):
            row.update(
                direction=p["direction"],
                provenance="manual",
                udd=None,
                uur=None,
                grade_rationale="",
                grade_evidence_refs=[],
                verification_reason="Направление изменено экспертом.",
            )
            changed = True
        if changed and p.get("confirm"):
            raise ValueError(
                "Сначала сохраните изменённый текст без подтверждения, затем проверьте его и оцените заново."
            )
        if not changed:
            grade = p.get("udd")
            strength = p.get("uur")
            reason = p.get("reason", "").strip()
            if grade or strength:
                if (
                    grade not in list("12345")
                    or strength not in list("ABC")
                    or not reason
                ):
                    raise ValueError("Укажите оба уровня и обоснование.")
            if p.get("confirm"):
                row.update(
                    provenance="auto+expert_review"
                    if row["provenance"] == "auto"
                    else row["provenance"],
                    review_flags=[
                        x
                        for x in row.get("review_flags", [])
                        if x != "EXPERT_REVIEW_REQUIRED"
                    ],
                )
            row.update(
                udd=int(grade) if grade else None,
                uur=strength or None,
                grade_rationale=reason,
            )


@require_http_methods(["GET", "POST"])
def studio(request, pk):
    run = finished(pk)
    data = run.payload
    if request.method == "POST":
        p = request.POST
        op = p.get("op")
        sid = p.get("sid")
        cfg = {
            k: v
            for k, v in run.configuration.items()
            if k not in ("operation", "parent", "sid")
        }
        cfg.update(operation=op, parent=pk, sid=sid)
        queued = op in ("cross", "regenerate")
        try:
            if op == "regenerate":
                if sid not in ROUTABLE:
                    raise ValueError
            elif op == "cross":
                if (
                    len(
                        {e["provenance"]["document_id"] for e in data["evidence_units"]}
                    )
                    < 2
                ):
                    raise ValueError("Нужны доказательства минимум из двух документов.")
            else:
                update(data, p)
            if not queued:
                data["quality_criteria"] = [
                    dict(
                        text=t["statement"],
                        phase=t.get("phase", ""),
                        measurable=t.get("measurable", False),
                        evidence_refs=t["evidence_refs"],
                    )
                    for t in data["section_items"]
                    if t["kr_section"] == "quality"
                ]
                data["editor_version"] = "0.8"
            with transaction.atomic():
                child = RecommendationRun.objects.create(
                    project=run.project,
                    configuration=cfg,
                    status="QUEUED" if queued else run.status,
                    payload={} if queued else data,
                    progress="В очереди" if queued else "Редакция",
                    finished_at=None if queued else timezone.now(),
                )
                for i in run.inputs.all():
                    RecommendationInput.objects.create(
                        run=child, result_id=i.result_id, metadata=i.metadata
                    )
                RecommendationLog.objects.create(
                    run=child,
                    message=f"{op} • исходная версия #{pk}",
                    details={"section": sid, "item": p.get("item")},
                )
            response = redirect("kr_run" if queued else "studio", pk=child.pk)
            if not queued:
                response["Location"] += "#" + (
                    sid
                    if sid in SECTIONS
                    else "graph"
                    if op == "review"
                    else "literature"
                )
            return response
        except IntegrityError:
            return HttpResponse(
                "Уже есть активная задача. Дождитесь завершения.", status=409
            )
        except (ValueError, KeyError, StopIteration) as e:
            return HttpResponseBadRequest(
                str(e) or "Проверьте текст, раздел и источники.",
                content_type="text/plain",
            )
    strict, errors, issues = inspect(data)
    for d in data["documents"]:
        d["citation"] = d.get("citation") or bibliography(d)
    ev = {e["id"]: e for e in data["evidence_units"]}
    links = [dict(l, a=ev[l["left"]], b=ev[l["right"]]) for l in data.get("links", [])]
    current = set(
        StageHead.objects.filter(
            target__project=run.project, stage=4, stale=False
        ).values_list("result_id", flat=True)
    )
    return render(
        request,
        "core/studio.html",
        dict(
            run=run,
            designs=DESIGNS,
            sections=list(sections(data)),
            routes=ROUTABLE,
            errors=errors,
            issues=issues,
            graph=network(data),
            links=links,
            stale=any(i.result_id not in current for i in run.inputs.all()),
            children=run.project.recommendation_runs.filter(
                configuration__parent=pk
            ).only("id", "status"),
        ),
    )


@require_safe
def download(request, pk, fmt):
    data = finished(pk).payload
    if fmt == "strict":
        value, errors, _ = inspect(data)
        if errors:
            return HttpResponseBadRequest("\n".join(errors), content_type="text/plain")
        body = json.dumps(value, ensure_ascii=False, indent=2)
        fmt = "json"
    elif fmt in ("md", "docx"):
        body = export(data, fmt)
    else:
        return HttpResponseBadRequest()
    response = HttpResponse(
        body,
        content_type={
            "json": "application/json",
            "md": "text/markdown; charset=utf-8",
            "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        }[fmt],
    )
    response["Content-Disposition"] = f'attachment; filename="KR-{pk}.{fmt}"'
    return response
