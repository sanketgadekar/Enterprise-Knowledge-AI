def simple_chunk_text(text: str, chunk_size: int = 500, overlap: int = 50) -> list[str]:
    if chunk_size <= 0 or not 0 <= overlap < chunk_size:
        raise ValueError("Chunk size must be positive and overlap must be smaller than chunk size.")

    text = text.strip()
    chunks = []
    start = 0
    while start < len(text):
        end = min(start + chunk_size, len(text))
        if end < len(text):
            min_end = start + max(chunk_size // 2, overlap + 1)
            for separator in ("\n\n", "\n", ". ", " "):
                boundary = text.rfind(separator, min_end, end)
                if boundary >= 0:
                    end = boundary + len(separator)
                    break

        chunk = text[start:end].strip()
        if chunk:
            chunks.append(chunk)
        if end == len(text):
            break

        next_start = end - overlap
        if overlap and not text[next_start - 1].isspace():
            word_boundary = next(
                (i + 1 for i in range(next_start, end) if text[i].isspace()),
                end,
            )
            next_start = word_boundary
        start = next_start

    return chunks
