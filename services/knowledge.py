"""Stages 2–4: strict flat knowledge, traceable graph, conservative normalization.
No database dependency: `ask(operation, instructions, data)` is injected.
"""
import copy
import hashlib
import json
import re
import unicodedata
from pathlib import Path
from jsonschema import Draft202012Validator

FIELDS = ('method','method_type','diagnosis','patient_group','goal','conditions','contraindications','timing','dosage','recommendation_type','kr_section','therapy_line','atc_code')
QUALIFIERS = tuple(f for f in FIELDS if f != 'method')


def prompt(operation):
    return (Path(__file__).resolve().parents[1]/'prompts'/f'{operation}.txt').read_text(encoding='utf-8')


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def digest(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()[:24]


def norm(value):
    value = unicodedata.normalize('NFKC', value)
    value = re.sub(r'(?<=\w)-\s*\n\s*(?=\w)', '', value)
    return ' '.join(value.split())


def schema_validator(schema):
    Draft202012Validator.check_schema(schema)
    if schema.get('type') != 'array' or not isinstance(schema.get('$defs',{}).get('knowledge_item'),dict):
        raise ValueError('Ожидается kr_flat.schema.json: массив knowledge_item.')
    # References must be local; do not resolve uploaded network schemas.
    def walk(v):
        if isinstance(v,dict):
            for k,x in v.items():
                if k in ('$ref','$dynamicRef') and (not isinstance(x,str) or not x.startswith('#/')):
                    raise ValueError('Разрешены только локальные ссылки JSON Schema.')
                walk(x)
        elif isinstance(v,list):
            for x in v: walk(x)
    walk(schema)
    return Draft202012Validator(schema)


def validate_item(item, schema):
    schema_validator(schema).validate([item])
    if item.get('expert_additions'):
        raise ValueError('Модель не может выдавать собственные дополнения за экспертное мнение.')
    if not item.get('source_quote','').strip():
        raise ValueError('Для извлечённого знания обязательна непустая цитата.')


def validate_partial(item,schema):
    if not isinstance(item,dict): raise ValueError('partial_knowledge must be an object')
    schema_validator(schema)
    props=schema['$defs']['knowledge_item']['properties']
    allowed={f:props[f] for f in FIELDS if f in props and f!='recommendation_type'}
    Draft202012Validator({'type':'object','additionalProperties':False,'properties':allowed,'$defs':schema['$defs']}).validate(item)


def knowledge_of(card):
    return card.get('knowledge') if card.get('knowledge') is not None else card.get('partial_knowledge',{})


def source_match(quote, pages, allowed):
    q = norm(quote)
    if not q: return []
    out = []
    for p in pages:
        if p['page'] not in allowed: continue
        for key in ('native_text','normalized_text'):
            if q in norm(p.get(key,'') or ''):
                out.append({'page':p['page'],'layer':key}); break
    return out


def extract_theses(payload, schema, ask):
    schema_validator(schema)
    cards, issues, coverage = [], [], []
    for chunk in payload.get('chunks',[]):
        cid=chunk['chunk_id']
        if chunk.get('metadata',{}).get('excluded') or chunk.get('chunk_type') in ('references','front_matter','figure'):
            coverage.append({'chunk_id':cid,'status':'SKIPPED','reason':'excluded or unsupported/non-clinical chunk type'}); continue
        try:
            result=ask('extract',prompt("extract"), {'schema':schema,'chunk':chunk})
            items=result['items']
            if not isinstance(items,list): raise ValueError('items must be a list')
            start=len(cards); errors=0
            for i, item in enumerate(items):
                try:
                    if not isinstance(item,dict): raise ValueError('item must be object')
                    st=item['statement']; quote=item['quote']; kind=item['statement_type']; knowledge=item.get('knowledge')
                    if not isinstance(st,str) or not st.strip() or not isinstance(quote,str) or not quote.strip() or kind not in ('source_recommendation','study_result','description'): raise ValueError('invalid statement envelope')
                    if knowledge is not None:
                        if kind!='source_recommendation': raise ValueError('Study result cannot be converted to recommendation at stage 2')
                        validate_item(knowledge,schema)
                        if norm(knowledge['source_quote']) not in norm(quote): raise ValueError('flat source_quote not in full quotation')
                    partial=item.get('partial_knowledge') or {}
                    validate_partial(partial,schema)
                    matches=source_match(quote,payload.get('pages',[]),chunk.get('pages',[]))
                    # No cross-page fuzzy matching: unresolved quotations require manual review.
                    card={'id':'claim_'+digest([cid,i,st,quote]),'chunk_id':cid,'statement_type':kind,'statement':st,'quote':quote,'knowledge':knowledge,'partial_knowledge':partial,'source_matches':matches,'review_status':'UNVERIFIED','reason':item.get('reason','')}
                    if matches and norm(quote) in norm(chunk.get('chunk','')):
                        try:
                            judge=ask('verify',prompt("verify"),{'statement':st,'knowledge':knowledge,'partial_knowledge':partial,'quote':quote,'chunk':chunk})
                            card['review_status']='SUPPORTED_BY_MODEL' if judge.get('supported') is True else 'UNVERIFIED'
                            card['verification_reason']=judge.get('reason','')
                        except Exception as e:
                            card['verification_reason']=str(e); errors+=1
                    else: card['verification_reason']='Exact quotation not located in the main chunk and source page.'
                    cards.append(card)
                except Exception as e:
                    issues.append({'chunk_id':cid,'raw':item,'error':str(e)}); errors+=1
            coverage.append({'chunk_id':cid,'status':'PARTIAL' if errors else 'COMPLETED' if len(cards)>start else 'EMPTY','count':len(cards)-start})
        except Exception as e:
            issues.append({'chunk_id':cid,'error':str(e)}); coverage.append({'chunk_id':cid,'status':'FAILED'})
    partial=any(c['status'] in ('FAILED','PARTIAL') for c in coverage)
    return {'cards':cards,'issues':issues,'coverage':coverage}, 'PARTIAL' if partial else 'COMPLETED' if cards else 'EMPTY'


def graph_for(cards):
    nodes=[]; edges=[]
    for c in cards:
        k=knowledge_of(c)
        if c['review_status'] not in ('SUPPORTED_BY_MODEL','EXPERT_CONFIRMED'): continue
        if k.get('knowledge_type'):
            from .semantic_graph import semantic_graph
            g=semantic_graph([c])
            ids={n['id']:(n['id'] if n['id']==c['id'] else 'node_'+digest([c['id'],n['id']])) for n in g['nodes']}
            nodes.extend({**n,'id':ids[n['id']]} for n in g['nodes'])
            edges.extend({**e,'source':ids[e['source']],'target':ids[e['target']]} for e in g['edges'])
            continue
        cid=c['id']; nodes.append({'id':cid,'type':'knowledge_item','label':c['statement'],'claim_ids':[cid],'knowledge':copy.deepcopy(k)})
        for field in FIELDS:
            value=k.get(field)
            if value is None or value=='' or value==[]: continue
            for i,v in enumerate(value if isinstance(value,list) else [value]):
                nid='node_'+digest([cid,field,i,v]); nodes.append({'id':nid,'type':field,'label':v,'claim_ids':[cid]})
                edges.append({'id':'edge_'+digest([cid,nid,field]),'source':cid,'target':nid,'type':field,'claim_ids':[cid]})
    return {'nodes':nodes,'edges':edges}


def build_graph(payload,schema,ask):
    cards=payload['cards']; groups={}; issues=[]; local=[]
    for c in cards:
        if c.get('knowledge') is not None:
            if c['knowledge'].get('knowledge_type'):
                from .typed_knowledge import validate_card
                validate_card(c['knowledge'],c['statement_type'],schema,c['fragments'])
            else: validate_item(c['knowledge'],schema)
        else: validate_partial(knowledge_of(c),schema)
        groups.setdefault(c['chunk_id'],[]).append(c)
    all_nodes=[]; all_edges=[]
    for cid, group in groups.items():
        g=graph_for(group)
        # LLM analyses semantic structure, but cannot modify source-grounded data or invent graph relations.
        if g['edges']:
            try:
                response=ask('graph',prompt('graph_v09'),{'cards':[{'id':c['id'],'knowledge':knowledge_of(c),'fragments':c.get('fragments',[])} for c in group]}) if payload.get('knowledge_version')=='0.9' else ask('graph',prompt("graph"),{'schema_fields':FIELDS,'graph':g})
                g['model_review']=response
                if response.get('valid') is not True: issues.append({'chunk_id':cid,'error':'Model flagged graph for review'})
            except Exception as e:
                if getattr(e,'cancelled',False):raise
                issues.append({'chunk_id':cid,'error':str(e)})
        local.append({'chunk_id':cid,**g}); all_nodes.extend(g['nodes']); all_edges.extend(g['edges'])
    return {'knowledge_version':payload.get('knowledge_version'),'cards':cards,'local_graphs':local,'graph':{'nodes':all_nodes,'edges':all_edges},'issues':issues},'PARTIAL' if issues else 'COMPLETED' if all_nodes else 'EMPTY'


def normalize_graph(payload,schema,ask):
    # LLM proposes groups within same section, batches of at most 25 claims.
    # Only exact structured qualifiers permit automatic duplicate grouping; all nodes survive.
    cards=[c for c in payload['cards'] if c['review_status'] in ('SUPPORTED_BY_MODEL','EXPERT_CONFIRMED')]
    sections={}; operations=[]; conflicts=[]; issues=[]; used=set()
    for c in cards:
        if c.get('knowledge') is not None:
            if c['knowledge'].get('knowledge_type'):
                from .typed_knowledge import validate_card
                validate_card(c['knowledge'],c['statement_type'],schema,c['fragments'])
            else: validate_item(c['knowledge'],schema)
        else: validate_partial(knowledge_of(c),schema)
        sections.setdefault(knowledge_of(c).get('kr_section','unclassified'),[]).append(c)
    if payload.get('knowledge_version')=='0.9' or any(knowledge_of(c).get('knowledge_type') for c in cards):
        from .normalize_v09 import proposals
        operations,conflicts,issues=proposals(cards,ask)
    else:
        for section, group in sections.items():
            for offset in range(0,len(group),25):
                batch=group[offset:offset+25]; by_id={c['id']:c for c in batch}
                if len(batch)<2: continue
                try:
                    proposal=ask('normalize',prompt("normalize"),{'section':section,'cards':batch})
                    for key in ('duplicates','conflicts'):
                        if not isinstance(proposal.get(key),list): raise ValueError('Invalid normalization proposal')
                        for entry in proposal[key]:
                            ids=entry['claim_ids']
                            if not isinstance(ids,list) or len(set(ids))<2 or len(set(ids))!=len(ids) or not set(ids)<=set(by_id): raise ValueError('Unknown or repeated claim IDs')
                            if key=='conflicts': conflicts.append({'claim_ids':ids,'reason':entry.get('reason',''),'status':'POSSIBLE'}); continue
                            exact=len({canonical([by_id[i]['statement_type'],clinical_signature(by_id[i]),norm(by_id[i]['statement'])]) for i in ids})==1
                            accepted=exact and not set(ids)&used
                            if accepted: used.update(ids)
                            operations.append({'type':'group_duplicates','claim_ids':ids,'reason':entry.get('reason',''),'status':'APPLIED' if accepted else 'REVIEW_REQUIRED'})
                except Exception as e:
                    if getattr(e,'cancelled',False):raise
                    issues.append({'section':section,'offset':offset,'error':str(e)})
    # Grouping is a non-destructive overlay; original graph and claim provenance are unchanged.
    graph=copy.deepcopy(payload['graph']); groups=[]; mapped=set()
    for op in operations:
        if op['status']=='APPLIED' and op['type']=='group_duplicates':
            ids=op['claim_ids']; groups.append({'id':'group_'+digest(sorted(ids)),'claim_ids':ids}); mapped.update(ids)
    for c in cards:
        if c['id'] not in mapped: groups.append({'id':'group_'+digest([c['id']]),'claim_ids':[c['id']]})
    normalized,aliases=canonical_graph(graph)
    normalized_cards=copy.deepcopy(payload['cards'])
    if payload.get('knowledge_version')=='0.9':
        from .typed_knowledge import normalized_quantities
        for c in normalized_cards:
            if knowledge_of(c).get('knowledge_type'):c['normalized_quantities']=normalized_quantities(knowledge_of(c))
    return {'knowledge_version':payload.get('knowledge_version'),'cards':normalized_cards,'graph':normalized,'original_graph':graph,'node_aliases':aliases,'groups':groups,'operations':operations,'conflicts':conflicts,'issues':issues,'limitations':['Original graph is retained. Typed comparisons span section batches and shared methods; other cross-section pairs may be missed. Non-identical qualifiers require manual review.' if payload.get('knowledge_version')=='0.9' else 'Semantic comparisons are limited to batches within the same section.']},'PARTIAL' if issues else 'COMPLETED' if groups else 'EMPTY'


def clinical_signature(card):
    k=knowledge_of(card)
    if k.get('knowledge_type'):
        from .typed_knowledge import signature
        return signature(k)
    return {f:k.get(f) for f in FIELDS}


def canonical_graph(graph):
    """Share exactly equal property values within their type, never merge claim nodes."""
    nodes={}; aliases={}
    for node in graph['nodes']:
        if node['type'] in ('knowledge_item','source_fragment'): nid=node['id']
        else: nid='canonical_'+digest([node['type'],node['label']])
        aliases[node['id']]=nid
        if nid not in nodes: nodes[nid]={**copy.deepcopy(node),'id':nid,'source_node_ids':[]}
        target=nodes[nid]; target['source_node_ids'].append(node['id'])
        target['claim_ids']=sorted(set(target['claim_ids'])|set(node['claim_ids']))
    edges={}
    for edge in graph['edges']:
        source,target=aliases[edge['source']],aliases[edge['target']]
        eid='edge_'+digest([source,target,edge['type'],[edge['claim_ids'],edge.get('relation_qualifiers')] if edge.get('typed') else None])
        if eid not in edges: edges[eid]={**copy.deepcopy(edge),'id':eid,'source':source,'target':target,'source_edge_ids':[]}
        e=edges[eid]; e['source_edge_ids'].append(edge['id']); e['claim_ids']=sorted(set(e['claim_ids'])|set(edge['claim_ids']))
    return {'nodes':list(nodes.values()),'edges':list(edges.values())},aliases
