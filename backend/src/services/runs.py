import math

from fastapi import HTTPException
from sqlalchemy import select

from src.constants.workflow import Decision, Role, RunStatus
from src.domain.project import SPEC
from src.models.review import Review
from src.models.run import Run
from src.services.catalog import get_dataset
from src.services.execution import calculate
from src.services.grouping import (
    dataset_lock,
    effective_run_ids,
    load_links,
    signatures_for_rows,
)
from src.utils.time import utc_stamp


def run_info(run, review=None, *, effective: bool | None = None):
    fields = ('id', 'label', 'dataset_id', 'created_at', 'status', 'settings',
              'grouping_signature', 'grouping_stale', 'recompute_count',
              'recomputed_from_id', 'last_recomputed_at', 'source_revision')
    info = {key: getattr(run, key, None) for key in fields}
    info['decision'] = review.decision if review else None
    info['stale'] = bool(getattr(run, 'grouping_stale', False))
    if effective is not None:
        info['is_effective'] = effective
    else:
        info['is_effective'] = None
    return info


def list_runs(session, actor):
    statement = select(Run, Review).outerjoin(Review, Run.id == Review.run_id).order_by(Run.id.desc()).limit(100)
    if actor.role == Role.VIEWER:
        statement = statement.where(Review.decision == Decision.APPROVED)
    rows = list(session.execute(statement))
    effective_ids = effective_run_ids(session)
    return [run_info(run, review, effective=run.id in effective_ids) for run, review in rows]


def get_run(session, run_id, actor):
    run = session.get(Run, run_id)
    review = session.get(Review, run_id)
    if run is None or (actor.role == Role.VIEWER and (not review or review.decision != Decision.APPROVED)):
        raise LookupError('找不到可查看的运行')
    return run, review


def validate_settings(settings):
    parameters = {item['key']: item for item in SPEC['settings']}
    if settings.keys() - parameters.keys():
        raise ValueError('存在本项目未定义的运行参数')
    checked = {}
    for key, parameter in parameters.items():
        value = settings.get(key, parameter['default'])
        if not math.isfinite(value) or not parameter['min'] <= value <= parameter['max']:
            raise ValueError(f"{parameter['label']}超出范围")
        if parameter['step'] == 1 and value != int(value):
            raise ValueError(f"{parameter['label']}必须是整数")
        checked[key] = int(value) if parameter['step'] == 1 else value
    return checked


def _inline_renumbers(payload):
    candidates = []
    for key in ("renumbers", "renumber_records", "renumber_links", "links", "edges", "changes"):
        value = getattr(payload, key, None)
        if isinstance(value, list):
            candidates = value
            break
    if not candidates and getattr(payload, "model_extra", None):
        for key, value in payload.model_extra.items():
            if isinstance(value, list) and key not in ("settings",):
                if value and all(isinstance(item, (dict, list, tuple)) for item in value):
                    candidates = value
                    break
    from src.domain.renumbering import normalize_renumbers

    return normalize_renumbers(candidates)


def create_run(session, payload, actor):
    dataset = get_dataset(session, payload.dataset_id)
    actor_id = actor.id
    settings = validate_settings(payload.settings)
    created_at = utc_stamp()
    lock = dataset_lock(dataset.id)
    # 与补录对账共用同一把数据集锁：计算依据与指纹要么都在补录前，要么都在补录后。
    with lock:
        inline = _inline_renumbers(payload)
        if inline:
            from src.services.grouping import add_renumber_records

            add_renumber_records(
                session, dataset, inline, actor_id=actor_id, source="run_inline",
            )
            dataset.revision = (dataset.revision or 0) + 1
            session.commit()
            from src.services.grouping import reconcile_dataset

            reconcile_dataset(session, dataset.id, actor_id=actor_id)
        links = load_links(session, dataset.id)
        signature, chains_signature = signatures_for_rows(dataset.rows, links)
        session.rollback()
        result, error = calculate(dataset.rows, settings, links or None)
        # 双检：极端情况下（同进程其他写入路径）若指纹已变，按最新数据重算一次，
        # 保证经本服务创建的运行不会携带旧分组。
        latest_links = load_links(session, dataset.id)
        latest_signature, latest_chains = signatures_for_rows(dataset.rows, latest_links)
        if latest_signature != signature:
            links, signature, chains_signature = latest_links, latest_signature, latest_chains
            result, error = calculate(dataset.rows, settings, links or None)
        run = Run(
            label=payload.label, dataset_id=payload.dataset_id, created_by=actor_id,
            created_at=created_at, settings=settings, result=result, error=error,
            status=RunStatus.FAILED if error is not None else RunStatus.COMPLETED,
            grouping_signature=signature, chains_signature=chains_signature,
            source_revision=getattr(dataset, 'revision', 0) or 0,
            grouping_stale=False,
        )
        session.add(run)
        session.commit()
        session.refresh(run)
    effective_ids = effective_run_ids(session)
    return run_info(run, None, effective=run.id in effective_ids)


def recompute(session, run_id, actor):
    from src.services.grouping import recompute_run

    run = session.get(Run, run_id)
    if run is None:
        raise LookupError('找不到运行')
    child = recompute_run(session, run, actor_id=actor.id, force=True)
    review = session.get(Review, child.id)
    effective_ids = effective_run_ids(session)
    return run_info(child, review, effective=child.id in effective_ids)


def export_table(session, run_id, key, actor):
    run, review = get_run(session, run_id, actor)
    if review is None or review.decision != Decision.APPROVED:
        raise HTTPException(409, '复核通过后可下载正式 CSV')
    for table in run.result['tables']:
        if table['key'] == key:
            return table
    raise LookupError('找不到结果表')
