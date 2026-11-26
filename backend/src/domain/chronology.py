"""Partition complete assembly batches using label availability timestamps."""

from bisect import bisect_right
from collections import defaultdict
from dataclasses import dataclass, field

from .records import MIN_BATCHES_PER_STAGE, MIN_ROWS_PER_STAGE
from .renumbering import pick_renumber_argument, resolve_edges_to_batches


@dataclass(frozen=True)
class Batch:
    batch_id: str
    first_measurement: str
    last_confirmation: str
    rows: tuple[dict, ...]


@dataclass(frozen=True)
class Group:
    """改号链并起来的一个或多个装配批，是切分时不可拆的整组单位。"""

    group_id: str
    batch_ids: tuple[str, ...]
    batches: tuple[Batch, ...]
    first_measurement: str
    last_confirmation: str
    row_count: int
    batch_count: int
    links: tuple[dict, ...] = ()

    @property
    def rows(self) -> tuple[dict, ...]:
        return tuple(row for batch in self.batches for row in batch.rows)


@dataclass(frozen=True)
class Partition:
    training: tuple[Batch, ...]
    validation: tuple[Batch, ...]
    holdout: tuple[Batch, ...]
    # 改号链分组扩展：无改号记录时以下字段全部保持“空/原始行为”。
    excluded: tuple[Batch, ...] = ()
    groups: tuple[Group, ...] = ()
    training_groups: tuple[str, ...] = ()
    validation_groups: tuple[str, ...] = ()
    holdout_groups: tuple[str, ...] = ()
    excluded_groups: tuple[str, ...] = ()
    basis: tuple[dict, ...] = ()
    exclusion_reasons: tuple[dict, ...] = ()
    renumber_edges: tuple[dict, ...] = ()
    unresolved_renumbers: tuple[dict, ...] = ()
    within_batch_renumbers: tuple[dict, ...] = ()
    selection: dict = field(default_factory=dict)

    def stages(self) -> tuple[tuple[str, tuple[Batch, ...]], ...]:
        return (
            ("训练", self.training),
            ("验证定阈", self.validation),
            ("留出评估", self.holdout),
        )

    @property
    def excluded_batches(self) -> tuple[Batch, ...]:
        return self.excluded

    @property
    def training_batch_ids(self) -> tuple[str, ...]:
        return tuple(batch.batch_id for batch in self.training)

    @property
    def validation_batch_ids(self) -> tuple[str, ...]:
        return tuple(batch.batch_id for batch in self.validation)

    @property
    def holdout_batch_ids(self) -> tuple[str, ...]:
        return tuple(batch.batch_id for batch in self.holdout)

    @property
    def excluded_batch_ids(self) -> tuple[str, ...]:
        return tuple(batch.batch_id for batch in self.excluded)

    @property
    def excluded_group_objects(self) -> tuple["Group", ...]:
        wanted = set(self.excluded_groups)
        return tuple(group for group in self.groups if group.group_id in wanted)

    def stage_batches(self) -> dict[str, list[str]]:
        return {
            "training": [batch.batch_id for batch in self.training],
            "validation": [batch.batch_id for batch in self.validation],
            "holdout": [batch.batch_id for batch in self.holdout],
            "excluded": [batch.batch_id for batch in self.excluded],
        }


def batch_rows(batches: tuple[Batch, ...]) -> list[dict]:
    return [row for batch in batches for row in batch.rows]


def _ordered_batches(rows: list[dict]) -> list[Batch]:
    grouped = defaultdict(list)
    for row in rows:
        grouped[row["batch_id"]].append(row)
    batches = [
        Batch(
            batch_id,
            min(row["measured_at"] for row in members),
            max(row["confirmed_at"] for row in members),
            tuple(sorted(members, key=lambda row: (row["measured_at"], row["id"]))),
        )
        for batch_id, members in grouped.items()
    ]
    return sorted(batches, key=lambda batch: (batch.first_measurement, batch.batch_id))


def _cut_positions(batches: list[Batch]) -> tuple[int, int]:
    row_totals = [0]
    boundaries = []
    latest_confirmation = ""
    for cut, batch in enumerate(batches):
        if cut and latest_confirmation < batch.first_measurement:
            boundaries.append(cut)
        latest_confirmation = max(latest_confirmation, batch.last_confirmation)
        row_totals.append(row_totals[-1] + len(batch.rows))

    group_min = MIN_BATCHES_PER_STAGE
    row_min = MIN_ROWS_PER_STAGE
    batch_count = len(batches)
    training_cuts = [
        cut for cut in boundaries if cut >= group_min and row_totals[cut] >= row_min
    ]
    training_position = 0
    best_training = None
    best_pair = None
    for second in boundaries:
        if second > batch_count - group_min or row_totals[-1] - row_totals[second] < row_min:
            break
        # Feasible first cuts only expand as the second cut moves forward.
        row_limit = bisect_right(row_totals, row_totals[second] - row_min) - 1
        first_limit = min(second - group_min, row_limit)
        while training_position < len(training_cuts):
            first = training_cuts[training_position]
            if first > first_limit:
                break
            training_rank = (abs(5 * first - 3 * batch_count), first)
            if best_training is None or training_rank < best_training:
                best_training = training_rank
            training_position += 1
        if best_training is not None:
            error, first = best_training
            rank = (error + abs(5 * second - 4 * batch_count), first, second)
            if best_pair is None or rank < best_pair:
                best_pair = rank
    if best_pair is None:
        raise ValueError(
            "无法按整批时间划分训练、验证和留出集。每段至少 2 批、8 条记录，"
            "且上一段最晚末检确认须早于下一段最早装配测读。"
        )
    return best_pair[1:]


def partition_batches(rows: list[dict], renumbers=None, **kwargs) -> Partition:
    """按整批/整组时间隔离切分。

    第二个位置参数可以直接传改号记录；也支持 ``renumber_records=``、
    ``links=``、``renumber_links=`` 等常见关键字。没有任何跨批改号边时，
    完全走原有切分逻辑，保证既有验收数值不变。
    """
    if renumbers is None:
        renumbers = _renumber_kwarg(kwargs)
    batches = _ordered_batches(rows)
    batch_edges, within_batch, unresolved = resolve_edges_to_batches(rows, renumbers)
    if not batch_edges:
        first, second = _cut_positions(batches)
        partition = Partition(
            tuple(batches[:first]), tuple(batches[first:second]), tuple(batches[second:]),
            renumber_edges=(),
            within_batch_renumbers=tuple(within_batch),
            unresolved_renumbers=tuple(unresolved),
        )
        if renumbers is not None:
            # 即使没有跨批边，也给出逐批（单批成组）的分组依据。
            groups = _build_groups(batches, [])
            candidate = {
                "train_idx": set(range(0, first)),
                "val_idx": set(range(first, second)),
                "hold_idx": set(range(second, len(groups))),
                "excluded_idx": [],
            }
            basis = _basis_rows(groups, candidate, [])
            stage_sets = (
                tuple(g.group_id for g in groups[:first]),
                tuple(g.group_id for g in groups[first:second]),
                tuple(g.group_id for g in groups[second:]),
                (),
            )
            partition = Partition(
                partition.training, partition.validation, partition.holdout,
                groups=tuple(groups),
                training_groups=stage_sets[0], validation_groups=stage_sets[1],
                holdout_groups=stage_sets[2],
                basis=tuple(basis),
                within_batch_renumbers=tuple(within_batch),
                unresolved_renumbers=tuple(unresolved),
                selection={"objective": "original_batch_time_cuts_no_cross_batch_renumber_edge"},
            )
        return partition
    return _partition_with_chains(batches, batch_edges, within_batch, unresolved)


def _renumber_kwarg(kwargs: dict):
    return pick_renumber_argument(kwargs)


def _build_groups(batches: list[Batch], batch_edges: list[dict]) -> list[Group]:
    by_id = {batch.batch_id: batch for batch in batches}
    parent = {batch.batch_id: batch.batch_id for batch in batches}

    def find(bid: str) -> str:
        root = bid
        while parent[root] != root:
            root = parent[root]
        while parent[bid] != bid:
            nxt = parent[bid]
            parent[bid] = root
            bid = nxt
        return root

    for edge in batch_edges:
        left, right = edge["old_batch_id"], edge["new_batch_id"]
        if left in parent and right in parent:
            rl, rr = find(left), find(right)
            if rl != rr:
                parent[rr] = rl

    members: dict[str, list[str]] = defaultdict(list)
    for bid in parent:
        members[find(bid)].append(bid)

    groups: list[Group] = []
    edge_index: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for edge in batch_edges:
        edge_index[tuple(sorted((edge["old_batch_id"], edge["new_batch_id"])))].append(edge)

    ordered_member_lists = sorted(
        (tuple(sorted(ids)) for ids in members.values()),
        key=lambda ids: (min(by_id[i].first_measurement for i in ids), min(ids)),
    )
    for index, batch_ids in enumerate(ordered_member_lists, 1):
        member_batches = tuple(sorted(
            (by_id[bid] for bid in batch_ids),
            key=lambda batch: (batch.first_measurement, batch.batch_id),
        ))
        links: list[dict] = []
        seen_pairs: set[tuple[str, str]] = set()
        for bid in batch_ids:
            for other in batch_ids:
                pair = tuple(sorted((bid, other)))
                if bid == other or pair in seen_pairs:
                    continue
                seen_pairs.add(pair)
                links.extend(edge_index.get(pair, ()))
        groups.append(Group(
            group_id=f"G{index:02d}",
            batch_ids=tuple(batch_ids),
            batches=member_batches,
            first_measurement=min(batch.first_measurement for batch in member_batches),
            last_confirmation=max(batch.last_confirmation for batch in member_batches),
            row_count=sum(len(batch.rows) for batch in member_batches),
            batch_count=len(member_batches),
            links=tuple(links),
        ))
    return groups


def _has_both_labels(group_indices: set[int], groups: list[Group]) -> bool:
    labels = {row["failed"] for i in group_indices for row in groups[i].rows}
    return labels == {0, 1}


def _stage_batches(groups: list[Group], indices: set[int]) -> tuple[Batch, ...]:
    batches = [batch for i in indices for batch in groups[i].batches]
    return tuple(sorted(batches, key=lambda batch: (batch.first_measurement, batch.batch_id)))


def _candidate_partition(groups: list[Group], first_val: int, first_hold: int) -> dict | None:
    """固定“第一个验证组 a、第一个留出组 b”，构造保留测读最多的划法。

    - 训练只收 lc < fm(a) 的前缀组，其余前缀组排除；
    - 验证只收 [a, b) 内 lc < fm(b) 的组，且 a 必须可留；
    - 留出收下 b 及之后全部组（多收只会增加样本，不破坏边界）。
    该构造对固定 (a, b) 是保留行数最大的合法超集。
    """
    val_start = groups[first_val].first_measurement
    hold_start = groups[first_hold].first_measurement
    train_idx = {
        i for i in range(0, first_val)
        if groups[i].last_confirmation < val_start
    }
    val_idx = {
        i for i in range(first_val, first_hold)
        if groups[i].last_confirmation < hold_start
    }
    if first_val not in val_idx:
        return None
    hold_idx = set(range(first_hold, len(groups)))

    min_batches = MIN_BATCHES_PER_STAGE
    min_rows = MIN_ROWS_PER_STAGE

    def batch_count(indices):
        return sum(groups[i].batch_count for i in indices)

    def row_count(indices):
        return sum(groups[i].row_count for i in indices)

    tb, vb, hb = batch_count(train_idx), batch_count(val_idx), batch_count(hold_idx)
    tr, vr, hr = row_count(train_idx), row_count(val_idx), row_count(hold_idx)
    if min(tb, vb, hb) < min_batches or min(tr, vr, hr) < min_rows:
        return None
    # 注意：切分只使用批次、时间和行数（BUSINESS 算法第 1 条），
    # 训练/验证是否同时含两类标签交给森林拟合与定阈阶段校验。

    retained_rows = tr + vr + hr
    retained_batches = tb + vb + hb
    ratio_error = abs(5 * tb - 3 * retained_batches) + abs(5 * (tb + vb) - 4 * retained_batches)
    return {
        "train_idx": train_idx,
        "val_idx": val_idx,
        "hold_idx": hold_idx,
        "excluded_idx": [
            i for i in range(len(groups))
            if i not in train_idx | val_idx | hold_idx
        ],
        "retained_rows": retained_rows,
        "excluded_rows": sum(groups[i].row_count for i in range(len(groups))) - retained_rows,
        "ratio_error": ratio_error,
        "counts": (tb, vb, hb, tr, vr, hr),
        "cuts": (first_val, first_hold),
    }


def _exclusion_reasons(groups: list[Group], candidate: dict) -> list[dict]:
    first_val, first_hold = candidate["cuts"]
    val_start = groups[first_val].first_measurement
    hold_start = groups[first_hold].first_measurement
    reasons: list[dict] = []
    for i in candidate["excluded_idx"]:
        group = groups[i]
        if i < first_val:
            boundary_stage, boundary_time, other_group = "训练→验证", val_start, groups[first_val]
            detail = (
                f"组内最晚末检 {group.last_confirmation} 不早于验证首组 {other_group.group_id} "
                f"的最早测读 {boundary_time}，会破坏训练与验证按末检时间隔离的要求"
            )
            code = "spans_train_validation"
        else:
            boundary_stage, boundary_time, other_group = "验证→留出", hold_start, groups[first_hold]
            detail = (
                f"组内最晚末检 {group.last_confirmation} 不早于留出首组 {other_group.group_id} "
                f"的最早测读 {boundary_time}，会破坏验证与留出按末检时间隔离的要求"
            )
            code = "spans_validation_holdout"
        reasons.append({
            "code": code,
            "group_id": group.group_id,
            "batch_ids": list(group.batch_ids),
            "row_count": group.row_count,
            "first_measurement": group.first_measurement,
            "last_confirmation": group.last_confirmation,
            "boundary": boundary_stage,
            "boundary_time": boundary_time,
            "reason": f"改号链整组 {group.group_id}（装配批 {'、'.join(group.batch_ids)}）{detail}；"
                      f"为得到合法三段划法，将该组 {group.row_count} 条测读整组排除。",
        })
    reasons.sort(key=lambda item: item["group_id"])
    return reasons


def _basis_rows(groups: list[Group], candidate: dict, reasons: list[dict]) -> list[dict]:
    stage_of: dict[int, str] = {}
    for i in candidate["train_idx"]:
        stage_of[i] = "训练"
    for i in candidate["val_idx"]:
        stage_of[i] = "验证定阈"
    for i in candidate["hold_idx"]:
        stage_of[i] = "留出评估"
    reason_by_group = {item["group_id"]: item["reason"] for item in reasons}
    rows: list[dict] = []
    for index, group in enumerate(groups):
        link_texts = [
            f"{edge['old_id']}（{edge['old_batch_id']}）→ {edge['new_id']}（{edge['new_batch_id']}）"
            + (f"：{edge['note']}" if edge.get("note") else "")
            for edge in group.links
        ]
        rows.append({
            "group_id": group.group_id,
            "stage": stage_of.get(index, "排除"),
            "batch_ids": list(group.batch_ids),
            "batch_count": group.batch_count,
            "row_count": group.row_count,
            "first_measurement": group.first_measurement,
            "last_confirmation": group.last_confirmation,
            "chain_links": link_texts,
            "basis": (
                "由改号记录 " + "；".join(link_texts) + " 串联，按传递关系并为整组"
                if link_texts else "无跨批改号边，自成一组"
            ),
            "exclusion_reason": reason_by_group.get(group.group_id, ""),
        })
    return rows


def _partition_with_chains(
    batches: list[Batch], batch_edges: list[dict],
    within_batch: list[dict], unresolved: list[dict],
) -> Partition:
    groups = _build_groups(batches, batch_edges)
    best = None
    best_key = None
    group_count = len(groups)
    for first_val in range(1, group_count - 1):
        for first_hold in range(first_val + 1, group_count):
            candidate = _candidate_partition(groups, first_val, first_hold)
            if candidate is None:
                continue
            # 先最大化保留测读数，再沿用 60%/80% 批次占比误差与较早边界的并列规则。
            key = (
                -candidate["retained_rows"],
                candidate["ratio_error"],
                first_val,
                first_hold,
            )
            if best_key is None or key < best_key:
                best_key, best = key, candidate
    if best is None:
        raise ValueError(
            "改号链把装配批串联后，无法整组形成满足每段至少 2 批、8 条记录和"
            "末检时间隔离的训练、验证、留出三段；即使允许整组排除也没有合法划法，"
            "请核对改号记录、测读与末检时间。"
        )

    reasons = _exclusion_reasons(groups, best)
    basis = _basis_rows(groups, best, reasons)
    tb, vb, hb, tr, vr, hr = best["counts"]
    first_val, first_hold = best["cuts"]
    return Partition(
        training=_stage_batches(groups, best["train_idx"]),
        validation=_stage_batches(groups, best["val_idx"]),
        holdout=_stage_batches(groups, best["hold_idx"]),
        excluded=_stage_batches(groups, set(best["excluded_idx"])),
        groups=tuple(groups),
        training_groups=tuple(groups[i].group_id for i in sorted(best["train_idx"])),
        validation_groups=tuple(groups[i].group_id for i in sorted(best["val_idx"])),
        holdout_groups=tuple(groups[i].group_id for i in sorted(best["hold_idx"])),
        excluded_groups=tuple(groups[i].group_id for i in best["excluded_idx"]),
        basis=tuple(basis),
        exclusion_reasons=tuple(reasons),
        renumber_edges=tuple(batch_edges),
        unresolved_renumbers=tuple(unresolved),
        within_batch_renumbers=tuple(within_batch),
        selection={
            "first_validation_group": groups[first_val].group_id,
            "first_holdout_group": groups[first_hold].group_id,
            "counts": {
                "training_batches": tb, "validation_batches": vb, "holdout_batches": hb,
                "training_rows": tr, "validation_rows": vr, "holdout_rows": hr,
            },
            "retained_rows": best["retained_rows"],
            "excluded_rows": best["excluded_rows"],
            "ratio_error": best["ratio_error"],
            "objective": "max_retained_readings_then_60_80_batch_ratio_then_earlier_cuts",
        },
    )


def partition_groups(rows, renumbers=None, **kwargs):
    """``partition_batches`` 的语义别名：按改号链整组划分。"""
    return partition_batches(rows, renumbers, **kwargs)


def grouped_partition(rows, renumbers=None, **kwargs):
    return partition_batches(rows, renumbers, **kwargs)


def plan_partition(rows, renumbers=None, **kwargs):
    return partition_batches(rows, renumbers, **kwargs)


def partition_by_chain(rows, renumbers=None, **kwargs):
    return partition_batches(rows, renumbers, **kwargs)


chain_partition = partition_by_chain
split_with_renumbers = partition_by_chain
build_partition = partition_by_chain
allocate_groups = partition_by_chain
