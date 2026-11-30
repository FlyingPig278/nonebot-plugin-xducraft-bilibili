from __future__ import annotations

import json
import sqlite3
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Iterable

from .models import Video

Subscription = tuple[int, str]
MAX_ATTEMPTS = 3


@dataclass(frozen=True)
class Delivery:
    group_id: int
    uid: str
    video: Video
    attempts: int


class State:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path)
        try:
            self.db.executescript("""
                CREATE TABLE IF NOT EXISTS subscription (
                    group_id INTEGER NOT NULL,
                    uid TEXT NOT NULL,
                    generation TEXT NOT NULL,
                    baseline INTEGER NOT NULL,
                    baseline_ids TEXT NOT NULL,
                    PRIMARY KEY (group_id, uid)
                );
                CREATE TABLE IF NOT EXISTS delivery (
                    group_id INTEGER NOT NULL,
                    uid TEXT NOT NULL,
                    bvid TEXT NOT NULL,
                    published_at INTEGER NOT NULL,
                    payload TEXT,
                    attempts INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (group_id, bvid)
                );
                CREATE INDEX IF NOT EXISTS pending_delivery ON delivery(published_at, bvid)
                    WHERE payload IS NOT NULL;
            """)
        except BaseException:
            self.db.close()
            raise

    def __enter__(self) -> State:
        return self

    def __exit__(self, *_):
        self.db.close()

    def align(self, active: dict[Subscription, str]) -> None:
        with self.db:
            stale = [
                (group, uid) for group, uid, generation in self.db.execute(
                    "SELECT group_id, uid, generation FROM subscription"
                ) if active.get((group, uid)) != generation
            ]
            self.db.executemany(
                "DELETE FROM delivery WHERE group_id=? AND uid=? AND payload IS NOT NULL", stale,
            )
            self.db.executemany("DELETE FROM subscription WHERE group_id=? AND uid=?", stale)

    def observe(self, key: Subscription, generation: str, videos: list[Video]) -> None:
        with self.db:
            row = self.db.execute(
                "SELECT baseline,baseline_ids FROM subscription WHERE group_id=? AND uid=?", key
            ).fetchone()
            if row is None:
                baseline = max((video.published_at for video in videos), default=0)
                ids = [video.bvid for video in videos if video.published_at == baseline]
                self.db.execute("INSERT INTO subscription VALUES(?,?,?,?,?)",
                                (*key, generation, baseline, json.dumps(ids)))
                return
            baseline, encoded_ids = row
            baseline_ids = json.loads(encoded_ids)
            for video in videos:
                if video.published_at < baseline or (
                    video.published_at == baseline and video.bvid in baseline_ids
                ):
                    continue
                inserted = self.db.execute(
                    "INSERT OR IGNORE INTO delivery(group_id,uid,bvid,published_at) VALUES(?,?,?,?)",
                    (*key, video.bvid, video.published_at),
                )
                if inserted.rowcount:
                    self.db.execute(
                        "UPDATE delivery SET payload=? WHERE group_id=? AND bvid=?",
                        (json.dumps(asdict(video), ensure_ascii=False), key[0], video.bvid),
                    )

    def pending(self) -> Iterable[Delivery]:
        for group, uid, payload, attempts in self.db.execute(
            "SELECT group_id,uid,payload,attempts FROM delivery WHERE payload IS NOT NULL "
            "ORDER BY published_at,bvid,group_id"
        ).fetchall():
            yield Delivery(group, uid, Video(**json.loads(payload)), attempts)

    def finish_attempt(self, delivery: Delivery, *, sent: bool) -> None:
        attempts = delivery.attempts + 1
        with self.db:
            self.db.execute(
                "UPDATE delivery SET attempts=?,payload=CASE WHEN ? THEN NULL ELSE payload END "
                "WHERE group_id=? AND bvid=?",
                (attempts, sent or attempts >= MAX_ATTEMPTS, delivery.group_id, delivery.video.bvid),
            )
