import json, os, time
from django.utils import timezone
from core.models import RecommendationRun, RecommendationLog
from .kr_builder import build_draft
from .llm import make_client


class KRCancelled(RuntimeError):
    cancelled = True


def run_recommendation(job):
    if not RecommendationRun.objects.filter(pk=job.pk, status="QUEUED").update(
        status="RUNNING", started_at=timezone.now(), progress="Подготовка"
    ):
        return
    client = None

    def check():
        job.refresh_from_db(fields=["cancel_requested"])
        if job.cancel_requested:
            raise KRCancelled("Остановлено пользователем.")

    def checkpoint(payload, progress):
        check()
        RecommendationRun.objects.filter(pk=job.pk).update(
            payload=payload, progress=progress
        )

    limit = int(os.getenv("LLM_MAX_INPUT_TOKENS", "100000"))

    def ask(operation, instructions, data):
        check()
        size = len((json.dumps(data, ensure_ascii=False) + instructions).encode())
        started = time.monotonic()
        log = RecommendationLog.objects.create(
            run=job,
            message=f"LLM {operation}: request",
            details={
                "operation": operation,
                "model": client.model,
                "system_prompt": instructions,
                "user_content": data,
            },
        )
        try:
            if size > limit:
                raise ValueError(
                    "Превышен консервативный лимит входного контекста; пакет не обрезан."
                )
            r = client.complete_json(
                system_prompt=instructions,
                user_content=data,
                max_output_tokens=int(os.getenv("LLM_MAX_OUTPUT_TOKENS", "16384")),
            )
            log.details.update(
                response=r.response.text,
                request_id=r.response.request_id,
                model_actual=r.response.model,
                prompt_tokens=r.response.prompt_tokens,
                completion_tokens=r.response.completion_tokens,
                elapsed_seconds=time.monotonic() - started,
            )
            if not isinstance(r.data, dict):
                raise ValueError("Ожидался JSON-объект.")
            log.message = f"LLM {operation}: response"
            log.save(update_fields=["details", "message"])
            return r.data
        except Exception as exc:
            log.level = "ERROR"
            log.details.update(
                error=str(exc), elapsed_seconds=time.monotonic() - started
            )
            log.save(update_fields=["details", "level"])
            raise

    try:
        check()
        inputs = []
        for i in job.inputs.select_related("result").order_by("pk"):
            source = i.result
            while source.stage > 1 and source.input_result_id:
                source = source.input_result
            source_payload = source.payload if source.stage == 1 else {}
            inputs.append(
                {
                    "result_id": i.result_id,
                    "version": i.result.version,
                    "status": i.result.status,
                    "document": i.metadata,
                    "payload": i.result.payload,
                    "source_payload": source_payload,
                }
            )
        if not inputs:
            raise ValueError("Нет входных версий графов.")
        client = make_client()
        budget = max(1000, min(45000, limit // 3))
        cfg = job.configuration
        op = cfg.get("operation")
        if op in ("cross", "regenerate"):
            parent = RecommendationRun.objects.get(
                pk=cfg["parent"], project=job.project
            )
            payload, status = parent.payload, parent.status

            def progress(text):
                check()
                RecommendationRun.objects.filter(pk=job.pk).update(progress=text)

            if op == "cross":
                from .cross_kr import compare

                links = compare(payload["evidence_units"], ask, budget, progress)
                previous = {l["id"]: l for l in payload.get("links", [])}
                for link in links:
                    previous.setdefault(link["id"], link)
                payload["links"] = list(previous.values())
            else:
                sid = cfg["sid"]
                fresh, state = build_draft(
                    inputs,
                    {**cfg, "sections": [sid]},
                    ask,
                    lambda _, text: progress(text),
                    budget=budget,
                )
                section = next(s for s in fresh["sections"] if s["id"] == sid)
                if state != "COMPLETED" or not section["item_ids"]:
                    raise ValueError(
                        "Нет полного результата раздела. Исходная версия сохранена. "
                        + str(fresh["issues"][:2])
                    )
                for key in ("section_items", "recommendation_theses"):
                    payload[key] = [
                        t for t in payload[key] if t["kr_section"] != sid
                    ] + fresh[key]
                payload["sections"] = [
                    section if s["id"] == sid else s for s in payload["sections"]
                ]
                for c in fresh["conflicts"]:
                    if c not in payload["conflicts"]:
                        payload["conflicts"].append(c)
                payload["regeneration_report"] = {
                    "section": sid,
                    "routing": fresh["routing"],
                    "evidence": fresh["evidence_units"],
                }
                if payload.get('schema_version')=='0.9':
                    from .kr_v09 import refresh_quality
                    refresh_quality(payload)
                status = "COMPLETED" if status == "EMPTY" else status
        else:
            payload, status = build_draft(inputs, cfg, ask, checkpoint, budget=budget)
        check()
        RecommendationRun.objects.filter(pk=job.pk).update(
            payload=payload,
            status=status,
            progress="Завершено",
            finished_at=timezone.now(),
        )
        RecommendationLog.objects.create(run=job, message=f"Сборка завершена: {status}")
    except Exception as exc:
        status = "CANCELLED" if isinstance(exc, KRCancelled) else "FAILED"
        RecommendationRun.objects.filter(pk=job.pk).update(
            status=status, error=str(exc), finished_at=timezone.now()
        )
        RecommendationLog.objects.create(
            run=job, level="ERROR" if status == "FAILED" else "INFO", message=str(exc)
        )
    finally:
        if client is not None:
            client.close()
