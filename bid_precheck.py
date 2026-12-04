#!/usr/bin/env python3
"""Deterministic pre-submission bid disqualification checker (zero external deps)."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, asdict
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any

DIGITS = "零壹贰叁肆伍陆柒捌玖"
RADICES = ["", "拾", "佰", "仟"]
BIG_UNITS = ["", "万", "亿", "兆"]

PLACEHOLDER_PATTERNS = [
    r"X{3,}",
    r"x{3,}",
    r"待填写?",
    r"待补[充齐]?",
    r"[\[【]\s*(?:请填写|填写|公司名称|项目名称|日期|金额)\s*[\]】]",
    r"\bTODO\b",
    r"202[Xx]",
    r"_{4,}",
    r"（\s*模板\s*）|\(\s*模板\s*\)",
]

NEGATIVE_DEVIATION_WORDS = [
    "无法提供",
    "暂缺",
    "暂无法",
    "不响应",
    "负偏离",
    "不能满足",
    "拟后续办理",
    "待定",
    "视情况而定",
]


@dataclass
class Finding:
    category: str
    severity: str  # "fatal" | "warn" | "pass"
    title: str
    detail: str
    fix: str


def _parse_decimal(val: Any) -> Decimal | None:
    if val is None or val == "":
        return None
    cleaned = str(val).strip().replace(",", "").replace("，", "").replace("￥", "").replace("¥", "")
    if not cleaned:
        return None
    try:
        return Decimal(cleaned)
    except InvalidOperation:
        return None


def number_to_rmb_upper(amount: Decimal | str | int | float) -> str:
    """Convert a non-negative amount to standard Chinese uppercase RMB."""
    dec = _parse_decimal(amount)
    if dec is None:
        raise ValueError(f"无效金额: {amount}")
    if dec < 0:
        raise ValueError("报价金额不能为负数")

    quantized = dec.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    total_fen = int(quantized * 100)
    if total_fen == 0:
        return "零元整"

    yuan_part = total_fen // 100
    jiao = (total_fen % 100) // 10
    fen = total_fen % 10

    result_parts: list[str] = []
    if yuan_part > 0:
        yuan_str = str(yuan_part)
        groups: list[str] = []
        while yuan_str:
            groups.append(yuan_str[-4:])
            yuan_str = yuan_str[:-4]

        zero_pending = False
        for group_idx in range(len(groups) - 1, -1, -1):
            group = groups[group_idx]
            group_val = int(group)
            if group_val == 0:
                if result_parts:
                    zero_pending = True
                continue

            group_len = len(group)
            inner_zero = zero_pending
            for idx, ch in enumerate(group):
                d = int(ch)
                unit_pos = group_len - idx - 1
                if d == 0:
                    inner_zero = True
                else:
                    if inner_zero and result_parts and result_parts[-1] != "零":
                        result_parts.append("零")
                    inner_zero = False
                    result_parts.append(DIGITS[d] + RADICES[unit_pos])
            result_parts.append(BIG_UNITS[group_idx])
            zero_pending = int(group[-1]) == 0

        result_parts.append("元")

    if jiao == 0 and fen == 0:
        result_parts.append("整")
    else:
        if yuan_part > 0 and jiao == 0:
            result_parts.append("零")
        if jiao > 0:
            result_parts.append(DIGITS[jiao] + "角")
        if fen > 0:
            result_parts.append(DIGITS[fen] + "分")
        else:
            result_parts.append("整")

    return "".join(result_parts)


def normalize_rmb_upper(text: str) -> str:
    """Normalize common RMB uppercase variants for fair comparison."""
    s = re.sub(r"\s+", "", text or "")
    s = s.replace("人民币", "").replace("圆", "元").replace("正", "整")
    return s


def rmb_upper_matches(expected: str, declared: str) -> bool:
    """Compare expected vs declared Chinese uppercase RMB allowing optional trailing '整' after '角'."""
    norm_exp = normalize_rmb_upper(expected)
    norm_dec = normalize_rmb_upper(declared)
    if not norm_dec:
        return False
    if norm_exp == norm_dec:
        return True
    if norm_exp.endswith("角整") and norm_exp[:-1] == norm_dec:
        return True
    return False


def check_quotation(
    items: list[dict[str, Any]],
    total_lower: Any,
    total_upper: str = "",
    max_limit: Any = None,
) -> list[Finding]:
    """Verify line-item math, subtotal sum, RMB uppercase match, and price ceiling."""
    findings: list[Finding] = []
    computed_sum = Decimal("0.00")
    has_items = False

    for idx, item in enumerate(items or [], start=1):
        name = str(item.get("name") or f"第{idx}项").strip()
        qty = _parse_decimal(item.get("qty"))
        unit_price = _parse_decimal(item.get("unit_price"))
        subtotal = _parse_decimal(item.get("subtotal"))
        if qty is None and unit_price is None and subtotal is None:
            continue
        has_items = True
        if qty is None or unit_price is None or subtotal is None:
            findings.append(
                Finding(
                    category="报价算术",
                    severity="warn",
                    title=f"{name} 报价字段不完整",
                    detail="数量、单价或小计缺失，无法完成全量乘法校验。",
                    fix="补齐该行数量、含税单价与小计金额后重新核验。",
                )
            )
            if subtotal is not None:
                computed_sum += subtotal
            continue

        expected_sub = (qty * unit_price).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        diff = abs(expected_sub - subtotal.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
        if diff > Decimal("0.01"):
            findings.append(
                Finding(
                    category="报价算术",
                    severity="fatal",
                    title=f"{name} 单价×数量≠小计",
                    detail=f"{qty} × {unit_price} = {expected_sub}，但填写小计为 {subtotal}（差额 {diff} 元）。",
                    fix=f"将 {name} 小计修正为 {expected_sub} 元，并同步重算总价与大写。",
                )
            )
        computed_sum += subtotal

    dec_total = _parse_decimal(total_lower)
    if dec_total is None:
        findings.append(
            Finding(
                category="报价算术",
                severity="warn",
                title="未填写总报价（小写）",
                detail="缺少总报价小写金额，无法校验总价合计数与大小写一致性。",
                fix="填入开标一览表中的总报价小写数字。",
            )
        )
        return findings

    if dec_total < 0:
        findings.append(
            Finding(
                category="报价算术",
                severity="fatal",
                title="总报价为负数",
                detail=f"检测到异常负报价 {dec_total}。",
                fix="核查报价表公式与正负号。",
            )
        )
        return findings

    if has_items:
        sum_diff = abs(computed_sum.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) - dec_total.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
        if sum_diff > Decimal("0.01"):
            findings.append(
                Finding(
                    category="报价算术",
                    severity="fatal",
                    title="分项小计之和≠总报价（小写）",
                    detail=f"分项小计累加为 {computed_sum:.2f} 元，但总报价小写填写为 {dec_total:.2f} 元（差额 {sum_diff} 元）。",
                    fix="重新核对分项汇总公式，确保分项之和与开标一览表总价完全一致。",
                )
            )
        else:
            findings.append(
                Finding(
                    category="报价算术",
                    severity="pass",
                    title="分项算术加和一致",
                    detail=f"分项累加与总报价 {dec_total:.2f} 元核验通过。",
                    fix="保持当前数值。",
                )
            )

    expected_upper = number_to_rmb_upper(dec_total)
    if total_upper and total_upper.strip():
        if not rmb_upper_matches(expected_upper, total_upper):
            findings.append(
                Finding(
                    category="大小写一致性",
                    severity="fatal",
                    title="总报价大小写不一致",
                    detail=f"小写 {dec_total:.2f} 元对应标准大写为「{expected_upper}」，但填写为「{total_upper.strip()}」。",
                    fix=f"将投标总价大写严格修改为「{expected_upper}」。",
                )
            )
        else:
            findings.append(
                Finding(
                    category="大小写一致性",
                    severity="pass",
                    title="总报价大小写一致",
                    detail=f"大写「{total_upper.strip()}」与小写 {dec_total:.2f} 元完全匹配。",
                    fix="无需修改。",
                )
            )
    else:
        findings.append(
            Finding(
                category="大小写一致性",
                severity="warn",
                title="未填写总报价大写",
                detail=f"按小写 {dec_total:.2f} 元自动生成标准大写为「{expected_upper}」，尚未与标书大写原文比对。",
                fix=f"将开标一览表中的大写内容粘贴进来复核（标准写法：{expected_upper}）。",
            )
        )

    dec_limit = _parse_decimal(max_limit)
    if dec_limit is not None and dec_limit > 0:
        if dec_total > dec_limit:
            findings.append(
                Finding(
                    category="最高限价",
                    severity="fatal",
                    title="投标总价超出最高投标限价",
                    detail=f"当前总报价 {dec_total:.2f} 元 > 最高限价 {dec_limit:.2f} 元（超出 {dec_total - dec_limit:.2f} 元），属于高危废标项。",
                    fix="立即核减分项报价或优惠折扣，确保总价严格 ≤ 最高限价。",
                )
            )
        elif dec_total < (dec_limit * Decimal("0.70")):
            findings.append(
                Finding(
                    category="最高限价",
                    severity="warn",
                    title="报价低于最高限价 70%，需防低价废标质疑",
                    detail=f"当前报价占最高限价 {(dec_total / dec_limit * 100):.1f}%，评审中可能触发“低于成本价竞标”书面澄清或否决。",
                    fix="提前在标书或答疑包中备妥成本构成测算、供货协议或同类低价业绩证明。",
                )
            )
        else:
            findings.append(
                Finding(
                    category="最高限价",
                    severity="pass",
                    title="未超最高投标限价",
                    detail=f"当前报价 {dec_total:.2f} 元在最高限价 {dec_limit:.2f} 元以内（占比 {(dec_total / dec_limit * 100):.1f}%）。",
                    fix="保持当前控制区间。",
                )
            )

    return findings


def _extract_requirement_anchors(line: str) -> list[str]:
    anchors: list[str] = []
    anchors.extend(re.findall(r"\d+(?:\.\d+)?(?:日历天|天|年|个月|%|万元|元|级)", line))
    anchors.extend(re.findall(r"ISO\s*\d+|CMA|CNAS|3C|等保[二三四]级", line, flags=re.IGNORECASE))
    for kw in ("基本户", "授权", "社保", "纳税", "审计", "业绩", "发票", "质保", "交货", "原件", "盖章", "密封", "响应"):
        if kw in line:
            anchors.append(kw)
    deduped: list[str] = []
    for a in anchors:
        if a not in deduped:
            deduped.append(a)
    return deduped


def check_clauses_and_text(
    tender_text: str,
    bid_text: str,
    project_code: str = "",
    prior_keywords: list[str] | None = None,
) -> list[Finding]:
    """Check ★/▲ mandatory clauses, placeholders, negative deviations, and cross-project remnants."""
    findings: list[Finding] = []
    tender_lines = [ln.strip() for ln in (tender_text or "").splitlines() if ln.strip()]
    bid_norm = bid_text or ""

    # 1. Mandatory / veto clauses
    mandatory_lines = [
        ln for ln in tender_lines
        if any(marker in ln for marker in ("★", "▲", "废标", "无效投标", "必须", "一票否决"))
    ]
    if mandatory_lines and not bid_norm.strip():
        findings.append(
            Finding(
                category="实质性条款",
                severity="warn",
                title=f"识别到 {len(mandatory_lines)} 条关键/★条款，但尚未粘贴投标响应正文",
                detail="缺少投标文件响应片段，无法自动比对关键词与负偏离风险。",
                fix="粘贴投标文件的“商务/技术偏离表”或对应响应章节内容。",
            )
        )
    elif mandatory_lines:
        for idx, req in enumerate(mandatory_lines, start=1):
            anchors = _extract_requirement_anchors(req)
            missing = [a for a in anchors if a.lower() not in bid_norm.lower()]
            if missing:
                findings.append(
                    Finding(
                        category="实质性条款",
                        severity="warn",
                        title=f"第 {idx} 条关键/★要求疑似响应锚点缺失",
                        detail=f"招标条款「{req[:60]}…」中的关键锚点 {missing} 未在投标文本中直接命中。",
                        fix="核对偏离表是否已逐条写明“无偏离/完全响应”，并补齐对应数值或证书名称。",
                    )
                )

    # 2. Placeholders in bid text
    if bid_norm.strip():
        found_placeholders: list[str] = []
        for pat in PLACEHOLDER_PATTERNS:
            matches = re.findall(pat, bid_norm)
            for m in matches:
                if m not in found_placeholders:
                    found_placeholders.append(m)
        if found_placeholders:
            findings.append(
                Finding(
                    category="占位符残留",
                    severity="fatal",
                    title="检测到未替换的模板占位符",
                    detail=f"发现疑似未替换内容：{', '.join(found_placeholders[:8])}",
                    fix="全篇 Ctrl+F 搜索并替换所有 XXX、待填、202X、方括号及下划线占位。",
                )
            )
        else:
            findings.append(
                Finding(
                    category="占位符残留",
                    severity="pass",
                    title="未发现明显模板占位符",
                    detail="未检出 XXX / 待填 / TODO / 202X 等常见未替换字符。",
                    fix="无需修改。",
                )
            )

        # 3. Negative deviation words
        neg_hits = [w for w in NEGATIVE_DEVIATION_WORDS if w in bid_norm]
        if neg_hits:
            findings.append(
                Finding(
                    category="负偏离风险",
                    severity="fatal",
                    title="正文出现疑似负偏离或模糊承诺用语",
                    detail=f"检测到敏感表达：{', '.join(neg_hits)}",
                    fix="核实是否误对实质性条款作出负偏离或模糊承诺；如可满足，改为明确“完全响应”。",
                )
            )

        # 4. Prior project contamination
        bad_terms = [kw.strip() for kw in (prior_keywords or []) if kw and kw.strip()]
        hits = [kw for kw in bad_terms if kw in bid_norm]
        if hits:
            findings.append(
                Finding(
                    category="串标/旧项目残留",
                    severity="fatal",
                    title="检测到历史项目/其他投标方残留词",
                    detail=f"正文中出现预设排除词：{', '.join(hits)}，极易导致直接废标或串标嫌疑。",
                    fix="全篇检索并清除其他项目名称、旧招标编号及历史客户名称。",
                )
            )

        # 5. Conflicting project codes
        code_clean = project_code.strip()
        detected_codes = set(re.findall(r"\b[A-Z]{2,8}-20\d{2}-[A-Z0-9-]{2,}\b", bid_norm))
        if code_clean:
            unexpected_codes = [c for c in sorted(detected_codes) if c != code_clean]
            if unexpected_codes:
                findings.append(
                    Finding(
                        category="项目编号核验",
                        severity="fatal",
                        title="正文中出现与当前项目不一致的编号",
                        detail=f"当前填写编号为 {code_clean}，但正文中发现其他编号：{', '.join(unexpected_codes)}",
                        fix="核实是否为复制历史标书遗留的旧项目编号并立即替换。",
                    )
                )

    return findings


def run_precheck(payload: dict[str, Any]) -> dict[str, Any]:
    """Run all deterministic bid disqualification checks and return summary report."""
    findings: list[Finding] = []
    findings.extend(
        check_quotation(
            items=payload.get("items") or [],
            total_lower=payload.get("total_lower"),
            total_upper=payload.get("total_upper", ""),
            max_limit=payload.get("max_limit"),
        )
    )
    findings.extend(
        check_clauses_and_text(
            tender_text=payload.get("tender_text", ""),
            bid_text=payload.get("bid_text", ""),
            project_code=payload.get("project_code", ""),
            prior_keywords=payload.get("prior_keywords") or [],
        )
    )

    fatal_count = sum(1 for f in findings if f.severity == "fatal")
    warn_count = sum(1 for f in findings if f.severity == "warn")
    pass_count = sum(1 for f in findings if f.severity == "pass")

    if fatal_count > 0:
        risk_level = "高危废标风险（禁止直接交标）"
    elif warn_count > 0:
        risk_level = "中度风险（需逐项人工复核后交标）"
    else:
        risk_level = "基础机检通过（仍须完成签章密封复核）"

    return {
        "risk_level": risk_level,
        "fatal_count": fatal_count,
        "warn_count": warn_count,
        "pass_count": pass_count,
        "findings": [asdict(f) for f in findings],
    }


if __name__ == "__main__":
    sample = {
        "project_code": "ZFCG-2026-089",
        "max_limit": "150000",
        "total_lower": "128500.50",
        "total_upper": "壹拾贰万捌仟伍佰元伍角整",
        "items": [
            {"name": "核心设备", "qty": "2", "unit_price": "50000", "subtotal": "100000"},
            {"name": "实施调试", "qty": "1", "unit_price": "28500.50", "subtotal": "28500.50"},
        ],
        "tender_text": "★投标有效期不少于90日历天。\n★必须提供基本户开户证明。",
        "bid_text": "本项目完全响应90日历天投标有效期，已附基本户开户许可证。",
        "prior_keywords": ["旧项目A"],
    }
    print(json.dumps(run_precheck(sample), ensure_ascii=False, indent=2))
