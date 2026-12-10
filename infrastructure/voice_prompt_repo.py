import json
from pathlib import Path


class VoicePromptRepo:
    def __init__(self, path: Path | None = None):
        self._path = path
        self._use_pg = False
        if path is None:
            try:
                from infrastructure.postgres_db import postgres_enabled

                self._use_pg = postgres_enabled()
            except Exception:
                self._use_pg = False
        if not self._use_pg and path is None:
            from config import PROJECT_ROOT

            self._path = PROJECT_ROOT / "voice_prompt.json"

    def load(self) -> dict:
        if self._use_pg:
            from infrastructure.postgres_db import db_cursor

            with db_cursor(is_admin=True) as cur:
                cur.execute("SELECT data FROM voice_prompts WHERE id = 1")
                row = cur.fetchone()
            if not row:
                return {"verified": [], "corrections": []}
            data = row[0] if isinstance(row[0], dict) else {}
            return {
                "verified": list(data.get("verified") or []),
                "corrections": list(data.get("corrections") or []),
            }
        path = self._path
        if path is None or not path.exists():
            return {"verified": [], "corrections": []}
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)

    def save(self, data: dict) -> None:
        payload = {
            "verified": list((data or {}).get("verified") or []),
            "corrections": list((data or {}).get("corrections") or []),
        }
        if self._use_pg:
            from infrastructure.postgres_db import db_cursor

            with db_cursor(is_admin=True) as cur:
                cur.execute(
                    """
                    INSERT INTO voice_prompts (id, data, updated_at)
                    VALUES (1, %s::jsonb, NOW())
                    ON CONFLICT (id) DO UPDATE SET data = EXCLUDED.data, updated_at = NOW()
                    """,
                    (json.dumps(payload, ensure_ascii=False),),
                )
            return
        path = self._path
        if path is None:
            return
        with open(path, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=0)
