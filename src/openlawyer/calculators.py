# -*- coding: utf-8 -*-
"""模块 5 · 全案种确定性计算引擎（``calculators.py``）

覆盖
----
1. **民商事**：砍头息核减、先息后本逐日冲抵、LPR 四倍上限、逾期利息、违约金；
2. **劳动争议**：前 12 个月工资字面均值与剔除异常月双口径基数；
3. **刑事**：羁押按月对日折抵、刑期起止与释放日；
4. **行政/诉讼**：自然日/工作日、上诉/答辩/起诉期限与节假日顺延。

铁律
----
* 一律使用 :class:`decimal.Decimal` 与 :class:`datetime.date`，**禁止浮点心算**；
* 金额保留 2 位小数（四舍五入），利率保留 6 位小数，中间过程不截断；
* 所有日期区间采用「含首不含尾」计息（起算日计息、还款日先计息后冲抵）；
* 本模块只做算术，不判断诉讼时效是否届满，结论须由律师复核。
"""

from __future__ import annotations

import bisect
import calendar
import datetime as _dt
import json
from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP, localcontext
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple, Union

__all__ = [
    "CalculationError",
    "LPRTable",
    "load_lpr_table",
    "lpr_for_date",
    "lpr_four_times_cap",
    "calculate_civil_interest",
    "calculate_lpr_interest",
    "calculate_penalty",
    "calculate_labor_base",
    "compute_severance",
    "add_calendar",
    "add_calendar_months",
    "custody_credit_days",
    "sentence_release_date",
    "calculate_criminal_credit",
    "is_workday",
    "next_workday",
    "add_days",
    "statutory_deadline",
    "calculate_litigation_fee",
    "appeal_deadline",
    "defense_deadline",
    "prosecution_deadline",
    "ADMINISTRATIVE_LIMITS",
    "run_calculation",
    "to_jsonable",
]

MONEY = Decimal("0.01")
RATE = Decimal("0.000001")
DAY = _dt.timedelta(days=1)
DEFAULT_DAY_BASIS = 365


class CalculationError(ValueError):
    """计算参数或口径错误。"""


# ---------------------------------------------------------------------------
# 基础转换
# ---------------------------------------------------------------------------


def _d(value: Any, *, name: str = "值") -> Decimal:
    if isinstance(value, Decimal):
        return value
    if isinstance(value, bool):
        raise CalculationError("{} 不能是布尔值".format(name))
    if isinstance(value, (int, str)):
        try:
            return Decimal(str(value).strip())
        except Exception as exc:  # noqa: BLE001
            raise CalculationError("{} 不是合法数字: {!r}".format(name, value)) from exc
    if isinstance(value, float):
        return Decimal(str(value))
    raise CalculationError("{} 类型不支持: {}".format(name, type(value).__name__))


def _date(value: Any, *, name: str = "日期") -> _dt.date:
    if isinstance(value, _dt.datetime):
        return value.date()
    if isinstance(value, _dt.date):
        return value
    if not isinstance(value, str):
        raise CalculationError("{} 必须是 YYYY-MM-DD 字符串或 date".format(name))
    text = value.strip().replace("/", "-").replace("年", "-").replace("月", "-").replace("日", "")
    for fmt in ("%Y-%m-%d", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
        try:
            return _dt.datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    raise CalculationError("{} 无法解析: {!r}".format(name, value))


def _q_money(value: Decimal) -> Decimal:
    return value.quantize(MONEY, rounding=ROUND_HALF_UP)


def _q_rate(value: Decimal) -> Decimal:
    return value.quantize(RATE, rounding=ROUND_HALF_UP)


def _iso(value: Any) -> Optional[str]:
    if value is None:
        return None
    if isinstance(value, (_dt.date, _dt.datetime)):
        return value.isoformat()[:10]
    return str(value)


def to_jsonable(value: Any) -> Any:
    """递归把 Decimal/date 转为 JSON 可序列化类型（CLI 与测试共用）。"""
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, (_dt.date, _dt.datetime)):
        return value.isoformat()[:10]
    if isinstance(value, dict):
        return {str(key): to_jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [to_jsonable(item) for item in value]
    return value


# ---------------------------------------------------------------------------
# LPR
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class LPRRecord:
    effective_date: _dt.date
    rate_percent: Decimal


class LPRTable:
    """一年期 LPR 历史报价表。"""

    def __init__(self, records: Iterable[LPRRecord]):
        ordered = sorted(records, key=lambda item: item.effective_date)
        if not ordered:
            raise CalculationError("LPR 表为空")
        self.records: Tuple[LPRRecord, ...] = tuple(ordered)
        self._dates = [item.effective_date for item in ordered]

    @classmethod
    def from_file(cls, path: Optional[Union[str, Path]] = None) -> "LPRTable":
        target = Path(path) if path else Path(__file__).resolve().parent / "data" / "lpr_1y_history.json"
        if not target.exists():
            raise CalculationError("LPR 数据文件不存在: {}".format(target))
        with target.open("r", encoding="utf-8") as handle:
            payload = json.load(handle)
        records = [
            LPRRecord(_date(item["effective_date"], name="LPR 生效日"), _d(item["rate"], name="LPR 利率"))
            for item in payload.get("rates", [])
        ]
        return cls(records)

    @property
    def first_date(self) -> _dt.date:
        return self.records[0].effective_date

    @property
    def latest(self) -> LPRRecord:
        return self.records[-1]

    def record_on(self, value: Any, *, allow_before_first: bool = False) -> LPRRecord:
        target = _date(value, name="LPR 取值日")
        index = bisect.bisect_right(self._dates, target) - 1
        if index < 0:
            if allow_before_first:
                return self.records[0]
            raise CalculationError(
                "{} 早于 LPR 首期报价 {}，不能向前套用；请按合同约定或司法解释分段处理。".format(
                    target.isoformat(), self.first_date.isoformat()
                )
            )
        return self.records[index]

    def rate_on(self, value: Any, *, allow_before_first: bool = False) -> Decimal:
        return self.record_on(value, allow_before_first=allow_before_first).rate_percent

    def cap_rate_on(self, value: Any, multiple: Union[int, str, Decimal] = 4) -> Decimal:
        return _q_rate(self.rate_on(value) * _d(multiple, name="倍数"))

    def segments(self, start: Any, end: Any) -> List[Dict[str, Any]]:
        """返回 [start,end) 内按 LPR 变动切分的区间。"""
        start_date = _date(start, name="起算日")
        end_date = _date(end, name="截止日")
        if end_date <= start_date:
            raise CalculationError("截止日必须晚于起算日")
        current_rate = self.rate_on(start_date)
        boundaries = [item.effective_date for item in self.records if start_date < item.effective_date < end_date]
        points = [start_date] + boundaries + [end_date]
        result: List[Dict[str, Any]] = []
        for index in range(len(points) - 1):
            seg_start, seg_end = points[index], points[index + 1]
            if index > 0:
                current_rate = self.rate_on(seg_start)
            result.append(
                {
                    "start": seg_start,
                    "end": seg_end,
                    "days": (seg_end - seg_start).days,
                    "rate_percent": current_rate,
                }
            )
        return result


_DEFAULT_LPR: Optional[LPRTable] = None


def load_lpr_table(path: Optional[Union[str, Path]] = None) -> LPRTable:
    global _DEFAULT_LPR
    if path is not None:
        return LPRTable.from_file(path)
    if _DEFAULT_LPR is None:
        _DEFAULT_LPR = LPRTable.from_file()
    return _DEFAULT_LPR


def lpr_for_date(value: Any, *, table: Optional[LPRTable] = None) -> Decimal:
    return (table or load_lpr_table()).rate_on(value)


def lpr_four_times_cap(value: Any, *, table: Optional[LPRTable] = None, multiple: Union[int, str, Decimal] = 4) -> Dict[str, Any]:
    lpr = (table or load_lpr_table()).rate_on(value)
    cap = _q_rate(lpr * _d(multiple, name="倍数"))
    return {
        "date": _iso(_date(value, name="取值日")),
        "lpr_1y_percent": lpr,
        "multiple": _d(multiple, name="倍数"),
        "cap_percent": cap,
        "cap_decimal": _q_rate(cap / Decimal(100)),
    }


# ---------------------------------------------------------------------------
# 民商事：砍头息、先息后本、违约金
# ---------------------------------------------------------------------------


def _normalize_repayments(payload: Sequence[Any]) -> List[Dict[str, Any]]:
    items: List[Dict[str, Any]] = []
    for index, raw in enumerate(payload or []):
        if isinstance(raw, dict):
            date_value = raw.get("date") or raw.get("pay_date") or raw.get("日期")
            amount = raw.get("amount", raw.get("金额"))
            if date_value is None or amount is None:
                raise CalculationError("第 {} 笔还款缺少日期或金额".format(index + 1))
            items.append({"date": _date(date_value, name="还款日"), "amount": _d(amount, name="还款金额")})
        elif isinstance(raw, (list, tuple)) and len(raw) >= 2:
            items.append({"date": _date(raw[0], name="还款日"), "amount": _d(raw[1], name="还款金额")})
        else:
            raise CalculationError("还款记录格式不支持: {!r}".format(raw))
    items.sort(key=lambda item: item["date"])
    merged: List[Dict[str, Any]] = []
    for item in items:
        if merged and merged[-1]["date"] == item["date"]:
            merged[-1]["amount"] += item["amount"]
        else:
            merged.append(item)
    return merged


def calculate_civil_interest(payload: Dict[str, Any], *, table: Optional[LPRTable] = None) -> Dict[str, Any]:
    """砍头息核减 + 先息后本逐日冲抵 + LPR 四倍上限 + 违约金。

    参数（``payload``）
    ------------------
    contract_principal / upfront_interest / upfront_rate_percent
    annual_rate_percent（或 monthly_rate_percent）
    start_date / end_date / contract_date（默认 start_date）
    repayments: [{"date": "...", "amount": "..."}]
    apply_lpr_cap: 默认 True（4 倍 1Y LPR）
    day_count_basis: 默认 365
    penalty_daily_rate_percent / penalty_start / penalty_end
    """
    with localcontext() as ctx:
        ctx.prec = 34
        principal = _d(payload.get("contract_principal"), name="合同本金")
        if principal <= 0:
            raise CalculationError("合同本金必须大于 0")

        upfront = payload.get("upfront_interest")
        if upfront is None and payload.get("upfront_rate_percent") is not None:
            upfront = principal * _d(payload["upfront_rate_percent"], name="砍头息比例") / Decimal(100)
        upfront = _d(upfront or 0, name="砍头息")
        if upfront < 0:
            raise CalculationError("砍头息不能为负")
        if upfront >= principal:
            raise CalculationError("砍头息不得大于或等于合同本金")
        actual_principal = principal - upfront

        if payload.get("annual_rate_percent") is not None:
            annual_rate = _d(payload["annual_rate_percent"], name="年利率")
        elif payload.get("monthly_rate_percent") is not None:
            annual_rate = _d(payload["monthly_rate_percent"], name="月利率") * Decimal(12)
        else:
            annual_rate = Decimal(0)
        if annual_rate < 0:
            raise CalculationError("利率不能为负")

        start = _date(payload.get("start_date"), name="起算日")
        end = _date(payload.get("end_date"), name="截止日")
        if end <= start:
            raise CalculationError("截止日必须晚于起算日")
        contract_date = _date(payload.get("contract_date") or start, name="合同成立日")
        basis = int(payload.get("day_count_basis") or DEFAULT_DAY_BASIS)
        if basis <= 0:
            raise CalculationError("计息基数必须为正")

        lpr_table: Optional[LPRTable] = table
        cap_mode = str(payload.get("cap_mode") or "auto").strip().lower()
        if not payload.get("apply_lpr_cap", True):
            cap_mode = "none"
        if cap_mode == "auto":
            cap_mode = "lpr4" if contract_date >= _dt.date(2020, 8, 20) else "pre2020_24"
        lpr_percent: Optional[Decimal] = None
        if cap_mode == "lpr4":
            if lpr_table is None:
                lpr_table = load_lpr_table(payload.get("lpr_file") if isinstance(payload, dict) else None)
            lpr_record = lpr_table.record_on(contract_date, allow_before_first=contract_date < lpr_table.first_date)
            lpr_percent = lpr_record.rate_percent
            cap_percent = _q_rate(lpr_percent * Decimal(4))
            cap_rule = "LPR4X"
        elif cap_mode == "pre2020_24":
            cap_percent = Decimal(24)
            cap_rule = "PRE2020_24"
        elif cap_mode == "none":
            cap_percent = annual_rate
            cap_rule = "NONE"
        else:
            raise CalculationError("未知利率上限模式: {}".format(cap_mode))
        apply_cap = cap_mode != "none"
        effective_rate = min(annual_rate, cap_percent) if apply_cap else annual_rate
        cap_applied = apply_cap and annual_rate > cap_percent

        repayments = _normalize_repayments(payload.get("repayments") or [])
        for item in repayments:
            if item["date"] < start:
                raise CalculationError("还款日 {} 早于起算日".format(item["date"].isoformat()))
            if item["date"] > end:
                raise CalculationError("还款日 {} 晚于截止日".format(item["date"].isoformat()))
            if item["amount"] <= 0:
                raise CalculationError("还款金额必须大于 0")

        daily_rate = effective_rate / Decimal(100) / Decimal(basis)
        balance = actual_principal
        interest_accrued = Decimal(0)
        interest_paid = Decimal(0)
        principal_repaid = Decimal(0)
        schedule: List[Dict[str, Any]] = []
        payment_map = {item["date"]: item["amount"] for item in repayments}
        points = sorted({start, end, *payment_map.keys()})
        for index in range(len(points) - 1):
            seg_start, seg_end = points[index], points[index + 1]
            days = (seg_end - seg_start).days
            segment_interest = balance * daily_rate * Decimal(days)
            interest_accrued += segment_interest
            payment = payment_map.get(seg_end)
            if payment is None:
                continue
            interest_portion = min(payment, interest_accrued - interest_paid)
            remainder = payment - interest_portion
            principal_portion = min(remainder, balance)
            if remainder > principal_portion:
                raise CalculationError(
                    "{} 的还款 {} 超过应付利息与剩余本金之和".format(seg_end.isoformat(), _q_money(payment))
                )
            interest_paid += interest_portion
            principal_repaid += principal_portion
            balance -= principal_portion
            schedule.append(
                {
                    "date": seg_end,
                    "payment": _q_money(payment),
                    "interest_portion": _q_money(interest_portion),
                    "principal_portion": _q_money(principal_portion),
                    "principal_balance_after": _q_money(balance),
                    "interest_outstanding_after": _q_money(interest_accrued - interest_paid),
                }
            )

        interest_outstanding = interest_accrued - interest_paid
        total_days = (end - start).days

        # 超额利息：按合同利率（不封顶）与实际适用利率分别计息，差额即被砍掉的超额部分
        contract_interest = Decimal(0)
        contract_interest_paid = Decimal(0)
        contract_daily = annual_rate / Decimal(100) / Decimal(basis)
        contract_balance = actual_principal
        contract_payment_map = {item["date"]: item["amount"] for item in repayments}
        for index in range(len(points) - 1):
            seg_start, seg_end = points[index], points[index + 1]
            days = (seg_end - seg_start).days
            contract_interest += contract_balance * contract_daily * Decimal(days)
            payment = contract_payment_map.get(seg_end)
            if payment is None:
                continue
            interest_portion = min(payment, contract_interest - contract_interest_paid)
            contract_interest_paid += interest_portion
            remainder = payment - interest_portion
            contract_balance -= min(remainder, contract_balance)

        excess_interest = max(Decimal(0), contract_interest - interest_accrued) if apply_cap else Decimal(0)

        penalty_result = None
        if payload.get("penalty_daily_rate_percent") is not None:
            penalty_start = _date(payload.get("penalty_start") or end, name="违约金起算日")
            penalty_end = _date(payload.get("penalty_end") or end, name="违约金截止日")
            penalty_result = calculate_penalty(
                balance,
                payload["penalty_daily_rate_percent"],
                penalty_start,
                penalty_end,
                cap_rate_percent=cap_percent if payload.get("penalty_apply_lpr_cap", True) else None,
            )

        return {
            "contract_principal": _q_money(principal),
            "upfront_interest": _q_money(upfront),
            "actual_principal": _q_money(actual_principal),
            "annual_rate_percent": _q_rate(annual_rate),
            "effective_rate_percent": _q_rate(effective_rate),
            "lpr_1y_percent": _q_rate(lpr_percent) if lpr_percent is not None else None,
            "lpr_cap_percent": _q_rate(cap_percent),
            "cap_rule": cap_rule,
            "cap_mode": cap_mode,
            "cap_applied": cap_applied,
            "excess_interest": _q_money(excess_interest),
            "start_date": start,
            "end_date": end,
            "days": total_days,
            "day_count_basis": basis,
            "interest_accrued": _q_money(interest_accrued),
            "interest_paid": _q_money(interest_paid),
            "interest_outstanding": _q_money(interest_outstanding),
            "principal_repaid": _q_money(principal_repaid),
            "principal_outstanding": _q_money(balance),
            "total_outstanding": _q_money(balance + interest_outstanding),
            "schedule": schedule,
            "penalty": penalty_result,
            "note": "先息后本：每笔还款先冲抵截至还款日的应付利息，剩余部分冲抵本金；"
                    "未付利息不滚入本金计息。砍头息已从本金中核减。",
        }


def calculate_lpr_interest(
    principal: Any,
    start: Any,
    end: Any,
    *,
    multiple: Union[int, str, Decimal] = 1,
    day_count_basis: int = DEFAULT_DAY_BASIS,
    table: Optional[LPRTable] = None,
) -> Dict[str, Any]:
    """按 1Y LPR（可乘倍数）分段计算资金占用利息（本金不变）。"""
    principal_d = _d(principal, name="本金")
    start_date = _date(start, name="起算日")
    end_date = _date(end, name="截止日")
    if principal_d <= 0:
        raise CalculationError("本金必须大于 0")
    if end_date <= start_date:
        raise CalculationError("截止日必须晚于起算日")
    lpr_table = table or load_lpr_table()
    segments = lpr_table.segments(start_date, end_date)
    total = Decimal(0)
    detail: List[Dict[str, Any]] = []
    for segment in segments:
        rate = _q_rate(segment["rate_percent"] * _d(multiple, name="倍数"))
        interest = principal_d * rate / Decimal(100) / Decimal(day_count_basis) * Decimal(segment["days"])
        total += interest
        detail.append(
            {
                "start": segment["start"],
                "end": segment["end"],
                "days": segment["days"],
                "rate_percent": rate,
                "interest": _q_money(interest),
            }
        )
    return {
        "principal": _q_money(principal_d),
        "start_date": start_date,
        "end_date": end_date,
        "days": (end_date - start_date).days,
        "multiple": _d(multiple, name="倍数"),
        "day_count_basis": day_count_basis,
        "interest": _q_money(total),
        "segments": detail,
    }


def calculate_penalty(
    base: Any,
    daily_rate_percent: Any,
    start: Any,
    end: Any,
    *,
    cap_rate_percent: Optional[Any] = None,
) -> Dict[str, Any]:
    """按日万分比/百分比计算违约金；可设年化上限。"""
    base_d = _d(base, name="违约金基数")
    rate_d = _d(daily_rate_percent, name="日违约金比例")
    start_date = _date(start, name="违约金起算日")
    end_date = _date(end, name="违约金截止日")
    if base_d < 0 or rate_d < 0:
        raise CalculationError("违约金基数与比例不能为负")
    days = (end_date - start_date).days
    if days < 0:
        raise CalculationError("违约金截止日不得早于起算日")
    amount = base_d * rate_d / Decimal(100) * Decimal(days)
    capped = False
    cap_amount = None
    if cap_rate_percent is not None:
        cap_annual = _d(cap_rate_percent, name="年化上限")
        cap_amount = base_d * cap_annual / Decimal(100) / Decimal(DEFAULT_DAY_BASIS) * Decimal(days)
        if amount > cap_amount:
            amount = cap_amount
            capped = True
    return {
        "base": _q_money(base_d),
        "daily_rate_percent": _q_rate(rate_d),
        "days": days,
        "amount": _q_money(amount),
        "cap_rate_percent": _q_rate(_d(cap_rate_percent, name="年化上限")) if cap_rate_percent is not None else None,
        "cap_amount": _q_money(cap_amount) if cap_amount is not None else None,
        "capped": capped,
    }


# ---------------------------------------------------------------------------
# 劳动争议：双口径工资基数
# ---------------------------------------------------------------------------


def calculate_labor_base(payload: Dict[str, Any]) -> Dict[str, Any]:
    """前 12 个月工资字面均值 + 剔除异常月均值（双口径）。

    ``months``：``[{"month":"2025-01","amount":8000,"abnormal":false,"reason":""}]``
    或纯数字数组。异常月判定：金额 <= 0、低于中位数 ``low_ratio`` 倍、
    高于中位数 ``high_ratio`` 倍，或显式 ``abnormal=true``。
    """
    with localcontext() as ctx:
        ctx.prec = 28
        raw_months = payload.get("months") or payload.get("wages") or []
        if not isinstance(raw_months, Sequence) or not raw_months:
            raise CalculationError("months 不能为空")
        records: List[Dict[str, Any]] = []
        for index, item in enumerate(raw_months):
            if isinstance(item, dict):
                amount = item.get("amount", item.get("金额"))
                month = item.get("month") or item.get("月份") or "{:02d}".format(index + 1)
                abnormal = bool(item.get("abnormal") or item.get("abnormal_month"))
                reason = item.get("reason") or item.get("异常原因") or ""
            else:
                amount = item
                month = "{:02d}".format(index + 1)
                abnormal = False
                reason = ""
            if amount is None:
                raise CalculationError("第 {} 个月缺少工资金额".format(index + 1))
            records.append(
                {
                    "month": str(month),
                    "amount": _d(amount, name="月工资"),
                    "explicit_abnormal": abnormal,
                    "reason": reason,
                }
            )
        records.sort(key=lambda item: item["month"])
        if len(records) > 12:
            records = records[-12:]
        count = len(records)
        amounts = [item["amount"] for item in records]
        literal_total = sum(amounts, Decimal(0))
        literal_average = literal_total / Decimal(count)

        ordered_amounts = sorted(amounts)
        midpoint = len(ordered_amounts) // 2
        if len(ordered_amounts) % 2:
            median = ordered_amounts[midpoint]
        else:
            median = (ordered_amounts[midpoint - 1] + ordered_amounts[midpoint]) / Decimal(2)
        low_ratio = _d(payload.get("low_ratio", "0.5"), name="低值阈值")
        high_ratio = _d(payload.get("high_ratio", "2.0"), name="高值阈值")
        excluded: List[Dict[str, Any]] = []
        included: List[Dict[str, Any]] = []
        for item in records:
            amount = item["amount"]
            auto_abnormal = amount <= 0 or amount < median * low_ratio or amount > median * high_ratio
            if item["explicit_abnormal"] or (payload.get("exclude_abnormal", True) and auto_abnormal):
                excluded.append(
                    {
                        "month": item["month"],
                        "amount": _q_money(amount),
                        "reason": item["reason"] or ("异常月自动剔除" if auto_abnormal else "显式剔除"),
                    }
                )
            else:
                included.append(item)
        if included:
            adjusted_average = sum((item["amount"] for item in included), Decimal(0)) / Decimal(len(included))
        else:
            adjusted_average = literal_average
            included = records

        local_avg = payload.get("local_avg_wage")
        cap_multiple = _d(payload.get("cap_multiple", 3), name="封顶倍数")
        capped = False
        cap_value = None
        if local_avg is not None:
            cap_value = _d(local_avg, name="当地职工月平均工资") * cap_multiple
            if literal_average > cap_value:
                literal_average = cap_value
                capped = True
            if adjusted_average > cap_value:
                adjusted_average = cap_value
                capped = True

        return {
            "months_count": count,
            "literal_total": _q_money(literal_total),
            "literal_average": _q_money(literal_average),
            "adjusted_average": _q_money(adjusted_average),
            "included_months": [item["month"] for item in included],
            "excluded_months": excluded,
            "median": _q_money(median),
            "local_avg_wage": _q_money(_d(local_avg, name="当地职工月平均工资")) if local_avg is not None else None,
            "cap_multiple": cap_multiple,
            "cap_value": _q_money(cap_value) if cap_value is not None else None,
            "capped": capped,
            "note": "双口径：字面均值用于核对；剔除病假/产假/停工等异常月后的均值用于主张。"
                    "若月份不足 12 个，按实际月份计算并在意见中说明。",
        }


def compute_severance(
    monthly_wage: Any,
    years: Any,
    *,
    months: Any = 0,
    double: bool = False,
    local_avg_wage: Optional[Any] = None,
    cap_multiple: Any = 3,
    max_years: Any = 12,
) -> Dict[str, Any]:
    """经济补偿/赔偿金（N 或 2N），工资基数可封顶。"""
    wage = _d(monthly_wage, name="月工资")
    year_part = int(_d(years, name="工作年限"))
    month_part = int(_d(months, name="不足一年月数"))
    if wage < 0 or year_part < 0 or month_part < 0:
        raise CalculationError("工资与年限不能为负")
    if month_part >= 12:
        year_part += month_part // 12
        month_part = month_part % 12
    # 《劳动合同法》第47条：每满一年一个月；六个月以上不满一年按一年；不满六个月按半个月
    service = Decimal(year_part) + (Decimal(1) if month_part >= 6 else (Decimal("0.5") if month_part > 0 else Decimal(0)))
    wage_capped = False
    if local_avg_wage is not None:
        cap_wage = _d(local_avg_wage, name="当地月平均工资") * _d(cap_multiple, name="封顶倍数")
        if wage > cap_wage:
            wage = cap_wage
            wage_capped = True
    capped_years = min(service, _d(max_years, name="最高年限")) if (wage_capped and max_years) else service
    multiplier = Decimal(2) if double else Decimal(1)
    amount = wage * capped_years * multiplier
    return {
        "monthly_wage": _q_money(wage),
        "service_years": _q_rate(service),
        "counted_years": _q_rate(capped_years),
        "wage_capped": wage_capped,
        "multiplier": multiplier,
        "amount": _q_money(amount),
        "note": "工作年限每满一年计一个月；六个月以上不满一年按一年，不满六个月按半个月。"
                "仅当月工资高于当地上年度职工月平均工资三倍时，才按三倍封顶且年限最高 12 年。",
    }


# ---------------------------------------------------------------------------
# 刑事：按月对日折抵
# ---------------------------------------------------------------------------


def _days_in_month(year: int, month: int) -> int:
    return calendar.monthrange(year, month)[1]


def add_calendar_months(value: Any, months: int) -> _dt.date:
    """按自然月加月，保持“对日”；无对应日取当月最后一日。"""
    base = _date(value, name="基准日")
    total = base.year * 12 + (base.month - 1) + int(months)
    year, month_index = divmod(total, 12)
    month = month_index + 1
    day = min(base.day, _days_in_month(year, month))
    return _dt.date(year, month, day)


def add_calendar(value: Any, years: int = 0, months: int = 0, days: int = 0) -> _dt.date:
    base = _date(value, name="基准日")
    result = add_calendar_months(base, int(years) * 12 + int(months))
    return result + _dt.timedelta(days=int(days))


_CREDIT_MODES = {
    # mode: (有期徒刑/拘役比例, 管制比例)；比例表示“羁押 N 日折抵刑期 1 日”的倒数
    "detention": (Decimal(1), Decimal(2)),
    "arrest": (Decimal(1), Decimal(2)),
    "liuzhi": (Decimal(1), Decimal(2)),
    "residential_surveillance": (Decimal(2), Decimal(1)),
    "control": (Decimal(2), Decimal(1)),
}


def custody_credit_days(
    start: Any,
    end: Any,
    *,
    mode: str = "detention",
    sentence_type: str = "fixed_term",
    inclusive: bool = True,
) -> Dict[str, Any]:
    """计算羁押折抵天数。

    * 拘留/逮捕/留置：有期徒刑、拘役 1:1；管制 1:2；
    * 指定居所监视居住：拘役、有期徒刑 2:1；管制 1:1。
    """
    start_date = _date(start, name="羁押起日")
    end_date = _date(end, name="羁押止日")
    if end_date < start_date:
        raise CalculationError("羁押止日不得早于起日")
    raw_days = (end_date - start_date).days + (1 if inclusive else 0)
    key = (mode or "detention").strip().lower()
    if key not in _CREDIT_MODES:
        raise CalculationError("未知羁押折抵方式: {}".format(mode))
    prison_divisor, control_divisor = _CREDIT_MODES[key]
    stype = (sentence_type or "fixed_term").strip().lower()
    divisor = control_divisor if stype in ("control", "管制") else prison_divisor
    credited = int(Decimal(raw_days) / divisor)
    return {
        "start": start_date,
        "end": end_date,
        "custody_days": raw_days,
        "mode": key,
        "sentence_type": stype,
        "ratio": "{}:1".format(divisor),
        "credited_days": credited,
    }


def sentence_release_date(
    sentence_start: Any,
    *,
    years: int = 0,
    months: int = 0,
    days: int = 0,
    credit_days: int = 0,
) -> Dict[str, Any]:
    """刑期起算日 + 刑期（按月对日）− 羁押折抵天数 = 释放日。"""
    start_date = _date(sentence_start, name="刑期起算日")
    if years < 0 or months < 0 or days < 0 or credit_days < 0:
        raise CalculationError("刑期与折抵天数不能为负")
    term_end = add_calendar(start_date, years=years, months=months, days=days)
    total_term_days = (term_end - start_date).days
    if int(credit_days) > total_term_days:
        raise CalculationError("羁押折抵天数 {} 超过刑期总天数 {}".format(credit_days, total_term_days))
    release = term_end - _dt.timedelta(days=int(credit_days))
    return {
        "sentence_start": start_date,
        "term_years": int(years),
        "term_months": int(months),
        "term_days": int(days),
        "term_end_without_credit": term_end,
        "credit_days": int(credit_days),
        "release_date": release,
        "total_term_days": total_term_days,
    }


def calculate_criminal_credit(payload: Dict[str, Any]) -> Dict[str, Any]:
    """刑事羁押折抵综合计算。

    ``custody_periods``：``[{"start":"2024-01-01","end":"2024-06-30","mode":"detention"}]``
    """
    sentence_start = _date(payload.get("sentence_start"), name="刑期起算日")
    term = payload.get("term") or {}
    years = int(term.get("years", payload.get("years", 0)) or 0)
    months = int(term.get("months", payload.get("months", 0)) or 0)
    days = int(term.get("days", payload.get("days", 0)) or 0)
    sentence_type = payload.get("sentence_type", "fixed_term")
    periods = payload.get("custody_periods") or []
    details: List[Dict[str, Any]] = []
    total_credit = 0
    for index, item in enumerate(periods):
        if not isinstance(item, dict):
            raise CalculationError("第 {} 段羁押记录格式错误".format(index + 1))
        credit = custody_credit_days(
            item.get("start"),
            item.get("end"),
            mode=item.get("mode", "detention"),
            sentence_type=item.get("sentence_type", sentence_type),
            inclusive=bool(item.get("inclusive", True)),
        )
        details.append(credit)
        total_credit += credit["credited_days"]
    result = sentence_release_date(
        sentence_start, years=years, months=months, days=days, credit_days=total_credit
    )
    result.update(
        {
            "sentence_type": sentence_type,
            "custody_periods": details,
            "total_credited_days": total_credit,
            "note": "有期徒刑、拘役羁押一日折抵一日；管制羁押一日折抵二日；"
                    "指定居所监视居住折抵比例按刑诉法第七十六条处理。",
        }
    )
    return result


# ---------------------------------------------------------------------------
# 行政/诉讼期限
# ---------------------------------------------------------------------------

ADMINISTRATIVE_LIMITS: Dict[str, Dict[str, Any]] = {
    "起诉期限": {"days": 180, "day_type": "natural", "basis": "《行政诉讼法》第46条（六个月）"},
    "复议申请期限": {"days": 60, "day_type": "natural", "basis": "《行政复议法》第20条（六十日）"},
    "被告答辩期限": {"days": 15, "day_type": "natural", "basis": "《行政诉讼法》第67条（十五日）"},
    "判决上诉期限": {"days": 15, "day_type": "natural", "basis": "《行政诉讼法》第85条（十五日）"},
    "裁定上诉期限": {"days": 10, "day_type": "natural", "basis": "《行政诉讼法》第85条（十日）"},
    "一审审限": {"days": 180, "day_type": "natural", "basis": "《行政诉讼法》第81条（六个月）"},
    "二审审限": {"days": 90, "day_type": "natural", "basis": "《行政诉讼法》第88条（三个月）"},
    "非诉执行申请期限": {"days": 90, "day_type": "natural", "basis": "《行政诉讼法》第97条（三个月）"},
}


def is_workday(
    value: Any,
    *,
    holidays: Iterable[Any] = (),
    makeup_workdays: Iterable[Any] = (),
) -> bool:
    """是否工作日：周一至周五，扣除法定节假日，加上调休上班日。"""
    day = _date(value, name="日期")
    holiday_set = {_date(item, name="节假日") for item in holidays}
    makeup_set = {_date(item, name="调休上班日") for item in makeup_workdays}
    if day in makeup_set:
        return True
    if day in holiday_set:
        return False
    return day.weekday() < 5


def next_workday(
    value: Any,
    *,
    holidays: Iterable[Any] = (),
    makeup_workdays: Iterable[Any] = (),
    include_self: bool = False,
) -> _dt.date:
    day = _date(value, name="日期")
    if not include_self:
        day += DAY
    for _ in range(3700):
        if is_workday(day, holidays=holidays, makeup_workdays=makeup_workdays):
            return day
        day += DAY
    raise CalculationError("无法找到工作日（节假日表异常）")


def add_days(
    start: Any,
    days: int,
    *,
    day_type: str = "natural",
    holidays: Iterable[Any] = (),
    makeup_workdays: Iterable[Any] = (),
    extend_if_holiday: bool = True,
) -> Dict[str, Any]:
    """期间计算：开始日不计入，从次日起算。"""
    start_date = _date(start, name="起算日")
    if days < 0:
        raise CalculationError("期间天数不能为负")
    dtype = (day_type or "natural").strip().lower()
    if dtype not in ("natural", "workday"):
        raise CalculationError("day_type 只能是 natural 或 workday")
    if dtype == "natural":
        due = start_date + _dt.timedelta(days=int(days))
        extended = False
        original = due
        if extend_if_holiday and not is_workday(due, holidays=holidays, makeup_workdays=makeup_workdays):
            due = next_workday(due, holidays=holidays, makeup_workdays=makeup_workdays, include_self=False)
            extended = True
        return {
            "start": start_date,
            "days": int(days),
            "day_type": dtype,
            "due_date_before_extension": original,
            "due_date": due,
            "extended": extended,
        }
    current = start_date
    counted = 0
    while counted < int(days):
        current += DAY
        if is_workday(current, holidays=holidays, makeup_workdays=makeup_workdays):
            counted += 1
    return {
        "start": start_date,
        "days": int(days),
        "day_type": dtype,
        "due_date_before_extension": current,
        "due_date": current,
        "extended": False,
    }


def statutory_deadline(
    start: Any,
    days: int,
    *,
    day_type: str = "natural",
    holidays: Iterable[Any] = (),
    makeup_workdays: Iterable[Any] = (),
    extend_if_holiday: bool = True,
    rule: str = "",
) -> Dict[str, Any]:
    result = add_days(
        start,
        days,
        day_type=day_type,
        holidays=holidays,
        makeup_workdays=makeup_workdays,
        extend_if_holiday=extend_if_holiday,
    )
    result["rule"] = rule
    return result


def appeal_deadline(
    judgment_date: Any,
    *,
    case_type: str = "administrative",
    decision_type: str = "judgment",
    holidays: Iterable[Any] = (),
    makeup_workdays: Iterable[Any] = (),
) -> Dict[str, Any]:
    case = (case_type or "administrative").strip().lower()
    decision = (decision_type or "judgment").strip().lower()
    table = {
        "administrative": (15, 10, "《行政诉讼法》第85条"),
        "civil": (15, 10, "《民事诉讼法》第171条"),
        "criminal": (10, 5, "《刑事诉讼法》第230条"),
        "labor": (15, 10, "《劳动争议调解仲裁法》第50条"),
    }
    if case not in table:
        raise CalculationError("未知案件类型: {}".format(case_type))
    judgment_days, ruling_days, basis = table[case]
    days = judgment_days if decision in ("judgment", "判决") else ruling_days
    result = statutory_deadline(
        judgment_date,
        days,
        day_type="natural",
        holidays=holidays,
        makeup_workdays=makeup_workdays,
        rule="{}（{} {}日）".format(basis, "判决" if decision in ("judgment", "判决") else "裁定", days),
    )
    result.update({"case_type": case, "decision_type": decision})
    return result


def defense_deadline(
    service_date: Any,
    *,
    case_type: str = "administrative",
    holidays: Iterable[Any] = (),
    makeup_workdays: Iterable[Any] = (),
) -> Dict[str, Any]:
    case = (case_type or "administrative").strip().lower()
    days_map = {
        "administrative": (15, "《行政诉讼法》第67条（收到起诉状副本之日起十五日）"),
        "civil": (15, "《民事诉讼法》第128条（十五日）"),
        "labor": (10, "《劳动争议调解仲裁法》第38条（十日）"),
        "criminal": (10, "《刑事诉讼法》第187条（十日）"),
    }
    if case not in days_map:
        raise CalculationError("未知案件类型: {}".format(case_type))
    days, basis = days_map[case]
    result = statutory_deadline(
        service_date,
        days,
        day_type="natural",
        holidays=holidays,
        makeup_workdays=makeup_workdays,
        rule=basis,
    )
    result["case_type"] = case
    return result


def prosecution_deadline(
    know_date: Any,
    *,
    case_type: str = "administrative",
    months: Optional[int] = None,
    holidays: Iterable[Any] = (),
    makeup_workdays: Iterable[Any] = (),
    extend_if_holiday: bool = True,
) -> Dict[str, Any]:
    """起诉/仲裁时效截止日（按自然月对日）。"""
    case = (case_type or "administrative").strip().lower()
    default_months = {"administrative": 6, "civil": 36, "labor": 12}
    table_basis = {
        "administrative": "《行政诉讼法》第46条（六个月）",
        "civil": "《民法典》第188条（三年）",
        "labor": "《劳动争议调解仲裁法》第27条（一年）",
    }
    if case not in default_months:
        raise CalculationError("未知案件类型: {}".format(case_type))
    use_months = int(months if months is not None else default_months[case])
    start = _date(know_date, name="知道或应当知道之日")
    due = add_calendar_months(start, use_months)
    extended = False
    if extend_if_holiday and not is_workday(due, holidays=holidays, makeup_workdays=makeup_workdays):
        due = next_workday(due, holidays=holidays, makeup_workdays=makeup_workdays, include_self=False)
        extended = True
    return {
        "case_type": case,
        "know_date": start,
        "months": use_months,
        "due_date": due,
        "extended": extended,
        "rule": table_basis[case],
        "note": "期间届满日为节假日的，按法律规定顺延至节假日后第一个工作日（起诉期限另有规定的除外）。",
    }


# ---------------------------------------------------------------------------
# 统一调度
# ---------------------------------------------------------------------------



def _money(value: Any) -> Decimal:
    try:
        return Decimal(str(value or "0")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    except Exception as exc:  # noqa: BLE001
        raise CalculationError("金额无法解析: {!r}".format(value)) from exc


def _cumulative_fee(
    amount: Decimal,
    tiers: Sequence[Tuple[Decimal, Decimal]],
    *,
    start: Decimal = Decimal("0"),
) -> Tuple[Decimal, List[Dict[str, Any]]]:
    """tiers: (上限, 该段费率)，按段累加；start 为第一段下限。"""
    remaining = max(Decimal("0"), amount - start)
    lower = start
    total = Decimal("0")
    parts: List[Dict[str, Any]] = []
    for upper, rate in tiers:
        if remaining <= 0:
            break
        width = min(remaining, upper - lower)
        part = (width * rate).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        total += part
        parts.append({"from": str(lower), "to": str(upper), "amount": str(width), "rate": str(rate), "fee": str(part)})
        remaining -= width
        lower = upper
    if remaining > 0:
        # 最后一段按最高档费率（调用方把最后一档设为 999999999999 的费率）
        rate = tiers[-1][1]
        part = (remaining * rate).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        total += part
        parts.append({"from": str(lower), "to": "以上", "amount": str(remaining), "rate": str(rate), "fee": str(part)})
    return total.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP), parts


def calculate_litigation_fee(payload: Dict[str, Any]) -> Dict[str, Any]:
    """《诉讼费用交纳办法》案件受理费、保全费、执行费速算。

    ``kind`` 可为 ``acceptance`` / ``preservation`` / ``execution`` / ``all``。
    保全费按 5,000 元硬封顶；受理费支持 ``simplified=True`` 减半。
    """
    target = str(payload.get("kind") or payload.get("fee_type") or "all").strip().lower()
    amount = _money(payload.get("amount") or payload.get("claim_amount") or 0)
    simplified = bool(payload.get("simplified", False))
    result: Dict[str, Any] = {
        "schema": "openlawyer.litigation_fee.v1",
        "amount": str(amount),
        "simplified": simplified,
        "currency": "CNY",
    }

    def acceptance(value: Decimal) -> Dict[str, Any]:
        if value <= 0:
            fee = Decimal("50.00")
            parts = [{"from": "0", "to": "非财产案件", "amount": "0", "rate": "定额", "fee": "50.00"}]
        elif value <= Decimal("10000"):
            fee = Decimal("50.00")
            parts = [{"from": "0", "to": "10000", "amount": str(value), "rate": "定额", "fee": "50.00"}]
        else:
            base = Decimal("50.00")
            tiers = [
                (Decimal("100000"), Decimal("0.025")),
                (Decimal("200000"), Decimal("0.02")),
                (Decimal("500000"), Decimal("0.015")),
                (Decimal("1000000"), Decimal("0.01")),
                (Decimal("2000000"), Decimal("0.009")),
                (Decimal("5000000"), Decimal("0.008")),
                (Decimal("10000000"), Decimal("0.007")),
                (Decimal("20000000"), Decimal("0.006")),
                (Decimal("999999999999"), Decimal("0.005")),
            ]
            variable, parts = _cumulative_fee(value, tiers, start=Decimal("10000"))
            fee = base + variable
            parts.insert(0, {"from": "0", "to": "10000", "amount": "10000", "rate": "定额", "fee": "50.00"})
        if simplified:
            fee = (fee / Decimal("2")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        return {"fee": str(fee), "parts": parts, "rule": "《诉讼费用交纳办法》第13条"}

    def preservation(value: Decimal) -> Dict[str, Any]:
        if value <= Decimal("1000"):
            fee = Decimal("30.00")
            parts = [{"from": "0", "to": "1000", "amount": str(value), "rate": "定额", "fee": "30.00"}]
        elif value <= Decimal("100000"):
            fee = (Decimal("30") + (value - Decimal("1000")) * Decimal("0.01")).quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP
            )
            parts = [{"from": "0", "to": "1000", "amount": "1000", "rate": "定额", "fee": "30.00"},
                     {"from": "1000", "to": "100000", "amount": str(value - Decimal("1000")), "rate": "0.01", "fee": str((value - Decimal("1000")) * Decimal("0.01"))}]
        else:
            raw = Decimal("30") + Decimal("990") + (value - Decimal("100000")) * Decimal("0.005")
            fee = min(raw, Decimal("5000.00")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            parts = [{"from": "0", "to": "1000", "amount": "1000", "rate": "定额", "fee": "30.00"},
                     {"from": "1000", "to": "100000", "amount": "99000", "rate": "0.01", "fee": "990.00"},
                     {"from": "100000", "to": "以上", "amount": str(value - Decimal("100000")), "rate": "0.005", "fee": str((value - Decimal("100000")) * Decimal("0.005"))},
                     {"from": "封顶", "to": "5000", "amount": "", "rate": "封顶", "fee": str(fee)}]
        return {"fee": str(fee), "parts": parts, "cap": "5000.00", "rule": "《诉讼费用交纳办法》第14条"}

    def execution(value: Decimal) -> Dict[str, Any]:
        if value <= Decimal("10000"):
            fee = Decimal("50.00")
            parts = [{"from": "0", "to": "10000", "amount": str(value), "rate": "定额", "fee": "50.00"}]
        else:
            tiers = [
                (Decimal("500000"), Decimal("0.015")),
                (Decimal("5000000"), Decimal("0.01")),
                (Decimal("10000000"), Decimal("0.005")),
                (Decimal("999999999999"), Decimal("0.001")),
            ]
            fee, parts = _cumulative_fee(value, tiers, start=Decimal("10000"))
            fee = fee + Decimal("50")
            parts.insert(0, {"from": "0", "to": "10000", "amount": "10000", "rate": "定额", "fee": "50.00"})
        return {"fee": str(fee), "parts": parts, "rule": "《诉讼费用交纳办法》第14条、第38条"}

    if target in ("acceptance", "case_acceptance", "受理费", "all"):
        result["acceptance"] = acceptance(amount)
    if target in ("preservation", "保全费", "all"):
        result["preservation"] = preservation(amount)
    if target in ("execution", "执行费", "all"):
        result["execution"] = execution(amount)
    if not any(key in result for key in ("acceptance", "preservation", "execution")):
        raise CalculationError("未知诉讼费类型: {}".format(target))
    result["total"] = str(sum(Decimal(result[key]["fee"]) for key in ("acceptance", "preservation", "execution") if key in result).quantize(Decimal("0.01")))
    return result


def run_calculation(kind: str, payload: Dict[str, Any]) -> Dict[str, Any]:
    """按 ``kind`` 调度计算，供 CLI 与测试使用。"""
    key = (kind or "").strip().lower()
    if key in ("litigation_fee", "litigation-fee", "court_fee"):
        return calculate_litigation_fee(payload)
    if key in ("civil_interest", "civil-interest", "interest"):
        return calculate_civil_interest(payload)
    if key in ("lpr_interest", "lpr-interest"):
        table = load_lpr_table(payload.get("lpr_file"))
        return calculate_lpr_interest(
            payload.get("principal"),
            payload.get("start_date"),
            payload.get("end_date"),
            multiple=payload.get("multiple", 1),
            day_count_basis=int(payload.get("day_count_basis", DEFAULT_DAY_BASIS)),
            table=table,
        )
    if key in ("penalty", "liquidated_damages"):
        return calculate_penalty(
            payload.get("base"),
            payload.get("daily_rate_percent"),
            payload.get("start_date"),
            payload.get("end_date"),
            cap_rate_percent=payload.get("cap_rate_percent"),
        )
    if key in ("labor_base", "labor-base", "wage_base"):
        return calculate_labor_base(payload)
    if key in ("severance",):
        return compute_severance(
            payload.get("monthly_wage"),
            payload.get("years", 0),
            months=payload.get("months", 0),
            double=bool(payload.get("double", False)),
            local_avg_wage=payload.get("local_avg_wage"),
            cap_multiple=payload.get("cap_multiple", 3),
            max_years=payload.get("max_years", 12),
        )
    if key in ("criminal_credit", "criminal-credit", "custody_credit"):
        return calculate_criminal_credit(payload)
    if key in ("admin_deadline", "deadline", "statutory_deadline"):
        return statutory_deadline(
            payload.get("start_date"),
            int(payload.get("days", 0)),
            day_type=payload.get("day_type", "natural"),
            holidays=payload.get("holidays") or (),
            makeup_workdays=payload.get("makeup_workdays") or (),
            extend_if_holiday=bool(payload.get("extend_if_holiday", True)),
            rule=payload.get("rule", ""),
        )
    if key in ("appeal_deadline",):
        return appeal_deadline(
            payload.get("judgment_date"),
            case_type=payload.get("case_type", "administrative"),
            decision_type=payload.get("decision_type", "judgment"),
            holidays=payload.get("holidays") or (),
            makeup_workdays=payload.get("makeup_workdays") or (),
        )
    if key in ("defense_deadline",):
        return defense_deadline(
            payload.get("service_date"),
            case_type=payload.get("case_type", "administrative"),
            holidays=payload.get("holidays") or (),
            makeup_workdays=payload.get("makeup_workdays") or (),
        )
    if key in ("prosecution_deadline", "limitation"):
        return prosecution_deadline(
            payload.get("know_date"),
            case_type=payload.get("case_type", "administrative"),
            months=payload.get("months"),
            holidays=payload.get("holidays") or (),
            makeup_workdays=payload.get("makeup_workdays") or (),
            extend_if_holiday=bool(payload.get("extend_if_holiday", True)),
        )
    if key in ("lpr", "lpr_cap"):
        return lpr_four_times_cap(payload.get("date"), multiple=payload.get("multiple", 4))
    raise CalculationError("未知计算类型: {}".format(kind))
