from pathlib import Path
import pymupdf as fitz
from scipdf_chunks.preparation import prepare_one
from scipdf_chunks.models import PaddlePage, OCRLine, PaddleAsset

class FakePaddle:
    recognition_model="fake-cyrillic"
    def analyze_image(self,image_path,page_no,out_dir,document_id):
        return PaddlePage(page=page_no,width_px=1000,height_px=1400,
            ocr_lines=[OCRLine(text="Randomized trial results",score=.99,polygon_px=[[50,50],[400,50],[400,90],[50,90]])],
            assets=[PaddleAsset(asset_id=f"{document_id}_p0001_table_01",page=1,kind="table",text="| A | B |\n|---|---|\n|1|2|",bbox_px=[10,200,900,500],content_format="markdown")])

class FakeGrobid:
    def __init__(self,tei): self.tei=tei
    def process_fulltext(self,pdf_path):
        assert Path(pdf_path).exists()
        return self.tei

def test_prepare_bad_page_with_fake_paddle(tmp_path):
    pdf=tmp_path/"scan.pdf"
    d=fitz.open(); d.new_page(width=595,height=842); d.save(pdf); d.close()
    tei=Path(__file__).parent.joinpath("fixtures/article.tei.xml").read_text(encoding="utf-8")
    out=tmp_path/"intermediate"
    item=prepare_one(pdf,out,FakeGrobid(tei),FakePaddle(),paddle_mode="all",dpi=100)
    assert item["bad_text_pages"]==[1]
    assert item["ocr_replaced_pages"]==[1]
    assert item["tables"]==1
    assert list((out/"structured").glob("*.json"))
    assert list((out/"normalized_pdf").glob("*.pdf"))
