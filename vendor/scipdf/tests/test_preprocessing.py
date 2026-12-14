from scipdf_chunks.text_quality import _quality
from scipdf_chunks.paddle_adapter import _html_to_markdown, _unwrap

def test_text_quality():
    assert _quality("Valid scientific text "*20,120,.55,.03,1).good_text_layer
    assert not _quality("� □ "*20,120,.55,.03,1).good_text_layer

def test_table_html_to_markdown():
    md=_html_to_markdown("<table><tr><th>A</th><th>B</th></tr><tr><td>1</td><td>2</td></tr></table>")
    assert "| A | B |" in md and "| 1 | 2 |" in md

def test_unwrap_paddlex_result():
    assert _unwrap({"res":{"overall_ocr_res":{"rec_texts":["x"]}}})["overall_ocr_res"]["rec_texts"]==["x"]
