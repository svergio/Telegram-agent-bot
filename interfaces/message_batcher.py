from __future__ import annotations

from collections import defaultdict

from infrastructure import note_draft_repo

MODE_NOTE_DRAFT = 2

_GEN_TTL_SEC = 30 * 60
_FOLLOWUP_TTL_SEC = 30 * 60


def _gen_key(user_id: int) -> str:
    return f"bot:gen:{int(user_id)}"


def _followup_key(user_id: int) -> str:
    return f"bot:followup:{int(user_id)}"


class MessageBatcher:
    def __init__(self) -> None:
        self._generating: set[int] = set()
        self._queues: dict[int, list[str]] = defaultdict(list)

    def _redis(self):
        try:
            from infrastructure.redis_client import get_redis

            return get_redis()
        except Exception:
            return None

    def is_generating(self, user_id: int) -> bool:
        uid = int(user_id)
        r = self._redis()
        if r is not None:
            try:
                return bool(r.exists(_gen_key(uid)))
            except Exception:
                pass
        return uid in self._generating

    def begin(self, user_id: int) -> None:
        uid = int(user_id)
        self._generating.add(uid)
        r = self._redis()
        if r is not None:
            try:
                r.set(_gen_key(uid), "1", ex=_GEN_TTL_SEC)
            except Exception:
                pass

    def end(self, user_id: int) -> None:
        uid = int(user_id)
        self._generating.discard(uid)
        r = self._redis()
        if r is not None:
            try:
                r.delete(_gen_key(uid))
            except Exception:
                pass

    def reset(self, user_id: int) -> None:
        uid = int(user_id)
        self._generating.discard(uid)
        self._queues.pop(uid, None)
        r = self._redis()
        if r is not None:
            try:
                r.delete(_gen_key(uid), _followup_key(uid))
            except Exception:
                # In-memory state is already cleared; Redis outage must not block /stop.
                pass

    def heartbeat(self, user_id: int) -> None:
        uid = int(user_id)
        if uid not in self._generating and not self.is_generating(uid):
            return
        self._generating.add(uid)
        r = self._redis()
        if r is not None:
            try:
                r.set(_gen_key(uid), "1", ex=_GEN_TTL_SEC)
            except Exception:
                pass

    def has_pending_note_draft(self, user_id: int, *, drafts_dir=None) -> bool:
        return bool(note_draft_repo.list_pending_for_user(int(user_id), drafts_dir))

    def should_ack_queued(self, user_id: int, ui_mode: int) -> bool:
        return self.is_generating(user_id) or (
            ui_mode == MODE_NOTE_DRAFT and self.has_pending_note_draft(user_id)
        )

    def prepare_incoming(
        self,
        user_id: int,
        ui_mode: int,
        text: str,
        *,
        drafts_dir=None,
    ) -> tuple[str | None, bool]:
        uid = int(user_id)
        body = (text or "").strip()
        if not body:
            return None, False

        if ui_mode == MODE_NOTE_DRAFT and not self.is_generating(uid):
            pending = note_draft_repo.list_pending_for_user(uid, drafts_dir)
            if pending:
                draft = pending[0]
                note_draft_repo.merge_extra_prompt(draft.draft_id, body, drafts_dir=drafts_dir)
                task = (
                    f"Пользователь добавил уточнение:\n{body}\n\n"
                    "Обнови черновик заметки через prepare_note_draft (тот же draft_id, если возможно)."
                )
                return task, True

        if self.is_generating(uid):
            self._enqueue_followup(uid, body)
            return None, False

        self.begin(uid)
        return body, True

    def _enqueue_followup(self, user_id: int, body: str) -> None:
        uid = int(user_id)
        r = self._redis()
        if r is not None:
            try:
                key = _followup_key(uid)
                pipe = r.pipeline()
                pipe.rpush(key, body)
                pipe.expire(key, _FOLLOWUP_TTL_SEC)
                pipe.execute()
                return
            except Exception:
                pass
        self._queues[uid].append(body)

    def drain_followup(self, user_id: int) -> str | None:
        uid = int(user_id)
        queued: list[str] = []
        r = self._redis()
        if r is not None:
            try:
                key = _followup_key(uid)
                while True:
                    item = r.lpop(key)
                    if item is None:
                        break
                    text = str(item).strip()
                    if text:
                        queued.append(text)
            except Exception:
                queued = []
        if not queued:
            queued = self._queues.pop(uid, [])
        else:
            self._queues.pop(uid, None)
        if not queued:
            return None
        if len(queued) == 1:
            return queued[0]
        merged = "\n\n".join(queued)
        return f"Дополнительные сообщения пользователя:\n{merged}"
