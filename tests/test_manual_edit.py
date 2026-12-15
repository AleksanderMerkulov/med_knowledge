import json
from pathlib import Path
import unittest
from services.knowledge import extract_theses, build_graph, normalize_graph
from services.manual_edit import edit_card, graph_views

SCHEMA = json.loads((Path(__file__).resolve().parents[1]/'schemas'/'kr_flat.schema.json').read_text(encoding='utf-8'))
QUOTE = 'The study reported a difference between the groups.'
SOURCE = {'chunks':[{'chunk_id':'c1','chunk_type':'text','chunk':QUOTE,'pages':[1]}], 'pages':[{'page':1,'native_text':QUOTE}]}
ITEM = {'statement_type':'study_result','statement':'В исследовании отмечено различие между группами.','quote':QUOTE,'knowledge':None,'partial_knowledge':{'method':'Метод исследования','method_type':'diagnostics'},'reason':'Не является рекомендацией.'}

class ManualEditTests(unittest.TestCase):
    def setUp(self):
        self.theses,_ = extract_theses(SOURCE,SCHEMA,lambda op,*a:{'items':[ITEM,ITEM]} if op=='extract' else {'supported':True})
        self.card=self.theses['cards'][0]
        self.graph,_=build_graph(self.theses,SCHEMA,lambda *a:{'valid':True})
        ids=[c['id'] for c in self.theses['cards']]
        self.normal,_=normalize_graph(self.graph,SCHEMA,lambda *a:{'duplicates':[{'claim_ids':ids,'reason':'same'}],'conflicts':[]})
    def changes(self,**kwargs):
        return {**self.card,**kwargs}
    def edit(self,payload,stage,**changes):
        return edit_card(payload,stage,self.card['id'],self.changes(**changes),SCHEMA,SOURCE,True)
    def test_edit_preserves_original_and_resets_model_review(self):
        out,changed=self.edit(self.theses,2,statement='Уточнённая формулировка.')
        self.assertTrue(changed)
        self.assertEqual(out['cards'][0]['review_status'],'UNVERIFIED')
        self.assertEqual(self.theses['cards'][0]['review_status'],'SUPPORTED_BY_MODEL')
        self.assertEqual(out['cards'][0]['id'],self.card['id'])
    def test_expert_explicit_confirmation(self):
        with self.assertRaises(ValueError):
            edit_card(self.theses,2,self.card['id'],self.changes(review_status='EXPERT_CONFIRMED'),SCHEMA,SOURCE)
    def test_quote_rejected_if_not_in_original(self):
        with self.assertRaises(ValueError): self.edit(self.theses,2,quote='Invented quote')
    def test_unknown_property_rejected(self):
        with self.assertRaises(Exception): self.edit(self.theses,2,partial_knowledge={'unknown':'x'})
    def test_graph_change_propagates_to_local_and_document_graph(self):
        out,_=self.edit(self.graph,3,partial_knowledge={'method':'Новый метод'},review_status='EXPERT_CONFIRMED')
        for g in [out['graph'],out['local_graphs'][0]]:
            self.assertTrue(any(n['label']=='Новый метод' for n in g['nodes']))
            self.assertTrue(all(e['source'] in {n['id'] for n in g['nodes']} and e['target'] in {n['id'] for n in g['nodes']} for e in g['edges']))
        self.assertTrue(out['local_graphs'][0]['manual_review_required'])
        self.assertNotIn('model_review',out['local_graphs'][0])
    def test_normalization_edit_invalidates_affected_group(self):
        out,_=self.edit(self.normal,4,partial_knowledge={'method':'Новый метод'},review_status='EXPERT_CONFIRMED')
        self.assertEqual(len(out['groups']),2)
        self.assertEqual(out['operations'][0]['status'],'REVIEW_REQUIRED')
        self.assertEqual(self.normal['operations'][0]['status'],'APPLIED')
        self.assertEqual(out['source_stage_graph'],self.normal['original_graph'])
        self.assertTrue(any(n['label']=='Новый метод' for n in out['graph']['nodes']))
        self.assertEqual(len(graph_views(out,4)),3)
    def test_exclusion_removes_graph_claim_but_preserves_card(self):
        out,_=self.edit(self.graph,3,review_status='REJECTED')
        self.assertEqual(len(out['cards']),2)
        self.assertFalse(any(n['id']==self.card['id'] for n in out['graph']['nodes']))
    def test_graph_views_all_variants(self):
        self.assertEqual([x['key'] for x in graph_views(self.graph,3)],['document','local:c1'])
        self.assertEqual([x['key'] for x in graph_views(self.normal,4)],['normalized','original'])
    def test_noop(self):
        out,changed=self.edit(self.theses,2)
        self.assertFalse(changed); self.assertEqual(out,self.theses)
