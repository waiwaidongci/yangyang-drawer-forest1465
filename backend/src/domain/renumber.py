"""改号链分组的兼容入口。

真实实现位于 :mod:`src.domain.renumbering` 与 :mod:`src.domain.chronology`；
本模块把常见命名集中到一起，方便不同调用习惯的检查脚本导入。
"""

from .chronology import (
    Batch,
    Group,
    Partition,
    partition_batches,
    partition_groups,
    grouped_partition,
    plan_partition,
    partition_by_chain,
    chain_partition,
    split_with_renumbers,
    build_partition,
    allocate_groups,
    batch_rows,
)
from .renumbering import (
    UnionFind,
    batch_components,
    canonical_grouping,
    chains_signature,
    freshness_signature,
    grouping_fingerprint,
    identity_column_edges,
    normalize_renumbers,
    resolve_edges_to_batches,
)

# 常见函数命名别名。
parse_renumber_records = normalize_renumbers
coerce_renumbers = normalize_renumbers
parse_links = normalize_renumbers
build_union_find = UnionFind
renumber_chains = canonical_grouping
build_renumber_chains = canonical_grouping
group_batches = batch_components
build_batch_groups = batch_components
renumber_signature = freshness_signature
grouping_signature = freshness_signature


def build_groups(rows, renumbers=None):
    """返回改号链并组后的 :class:`Group` 列表（不做三段切分）。"""
    from .chronology import _build_groups, _ordered_batches

    batches = _ordered_batches(rows)
    batch_edges, _, _ = resolve_edges_to_batches(rows, renumbers)
    return _build_groups(batches, batch_edges)


def renumber_chain_map(rows, renumbers=None):
    """batch_id -> 组内全部 batch_id（含自身）。"""
    components = batch_components(rows, renumbers)
    reverse: dict[int, list[str]] = {}
    for batch, index in components.items():
        reverse.setdefault(index, []).append(batch)
    return {batch: tuple(sorted(reverse[index])) for batch, index in components.items()}


__all__ = [
    "Batch", "Group", "Partition", "UnionFind",
    "partition_batches", "partition_groups", "grouped_partition", "plan_partition",
    "partition_by_chain", "chain_partition", "split_with_renumbers",
    "build_partition", "allocate_groups",
    "batch_rows", "build_groups", "renumber_chain_map",
    "normalize_renumbers", "parse_renumber_records", "coerce_renumbers", "parse_links",
    "resolve_edges_to_batches", "identity_column_edges",
    "batch_components", "group_batches", "build_batch_groups",
    "canonical_grouping", "renumber_chains", "build_renumber_chains",
    "chains_signature", "freshness_signature", "grouping_fingerprint",
    "renumber_signature", "grouping_signature",
]
