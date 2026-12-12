"""Bounded plain-text chunks that preserve code indentation and source quotes."""


def chunks(content):
    text = content.replace("\r\n", "\n").replace("\r", "\n")
    result, start = [], 0
    while start < len(text):
        end = min(start + 1600, len(text))
        if end < len(text):
            boundary = text.rfind("\n", start + 1200, end)
            if boundary < 0:
                boundary = text.rfind(" ", start + 1200, end)
            if boundary > start:
                end = boundary
        part = text[start:end]
        if len(part.strip()) >= 40:
            result.append({"text": part, "page": None})
        if end == len(text):
            break
        start = end - 150
    if not result or len(result) > 200:
        raise ValueError("Provide usable lesson text of at most 200 chunks")
    return text, result
