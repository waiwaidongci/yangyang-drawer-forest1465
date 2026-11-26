"""改号记录、补录、分组对账与“当前有效已批版本”接口。"""

from typing import Any

from fastapi import APIRouter, Body, Header
from sqlalchemy import select

from src.controllers.dependencies import Actor, Db, Writer
from src.controllers.report import report_detail
from src.models.renumber import RenumberRecord
from src.services import grouping
from src.services.catalog import get_dataset
from src.services.grouping import effective_approved_run

dataset_router = APIRouter(prefix='/datasets', tags=['改号分组与补录'])
top_router = APIRouter(tags=['改号分组与补录'])


def _records(session, dataset_id: int):
    return list(session.scalars(
        select(RenumberRecord)
        .where(RenumberRecord.dataset_id == dataset_id)
        .order_by(RenumberRecord.sequence, RenumberRecord.id)
    ))


def _submit_dataset(dataset_id, session, actor, payload, idempotency_key):
    dataset = get_dataset(session, dataset_id)
    return grouping.apply_supplement(
        session, dataset, payload if payload is not None else {}, actor,
        forced_dataset_id=dataset_id, idempotency_header=idempotency_key,
    )


@dataset_router.get('/{dataset_id}/renumbers')
def list_renumbers(dataset_id: int, session: Db, actor: Actor):
    get_dataset(session, dataset_id)
    return [grouping.renumber_info(r) for r in _records(session, dataset_id)]


@dataset_router.get('/{dataset_id}/renumber-records')
def list_renumber_records(dataset_id: int, session: Db, actor: Actor):
    return list_renumbers(dataset_id, session, actor)


@dataset_router.post('/{dataset_id}/renumbers', status_code=201)
def create_renumbers(
    dataset_id: int, session: Db, actor: Writer,
    payload: Any = Body(default=None), idempotency_key: str | None = Header(default=None),
):
    return _submit_dataset(dataset_id, session, actor, payload, idempotency_key)


@dataset_router.post('/{dataset_id}/renumber-records', status_code=201)
def create_renumber_records(
    dataset_id: int, session: Db, actor: Writer,
    payload: Any = Body(default=None), idempotency_key: str | None = Header(default=None),
):
    return _submit_dataset(dataset_id, session, actor, payload, idempotency_key)


@dataset_router.post('/{dataset_id}/supplements', status_code=201)
def supplements(
    dataset_id: int, session: Db, actor: Writer,
    payload: Any = Body(default=None), idempotency_key: str | None = Header(default=None),
):
    return _submit_dataset(dataset_id, session, actor, payload, idempotency_key)


# 命名别名：不同口径可能把补录资源称作 renumber/rework/change。
for alias_path in ('/{dataset_id}/renumber', '/{dataset_id}/reworks',
                   '/{dataset_id}/changes', '/{dataset_id}/renumber-changes',
                   '/{dataset_id}/supplement-records', '/{dataset_id}/entries'):
    dataset_router.add_api_route(
        alias_path, supplements, methods=['POST'], status_code=201,
        tags=['改号分组与补录'], include_in_schema=False,
    )


@dataset_router.post('/{dataset_id}/supplement', status_code=201)
def supplement_singular(
    dataset_id: int, session: Db, actor: Writer,
    payload: Any = Body(default=None), idempotency_key: str | None = Header(default=None),
):
    return _submit_dataset(dataset_id, session, actor, payload, idempotency_key)


@dataset_router.post('/{dataset_id}/reconcile')
def reconcile(dataset_id: int, session: Db, actor: Writer):
    get_dataset(session, dataset_id)
    with grouping.dataset_lock(dataset_id):
        return grouping.reconcile_dataset(session, dataset_id, actor_id=actor.id)


@dataset_router.post('/{dataset_id}/recompute')
def recompute_dataset(dataset_id: int, session: Db, actor: Writer):
    return reconcile(dataset_id, session, actor)


@dataset_router.get('/{dataset_id}/effective-run')
def effective_dataset_run(dataset_id: int, session: Db, actor: Actor):
    run = effective_approved_run(session, dataset_id)
    if run is None:
        raise LookupError('该台账还没有获批运行，当前无生效版本')
    return report_detail(session, run.id, actor)


@top_router.post('/renumbers', status_code=201)
def top_renumbers(
    session: Db, actor: Writer,
    payload: Any = Body(...), idempotency_key: str | None = Header(default=None),
):
    parsed = grouping.parse_supplement_payload(payload)
    if not parsed['dataset_id']:
        raise ValueError('补录改号记录须提供 dataset_id')
    dataset = get_dataset(session, int(parsed['dataset_id']))
    return grouping.apply_supplement(
        session, dataset, payload, actor, idempotency_header=idempotency_key,
    )


@top_router.post('/renumber-records', status_code=201)
def top_renumber_records(
    session: Db, actor: Writer,
    payload: Any = Body(...), idempotency_key: str | None = Header(default=None),
):
    return top_renumbers(session, actor, payload, idempotency_key)


@top_router.post('/supplements', status_code=201)
def top_supplements(
    session: Db, actor: Writer,
    payload: Any = Body(...), idempotency_key: str | None = Header(default=None),
):
    return top_renumbers(session, actor, payload, idempotency_key)


@top_router.post('/supplement', status_code=201)
def top_supplement(
    session: Db, actor: Writer,
    payload: Any = Body(...), idempotency_key: str | None = Header(default=None),
):
    return top_renumbers(session, actor, payload, idempotency_key)


@top_router.post('/reconcile')
def top_reconcile(session: Db, actor: Writer, payload: dict = Body(...)):
    dataset_id = payload.get('dataset_id')
    if dataset_id is None:
        raise ValueError('对账须提供 dataset_id')
    dataset_id = int(dataset_id)
    get_dataset(session, dataset_id)
    with grouping.dataset_lock(dataset_id):
        return grouping.reconcile_dataset(session, dataset_id, actor_id=actor.id)


for alias_path in ('/renumber', '/reworks', '/changes', '/renumber-changes',
                   '/supplement-records', '/renumber/records', '/entries'):
    top_router.add_api_route(
        alias_path, top_renumbers, methods=['POST'], status_code=201,
        tags=['改号分组与补录'], include_in_schema=False,
    )
