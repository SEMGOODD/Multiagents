import os
import structlog

log = structlog.get_logger()
CODE_EXTENSIONS = {
    ".py":   "python",
    ".js":   "javascript",
    ".ts":   "typescript",
    ".java": "java",
    ".c":    "c",
    ".cpp":  "cpp",
    ".go":   "go",
    ".rs":   "rust",
    ".rb":   "ruby",
    ".sh":   "bash",
}

TEXT_EXTENSIONS = {".txt", ".md", ".rst", ".csv"}


def read_file(path: str) -> dict:
    """
    Lit un fichier et retourne son contenu + métadonnées.

    Retourne :
    {
        "content":  str,      # contenu textuel complet
        "language": str,      # "python", "pdf", "text", "unknown"
        "filename": str,      # nom du fichier
        "size":     int,      # taille en caractères
        "error":    str|None  # message d'erreur si échec
    }
    """
    if not os.path.exists(path):
        return _error(path, f"Fichier introuvable : {path}")

    filename = os.path.basename(path)
    ext = os.path.splitext(filename)[1].lower()

    log.info("file_reader.read", filename=filename, ext=ext)

    try:
        if ext == ".pdf":
            return _read_pdf(path, filename)

        elif ext in CODE_EXTENSIONS:
            return _read_text(path, filename, language=CODE_EXTENSIONS[ext])

        elif ext in TEXT_EXTENSIONS:
            return _read_text(path, filename, language="text")

        else:
            return _read_text(path, filename, language="unknown")

    except Exception as e:
        return _error(filename, str(e))


def read_content(content: str, language: str = "python") -> dict:
    """
    Variante pour du contenu passé directement en string
    (l'étudiant colle son code au lieu d'uploader un fichier).
    """
    return {
        "content":  content,
        "language": language,
        "filename": "<inline>",
        "size":     len(content),
        "error":    None,
    }


# ── Helpers privés ────────────────────────────────────────────

def _read_text(path: str, filename: str, language: str) -> dict:
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        content = f.read()
    return {
        "content":  content,
        "language": language,
        "filename": filename,
        "size":     len(content),
        "error":    None,
    }


def _read_pdf(path: str, filename: str) -> dict:
    """
    Convertit un PDF en markdown lisible par un LLM.
    pymupdf4llm préserve la structure (titres, tableaux, listes).
    """
    try:
        import pymupdf4llm
        content = pymupdf4llm.to_markdown(path)
    except ImportError:
        import fitz
        doc = fitz.open(path)
        pages = []
        for i, page in enumerate(doc):
            text = page.get_text()
            if text.strip():
                pages.append(f"--- Page {i+1} ---\n{text}")
        content = "\n\n".join(pages)
        doc.close()

    return {
        "content":  content,
        "language": "pdf",
        "filename": filename,
        "size":     len(content),
        "error":    None,
    }


def _error(filename: str, message: str) -> dict:
    log.error("file_reader.error", filename=filename, error=message)
    return {
        "content":  "",
        "language": "unknown",
        "filename": filename,
        "size":     0,
        "error":    message,
    }