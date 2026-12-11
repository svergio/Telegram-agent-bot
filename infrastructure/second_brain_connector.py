from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import posixpath
import re
import sqlite3
import ssl
import struct
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable

from infrastructure import note_draft_repo

log = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parent.parent
_SSL_INSECURE = ssl._create_unverified_context()

EMBED_IMAGE_RE = re.compile(r"!\[\[([^\]|]+)(?:\|[^\]]*)?\]\]")
DEFAULT_CHUNK_CHARS = 3200
DEFAULT_OVERLAP_CHARS = 400
DEFAULT_K = 8
_EMBED_DIM = 384

_ST_MODEL = None
_ST_NAME: str | None = None


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def vault_root() -> Path:
    try:
        from config import second_brain_vault_path

        configured = second_brain_vault_path()
        if configured is not None:
            return configured
    except Exception:
        pass
    raw = _env("SECOND_BRAIN_VAULT") or _env("OBSIDIAN_VAULT_PATH")
    if raw:
        return Path(raw).expanduser().resolve()
    raise RuntimeError(
        "SECOND_BRAIN_VAULT / OBSIDIAN_VAULT_PATH not set "
        "(or config/paths.json second_brain_vault)"
    )


def vault_rag_db_path() -> Path:
    try:
        from config import vault_rag_db_path_cfg

        configured = vault_rag_db_path_cfg()
        if configured is not None:
            return configured
    except Exception:
        pass
    raw = _env("VAULT_RAG_DB")
    if raw:
        return Path(raw).expanduser().resolve()
    raise RuntimeError("VAULT_RAG_DB not set (or config/paths.json vault_rag_db)")


def obsidian_plugin_data_path() -> Path:
    return vault_root() / ".obsidian/plugins/obsidian-local-rest-api/data.json"


def obsidian_api_key() -> str:
    key = _env("OBSIDIAN_API_KEY")
    if key:
        return key
    plugin = obsidian_plugin_data_path()
    if plugin.is_file():
        try:
            data = json.loads(plugin.read_text(encoding="utf-8"))
            return str(data.get("apiKey") or "").strip()
        except Exception:
            return ""
    return ""


def obsidian_bases() -> list[str]:
    override = _env("OBSIDIAN_BASE_URL")
    if override:
        return [override.rstrip("/")]
    host = _env("OBSIDIAN_HOST", "127.0.0.1")
    ports = [
        (_env("OBSIDIAN_PROTOCOL", "https"), _env("OBSIDIAN_PORT", "27124")),
        ("http", _env("OBSIDIAN_PORT_FALLBACK", "27123")),
    ]
    seen: set[str] = set()
    bases: list[str] = []
    for proto, port in ports:
        if not port:
            continue
        b = f"{proto}://{host}:{port}".rstrip("/")
        if b not in seen:
            seen.add(b)
            bases.append(b)
    return bases or ["https://127.0.0.1:27124", "http://127.0.0.1:27123"]


def vault_url_path(rel_path: str, *, trailing_slash: bool = False) -> str:
    norm = rel_path.replace("\\", "/").lstrip("/")
    parts = [p for p in norm.split("/") if p]
    encoded = "/".join(urllib.parse.quote(p, safe="") for p in parts)
    if trailing_slash and encoded and not encoded.endswith("/"):
        encoded += "/"
    return encoded


def normalize_vault_rel(rel_path: str) -> str:
    raw = (rel_path or "").replace("\\", "/").strip()
    while raw.startswith("./"):
        raw = raw[2:]
    norm = posixpath.normpath(raw.lstrip("/"))
    if norm in {".", ""}:
        return ""
    return norm.lstrip("/")


def is_protected_vault_rel(rel_path: str) -> bool:
    norm = normalize_vault_rel(rel_path)
    if not norm:
        return False
    parts = Path(norm).parts
    if ".." in parts:
        return True
    if parts and parts[0] == ".obsidian":
        return True
    if norm == "Важно" or norm.startswith("Важно/") or f"/Важно/" in f"/{norm}/":
        return True
    if norm == "Экспорты" or norm.startswith("Экспорты/"):
        return True
    if norm.startswith("Raw/скрины/"):
        return True
    if "/_machine/" in f"/{norm}/" or norm.startswith("_machine/"):
        return True
    return False


def assert_obsidian_readable(rel_path: str) -> None:
    norm = normalize_vault_rel(rel_path)
    if ".." in Path(norm).parts:
        raise PermissionError(f"path traversal blocked: {rel_path}")
    if is_protected_vault_rel(norm):
        raise PermissionError(f"Reads from protected vault paths are forbidden: {rel_path}")


def assert_obsidian_writable(rel_path: str) -> None:
    if is_protected_vault_rel(rel_path):
        raise PermissionError(f"Writes to protected vault paths are forbidden: {rel_path}")


def parse_embedded_images(markdown: str, vault: Path | None = None) -> list[str]:
    vault = (vault or vault_root()).resolve()
    refs = EMBED_IMAGE_RE.findall(markdown or "")
    paths: list[str] = []
    seen: set[str] = set()
    for ref in refs:
        rel = ref.strip().replace("\\", "/").lstrip("/")
        if not rel:
            continue
        if not rel.lower().endswith((".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".bmp")):
            continue
        target = (vault / rel).resolve()
        try:
            if vault not in target.parents and target != vault:
                continue
        except Exception:
            continue
        if not target.is_file():
            continue
        key = target.as_posix()
        if key in seen:
            continue
        seen.add(key)
        paths.append(key)
    return paths


def _sha1_text(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8")).hexdigest()


def _pack_vector(vec: list[float]) -> bytes:
    return struct.pack(f"<{len(vec)}f", *[float(x) for x in vec])


def _unpack_vector(blob: bytes) -> list[float]:
    n = len(blob) // 4
    return list(struct.unpack(f"<{n}f", blob))


def _cosine(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = na = nb = 0.0
    for x, y in zip(a, b):
        dot += x * y
        na += x * x
        nb += y * y
    if na <= 0 or nb <= 0:
        return 0.0
    return dot / (math.sqrt(na) * math.sqrt(nb))


def _mock_embed(texts: list[str]) -> list[list[float]]:
    out: list[list[float]] = []
    for t in texts:
        h = hashlib.sha256(t.encode("utf-8")).digest()
        vec = [((h[i % len(h)] / 255.0) - 0.5) for i in range(_EMBED_DIM)]
        norm = math.sqrt(sum(x * x for x in vec)) or 1.0
        out.append([x / norm for x in vec])
    return out


def _load_st(model_name: str):
    global _ST_MODEL, _ST_NAME
    if _ST_MODEL is not None and _ST_NAME == model_name:
        return _ST_MODEL
    from sentence_transformers import SentenceTransformer

    _ST_MODEL = SentenceTransformer(model_name)
    _ST_NAME = model_name
    return _ST_MODEL


def embed_texts(texts: list[str], *, model_name: str | None = None) -> tuple[list[list[float]], str]:
    if not texts:
        return [], model_name or "sentence-transformers/all-MiniLM-L6-v2"
    name = model_name or _env("VAULT_RAG_EMBED_MODEL", "sentence-transformers/all-MiniLM-L6-v2")
    backend = (_env("VAULT_RAG_EMBED_BACKEND") or "auto").lower()
    if backend == "mock":
        return _mock_embed(texts), f"mock:{name}"
    if backend in ("st", "auto"):
        try:
            st_name = name if "/" in name else "sentence-transformers/all-MiniLM-L6-v2"
            model = _load_st(st_name)
            vecs = model.encode(texts, normalize_embeddings=True, show_progress_bar=False)
            return [[float(x) for x in row] for row in vecs], f"st:{st_name}"
        except Exception as exc:
            if backend == "st":
                raise
            log.warning("vault-rag st embed failed: %s", exc)
    return _mock_embed(texts), f"mock-fallback:{name}"


def connect_vault_rag(db: Path | None = None) -> sqlite3.Connection:
    path = db or vault_rag_db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    _ensure_vault_rag_schema(conn)
    return conn


def _ensure_vault_rag_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS meta (
          key TEXT PRIMARY KEY,
          value TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS documents (
          path TEXT PRIMARY KEY,
          sha1 TEXT NOT NULL,
          mtime REAL NOT NULL,
          updated_at REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS chunks (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          path TEXT NOT NULL,
          chunk_index INTEGER NOT NULL,
          heading TEXT NOT NULL DEFAULT '',
          text TEXT NOT NULL,
          sha1 TEXT NOT NULL,
          UNIQUE(path, chunk_index)
        );
        CREATE TABLE IF NOT EXISTS embeddings (
          chunk_id INTEGER PRIMARY KEY,
          dim INTEGER NOT NULL,
          vector BLOB NOT NULL,
          model TEXT NOT NULL,
          FOREIGN KEY(chunk_id) REFERENCES chunks(id) ON DELETE CASCADE
        );
        CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
          text,
          path UNINDEXED,
          heading UNINDEXED,
          content='chunks',
          content_rowid='id'
        );
        CREATE TRIGGER IF NOT EXISTS chunks_ai AFTER INSERT ON chunks BEGIN
          INSERT INTO chunks_fts(rowid, text, path, heading)
          VALUES (new.id, new.text, new.path, new.heading);
        END;
        CREATE TRIGGER IF NOT EXISTS chunks_ad AFTER DELETE ON chunks BEGIN
          INSERT INTO chunks_fts(chunks_fts, rowid, text, path, heading)
          VALUES ('delete', old.id, old.text, old.path, old.heading);
        END;
        CREATE TRIGGER IF NOT EXISTS chunks_au AFTER UPDATE ON chunks BEGIN
          INSERT INTO chunks_fts(chunks_fts, rowid, text, path, heading)
          VALUES ('delete', old.id, old.text, old.path, old.heading);
          INSERT INTO chunks_fts(rowid, text, path, heading)
          VALUES (new.id, new.text, new.path, new.heading);
        END;
        """
    )
    conn.commit()


def chunk_markdown(text: str, *, chunk_chars: int = DEFAULT_CHUNK_CHARS, overlap: int = DEFAULT_OVERLAP_CHARS) -> list[dict[str, str]]:
    text = text.replace("\r\n", "\n")
    if not text.strip():
        return []
    parts = re.split(r"(?m)^(#{1,6}\s+.+)$", text)
    sections: list[tuple[str, str]] = []
    heading = ""
    buf: list[str] = []
    for i, part in enumerate(parts):
        if i % 2 == 1:
            if buf:
                sections.append((heading, "\n".join(buf).strip()))
                buf = []
            heading = part.strip().lstrip("#").strip()
        elif part.strip():
            buf.append(part.strip())
    if buf:
        sections.append((heading, "\n".join(buf).strip()))
    if not sections:
        sections = [("", text.strip())]
    out: list[dict[str, str]] = []
    for heading, body in sections:
        if not body:
            continue
        if len(body) <= chunk_chars:
            out.append({"heading": heading, "text": body})
            continue
        start = 0
        while start < len(body):
            end = min(len(body), start + chunk_chars)
            if end < len(body):
                cut = body.rfind("\n\n", start, end)
                if cut > start + chunk_chars // 3:
                    end = cut
            piece = body[start:end].strip()
            if piece:
                out.append({"heading": heading, "text": piece})
            if end >= len(body):
                break
            start = max(end - overlap, start + 1)
    return out


def _delete_path_chunks(conn: sqlite3.Connection, path: str) -> None:
    rows = conn.execute("SELECT id FROM chunks WHERE path = ?", (path,)).fetchall()
    ids = [int(r["id"]) for r in rows]
    if ids:
        conn.executemany("DELETE FROM embeddings WHERE chunk_id = ?", [(i,) for i in ids])
        conn.execute("DELETE FROM chunks WHERE path = ?", (path,))


def vault_rag_upsert_file(
    vault: Path,
    rel_path: str,
    *,
    force: bool = True,
    db: Path | None = None,
) -> dict[str, Any]:
    vault = vault.resolve()
    local = (vault / rel_path).resolve()
    if not local.is_file():
        return {"path": rel_path, "status": "missing"}
    text = local.read_text(encoding="utf-8", errors="replace")
    sha = _sha1_text(text)
    mtime = local.stat().st_mtime
    conn = connect_vault_rag(db)
    try:
        prev = conn.execute("SELECT sha1 FROM documents WHERE path = ?", (rel_path,)).fetchone()
        if prev and prev["sha1"] == sha and not force:
            return {"path": rel_path, "status": "skipped", "chunks": 0}
        chunks = chunk_markdown(text)
        _delete_path_chunks(conn, rel_path)
        if not chunks:
            conn.execute(
                "INSERT OR REPLACE INTO documents(path, sha1, mtime, updated_at) VALUES (?,?,?,?)",
                (rel_path, sha, mtime, time.time()),
            )
            conn.commit()
            return {"path": rel_path, "status": "empty", "chunks": 0}
        vectors, model_used = embed_texts([c["text"] for c in chunks])
        chunk_ids: list[int] = []
        for i, ch in enumerate(chunks):
            cur = conn.execute(
                "INSERT INTO chunks(path, chunk_index, heading, text, sha1) VALUES (?,?,?,?,?)",
                (rel_path, i, ch.get("heading") or "", ch["text"], _sha1_text(ch["text"])),
            )
            chunk_ids.append(int(cur.lastrowid))
        for cid, vec in zip(chunk_ids, vectors):
            conn.execute(
                "INSERT OR REPLACE INTO embeddings(chunk_id, dim, vector, model) VALUES (?,?,?,?)",
                (cid, len(vec), _pack_vector(vec), model_used),
            )
        conn.execute(
            "INSERT OR REPLACE INTO documents(path, sha1, mtime, updated_at) VALUES (?,?,?,?)",
            (rel_path, sha, mtime, time.time()),
        )
        conn.commit()
        return {"path": rel_path, "status": "indexed", "chunks": len(chunks), "model": model_used}
    finally:
        conn.close()


def _fts_query(query: str) -> str:
    tokens = re.findall(r"[\w\u0400-\u04FF]+", query, flags=re.UNICODE)
    tokens = [t for t in tokens if len(t) > 1][:12]
    if not tokens:
        return '""'
    return " OR ".join(f'"{t}"' for t in tokens)


def _rrf(rank_lists: list[list[int]], k: int = 60) -> dict[int, float]:
    scores: dict[int, float] = {}
    for ranks in rank_lists:
        for i, cid in enumerate(ranks):
            scores[cid] = scores.get(cid, 0.0) + 1.0 / (k + i + 1)
    return scores


def _vec_search_bruteforce(conn: sqlite3.Connection, q_vec: list[float], limit: int) -> list[int]:
    emb_rows = conn.execute("SELECT chunk_id, vector FROM embeddings").fetchall()
    scored: list[tuple[float, int]] = []
    for row in emb_rows:
        vec = _unpack_vector(row["vector"])
        scored.append((_cosine(q_vec, vec), int(row["chunk_id"])))
    scored.sort(key=lambda t: t[0], reverse=True)
    return [cid for score, cid in scored[:limit] if score > 0.15]


def vault_rag_search(query: str, *, k: int = DEFAULT_K, db: Path | None = None) -> list[dict[str, Any]]:
    q = (query or "").strip()
    if not q:
        return []
    k = max(1, min(int(k or DEFAULT_K), 20))
    conn = connect_vault_rag(db)
    try:
        fts_ids: list[int] = []
        try:
            rows = conn.execute(
                """
                SELECT rowid AS id FROM chunks_fts
                WHERE chunks_fts MATCH ?
                ORDER BY rank
                LIMIT ?
                """,
                (_fts_query(q), k * 3),
            ).fetchall()
            fts_ids = [int(r["id"]) for r in rows]
        except sqlite3.OperationalError:
            fts_ids = []

        vec_ids: list[int] = []
        fused: dict[int, float] = {}
        try:
            q_vecs, _model = embed_texts([q])
            vec_ids = _vec_search_bruteforce(conn, q_vecs[0], k * 3)
            fused = _rrf([fts_ids, vec_ids])
        except Exception as exc:
            log.warning("vault-rag query embed failed: %s", exc)
            fused = _rrf([fts_ids])

        if not fused:
            ordered_ids = fts_ids or vec_ids
        else:
            ordered_ids = [cid for cid, _ in sorted(fused.items(), key=lambda kv: kv[1], reverse=True)]

        results: list[dict[str, Any]] = []
        for cid in ordered_ids[:k]:
            row = conn.execute(
                "SELECT c.id, c.path, c.heading, c.text, c.chunk_index FROM chunks c WHERE c.id = ?",
                (cid,),
            ).fetchone()
            if not row:
                continue
            src = []
            if cid in fts_ids:
                src.append("fts")
            if cid in vec_ids:
                src.append("vec")
            snippet = row["text"]
            if len(snippet) > 500:
                snippet = snippet[:500].rstrip() + "…"
            results.append(
                {
                    "path": row["path"],
                    "heading": row["heading"] or "",
                    "chunk_index": int(row["chunk_index"]),
                    "snippet": snippet,
                    "score": round(float(fused.get(cid, 0.0)), 6),
                    "source": "+".join(src) if src else "unknown",
                }
            )
        return results
    finally:
        conn.close()


def format_vault_rag_hits(hits: list[dict[str, Any]]) -> str:
    if not hits:
        return "(vault_rag: no hits)"
    lines = [f"vault_rag hits={len(hits)}"]
    for i, h in enumerate(hits, 1):
        heading = f" · {h['heading']}" if h.get("heading") else ""
        lines.append(
            f"{i}. `{h['path']}`{heading} [{h.get('source')}|score={h.get('score')}]\n{h.get('snippet', '')}"
        )
    return "\n\n".join(lines)


def vault_grep(pattern: str, path: str = "", max_hits: int = 40, vault: Path | None = None) -> str:
    pat = (pattern or "").strip()
    if not pat:
        raise ValueError("pattern required")
    max_hits = max(1, min(int(max_hits or 40), 120))
    vault = (vault or vault_root()).resolve()
    rel_root = normalize_vault_rel(path)
    if rel_root:
        assert_obsidian_readable(rel_root)
    root = (vault / rel_root).resolve() if rel_root else vault
    if vault not in root.parents and root != vault:
        raise PermissionError(f"path outside vault: {path}")
    if not root.exists():
        return "(no matches: path missing)"
    try:
        rx = re.compile(pat, re.IGNORECASE)
    except re.error as exc:
        raise ValueError(f"invalid regex: {exc}") from exc
    rows: list[str] = []
    files = root.rglob("*.md") if root.is_dir() else [root]
    for md in files:
        if not md.is_file():
            continue
        try:
            rel = md.relative_to(vault).as_posix()
        except ValueError:
            continue
        if is_protected_vault_rel(rel):
            continue
        try:
            text = md.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for i, line in enumerate(text.splitlines(), 1):
            if rx.search(line):
                rows.append(f"{rel}:{i}:{line.strip()[:240]}")
                if len(rows) >= max_hits:
                    return "\n".join(rows)
    return "\n".join(rows) if rows else "(no matches)"


RequestFn = Callable[..., tuple[int, str]]


def default_obsidian_request(
    method: str,
    path: str,
    *,
    body: bytes | None = None,
    content_type: str | None = None,
    accept: str = "application/json",
    timeout: int = 30,
    bases: list[str] | None = None,
) -> tuple[int, str]:
    key = obsidian_api_key()
    if not key:
        raise RuntimeError("OBSIDIAN_API_KEY missing (and plugin data.json unavailable)")
    last_err: Exception | None = None
    for base in bases or obsidian_bases():
        url = f"{base}{path}"
        headers: dict[str, str] = {"Authorization": f"Bearer {key}", "Accept": accept}
        if body is not None:
            headers["Content-Type"] = content_type or "text/markdown"
        req = urllib.request.Request(url, data=body, headers=headers, method=method.upper())
        try:
            with urllib.request.urlopen(req, context=_SSL_INSECURE, timeout=timeout) as resp:
                return resp.status, resp.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:800]
            last_err = RuntimeError(f"Obsidian HTTP {exc.code}: {detail or exc.reason}")
            if exc.code in (401, 403, 404):
                raise last_err from exc
        except Exception as exc:
            last_err = exc
            continue
    if last_err:
        raise RuntimeError(str(last_err))
    raise RuntimeError("Obsidian request failed")


class SecondBrainConnector:
    def __init__(
        self,
        vault: Path | None = None,
        vault_rag_db: Path | None = None,
        request_fn: RequestFn | None = None,
        drafts_dir: Path | None = None,
    ) -> None:
        self.vault = (vault or vault_root()).resolve()
        self.vault_rag_db = vault_rag_db or vault_rag_db_path()
        self._request = request_fn or default_obsidian_request
        self.drafts_dir = drafts_dir

    def _vault_fs_path(self, rel: str) -> Path:
        norm = rel.replace("\\", "/").lstrip("/")
        target = (self.vault / norm).resolve()
        if self.vault not in target.parents and target != self.vault:
            raise PermissionError(f"path outside vault: {rel}")
        return target

    def obsidian_get(self, rel_path: str, *, max_chars: int = 12000) -> tuple[int, str]:
        rel = normalize_vault_rel(rel_path)
        if not rel:
            raise ValueError("path is required")
        assert_obsidian_readable(rel)
        try:
            status, body = self._request(
                "GET",
                f"/vault/{vault_url_path(rel)}",
                accept="text/markdown",
                timeout=5,
            )
            return status, body[:max_chars]
        except PermissionError:
            raise
        except Exception:
            target = self._vault_fs_path(rel)
            if not target.is_file():
                return 404, f"Not found: {rel}"
            return 200, target.read_text(encoding="utf-8", errors="replace")[:max_chars]

    def obsidian_list(self, rel_path: str = "") -> tuple[int, str]:
        rel = normalize_vault_rel(rel_path)
        if rel:
            assert_obsidian_readable(rel)
        try:
            encoded = vault_url_path(rel, trailing_slash=bool(rel))
            if rel and not rel.endswith("/"):
                encoded = vault_url_path(rel, trailing_slash=True)
            return self._request("GET", f"/vault/{encoded}", accept="application/json", timeout=5)
        except PermissionError:
            raise
        except Exception:
            target = self._vault_fs_path(rel) if rel else self.vault
            if not target.is_dir():
                return 404, "[]"
            files = [
                f"{p.name}/" if p.is_dir() else p.name
                for p in sorted(target.iterdir())
                if not p.name.startswith(".") and not is_protected_vault_rel(f"{rel}/{p.name}" if rel else p.name)
            ]
            return 200, json.dumps({"files": files[:250]}, ensure_ascii=False)

    def obsidian_search(self, query: str, max_results: int = 10) -> tuple[int, str]:
        max_results = max(1, min(int(max_results or 10), 20))
        try:
            params = urllib.parse.urlencode(
                {"query": query, "maxResults": max_results, "contextLength": 120, "maxMatchesPerFile": 5}
            )
            status, body = self._request(
                "POST",
                f"/search/simple/?{params}",
                body=b"",
                content_type="text/plain",
                timeout=6,
            )
            try:
                payload = json.loads(body)
            except Exception:
                return status, body
            if isinstance(payload, list):
                filtered = [
                    item
                    for item in payload
                    if isinstance(item, dict)
                    and not is_protected_vault_rel(str(item.get("filename") or item.get("path") or ""))
                ]
                return status, json.dumps(filtered[:max_results], ensure_ascii=False)
            return status, body
        except Exception:
            q_low = (query or "").strip().casefold()
            hits: list[dict[str, str]] = []
            if q_low:
                for md in self.vault.rglob("*.md"):
                    rel = md.relative_to(self.vault).as_posix()
                    if is_protected_vault_rel(rel):
                        continue
                    try:
                        txt = md.read_text(encoding="utf-8", errors="replace")
                    except OSError:
                        continue
                    if q_low in rel.casefold() or q_low in txt.casefold():
                        hits.append({"filename": rel})
                        if len(hits) >= max_results:
                            break
            return 200, json.dumps(hits, ensure_ascii=False)

    def put_note(self, rel_path: str, content: str) -> tuple[int, str]:
        rel = rel_path.strip().lstrip("/")
        assert_obsidian_writable(rel)
        try:
            status, body = self._request(
                "PUT",
                f"/vault/{vault_url_path(rel)}",
                body=content.encode("utf-8"),
                content_type="text/markdown",
                accept="application/json",
                timeout=6,
            )
        except Exception:
            target = self._vault_fs_path(rel)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
            status, body = 204, "fs-fallback"
        if 200 <= int(status) < 300:
            try:
                vault_rag_upsert_file(self.vault, rel, force=True, db=self.vault_rag_db)
            except Exception as exc:
                log.warning("vault-rag upsert after write failed: %s", exc)
        return status, body

    def commit_note_draft(self, draft_id: str) -> dict[str, Any]:
        draft = note_draft_repo.load_draft(draft_id, self.drafts_dir)
        if draft is None:
            return {"ok": False, "error": "draft_not_found", "draft_id": draft_id}
        if draft.status != "pending":
            return {"ok": False, "error": f"draft_status_{draft.status}", "draft_id": draft_id}
        if not draft.rel_path:
            return {"ok": False, "error": "rel_path_missing", "draft_id": draft_id}
        markdown = note_draft_repo.build_obsidian_markdown(draft)
        try:
            status, _body = self.put_note(draft.rel_path, markdown)
        except PermissionError as exc:
            return {"ok": False, "error": str(exc), "draft_id": draft_id}
        if not (200 <= int(status) < 300):
            return {"ok": False, "error": f"http_{status}", "draft_id": draft_id}
        note_draft_repo.mark_status(draft_id, "committed", self.drafts_dir)
        images = parse_embedded_images(markdown, self.vault)
        return {
            "ok": True,
            "draft_id": draft_id,
            "path": draft.rel_path,
            "status": status,
            "image_paths": images,
        }


_default_connector: SecondBrainConnector | None = None


def get_connector() -> SecondBrainConnector:
    global _default_connector
    if _default_connector is None:
        _default_connector = SecondBrainConnector()
    return _default_connector