"""Manual result editing. Does not change the automatic extraction pipeline."""
import copy
from .knowledge import (validate_item, validate_partial, norm, source_match,
                        graph_for, canonical_graph, digest)

REVIEW_STATUSES = ('UNVERIFIED', 'SUPPORTED_BY_MODEL', 'EXPERT_CONFIRMED', 'REJECTED')


def edit_card(payload, stage, card_id, changes, schema, source_payload, expert_confirm=False):
    """Edit one evidence card, keeping its identity and original version intact.

    Stages 3/4 use the same schema-defined fields as the automatic graph builder.
    No free-form edges are accepted: a graph edit is a change to an attributed claim.
    """
    out = copy.deepcopy(payload)
    matches = [c for c in out['cards'] if c['id'] == card_id]
    if len(matches) != 1:
        raise ValueError('Карточка не найдена или её ID неоднозначен.')
    card = matches[0]
    previous = copy.deepcopy(card)
    statement = changes['statement'].strip()
    quote = changes['quote'].strip()
    kind = changes['statement_type']
    knowledge = changes['knowledge']
    partial = changes['partial_knowledge']
    status = changes['review_status']
    if not statement or not quote:
        raise ValueError('Формулировка и цитата не могут быть пустыми.')
    if kind not in ('source_recommendation', 'study_result', 'description'):
        raise ValueError('Неизвестный тип утверждения.')
    if status not in REVIEW_STATUSES:
        raise ValueError('Неизвестный статус проверки.')
    if knowledge and knowledge.get('knowledge_type'):
        from .typed_knowledge import verify_fragments, validate_card, window
        chunks=source_payload.get('chunks',[])
        i=next((i for i,c in enumerate(chunks) if c['chunk_id']==card['chunk_id']),None)
        if i is None:raise ValueError('Не найден исходный чанк')
        frags=verify_fragments(changes.get('fragments',card.get('fragments',[])),card['chunk_id'],window(chunks,i),source_payload.get('pages',[]))
        knowledge['statement']=statement
        validate_card(knowledge,kind,schema,frags)
        found=list({(f['page'],f['layer']):{'page':f['page'],'layer':f['layer']} for f in frags}.values())
        quote=frags[0]['quote']
        card['fragments']=frags
    else:
        if previous.get('fragments'):raise ValueError('Типизированная карточка требует полной схемы и фрагментов.')
        if knowledge is not None:
            if kind != 'source_recommendation':
                raise ValueError('Результат исследования не может быть выдан за рекомендацию источника.')
            validate_item(knowledge, schema)
            if norm(knowledge['source_quote']) not in norm(quote):
                raise ValueError('source_quote должна входить в полную цитату.')
        validate_partial(partial, schema)
        chunk = next((c for c in source_payload.get('chunks', []) if c['chunk_id'] == card['chunk_id']), None)
        if chunk is None:raise ValueError('Не найден исходный чанк этой версии.')
        found = source_match(quote, source_payload.get('pages', []), chunk.get('pages', []))
        if quote != previous['quote'] and not found:raise ValueError('Исправленная цитата не найдена на исходных страницах чанка.')
    card.update(statement=statement, quote=quote, statement_type=kind, knowledge=knowledge,
                partial_knowledge=partial, source_matches=found, review_status=status)
    semantic_changed = any(card.get(k) != previous.get(k) for k in
                           ('statement', 'quote', 'statement_type', 'knowledge', 'partial_knowledge', 'source_matches','fragments'))
    if status == 'SUPPORTED_BY_MODEL' and (semantic_changed or previous['review_status'] != status):
        card['review_status'] = 'UNVERIFIED'
    if status == 'EXPERT_CONFIRMED':
        if not found:
            raise ValueError('Экспертное подтверждение невозможно без найденной цитаты.')
        if (semantic_changed or previous['review_status'] != status) and not expert_confirm:
            raise ValueError('Отметьте явное подтверждение экспертом после проверки источника.')
    changed = semantic_changed or card['review_status'] != previous['review_status']
    if not changed:
        return out, False
    if semantic_changed or card['review_status'] != previous['review_status']:
        card['verification_reason'] = ('Подтверждено пользователем вручную.' if card['review_status'] == 'EXPERT_CONFIRMED'
                                       else 'Ручное изменение: прежняя оценка модели не переносится.' if semantic_changed
                                       else 'Статус изменён пользователем вручную.')
    card['manual_edit'] = True
    if stage==4 and knowledge and knowledge.get('knowledge_type'):
        from .typed_knowledge import normalized_quantities
        card['normalized_quantities']=normalized_quantities(knowledge)
    if stage == 3:
        groups = {}
        for c in out['cards']:
            groups.setdefault(c['chunk_id'], []).append(c)
        old_local = {g['chunk_id']: g for g in out.get('local_graphs', [])}
        local = []
        for cid, cards in groups.items():
            if cid == card['chunk_id'] or cid not in old_local:
                local.append({'chunk_id': cid, **graph_for(cards), 'manual_review_required': True})
            else:
                local.append(old_local[cid])
        out['local_graphs'] = local
        out['graph'] = {'nodes': [n for g in local for n in g['nodes']],
                        'edges': [e for g in local for e in g['edges']]}
        out.setdefault('manual_notes', []).append({'claim_id': card_id, 'message': 'Локальный граф пересобран из ручной правки. Прежняя оценка модели не переносится.'})
    elif stage == 4:
        # Preserve the input-stage graph independently of the manually revised pre-normalization graph.
        out.setdefault('source_stage_graph', copy.deepcopy(out.get('original_graph', {})))
        raw = graph_for(out['cards'])
        out['graph'], out['node_aliases'] = canonical_graph(raw)
        out['original_graph'] = raw
        valid = {c['id'] for c in out['cards'] if c['review_status'] in ('SUPPORTED_BY_MODEL', 'EXPERT_CONFIRMED')}
        for key in ('operations', 'conflicts'):
            for entry in out.get(key, []):
                if card_id in entry.get('claim_ids', []):
                    entry.setdefault('previous_status', entry.get('status'))
                    entry['status'] = 'REVIEW_REQUIRED'
        groups = []
        used = set()
        for g in out.get('groups', []):
            ids = g['claim_ids']
            if card_id not in ids and set(ids) <= valid and not set(ids) & used:
                groups.append(g)
                used.update(ids)
        for cid in sorted(valid - used):
            groups.append({'id': 'group_' + digest([cid]), 'claim_ids': [cid]})
        out['groups'] = groups
        out.setdefault('manual_notes', []).append({'claim_id': card_id, 'message': 'Граф пересобран после правки. Затронутые объединения и конфликты требуют повторной проверки.'})
    return out, True


def graph_views(payload, stage):
    """Read-only render data for all graph variants, including empty graphs."""
    if stage == 3:
        graphs = [{'key': 'document', 'title': 'Общий граф документа', 'graph': payload.get('graph', {})}]
        graphs += [{'key': 'local:' + str(g['chunk_id']), 'title': 'Чанк: ' + str(g['chunk_id']), 'graph': g}
                   for g in payload.get('local_graphs', [])]
    elif stage == 4:
        graphs = [{'key': 'normalized', 'title': 'Нормализованный граф', 'graph': payload.get('graph', {})},
                  {'key': 'original', 'title': 'Граф до нормализации', 'graph': payload.get('original_graph', {})}]
        if 'source_stage_graph' in payload:
            graphs.append({'key': 'source', 'title': 'Входной граф стадии 3 (до ручной правки)', 'graph': payload['source_stage_graph']})
    else:
        return []
    return [{'key': g['key'], 'title': g['title'], 'nodes': g['graph'].get('nodes', []),
             'edges': g['graph'].get('edges', [])} for g in graphs]
