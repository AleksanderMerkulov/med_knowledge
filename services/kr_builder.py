"""Stage 5: grounded, section-scoped draft. No database or provider dependency.
LLM performs routing, synthesis and source review. No clinical approval implied.
"""
import copy, json
from pathlib import Path
from collections import defaultdict, deque
from .knowledge import digest, norm, canonical, knowledge_of, FIELDS
from .kr_grading import methodology_context, validate_design, apply_preliminary_grade
from .semantic_graph import SUPPORTED
from jsonschema import Draft202012Validator

ROOT=Path(__file__).resolve().parents[1]
SECTIONS={
 'abbreviations':'Список сокращений','terms':'Термины и определения',
 '1':'Краткая информация по заболеванию или состоянию (группе заболеваний или состояний)',
 '1.1':'Определение заболевания или состояния (группы заболеваний или состояний)',
 '1.2':'Этиология и патогенез заболевания или состояния (группы заболеваний или состояний)',
 '1.3':'Эпидемиология заболевания или состояния (группы заболеваний или состояний)',
 '1.4':'Особенности кодирования заболевания или состояния (группы заболеваний или состояний) по Международной статистической классификации болезней и проблем, связанных со здоровьем',
 '1.5':'Классификация заболевания или состояния (группы заболеваний или состояний)',
 '1.6':'Клиническая картина заболевания или состояния (группы заболеваний или состояний)',
 '2':'Диагностика заболевания или состояния (группы заболеваний или состояний), медицинские показания и противопоказания к применению методов диагностики',
 '2.1':'Жалобы и анамнез','2.2':'Физикальное обследование','2.3':'Лабораторные диагностические исследования','2.4':'Инструментальные диагностические исследования','2.5':'Иные диагностические исследования',
 '3':'Лечение, включая медикаментозную и немедикаментозную терапию, диетотерапию, обезболивание, медицинские показания и противопоказания к применению методов лечения',
 '3.1':'Консервативное лечение','3.2':'Хирургическое лечение','3.3':'Иное лечение',
 '4':'Медицинская реабилитация и санаторно-курортное лечение, медицинские показания и противопоказания к применению методов медицинской реабилитации, в том числе основанных на использовании природных лечебных факторов',
 '5':'Профилактика и диспансерное наблюдение, медицинские показания и противопоказания к применению методов профилактики',
 '6':'Организация оказания медицинской помощи','7':'Дополнительная информация (в том числе факторы, влияющие на исход заболевания или состояния)',
 'quality':'Критерии оценки качества медицинской помощи','literature':'Список литературы',
 'A1':'Приложение А1. Состав рабочей группы по разработке и пересмотру клинических рекомендаций',
 'A2':'Приложение А2. Методология разработки клинических рекомендаций','A3':'Приложение А3. Справочные материалы, включая соответствие показаний к применению и противопоказаний, способов применения и доз лекарственных препаратов инструкции по применению лекарственного препарата',
 'B':'Приложение Б. Алгоритмы действий врача','V':'Приложение В. Информация для пациента','G':'Приложения Г1–ГN. Шкалы оценки, вопросники и другие оценочные инструменты состояния пациента, приведенные в клинических рекомендациях'}
LEGACY_ROUTABLE=tuple(k for k in SECTIONS if k not in ('1','quality','literature','A1','A2','A3','B','V','G'))
ROUTABLE=tuple(k for k in SECTIONS if k not in ('1','literature'))
RECOMMENDATION_SECTIONS=set(('2','2.1','2.2','2.3','2.4','2.5','3','3.1','3.2','3.3','4','5'))


def prompt(name): return (ROOT/'prompts'/f'kr_{name}.txt').read_text(encoding='utf-8')


def source_units(inputs):
    """Immutable input versions and metadata are supplied by the runner. IDs are namespaced by result."""
    units=[]; documents=[]; omitted=[]; prior_conflicts=[]; prior_groups=[]
    for item in inputs:
        rid=item['result_id']; doc=item['document']; cards=item['payload'].get('cards',[]); ids={}
        doc=copy.deepcopy(doc)
        for c in cards:
            k=knowledge_of(c) or {}
            if c.get('review_status') in SUPPORTED and k.get('knowledge_type')=='document_metadata':
                doc.setdefault('metadata',{}).update({key:value for key,value in k['details'].items() if value and (not doc.get('metadata',{}).get(key) or (key=='title' and str(doc.get('metadata',{}).get(key)).lower() in ('untitled','unknown')))})
        documents.append({**doc,'result_id':rid,'stage_version':item['version'],'status':item['status']})
        for c in cards:
            if c.get('review_status') not in SUPPORTED or not c.get('source_matches') or not c.get('quote','').strip():
                omitted.append({'result_id':rid,'claim_id':c.get('id'),'reason':'Неподтверждённое утверждение или нет подтверждённой цитаты.'});continue
            k=knowledge_of(c) or {}; eid='ev_'+digest([rid,c['id']]);ids[c['id']]=eid
            # Reified assertion: a conservative projection, not an inferred clinical relation.
            subj=k.get('method') or k.get('diagnosis') or 'Утверждение источника'
            meta=doc.get('metadata') or {}; title=meta.get('title'); authors=meta.get('authors')
            if not isinstance(authors,list) or any(not isinstance(a,str) for a in authors): authors=[]
            source={'title':title if isinstance(title,str) and title.strip() else None,'study_design':None,'authors':authors}
            for f in ('doi','pmid','journal'):
                if isinstance(meta.get(f),str) and meta[f].strip() and (f!='pmid' or meta[f].isdigit()):source[f]=meta[f]
            if type(meta.get('year')) is int and 1900<=meta['year']<=2100:source['year']=meta['year']
            units.append({'id':eid,'subject':subj,'predicate':'source_statement','object':c['statement'],'statement_type':c['statement_type'],'knowledge':k,'source':source,'udd_source':None,'verification_status':'verified','review_status':c['review_status'],'source_quote':c['quote'],'provenance':{'document_id':doc['id'],'filename':doc['filename'],'result_id':rid,'claim_id':c['id'],'chunk_id':c.get('chunk_id'),'pages':c['source_matches']}})
            if c.get('fragments'):
                units[-1]['fragments']=c['fragments']
                units[-1]['normalized_quantities']=c.get('normalized_quantities',[])
                units[-1]['predicate']=k.get('knowledge_type','source_statement')
        for conflict in item['payload'].get('conflicts',[]):
            refs=[ids[i] for i in conflict.get('claim_ids',[]) if i in ids]
            if len(refs)>1 and conflict.get('status') in ('POSSIBLE','CONFIRMED','REVIEW_REQUIRED'):
                prior_conflicts.append({'evidence_refs':refs,'reason':conflict.get('reason',''),'status':conflict['status'],'origin':'stage4'})
        for group in item['payload'].get('groups',[]):
            refs=[ids[i] for i in group.get('claim_ids',[]) if i in ids]
            if len(refs)>1: prior_groups.append({'evidence_refs':refs,'origin':'stage4'})
    return units,documents,omitted,prior_conflicts,prior_groups


def batches(items, budget, max_items=30):
    """Byte budget conservative. Oversized singleton is sent to ask for explicit error reporting."""
    batch=[]; size=0
    for row in items:
        n=len(canonical(row).encode())
        if batch and (size+n>budget or len(batch)>=max_items): yield batch; batch=[];size=0
        batch.append(row);size+=n
    if batch: yield batch



def cross_document_order(items):
    groups=defaultdict(lambda:defaultdict(deque))
    for e in items:
        k=e['knowledge']; method=norm(k.get('method') or '').casefold(); diagnosis=norm(k.get('diagnosis') or '').casefold()
        groups[(method,diagnosis)][e['provenance']['document_id']].append(e)
    ordered=[]
    for doc_groups in groups.values():
        while any(doc_groups.values()):
            for queue in doc_groups.values():
                if queue:ordered.append(queue.popleft())
    return ordered

def draft_schema(version='0.5'): return json.loads((ROOT/'schemas'/('kr_document_v09.schema.json' if version=='0.9' else 'kr_document.schema.json')).read_text(encoding='utf-8'))


def validate_draft(payload):
    Draft202012Validator(draft_schema(payload.get('schema_version','0.5'))).validate(payload)
    ev=[e['id'] for e in payload['evidence_units']]; ids=set(ev)
    if len(ids)!=len(ev):raise ValueError('Неуникальные evidence ID.')
    entries=payload['recommendation_theses']+payload['section_items']; ei=[e['id'] for e in entries]
    if len(set(ei))!=len(ei):raise ValueError('Неуникальные идентификаторы тезисов.')
    if [s['id'] for s in payload['sections']]!=list(SECTIONS):raise ValueError('Нарушена структура КР.')
    for entry in entries+payload['conflicts']+payload['evidence_groups']:
        refs=entry['evidence_refs']
        if (not refs and not (payload.get('schema_version')=='0.9' and entry.get('kind')=='information' and entry.get('provenance')=='manual')) or not set(refs)<=ids:raise ValueError('Некорректные ссылки на доказательства.')
    if any(not set(s['item_ids'])<=set(ei) for s in payload['sections']):raise ValueError('Некорректная ссылка раздела.')
    membership=[i for s in payload['sections'] for i in s['item_ids']]
    if sorted(membership)!=sorted(ei):raise ValueError('Тезис должен входить ровно в один раздел.')
    section_by_id={s['id']:s for s in payload['sections']}
    for entry in entries:
        if entry['id'] not in section_by_id[entry['kr_section']]['item_ids']:raise ValueError('Несогласованный раздел тезиса.')
        if not set(entry.get('grade_evidence_refs',[]))<=set(entry['evidence_refs']):raise ValueError('Некорректные ссылки оценки УДД.')
    if payload.get('schema_version')=='0.9':
        bib=payload.get('bibliography_entries',[]);bids=[b['id'] for b in bib]
        if len(set(bids))!=len(bids) or any(not set(b['evidence_refs'])<=ids for b in bib):raise ValueError('Некорректные ссылки библиографии.')
        for a in payload.get('citation_audit',[]):
            if a['evidence_ref'] not in ids or not set(a['bibliography_refs'])<=set(bids):raise ValueError('Некорректный аудит библиографии.')
        for a in payload.get('entity_aliases',[]):
            if not set(a['evidence_refs'])<=ids:raise ValueError('Некорректные ссылки синонимов.')
    return payload


def build_draft(inputs, config, ask, checkpoint=lambda *_:None, budget=45000):
    ev,docs,omitted,prior_conflicts,prior_groups=source_units(inputs); by_id={e['id']:e for e in ev}; chosen=set(config['sections'])
    typed=any(e['knowledge'].get('knowledge_type') for e in ev) or any(x['payload'].get('knowledge_version')=='0.9' for x in inputs)
    from .kr_v09 import eligible,copy_structured,SPECIAL,bibliography_data,citation_review,refresh_quality,DERIVED,derive_special
    from .typed_knowledge import signature
    # Explicit, deterministic grouping of identical extracted statements + qualifiers across documents.
    exact=defaultdict(list)
    for e in ev: exact[canonical([e['statement_type'],norm(e['object']),(signature(e['knowledge']) if e['knowledge'].get('knowledge_type') else {f:e['knowledge'].get(f) for f in FIELDS})])].append(e['id'])
    groups=prior_groups+[{'evidence_refs':v,'origin':'exact_across_selected_corpus'} for v in exact.values() if len(v)>1]
    meta=copy.deepcopy(config['kr_meta']); meta['schema_version']='draft-0.5'
    out={'schema_version':'0.5','kr_meta':meta,'documents':docs,'evidence_units':ev,'recommendation_theses':[], 'section_items':[], 'sections':[{'id':k,'title':v,'status':'PENDING' if k in chosen else 'NOT_SELECTED','item_ids':[]} for k,v in SECTIONS.items()], 'conflicts':prior_conflicts,'evidence_groups':groups,'quality_criteria':[], 'routing':{},'excluded_evidence':omitted,'issues':[],'limitations':['Черновик, не предназначен для лечения пациентов. Проверка LLM не является медицинской экспертизой.','Сопоставление между разными пакетами синтеза не выполняется автоматически; возможны невыявленные повторы и противоречия.','УДД/УУР предварительные; отсутствие подтверждённого дизайна и применимости означает null. УУР A/B не назначается без полноценной оценки качества.','Разделы приложений и критерии качества не заполняются вымышленными сведениями.']}
    section_map={s['id']:s for s in out['sections']}; selected=[s for s in (ROUTABLE if typed else LEGACY_ROUTABLE) if s in chosen]
    if typed:
        out['schema_version']='0.9';meta['schema_version']='draft-0.9'
        out['bibliography_entries'],out['citation_audit']=bibliography_data(ev,docs)
        out['entity_aliases']=[]
        ids_by_result={(e['provenance']['result_id'],e['provenance']['claim_id']):e['id'] for e in ev}
        for item in inputs:
            for op in item['payload'].get('operations',[]):
                if op.get('type')!='entity_synonym' or op.get('status') not in ('APPLIED','REVIEW_REQUIRED'):continue
                refs=[ids_by_result[(item['result_id'],i)] for i in op['claim_ids'] if (item['result_id'],i) in ids_by_result]
                if len(refs)>1:out['entity_aliases'].append(dict(left=op['left'],right=op['right'],evidence_refs=refs,status=op['status'],reason=op['reason']))
        out['limitations'].append('Библиографические записи исходных документов не означают, что первичная публикация проверена.')
        citation_review(out,ask,budget)
    checkpoint(out,'Подготовлены доказательства')
    # Retrieve explicit methodology from the original extraction version, not LLM memory.
    for item in inputs:
        if typed and (any(d['result_id']==item['result_id'] and d.get('metadata',{}).get('document_type')=='guideline' for d in docs) or any(e['provenance']['result_id']==item['result_id'] and e['knowledge'].get('knowledge_type') in ('working_group','methodology','quality_criterion') for e in ev)):
            continue
        source_payload=item.get('source_payload') or {}; ctx=methodology_context(source_payload,min(15000,budget//2))
        relevant=[e for e in ev if e['provenance']['result_id']==item['result_id']]
        if not ctx or not relevant:continue
        try:
            proposed=ask('design',prompt('design'),{'document':item['document'],'methodology':ctx})
            design=validate_design(proposed,ctx,source_payload)
            if design:
                for e in relevant:
                    e['source']['study_design']=design['study_design'];e['design_evidence']=design
        except Exception as exc:
            if getattr(exc,'cancelled',False):raise
            out['issues'].append({'phase':'design','result_id':item['result_id'],'error':str(exc)})
        checkpoint(out,'Определение дизайнов исследований')
    # Only route to fixed section IDs; every unit has an explicit routing status.
    route_ev=[e for e in ev if not typed or e['knowledge'].get('knowledge_type') not in ('document_metadata','bibliography_entry')]
    if typed:
        for e in ev:
            if e not in route_ev:out['routing'][e['id']]={'sections':[],'status':'METADATA','reason':'Метаданные или библиография'}
    for batch in batches(route_ev if selected else [],budget,max_items=35):
        batch_ids={e['id'] for e in batch}
        try:
            res=ask('route',prompt('route'),{'project':meta,'sections':{s:SECTIONS[s] for s in selected},'evidence_units':batch})
            rows=res['routing']; seen=set()
            if not isinstance(rows,list):raise ValueError('routing must be array')
            for row in rows:
                eid=row['evidence_id']; sections=row['sections']
                if eid not in batch_ids or eid in seen or not isinstance(sections,list) or len(sections)!=len(set(sections)) or not set(sections)<=set(selected):raise ValueError('Невалидная маршрутизация.')
                if typed:
                    sections=[sid for sid in sections if eligible(by_id[eid],sid)]
                seen.add(eid);out['routing'][eid]={'sections':sections,'status':'ROUTED' if sections else 'NOT_RELEVANT','reason':str(row.get('reason',''))}
            for eid in batch_ids-seen:out['routing'][eid]={'sections':[],'status':'FAILED','reason':'Модель пропустила доказательство.'};out['issues'].append({'phase':'route','evidence_id':eid,'error':'Пропуск в ответе.'})
        except Exception as exc:
            if getattr(exc,'cancelled',False):raise
            out['issues'].append({'phase':'route','error':str(exc),'evidence_refs':sorted(batch_ids)})
            for eid in batch_ids:out['routing'][eid]={'sections':[],'status':'FAILED','reason':str(exc)}
        checkpoint(out,'Распределение доказательств')
    for sid in selected:
        section=section_map[sid]; routed=cross_document_order([by_id[eid] for eid,row in out['routing'].items() if sid in row['sections']]);failed=False; any_review=False
        if typed:
            fixed=[e for e in routed if e['knowledge'].get('knowledge_type') in SPECIAL.get(sid,set()) or e['knowledge'].get('knowledge_type')=='not_applicable']
            for e in fixed:
                row=copy_structured(e,sid)
                out['section_items'].append(row);section['item_ids'].append(row['id'])
            routed=[e for e in routed if e not in fixed]
        if typed and sid in SPECIAL:
            if sid in DERIVED and not fixed:
                for batch in batches(routed,budget,max_items=12):
                    try:
                        rows=derive_special(sid,batch,ask,meta)
                        for row in rows:
                            if row['id'] not in section['item_ids']:
                                out['section_items'].append(row);section['item_ids'].append(row['id'])
                                if row['review_status']=='UNVERIFIED':failed=True
                    except Exception as exc:
                        if getattr(exc,'cancelled',False):raise
                        failed=True;out['issues'].append({'phase':'special','section':sid,'error':str(exc)})
                    checkpoint(out,f'Сборка специального раздела {sid}')
            routed=[]
        for batch in batches(routed,budget,max_items=22):
            allowed={e['id'] for e in batch}; related=[c for c in out['conflicts'] if set(c['evidence_refs']) & allowed]
            try:
                raw=ask('synthesize',prompt('synthesize'),{'project':meta,'section':{'id':sid,'title':SECTIONS[sid]},'allow_recommendation':sid in RECOMMENDATION_SECTIONS,'evidence_units':batch,'known_conflicts':related,'known_duplicate_groups':[g for g in groups if len(set(g['evidence_refs']) & allowed)>1], 'known_aliases':[g for g in out.get('entity_aliases',[]) if g['status']=='APPLIED' and set(g['evidence_refs']) & allowed]})
                proposals=raw['items']; conflicts=raw.get('conflicts',[])
                if not isinstance(proposals,list) or not isinstance(conflicts,list):raise ValueError('items/conflicts must be arrays')
                for c in conflicts:
                    refs=c['evidence_refs']
                    if not isinstance(refs,list) or len(set(refs))<2 or not set(refs)<=allowed:raise ValueError('Невалидные ссылки на конфликт.')
                    out['conflicts'].append({'evidence_refs':refs,'reason':str(c.get('reason','')),'status':'POSSIBLE','origin':'stage5'})
                candidates=[]
                for p in proposals:
                    refs=p['evidence_refs'];statement=p['statement'];kind=p['kind']
                    if not isinstance(refs,list) or not refs or len(refs)!=len(set(refs)) or not set(refs)<=allowed or not isinstance(statement,str) or len(statement.strip())<10 or kind not in ('information','recommendation'):raise ValueError('Невалидный тезис или ссылка.')
                    if kind=='recommendation' and sid not in RECOMMENDATION_SECTIONS:raise ValueError('Тезис-рекомендация вне допустимого раздела.')
                    # No generated expert consensus, invented grades or arbitrary new references.
                    c={'id':('rec_' if kind=='recommendation' else 'info_')+digest([sid,statement,sorted(refs)]),'kind':kind,'kr_section':sid,'statement':statement,'evidence_refs':refs,'comment':str(p.get('comment','')),'review_status':'UNVERIFIED','provenance':'auto'}
                    if kind=='recommendation':
                        direction=p.get('direction'); intervention=p.get('intervention')
                        if direction not in ('positive','negative') or not isinstance(intervention,dict):raise ValueError('Некорректное направление/вмешательство.')
                        action=intervention.get('action'); population=intervention.get('target_population');goal=intervention.get('outcome')
                        if not all(x is None or isinstance(x,str) for x in (action,population,goal)):raise ValueError('Некорректные медицинские поля.')
                        itype='diagnostic' if sid.startswith('2') else 'therapeutic' if sid.startswith('3') else 'rehab' if sid=='4' else 'preventive'
                        c.update(direction=direction,intervention={'type':itype,'scale_ref':'udd_diagnostic' if itype=='diagnostic' else 'udd_treatment','action':action,'target_population':population,'outcome':goal},udd=None,uur=None,grade_rationale='Дизайн и методологическое качество не подтверждены; требуется оценка эксперта.',review_flags=['EXPERT_REVIEW_REQUIRED'])
                        if any(by_id[i]['statement_type']!='source_recommendation' for i in refs):c['review_flags'].append('PROPOSED_FROM_STUDY_RESULT')
                        if not all(isinstance(x,str) and x.strip() for x in (action,population,goal)):c['review_flags'].append('INCOMPLETE_PICO')
                    candidates.append(c)
                if candidates:
                    lookup={}
                    try:
                        verdicts=ask('verify',prompt('verify'),{'section':sid,'items':candidates,'evidence_units':batch})['verdicts']
                        if not isinstance(verdicts,list):raise ValueError('verdicts must be array')
                        for v in verdicts:
                            if v['id'] not in {c['id'] for c in candidates} or v['id'] in lookup:raise ValueError('Некорректные ID проверок.')
                            lookup[v['id']]=v
                    except Exception as exc:
                        if getattr(exc,'cancelled',False):raise
                        lookup={};failed=True;out['issues'].append({'phase':'verify','section':sid,'error':str(exc),'evidence_refs':sorted(allowed)})
                    for c in candidates:
                        v=lookup.get(c['id'],{}); c['review_status']='SUPPORTED_BY_MODEL' if v.get('supported') is True else 'UNVERIFIED';c['verification_reason']=str(v.get('reason','Проверка отсутствует.'))
                        if c['review_status']=='UNVERIFIED': any_review=True
                        if c['id'] not in lookup:
                            failed=True;out['issues'].append({'phase':'verify','section':sid,'item_id':c['id'],'error':'Пропуск результата проверки.'})
                        if c['kind']=='recommendation':
                            # Explicit grades in the underlying source are stored as source grades, never copied as a new guideline grade.
                            c['source_reported_grades']=[{'evidence_ref':eid,'udd':by_id[eid]['knowledge'].get('evidence_grade'),'uur':by_id[eid]['knowledge'].get('evidence_level')} for eid in c['evidence_refs'] if by_id[eid]['knowledge'].get('evidence_grade') is not None or by_id[eid]['knowledge'].get('evidence_level') is not None]
                            if v.get('grade_assessment') and isinstance(v['grade_assessment'],str):c['grade_rationale']+=' '+v['grade_assessment']
                            apply_preliminary_grade(c,v,by_id,{i for x in out['conflicts'] for i in x['evidence_refs']})
                        target=out['recommendation_theses'] if c['kind']=='recommendation' else out['section_items']
                        if not any(x['id']==c['id'] for x in target):target.append(c);section['item_ids'].append(c['id'])
                used={i for c in candidates for i in c['evidence_refs']};
                if allowed-used:out.setdefault('unused_evidence',[]).append({'section':sid,'evidence_refs':sorted(allowed-used)})
            except Exception as exc:
                if getattr(exc,'cancelled',False):raise
                failed=True;out['issues'].append({'phase':'synthesize_or_verify','section':sid,'error':str(exc),'evidence_refs':sorted(allowed)})
            checkpoint(out,f'Сборка раздела {sid}')
        section['status']='PARTIAL' if failed else 'REVIEW_REQUIRED' if section['item_ids'] else 'INSUFFICIENT_MATERIALS'
        if any_review:section['status']='REVIEW_REQUIRED' if not failed else 'PARTIAL'
        if typed and not failed and section['item_ids']:
            own=[t for t in out['section_items'] if t['id'] in section['item_ids']]
            if len(own)==len(section['item_ids']) and all(t.get('knowledge_type')=='not_applicable' for t in own):
                section['status']='NOT_APPLICABLE'
    for sid in chosen-set(selected):
        section_map[sid]['status']='AVAILABLE' if (sid=='literature' and docs) or sid=='1' else 'INSUFFICIENT_MATERIALS'
    # Conflicting references remain visible, never silently resolve.
    conflicted={i for c in out['conflicts'] for i in c['evidence_refs']}
    for c in out['recommendation_theses']:
        if set(c['evidence_refs']) & conflicted:
            c['review_flags'].append('POSSIBLE_CONFLICT')
            c['udd']=None;c['uur']=None;c.pop('grade_evidence_refs',None)
            c['review_flags']=[f for f in c['review_flags'] if not f.startswith('PROVISIONAL_')]
            c['grade_rationale']='Обнаружены возможные противоречия; требуется отдельная экспертная оценка.'
    if typed:refresh_quality(out)
    validate_draft(out);checkpoint(out,'Черновик сформирован')
    return out, 'PARTIAL' if out['issues'] or any(d['status']=='PARTIAL' for d in docs) else 'COMPLETED' if any(s['item_ids'] for s in out['sections']) else 'EMPTY'
