from fastapi import HTTPException
from sqlalchemy import select

from src.constants.workflow import RunStatus
from src.models.dataset import Dataset
from src.models.review import Review
from src.models.run import Run
from src.services.grouping import current_signature, dataset_lock
from src.utils.time import utc_stamp


def review_info(review):
    return {'run_id': review.run_id, 'decision': review.decision, 'note': review.note, 'created_at': review.created_at}


def submit(session, run_id, payload, actor):
    run = session.scalar(select(Run).where(Run.id == run_id))
    if not run:
        raise LookupError('找不到运行')
    if run.status != RunStatus.COMPLETED or session.get(Review, run_id):
        raise HTTPException(409, '仅可复核一次，且计算必须成功完成')

    # 与补录对账共用数据集锁，并把校验一直保持到复核落库：杜绝“检查时新鲜、
    # 落库前补录改变分组”的窗口，保证晚到的旧计算不能获批。
    dataset = session.get(Dataset, run.dataset_id)
    with dataset_lock(run.dataset_id):
        if run.grouping_signature and dataset is not None:
            latest = current_signature(session, dataset)
            if run.grouping_signature != latest:
                run.grouping_stale = True
                session.commit()
                raise HTTPException(
                    409,
                    '改号记录补录后分组已变化，这是基于旧分组的晚到计算，不能获批；'
                    '请采用已自动重算的运行或调用重算后再复核。'
                    '已批准的旧版本在新结果获批前继续有效。',
                )

        review = Review(run_id=run_id, reviewer_id=actor.id, decision=payload.decision,
                        note=payload.note, created_at=utc_stamp())
        session.add(review)
        session.commit()
    return review_info(review)
