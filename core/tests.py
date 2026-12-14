from django.test import TestCase
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
import pymupdf
from core.models import Document, Project, ProjectDocument, PipelineRun, StageHead, StageResult
from services.versions import save_version

class LibraryTests(TestCase):
    def setUp(self):
        with pymupdf.open() as pdf:
            pdf.new_page().insert_text((72,72),'Test article')
            self.data=pdf.tobytes()
    def upload(self, name='article.pdf'):
        return self.client.post(reverse('library'),{'documents':SimpleUploadedFile(name,self.data,content_type='application/pdf')})
    def test_upload_and_dedup_without_processing(self):
        self.assertEqual(self.upload().status_code,200)
        self.assertEqual(self.upload('copy.pdf').status_code,200)
        self.assertEqual(Document.objects.count(),1)
        self.assertEqual(PipelineRun.objects.count(),0)
        d=Document.objects.get()
        self.assertEqual(bytes(d.content),self.data)
        self.assertEqual(self.client.get(reverse('pdf',args=[d.pk])).content,self.data)
    def test_reuse_across_projects(self):
        self.upload(); d=Document.objects.get()
        for title in ['A','B']:
            p=Project.objects.create(title=title)
            self.client.post(reverse('add_documents',args=[p.pk]),{'documents':[d.pk]})
        self.assertEqual(ProjectDocument.objects.count(),2)
        self.assertEqual(Document.objects.count(),1)
    def test_queue_is_explicit_and_unique(self):
        self.upload(); d=Document.objects.get(); p=Project.objects.create(title='A')
        t=ProjectDocument.objects.create(project=p,document=d)
        self.client.post(reverse('queue_target',args=[t.pk])); self.client.post(reverse('queue_target',args=[t.pk]))
        self.assertEqual(PipelineRun.objects.count(),1)
    def test_manual_version_not_replaced(self):
        self.upload(); d=Document.objects.get(); p=Project.objects.create(title='A')
        t=ProjectDocument.objects.create(project=p,document=d)
        auto,_=save_version(t,1,{'chunks':[]},'auto','COMPLETED')
        manual,_=save_version(t,1,{'chunks':[{'chunk':'manual'}]},'manual','COMPLETED',expected_head=auto.pk)
        new,active=save_version(t,1,{'chunks':[{'chunk':'automatic'}]},'auto','COMPLETED')
        self.assertFalse(active)
        self.assertEqual(StageHead.objects.get(target=t,stage=1).result_id,manual.pk)
        self.assertEqual(StageResult.objects.count(),3)
