import json
import os
import unittest
from pathlib import Path
from unittest.mock import patch
from services.extraction import chunking_sizes
from services.knowledge import extract_theses, build_graph

SCHEMA=json.loads((Path(__file__).resolve().parents[1]/'schemas'/'kr_flat.schema.json').read_text(encoding='utf-8'))

class ChunkConfigTests(unittest.TestCase):
    def test_defaults(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(chunking_sizes(), {'min_tokens':1000,'target_tokens':2000,'max_tokens':3200,'long_block_split_tokens':2500})
    def test_overrides(self):
        with patch.dict(os.environ, {'CHUNK_MIN_TOKENS':'180','CHUNK_TARGET_TOKENS':'400','CHUNK_MAX_TOKENS':'650','CHUNK_LONG_BLOCK_SPLIT_TOKENS':'500'},clear=True):
            self.assertEqual(chunking_sizes()['max_tokens'],650)
    def test_larger_chunks_preserve_sentence_coverage(self):
        from scipdf_chunks.chunkers.hybrid import HybridConfig, hybrid_chunk
        from scipdf_chunks.models import ParsedDocument, DocumentBlock, SentenceUnit, ArticleMeta
        from scipdf_chunks.semantic_boundary import build_hybrid_semantic_scorer
        blocks, sentences = [], []
        for i in range(24):
            text = ' '.join(['Study participants completed the outcome assessment in the same clinical group.']*20)
            sid, bid = f's{i}', f'b{i}'
            sentences.append(SentenceUnit(sentence_id=sid,text=text,section_path=['Results'],pages=[i//4+1],source_block_id=bid))
            blocks.append(DocumentBlock(block_id=bid,kind='paragraph',text=text,section_path=['Results'],pages=[i//4+1],sentence_ids=[sid]))
        doc=ParsedDocument(document_id='d',source_filename='d.pdf',meta=ArticleMeta(),blocks=blocks,sentences=sentences)
        old=hybrid_chunk(doc,HybridConfig(target_tokens=400,min_tokens=180,max_tokens=650,long_block_split_tokens=500,semantic_mode='off'),build_hybrid_semantic_scorer('off'))
        new=hybrid_chunk(doc,HybridConfig(semantic_mode='off'),build_hybrid_semantic_scorer('off'))
        self.assertLess(len(new),len(old))
        self.assertTrue(all(c.token_count_estimate<=3200 for c in new))
        self.assertEqual([sid for c in new for sid in c.source_sentence_ids],[s.sentence_id for s in sentences])

    def test_invalid_budget(self):
        with patch.dict(os.environ, {'CHUNK_MIN_TOKENS':'3000'},clear=True):
            with self.assertRaises(ValueError): chunking_sizes()
        with patch.dict(os.environ, {'CHUNK_LONG_BLOCK_SPLIT_TOKENS':'4000'},clear=True):
            with self.assertRaises(ValueError): chunking_sizes()

class CoherentCardTests(unittest.TestCase):
    def test_multiple_sentences_same_claim_preserved(self):
        quote='Adults with condition Y received method X. The dose was 10 mg for 5 days. The outcome improved at day 7.'
        payload={'chunks':[{'chunk_id':'c1','chunk_type':'text','chunk':quote,'pages':[1]}], 'pages':[{'page':1,'native_text':quote}]}
        item={'statement_type':'study_result','statement':'У взрослых с состоянием Y после применения метода X в дозе 10 мг в течение 5 дней исход улучшился на 7-й день.','quote':quote,'knowledge':None,'partial_knowledge':{'method':'Метод X','diagnosis':'Состояние Y','patient_group':'Взрослые','dosage':'10 mg','timing':'5 days; outcome at day 7','goal':'Улучшение исхода'},'reason':'Результат исследования.'}
        def ask(op,instructions,data):
            if op=='extract':
                self.assertIn('one coherent',instructions)
                self.assertIn('no target or maximum number',instructions)
                return {'items':[item]}
            if op=='verify':
                self.assertIn('partial_knowledge',instructions)
                self.assertIn('SAME population',instructions)
                return {'supported':True}
            return {'valid':True}
        result,status=extract_theses(payload,SCHEMA,ask)
        self.assertEqual(status,'COMPLETED')
        self.assertEqual(len(result['cards']),1)
        self.assertEqual(result['cards'][0]['partial_knowledge'],item['partial_knowledge'])
        graph,_=build_graph(result,SCHEMA,ask)
        self.assertTrue({'method','diagnosis','patient_group','dosage','timing','goal'} <= {n['type'] for n in graph['graph']['nodes']})
    def test_noncontiguous_quote_not_verified(self):
        quote='Method X was used. Outcome improved.'
        payload={'chunks':[{'chunk_id':'c1','chunk_type':'text','chunk':'Method X was used. Different text. Outcome improved.','pages':[1]}], 'pages':[{'page':1,'native_text':'Method X was used. Different text. Outcome improved.'}]}
        item={'statement_type':'study_result','statement':'Исход улучшился.','quote':quote,'knowledge':None,'partial_knowledge':{}}
        result,_=extract_theses(payload,SCHEMA,lambda *args:{'items':[item]})
        self.assertEqual(result['cards'][0]['review_status'],'UNVERIFIED')
