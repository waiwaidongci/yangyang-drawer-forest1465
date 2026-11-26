"""改号补录、分组指纹、并发串行化与“分组有变才重算”的协调服务。

进程内按 dataset 加锁，把“读取当前改号记录 → 计算 → 记录指纹”和
“补录提交 → 对账重算”串行化。即使有计算绕过锁晚到，复核时仍会因指纹
不符被拒绝（晚到的旧计算不能获批）。
"""

from __future__ import annotations

import csv
import hashlib
import io
import threading
from typing import Any

from sqlalchemy import select

from src.domain.chronology import partition_batches
from src.domain.renumbering import freshness_signature, normalize_renumbers
from src.models.renumber import RenumberRecord
from src.models.review import Review
from src.models.run import Run
from src.services.execution import calculate
from src.utils.time import utc_stamp


_locks_guard = threading.Lock()
_dataset_locks: dict[int, threading.RLock] = {}


def dataset_lock(dataset_id: int) -> threading.RLock:
    with _locks_guard:
        lock = _dataset_locks.get(dataset_id)
        if lock is None:
            lock = threading.RLock()
            _dataset_locks[dataset_id] = lock
        return lock


def links_from_records(records: list[RenumberRecord]) -> list[dict]:
    links: list[dict] = []
    for record in records:
        item = {"old_id": record.old_id, "new_id": record.new_id, "note": record.note or ""}
        if record.payload and isinstance(record.payload, dict):
            item = {**record.payload, **{k: v for k, v in item.items() if v}}
        links.append(item)
    return links


def load_links(session, dataset_id: int) -> list[dict]:
    records = session.scalars(
        select(RenumberRecord)
        .where(RenumberRecord.dataset_id == dataset_id)
        .order_by(RenumberRecord.sequence, RenumberRecord.id)
    ).all()
    return links_from_records(list(records))


def signatures_for_rows(rows: list[dict], links: list[dict]) -> tuple[str, str]:
    """返回 (完整新鲜度指纹, 改号链结构指纹)。完整指纹还含最终阶段划法。

    同批改号、重复边等不改变并组结构，故指纹不变，对应“其余照常完成”。
    """
    structural = freshness_signature(rows, links or [])
    try:
        partition = partition_batches(rows, links or None)
        stage_batches = partition.stage_batches()
        full = freshness_signature(rows, links or [], stage_batches)
    except ValueError:
        full = hashlib.sha256(f"{structural}|unpartitionable".encode()).hexdigest()
    return full, structural


def current_signature(session, dataset) -> str:
    links = load_links(session, dataset.id)
    full, _ = signatures_for_rows(dataset.rows, links)
    return full


def is_stale_run(session, run: Run) -> bool:
    if not run.grouping_signature:
        return False
    from src.models.dataset import Dataset

    dataset = session.get(Dataset, run.dataset_id)
    if dataset is None:
        return False
    return run.grouping_signature != current_signature(session, dataset)


def effective_approved_run(session, dataset_id: int) -> Run | None:
    return session.scalar(
        select(Run)
        .join(Review, Review.run_id == Run.id)
        .where(Run.dataset_id == dataset_id, Review.decision == "approved")
        .order_by(Run.id.desc())
    )


def effective_run_ids(session) -> set[int]:
    """每个 dataset 最新获批运行的 id 集合（新批获批前旧批继续有效）。"""
    rows = session.execute(
        select(Run.id, Run.dataset_id)
        .join(Review, Review.run_id == Run.id)
        .where(Review.decision == "approved")
        .order_by(Run.id.desc())
    ).all()
    latest: dict[int, int] = {}
    for run_id, dataset_id in rows:
        latest.setdefault(dataset_id, run_id)
    return set(latest.values())


def recompute_run(session, run: Run, *, actor_id: int | None = None, force: bool = False) -> Run:
    """对外的单运行重算入口：在数据集锁内执行，避免与补录并发。"""
    with dataset_lock(run.dataset_id):
        return _recompute_run_locked(session, run, actor_id=actor_id, force=force)


def _recompute_run_locked(session, run: Run, *, actor_id: int | None = None, force: bool = False) -> Run:
    """按最新改号记录重算单个未复核运行；已批准运行保留旧版并派生新版本。"""
    from src.models.dataset import Dataset

    dataset = session.get(Dataset, run.dataset_id)
    if dataset is None:
        raise LookupError("找不到来源台账")
    links = load_links(session, dataset.id)
    sig, chains_sig = signatures_for_rows(dataset.rows, links)
    review = session.get(Review, run.id)

    if review is not None and review.decision == "approved":
        existing_child = session.scalar(
            select(Run).where(Run.recomputed_from_id == run.id).order_by(Run.id.desc())
        )
        if existing_child is not None and not force:
            return existing_child
        result, error = calculate(dataset.rows, run.settings, links or None)
        child = Run(
            label=f"{run.label}（分组变更重算）"[:140],
            dataset_id=run.dataset_id,
            created_by=actor_id or run.created_by,
            created_at=utc_stamp(),
            settings=run.settings,
            result=result,
            error=error,
            status="failed" if error is not None else "completed",
            grouping_signature=sig,
            chains_signature=chains_sig,
            source_revision=dataset.revision or 0,
            grouping_stale=False,
            recompute_count=1,
            last_recomputed_at=utc_stamp(),
            recomputed_from_id=run.id,
        )
        run.grouping_stale = True
        session.add(child)
        session.commit()
        return child

    result, error = calculate(dataset.rows, run.settings, links or None)
    run.result = result
    run.error = error
    run.status = "failed" if error is not None else "completed"
    run.grouping_signature = sig
    run.chains_signature = chains_sig
    run.source_revision = dataset.revision or 0
    run.grouping_stale = False
    run.recompute_count = (run.recompute_count or 0) + 1
    run.last_recomputed_at = utc_stamp()
    session.commit()
    return run


def reconcile_dataset(session, dataset_id: int, *, actor_id: int | None = None) -> dict:
    """分组指纹有变的运行就地重算；已复核运行只标记并为已批准者派生新版。"""
    from src.models.dataset import Dataset

    dataset = session.get(Dataset, dataset_id)
    if dataset is None:
        raise LookupError("找不到来源台账")
    links = load_links(session, dataset_id)
    sig, _ = signatures_for_rows(dataset.rows, links)
    runs = list(session.scalars(select(Run).where(Run.dataset_id == dataset_id).order_by(Run.id)))
    effective = effective_approved_run(session, dataset_id)
    effective_id = effective.id if effective else None

    recomputed, spawned, marked_reviewed, superseded, unchanged = [], [], [], [], []
    for run in runs:
        if run.grouping_signature == sig:
            if run.grouping_stale:
                run.grouping_stale = False
            unchanged.append(run.id)
            continue
        review = session.get(Review, run.id)
        if review is None:
            result, error = calculate(dataset.rows, run.settings, links or None)
            run.result, run.error = result, error
            run.status = "failed" if error is not None else "completed"
            run.grouping_signature = sig
            run.grouping_stale = False
            run.source_revision = dataset.revision or 0
            run.recompute_count = (run.recompute_count or 0) + 1
            run.last_recomputed_at = utc_stamp()
            recomputed.append(run.id)
            continue

        run.grouping_stale = True
        if review.decision != "approved":
            marked_reviewed.append(run.id)
            continue
        if run.id != effective_id:
            # 已被更新获批版本取代的旧批准运行：保留历史，不再重复派生。
            superseded.append(run.id)
            continue

        # 生效中的已批版本分组过时：若已有未复核的派生版本则就地更新，否则新建待批版本。
        pending_child = session.scalar(
            select(Run).where(Run.recomputed_from_id == run.id).order_by(Run.id.desc())
        )
        if pending_child is not None and session.get(Review, pending_child.id) is None:
            if pending_child.grouping_signature != sig:
                result, error = calculate(dataset.rows, pending_child.settings, links or None)
                pending_child.result, pending_child.error = result, error
                pending_child.status = "failed" if error is not None else "completed"
                pending_child.grouping_signature = sig
                pending_child.grouping_stale = False
                pending_child.recompute_count = (pending_child.recompute_count or 0) + 1
                pending_child.last_recomputed_at = utc_stamp()
                recomputed.append(pending_child.id)
            marked_reviewed.append(run.id)
        else:
            result, error = calculate(dataset.rows, run.settings, links or None)
            child = Run(
                label=f"{run.label}（分组变更重算）"[:140],
                dataset_id=run.dataset_id,
                created_by=actor_id or run.created_by,
                created_at=utc_stamp(),
                settings=run.settings,
                result=result,
                error=error,
                status="failed" if error is not None else "completed",
                grouping_signature=sig,
                source_revision=dataset.revision or 0,
                grouping_stale=False,
                recompute_count=1,
                last_recomputed_at=utc_stamp(),
                recomputed_from_id=run.id,
            )
            session.add(child)
            session.flush()
            spawned.append(child.id)
            marked_reviewed.append(run.id)
    session.commit()
    return {
        "dataset_id": dataset_id,
        "current_signature": sig,
        "recomputed_run_ids": recomputed,
        "spawned_run_ids": spawned,
        "stale_reviewed_run_ids": marked_reviewed,
        "superseded_run_ids": superseded,
        "unchanged_run_ids": unchanged,
    }


# ---------------------------------------------------------------------------
# 补录载荷解析
# ---------------------------------------------------------------------------

_DATASET_ID_KEYS = ("dataset_id", "datasetId", "dataset", "datasets_id", "台账", "台账id", "台账编号")
_KEY_KEYS = ("idempotency_key", "idempotencyKey", "key", "request_key", "幂等键")


def _first_key(payload: dict, keys: tuple[str, ...]):
    wanted = {"".join(c for c in k.lower() if c not in " _-") for k in keys}
    for k, v in payload.items():
        norm = "".join(c for c in str(k).lower() if c not in " _-")
        if norm in wanted and v is not None:
            return v
    return None


def parse_supplement_payload(payload: Any) -> dict:
    """容忍多种 JSON 形态，抽出 dataset_id / 改号记录 / 台账行 / CSV / 幂等键。"""
    result = {"dataset_id": None, "entries": [], "rows": [], "csv": None, "idempotency_key": None}
    if isinstance(payload, list):
        result["entries"] = normalize_renumbers(payload)
        return result
    if not isinstance(payload, dict):
        return result

    result["dataset_id"] = _first_key(payload, _DATASET_ID_KEYS)
    result["idempotency_key"] = _first_key(payload, _KEY_KEYS)
    for csv_key in ("csv", "renumber_csv", "renumbers_csv", "content"):
        if isinstance(payload.get(csv_key), str) and ("," in payload[csv_key] or "\n" in payload[csv_key]):
            result["csv"] = payload[csv_key]
            break

    raw_entries = None
    for key in ("renumbers", "renumber_records", "renumber_links", "links", "edges",
                "changes", "records", "items", "data"):
        value = payload.get(key)
        if isinstance(value, list):
            raw_entries = value
            break
    if raw_entries is None:
        # 单条记录形态：payload 本身带 old_id/new_id。
        if normalize_renumbers(payload):
            raw_entries = [payload]
    if raw_entries is not None:
        result["entries"] = normalize_renumbers(raw_entries)

    for key in ("rows", "assembly_rows", "measurements", "ledger_rows"):
        if isinstance(payload.get(key), list):
            result["rows"] = payload[key]
            break
    return result


def read_renumber_csv(text: str) -> list[dict]:
    source = csv.DictReader(io.StringIO(text.removeprefix("﻿"), newline=""))
    rows = [dict(row) for row in source]
    return normalize_renumbers(rows)

def add_renumber_records(
    session, dataset, entries: list[dict], *, actor_id: int | None,
    idempotency_key: str | None = None, source: str = "supplement",
) -> tuple[list[RenumberRecord], bool]:
    if idempotency_key:
        existing = list(session.scalars(
            select(RenumberRecord).where(
                RenumberRecord.dataset_id == dataset.id,
                RenumberRecord.idempotency_key == idempotency_key,
            ).order_by(RenumberRecord.sequence, RenumberRecord.id)
        ).all())
        if existing:
            return existing, True

    last_seq = session.scalar(
        select(RenumberRecord.sequence)
        .where(RenumberRecord.dataset_id == dataset.id)
        .order_by(RenumberRecord.sequence.desc())
        .limit(1)
    ) or 0
    created: list[RenumberRecord] = []
    for entry in entries:
        last_seq += 1
        record = RenumberRecord(
            dataset_id=dataset.id,
            old_id=str(entry["old_id"]),
            new_id=str(entry["new_id"]),
            note=entry.get("note") or None,
            source=source,
            idempotency_key=idempotency_key,
            created_by=actor_id,
            created_at=utc_stamp(),
            sequence=last_seq,
            payload=entry,
        )
        session.add(record)
        created.append(record)
    session.flush()
    return created, False


def renumber_info(record: RenumberRecord) -> dict:
    return {
        'id': record.id,
        'dataset_id': record.dataset_id,
        'old_id': record.old_id,
        'new_id': record.new_id,
        'note': record.note,
        'source': record.source,
        'sequence': record.sequence,
        'created_at': record.created_at,
        'idempotency_key': record.idempotency_key,
    }


def apply_supplement(session, dataset, payload: Any, actor, *, forced_dataset_id: int | None = None,
                     idempotency_header: str | None = None) -> dict:
    """处理一次补录：可含改号记录、改号 CSV 或追加台账行，随后对账重算。"""
    import hashlib
    import json

    from src.domain.records import COLUMNS, normalize_rows

    parsed = parse_supplement_payload(payload)
    dataset_id = forced_dataset_id or parsed['dataset_id'] or getattr(dataset, 'id', None)
    if dataset is None or (dataset_id is not None and dataset.id != int(dataset_id)):
        from src.services.catalog import get_dataset

        dataset = get_dataset(session, int(dataset_id))

    lock = dataset_lock(dataset.id)
    with lock:
        idem_key = parsed['idempotency_key'] or idempotency_header
        if idem_key:
            prior = session.scalars(
                select(RenumberRecord).where(
                    RenumberRecord.dataset_id == dataset.id,
                    RenumberRecord.idempotency_key == idem_key,
                ).limit(1)
            ).first()
            if prior is not None:
                records = list(session.scalars(
                    select(RenumberRecord).where(
                        RenumberRecord.dataset_id == dataset.id,
                        RenumberRecord.idempotency_key == idem_key,
                    ).order_by(RenumberRecord.sequence, RenumberRecord.id)
                ))
                return {
                    'dataset_id': dataset.id,
                    'idempotent_retry': True,
                    'added_renumber_count': len(records),
                    'renumbers': [renumber_info(r) for r in records],
                    'appended_row_count': 0,
                    'reconcile': None,
                }

        entries = list(parsed['entries'])
        if parsed['csv']:
            entries.extend(read_renumber_csv(parsed['csv']))
        entries = normalize_renumbers(entries)

        appended_rows = 0
        if parsed['rows']:
            clean_rows = [{key: row.get(key) for key in COLUMNS if key in row} for row in parsed['rows']]
            merged = normalize_rows([*dataset.rows, *clean_rows])
            appended_rows = len(merged) - len(dataset.rows)
            dataset.rows = merged
            dataset.checksum = hashlib.sha256(
                json.dumps(merged, ensure_ascii=False, sort_keys=True, allow_nan=False).encode()
            ).hexdigest()

        records: list[RenumberRecord] = []
        if entries:
            records, _ = add_renumber_records(
                session, dataset, entries, actor_id=getattr(actor, 'id', None),
                idempotency_key=idem_key,
            )
        if entries or appended_rows:
            dataset.revision = (dataset.revision or 0) + 1
        session.commit()

        reconcile_report = reconcile_dataset(session, dataset.id, actor_id=getattr(actor, 'id', None))
        return {
            'dataset_id': dataset.id,
            'idempotent_retry': False,
            'added_renumber_count': len(records),
            'renumbers': [renumber_info(r) for r in records],
            'appended_row_count': appended_rows,
            'revision': dataset.revision,
            'reconcile': reconcile_report,
        }
