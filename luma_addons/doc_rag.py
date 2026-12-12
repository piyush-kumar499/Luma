"""Stage 4 — Light local Document RAG (PDF, TXT, MD, DOCX) for 8 GB RAM."""
import json
import math
import os
import re
import threading
import zlib

_STOP = {"the", "is", "a", "an", "and", "or", "in", "on", "of", "to", "for", "with", "mein", "ka", "ki", "ke", "hai", "hain", "kya", "se", "par"}


def _extract_pdf_text(fpath):
    """Lightweight pure-Python PDF text extractor (handles uncompressed & FlateDecode streams)."""
    with open(fpath, "rb") as f:
        raw = f.read()
    texts = []
    # Check raw uncompressed text operators too
    for m in re.finditer(rb"stream\r?\n(.*?)\r?\nendstream", raw, re.DOTALL):
        chunk = m.group(1)
        try:
            chunk = zlib.decompress(chunk)
        except Exception:
            pass
        # Extract literal strings inside (...) before Tj / TJ
        for tm in re.finditer(rb"\(([^()\\]*(?:\\.[^()\\]*)*)\)", chunk):
            s = tm.group(1).replace(rb"\(", b"(").replace(rb"\)", b")").replace(rb"\\", b"\\")
            try:
                decoded = s.decode("utf-8", errors="ignore")
            except Exception:
                decoded = ""
            if decoded.strip():
                texts.append(decoded)
    # Fallback: UTF-8/latin1 readable text if simple PDF
    joined = " ".join(texts)
    joined = re.sub(r"\s+", " ", joined).strip()
    return joined


def _extract_docx_text(fpath):
    import docx
    doc = docx.Document(fpath)
    return "\n".join(p.text for p in doc.paragraphs if p.text.strip())


def _extract_text(fpath):
    ext = os.path.splitext(fpath)[1].lower()
    try:
        if ext in (".txt", ".md"):
            with open(fpath, "r", encoding="utf-8", errors="ignore") as f:
                return f.read()
        if ext == ".docx":
            return _extract_docx_text(fpath)
        if ext == ".pdf":
            return _extract_pdf_text(fpath)
    except Exception:
        return ""
    return ""


def _tokenize(text):
    return [w for w in re.findall(r"[a-zA-Z0-9\u0900-\u097F]{2,}", text.lower()) if w not in _STOP]


class DocumentRAG:
    def __init__(self, root_dir, log):
        self.docs_dir = os.path.join(root_dir, "documents")
        os.makedirs(self.docs_dir, exist_ok=True)
        self.index_path = os.path.join(self.docs_dir, ".doc_index.json")
        self.log = log
        self._lock = threading.RLock()
        self.data = self._load_index()
        self.reindex_async()

    def _load_index(self):
        if os.path.isfile(self.index_path):
            try:
                with open(self.index_path, "r", encoding="utf-8") as f:
                    d = json.load(f)
                if isinstance(d, dict) and "files" in d and "chunks" in d:
                    return d
            except Exception:
                pass
        return {"files": {}, "chunks": []}

    def _save_index(self):
        try:
            with open(self.index_path, "w", encoding="utf-8") as f:
                json.dump(self.data, f, ensure_ascii=False)
        except Exception:
            pass

    def reindex_async(self):
        threading.Thread(target=self.reindex_changed, daemon=True, name="LumaDocIndex").start()

    def reindex_changed(self):
        with self._lock:
            changed = False
            current_files = {}
            for fname in os.listdir(self.docs_dir):
                if fname.startswith("."):
                    continue
                if os.path.splitext(fname)[1].lower() not in (".pdf", ".txt", ".md", ".docx"):
                    continue
                fpath = os.path.join(self.docs_dir, fname)
                if not os.path.isfile(fpath):
                    continue
                st = os.stat(fpath)
                sig = f"{int(st.st_mtime)}:{st.st_size}"
                current_files[fname] = sig
                if self.data["files"].get(fname) != sig:
                    changed = True
                    # Remove old chunks for this file
                    self.data["chunks"] = [c for c in self.data["chunks"] if c.get("file") != fname]
                    raw = _extract_text(fpath)
                    words = raw.split()
                    step = 220
                    for i in range(0, max(1, len(words)), step):
                        chunk_txt = " ".join(words[i:i + 260]).strip()
                        if len(chunk_txt) >= 15:
                            self.data["chunks"].append({
                                "file": fname,
                                "text": chunk_txt[:1200],
                                "tokens": list(set(_tokenize(chunk_txt))),
                            })
                    self.data["files"][fname] = sig

            # Drop deleted files
            for old_f in list(self.data["files"].keys()):
                if old_f not in current_files:
                    del self.data["files"][old_f]
                    self.data["chunks"] = [c for c in self.data["chunks"] if c.get("file") != old_f]
                    changed = True

            if changed:
                self._save_index()
                self.log.info(f"DocRAG indexed {len(self.data['files'])} files, {len(self.data['chunks'])} chunks")

    def has_docs(self):
        return bool(self.data.get("chunks"))

    def is_doc_query(self, query):
        ql = query.lower()
        if any(k in ql for k in ("document", "documents", "pdf", "notes", "file", "docx", "पढ़", "डॉक्यूमेंट", "नोट्स")):
            return True
        # Also trigger if query tokens strongly match indexed filenames or chunks
        q_toks = set(_tokenize(query))
        if not q_toks or not self.data.get("chunks"):
            return False
        for fname in self.data.get("files", {}):
            if any(t in fname.lower() for t in q_toks if len(t) >= 3):
                return True
        return False

    def _has_mtime_changed(self):
        try:
            for fname in os.listdir(self.docs_dir):
                if fname.startswith("."):
                    continue
                if os.path.splitext(fname)[1].lower() not in (".pdf", ".txt", ".md", ".docx"):
                    continue
                fpath = os.path.join(self.docs_dir, fname)
                if os.path.isfile(fpath):
                    st = os.stat(fpath)
                    if self.data["files"].get(fname) != f"{int(st.st_mtime)}:{st.st_size}":
                        return True
        except Exception:
            pass
        return False

    def search(self, query, top_k=3):
        # Never block search() with synchronous reindex — trigger background reindex if mtime changed
        if self._has_mtime_changed():
            self.reindex_async()
        q_toks = _tokenize(query)
        if not q_toks or not self.data.get("chunks"):
            return []
        N = max(1, len(self.data["chunks"]))
        df = {}
        for ch in self.data["chunks"]:
            for t in ch.get("tokens", []):
                df[t] = df.get(t, 0) + 1
        scored = []
        for ch in self.data["chunks"]:
            c_toks = set(ch.get("tokens", []))
            score = 0.0
            for t in q_toks:
                if t in c_toks:
                    score += math.log((N + 1) / (df.get(t, 1) + 0.5)) + 1.0
            if score > 0:
                scored.append((score, ch["file"], ch["text"]))
        scored.sort(key=lambda x: x[0], reverse=True)
        return scored[:top_k]

    def build_context_snippet(self, query):
        hits = self.search(query, top_k=3)
        if not hits:
            if self.is_doc_query(query):
                return (
                    "\n<documents_context>\n"
                    "No matching information was found in the user's documents folder. "
                    "Tell the user clearly that this answer is not in their documents.\n"
                    "</documents_context>"
                )
            return ""
        lines = [f"[File: {fname}] {txt[:420]}" for _, fname, txt in hits]
        return (
            "\n<documents_context>\n"
            "Answer using ONLY these relevant excerpts from the user's documents, cite the exact file name, "
            "and say clearly if the answer is not in these documents:\n"
            + "\n".join(lines)
            + "\n</documents_context>"
        )
