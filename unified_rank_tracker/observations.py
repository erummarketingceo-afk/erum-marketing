"""같은 날 중단 후 재실행할 때 실제로 응답을 받은 PC 검색 카드만 재사용한다."""

from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path

from .archive import norm_keyword
from .media import Target

KST = timezone(timedelta(hours=9), "KST")


class ObservationStore:
    def __init__(self, directory, day, client, strict):
        self.directory = Path(directory) / "observations" / day.isoformat() / client
        self.day = day
        self.client = client
        self.strict = strict

    def path(self, keyword):
        digest = hashlib.sha256(norm_keyword(keyword).encode()).hexdigest()
        return self.directory / (digest + ".json")

    def save(self, keyword, entries, when):
        if when.astimezone(KST).date() != self.day or not entries:
            return
        self.directory.mkdir(parents=True, exist_ok=True)
        path = self.path(keyword)
        data = {"client": self.client, "keyword": keyword, "strict": self.strict,
                "when": when.isoformat(),
                "cards": [(vars(target), text, rank) for target, text, rank in entries]}
        temp = path.with_suffix(".tmp")
        temp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        temp.replace(path)

    def read(self, keyword):
        try:
            data = json.loads(self.path(keyword).read_text(encoding="utf-8"))
            when = datetime.fromisoformat(data["when"])
            if (when.tzinfo is None or when.astimezone(KST).date() != self.day
                    or data["client"] != self.client or data["strict"] != self.strict
                    or norm_keyword(data["keyword"]) != norm_keyword(keyword)):
                return None
            entries = [(Target(**target), text, rank) for target, text, rank in data["cards"]]
            if (not any(t.kind in ("blog", "cafe") and t.post for t, _, _ in entries)
                    or any(rank != i for i, (_, _, rank) in enumerate(entries, 1))):
                return None
            return entries
        except (OSError, ValueError, KeyError, TypeError):
            return None
