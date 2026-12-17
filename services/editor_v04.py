"""Non-destructive editors for chunks, schema fields, and normalization decisions."""
import copy, json
from .knowledge import digest, canonical, knowledge_of, FIELDS, norm, clinical_signature
from .semantic_graph import attach_semantic, SUPPORTED


def chunk_transform(payload, operation, ids, split_at=None, edited_text=None):
    out=copy.deepcopy(payload); chunks=out['chunks']
    if not ids or len(ids)!=len(set(ids)): raise ValueError('Укажите уникальные чанки.')
    positions=[i for i,c in enumerate(chunks) if c['chunk_id'] in ids]
    if len(positions)!=len(ids): raise ValueError('Чанк не найден.')
    selected=[chunks[i] for i in positions]
    if any(c.get('metadata',{}).get('excluded') or c.get('chunk_type')!='text' for c in selected):
        raise ValueError('Разделять и объединять можно только включённые текстовые чанки.')
    def build(base,text,parents,**extra):
        c=copy.deepcopy(base); c.update(chunk=text,char_count=len(text),token_count_estimate=max(1,(len(text.encode('utf8'))+3)//4),**extra)
        c['chunk_id']='manual_'+digest([parents,text,extra]); c.setdefault('metadata',{}).update(manual_edit=True,parent_chunk_ids=parents,source_span_precision='chunk_level')
        return c
    if operation=='split':
        if len(selected)!=1: raise ValueError('Выберите один чанк.')
        c=selected[0]; text=c['chunk'] if edited_text is None else edited_text
        if not isinstance(split_at,int) or not 0<split_at<len(text): raise ValueError('Некорректная позиция разделения.')
        a,b=text[:split_at],text[split_at:]
        if not a.strip() or not b.strip(): raise ValueError('Обе части должны содержать текст.')
        new=[build(c,a,ids,context_after=b[:1000]),build(c,b,ids,context_before=a[-1000:])]
    elif operation=='merge':
        if len(selected)<2 or positions!=list(range(positions[0],positions[-1]+1)): raise ValueError('Выберите соседние чанки.')
        if any(c.get('section_path')!=selected[0].get('section_path') for c in selected): raise ValueError('Объединяйте чанки одного раздела.')
        text='\n\n'.join(c['chunk'] for c in selected)
        fields={f:list(dict.fromkeys(x for c in selected for x in c.get(f,[]))) for f in ('pages','source_block_ids','source_sentence_ids')}
        new=[build(selected[0],text,[c['chunk_id'] for c in selected],context_after=selected[-1].get('context_after',''),**fields)]
    else: raise ValueError('Неизвестная операция.')
    chunks[positions[0]:positions[-1]+1]=new
    out.setdefault('manual_notes',[]).append({'operation':operation,'parents':ids,'new':[c['chunk_id'] for c in new],'note':'Страницы и исходные блоки сохранены; для частей точность привязки ограничена исходным чанком.'})
    return out


def field_specs(card,schema):
    props=schema['$defs']['knowledge_item']['properties']; required=set(schema['$defs']['knowledge_item'].get('required',[]))
    mode='full' if card.get('knowledge') is not None else 'partial'; obj=knowledge_of(card) or {}
    rows=[]
    for name,p in props.items():
        if mode=='partial' and (name not in FIELDS or name=='recommendation_type'): continue
        # expert_additions remains outside LLM/extraction edits; legacy value is preserved.
        if name=='expert_additions': continue
        typ=p.get('type'); typ=next((x for x in typ if x!='null'),None) if isinstance(typ,list) else typ
        val=obj.get(name); enum=[x for x in p.get('enum',[]) if x is not None]
        if typ=='array' and p.get('items',{}).get('type')!='string': continue
        if typ not in ('array','integer','string','boolean'): continue
        text='\n'.join(val) if typ=='array' and isinstance(val,list) else '' if val is None else str(val).lower() if typ=='boolean' else str(val)
        rows.append({'name':name,'description':p.get('description',''),'type':typ,'value':text,'present':name in obj,'is_null':name in obj and val is None,'enum':enum,'required':mode=='full' and name in required,'nullable':isinstance(p.get('type'),list) and 'null' in p['type']})
    return mode,rows


def parse_fields(card,schema,post):
    mode,rows=field_specs(card,schema); original=copy.deepcopy(knowledge_of(card) or {})
    for f in rows:
        n=f['name']; key='field_'+n
        if key not in post: continue
        state=post.get('state_'+n,'value'); v=post[key]
        if state=='absent': original.pop(n,None); continue
        if state=='null':
            if not f['nullable']: raise ValueError(f'{n}: null недопустим.')
            original[n]=None; continue
        if f['type']=='array': v=v.splitlines() if v else []
        elif f['type']=='integer': v=int(v)
        elif f['type']=='boolean':
            if v not in ('true','false'): raise ValueError(f'{n}: выберите значение.')
            v=v=='true'
        original[n]=v
    return (original,card.get('partial_knowledge',{})) if mode=='full' else (None,original)


def decide_normalization(payload, kind, index, decision, reason):
    out=copy.deepcopy(payload); reason=reason.strip()
    if not reason: raise ValueError('Укажите обоснование решения.')
    if kind not in ('operations','conflicts') or index<0 or index>=len(out.get(kind,[])): raise ValueError('Запись не найдена.')
    entry=out[kind][index]; ids=entry.get('claim_ids',[])
    valid={c['id']:c for c in out['cards'] if c.get('review_status') in SUPPORTED}
    if len(set(ids))<2 or not set(ids)<=set(valid): raise ValueError('Участники больше не подтверждены.')
    if kind=='operations' and entry.get('type')=='entity_synonym':
        if decision not in ('accept','reject','reset'):raise ValueError('Неизвестное решение.')
        from .semantic_graph import semantic_graph
        nodes={n['id']:n for n in semantic_graph(list(valid.values()))['nodes']}
        if any(x['id'] not in nodes for x in (entry['left'],entry['right'])):raise ValueError('Сущности изменились. Пересчитайте нормализацию.')
        status={'accept':'APPLIED','reject':'REJECTED','reset':'REVIEW_REQUIRED'}[decision]
        entry.setdefault('decision_history',[]).append({'from':entry.get('status'),'to':status,'reason':reason})
        entry['status']=status
        return attach_semantic(out,4)
    if kind=='operations':
        if entry.get('type')!='group_duplicates' or decision not in ('accept','reject','reset'): raise ValueError('Недопустимая операция.')
        if decision=='accept':
            # Keep all clinical qualifiers exactly equal; allow expert-confirmed equivalent wording only.
            signatures={canonical([valid[i]['statement_type'],clinical_signature(valid[i])]) for i in ids}
            if len(signatures)!=1: raise ValueError('Различаются структурированные условия. Сначала уточните карточки; объединение запрещено.')
            if any(set(g['claim_ids']) & set(ids) and set(g['claim_ids'])!=set(ids) and len(g['claim_ids'])>1 for g in out.get('groups',[])): raise ValueError('Утверждения уже входят в другую группу.')
        out['groups']=[g for g in out.get('groups',[]) if not ((decision=='accept' and set(g['claim_ids']) & set(ids)) or set(g['claim_ids'])==set(ids))]
        if decision=='accept': out['groups'].append({'id':'group_'+digest(sorted(ids)),'claim_ids':ids})
        mapped={i for g in out['groups'] for i in g['claim_ids']}
        out['groups'] += [{'id':'group_'+digest([i]),'claim_ids':[i]} for i in sorted(set(valid)-mapped)]
        status={'accept':'APPLIED','reject':'REJECTED','reset':'REVIEW_REQUIRED'}[decision]
    else:
        if decision not in ('accept','reject','reset'): raise ValueError('Недопустимое решение.')
        status={'accept':'CONFIRMED','reject':'REJECTED','reset':'POSSIBLE'}[decision]
    entry.setdefault('decision_history',[]).append({'from':entry.get('status'),'to':status,'reason':reason}); entry['status']=status
    return attach_semantic(out,4)
