from fastapi import APIRouter

from src.controllers.dependencies import Actor, Admin, Db, Writer
from src.controllers.report import report_csv, report_detail
from src.schemas.reviews import ReviewCreate, ReviewInfo
from src.schemas.runs import RunCreate, RunInfo
from src.services import reviews, runs
from src.services.grouping import effective_approved_run

router = APIRouter(prefix='/runs')


@router.get('', response_model=list[RunInfo])
def list_all(session: Db, actor: Actor):
    return runs.list_runs(session, actor)


@router.post('', response_model=RunInfo, status_code=201)
def create(payload: RunCreate, session: Db, actor: Writer):
    return runs.create_run(session, payload, actor)


@router.get('/effective')
def effective(session: Db, actor: Actor, dataset_id: int):
    run = effective_approved_run(session, dataset_id)
    if run is None:
        raise LookupError('该台账还没有获批运行，当前无生效版本')
    return report_detail(session, run.id, actor)


@router.post('/reconcile')
def reconcile_all(session: Db, actor: Writer, dataset_id: int | None = None):
    from sqlalchemy import select

    from src.models.run import Run
    from src.services.grouping import dataset_lock, reconcile_dataset

    dataset_ids = [dataset_id] if dataset_id else list(session.scalars(select(Run.dataset_id).distinct()))
    reports = []
    for did in dataset_ids:
        with dataset_lock(did):
            reports.append(reconcile_dataset(session, did, actor_id=actor.id))
    return {'reports': reports}


@router.post('/{run_id}/recompute', response_model=RunInfo, status_code=201)
def recompute(run_id: int, session: Db, actor: Writer):
    return runs.recompute(session, run_id, actor)


@router.get('/{run_id}')
def detail(run_id: int, session: Db, actor: Actor):
    return report_detail(session, run_id, actor)


@router.post('/{run_id}/review', response_model=ReviewInfo, status_code=201)
def review(run_id: int, payload: ReviewCreate, session: Db, actor: Admin):
    return reviews.submit(session, run_id, payload, actor)


@router.get('/{run_id}/export/{key}')
def export(run_id: int, key: str, session: Db, actor: Actor):
    return report_csv(session, run_id, key, actor)
