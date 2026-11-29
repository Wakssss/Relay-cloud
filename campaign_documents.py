"""Read complete supplied documents; reject partial/scanned/encrypted PDFs."""
import io
from pathlib import Path


def extract(filename,payload):
    if len(payload)>20*1024**2:raise ValueError('Rules file exceeds 20 MB. Split it into complete smaller documents.')
    suffix=Path(filename or '').suffix.lower()
    if suffix in ('.txt','.md'):
        try:text=payload.decode('utf-8-sig')
        except UnicodeDecodeError:raise ValueError('Save the complete text file as UTF-8.') from None
    elif suffix=='.pdf':
        from pypdf import PdfReader
        try:
            reader=PdfReader(io.BytesIO(payload))
            if reader.is_encrypted:raise ValueError('Encrypted PDF: provide an unlocked copy.')
            if len(reader.pages)>1000:raise ValueError('PDF exceeds 1,000 pages. Split into complete documents.')
            pages=[]
            for n,page in enumerate(reader.pages,1):
                value=page.extract_text() or ''
                if not value.strip():raise ValueError(f'PDF page {n} has no readable text. Provide OCR/text for every page, including image-based rules.')
                pages.append(f'PAGE {n}\n'+value)
            text='\n\n'.join(pages)
        except ValueError:raise
        except Exception:raise ValueError('Could not read every PDF page. Provide a text/OCR copy.') from None
    else:raise ValueError('Use a complete TXT, Markdown or text PDF document. Export Notion to PDF/text, or paste the full page and its linked rules.')
    if not text.strip() or '\x00' in text:raise ValueError('Document has no usable rules text.')
    if len(text)>200000:raise ValueError('Rules exceed 200,000 characters. Nothing was truncated; split and review the documents.')
    return text
