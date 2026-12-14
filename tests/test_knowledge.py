import json
from pathlib import Path
import unittest
from services.knowledge import extract_theses, build_graph, normalize_graph, validate_item, validate_partial, source_match

SCHEMA=json.loads((Path(__file__).resolve().parents[1]/'schemas'/'kr_flat.schema.json').read_text(encoding='utf-8'))
QUOTE='The study reported a difference between the groups.'

def source():
    return {'chunks':[{'chunk_id':'c1','chunk_type':'text','chunk':QUOTE,'pages':[1]}], 'pages':[{'page':1,'native_text':QUOTE}]}

def study():
    return {'statement_type':'study_result','statement':'В исследовании отмечено различие между группами.','quote':QUOTE,'knowledge':None,'partial_knowledge':{'method':'Метод исследования','method_type':'diagnostics'},'reason':'Не является рекомендацией.'}

class KnowledgeTests(unittest.TestCase):
    def test_study_result_kept_without_fabricated_recommendation(self):
        def ask(op,*args): return {'items':[study()]} if op=='extract' else {'supported':True}
        result,status=extract_theses(source(),SCHEMA,ask)
        self.assertEqual(status,'COMPLETED')
        self.assertIsNone(result['cards'][0]['knowledge'])
        self.assertEqual(result['cards'][0]['review_status'],'SUPPORTED_BY_MODEL')
        self.assertEqual(result['cards'][0]['source_matches'][0]['page'],1)
    def test_unmatched_quote_not_used_as_confirmed_graph(self):
        item=study(); item['quote']='Not present'
        result,_=extract_theses(source(),SCHEMA,lambda *args:{'items':[item]})
        graph,_=build_graph(result,SCHEMA,lambda *args:{'valid':True})
        self.assertEqual(result['cards'][0]['review_status'],'UNVERIFIED')
        self.assertEqual(graph['graph']['nodes'],[])
    def test_validation_disallows_unknown_fields_and_false_recommendation(self):
        with self.assertRaises(Exception): validate_partial({'invented_property':'x'},SCHEMA)
        item=study(); item['knowledge']={'method':'x'}
        result,status=extract_theses(source(),SCHEMA,lambda *args:{'items':[item]})
        self.assertEqual(status,'PARTIAL'); self.assertEqual(len(result['issues']),1)
    def test_normalization_preserves_claims_and_sources(self):
        def ask(op,*args):
            if op=='extract': return {'items':[study(),study()]}
            if op=='verify': return {'supported':True}
            if op=='graph': return {'valid':True}
            ids=[c['id'] for c in args[1]['cards']]
            return {'duplicates':[{'claim_ids':ids,'reason':'same'}],'conflicts':[]}
        result,_=extract_theses(source(),SCHEMA,ask)
        g,_=build_graph(result,SCHEMA,ask)
        n,status=normalize_graph(g,SCHEMA,ask)
        self.assertEqual(status,'COMPLETED'); self.assertEqual(len(n['groups']),1)
        self.assertEqual(len(n['groups'][0]['claim_ids']),2)
        self.assertLess(len(n['graph']['nodes']),len(n['original_graph']['nodes']))
        self.assertEqual(len(n['cards']),2)
    def test_partial_api_error_not_empty(self):
        def ask(*args): raise RuntimeError('API failure')
        result,status=extract_theses(source(),SCHEMA,ask)
        self.assertEqual(status,'PARTIAL'); self.assertEqual(result['coverage'][0]['status'],'FAILED')
    def test_page_scope(self):
        self.assertEqual(source_match(QUOTE,source()['pages'],[2]),[])
