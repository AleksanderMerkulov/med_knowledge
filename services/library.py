import hashlib
from pathlib import PurePath
import pymupdf

def inspect_pdf(data: bytes, filename: str, max_bytes: int):
    if len(data)>max_bytes or not data:
        raise ValueError('Файл пуст или превышает ограничение размера.')
    if not filename.lower().endswith('.pdf') or b'%PDF-' not in data[:1024]:
        raise ValueError('Поддерживается только PDF.')
    try:
        with pymupdf.open(stream=data,filetype='pdf') as pdf:
            if pdf.needs_pass or pdf.page_count < 1:
                raise ValueError('PDF защищён паролем или не содержит страниц.')
            return {'filename':PurePath(filename.replace('\\','/')).name[:255], 'sha256':hashlib.sha256(data).hexdigest(), 'size':len(data), 'page_count':pdf.page_count, 'metadata':{k:v for k,v in (pdf.metadata or {}).items() if v}}
    except (RuntimeError, ValueError) as exc:
        raise ValueError(f'Некорректный PDF: {exc}') from exc
