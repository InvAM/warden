"""Code-quality suggestions for an error event ("Mejoras sugeridas").

Simple, explainable rules over what the event already carries (stack frames with their context lines, exception
type, release): no AI and no network. Each suggestion says what was seen, where, and what to do about it.
`source_suggestions` adds rules that need the whole file (exact length, long function, deep nesting); the
integrations app calls it with the file fetched from the linked repository.

The stack trace only shows a few lines around each frame, so file length is a lower bound there ("at least N
lines": the failing line number). Thresholds follow common lint defaults and live in the constants below.
"""

import re

FILE_MAX_LINES = 500
FUNCTION_MAX_LINES = 60
LINE_MAX_CHARS = 120
NESTING_MAX = 4
DEEP_STACK_FRAMES = 25
RECURSION_REPEATS = 5
MAX_SUGGESTIONS = 12

_SWALLOW = (
    re.compile(r"^\s*except\s*:\s*(pass)?\s*$"),
    re.compile(r"^\s*except\s+(Exception|BaseException)(\s+as\s+\w+)?\s*:\s*pass\s*$"),
    re.compile(r"catch\s*(\(\s*\w*\s*\))?\s*\{\s*\}"),
)
_TODO = re.compile(r"\b(TODO|FIXME|HACK|XXX)\b")
_FUNC_PY = re.compile(r"^(\s*)(async\s+def|def)\s+(\w+)")
_FUNC_BRACE = re.compile(
    r"(\bfunction\b[^{;]*\{|=>\s*\{"
    r"|^\s*(public|private|protected|static|async|export|\s)*[\w$<>\[\], ]+\s+[\w$]+\s*\([^;{]*\)"
    r"\s*(:\s*[\w<>\[\]| ]+)?\s*\{)\s*$"
)
_CONTROL = re.compile(r"^\s*(\}\s*)?(if|else|for|while|switch|catch|try|do|with|return|finally)\b")

# Exception type / message → what usually fixes it. First match wins.
_HINTS: tuple[tuple[re.Pattern, str, str], ...] = (
    (
        re.compile(
            r"Cannot read propert|undefined is not|null is not|NoneType|NullPointerException|nil:NilClass", re.I
        ),
        "Valor vacío sin validar",
        "El código usó un valor que venía vacío (null / undefined / None). Valida que exista antes de usarlo "
        "(`?.` en JavaScript, `if x is None` en Python) o define un valor por defecto.",
    ),
    (
        re.compile(r"^KeyError|^IndexError|out of range|index out of|Sequence contains no elements", re.I),
        "Acceso a un elemento que no existe",
        "Se pidió una clave o posición que no estaba. Comprueba el tamaño o usa un acceso seguro "
        "(`dict.get`, `at()`, `FirstOrDefault`) y decide qué hacer cuando falta.",
    ),
    (
        re.compile(
            r"Timeout|timed out|ConnectionReset|ConnectionRefused|ECONNRESET|ECONNREFUSED|could not connect", re.I
        ),
        "Dependencia externa sin protección",
        "Falló la conexión con otro servicio. Define tiempos de espera explícitos, reintentos con espera creciente "
        "y un mensaje claro para el usuario cuando el servicio no responde.",
    ),
    (
        re.compile(r"JSONDecodeError|Unexpected token|Unexpected end of JSON|SyntaxError: JSON", re.I),
        "Respuesta con formato inesperado",
        "Se intentó leer como JSON algo que no lo era (a menudo una página de error). Revisa el código de estado "
        "antes de interpretar la respuesta.",
    ),
    (
        re.compile(r"RecursionError|Maximum call stack|StackOverflow", re.I),
        "Recursión sin límite",
        "Una función se llamó a sí misma sin detenerse. Revisa la condición de salida o cámbiala por un bucle.",
    ),
    (
        re.compile(r"ZeroDivisionError|division by zero|divide by zero", re.I),
        "División entre cero",
        "El divisor llegó en cero. Valida el valor antes de dividir.",
    ),
    (
        re.compile(r"ChunkLoadError|Loading chunk .* failed|Failed to fetch dynamically imported module", re.I),
        "Archivos de una versión anterior",
        "El navegador pidió un archivo de una versión que ya no existe tras un deploy. Recarga la página al "
        "detectar este error y conserva los archivos de la versión anterior durante un tiempo.",
    ),
    (
        re.compile(r"ModuleNotFoundError|ImportError|Cannot find module", re.I),
        "Dependencia faltante",
        "Falta un paquete en el entorno donde corre la app. Revisa el archivo de dependencias y la imagen o build.",
    ),
)


def _suggestion(kind: str, severity: str, title: str, detail: str, frame: dict | None = None, **extra) -> dict:
    out = {"id": kind, "severity": severity, "title": title, "detail": detail, "source": "trace"}
    if frame:
        out["file"] = _file_of(frame)
        if isinstance(frame.get("lineno"), int):
            out["line"] = frame["lineno"]
        if frame.get("function"):
            out["function"] = str(frame["function"])[:120]
    out.update(extra)
    return out


def _file_of(frame: dict) -> str:
    return str(frame.get("filename") or frame.get("abs_path") or frame.get("module") or "?")[:300]


def _frames(data: dict) -> list[dict]:
    """In-app frames of every exception (and of threads when there is no exception), outermost first."""
    frames: list[dict] = []
    values = ((data.get("exception") or {}).get("values") or []) or ((data.get("threads") or {}).get("values") or [])
    for value in values:
        for frame in ((value or {}).get("stacktrace") or {}).get("frames") or []:
            if isinstance(frame, dict):
                frames.append(frame)
    return frames


def _lines_of(frame: dict) -> list[str]:
    lines = list(frame.get("pre_context") or [])
    if isinstance(frame.get("context_line"), str):
        lines.append(frame["context_line"])
    lines += list(frame.get("post_context") or [])
    return [line for line in lines if isinstance(line, str)]


def _is_minified(frame: dict) -> bool:
    line = frame.get("context_line")
    name = _file_of(frame)
    if name.endswith(".min.js"):
        return True
    if isinstance(line, str) and len(line) > 500:
        return True
    return frame.get("lineno") == 1 and isinstance(frame.get("colno"), int) and frame["colno"] > 1000


def suggestions(data: dict, platform: str = "", release: str = "") -> list[dict]:
    """Suggestions for one event payload (`Event.data`). Most useful first."""
    data = data or {}
    all_frames = _frames(data)
    in_app = [f for f in all_frames if f.get("in_app") is not False]
    out: list[dict] = []

    # 1. What the exception itself usually means.
    values = (data.get("exception") or {}).get("values") or []
    last = values[-1] if values else {}
    text = f"{last.get('type') or ''}: {last.get('value') or ''}"
    for pattern, title, detail in _HINTS:
        if pattern.search(text):
            out.append(_suggestion("exception_hint", "warn", title, detail, in_app[-1] if in_app else None))
            break

    # 2. Minified code: nothing else can be judged without source maps.
    minified = [f for f in in_app if _is_minified(f)]
    if minified:
        out.append(
            _suggestion(
                "minified",
                "warn",
                "Código minificado: sube los source maps",
                "El stack trace apunta a código comprimido, así que no se ve la línea real. Sube los source maps "
                "del release con sentry-cli para ver tu código original.",
                minified[-1],
            )
        )
    readable = [f for f in in_app if not _is_minified(f)]

    # 3. Long files (lower bound: the failing line number).
    longest: dict[str, dict] = {}
    for frame in readable:
        lineno = frame.get("lineno")
        if isinstance(lineno, int) and lineno > FILE_MAX_LINES:
            name = _file_of(frame)
            if name not in longest or lineno > longest[name]["lineno"]:
                longest[name] = frame
    for name, frame in sorted(longest.items(), key=lambda kv: -kv[1]["lineno"])[:3]:
        out.append(
            _suggestion(
                "long_file",
                "info",
                "Archivo demasiado largo",
                f"`{name}` tiene al menos {frame['lineno']} líneas (lo recomendado es hasta {FILE_MAX_LINES}). "
                "Los archivos largos son más difíciles de entender y de probar: divídelo en módulos por "
                "responsabilidad.",
                frame,
                lines=frame["lineno"],
                limit=FILE_MAX_LINES,
                exact=False,
            )
        )

    # 4. What the visible lines show.
    seen: set[tuple[str, str]] = set()
    for frame in reversed(readable):
        name = _file_of(frame)
        lines = _lines_of(frame)
        if any(p.search(line) for line in lines for p in _SWALLOW) and ("swallow", name) not in seen:
            seen.add(("swallow", name))
            out.append(
                _suggestion(
                    "swallowed_error",
                    "warn",
                    "Errores silenciados",
                    "Cerca de la falla hay un bloque que atrapa cualquier error y no hace nada con él. Eso esconde "
                    "problemas reales: atrapa solo el error esperado y regístralo.",
                    frame,
                )
            )
        context = frame.get("context_line")
        if isinstance(context, str) and len(context.rstrip()) > LINE_MAX_CHARS and ("line", name) not in seen:
            seen.add(("line", name))
            out.append(
                _suggestion(
                    "long_line",
                    "info",
                    "Línea muy larga",
                    f"La línea que falló tiene {len(context.rstrip())} caracteres "
                    f"(recomendado hasta {LINE_MAX_CHARS}). "
                    "Pártela en pasos con nombre: se lee mejor y el error señala el paso exacto.",
                    frame,
                )
            )
        if any(_TODO.search(line) for line in lines) and ("todo", name) not in seen:
            seen.add(("todo", name))
            out.append(
                _suggestion(
                    "todo",
                    "info",
                    "Pendiente sin resolver junto a la falla",
                    "Hay un comentario TODO / FIXME al lado de la línea que falló. Puede ser justo el caso que "
                    "quedó sin terminar.",
                    frame,
                )
            )

    # 5. Shape of the call chain.
    repeats: dict[tuple[str, str], int] = {}
    for frame in in_app:
        if frame.get("function"):
            key = (_file_of(frame), str(frame["function"]))
            repeats[key] = repeats.get(key, 0) + 1
    recursive = max(repeats.items(), key=lambda kv: kv[1], default=None)
    if recursive and recursive[1] >= RECURSION_REPEATS and not any(s["title"] == "Recursión sin límite" for s in out):
        (name, function), count = recursive
        out.append(
            _suggestion(
                "recursion",
                "warn",
                "Función que se llama a sí misma muchas veces",
                f"`{function}` aparece {count} veces seguidas en la cadena de llamadas. Revisa su condición de salida.",
                None,
                file=name,
                function=function,
            )
        )
    elif len(in_app) >= DEEP_STACK_FRAMES:
        out.append(
            _suggestion(
                "deep_stack",
                "info",
                "Cadena de llamadas muy profunda",
                f"El error pasó por {len(in_app)} funciones de tu código antes de fallar. Tantas capas dificultan "
                "seguir qué ocurrió: evalúa simplificar el recorrido.",
            )
        )

    # 6. Missing context that makes every error harder to fix.
    if not release:
        out.append(
            _suggestion(
                "no_release",
                "info",
                "El evento no dice de qué versión es",
                "Configura `release` en el SDK para saber en qué versión apareció el error, ver los commits "
                "sospechosos y marcarlo como corregido en la siguiente.",
            )
        )
    return out[:MAX_SUGGESTIONS]


# ---------------------------------------------------------------- with the whole file


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip(" \t"))


def _python_function(lines: list[str], lineno: int) -> tuple[str, int, int] | None:
    """(name, first line, last line) of the function that contains `lineno` (1-based)."""
    target = lines[lineno - 1] if 0 < lineno <= len(lines) else ""
    limit = _indent(target) if target.strip() else 10**6
    for i in range(lineno - 1, -1, -1):
        match = _FUNC_PY.match(lines[i])
        if match and (len(match.group(1)) < limit or i == lineno - 1):
            base = len(match.group(1))
            end = i
            for j in range(i + 1, len(lines)):
                if lines[j].strip() and _indent(lines[j]) <= base:
                    break
                if lines[j].strip():
                    end = j
            if end + 1 >= lineno:
                return match.group(3), i + 1, end + 1
            limit = min(limit, base + 1)
    return None


def _brace_function(lines: list[str], lineno: int) -> tuple[str, int, int] | None:
    for i in range(min(lineno, len(lines)) - 1, max(-1, lineno - 400), -1):
        if _CONTROL.match(lines[i]) or not _FUNC_BRACE.search(lines[i]):
            continue
        depth = 0
        for j in range(i, len(lines)):
            depth += lines[j].count("{") - lines[j].count("}")
            if depth <= 0 and j > i:
                if j + 1 >= lineno:
                    name = re.search(r"([\w$]+)\s*(=\s*(async\s*)?\(|\()", lines[i])
                    return (name.group(1) if name else "función"), i + 1, j + 1
                break
    return None


def source_suggestions(text: str, path: str, lineno: int | None) -> list[dict]:
    """Rules over the real file: exact length, and the function around the failing line."""
    lines = text.splitlines()
    out: list[dict] = []
    if len(lines) > FILE_MAX_LINES:
        out.append(
            {
                "id": "long_file",
                "severity": "warn" if len(lines) > FILE_MAX_LINES * 2 else "info",
                "title": "Archivo demasiado largo",
                "detail": f"`{path}` tiene {len(lines)} líneas (lo recomendado es hasta {FILE_MAX_LINES}). "
                "Divídelo en módulos por responsabilidad.",
                "file": path,
                "lines": len(lines),
                "limit": FILE_MAX_LINES,
                "exact": True,
                "source": "repo",
            }
        )
    if not isinstance(lineno, int) or not 0 < lineno <= len(lines):
        return out
    python = path.endswith(".py")
    found = _python_function(lines, lineno) if python else _brace_function(lines, lineno)
    if found:
        name, first, last = found
        length = last - first + 1
        if length > FUNCTION_MAX_LINES:
            out.append(
                {
                    "id": "long_function",
                    "severity": "warn" if length > FUNCTION_MAX_LINES * 2 else "info",
                    "title": "Función demasiado larga",
                    "detail": f"`{name}` ocupa {length} líneas ({first}–{last}); lo recomendado es hasta "
                    f"{FUNCTION_MAX_LINES}. Sepárala en funciones pequeñas con un nombre que diga qué hacen.",
                    "file": path,
                    "line": first,
                    "function": name,
                    "lines": length,
                    "limit": FUNCTION_MAX_LINES,
                    "source": "repo",
                }
            )
        body = lines[first - 1 : lineno]
        if python:
            unit = 4
            depth = max(0, (_indent(lines[lineno - 1].replace("\t", "    ")) - _indent(lines[first - 1])) // unit - 1)
        else:
            depth = max(0, sum(line.count("{") - line.count("}") for line in body) - 1)
        if depth > NESTING_MAX:
            out.append(
                {
                    "id": "deep_nesting",
                    "severity": "info",
                    "title": "Demasiados niveles anidados",
                    "detail": f"La línea que falló está a {depth} niveles de profundidad dentro de `{name}` "
                    f"(recomendado hasta {NESTING_MAX}). Usa retornos tempranos o extrae bloques a funciones.",
                    "file": path,
                    "line": lineno,
                    "function": name,
                    "source": "repo",
                }
            )
    return out
