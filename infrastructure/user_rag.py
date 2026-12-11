from __future__ import annotations

import hashlib
import logging
import math
import os
import re
import sqlite3
import struct
import time
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB = PROJECT_ROOT / "data" / "user_memory_rag.db"
SCHEMA_VERSION = 1
DEFAULT_K = 6
EMBED_MODEL = "sentence-transformers/all-MiniLM-L6-v2"
EMBED_DIM = 384
DEFAULT_CHUNK_CHARS = 2400
DEFAULT_OVERLAP = 300

_ST_MODEL = None
_ST_NAME: str | None = None


def db_path() -> Path:
    raw = (os.getenv("USER_MEMORY_RAG_DB") or "").strip()
    if raw:
        return Path(raw).expanduser().resolve()
    return DEFAULT_DB.resolve()


def _use_postgres() -> bool:
    if (os.getenv("USER_MEMORY_RAG_DB") or "").strip():
        return False
    try:
        from infrastructure.postgres_db import postgres_enabled

        return postgres_enabled()
    except Exception:
        return False


def _sha1(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8")).hexdigest()


def connect(path: Path | None = None) -> sqlite3.Connection:
    if path is None and _use_postgres():
        raise RuntimeError("user_rag.connect() is SQLite-only; Postgres path is active")
    db = path or db_path()
    db.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    _ensure_schema(conn)
    return conn


def _ensure_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS meta (
          key TEXT PRIMARY KEY,
          value TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS user_docs (
          user_id TEXT NOT NULL,
          doc_key TEXT NOT NULL,
          kind TEXT NOT NULL DEFAULT 'chat',
          sha1 TEXT NOT NULL,
          updated_at REAL NOT NULL,
          PRIMARY KEY (user_id, doc_key)
        );
        CREATE TABLE IF NOT EXISTS user_chunks (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          user_id TEXT NOT NULL,
          doc_key TEXT NOT NULL,
          kind TEXT NOT NULL DEFAULT 'chat',
          chunk_index INTEGER NOT NULL,
          text TEXT NOT NULL,
          sha1 TEXT NOT NULL,
          UNIQUE(user_id, doc_key, chunk_index)
        );
        CREATE TABLE IF NOT EXISTS user_vec (
          chunk_id INTEGER PRIMARY KEY,
          dim INTEGER NOT NULL,
          vector BLOB NOT NULL,
          model TEXT NOT NULL,
          FOREIGN KEY(chunk_id) REFERENCES user_chunks(id) ON DELETE CASCADE
        );
        CREATE VIRTUAL TABLE IF NOT EXISTS user_fts USING fts5(
          text,
          user_id UNINDEXED,
          doc_key UNINDEXED,
          kind UNINDEXED,
          content='user_chunks',
          content_rowid='id',
          tokenize='unicode61'
        );
        CREATE TRIGGER IF NOT EXISTS user_chunks_ai AFTER INSERT ON user_chunks BEGIN
          INSERT INTO user_fts(rowid, text, user_id, doc_key, kind)
          VALUES (new.id, new.text, new.user_id, new.doc_key, new.kind);
        END;
        CREATE TRIGGER IF NOT EXISTS user_chunks_ad AFTER DELETE ON user_chunks BEGIN
          INSERT INTO user_fts(user_fts, rowid, text, user_id, doc_key, kind)
          VALUES ('delete', old.id, old.text, old.user_id, old.doc_key, old.kind);
        END;
        CREATE TRIGGER IF NOT EXISTS user_chunks_au AFTER UPDATE ON user_chunks BEGIN
          INSERT INTO user_fts(user_fts, rowid, text, user_id, doc_key, kind)
          VALUES ('delete', old.id, old.text, old.user_id, old.doc_key, old.kind);
          INSERT INTO user_fts(rowid, text, user_id, doc_key, kind)
          VALUES (new.id, new.text, new.user_id, new.doc_key, new.kind);
        END;
        """
    )
    conn.execute(
        "INSERT OR REPLACE INTO meta(key, value) VALUES ('schema_version', ?)",
        (str(SCHEMA_VERSION),),
    )
    conn.commit()


def _chunk_text(text: str, *, chunk_chars: int = DEFAULT_CHUNK_CHARS, overlap: int = DEFAULT_OVERLAP) -> list[str]:
    text = (text or "").replace("\r\n", "\n").strip()
    if not text:
        return []
    if len(text) <= chunk_chars:
        return [text]
    parts: list[str] = []
    start = 0
    while start < len(text):
        end = min(len(text), start + chunk_chars)
        if end < len(text):
            cut = text.rfind("\n\n", start, end)
            if cut > start + chunk_chars // 3:
                end = cut
        piece = text[start:end].strip()
        if piece:
            parts.append(piece)
        if end >= len(text):
            break
        start = max(end - overlap, start + 1)
    return parts


def _pack_vector(vec: list[float]) -> bytes:
    return struct.pack(f"<{len(vec)}f", *vec)


def _unpack_vector(blob: bytes) -> list[float]:
    n = len(blob) // 4
    return list(struct.unpack(f"<{n}f", blob))


def _cosine(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = 0.0
    na = 0.0
    nb = 0.0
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
        vec = []
        for i in range(0, min(len(h), EMBED_DIM // 2), 2):
            vec.append((h[i] - 128) / 128.0)
        while len(vec) < EMBED_DIM:
            vec.append(0.0)
        vec = vec[:EMBED_DIM]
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


def embed_backend() -> str:
    return (os.getenv("USER_RAG_EMBED_BACKEND") or "auto").strip().lower()


def embed_texts(texts: list[str], *, model_name: str | None = None) -> tuple[list[list[float]], str]:
    if not texts:
        return [], model_name or EMBED_MODEL
    name = model_name or EMBED_MODEL
    backend = embed_backend()
    if backend == "mock":
        return _mock_embed(texts), f"mock:{name}"
    if backend in ("st", "auto"):
        try:
            model = _load_st(name)
            vecs = model.encode(texts, normalize_embeddings=True, show_progress_bar=False)
            return [[float(x) for x in row] for row in vecs], f"st:{name}"
        except Exception as exc:
            log.warning("user_rag st embed failed: %s", exc)
            if backend == "st":
                raise
    return _mock_embed(texts), f"mock-fallback:{name}"


def _delete_doc_chunks(conn: sqlite3.Connection, user_id: str, doc_key: str) -> None:
    rows = conn.execute(
        "SELECT id FROM user_chunks WHERE user_id = ? AND doc_key = ?",
        (user_id, doc_key),
    ).fetchall()
    ids = [int(r["id"]) for r in rows]
    if ids:
        conn.executemany("DELETE FROM user_vec WHERE chunk_id = ?", [(i,) for i in ids])
        conn.execute("DELETE FROM user_chunks WHERE user_id = ? AND doc_key = ?", (user_id, doc_key))


def _upsert_document_pg(
    user_id: int | str,
    doc_key: str,
    text: str,
    *,
    kind: str = "chat",
    force: bool = False,
) -> dict[str, Any]:
    from infrastructure.postgres_db import db_cursor

    uid_i = int(user_id)
    uid = str(uid_i)
    body = (text or "").strip()
    sha = _sha1(body)
    with db_cursor(user_id=uid_i) as cur:
        cur.execute(
            "SELECT sha1 FROM user_docs WHERE user_id = %s AND doc_key = %s",
            (uid_i, doc_key),
        )
        prev = cur.fetchone()
        if prev and prev[0] == sha and not force:
            return {"user_id": uid, "doc_key": doc_key, "status": "skipped", "chunks": 0}
        cur.execute(
            "SELECT id FROM user_chunks WHERE user_id = %s AND doc_key = %s",
            (uid_i, doc_key),
        )
        old_ids = [int(r[0]) for r in cur.fetchall()]
        if old_ids:
            cur.execute(
                "DELETE FROM user_vec WHERE chunk_id = ANY(%s)",
                (old_ids,),
            )
            cur.execute(
                "DELETE FROM user_chunks WHERE user_id = %s AND doc_key = %s",
                (uid_i, doc_key),
            )
        chunks = _chunk_text(body)
        if not chunks:
            cur.execute(
                """
                INSERT INTO user_docs(user_id, doc_key, kind, sha1, updated_at)
                VALUES (%s,%s,%s,%s,%s)
                ON CONFLICT (user_id, doc_key) DO UPDATE SET
                  kind = EXCLUDED.kind, sha1 = EXCLUDED.sha1, updated_at = EXCLUDED.updated_at
                """,
                (uid_i, doc_key, kind, sha, time.time()),
            )
            return {"user_id": uid, "doc_key": doc_key, "status": "empty", "chunks": 0}
        vectors, model_used = embed_texts(chunks)
        chunk_ids: list[int] = []
        for i, piece in enumerate(chunks):
            cur.execute(
                """
                INSERT INTO user_chunks(user_id, doc_key, kind, chunk_index, text, sha1)
                VALUES (%s,%s,%s,%s,%s,%s)
                RETURNING id
                """,
                (uid_i, doc_key, kind, i, piece, _sha1(piece)),
            )
            chunk_ids.append(int(cur.fetchone()[0]))
        for cid, vec in zip(chunk_ids, vectors):
            cur.execute(
                """
                INSERT INTO user_vec(chunk_id, user_id, dim, vector, model)
                VALUES (%s,%s,%s,%s,%s)
                ON CONFLICT (chunk_id) DO UPDATE SET
                  dim = EXCLUDED.dim, vector = EXCLUDED.vector, model = EXCLUDED.model
                """,
                (cid, uid_i, len(vec), _pack_vector(vec), model_used),
            )
        cur.execute(
            """
            INSERT INTO user_docs(user_id, doc_key, kind, sha1, updated_at)
            VALUES (%s,%s,%s,%s,%s)
            ON CONFLICT (user_id, doc_key) DO UPDATE SET
              kind = EXCLUDED.kind, sha1 = EXCLUDED.sha1, updated_at = EXCLUDED.updated_at
            """,
            (uid_i, doc_key, kind, sha, time.time()),
        )
    return {
        "user_id": uid,
        "doc_key": doc_key,
        "status": "indexed",
        "chunks": len(chunks),
        "kind": kind,
        "model": model_used,
    }


def upsert_document(
    user_id: int | str,
    doc_key: str,
    text: str,
    *,
    kind: str = "chat",
    conn: sqlite3.Connection | None = None,
    force: bool = False,
) -> dict[str, Any]:
    if conn is None and _use_postgres():
        return _upsert_document_pg(user_id, doc_key, text, kind=kind, force=force)
    uid = str(user_id)
    body = (text or "").strip()
    sha = _sha1(body)
    own = conn is None
    conn = conn or connect()
    try:
        prev = conn.execute(
            "SELECT sha1 FROM user_docs WHERE user_id = ? AND doc_key = ?",
            (uid, doc_key),
        ).fetchone()
        if prev and prev["sha1"] == sha and not force:
            return {"user_id": uid, "doc_key": doc_key, "status": "skipped", "chunks": 0}
        chunks = _chunk_text(body)
        _delete_doc_chunks(conn, uid, doc_key)
        if not chunks:
            conn.execute(
                """
                INSERT OR REPLACE INTO user_docs(user_id, doc_key, kind, sha1, updated_at)
                VALUES (?,?,?,?,?)
                """,
                (uid, doc_key, kind, sha, time.time()),
            )
            conn.commit()
            return {"user_id": uid, "doc_key": doc_key, "status": "empty", "chunks": 0}
        vectors, model_used = embed_texts(chunks)
        chunk_ids: list[int] = []
        for i, piece in enumerate(chunks):
            cur = conn.execute(
                """
                INSERT INTO user_chunks(user_id, doc_key, kind, chunk_index, text, sha1)
                VALUES (?,?,?,?,?,?)
                """,
                (uid, doc_key, kind, i, piece, _sha1(piece)),
            )
            chunk_ids.append(int(cur.lastrowid))
        for cid, vec in zip(chunk_ids, vectors):
            conn.execute(
                "INSERT OR REPLACE INTO user_vec(chunk_id, dim, vector, model) VALUES (?,?,?,?)",
                (cid, len(vec), _pack_vector(vec), model_used),
            )
        conn.execute(
            """
            INSERT OR REPLACE INTO user_docs(user_id, doc_key, kind, sha1, updated_at)
            VALUES (?,?,?,?,?)
            """,
            (uid, doc_key, kind, sha, time.time()),
        )
        conn.commit()
        return {
            "user_id": uid,
            "doc_key": doc_key,
            "status": "indexed",
            "chunks": len(chunks),
            "kind": kind,
            "model": model_used,
        }
    finally:
        if own:
            conn.close()


def index_chat_turn(user_id: int | str, turn_id: str, text: str, *, conn: sqlite3.Connection | None = None) -> dict[str, Any]:
    return upsert_document(user_id, f"chat:{turn_id}", text, kind="chat", conn=conn)


def index_reminder(user_id: int | str, reminder_id: str, message: str, *, conn: sqlite3.Connection | None = None) -> dict[str, Any]:
    body = f"reminder {reminder_id}: {message}"
    return upsert_document(user_id, f"reminder:{reminder_id}", body, kind="reminder", conn=conn)


def clear_chat_memory(user_id: int | str) -> dict[str, Any]:
    """Drop indexed chat:* docs for user (session clear). Keep reminders."""
    uid_i = int(user_id)
    if _use_postgres():
        from infrastructure.postgres_db import db_cursor

        with db_cursor(user_id=uid_i) as cur:
            cur.execute(
                """
                SELECT id FROM user_chunks
                WHERE user_id = %s AND (kind = 'chat' OR doc_key LIKE 'chat:%%')
                """,
                (uid_i,),
            )
            ids = [int(r[0]) for r in cur.fetchall()]
            if ids:
                cur.execute("DELETE FROM user_vec WHERE chunk_id = ANY(%s)", (ids,))
            cur.execute(
                """
                DELETE FROM user_chunks
                WHERE user_id = %s AND (kind = 'chat' OR doc_key LIKE 'chat:%%')
                """,
                (uid_i,),
            )
            cur.execute(
                """
                DELETE FROM user_docs
                WHERE user_id = %s AND (kind = 'chat' OR doc_key LIKE 'chat:%%')
                """,
                (uid_i,),
            )
            return {"user_id": str(uid_i), "chunks_removed": len(ids), "backend": "postgres"}

    conn = connect()
    try:
        rows = conn.execute(
            """
            SELECT id FROM user_chunks
            WHERE user_id = ? AND (kind = 'chat' OR doc_key LIKE 'chat:%')
            """,
            (str(uid_i),),
        ).fetchall()
        ids = [int(r["id"]) for r in rows]
        if ids:
            conn.executemany("DELETE FROM user_vec WHERE chunk_id = ?", [(i,) for i in ids])
        conn.execute(
            """
            DELETE FROM user_chunks
            WHERE user_id = ? AND (kind = 'chat' OR doc_key LIKE 'chat:%')
            """,
            (str(uid_i),),
        )
        conn.execute(
            """
            DELETE FROM user_docs
            WHERE user_id = ? AND (kind = 'chat' OR doc_key LIKE 'chat:%')
            """,
            (str(uid_i),),
        )
        conn.commit()
        return {"user_id": str(uid_i), "chunks_removed": len(ids), "backend": "sqlite"}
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


def _vec_search(conn: sqlite3.Connection, user_id: str, q_vec: list[float], limit: int) -> list[int]:
    rows = conn.execute(
        """
        SELECT c.id AS chunk_id, v.vector
        FROM user_chunks c
        JOIN user_vec v ON v.chunk_id = c.id
        WHERE c.user_id = ?
        """,
        (user_id,),
    ).fetchall()
    scored: list[tuple[float, int]] = []
    for row in rows:
        vec = _unpack_vector(row["vector"])
        scored.append((_cosine(q_vec, vec), int(row["chunk_id"])))
    scored.sort(key=lambda t: t[0], reverse=True)
    return [cid for score, cid in scored[:limit] if score > 0.12]


def _search_pg(user_id: int | str, query: str, *, k: int) -> list[dict[str, Any]]:
    from infrastructure.postgres_db import db_cursor

    uid_i = int(user_id)
    uid = str(uid_i)
    q = query
    tokens = re.findall(r"[\w\u0400-\u04FF]+", q, flags=re.UNICODE)
    tokens = [t for t in tokens if len(t) > 1][:12]
    fts_ids: list[int] = []
    with db_cursor(user_id=uid_i) as cur:
        if tokens:
            tsquery = " | ".join(tokens)
            try:
                cur.execute("SAVEPOINT user_rag_fts")
                cur.execute(
                    """
                    SELECT id FROM user_chunks
                    WHERE user_id = %s
                      AND to_tsvector('simple', text) @@ to_tsquery('simple', %s)
                    ORDER BY ts_rank(to_tsvector('simple', text), to_tsquery('simple', %s)) DESC
                    LIMIT %s
                    """,
                    (uid_i, tsquery, tsquery, k * 3),
                )
                fts_ids = [int(r[0]) for r in cur.fetchall()]
                cur.execute("RELEASE SAVEPOINT user_rag_fts")
            except Exception as exc:
                log.warning("user_rag pg fts failed: %s", exc)
                try:
                    cur.execute("ROLLBACK TO SAVEPOINT user_rag_fts")
                except Exception:
                    pass
                fts_ids = []
        vec_ids: list[int] = []
        try:
            q_vecs, _model = embed_texts([q])
            if q_vecs:
                cur.execute(
                    """
                    SELECT c.id, v.vector
                    FROM user_chunks c
                    JOIN user_vec v ON v.chunk_id = c.id
                    WHERE c.user_id = %s
                    """,
                    (uid_i,),
                )
                scored: list[tuple[float, int]] = []
                for row in cur.fetchall():
                    vec = _unpack_vector(bytes(row[1]))
                    scored.append((_cosine(q_vecs[0], vec), int(row[0])))
                scored.sort(key=lambda t: t[0], reverse=True)
                vec_ids = [cid for score, cid in scored[: k * 3] if score > 0.12]
        except Exception as exc:
            log.warning("user_rag pg vec search failed: %s", exc)

        fused = _rrf([fts_ids, vec_ids])
        if not fused:
            ordered_ids = fts_ids or vec_ids
        else:
            ordered_ids = [cid for cid, _ in sorted(fused.items(), key=lambda kv: kv[1], reverse=True)]

        results: list[dict[str, Any]] = []
        for cid in ordered_ids[:k]:
            cur.execute(
                """
                SELECT id, user_id, doc_key, kind, text, chunk_index
                FROM user_chunks WHERE id = %s AND user_id = %s
                """,
                (cid, uid_i),
            )
            row = cur.fetchone()
            if not row:
                continue
            src = []
            if cid in fts_ids:
                src.append("fts")
            if cid in vec_ids:
                src.append("vec")
            snippet = row[4]
            if len(snippet) > 500:
                snippet = snippet[:500].rstrip() + "…"
            results.append(
                {
                    "user_id": uid,
                    "doc_key": row[2],
                    "kind": row[3],
                    "chunk_index": int(row[5]),
                    "snippet": snippet,
                    "score": round(float(fused.get(cid, 0.0)), 6),
                    "source": "+".join(src) if src else "unknown",
                }
            )
        return results


def _maybe_jev_rerank(query: str, hits: list[dict[str, Any]], *, k: int) -> list[dict[str, Any]]:
    if not hits:
        return hits
    try:
        from infrastructure.jev_gates import jev_rerank_rag_hits

        return jev_rerank_rag_hits(query, hits, keep=k)
    except Exception:
        return hits[:k]


def search(user_id: int | str, query: str, *, k: int = DEFAULT_K, conn: sqlite3.Connection | None = None) -> list[dict[str, Any]]:
    q = (query or "").strip()
    uid = str(user_id)
    if not q:
        return []
    k = max(1, min(int(k or DEFAULT_K), 20))
    fetch_n = min(20, k * 2)
    if conn is None and _use_postgres():
        return _maybe_jev_rerank(q, _search_pg(user_id, q, k=fetch_n), k=k)
    own = conn is None
    conn = conn or connect()
    try:
        fts_ids: list[int] = []
        try:
            rows = conn.execute(
                """
                SELECT rowid AS id FROM user_fts
                WHERE user_fts MATCH ? AND user_id = ?
                ORDER BY rank
                LIMIT ?
                """,
                (_fts_query(q), uid, fetch_n * 3),
            ).fetchall()
            fts_ids = [int(r["id"]) for r in rows]
        except sqlite3.OperationalError:
            fts_ids = []

        vec_ids: list[int] = []
        try:
            q_vecs, _model = embed_texts([q])
            if q_vecs:
                vec_ids = _vec_search(conn, uid, q_vecs[0], fetch_n * 3)
        except Exception as exc:
            log.warning("user_rag query embed failed: %s", exc)

        fused = _rrf([fts_ids, vec_ids])
        if not fused:
            ordered_ids = fts_ids or vec_ids
        else:
            ordered_ids = [cid for cid, _ in sorted(fused.items(), key=lambda kv: kv[1], reverse=True)]

        results: list[dict[str, Any]] = []
        for cid in ordered_ids[:fetch_n]:
            row = conn.execute(
                """
                SELECT id, user_id, doc_key, kind, text, chunk_index
                FROM user_chunks WHERE id = ? AND user_id = ?
                """,
                (cid, uid),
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
                    "user_id": row["user_id"],
                    "doc_key": row["doc_key"],
                    "kind": row["kind"],
                    "chunk_index": int(row["chunk_index"]),
                    "snippet": snippet,
                    "score": round(float(fused.get(cid, 0.0)), 6),
                    "source": "+".join(src) if src else "unknown",
                }
            )
        return _maybe_jev_rerank(q, results, k=k)
    finally:
        if own:
            conn.close()


def format_hits(hits: list[dict[str, Any]]) -> str:
    if not hits:
        return "(user_memory: no hits)"
    lines = [f"user_memory hits={len(hits)}"]
    for i, h in enumerate(hits, 1):
        lines.append(
            f"{i}. [{h.get('kind')}] {h.get('doc_key')} score={h.get('score')} ({h.get('source')})\n{h.get('snippet', '')}"
        )
    return "\n\n".join(lines)


def status(path: Path | None = None) -> dict[str, Any]:
    if path is None and _use_postgres():
        from infrastructure.postgres_db import db_cursor

        out: dict[str, Any] = {
            "db": "postgres",
            "exists": True,
            "backend": "postgres",
            "embed_model": EMBED_MODEL,
        }
        try:
            with db_cursor(is_admin=True) as cur:
                cur.execute("SELECT COUNT(*) FROM user_docs")
                docs = cur.fetchone()[0]
                cur.execute("SELECT COUNT(*) FROM user_chunks")
                chunks = cur.fetchone()[0]
                cur.execute("SELECT COUNT(*) FROM user_vec")
                emb = cur.fetchone()[0]
            out.update({"documents": int(docs), "chunks": int(chunks), "embeddings": int(emb)})
        except Exception as exc:
            out["exists"] = False
            out["error"] = str(exc)[:200]
        return out
    p = path or db_path()
    out = {"db": str(p), "exists": p.is_file(), "embed_model": EMBED_MODEL, "backend": "sqlite"}
    if not p.is_file():
        return out
    conn = connect(p)
    try:
        docs = conn.execute("SELECT COUNT(*) AS n FROM user_docs").fetchone()["n"]
        chunks = conn.execute("SELECT COUNT(*) AS n FROM user_chunks").fetchone()["n"]
        emb = conn.execute("SELECT COUNT(*) AS n FROM user_vec").fetchone()["n"]
        out.update({"documents": int(docs), "chunks": int(chunks), "embeddings": int(emb)})
    finally:
        conn.close()
    return out

def counts_by_user() -> dict[str, dict[str, int]]:
    out: dict[str, dict[str, int]] = {}
    if _use_postgres():
        from infrastructure.postgres_db import db_cursor

        with db_cursor(is_admin=True) as cur:
            cur.execute("SELECT user_id, COUNT(*) FROM user_docs GROUP BY user_id")
            for row in cur.fetchall():
                out.setdefault(str(row[0]), {})["docs"] = int(row[1])
            cur.execute("SELECT user_id, COUNT(*) FROM user_chunks GROUP BY user_id")
            for row in cur.fetchall():
                out.setdefault(str(row[0]), {})["chunks"] = int(row[1])
        return out
    try:
        conn = connect()
        try:
            for row in conn.execute("SELECT user_id, COUNT(*) AS n FROM user_docs GROUP BY user_id"):
                out.setdefault(str(row["user_id"]), {})["docs"] = int(row["n"])
            for row in conn.execute("SELECT user_id, COUNT(*) AS n FROM user_chunks GROUP BY user_id"):
                out.setdefault(str(row["user_id"]), {})["chunks"] = int(row["n"])
        finally:
            conn.close()
    except Exception:
        pass
    return out