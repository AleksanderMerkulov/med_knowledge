"""Integration tests to run locally with Django: python manage.py test core"""
from django.test import TestCase
from django.urls import reverse
from django.core.management import call_command
from unittest.mock import patch
from types import SimpleNamespace
from core.models import Document,Project,ProjectDocument,StageHead,RecommendationRun
from services.versions import save_version

class V05IntegrationTests(TestCase):
    def setUp(self):
        self.d=Document.objects.create(sha256='b'*64,filename='paper.pdf',content=b'%PDF',size=4,page_count=1)
        self.p=Project.objects.create(title='Research draft')
        self.t=ProjectDocument.objects.create(project=self.p,document=self.d)
        quote='This is an original statement.'
        self.s1,_=save_version(self.t,1,{'chunks':[{'chunk_id':'c','chunk_type':'text','chunk':quote,'pages':[1],'section_path':['Results'],'metadata':{}}],'pages':[{'page':1,'native_text':quote}]},'auto','COMPLETED')
        self.card={'id':'claim_a','chunk_id':'c','statement':'В исследовании описан эффект метода.','statement_type':'study_result','quote':quote,'source_matches':[{'page':1,'layer':'native_text'}],'review_status':'SUPPORTED_BY_MODEL','knowledge':None,'partial_knowledge':{'method':'Метод','diagnosis':'Состояние','kr_section':'3.1'}}
        self.s2,_=save_version(self.t,2,{'cards':[self.card]},'auto','COMPLETED')
        self.s3,_=save_version(self.t,3,{'cards':[self.card],'graph':{'nodes':[],'edges':[]},'local_graphs':[{'chunk_id':'c','nodes':[],'edges':[]}]},'auto','COMPLETED')
        self.s4,_=save_version(self.t,4,{'cards':[self.card],'graph':{'nodes':[],'edges':[]},'original_graph':{'nodes':[],'edges':[]},'groups':[],'operations':[],'conflicts':[]},'auto','COMPLETED')
    def test_graph_and_structured_editor_render(self):
        for r in (self.s3,self.s4):
            response=self.client.get(reverse('result',args=[r.pk]));self.assertContains(response,'graph-data');self.assertContains(response,'field_method');self.assertContains(response,'Семантическая сеть знаний')
        self.assertIn('semantic_graphs',self.s4.payload)
    def test_split_saves_new_version_and_invalidates_downstream(self):
        response=self.client.post(reverse('transform_chunk',args=[self.s1.pk]),{'operation':'split','chunk_ids':['c'],'split_at':8,'edited_text':'This is an original statement.'});self.assertEqual(response.status_code,302)
        self.assertEqual(len(StageHead.objects.get(target=self.t,stage=1).result.payload['chunks']),2);self.assertTrue(StageHead.objects.get(target=self.t,stage=4).stale)
    def test_stage5_queues_pinned_version_and_worker(self):
        response=self.client.post(reverse('recommendations',args=[self.p.pk]),{'results':[self.s4.pk],'sections':['3.1','literature']});self.assertEqual(response.status_code,302)
        job=RecommendationRun.objects.get();self.assertEqual(job.inputs.get().result_id,self.s4.pk)
        # Change active graph after submission; job must still use the pinned input.
        new,_=save_version(self.t,4,self.s4.payload,'auto','COMPLETED');self.assertNotEqual(new.pk,self.s4.pk)
        def complete_json(**kw):
            d=kw['user_content']; ids=[e['id'] for e in d.get('evidence_units',[])]
            if 'methodology' in d: data={'study_design':None}
            elif 'sections' in d: data={'routing':[{'evidence_id':i,'sections':['3.1']} for i in ids]}
            elif 'allow_recommendation' in d: data={'items':[{'kind':'information','statement':'В исследовании изучали медицинский метод.','evidence_refs':ids}]}
            else: data={'verdicts':[{'id':i['id'],'supported':True,'reason':'test'} for i in d['items']]}
            return SimpleNamespace(data=data,response=SimpleNamespace(text='{}',request_id='test',model='test',prompt_tokens=1,completion_tokens=1))
        fake=SimpleNamespace(model='test',complete_json=complete_json,close=lambda:None)
        with patch('services.kr_runner.make_client',return_value=fake):call_command('run_worker',once=True)
        job.refresh_from_db();self.assertEqual(job.status,'COMPLETED');self.assertEqual(job.payload['evidence_units'][0]['provenance']['result_id'],self.s4.pk)
        self.assertContains(self.client.get(reverse('kr_run',args=[job.pk])),'Входные графы обновились')
        self.assertEqual(self.client.get(reverse('kr_json',args=[job.pk])).status_code,200)
    def test_stale_input_cannot_queue(self):
        StageHead.objects.filter(target=self.t,stage=4).update(stale=True)
        response=self.client.post(reverse('recommendations',args=[self.p.pk]),{'results':[self.s4.pk],'sections':['3.1']});self.assertContains(response,'неактуален');self.assertEqual(RecommendationRun.objects.count(),0)
