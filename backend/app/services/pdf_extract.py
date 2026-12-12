"""Text-only PDF extraction in a disposable, time-limited subprocess. No OCR."""
import io
import json
import sys

from pypdf import PdfReader, apply_configuration

MAX_PDF_BYTES = 2 * 1024 * 1024


def extract(data):
    with apply_configuration(zlib_maximum_output_length=8 * 1024 * 1024,
                             lzw_maximum_output_length=8 * 1024 * 1024,
                             run_length_maximum_output_length=8 * 1024 * 1024,
                             array_based_stream_maximum_output_length=8 * 1024 * 1024,
                             stream_decoding_work_maximum_length=16 * 1024 * 1024,
                             maximum_declared_stream_length=8 * 1024 * 1024,
                             page_tree_maximum_entries=1000, page_tree_maximum_page_entries=10000):
        return extract_pages(data)


def extract_pages(data):
    if len(data) > MAX_PDF_BYTES or not data.startswith(b"%PDF-"):
        raise ValueError("Use a PDF of at most 2 MB")
    # pypdf's own decompression guard, plus an aggregate page-stream limit below.
    reader = PdfReader(io.BytesIO(data), strict=True)
    if reader.is_encrypted:
        raise ValueError("Use an unencrypted PDF")
    if not 1 <= len(reader.pages) <= 100:
        raise ValueError("PDFs must contain 1-100 pages; split larger files by lesson")
    chunks, characters = [], 0
    for number, page in enumerate(reader.pages, 1):
        contents = page.get_contents()
        if contents and len(contents.get_data()) > 4 * 1024 * 1024:
            raise ValueError("PDF page content is too large")
        text = " ".join((page.extract_text() or "").split())
        characters += len(text)
        if characters > 250000:
            raise ValueError("PDF contains too much text; split it by lesson")
        start = 0
        while start < len(text):
            end = min(start + 1600, len(text))
            if end < len(text):
                boundary = text.rfind(" ", start + 1200, end)
                end = boundary if boundary > start else end
            part = text[start:end].strip()
            if len(part) >= 40:
                chunks.append({"page": number, "text": part})
            if len(chunks) > 200:
                raise ValueError("PDF contains too many chunks; split it by lesson")
            if end == len(text):
                break
            start = end - 150
    if not chunks:
        raise ValueError("No usable text found; scanned PDFs need OCR before upload")
    return chunks


if __name__ == "__main__":
    try:
        result = {"chunks": extract(sys.stdin.buffer.read(MAX_PDF_BYTES + 1))}
    except ValueError as exc:
        result = {"error": str(exc)}
    except Exception:
        result = {"error": "PDF could not be parsed; use a valid, unencrypted text PDF"}
    sys.stdout.write(json.dumps(result, ensure_ascii=True))
