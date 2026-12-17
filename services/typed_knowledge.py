"""Version 0.9 typed extraction; use the frozen legacy path for older ontologies."""

import json, re
from pathlib import Path
from .knowledge import (
    digest,
    norm,
    source_match,
    validate_item,
    prompt,
    schema_validator,
)

PATH = Path(__file__).resolve().parents[1] / "schemas" / "kr_knowledge_v09.schema.json"


def typed_schema():
    return json.loads(PATH.read_text(encoding="utf8"))


def is_typed(schema):
    return "knowledge_type" in schema["$defs"]["knowledge_item"]["properties"]


def validate_typed(k, kind, schema):
    validate_item(k, schema)
    if kind not in ("source_recommendation", "study_result", "description"):
        raise ValueError("Неизвестный тип утверждения")
    if kind != "source_recommendation" and k.get("recommendation_type"):
        raise ValueError("Рекомендация отсутствует в источнике.")
    if kind == "study_result" and k["knowledge_type"] != "study_result":
        raise ValueError("Результат исследования должен быть типизирован.")
    if k["knowledge_type"] == "clinical_algorithm":
        d = k["details"]
        ids = [n["id"] for n in d["nodes"]]
        if len(set(ids)) != len(ids) or any(
            e["source"] not in ids or e["target"] not in ids for e in d["edges"]
        ):
            raise ValueError("Неверные ID алгоритма.")
    if k["knowledge_type"] == "bibliography_entry" and k["kr_section"] != "literature":
        raise ValueError("Библиография должна быть в разделе литературы.")


def verify_fragments(fragments, anchor, chunks, pages):
    if not isinstance(fragments, list) or not fragments or len(fragments) > 32:
        raise ValueError("Требуются фрагменты (1–32).")
    by_id = {
        c["chunk_id"]: c for c in chunks if not c.get("metadata", {}).get("excluded")
    }
    if (
        fragments[0].get("chunk_id") != anchor
        or fragments[0].get("role") != "assertion"
    ):
        raise ValueError("Первый фрагмент тезиса должен относиться к главному чанку.")
    result = []
    for f in fragments:
        cid = f["chunk_id"]
        page = f["page"]
        quote = f["quote"]
        role = f["role"]
        if (
            cid not in by_id
            or type(page) is not int
            or page not in by_id[cid].get("pages", [])
            or not isinstance(quote, str)
            or not norm(quote)
            or role not in ("assertion", "comment", "grade", "citation", "context")
        ):
            raise ValueError("Некорректный фрагмент")
        if norm(quote) not in norm(by_id[cid]["chunk"]):
            raise ValueError("Цитата отсутствует в чанке")
        matches = source_match(quote, pages, [page])
        if not matches:
            matches = source_match(quote, pages, by_id[cid]["pages"])
            if len(matches) != 1:
                raise ValueError("Цитата отсутствует на странице или неоднозначна.")
            page = matches[0]["page"]
        result.append(
            dict(
                chunk_id=cid,
                page=page,
                role=role,
                quote=quote,
                layer=matches[0]["layer"],
            )
        )
    return result


def window(chunks, i):
    a = chunks[i]
    # Adjacent chunks only; section changes can contain continuation of a page.
    return [
        c
        for c in chunks[max(0, i - 1) : i + 2]
        if not c.get("metadata", {}).get("excluded")
    ]


def validate_card(k, kind, schema, frags):
    validate_typed(k, kind, schema)
    if norm(k["source_quote"]) not in norm(frags[0]["quote"]):
        raise ValueError("Краткая цитата не входит в первый фрагмент.")
    if k.get("evidence_grade") is not None or k.get("evidence_level") is not None:
        if not any(f["role"] == "grade" for f in frags):
            raise ValueError("Нет цитаты для уровня доказательности.")
    if k["knowledge_type"] == "bibliography_entry":
        # The exact bibliographic string is mandatory; normalized line wrapping is permitted.
        if norm(k["details"]["reference"]) not in " ".join(
            norm(f["quote"]) for f in frags
        ):
            raise ValueError("Описание литературы отсутствует в цитатах.")


def extract(payload, schema, ask):
    schema_validator(schema)
    chunks = payload.get("chunks", [])
    pages = payload.get("pages", [])
    cards = []
    issues = []
    coverage = []
    seen = set()
    for i, c in enumerate(chunks):
        cid = c["chunk_id"]
        if c.get("metadata", {}).get("excluded"):
            coverage.append(
                dict(chunk_id=cid, status="SKIPPED", reason="Исключён пользователем")
            )
            continue
        errors = 0
        start = len(cards)
        context = window(chunks, i)
        try:

            def brief(x):
                b = {
                    k: x.get(k)
                    for k in (
                        "chunk_id",
                        "chunk",
                        "pages",
                        "section_path",
                        "chunk_type",
                    )
                }
                # Short exact page anchors assist the model without sending full pages again.
                hints = []
                main = norm(x["chunk"])
                for p in pages:
                    if p["page"] not in x.get("pages", []):
                        continue
                    txt = p.get("normalized_text") or p.get("native_text") or ""
                    lines = [
                        line.strip()
                        for line in txt.splitlines()
                        if len(norm(line)) >= 12 and norm(line) in main
                    ]
                    hints.append(
                        {
                            "page": p["page"],
                            "first": lines[0][:180] if lines else "",
                            "last": lines[-1][:180] if lines else "",
                        }
                    )
                b["page_hints"] = hints
                return b

            raw = ask(
                "extract_v09",
                prompt("extract_v09"),
                dict(
                    schema=schema,
                    anchor=brief(c),
                    context=[brief(x) for x in context if x["chunk_id"] != cid],
                ),
            )
            if not isinstance(raw["items"], list):
                raise ValueError("Ожидался массив items")
            for item in raw["items"]:
                try:
                    k = item["knowledge"]
                    kind = item["statement_type"]
                    frags = verify_fragments(item["fragments"], cid, context, pages)
                    validate_card(k, kind, schema, frags)
                    key = digest(
                        [
                            kind,
                            k,
                            [(f["page"], norm(f["quote"]), f["role"]) for f in frags],
                        ]
                    )
                    if key in seen:
                        continue
                    seen.add(key)
                    matches = [dict(page=f["page"], layer=f["layer"]) for f in frags]
                    card = dict(
                        id="claim_" + key,
                        chunk_id=cid,
                        statement_type=kind,
                        statement=k["statement"],
                        quote=frags[0]["quote"],
                        fragments=frags,
                        knowledge=k,
                        partial_knowledge={},
                        source_matches=list(
                            {(m["page"], m["layer"]): m for m in matches}.values()
                        ),
                        review_status="UNVERIFIED",
                    )
                    cards.append(card)
                    verdict = ask(
                        "verify_v09",
                        prompt("verify_v09"),
                        dict(statement_type=kind, knowledge=k, fragments=frags),
                    )
                    card.update(
                        review_status="SUPPORTED_BY_MODEL"
                        if verdict.get("supported") is True
                        else "UNVERIFIED",
                        verification_reason=str(verdict.get("reason", "")),
                    )
                    if card["review_status"] == "UNVERIFIED":
                        errors += 1
                except Exception as exc:
                    if getattr(exc, "cancelled", False):
                        raise
                    issues.append(dict(chunk_id=cid, raw=item, error=str(exc)))
                    errors += 1
            coverage.append(
                dict(
                    chunk_id=cid,
                    status="PARTIAL"
                    if errors
                    else "COMPLETED"
                    if len(cards) > start
                    else "EMPTY",
                    count=len(cards) - start,
                )
            )
        except Exception as exc:
            if getattr(exc, "cancelled", False):
                raise
            issues.append(dict(chunk_id=cid, error=str(exc)))
            coverage.append(dict(chunk_id=cid, status="FAILED"))
    return dict(
        cards=cards, issues=issues, coverage=coverage, knowledge_version="0.9"
    ), "PARTIAL" if any(
        r["status"] in ("PARTIAL", "FAILED") for r in coverage
    ) else "COMPLETED" if cards else "EMPTY"


def signature(k):
    return {
        f: v
        for f, v in k.items()
        if f
        not in (
            "source_quote",
            "statement",
            "grade_rationale",
            "expert_additions",
            "consensus",
        )
    }


def citations(fragments):
    """Only numeric bracketed references explicitly present in grounded text."""
    result = set()
    for f in fragments:
        for m in re.finditer(r"\[\s*\d+(?:\s*[,;–-]\s*\d+)*\s*\]", f["quote"]):
            for part in re.split(r"[,;]", m[0][1:-1]):
                nums = re.findall(r"\d+", part)
                if len(nums) == 2:
                    a, b = map(int, nums)
                    if 0 < a <= b <= a + 100:
                        result.update(range(a, b + 1))
                elif nums and int(nums[0]) > 0:
                    result.add(int(nums[0]))
    return sorted(result)


def normalized_quantities(k):
    """Preserve raw numerical expression; canonicalize only unambiguous single values/ranges."""
    from decimal import Decimal

    detail = k.get("details", {})
    units = {
        "мг": "mg",
        "mg": "mg",
        "г": "g",
        "g": "g",
        "мл": "mL",
        "ml": "mL",
        "мкг": "µg",
        "µg": "µg",
        "mcg": "µg",
        "мка": "µA",
        "µa": "µA",
        "%": "%",
        "°c": "°C",
        "мм": "mm",
        "mm": "mm",
    }
    units = {k.casefold(): v for k, v in units.items()}

    def decimal(x):
        return format(Decimal(x.replace(",", ".")).normalize(), "f")

    results = []
    for field in (
        "value",
        "dose",
        "concentration",
        "threshold",
        "duration",
        "interval",
        "timepoint",
        "effect",
    ):
        raw = detail.get(field)
        if not isinstance(raw, str):
            continue
        txt = norm(raw)
        m = re.fullmatch(
            r"(<=|>=|≤|≥|<|>|=)?\s*(-?\d+(?:[.,]\d+)?)\s*(?:[–—-]\s*(-?\d+(?:[.,]\d+)?))?\s*([^\d]*)",
            txt,
        )
        if not m:
            continue
        unit = m[4].strip() or (
            detail.get("unit", "") if field in ("value", "dose") else ""
        )
        if unit and unit.casefold() not in units:
            continue
        row = dict(
            field=field,
            raw=raw,
            operator=m[1] or ("range" if m[3] else "="),
            value=decimal(m[2]),
            unit=units.get(unit.casefold(), unit),
        )
        if m[3]:
            row["upper"] = decimal(m[3])
        results.append(row)
    return results
