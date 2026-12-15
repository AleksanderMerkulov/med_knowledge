import json,unittest,copy
from pathlib import Path
from services.semantic_graph import semantic_graph, semantic_views
from services.editor_v04 import chunk_transform, field_specs, parse_fields, decide_normalization
from services.kr_builder import build_draft, draft_schema, SECTIONS, cross_document_order, source_units
from services.kr_grading import methodology_context,validate_design,apply_preliminary_grade
from jsonschema import Draft202012Validator
SCHEMA=json.loads((Path(__file__).resolve().parents[1]/'schemas'/'kr_flat.schema.json').read_text(encoding='utf-8'))
Q='The patients were randomly assigned to the two groups.'

def card(cid='a',chunk='c1',method='Метод X',diagnosis='Состояние Y',**changes):
    c={'id':'claim_'+cid,'chunk_id':chunk,'statement':'В исследовании описан эффект метода.','statement_type':'study_result','quote':Q,'source_matches':[{'page':1,'layer':'native_text'}],'review_status':'SUPPORTED_BY_MODEL','knowledge':None,'partial_knowledge':{'method':method,'diagnosis':diagnosis,'goal':'Клинический исход','patient_group':'Взрослые','kr_section':'3.1','dosage':'10 mg'}}
    c.update(changes);return c

def inputs(cards=None,design=False):
    a={'result_id':1,'version':2,'status':'COMPLETED','document':{'id':1,'filename':'a.pdf','metadata':{'title':'Paper A'}},'payload':{'cards':cards if cards is not None else [card()]}}
    if design:a['source_payload']={'chunks':[{'chunk_id':'c1','chunk_type':'text','section_path':['Methods'],'pages':[1],'chunk':Q}],'pages':[{'page':1,'native_text':Q}]}
    return [a]

def config(sections=None):return {'sections':sections or ['3.1'],'kr_meta':{'title':'Тестовая тема','year':2026,'icd_codes':[],'age_category':'mixed'}}

def ask_ok(op,p,data):
    if op=='design':return {'study_design':'rct','chunk_id':'c1','quote':Q,'reason':'Random assignment'}
    if op=='route':return {'routing':[{'evidence_id':e['id'],'sections':['3.1']} for e in data['evidence_units']]}
    if op=='synthesize':return {'items':[{'kind':'recommendation','statement':'Предлагается рассмотреть метод X.','direction':'positive','intervention':{'action':'Метод X','target_population':'Взрослые','outcome':'Клинический исход'},'evidence_refs':[e['id'] for e in data['evidence_units']]}]}
    if op=='verify':return {'verdicts':[{'id':e['id'],'supported':True,'reason':'test','grading':{'udd':2,'uur':'A','grade_refs':e['evidence_refs'],'direct_evidence':True,'rationale':'Явная рандомизация'}} for e in data['items']]}
    raise AssertionError(op)

class SemanticTests(unittest.TestCase):
    def test_shared_entities_and_claim_scoped_relations(self):
        a,b=card('a','c1'),card('b','c2');b['partial_knowledge']['dosage']='20 mg'
        g=semantic_graph([a,b]);methods=[n for n in g['nodes'] if n['type']=='method'];self.assertEqual(len(methods),1);self.assertEqual(len(methods[0]['claim_ids']),2)
        roles=[e for e in g['edges'] if e['type']=='clinical_context'];self.assertEqual(len(roles),2);self.assertEqual({e['qualifiers']['dosage'] for e in roles},{'10 mg','20 mg'});self.assertTrue(all(len(e['claim_ids'])==1 for e in roles))
    def test_no_invented_cross_claim_links(self):
        a=card('a');b=card('b',diagnosis='Другая болезнь',method='Другой метод');g=semantic_graph([a,b]);nodes={n['id']:n for n in g['nodes']}
        self.assertEqual({(nodes[e['source']]['label'],nodes[e['target']]['label']) for e in g['edges'] if e['type']=='clinical_context'},{('Метод X','Состояние Y'),('Другой метод','Другая болезнь')})
    def test_rejected_claim_and_conflict_overlay(self):
        a,b,c=card('a'),card('b'),card('c',review_status='REJECTED');g=semantic_graph([a,b,c],conflicts=[{'claim_ids':[a['id'],b['id']],'status':'POSSIBLE','reason':'test'}]);self.assertNotIn(c['id'],[n['id'] for n in g['nodes']]);self.assertTrue(any(n['type']=='conflict' for n in g['nodes']))
    def test_legacy_views_without_rerun(self):
        p={'cards':[card()],'local_graphs':[{'chunk_id':'c1'}]};self.assertEqual([x['key'] for x in semantic_views(p,3)],['document','local:c1'])

class EditorTests(unittest.TestCase):
    def chunk(self,cid,text,page):return {'chunk_id':cid,'chunk':text,'chunk_type':'text','section_path':['Methods'],'pages':[page],'source_block_ids':['b'+str(page)],'source_sentence_ids':['s'+str(page)],'metadata':{}}
    def test_split_merge_preserves_origins(self):
        p={'chunks':[self.chunk('a','Первый второй',1),self.chunk('b','Третий',2)]};v=chunk_transform(p,'split',['a'],7);self.assertEqual(len(v['chunks']),3);self.assertEqual(v['chunks'][0]['pages'],[1]);self.assertEqual(len(p['chunks']),2);v2=chunk_transform(v,'merge',[c['chunk_id'] for c in v['chunks']]);self.assertEqual(v2['chunks'][0]['pages'],[1,2]);self.assertEqual(v2['chunks'][0]['source_block_ids'],['b1','b2'])
    def test_noncontiguous_merge_rejected(self):
        p={'chunks':[self.chunk('a','x',1),self.chunk('b','y',1),self.chunk('c','z',1)]};self.assertRaises(ValueError,chunk_transform,p,'merge',['a','c'])
    def test_partial_field_form_roundtrip(self):
        c=card();mode,rows=field_specs(c,SCHEMA);post={}
        for f in rows:post['field_'+f['name']]=f['value'];post['state_'+f['name']]='null' if f['is_null'] else 'value' if f['present'] else 'absent'
        k,p=parse_fields(c,SCHEMA,post);self.assertIsNone(k);self.assertEqual(p,c['partial_knowledge']);self.assertNotIn('recommendation_type',[f['name'] for f in rows])
    def test_incompatible_group_cannot_be_approved(self):
        a,b=card('a'),card('b');b['partial_knowledge']['dosage']='20 mg';p={'cards':[a,b],'operations':[{'type':'group_duplicates','claim_ids':[a['id'],b['id']],'status':'REVIEW_REQUIRED'}],'groups':[]};self.assertRaises(ValueError,decide_normalization,p,'operations',0,'accept','reviewed')
    def test_confirm_duplicate_group_and_undo(self):
        a,b=card('a'),card('b');p={'cards':[a,b],'operations':[{'type':'group_duplicates','claim_ids':[a['id'],b['id']],'status':'REVIEW_REQUIRED'}],'groups':[]};v=decide_normalization(p,'operations',0,'accept','reviewed');self.assertEqual(len(v['groups']),1);self.assertEqual(p['groups'],[]);u=decide_normalization(v,'operations',0,'reject','review');self.assertEqual(len(u['groups']),2)

class KrTests(unittest.TestCase):
    def test_draft_schema_and_source_refs(self):
        Draft202012Validator.check_schema(draft_schema());p,s=build_draft(inputs(),config(),ask_ok);self.assertEqual(s,'COMPLETED');self.assertEqual([s['id'] for s in p['sections']],list(SECTIONS));rec=p['recommendation_theses'][0];self.assertIn('PROPOSED_FROM_STUDY_RESULT',rec['review_flags']);self.assertIsNone(rec['udd']);self.assertIsNone(rec['uur']);self.assertEqual(p['evidence_units'][0]['provenance']['pages'][0]['page'],1)
    def test_explicit_design_preliminary_udd_not_uur_ab(self):
        p,s=build_draft(inputs(design=True),config(),ask_ok);self.assertEqual(s,'COMPLETED');self.assertEqual(p['recommendation_theses'][0]['udd'],2);self.assertIsNone(p['recommendation_theses'][0]['uur']);self.assertEqual(p['evidence_units'][0]['design_evidence']['quote'],Q)
    def test_missing_source_excluded(self):
        p,s=build_draft(inputs([card('a',source_matches=[])]),config(),ask_ok);self.assertEqual(s,'EMPTY');self.assertEqual(len(p['excluded_evidence']),1)
    def test_unknown_evidence_reference_rejected(self):
        def ask(op,p,data):
            x=ask_ok(op,p,data)
            if op=='synthesize':x['items'][0]['evidence_refs']=['ev_fake']
            return x
        p,s=build_draft(inputs(),config(),ask);self.assertEqual(s,'PARTIAL');self.assertEqual(p['recommendation_theses'],[])
    def test_verifier_error_keeps_unverified_draft(self):
        def ask(op,p,data):
            if op=='verify':raise RuntimeError('failed')
            return ask_ok(op,p,data)
        p,s=build_draft(inputs(),config(),ask);self.assertEqual(s,'PARTIAL');self.assertEqual(p['recommendation_theses'][0]['review_status'],'UNVERIFIED')
    def test_design_quote_must_be_grounded(self):
        sp=inputs(design=True)[0]['source_payload'];ctx=methodology_context(sp);self.assertRaises(ValueError,validate_design,{'study_design':'rct','quote':'Invented','chunk_id':'c1'},ctx,sp)
    def test_cross_document_order_groups_shared_method(self):
        a=inputs([card('a'),card('b')])[0];b=copy.deepcopy(a);b.update(result_id=2,document={'id':2,'filename':'b.pdf','metadata':{}});units,*_=source_units([a,b]);order=cross_document_order(units);self.assertEqual([e['provenance']['document_id'] for e in order],[1,2,1,2]);self.assertEqual(len({e['id'] for e in units}),4)
    def test_conflict_blocks_grade(self):
        a=card('a');b=card('b');x=inputs([a,b],design=True);x[0]['payload']['conflicts']=[{'claim_ids':[a['id'],b['id']],'status':'POSSIBLE','reason':'test'}];p,s=build_draft(x,config(),ask_ok);r=p['recommendation_theses'][0];self.assertIsNone(r['udd']);self.assertIn('POSSIBLE_CONFLICT',r['review_flags'])
