import io, json, re
from jsonschema import Draft202012Validator
from .kr_builder import ROOT, SECTIONS

SCHEMA = json.loads(
    (ROOT / "schemas/kr_recommendation.schema.json").read_text(encoding="utf8")
)
DESIGNS = SCHEMA["$defs"]["study_design_enum"]["enum"]


def bibliography(d):
    m = d.get("metadata") or {}
    authors = m.get("authors")
    if isinstance(authors, list):
        authors = ", ".join(map(str, authors))
    return ". ".join(
        str(x)
        for x in (
            authors,
            m.get("title") or d["filename"],
            m.get("journal"),
            m.get("year"),
            m.get("doi"),
            d["filename"] if m.get("title") else "",
        )
        if x
    )


def sections(data):
    items = {e["id"]: e for e in data["section_items"] + data["recommendation_theses"]}
    ev = {e["id"]: e for e in data["evidence_units"]}
    for s in data["sections"]:
        yield {
            **s,
            "rows": [
                dict(items[i], sources=[ev[r] for r in items[i]["evidence_refs"]])
                for i in s["item_ids"]
            ],
        }


def inspect(data):
    schema = SCHEMA

    def project(kind, row):
        return {
            k: v for k, v in row.items() if k in schema["$defs"][kind]["properties"]
        }

    rec = data["recommendation_theses"]
    used = {r for t in rec for r in t["evidence_refs"]}
    strict = dict(
        kr_meta=project("kr_meta", data["kr_meta"]),
        recommendation_theses=[project("recommendation_thesis", t) for t in rec],
        evidence_units=[
            project("evidence_unit", e)
            for e in data["evidence_units"]
            if e["id"] in used
        ],
    )
    errors = [
        f"{e.json_path} — {e.message}"
        for e in Draft202012Validator(schema).iter_errors(strict)
    ]
    if any(not t["evidence_refs"] for t in rec):
        errors.append("Нет ссылок на доказательства.")
    if not rec:
        errors.append("Нет тезисов-рекомендаций.")
    if used != {e["id"] for e in strict["evidence_units"]}:
        errors.append("Пропущено доказательство.")
    if any(t["review_status"] != "EXPERT_CONFIRMED" for t in rec):
        errors.append("Не все рекомендации проверены экспертом.")
    if data["conflicts"] or any(
        l["kind"] == "conflict" and l["status"] != "rejected"
        for l in data.get("links", [])
    ):
        errors.append("Есть потенциальные противоречия.")
    issues = []
    if [s["id"] for s in data["sections"]] != list(SECTIONS):
        issues.append("Нарушена структура.")
    for s in sections(data):
        if not s["rows"] and s["id"] not in ("1", "literature"):
            issues.append("Нет текста • " + s["title"])
        for t in s["rows"]:
            if s["id"] == "quality" and not t.get("measurable"):
                issues.append(
                    "Не подтверждена измеримость критерия • " + t["statement"][:60]
                )
            if not t["sources"]:
                issues.append(s["id"] + " • нет источника у экспертного текста")
            if t["review_status"] != "EXPERT_CONFIRMED":
                issues.append(s["id"] + " • нужна проверка " + t["statement"][:64])
    for d in data["documents"]:
        if not all(d["metadata"].get(k) for k in ("title", "year", "authors")):
            issues.append("Неполная библиография • " + d["filename"])
    return strict, errors, issues


def lines(data):
    meta = data["kr_meta"]
    yield 0, meta["title"]
    yield (
        -1,
        "Исследовательский черновик. Требуется экспертная проверка. УДД и УУР предварительные.",
    )
    yield (
        -1,
        " · ".join(
            map(
                str,
                filter(
                    None,
                    [
                        meta.get(k)
                        for k in ("year", "developer_org", "age_category", "icd_codes")
                    ],
                ),
            )
        ),
    )
    docs = {d["id"]: d for d in data["documents"]}
    numbers = {}
    heading = False
    for s in sections(data):
        if not s["rows"] or s["id"] == "literature":
            continue
        if (
            s["id"].startswith("1.")
            and not heading
            and not any(x["id"] == "1" and x["item_ids"] for x in data["sections"])
        ):
            yield 1, "1. " + SECTIONS["1"]
            heading = True
        yield (
            2 if "." in s["id"] else 1,
            (s["id"] + ". " if s["id"][0].isdigit() else "") + s["title"],
        )
        for t in s["rows"]:
            refs = []
            for e in t["sources"]:
                p = e["provenance"]
                i = p["document_id"]
                n = numbers.setdefault(i, len(numbers) + 1)
                pages = ", ".join(
                    dict.fromkeys(str(m["page"]) for m in p["pages"] if m.get("page"))
                )
                refs.append(f"[{n}" + (", с. " + pages if pages else "") + "]")
            label = (
                "Требует проверки • "
                if t["review_status"] != "EXPERT_CONFIRMED"
                else ""
            )
            if t["provenance"] == "manual":
                label += "Экспертный текст • "
            if s["id"] == "quality":
                label += str(t.get("phase", "")) + " • Да / Нет • "
            yield (
                -1,
                label
                + t["statement"]
                + " "
                + (" ".join(dict.fromkeys(refs)) or "[нет ссылки]"),
            )
            if t.get("comment"):
                yield -1, t["comment"]
            if t["kind"] == "recommendation":
                yield (
                    -1,
                    f"УДД {t.get('udd') or '—'} · УУР {t.get('uur') or '—'} • {t.get('grade_rationale', '')}",
                )
    yield 1, SECTIONS["literature"]
    for i, n in numbers.items():
        yield -1, f"[{n}] " + (docs[i].get("citation") or bibliography(docs[i]))
    if data["conflicts"] or any(
        l["kind"] == "conflict" and l["status"] != "rejected"
        for l in data.get("links", [])
    ):
        yield -1, "Есть потенциальные противоречия. Проверьте отчёт стадии 5."


def export(data, fmt):
    if fmt == "md":
        return "\n\n".join(
            ("#" * (level + 1) + " " if level >= 0 else "") + text
            for level, text in lines(data)
        )
    from docx import Document

    doc = Document()
    for level, text in lines(data):
        text = re.sub("[\x00-\x08\x0b-\x0c\x0e-\x1f]", "", text)
        if level >= 0:
            doc.add_heading(text, level)
        else:
            doc.add_paragraph(text)
    out = io.BytesIO()
    doc.save(out)
    return out.getvalue()
