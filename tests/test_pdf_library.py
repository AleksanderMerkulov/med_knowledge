import unittest
import pymupdf
from services.library import inspect_pdf

class TestPDFLibrary(unittest.TestCase):
    def test_pdf_and_dedup_hash(self):
        with pymupdf.open() as pdf:
            pdf.new_page().insert_text((72,72),'Example')
            data=pdf.tobytes()
        a=inspect_pdf(data,'original.pdf',1024*1024)
        b=inspect_pdf(data,'copy.pdf',1024*1024)
        self.assertEqual(a['sha256'],b['sha256'])
        self.assertEqual(a['page_count'],1)
        self.assertEqual(a['size'],len(data))
    def test_invalid_pdf(self):
        with self.assertRaises(ValueError): inspect_pdf(b'not pdf','x.pdf',100)
    def test_limit(self):
        with self.assertRaises(ValueError): inspect_pdf(b'%PDF-1.7','x.pdf',1)
