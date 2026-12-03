"""Детерминированное предложение пополнения по сохранённой выдаче."""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass
from datetime import date

from price_panel.core.models import WB
from price_panel.core.sampling import (
    GROUP_TAIL,
    GROUP_TOP,
    Candidate,
    PanelPick,
    make_rng,
    select_panel,
)

VERSION = "panel-batch-v1"
LIMIT = 30
TOP_NUMERATOR = 2
TOP_DENOMINATOR = 5


def _candidate(data: dict) -> Candidate:
    item = Candidate(**data)
    if (
        not isinstance(item.sku, str)
        or not item.sku.isascii()
        or not item.sku.isdecimal()
        or not isinstance(item.position, int)
        or item.position < 1
        or not isinstance(item.page, int)
        or item.page < 1
        or not isinstance(item.url, str)
    ):
        raise ValueError("Некорректный кандидат WB")
    return item


@dataclass(frozen=True)
class BatchPlan:
    batch_id: str
    marketplace: str
    category: str
    entered_on: date
    seed: str
    reason: str
    size: int
    tail_per_page: int
    picks: tuple[PanelPick, ...]

    def __post_init__(self) -> None:
        text = (self.batch_id, self.category, self.seed, self.reason)
        if self.marketplace != WB or any(
            not isinstance(value, str) or not value.strip() for value in text
        ):
            raise ValueError("Нужны площадка WB, идентификатор партии, категория, seed и причина")
        if self.batch_id.startswith("original:"):
            raise ValueError("Этот префикс зарезервирован для исходной партии")
        if not isinstance(self.size, int) or not 1 <= self.size <= LIMIT:
            raise ValueError("Размер партии должен быть от 1 до {}".format(LIMIT))
        if not isinstance(self.tail_per_page, int) or self.tail_per_page < 1:
            raise ValueError("Лимит хвоста на странице должен быть положительным")
        if len({item.candidate.sku for item in self.picks}) != len(self.picks):
            raise ValueError("Повтор SKU в утверждённом плане")
        if self.top_count + self.tail_count != len(self.picks):
            raise ValueError("Неизвестная группа отбора")
        if min(self.shortfall.values()) < 0:
            raise ValueError("Превышена квота группы отбора")

    @property
    def top_count(self) -> int:
        return sum(item.group == GROUP_TOP for item in self.picks)

    @property
    def tail_count(self) -> int:
        return sum(item.group == GROUP_TAIL for item in self.picks)

    @property
    def shortfall(self) -> dict[str, int]:
        requested_top = self.size * TOP_NUMERATOR // TOP_DENOMINATOR
        return {
            GROUP_TOP: requested_top - self.top_count,
            GROUP_TAIL: self.size - requested_top - self.tail_count,
        }

    def payload(self) -> dict:
        data = asdict(self)
        data["entered_on"] = self.entered_on.isoformat()
        data["picks"] = [asdict(item) for item in self.picks]
        data["version"] = VERSION
        data["shortfall"] = self.shortfall
        return data

    def digest(self) -> str:
        value = json.dumps(
            self.payload(), sort_keys=True, ensure_ascii=False, separators=(",", ":")
        )
        return hashlib.sha256(value.encode("utf-8")).hexdigest()

    @classmethod
    def from_payload(cls, payload: dict) -> BatchPlan:
        values = dict(payload)
        if values.pop("version") != VERSION:
            raise ValueError("Версия плана не поддерживается")
        shortfall = values.pop("shortfall")
        values["entered_on"] = date.fromisoformat(values["entered_on"])
        values["picks"] = tuple(
            PanelPick(_candidate(item["candidate"]), item["group"]) for item in values["picks"]
        )
        result = cls(**values)
        if result.shortfall != shortfall:
            raise ValueError("Недобор по группам не совпадает с утверждённым списком")
        return result


def propose(payload: dict) -> BatchPlan:
    values = dict(payload)
    top = [_candidate(row) for row in values.pop("top")]
    tail = [_candidate(row) for row in values.pop("tail")]
    exclude = set(values.pop("ever_skus"))
    values["entered_on"] = date.fromisoformat(values["entered_on"])
    empty = BatchPlan(**values, picks=())
    top_target = empty.size * TOP_NUMERATOR // TOP_DENOMINATOR
    picks = select_panel(
        sorted(top, key=lambda row: (row.position, row.page, row.url)),
        sorted(tail, key=lambda row: (row.position, row.page, row.url)),
        top_target,
        empty.size - top_target,
        make_rng(empty.seed, empty.category),
        empty.tail_per_page,
        exclude,
    )
    return BatchPlan(**values, picks=tuple(picks))
