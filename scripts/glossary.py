"""Curated Chinese→English terminology bridge for cross-language statements.

Deterministic claims about an English source are usually numeric, but reports
also contain qualitative statements ("free-threaded 模式需要单独的可执行文件").
Character overlap cannot compare Chinese and English, and a model would make the
result non-deterministic, so the bridge is an **explicit, auditable glossary**:
a claim term must match the English sentence, and at least two independent terms
must match before the statement can be called supported.

This is intentionally narrow: extend `TERMS` when a real report needs a term.
The limitation is documented in `docs/CI-GATE.md` / SKILL: the glossary is
evidence *plumbing*, not semantic understanding -- the V3 host verifier remains
the semantic layer.
"""
from __future__ import annotations

import re
from typing import Any

# zh keyword(s) -> English regex alternatives (case-insensitive, word-ish).
TERMS: dict[tuple[str, ...], str] = {
    ("需要", "必需", "必须"): r"requir\w*|need\w*|necessar\w*",
    ("单独", "独立", "各自"): r"different|separate|standalone|independent|own",
    ("可执行文件", "二进制"): r"executable|binar\w*",
    ("默认",): r"default",
    ("启用", "开启", "打开"): r"enabl\w*",
    ("禁用", "关闭"): r"disabl\w*",
    ("更友好", "更友好地", "改进", "优化"): r"improved?|better|friendl\w*",
    ("错误信息", "报错"): r"error message\w*|error\w*",
    ("提供",): r"provid\w*|offer\w*",
    ("加入", "添加", "新增"): r"add\w*|introduc\w*|new",
    ("移除", "删除"): r"remov\w*|delet\w*",
    ("实验性", "实验"): r"experimental",
    ("支持",): r"support\w*",
    ("安全支持", "安全"): r"security",
    ("停止", "结束", "不再"): r"stop\w*|end\w*|no longer|cease\w*",
    ("释放", "发布"): r"releas\w*",
    ("解释器",): r"interpreter",
    ("性能",): r"performance|faster|speed",
    ("兼容",): r"compatib\w*",
    ("移动平台", "移动端"): r"mobile|android|ios",
    ("版本",): r"version",
    ("编译", "编译器"): r"compil\w*",
    ("线程", "无 GIL"): r"thread\w*|GIL",
    ("生命周期", "支持周期"): r"lifecycle|end of life|eol",
}


def zh_terms(claim_text: Any) -> list[str]:
    """Glossary terms whose Chinese keyword appears in the claim."""
    claim = str(claim_text or "")
    return [zh_terms[0] for zh_terms, _en in TERMS.items()
            if any(term in claim for term in zh_terms)]


def match_terms(claim_text: Any, quote: Any) -> list[str]:
    """Return the claim terms that also appear (via the glossary) in the quote.

    One term counts once even if several Chinese aliases appear in the claim.
    """
    claim = str(claim_text or "")
    text = str(quote or "")
    if not claim or not text:
        return []
    matched: list[str] = []
    for zh_terms, en_pattern in TERMS.items():
        if not any(term in claim for term in zh_terms):
            continue
        if re.search(rf"(?i)\b(?:{en_pattern})\b", text):
            matched.append(zh_terms[0])
    return matched


def term_count(claim_text: Any, quote: Any) -> int:
    return len(match_terms(claim_text, quote))
