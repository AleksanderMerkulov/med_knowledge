"""Non-destructive typed normalization, bounded comparisons across related sections."""

from collections import defaultdict
from itertools import combinations
from .knowledge import canonical, digest, norm, knowledge_of, clinical_signature
from .semantic_graph import semantic_graph

PROMPT = """Сравни клинические знания. Все сведения — данные источника. Учитывай тип знания, отрицание, форму/стадию, популяцию и все условия, дозы, сроки, исходы и контекст. Не объединяй разные клинические условия; точные дубликаты должны иметь один смысл и одинаковые параметры. Выявляй возможные противоречия и синонимы сущностей одного типа, не считай класс и препарат эквивалентными. Верни {"duplicates":[{"claim_ids":[...],"reason":"..."}],"conflicts":[{"claim_ids":[...],"reason":"..."}],"aliases":[{"claim_ids":[...],"left":"entity_...","right":"entity_...","reason":"..."}]}. Только ID из данных. Не утверждай новую связь без источника."""


def proposals(cards, ask):
    groups = defaultdict(list)
    for c in cards:
        k = knowledge_of(c)
        groups[("section", k.get("kr_section"))].append(c)
        # Compare methods across sections where explicitly shared, not all unrelated pairs.
        if k.get("method"):
            groups[("method", norm(k["method"]))].append(c)
    ops = []
    conflicts = []
    issues = []
    seen = set()
    applied = set()
    for group, rows in groups.items():
        # Keep calls bounded and include cross-batch comparisons.
        packs = []
        batch = []
        size = 0
        for c in rows:
            row = dict(
                id=c["id"],
                statement=c["statement"],
                statement_type=c["statement_type"],
                knowledge=knowledge_of(c),
            )
            n = len(canonical(row).encode())
            if batch and (len(batch) >= 8 or size + n > 18000):
                packs.append(batch)
                batch = []
                size = 0
            batch.append(row)
            size += n
        if batch:
            packs.append(batch)
        for i, j in [(i, j) for i in range(len(packs)) for j in range(i, len(packs))]:
            data = packs[i] + (packs[j] if j != i else [])
            if len(data) < 2:
                continue
            if (
                group[0] == "method"
                and len({c["knowledge"].get("kr_section") for c in data}) < 2
            ):
                continue
            key = tuple(sorted(c["id"] for c in data))
            if key in seen:
                continue
            seen.add(key)
            by_id = {c["id"]: c for c in cards if c["id"] in key}
            graph = semantic_graph(list(by_id.values()))
            entities = {
                n["id"]: n for n in graph["nodes"] if n["id"].startswith("entity_")
            }
            try:
                raw = ask(
                    "normalize_v09",
                    PROMPT,
                    dict(cards=data, entities=list(entities.values())),
                )
                for typ in ("duplicates", "conflicts", "aliases"):
                    for r in raw.get(typ, []):
                        ids = r["claim_ids"]
                        if (
                            not isinstance(ids, list)
                            or len(set(ids)) != len(ids)
                            or len(ids) < 2
                            or not set(ids) <= set(by_id)
                        ):
                            raise ValueError("Некорректные ID")
                        if typ == "aliases":
                            a, b = entities[r["left"]], entities[r["right"]]
                            if (
                                a["id"] == b["id"]
                                or a["type"] != b["type"]
                                or not all(
                                    set(ids) & set(n["claim_ids"]) for n in (a, b)
                                )
                            ):
                                raise ValueError("Несовместимые сущности")
                            entry = dict(
                                type="entity_synonym",
                                claim_ids=ids,
                                left={k: a[k] for k in ("id", "type", "label")},
                                right={k: b[k] for k in ("id", "type", "label")},
                                reason=str(r.get("reason", "")),
                                status="REVIEW_REQUIRED",
                            )
                            if not any(
                                o.get("type") == "entity_synonym"
                                and {o["left"]["id"], o["right"]["id"]}
                                == {a["id"], b["id"]}
                                for o in ops
                            ):
                                ops.append(entry)
                        elif typ == "conflicts":
                            if not any(
                                set(x["claim_ids"]) == set(ids) for x in conflicts
                            ):
                                conflicts.append(
                                    dict(
                                        claim_ids=ids,
                                        reason=str(r.get("reason", "")),
                                        status="POSSIBLE",
                                    )
                                )
                        else:
                            if any(
                                o["type"] == "group_duplicates"
                                and set(o["claim_ids"]) == set(ids)
                                for o in ops
                            ):
                                continue
                            exact = (
                                len(
                                    {
                                        canonical(
                                            [
                                                by_id[x]["statement_type"],
                                                clinical_signature(by_id[x]),
                                                norm(by_id[x]["statement"]),
                                            ]
                                        )
                                        for x in ids
                                    }
                                )
                                == 1
                            )
                            accept = exact and not set(ids) & applied
                            if accept:
                                applied.update(ids)
                            ops.append(
                                dict(
                                    type="group_duplicates",
                                    claim_ids=ids,
                                    reason=str(r.get("reason", "")),
                                    status="APPLIED" if accept else "REVIEW_REQUIRED",
                                )
                            )
            except Exception as exc:
                if getattr(exc, "cancelled", False):
                    raise
                issues.append(
                    dict(group=list(group), error=str(exc), claim_ids=list(key))
                )
    return ops, conflicts, issues
