from __future__ import annotations

import contextlib
import contextvars
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass

_LOCK = threading.Lock()
_EPOCHS: dict[int, int] = {}
_ACTIVE: dict[int, set[TurnCancelToken]] = {}
_WAKE_HOOKS: list[Callable[[], None]] = []
_CURRENT_TOKEN: contextvars.ContextVar[TurnCancelToken | None] = contextvars.ContextVar(
    "turn_cancel_token",
    default=None,
)


class TurnCancelledError(RuntimeError):
    pass


@dataclass(frozen=True, eq=False)
class TurnCancelToken:
    user_id: int
    epoch: int
    event: threading.Event

    @property
    def cancelled(self) -> bool:
        return self.event.is_set()

    def cancel(self) -> None:
        self.event.set()

    def check(self) -> None:
        if self.event.is_set():
            raise TurnCancelledError("turn cancelled by /stop")

    def sleep(self, seconds: float) -> None:
        if self.event.wait(max(0.0, float(seconds))):
            raise TurnCancelledError("turn cancelled by /stop")


def register_cancel_wake_hook(fn: Callable[[], None]) -> None:
    with _LOCK:
        if fn not in _WAKE_HOOKS:
            _WAKE_HOOKS.append(fn)


def bind_user_turn(
    user_id: int,
) -> tuple[TurnCancelToken, contextvars.Token[TurnCancelToken | None]]:
    uid = int(user_id)
    with _LOCK:
        epoch = _EPOCHS.get(uid, 0) + 1
        _EPOCHS[uid] = epoch
        token = TurnCancelToken(user_id=uid, epoch=epoch, event=threading.Event())
        _ACTIVE.setdefault(uid, set()).add(token)
    cv_token = _CURRENT_TOKEN.set(token)
    return token, cv_token


def unbind_user_turn(
    token: TurnCancelToken,
    cv_token: contextvars.Token[TurnCancelToken | None] | None = None,
) -> None:
    if cv_token is not None:
        with contextlib.suppress(ValueError):
            _CURRENT_TOKEN.reset(cv_token)
    with _LOCK:
        bucket = _ACTIVE.get(token.user_id)
        if bucket is not None:
            bucket.discard(token)
            if not bucket:
                _ACTIVE.pop(token.user_id, None)


@contextlib.contextmanager
def user_turn_scope(user_id: int) -> Iterator[TurnCancelToken]:
    token, cv_token = bind_user_turn(user_id)
    try:
        yield token
    finally:
        unbind_user_turn(token, cv_token)


def cancel_user_turns(user_id: int) -> int:
    uid = int(user_id)
    with _LOCK:
        _EPOCHS[uid] = _EPOCHS.get(uid, 0) + 1
        tokens = list(_ACTIVE.pop(uid, ()))
        hooks = list(_WAKE_HOOKS)
    for token in tokens:
        token.cancel()
    for hook in hooks:
        with contextlib.suppress(Exception):
            hook()
    return len(tokens)


def current_turn_token() -> TurnCancelToken | None:
    return _CURRENT_TOKEN.get()


def is_cancelled(user_id: int | str | None = None) -> bool:
    token = _CURRENT_TOKEN.get()
    if token is None:
        return False
    if user_id is not None and token.user_id != int(user_id):
        return False
    return token.cancelled


def raise_if_cancelled(user_id: int | str | None = None) -> None:
    token = _CURRENT_TOKEN.get()
    if token is None:
        return
    if user_id is not None and token.user_id != int(user_id):
        return
    token.check()


def interruptible_sleep(seconds: float) -> None:
    token = _CURRENT_TOKEN.get()
    if token is not None:
        token.sleep(seconds)
        return
    time.sleep(max(0.0, float(seconds)))


def reset_turn_cancel_for_tests() -> None:
    with _LOCK:
        for bucket in _ACTIVE.values():
            for token in bucket:
                token.cancel()
        _ACTIVE.clear()
        _EPOCHS.clear()
