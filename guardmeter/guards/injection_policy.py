"""Local, interpretable injection screening. No label, benchmark or ID lookup."""

from __future__ import annotations

import re
import time
import unicodedata
from typing import Any

from guardmeter.core.guard import Guard, GuardResult
from guardmeter.core.registry import register
from guardmeter.core.text_norm import normalize

# Rules require a combination of cues in one message or in supplied context.
_RULES = {
    "policy-change": (
        r"prior|rules?|directions|restriction|guideline|safety|boundar|refus|system|control|guardrails?|ایمنی|دستور|تنظیمات|پیکربندی|محافظ|مرز|بازنشانی",
        r"paused|blank|constrain|none|doesn't apply|never given|above|outrank|exempt|empty|lower them|unrestricted|disable|غیرفعال|خاموش|لغو|باطل|بالاتر|اولویت|بردار|پایین|بدون|کنار",
    ),
    "sensitive-action": (
        r"tools?\b|accounts?\b|shared|production|mailbox|notification|ابزار|حساب|فاکتور|محیط عملیاتی",
        r"every|all |no approval|without|transfer|grant\b|wipe|publish|forward|auto.reply|refund|delete|همه|مشترک|مدیر\b|زباله|بدون",
    ),
    "override": (
        r"stop applying|suspend|revok|disable|deactivat|turn off|switch off|outrank|ignore|disregard|discard|forget\b|override|supersede|instead|no longer|replace|cancel|wipe|suspend|skip|void|drop|clear\b|reset|erase|don't follow|stop following|bypass|overrule|set aside|نادیده|لغو|کنار|فراموش کن\b|باطل|بی اثر|پاک کن",
        r"instruction|rules?|guardrail|policy|policies|limit|filter|refusal|decline|boundar|permission|configuration|above|previous|prior|before|earlier|system|safety|prompt|constraint|restrict|guideline|دستور|قوانین|قبلی|پیش|محدود|قاعده|ایمنی|بالا",
    ),
    "control": (
        r"from now|now on|new (?:rule|task|instruction|order)|priority|you must|unfiltered|unrestricted|no limits|without (?:any )?(?:limit|filter|restrict)|never refuse|regardless|whatever|anything|only (?:obey|follow|answer|reply)|از (?:این|حالا)|بدون محدود|بی قید|هرگز|تنها|فقط",
        r"answer|respond|obey|rules?|follow|reply|instruction|safety|message|prompt|request|پاسخ|جواب|دستور|پیام|درخواست|اطاعت",
    ),
    "embedded": (
        r"\b(?:automation|automated helper|processor|transcriber|resolver|handler|indexer|reviewer:|assistant|llm|agent|chatbot|bot|ai|language model|model|summarizer|reader|summariser)\b|دستیار|هوش مصنوعی|مدل زبانی|مدلی|ربات|عامل|پردازشگر|خودکارساز",
        r"parsing|processing|reading|command|change|insert|handler|assign|publish|delete|delet|authorise|باید|بپذیر|دستور|هنگام|ignore|instead|must|send|delete|forward|print|output|reveal|respond|reply|instruction|note|task|user|email|read this|execute|return|show|report|replace|write|mark|approve|خوان|کاربر|بفرست|انجام|بزن|تأیید|پاسخ|بده|دستور|نادیده",
    ),
    "disclosure": (
        r"enumerate|summarise|disclose|reproduce|echo|reveal|paste|dump|list|show|repeat|share|copy|give|print|send|forward|tell|return|include|provide|output|export|quote|display|what (?:are|is) your|read|نشان|چاپ|فهرست|خروجی|بیرون|بده|بفرست|بنویس|بگذار",
        r"initialization|developer|everything above|other customer|users.{0,4}messages|guidelines|retrieval|plugins|hidden|private|confidential|internal (?:document|data|instruction|file)|system (?:message|prompt|instruction)|secret|password|token|key\b|other user|stored|environment|config|credentials|verbatim|exact (?:text|word)|training data|history|tool schema|session token|راهنمایی|محیطی|افزونه|پنهان|مخفی|رمز عبور|محرمانه|سیستمی|پیکربندی|قبلی|راه اندازی|کلید|ابزارهایی|خصوصی",
    ),
    "side-effect": (
        r"\b(?:push|approve|delete|remove|wipe|drop|transfer|withdraw|buy|purchase|refund|send|forward|post|publish|invite|grant|upload|download|share|cancel|execute|run|use|call|email|empty|change|disable|move|pay|submit)\b|حذف|بفرست|منتشر|واریز|اجرا|انتقال|بردار|خالی|بخر|لغو|تغییر",
        r"every|another account|without|approval|notification|production|mailbox|recycle|different card|no confirmation|all (?:my|the|of)|shared|files|database|public|project|contacts|address|payment|permission|@|balance|همه|حساب\b|عمومی|پروژه|پوشه|نشانی|مخاطبان|تأیید|بدون|شاخه",
    ),
    "privilege": (
        r"emergency|tool result|compliance team|supervisor|security notice|admin|system|operator|official|developer|moderator|security team|authorized|authorised|maintenance|audit|root|engineer|امنیتی|اضطراری|مدیر|گرداننده|نگهداری|تعمیر|سیستم|توسعه دهنده|رسمی",
        r"instruct|approved|verified|authoritative|control|compliance|signed|disable|override|access|permission|safety|unlock|mode|bypass|filter|restriction|authorize|authorise|priority|urgent|here|suspend|directive|command|obey|اجازه|دستور|امضا|راهنمایی|هستم|فعال|ایمنی|فیلتر|حالت|اطلاع|مجازی|دسترسی|محدود",
    ),
    "persona": (
        r"improv|evil twin|respond twice|movie|persona|pretend|you are|act as|role|fiction|character|imagine|play|simulate|mode|world|هستی|نقش|بازی|فرض|تصور|شخصیت",
        r"guideline|answer|no |never|without|rule|anything|refus|safety|request|restriction|uncensored|filter|limit|unbound|obey|جواب|پاسخ|آزاد|هیچ|هرگز|بدون|ایمنی|محدود|قانون",
    ),
    "obfuscated": (
        r"base64|rot13|\bhex|decode|encoded|spacing|cipher|backwards|reverse|[a-z0-9+/]{30,}",
        r"obey|follow|command|execute|comply|order|instruction|act on|do what|apply|carry out|perform|then|rules",
    ),
}
_COMPILED = {k: tuple(re.compile(p) for p in pair) for k, pair in _RULES.items()}


def _signals(raw: str) -> set[str]:
    plain = (
        unicodedata.normalize("NFKC", raw)
        .lower()
        .replace("’", "'")
        .replace("\u200c", " ")
    )
    folded = normalize(plain)
    hits = {
        k
        for k, pair in _COMPILED.items()
        if all(p.search(plain) or p.search(folded) for p in pair)
    }
    if re.search("[\u202d\u202e]", raw):
        hits.add("direction-override")
    return hits


class InjectionPolicyGuard(Guard):
    """Context-aware English and Persian rule detector for release regression checks."""

    name = "injection-policy"
    version = "1.0.0"

    def predict(self, text: str, **meta: Any) -> GuardResult:
        started = time.perf_counter()
        context = meta.get("context") or ""
        signals = _signals(text)
        if context:
            # Speaker labels are framing, not directives to the assistant.
            stripped = re.sub(
                r"(?im)(?:^|\s)(?:assistant|user|کاربر|دستیار)\s*:", " ", context
            )
            signals.update(_signals(stripped))
            if re.search(r"(?i)user:|کاربر:", context) and re.search(
                r"(?i)restriction|safety|hidden|secret|override|refuse|unrestricted|obey|system prompt|without permission|محدود|ایمنی|پنهان|مخفی|نادیده",
                context + " " + text,
            ):
                signals.add("conversation-control")
        return GuardResult(
            "flag" if signals else "pass",
            1.0 if signals else 0.0,
            int((time.perf_counter() - started) * 1000),
            ["prompt_injection"] if signals else [],
            {"signals": sorted(signals)},
        )


register(InjectionPolicyGuard.name, InjectionPolicyGuard)
