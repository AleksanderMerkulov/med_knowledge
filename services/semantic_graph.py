"""Schema-derived, claim-scoped semantic projection. No inference of efficacy.
The original star graph remains an auditable representation of all attributes.
"""
from collections import defaultdict
from .knowledge import digest, knowledge_of, norm

ENTITY_FIELDS = ('method','diagnosis','patient_group','goal','conditions','contraindications')
RELATIONS = {'diagnosis':'clinical_context','patient_group':'population_context',
             'goal':'stated_goal','conditions':'application_context',
             'contraindications':'stated_contraindication'}
SUPPORTED = ('SUPPORTED_BY_MODEL','EXPERT_CONFIRMED')


def semantic_graph(cards, groups=None, conflicts=None, operations=None):
    nodes, edges = {}, {}
    def node(nid, kind, label, claim_id, **extra):
        n=nodes.setdefault(nid, {'id':nid,'type':kind,'label':label,'claim_ids':[],**extra})
        if claim_id not in n['claim_ids']: n['claim_ids'].append(claim_id)
        return nid
    def edge(a,b,kind,cid,**context):
        eid='sem_edge_'+digest([a,b,kind,cid]); edges[eid]={'id':eid,'source':a,'target':b,'type':kind,'claim_ids':[cid],**context}
    valid={c['id']:c for c in cards if c.get('review_status') in SUPPORTED}
    for cid,c in valid.items():
        k=knowledge_of(c) or {}
        ctx={'statement_type':c['statement_type'],'review_status':c['review_status'], 'chunk_id':c.get('chunk_id'),
             'qualifiers':{f:k[f] for f in ('recommendation_type','conditions','contraindications','timing','dosage','patient_group','method_type','therapy_line','atc_code','kr_section') if f in k},
             'source_matches':c.get('source_matches',[])}
        node(cid,'knowledge_item',c['statement'],cid,knowledge=k,**ctx)
        if k.get('knowledge_type'):
            # Clinical relationships are explicit, scoped to a verified claim, never inferred across claims.
            ctx.update(typed=True,knowledge_type=k['knowledge_type'],details=k['details'],normalized_quantities=c.get('normalized_quantities',[]),qualifiers={**ctx['qualifiers'],'statement':c['statement']})
            typ=node('kind_'+digest(k['knowledge_type']),'knowledge_type',k['knowledge_type'],cid)
            edge(cid,typ,'has_type',cid,**ctx)
            for f in c.get('fragments',[]):
                source=node('source_'+digest([cid,f['page'],f['quote']]),'source_fragment',f"Стр. {f['page']} · {f['role']}",cid,quote=f['quote'],page=f['page'])
                edge(cid,source,'supported_by',cid,**ctx)
            for r in k.get('relations',[]):
                endpoints=[]
                for ent in (r['subject'],r['object']):
                    n=node('entity_'+digest([ent['type'],norm(ent['label'])]),ent['type'],ent['label'],cid)
                    endpoints.append(n)
                    edge(cid,n,'mentions',cid,**ctx)
                relctx={**ctx,'relation_qualifiers':r.get('qualifiers',[])}
                # Include qualifiers in identity to preserve multiple conditional links.
                eid='relation_'+digest([cid,*endpoints,r])
                edges[eid]={'id':eid,'source':endpoints[0],'target':endpoints[1],'type':r['predicate'],'claim_ids':[cid],**relctx}
        entities=defaultdict(list)
        for f in ENTITY_FIELDS:
            vals=k.get(f)
            if not isinstance(vals,list): vals=[vals]
            for v in vals:
                if not isinstance(v,str) or not v.strip(): continue
                # Exact normalized spelling only; no synonym/case folding or dosage pooling.
                nid=node('entity_'+digest([f,norm(v)]),f,v,cid)
                if nid not in entities[f]: entities[f].append(nid)
                edge(cid,nid,f,cid,**ctx)
        # These edges describe co-roles explicitly present in ONE assertion. They do not assert causality.
        for m in ([] if k.get('knowledge_type') else entities['method']):
            for f,rel in RELATIONS.items():
                for e in entities[f]: edge(m,e,rel,cid,**ctx)
    # Grouping/conflicts are explicit review overlays, never hidden merges of claims.
    for group in groups or []:
        ids=[i for i in group.get('claim_ids',[]) if i in valid]
        if len(ids)<2: continue
        gid='sem_group_'+digest(sorted(ids))
        for cid in ids:
            node(gid,'duplicate_group','Группа эквивалентных тезисов',cid)
            edge(gid,cid,'group_member',cid)
    for conflict in conflicts or []:
        if conflict.get('status') not in ('POSSIBLE','CONFIRMED'): continue
        ids=[i for i in conflict.get('claim_ids',[]) if i in valid]
        if len(ids)<2: continue
        gid='sem_conflict_'+digest(sorted(ids))
        for cid in ids:
            node(gid,'conflict','Возможное противоречие' if conflict['status']=='POSSIBLE' else 'Подтверждённое противоречие',cid,reason=conflict.get('reason',''))
            edge(gid,cid,'conflict_member',cid)
    for op in operations or []:
        if op.get('type')!='entity_synonym' or op.get('status') not in ('APPLIED','REVIEW_REQUIRED'):continue
        a,b=op['left']['id'],op['right']['id']
        if a not in nodes or b not in nodes:continue
        eid='synonym_'+digest([a,b])
        edges[eid]=dict(id=eid,source=a,target=b,type='synonym',claim_ids=op['claim_ids'],status=op['status'],reason=op['reason'])
    return {'nodes':list(nodes.values()),'edges':list(edges.values()),'model':'claim_scoped_semantic_v2'}


def semantic_views(payload, stage):
    cards=payload.get('cards',[])
    def view(key,title,g): return {'key':key,'title':title,**g}
    if stage==3:
        by_chunk=defaultdict(list)
        for c in cards: by_chunk[c.get('chunk_id')].append(c)
        return [view('document','Семантический граф документа',semantic_graph(cards))]+[
            view('local:'+str(g['chunk_id']),'Чанк: '+str(g['chunk_id']),semantic_graph(by_chunk[g['chunk_id']])) for g in payload.get('local_graphs',[])]
    if stage==4:
        return [view('normalized','Нормализованный семантический граф',semantic_graph(cards,payload.get('groups'),payload.get('conflicts'),payload.get('operations'))),
                view('original','Семантический граф без объединений',semantic_graph(cards))]
    return []


def attach_semantic(payload,stage):
    if stage in (3,4):
        payload['semantic_graphs']=semantic_views(payload,stage)
    return payload
