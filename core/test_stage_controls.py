from django.test import TestCase
from django.urls import reverse
from core.models import Document, Project, ProjectDocument, PipelineRun, StageHead, StageResult
from services.versions import save_version

class StageControlTests(TestCase):
    def setUp(self):
        self.d=Document.objects.create(sha256='a'*64,filename='a.pdf',content=b'%PDF',size=4,page_count=1)
        self.p=Project.objects.create(title='Test')
        self.t=ProjectDocument.objects.create(project=self.p,document=self.d)
        self.s1,_=save_version(self.t,1,{'chunks':[{'chunk_id':'c1','chunk':'Original','pages':[1]}],'pages':[{'page':1,'native_text':'Original'}]},'auto','COMPLETED')
        self.s2,_=save_version(self.t,2,{'cards':[]},'auto','EMPTY')
        self.s3,_=save_version(self.t,3,{'cards':[],'graph':{'nodes':[],'edges':[]},'local_graphs':[]},'auto','EMPTY')
    def test_stage_buttons_and_graph_template(self):
        self.assertContains(self.client.get(reverse('target',args=[self.t.pk])),'Пересчитать 2–4')
        self.assertContains(self.client.get(reverse('result',args=[self.s3.pk])),'graph-data')
    def test_queue_one_stage(self):
        self.client.post(reverse('queue_target',args=[self.t.pk]),{'start_stage':3,'end_stage':3})
        r=PipelineRun.objects.get(); self.assertEqual((r.start_stage,r.end_stage),(3,3))
    def test_save_and_continue(self):
        self.client.post(reverse('edit_chunks',args=[self.s1.pk]),{'chunk_c1':'Corrected','action':'continue'})
        h=StageHead.objects.get(target=self.t,stage=1)
        self.assertEqual(h.result.payload['chunks'][0]['chunk'],'Corrected')
        self.assertEqual(h.result.origin,'manual')
        self.assertTrue(StageHead.objects.get(target=self.t,stage=2).stale)
        r=PipelineRun.objects.get();self.assertEqual((r.start_stage,r.end_stage),(2,4))
        self.s1.refresh_from_db();self.assertEqual(self.s1.payload['chunks'][0]['chunk'],'Original')
    def test_stale_result_cannot_edit_or_rerun_without_input(self):
        self.client.post(reverse('edit_chunks',args=[self.s1.pk]),{'chunk_c1':'Corrected'})
        self.assertEqual(self.client.post(reverse('edit_chunks',args=[self.s2.pk]),{}).status_code,400)
        self.assertEqual(self.client.post(reverse('queue_target',args=[self.t.pk]),{'start_stage':3,'end_stage':3}).status_code,400)
    def test_activate_candidate_and_continue(self):
        self.client.post(reverse('edit_chunks',args=[self.s1.pk]),{'chunk_c1':'Corrected'})
        candidate,active=save_version(self.t,1,{'chunks':[]},'auto','EMPTY')
        self.assertFalse(active)
        response=self.client.post(reverse('activate',args=[candidate.pk]),{'action':'continue'})
        self.assertEqual(response.status_code,302)
        self.assertEqual(StageHead.objects.get(target=self.t,stage=1).result_id,candidate.pk)
        self.assertEqual(PipelineRun.objects.get().start_stage,2)
