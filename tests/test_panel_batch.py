from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from price_panel.__main__ import main
from price_panel.core.panel_batch import BatchPlan, propose
from price_panel.infra.db import DatabaseError
from price_panel.infra.warehouse import Warehouse


def candidates(batch_id="fixture-batch"):
    return {
        "batch_id": batch_id,
        "marketplace": "wb",
        "category": "smartphones",
        "entered_on": "2026-11-25",
        "seed": "fixture",
        "reason": "Две недели низкого покрытия",
        "size": 30,
        "tail_per_page": 2,
        "ever_skus": ["900001"],
        "top": [{"sku": str(900001 + n), "position": 1 + n, "page": 1} for n in range(20)],
        "tail": [
            {"sku": str(901000 + n), "position": 100 + n, "page": 11 + n // 2} for n in range(40)
        ],
    }


def test_plan_deduplicates_and_is_reproducible():
    request = candidates()
    request["top"].append(request["top"][1])
    plan = propose(request)
    request["top"].reverse()
    request["tail"].reverse()
    assert propose(request) == plan
    assert (plan.top_count, plan.tail_count) == (12, 18)
    assert len({pick.candidate.sku for pick in plan.picks}) == 30
    assert "900001" not in {pick.candidate.sku for pick in plan.picks}
    assert BatchPlan.from_payload(plan.payload()) == plan
    tampered = plan.payload()
    tampered["picks"][1] = tampered["picks"][0]
    with pytest.raises(ValueError, match="Повтор SKU"):
        BatchPlan.from_payload(tampered)


def test_short_and_empty_plan():
    request = candidates()
    request["tail"] = request["tail"][:1]
    result = propose(request)
    assert (result.top_count, result.tail_count) == (12, 1)
    request["tail"] = []
    request["top"] = []
    assert not propose(request).picks


def seed_original(wh):
    wh.run(
        lambda cursor: cursor.execute("""
        insert into sku_panel (marketplace, sku, category, source, sampling_group, created_at)
        select 'wb', 'fixture-' || n, 'smartphones', 'fixture',
               case when n <= 120 then 'top' else 'tail_random' end,
               '2026-10-12 00:00+03'
        from generate_series(1, 300) as n
    """)
    )


def test_cli_apply_preserves_original_and_replay(wh, select, tmp_path: Path, monkeypatch):
    seed_original(wh)
    monkeypatch.setenv("PANEL_BATCH_DSN", wh.dsn)
    request, plan_path = tmp_path / "request.json", tmp_path / "plan.json"
    request.write_text(json.dumps(candidates()), encoding="utf-8")
    assert main(["panel-batch", "propose", str(request), str(plan_path)]) == 0
    assert main(["panel-batch", "apply", str(plan_path)]) == 0
    assert main(["panel-batch", "apply", str(plan_path)]) == 0
    counts = select("""
        select day, count(*) filter (where original) as original, count(*) as expanded
        from (values (date '2026-11-24'), (date '2026-11-25')) as days(day)
        join panel_batch_members_v1 as m on m.entered_on <= days.day
        join panel_batches_v1 as b using (batch_id, marketplace) group by day order by day
    """)
    assert [(row["original"], row["expanded"]) for row in counts] == [(300, 300), (300, 330)]
    assert select("select count(*) as n from sku_panel where marketplace = 'wb'")[0]["n"] == 330
    changed = json.loads(plan_path.read_text(encoding="utf-8"))
    changed["reason"] = "Другой текст с тем же ID"
    plan_path.write_text(json.dumps(changed), encoding="utf-8")
    assert main(["panel-batch", "apply", str(plan_path)]) == 1


def test_concurrent_conflict_rolls_back_whole_batch(wh, select):
    seed_original(wh)
    plan_a, plan_b = propose(candidates("a")), propose(candidates("b"))

    def apply(plan):
        with Warehouse(wh.dsn, marketplace="wb") as target:
            try:
                return target.apply_panel_batch(plan)
            except ValueError:
                return "conflict"

    with ThreadPoolExecutor(max_workers=2) as executor:
        assert set(executor.map(apply, (plan_a, plan_b))) == {"applied", "conflict"}
    assert select("select count(*) as n from panel_batches_v1 where not original")[0]["n"] == 1
    assert select("select count(*) as n from sku_panel where marketplace = 'wb'")[0]["n"] == 330


def test_database_failure_after_first_insert_rolls_back(wh, select):
    seed_original(wh)
    wh.run(
        lambda cursor: cursor.execute(
            "alter table sku_panel add constraint fixture_reject_sku check (sku <> '900003')"
        )
    )
    plan = propose(candidates())
    with (
        Warehouse(wh.dsn, marketplace="wb") as target,
        pytest.raises(DatabaseError, match="fixture_reject_sku"),
    ):
        target.apply_panel_batch(plan)
    assert select("select count(*) as n from panel_batches_v1")[0]["n"] == 0
    assert select("select count(*) as n from panel_batch_members_v1")[0]["n"] == 0
    assert select("select count(*) as n from sku_panel where marketplace = 'wb'")[0]["n"] == 300
