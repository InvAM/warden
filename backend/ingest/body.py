"""Reading and decompressing ingestion bodies with hard size limits.

Decompression is streamed with an output cap so a small "zip bomb" can never allocate more than
`limit` bytes.
"""

import zlib

from .errors import BadRequest, PayloadTooLarge

try:  # brotli is optional
    import brotli
except ImportError:  # pragma: no cover
    brotli = None

CHUNK = 64 * 1024


def read_body(request, limit: int) -> bytes:
    """Read the raw request body, rejecting anything larger than `limit` bytes.

    `request.body` is not used on purpose: it is bounded by DATA_UPLOAD_MAX_MEMORY_SIZE, which is
    meant for regular form posts.
    """
    declared = request.META.get("CONTENT_LENGTH")
    if not declared and "chunked" in request.META.get("HTTP_TRANSFER_ENCODING", "").lower():
        # SDKs that stream (e.g. @sentry/node) send no Content-Length. Django's request stream is then
        # empty, but the WSGI server (gunicorn) de-chunks wsgi.input, so read it up to the limit.
        return _read_stream(request.META["wsgi.input"], limit)
    if declared:
        try:
            if int(declared) > limit:
                raise PayloadTooLarge("El cuerpo de la solicitud es demasiado grande.")
        except ValueError:
            raise BadRequest("Content-Length inválido.") from None
    data = request.read(limit + 1)
    if len(data) > limit:
        raise PayloadTooLarge("El cuerpo de la solicitud es demasiado grande.")
    return data


def _read_stream(stream, limit: int) -> bytes:
    data = bytearray()
    while len(data) <= limit:
        chunk = stream.read(min(CHUNK, limit + 1 - len(data)))
        if not chunk:
            break
        data += chunk
    if len(data) > limit:
        raise PayloadTooLarge("El cuerpo de la solicitud es demasiado grande.")
    return bytes(data)


def _too_large() -> PayloadTooLarge:
    return PayloadTooLarge("El cuerpo descomprimido es demasiado grande.")


def _inflate(data: bytes, wbits: int, limit: int) -> bytes:
    decompressor = zlib.decompressobj(wbits)
    out = bytearray()
    pending = data
    while pending:
        chunk = decompressor.decompress(pending, CHUNK)
        out += chunk
        if len(out) > limit:
            raise _too_large()
        pending = decompressor.unconsumed_tail
        if decompressor.eof:
            break
    if not decompressor.eof:
        # Drain whatever is buffered; a truncated stream is an error.
        while True:
            chunk = decompressor.decompress(b"", CHUNK)
            if not chunk:
                break
            out += chunk
            if len(out) > limit:
                raise _too_large()
        if not decompressor.eof:
            raise BadRequest("Cuerpo comprimido incompleto o inválido.")
    return bytes(out)


def _gunzip(data: bytes, limit: int) -> bytes:
    try:
        return _inflate(data, 16 + zlib.MAX_WBITS, limit)
    except zlib.error as exc:
        raise BadRequest("Cuerpo gzip inválido.") from exc


def _undeflate(data: bytes, limit: int) -> bytes:
    # HTTP "deflate" is officially zlib-wrapped, but some clients send raw deflate.
    try:
        return _inflate(data, zlib.MAX_WBITS, limit)
    except zlib.error:
        pass
    try:
        return _inflate(data, -zlib.MAX_WBITS, limit)
    except zlib.error as exc:
        raise BadRequest("Cuerpo deflate inválido.") from exc


def _unbrotli(data: bytes, limit: int) -> bytes:
    if brotli is None:  # pragma: no cover
        raise BadRequest("Content-Encoding br no soportado.", status=415)
    decompressor = brotli.Decompressor()
    out = bytearray()
    try:
        for start in range(0, len(data), CHUNK):
            out += decompressor.process(data[start : start + CHUNK], output_buffer_limit=CHUNK)
            if len(out) > limit:
                raise _too_large()
            while not decompressor.can_accept_more_data():
                out += decompressor.process(b"", output_buffer_limit=CHUNK)
                if len(out) > limit:
                    raise _too_large()
        if not decompressor.is_finished():
            raise BadRequest("Cuerpo brotli incompleto.")
    except brotli.error as exc:
        raise BadRequest("Cuerpo brotli inválido.") from exc
    return bytes(out)


def decompress(data: bytes, content_encoding: str, limit: int) -> bytes:
    """Decode `data` according to Content-Encoding (possibly a comma list), capped at `limit`."""
    encodings = [e.strip().lower() for e in (content_encoding or "").split(",") if e.strip()]
    # Encodings are listed in the order they were applied: undo them in reverse.
    for encoding in reversed(encodings):
        if encoding in {"identity", ""}:
            continue
        if encoding in {"gzip", "x-gzip"}:
            data = _gunzip(data, limit)
        elif encoding == "deflate":
            data = _undeflate(data, limit)
        elif encoding == "br":
            data = _unbrotli(data, limit)
        else:
            raise BadRequest(f"Content-Encoding no soportado: {encoding[:32]}", status=415)
    if len(data) > limit:
        raise _too_large()
    return data
