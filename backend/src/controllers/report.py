from fastapi.responses import Response

from src.services.grouping import is_stale_run
from src.services.reviews import review_info
from src.services.runs import export_table, get_run, run_info
from src.utils.csv_files import write_rows


def report_detail(session, run_id, actor):
    run, review = get_run(session, run_id, actor)
    stale = is_stale_run(session, run)
    info = run_info(run, review, effective=None)
    # 以当前台账+全部改号记录实时复核一次，避免持久化标记因任何旁路写入而滞后。
    info['stale'] = stale or info['stale']
    info['grouping_current'] = not stale
    return {**info, 'result': run.result, 'error': run.error,
            'review': review_info(review) if review else None}


def report_csv(session, run_id, key, actor):
    table = export_table(session, run_id, key, actor)
    return Response(write_rows(table['columns'], table['rows']), media_type='text/csv',
                    headers={'Content-Disposition': f'attachment; filename="run-{run_id}-{table["key"]}.csv"'})
