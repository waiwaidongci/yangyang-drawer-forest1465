"""Domain entry point for the slide retest review workflow."""

from .audit import (
    excluded_groups_table,
    feature_table,
    grouping_basis_table,
    holdout_diagnostics,
    split_table,
    threshold_table,
)
from .chronology import batch_rows, partition_batches
from .fixtures import DATASET_NAME, demo_rows
from .forest import TREE_COUNT, failure_scores, fit_forest
from .policy import SETTINGS, parse_costs, select_threshold
from .records import COLUMNS, FIELDS, normalize_rows
from .renumbering import freshness_signature, pick_renumber_argument


def _extract_renumbers(renumbers, kwargs):
    if renumbers is not None:
        return renumbers
    return pick_renumber_argument(kwargs)


SPEC = {
    "columns": COLUMNS,
    "fields": FIELDS,
    "settings": SETTINGS,
    "modules": {"datasets": "装配来数", "runs": "分诊运行", "results": "返测顺序", "reviews": "检验复核"},
    "limitation": "适用于带末检确认的归档批次回放。得分未经概率校准，厂线部署前须另做前瞻验证。",
    "dataset_name": DATASET_NAME,
    "recommendation": "按留出批次返测顺序单核查优先返测件，交班时复核漏报与误报代价。",
    "renumber_columns": {
        "old_id": "改号前滑轨总成编号",
        "new_id": "改号后滑轨总成编号",
        "note": "改号原因/备注（可选）",
    },
}


def analyze(rows: list[dict], settings: dict, renumbers=None, **kwargs) -> dict:
    renumbers = _extract_renumbers(renumbers, kwargs)
    records = normalize_rows(rows)
    costs = parse_costs(settings)
    partition = partition_batches(records, renumbers)
    training = batch_rows(partition.training)
    validation = batch_rows(partition.validation)

    forest = fit_forest(training)
    decision = select_threshold(failure_scores(forest, validation), [row["failed"] for row in validation], costs)

    holdout = batch_rows(partition.holdout)
    metrics, tables, warnings = holdout_diagnostics(
        holdout, failure_scores(forest, holdout), decision.chosen, costs,
    )
    if decision.chosen.threshold is None:
        warnings.append("验证集最省代价的规则为全不标记，留出装配件均进入常规末检队列。")

    result_tables = [*tables, split_table(partition), threshold_table(decision), feature_table(forest)]

    has_chain_groups = bool(partition.groups)
    grouping_info = None
    if renumbers is not None:
        # 即使没有跨批边，也输出分组依据，方便复核晚到改号记录是否已纳入。
        result_tables.append(grouping_basis_table(partition))
        excluded_table = excluded_groups_table(partition)
        if excluded_table is not None:
            result_tables.append(excluded_table)
        stage_batches = partition.stage_batches() if has_chain_groups else {
            "training": [b.batch_id for b in partition.training],
            "validation": [b.batch_id for b in partition.validation],
            "holdout": [b.batch_id for b in partition.holdout],
            "excluded": [b.batch_id for b in partition.excluded],
        }
        grouping_info = {
            "renumber_record_count": len(renumbers) if isinstance(renumbers, (list, tuple)) else None,
            "cross_batch_edges": len(partition.renumber_edges),
            "within_batch_edges": len(partition.within_batch_renumbers),
            "unresolved_edges": list(partition.unresolved_renumbers),
            "group_count": len(partition.groups) if has_chain_groups else len(stage_batches["training"]) + len(stage_batches["validation"]) + len(stage_batches["holdout"]),
            "stages": stage_batches,
            "basis": list(partition.basis),
            "exclusion_reasons": list(partition.exclusion_reasons),
            "selection": partition.selection,
            "signature": freshness_signature(records, renumbers, stage_batches),
        }
        if partition.exclusion_reasons:
            total_excluded = sum(item["row_count"] for item in partition.exclusion_reasons)
            warnings.append(
                f"有 {len(partition.exclusion_reasons)} 个改号链整组、共 {total_excluded} 条测读"
                "因末检时间无法隔离而整组排除，详见“整组排除清单与原因”和“改号链分组依据与排除说明”。"
            )
        if partition.unresolved_renumbers:
            warnings.append(
                f"有 {len(partition.unresolved_renumbers)} 条改号记录引用的编号暂不在台账中，"
                "已登记但尚未影响装配批分组；补齐对应台账后会自动纳入。"
            )

    summary = (
        f"使用 {len(partition.training)} 个早期批次的 {len(training)} 条记录训练 {TREE_COUNT} 棵树。"
        f"在随后 {len(partition.validation)} 个批次的 {len(validation)} 条记录中按误报和漏报代价定阈，"
        f"验证集最低代价为 {decision.chosen.cost} 等效分钟。"
        f"最后 {len(partition.holdout)} 个批次的 {len(holdout)} 条记录用于留出评估和返测对账。"
    )
    if has_chain_groups:
        linked = sum(1 for group in partition.groups if group.batch_count > 1)
        summary += (
            f"已纳入改号记录：{len(partition.groups)} 个整组中有 {linked} 个由改号链串联多个装配批，"
            "同链装配批整组进入同一阶段。"
        )
        if partition.excluded:
            summary += (
                f"为满足末检时间隔离，整组排除 {len(partition.excluded_groups)} 组、"
                f"{sum(len(b.rows) for b in partition.excluded)} 条测读，"
                "当前划法在所有合法划法中保留测读最多。"
            )

    result = {
        "summary": summary,
        "metrics": metrics,
        "tables": result_tables,
        "warnings": warnings,
    }
    if grouping_info is not None:
        result["grouping"] = grouping_info
        # 顶层冗余键，方便复核与外部检查直接读取分组依据和排除原因。
        result["grouping_basis"] = grouping_info["basis"]
        result["exclusion_reasons"] = grouping_info["exclusion_reasons"]
        result["exclusions"] = grouping_info["exclusion_reasons"]
        result["group_assignment"] = grouping_info["stages"]
    return result
