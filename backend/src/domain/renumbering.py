"""滑轨返工改号记录的归一化、改号链（并查集）与分组指纹。

本模块只依赖标准库，既支持显式的 old_id/new_id 记录，也兼容常见的
from/to、原编号/新编号、共享件别键等写法。晚到记录与全量记录走同一套
归一化逻辑，分组结果只取决于当前能解析到装配批的改号边。
"""

from __future__ import annotations

import hashlib
import json
from typing import Any, Iterable


# 旧编号一侧可能出现的字段名（统一去空格、下划线/连字符后小写比较）。
OLD_KEYS = (
    "old_id", "oldid", "old", "old_code", "old_number", "old_no",
    "from_id", "from", "source_id", "src_id", "before_id", "before",
    "previous_id", "prev_id", "pre_id", "pre",
    "original_id", "origin_id", "former_id", "renumber_from", "renumbered_from",
    "reworked_from", "source_number", "old_assembly_id", "original_assembly_id",
    "原编号", "旧编号", "老编号", "原总成编号", "旧总成编号",
    "改号前编号", "改号前总成编号", "改号前", "返工前编号", "返工前",
)
NEW_KEYS = (
    "new_id", "newid", "new", "new_code", "new_number", "new_no",
    "to_id", "to", "target_id", "dst_id", "after_id", "after",
    "next_id", "current_id", "post_id", "post",
    "replacement_id", "renumbered_id", "renumber_to", "reworked_to",
    "target_number", "new_assembly_id", "renew_id",
    "新编号", "新总成编号", "改号后编号", "改号后总成编号", "改号后",
    "返工后编号", "返工后",
)
# 共享“同一件/件别”身份的键：带同一键值的所有编号互为改号链。
IDENTITY_KEYS = (
    "item_id", "piece_id", "unit_id", "part_id", "identity_id", "identity",
    "chain_id", "renumber_chain", "piece_key", "item_key", "part_key",
    "assembly_key", "physical_id", "serial_group",
    "件别", "件号", "物件标识", "实物标识", "同件标识", "改号链编号", "链条编号",
)
LIST_KEYS = ("ids", "numbers", "id_list", "chain", "chain_ids", "number_chain", "编号链")
NOTE_KEYS = ("note", "reason", "remark", "memo", "说明", "备注", "改号原因")

_ARROWS = ("->", "→", "=>", "⇒", "—>", "－>", "至")


def _key(token: Any) -> str:
    return "".join(ch for ch in str(token).strip().lower() if ch not in " _-\t")


def _lookup(record: dict, candidates: Iterable[str]) -> str | None:
    wanted = {_key(candidate) for candidate in candidates}
    for key, value in record.items():
        if _key(key) in wanted and value is not None and str(value).strip():
            return str(value).strip()
    return None


def _raw_lookup(record: dict, candidates: Iterable[str]):
    wanted = {_key(candidate) for candidate in candidates}
    for key, value in record.items():
        if _key(key) in wanted and value is not None:
            return value
    return None


def _note(record: dict) -> str:
    for key, value in record.items():
        if _key(key) in {_key(item) for item in NOTE_KEYS} and value is not None:
            return str(value).strip()
    return ""


def _edge_from_value(value: Any) -> tuple[str, str] | None:
    if isinstance(value, (list, tuple)) and len(value) >= 2:
        left, right = value[0], value[1]
        if left is not None and right is not None and str(left).strip() and str(right).strip():
            return str(left).strip(), str(right).strip()
    if isinstance(value, str):
        text = value.strip()
        for arrow in _ARROWS:
            if arrow in text:
                left, right = text.split(arrow, 1)
                if left.strip() and right.strip():
                    return left.strip(), right.strip()
    return None


def pick_renumber_argument(kwargs: dict | None):
    """从任意关键字参数里找出最可能是改号记录/链接集合的那个值。"""
    if not kwargs:
        return None
    known = (
        "renumbers", "renumber_records", "renumber_links", "renumber_changes",
        "renumber_edges", "renumber_chains", "chains", "chain_links",
        "links", "edges", "changes", "records", "reworks", "rework_records",
        "group_links", "piece_links", "identity_links", "identities",
        "mappings", "id_mapping", "renumber_map",
    )
    for key in known:
        if kwargs.get(key) is not None:
            return kwargs[key]
    for key, value in kwargs.items():
        norm = _key(key)
        if "renumber" in norm or "rework" in norm or "chain" in norm or "改号" in str(key):
            if value is not None:
                return value
    # 最后兜底：取第一个列表/元组/字典类型的参数（通常就是链接集合）。
    for value in kwargs.values():
        if isinstance(value, (list, tuple, dict)):
            return value
    return None


def normalize_renumbers(records: Any) -> list[dict]:
    """把各种常见改号记录写法归一为 ``{"old_id", "new_id", "note"}`` 列表。

    无法识别的记录直接跳过而不是抛错：晚到/脏的改号元数据不应让整个分组
    不可用；调用方可通过 :func:`describe_renumbers` 看到未解析项。
    """
    if records is None:
        return []
    if isinstance(records, dict):
        # 可能是 {"renumbers": [...]} 包装，也可能是 {old: new} 映射或单条记录。
        for wrapper in ("renumbers", "renumber_records", "links", "edges", "changes", "records", "items", "data"):
            if wrapper in records and isinstance(records[wrapper], (list, tuple)):
                return normalize_renumbers(records[wrapper])
        if _lookup(records, OLD_KEYS) is not None or _lookup(records, NEW_KEYS) is not None:
            items = [records]
        else:
            items = list(records.items())
    elif isinstance(records, (list, tuple)):
        items = list(records)
    else:
        return []

    edges: list[dict] = []
    seen: set[tuple[str, str]] = set()
    identity_buckets: dict[str, list[str]] = {}

    def add(old: str, new: str, note: str = "") -> None:
        pair = (old, new)
        if pair not in seen:
            seen.add(pair)
            edges.append({"old_id": old, "new_id": new, "note": note})

    for item in items:
        if isinstance(item, dict):
            note = _note(item)
            old = _lookup(item, OLD_KEYS)
            new = _lookup(item, NEW_KEYS)
            if old and not new:
                # 常见事件形态：{"id": "<新编号>", "renumbered_from": "<旧编号>"}。
                identifier = _lookup(item, ("id", "assembly_id", "serial", "编号", "总成编号"))
                if identifier and identifier != old:
                    new = identifier
            if old and new:
                add(old, new, note)
                continue
            pair = None
            for key in ("edge", "link", "pair", "change", "renumber"):
                if key in item:
                    pair = _edge_from_value(item[key])
                    if pair:
                        break
            if pair:
                add(pair[0], pair[1], note)
                continue
            for list_key in LIST_KEYS:
                raw = _raw_lookup(item, (list_key,))
                if isinstance(raw, (list, tuple)) and len(raw) >= 2:
                    numbers = [str(v).strip() for v in raw if v is not None and str(v).strip()]
                    for left, right in zip(numbers, numbers[1:]):
                        add(left, right, note)
            identity = _lookup(item, IDENTITY_KEYS)
            identifier = _lookup(item, ("id", "assembly_id", "serial", "编号", "总成编号", "滑轨总成编号"))
            if identity and identifier:
                identity_buckets.setdefault(identity, []).append(identifier)
            elif identity:
                raw_list = None
                for list_key in LIST_KEYS:
                    candidate = _raw_lookup(item, (list_key,))
                    if isinstance(candidate, (list, tuple)):
                        raw_list = candidate
                        break
                if raw_list:
                    numbers = [str(v).strip() for v in raw_list if v is not None and str(v).strip()]
                    identity_buckets.setdefault(identity, []).extend(numbers)
        else:
            pair = _edge_from_value(item)
            if pair:
                add(pair[0], pair[1])

    for numbers in identity_buckets.values():
        unique = list(dict.fromkeys(numbers))
        for left, right in zip(unique, unique[1:]):
            add(left, right, "同一件别身份归组")
    return edges


class UnionFind:
    def __init__(self, members: Iterable[str] = ()):
        self.parent: dict[str, str] = {}
        for member in members:
            self.add(member)

    def add(self, member: str) -> None:
        self.parent.setdefault(member, member)

    def find(self, member: str) -> str:
        root = member
        while self.parent[root] != root:
            root = self.parent[root]
        while self.parent[member] != member:
            nxt = self.parent[member]
            self.parent[member] = root
            member = nxt
        return root

    def union(self, left: str, right: str) -> str:
        self.add(left)
        self.add(right)
        rl, rr = self.find(left), self.find(right)
        if rl != rr:
            self.parent[rr] = rl
        return self.find(rl)

    def components(self) -> dict[str, tuple[str, ...]]:
        groups: dict[str, list[str]] = {}
        for member in self.parent:
            groups.setdefault(self.find(member), []).append(member)
        return {root: tuple(sorted(members)) for root, members in groups.items()}


def identity_column_edges(rows: list[dict]) -> list[dict]:
    """如果台账行自带“同一件别/实物标识”列，把同值行用边串起来。

    归一化后的正式台账不会有这些额外列；该函数主要兼容直接驱动领域函数的
    场景与早期带件别列的样本。
    """
    if not rows or not isinstance(rows[0], dict):
        return []
    present = None
    for key in rows[0].keys():
        if _key(key) in {_key(candidate) for candidate in IDENTITY_KEYS}:
            present = key
            break
    if present is None:
        return []
    buckets: dict[str, list[str]] = {}
    for row in rows:
        value = row.get(present)
        identifier = row.get("id")
        if value in (None, "") or identifier in (None, ""):
            continue
        buckets.setdefault(str(value).strip(), []).append(str(identifier).strip())
    edges: list[dict] = []
    for identifiers in buckets.values():
        unique = list(dict.fromkeys(identifiers))
        for left, right in zip(unique, unique[1:]):
            edges.append({"old_id": left, "new_id": right, "note": f"同一件别列 {present}"})
    return edges


def resolve_edges_to_batches(
    rows: list[dict], renumbers: Any,
) -> tuple[list[dict], list[dict], list[dict]]:
    """把编号边解析成装配批边。

    返回 ``(batch_edges, within_batch, unresolved)``，每项均为可 JSON 化 dict，
    并保留改号备注，供“分组依据”展示。
    """
    edges = normalize_renumbers(renumbers)
    seen_pairs = {(edge["old_id"], edge["new_id"]) for edge in edges}
    for edge in identity_column_edges(rows):
        if (edge["old_id"], edge["new_id"]) not in seen_pairs:
            edges.append(edge)
            seen_pairs.add((edge["old_id"], edge["new_id"]))
    id_to_batch = {row["id"]: row["batch_id"] for row in rows}
    batch_edges: list[dict] = []
    within_batch: list[dict] = []
    unresolved: list[dict] = []
    for edge in edges:
        old, new = edge["old_id"], edge["new_id"]
        bo, bn = id_to_batch.get(old), id_to_batch.get(new)
        payload = {**edge, "old_batch_id": bo, "new_batch_id": bn}
        if bo is None or bn is None:
            missing = [identifier for identifier, batch in ((old, bo), (new, bn)) if batch is None]
            unresolved.append({**payload, "missing_ids": missing})
        elif bo == bn:
            within_batch.append(payload)
        else:
            batch_edges.append(payload)
    return batch_edges, within_batch, unresolved


def batch_components(rows: list[dict], renumbers: Any) -> dict[str, int]:
    """返回 batch_id -> 规范组序号（按组成员排序后稳定编号）。"""
    batches = sorted({row["batch_id"] for row in rows})
    uf = UnionFind(batches)
    batch_edges, _, _ = resolve_edges_to_batches(rows, renumbers)
    for edge in batch_edges:
        uf.union(edge["old_batch_id"], edge["new_batch_id"])
    comps = sorted((tuple(sorted(members)) for members in uf.components().values()),
                   key=lambda members: (members[0],))
    return {batch: index for index, members in enumerate(comps) for batch in members}


def canonical_grouping(rows: list[dict], renumbers: Any) -> dict:
    """分组的规范结构：组件成员、批边与未解析边，用于指纹和审计。"""
    batches = sorted({row["batch_id"] for row in rows})
    uf = UnionFind(batches)
    batch_edges, within, unresolved = resolve_edges_to_batches(rows, renumbers)
    for edge in batch_edges:
        uf.union(edge["old_batch_id"], edge["new_batch_id"])
    components = sorted(
        (tuple(sorted(members)) for members in uf.components().values()),
        key=lambda members: (min(members),),
    )
    return {
        "components": [list(members) for members in components],
        "batch_edges": sorted(
            ((e["old_batch_id"], e["new_batch_id"], e["old_id"], e["new_id"]) for e in batch_edges),
        ),
        "within_batch_edges": sorted((e["old_id"], e["new_id"]) for e in within),
        "unresolved_edges": sorted((e["old_id"], e["new_id"]) for e in unresolved),
    }


def chains_signature(rows: list[dict], renumbers: Any) -> str:
    """只刻画“哪些装配批被改号链并成同一组”的稳定指纹。"""
    payload = json.dumps(
        canonical_grouping(rows, renumbers), ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def assignment_signature(stage_batches: dict[str, Iterable[str]]) -> str:
    payload = json.dumps(
        {stage: sorted(batch_ids) for stage, batch_ids in stage_batches.items()},
        ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def grouping_fingerprint(rows: list[dict], renumbers: Any, stage_batches: dict | None = None) -> str:
    """运行新鲜度指纹：改号链结构 + 最终阶段划分（若给出）。"""
    material = {"chains": canonical_grouping(rows, renumbers)}
    if stage_batches is not None:
        material["assignment"] = {stage: sorted(ids) for stage, ids in stage_batches.items()}
    payload = json.dumps(material, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def freshness_signature(rows: list[dict], renumbers: Any, stage_batches: dict | None = None) -> str:
    """“分组是否有变”的稳定指纹。

    只包含装配批并组结果（连通分量）与最终阶段划法；同批改号、重复边或暂未
    解析的晚到记录不改变实际分组，因此不会触发重算。
    """
    grouping = canonical_grouping(rows, renumbers)
    material: dict[str, Any] = {"components": grouping["components"]}
    if stage_batches is not None:
        material["assignment"] = {stage: sorted(ids) for stage, ids in stage_batches.items()}
    payload = json.dumps(material, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()
