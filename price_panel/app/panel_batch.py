"""Офлайн-предложение и запись явно утверждённой партии."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
from pathlib import Path
from zoneinfo import ZoneInfo

from price_panel.core.panel_batch import BatchPlan, propose
from price_panel.infra.warehouse import Warehouse


def run(args: argparse.Namespace, settings) -> int:
    try:
        payload = json.loads(args.input.read_text(encoding="utf-8-sig"))
        if args.action == "propose":
            plan = propose(payload)
            args.output.write_text(
                json.dumps(plan.payload(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
            print("Предложено {} SKU, недобор: {}".format(len(plan.picks), plan.shortfall))
            return 0
        plan = BatchPlan.from_payload(payload)
    except (AttributeError, TypeError, KeyError) as error:
        raise ValueError("Проверьте структуру JSON-файла партии") from error

    if not plan.picks:
        print("Пустой план. Записи отсутствуют.")
        return 0
    if plan.entered_on > dt.datetime.now(ZoneInfo("Europe/Moscow")).date():
        raise ValueError("Применение возможно со дня вступления партии")
    dsn = os.getenv("PANEL_BATCH_DSN")
    if not dsn:
        raise ValueError("Явно задайте PANEL_BATCH_DSN")
    with Warehouse(dsn=dsn, marketplace=plan.marketplace) as store:
        store.migrate()
        result = store.apply_panel_batch(plan)
    print("Партия {}: {}, {} SKU".format(plan.batch_id, result, len(plan.picks)))
    return 0


def register(commands) -> None:
    command = commands.add_parser("panel-batch", help="офлайн-предложение и применение партии WB")
    actions = command.add_subparsers(dest="action", required=True)
    for name in ("propose", "apply"):
        action = actions.add_parser(name)
        action.add_argument("input", type=Path)
        action.set_defaults(func=run)
        if name == "propose":
            action.add_argument("output", type=Path)
