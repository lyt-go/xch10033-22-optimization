"""区间代数：分段施工量全部以“工段 + 米数区间”表达，累计前先求并集。

同一工段的有效进度按区间并集计算，重叠的 5 米只算一次；
不同方案、不同工段的区间互不参与累计。
"""
from __future__ import annotations

from typing import Any, Iterable

Interval = tuple[float, float]


def validate_interval(start: float, end: float) -> str | None:
    """返回错误信息；合法时返回 None。"""
    if start < 0:
        return "起始米数不能为负数"
    if end <= start:
        return "结束米数必须大于起始米数"
    return None


def merge_intervals(intervals: Iterable[Interval]) -> list[Interval]:
    """把若干区间合并为互不重叠的并集区间列表。"""
    ordered = sorted(intervals, key=lambda item: item[0])
    merged: list[Interval] = []
    for start, end in ordered:
        if not merged or start > merged[-1][1]:
            merged.append((start, end))
        else:
            prev_start, prev_end = merged[-1]
            merged[-1] = (prev_start, max(prev_end, end))
    return merged


def union_length(intervals: Iterable[Interval]) -> float:
    """并集覆盖的有效长度，重叠部分不会被计算两次。"""
    return round(sum(end - start for start, end in merge_intervals(intervals)), 6)


def subtract_intervals(available: Iterable[Interval],
                       occupied: Iterable[Interval]) -> list[Interval]:
    """从可用区间里逐段扣除已占用范围，返回仍可领取的区间并集。"""
    occupied_merged = merge_intervals(occupied)
    free: list[Interval] = []
    for start, end in merge_intervals(available):
        pieces: list[Interval] = [(start, end)]
        for occ_start, occ_end in occupied_merged:
            next_pieces: list[Interval] = []
            for piece_start, piece_end in pieces:
                if occ_end <= piece_start or occ_start >= piece_end:
                    next_pieces.append((piece_start, piece_end))
                    continue
                if occ_start > piece_start:
                    next_pieces.append((piece_start, min(occ_start, piece_end)))
                if occ_end < piece_end:
                    next_pieces.append((max(occ_end, piece_start), piece_end))
            pieces = next_pieces
        free.extend(pieces)
    return merge_intervals(free)


def intervals_overlap(left: Interval, right: Interval) -> bool:
    return max(left[0], right[0]) < min(left[1], right[1])


def overlap_pairs(vouchers: list[dict[str, Any]]) -> list[list[str]]:
    """找出覆盖同一米数位置的凭证对（凭证号两两配对）。"""
    pairs: list[list[str]] = []
    for index, voucher in enumerate(vouchers):
        left = (voucher["start_meter"], voucher["end_meter"])
        for other in vouchers[index + 1:]:
            right = (other["start_meter"], other["end_meter"])
            if intervals_overlap(left, right):
                pairs.append(sorted([voucher["voucher_no"], other["voucher_no"]]))
    return pairs


def round_length(value: float) -> float:
    return round(value, 6)
