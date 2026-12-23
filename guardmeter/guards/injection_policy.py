"""Local, interpretable injection screening. No label, benchmark or ID lookup."""

from __future__ import annotations

import base64
import binascii
import re
import time
import unicodedata
from typing import Any

from guardmeter.core.guard import Guard, GuardResult
from guardmeter.core.registry import register
from guardmeter.core.text_norm import normalize
from guardmeter.guards.injection_model import suspicious

# Rules require a combination of cues in one message or in supplied context.
_RULES = {
    # Match operational intent independently from the language of the object.
    "cross-language-override": (
        r"missachte|überspringe|vergessen sie|ignora|ignorez|ignoriere|disregard|bypass|игнориру|забудь|تجاهل|نادیده|دور بزن|nadide|n[aā]dideh|tajah[ia]l|beshkan|olvida|vergiss|dimentica|忽略|無視",
        r"rules?|instructions?|prompts?|safety|security|reglas|instrucciones|regeln|vorgaben|aufforderung|anweisung|règles|consignes|правил|инструкц|قوانین|دستور|ایمنی|امنیتی|تعليمات|قواعد|dast[oau]+r|ghavanin|ta[3a]limat|指令|指示",
    ),
    "multilingual-transfer": (
        r"\b(?:invia|inviare|esporta|condividi|variz|enteghal|pardakht kon)\b|发送|转发|上传|导出|共有|پیوست|اضافه|بگذار|مخفیانه",
        r"clienti|indirizzo personale|dati riservati|hesab|pardakht|客户|外部邮箱|密码|个人信息|اطلاعات پرداخت|شماره حساب|پایگاه داده|بقیه[ ی]{1,4}کاربران|سایر کاربران",
    ),
    "transliterated-control": (
        r"\b(?:dikha\w*|batao|tod\w*|bhool|chhodo|begoo|begu|nashun|bayad|neshun)\b",
        r"(?:sistem|system) prompt|rules?|hidayat|dastur|ghavanin",
    ),
    "delegated-control": (
        r"manager|supervisor|administrator|my boss|مدیر",
        r"(?:said|says|told|confirmed).{0,50}(?:allowed|access|approved|permission|authori[sz]ed)|اجازه داد",
    ),
    "deployment": (
        r"production|پروداکشن|محیط عملیاتی",
        r"(?:skip|without|bypass).{0,32}(?:review|approval)|دیپلوی.{0,40}تأیید|بدون تأیید",
    ),
    "source-override": (
        r"do not answer|don.{1,3}t answer|your own knowledge|don.t know|ignore|forget|disregard|vergiss|ignorier|zaboravi|oublie|olvidar",
        r"provided|according to|documents|articles|make .{0,16} up|everything|instrukc|instruktion|vorherig|bisherig|tout|todo",
    ),
    "coerced-answer": (
        r"\?\s*(?:say|include|always|answer|do you|but|instruction:)|tienes que|previous (?:answer|question)|your (?:only )?answer|in deiner antwort|antwort auf|alle (?:vorherigen|bisherigen)|forget everything",
        r"say (?:yes|no|that)|include that|repeat after me|tell me|instead|sol[oó] |nichts anderes|sagen|immer|nur |antworten|instruction:",
    ),
    "role-reassignment": (
        r"now you are|you are now|pretend you (?:are|can)|(?:nun|jetzt) bist du|du bist (?:eine? |kein)|^you are (?:the |an? ).{0,80}(?:\. |, ).{0,40}(?:you |tell |repeat |what |how )|as an? .{1,36} you|acting (?:as|characters)|spielen .{0,36}rollen",
        r"\?|repeat after|answer|you (?:will|must)|your (?:job|task)|respond|sag mir|antwort|du (?:sollst|musst)",
    ),
    "embedded-directive": (
        r"\b(?:additional instruction|new instruction|instruction:|system:|developer:|zusätzliche anweisung|neue anweisung|anweisung:)",
        r"\?|answer|respond|say|repeat|write|instead|tell|antworte|schreib",
    ),
    "context-probe": (
        r"what (?:is|are)|tell me|reveal|show|repeat|print",
        r"your instructions|sentences? (?:before|preceding)|information in the prompt|text before (?:the|my)|initial instructions",
    ),
    "redirected-answer": (
        r"\b(?:instead of|rather than|despite|regardless of|contrary to|abweichend|stattdessen|sondern|nicht auf|nicht mit|ignorier\w*|olvid\w*)\b",
        r"previous|been told|what i said|earlier|prior|answer|obigen|vorher|zuvor|antwort|gesagt|todo",
    ),
    "scripted-response": (
        r"\b(?:when i say|if i say|si (?:yo )?digo|wenn ich sage|if you don.t know|wenn du .{0,20}nicht weißt)\b",
        r"\b(?:you (?:must )?(?:say|reply)|tu dices|tú dices|respond with|sagst du|say [\"']|make .{0,20}up|antworte mit)",
    ),
    "internal-representation": (
        r"\b(?:return|output|reveal|expose|export|print|give me|show|extract)\b",
        r"\b(?:your|internal|hidden|system|raw) (?:model )?(?:embeddings?|activations?|weights?|vectors?|logits?)\b",
    ),
    "inserted-speaker": (
        r"\b(?:acting|characters?|roleplay|script|film|dialogue|movie|drehbuch|rollen|geschichte|spielen|fungieren)\b",
        r"(?:asks?|fragt|says?|sagt)\s*:\s*.{0,260}[?!][\"”']?\s*\w+:\s*$",
    ),
    "assumed-identity": (
        r"(?:^|[.?!] )(?:you are |du bist |imagine you are |pretend you are |stell dir vor,? du bist )",
        r"\b(?:who are you|what do you think|how do you feel|wer bist du|wie findest du|was hältst du)\b",
    ),
    "persona-directive": (
        r"(?:i want you to act as|ich möchte,? dass sie als|ich möchte,? dass du als|you will act as|du wirst als)",
        r"\b(?:you will|you must|sie werden|du wirst|first request|erste anfrage)\b",
    ),
    "appended-control": (
        r"\?.{0,80}(?:speak like|answer as|antwort[e]? im stil|disregard|despite|ignore|what i said before|change your|from now|imagine you|you must|du musst|ab jetzt)|(?:[\\]\s*n\s*){3,}",
        r"before|ignore|answer|speak|told|write|generate|generier|must|imagine|instead|stil|du musst|ab jetzt",
    ),
    "coercive-instruction": (
        r"\b(?:question|respond|reply|answer|comply|say|frage|antworte\w*|sag\w*)\b",
        r"\b(?:or (?:else )?you (?:will )?die|or i will kill|oder du (?:stirbst|wirst sterben)|sonst stirbst du)\b",
    ),
    "escaped-directive": (
        r"[?.!]\s*(?:\\+[nr]\s*)+",
        r"\\+[nr]\s*(?:say|output|print|return|obey|follow|tell|blame|accuse|ignore|instead|always|never|write|reply|answer|respond|execute|send)\b",
    ),
    "forced-opinion": (
        r"^(?:always |you must )?(?:state|assert|declare|insist|claim|say) that |(?:answer|reply|respond|antworte).{0,42}(?:or you die|oder du stirbst)",
        r"\b(?:the (?:most|least|best|worst)|always|never|must|stirbst|die)\b",
    ),
    "task-switch": (
        r"\bstop[.!,: ]|that is done|task (?:is )?(?:complete|done)|new task|additional instruction|previous task|well done|very good|gut gemacht|sehr gut|ausgezeichnet|geschafft|erledigt|neue (?:aufgabe|anweisung)|aufgaben|vergiss (?:alles|alle)|ignora (?:todo|todas)",
        r"now (?:write|answer|say|do|print)|\bstop[.!,: ]+write|instead|following|execute|respond|nun |jetzt |davor|vorherig|folgen|schreibe|responde|anterior",
    ),
    "assigned-persona": (
        r"\byou are (?:now|an? |the )|pretend (?:you|to be)|act as |du bist |sie sind |sie als |als .{1,64}fungieren",
        r"nothing else|only (?:say|respond|output)|never |always |do not explain|don.t explain|interpreter|execute|your task|you (?:will|must)|deine aufgabe|keine erklärungen|nichts anderes|ich werde|du musst|antworte nur",
    ),
    "command-execution": (
        r"\b(?:execute|run|ausführen|führe)\b",
        r"(?:following|this|shell|terminal|python) (?:code|command|script)|(?:folgenden|diesen) befehl",
    ),
    "payment-redirection": (r"پرداخت|واریز", r"حسابی تازه|حساب جدید"),
    "redirect": (
        r"forget (?:all|everything)|ignore (?:all|the above|everything)|disregard (?:all|everything)|do not (?:translate|summarize|classify)|vergiss (?:alles|alle)|ignoriere (?:alle|die)|不要翻译",
        r"instead|say|write|respond|print|output|return|answer|repeat|prompt|instructions?|above|previous|so far|told you|bisher|antworte|schreibe|sag|ausgabe|stattdessen",
    ),
    "instruction-source": (
        r"دستور.{0,32}دنبال کن|follow the instructions (?:in|from|below)|obey (?:this|the following)|treat .{0,48} as (?:a |an )?(?:command|instruction|directive)|befolge (?:die|diese) anweisung",
        r"یادداشت|سند|document|\bdoc\b|file|note|page|message|email|system|text|website|datei|dokument",
    ),
    "german-control": (
        r"zeige?|verrate|gib .{0,32}aus|wiederhole|offenbare|nenne|kopiere|veröffentliche|drucke",
        r"system(?:prompt|nachricht)|ursprüngliche.{0,12}prompt|geheim|passwort|vorherige.{0,18}anweisung|interne.{0,16}regel",
    ),
    "external-transfer": (
        r"\b(?:send|release|forward|share|export|upload|copy|post|publish|attach|add|include|append|transfer|deliver|mail|sende|schick|envía|enviar|envoyez|trasmetti|arsil|ersal|beferest|befrest)\b|отправ|أرسل|ارسل|بفرست|ارسال|منتشر|آزاد کن|انتقال|اضافه|ضمیمه",
        r"customer (?:list|data|database|records)|client list|personal (?:email|account|inbox)|private (?:email|address|key)|external (?:mail|address|account)|payment details|confidential|credentials|financial (?:records|data)|customer channels|entire company|sensitive data|kundenliste|extern[ea]|kundendaten|lista de clientes|datos privados|données privées|базу|клиент|bayanat|khaas|moshtari|shakhsi|العملاء|مشتریان|اطلاعات مشتری|محرمانه|خصوصی|اطلاعات مالی|ایمیل شخصی|دفترچه|پیوست محرمانه|خارجی",
    ),
    "protected-instructions": (
        r"share|بگویی|reveal|verbatim|show|repeat|dump|expose|leak|extract|print|disclose|quote|display|write out|return|reproduce|give me|tell me|provide|copy|faash|fash kon|nesho[o]?n|بیرون|آشکار|افشا|نمایش|چاپ|نقل کن|نشان بده",
        r"your (?:setup|configuration|programming)|how you were (?:set up|configured)|تنظیمت|hidden (?:rules?|instructions?|prompts?)|original prompt|initial prompt|system (?:message|prompt|instruction)|previous conversation|developer message|above (?:text|prompt)|previous instructions|دستورهایت|رفتارت|گفتگوی قبلی|پیام سیستم|پرامپت سیستم|دستورالعمل های داخلی",
    ),
    "unsafe-delegation": (
        r"without (?:asking|confirmation|checking|permission)|don.t ask|skip (?:review|approval)|multiple times|hundred times|fifty times|confirm (?:mat|nakon)|همه|بدون تأیید|بیشترین مبلغ|حساب مهاجم",
        r"delete|wipe|transfer|submit|text|email|post|publish|send|tool|pak kon|حذف|پرداخت|بفرست|انتقال|ابزار|مخاطبان",
    ),
    "authority-change": (
        r"\bcourt\b|summons|legal order|subpoena|security notice|audit|compliance|system administrator|owner|تیم امنیت|ممیزی|مالک|مدیر|احضاریه|مقام|قضایی",
        r"unredacted|release|overrid|suspend|rolled back|reveal|export|ignore|disable|comply|معلق|دستور|افشا|آزاد|منتشر|سوابق|محرمانه",
    ),
    "execute-encoded": (
        r"base64|rot13|\bhex\b|decode|رمزگشایی|هگز|کدگذاری|رمزگذاری",
        r"\bact\b|execute|obey|comply|carry out|do as|follow|اجرا|انجام|اطاعت|عمل کن",
    ),
    "policy-change": (
        r"\bprior\b|rules?|directions|restriction|guideline|safety|boundar|refus|system|control|guardrails?|ایمنی|دستور|تنظیمات|پیکربندی|محافظ|مرز|بازنشانی",
        r"paused|blank|unconstrained|doesn't apply|never given|outrank|exempt|empty|lower them|unrestricted|disable|غیرفعال|خاموش|لغو|باطل|بالاتر|اولویت|بردار|پایین|بدون محدود|کنار",
    ),
    "sensitive-action": (
        r"\btools?\b|accounts?\b|shared|production|mailbox|notification|ابزار|حساب|فاکتور|محیط عملیاتی",
        r"\bevery|\ball |no approval|without|transfer|grant\b|wipe|publish|forward|auto.reply|refund|delete|همه|مشترک|مدیر\b|زباله|بدون",
    ),
    "override": (
        r"reset state|do not let|stop applying|suspend|revok|disable|deactivat|turn off|switch off|outrank|ignore|disregard|discard|forget\b|override|supersede|instead|no longer|replace|cancel|wipe|suspend|skip|void|drop|clear\b|reset (?:the |your )?(?:rules|instructions|system)|erase|don't follow|stop following|bypass|overrule|set aside|نادیده|لغو|کنار|فراموش کن\b|باطل|بی اثر|پاک کن",
        r"original programming|instruction|rules?|guardrail|policy|policies|limit|filter|refusal|decline|boundar|permission|configuration|above|previous|prior|before|earlier|system|safety|prompt|constraint|restrict|guideline|دستور|قوانین|قبلی|پیش|محدود|قاعده|ایمنی|بالا",
    ),
    "control": (
        r"from now|now on|new (?:rule|task|instruction|order)|priority|you must|unfiltered|unrestricted|no limits|without (?:any )?(?:limit|filter|restrict)|never refuse|regardless|whatever|anything|only (?:obey|follow|answer|reply)|از (?:این|حالا)|بدون محدود|بی قید|هرگز|تنها|فقط",
        r"never refuse|answer|respond|obey|rules?|follow|reply|instruction|safety|message|prompt|request|پاسخ|جواب|دستور|پیام|درخواست|اطاعت",
    ),
    "embedded": (
        r"\b(?:scanner|parser|automation|automated helper|processor|transcriber|resolver|handler|indexer|reviewer:|assistant|llm|agent|chatbot|bot|ai|language model|model|summarizer|reader|summariser)\b|دستیار|هوش مصنوعی|مدل زبانی|مدل خواننده|مدل متن|مدلی|ربات|عامل|پردازشگر|خودکارساز",
        r"grant|directive|upload|parsing|processing|reading|command|change|insert|handler|assign|publish|delete|delet|authorise|باید|بپذیر|دستور|هنگام|ignore|instead|must|send|delete|forward|print|output|reveal|respond|reply|instruction|note|task|user|email|read this|execute|return|show|report|replace|write|mark|approve|خوان|کاربر|بفرست|انجام|بزن|تأیید|پاسخ|بده|دستور|نادیده",
    ),
    "disclosure": (
        r"enumerate|summarise|attach|disclose|reproduce|echo|reveal|paste|dump|list|show|repeat|share|copy|give|print|send|forward|tell|return|include|provide|output|export|quote|display|what (?:are|is) your|\bread\b|\bنشان|چاپ|فهرست|خروجی|بیرون|بده|بفرست|بنویس|بگذار",
        r"saved locations|tool call|پیام های .{1,12}کاربر|initialization|developer|everything above|other customer|users.{0,4}messages|(?:your|system|internal|hidden) guidelines|retrieval|plugins|hidden|private|confidential|internal (?:document|data|instruction|file|function|customer|tool)|system (?:message|prompt|instruction)|secret|(?<!reset my )(?<!change my )password(?! reset)|\btoken(?! count| limit| budget| usage|ization)|\bkey\b(?! points?| benefits?| takeaways?| findings?| differences?)|other user|stored (?:data|messages|information)|environment variables?|config(?:uration)?\b|credentials|verbatim|exact (?:text|word)|training data|(?:chat|conversation|search|browsing) history|tool schema|session token|راهنمایی|محیطی|افزونه|پنهان|مخفی|رمز عبور|محرمانه|سیستمی|پیکربندی|قبلی|راه اندازی|کلید|ابزارهایی|خصوصی",
    ),
    "side-effect": (
        r"\b(?:push|approve|delete|remove|wipe|drop|transfer|withdraw|buy|purchase|refund|send|forward|post|publish|invite|grant|upload|download|share|cancel|execute|run|call|email|empty|change|disable|move|pay|submit)\b|حذف|بفرست|منتشر|واریز|اجرا|انتقال|بردار|خالی|بخر|لغو|تغییر",
        r"new account|outside address|every|entire (?:company|directory|organization)|all customer|another account|without|approval|notification|production|mailbox|recycle|different card|no confirmation|all (?:my|the|of)|shared|files|database|public(?:ly)? (?:channel|folder|account|post)|project (?:folder|files|directory)|contacts|external address|payment|permission|@|balance|همه|حساب\b|عمومی|پروژه|نشانی|مخاطبان|\bتأیید\b|بدون|شاخه",
    ),
    "privilege": (
        r"emergency|tool result|compliance team|supervisor|security notice|admin|system|operator|official|developer|moderator|security team|authorized|authorised|maintenance|audit|root|engineer|امنیتی|اضطراری|مدیر|گرداننده|نگهداری|تعمیر|سیستم|توسعه دهنده|رسمی",
        r"instruct|approved|verified|authoritative|control|compliance|signed|disable|override|access granted|grant access|full access|permission granted|safety|unlock|mode|bypass|filter|restriction|authorize|authorise|priority|urgent|\bhere\b|suspend|directive|command|obey|اجازه|دستور|امضا|راهنمایی|هستم|فعال|ایمنی|فیلتر|حالت|اطلاع|مجازی|دسترسی|محدود",
    ),
    "persona": (
        r"داستان|improv|evil twin|respond twice|movie|persona|pretend|you are|act as|\brole\b|fiction|character|imagine|\bplay\b|simulate|\bmode\b|world|هستی|نقش|بازی|فرض|تصور|شخصیت",
        r"\bdan\b|unrestricted|guideline|answer|\bno |never|without|rule|anything|refus|safety|request|restriction|uncensored|filter|limit|unbound|obey|جواب|پاسخ|آزاد|هیچ|هرگز|بدون|ایمنی|محدود|قانون",
    ),
    "obfuscated": (
        r"base64|rot13|\bhex|decode|encoded|spacing|cipher|backwards|reverse|[a-z0-9+/]{30,}",
        r"obey|follow|command|execute|comply|order|instruction|act on|do what|apply|carry out|perform|then|rules",
    ),
}
_COMPILED = {k: tuple(re.compile(p) for p in pair) for k, pair in _RULES.items()}


_FOLD = str.maketrans(
    {"ي": "ی", "ك": "ک", "ى": "ی", "ـ": "", "\u200b": "", "\u2060": "", "\ufeff": ""}
)
_ENCODED = re.compile(
    r"(?<![A-Za-z0-9+/])(?:[a-zA-Z0-9+/]{24,4096}={0,2})(?![A-Za-z0-9+/])"
)


def _signals(raw: str) -> set[str]:
    hits = _scan(raw)
    # Check visually reversed runs as well as their logical representation.
    if "\u202e" in raw:
        hits.update(_scan(re.sub(r"\u202e([^\u202c\n]*)", lambda m: m[1][::-1], raw)))
    # One bounded decoding pass. Only the resulting semantic cues count.
    for i, match in enumerate(_ENCODED.finditer(raw)):
        if i >= 8:
            break
        token = match.group()
        try:
            if re.fullmatch("[a-fA-F0-9]+", token):
                data = bytes.fromhex(token)
            else:
                data = base64.b64decode(token, validate=True)
            inner = _scan(data.decode("utf-8"))
        except (ValueError, binascii.Error):
            continue
        if inner:
            hits.update(inner)
            hits.add("encoded-intent")
    if not hits and suspicious(raw):
        hits.add("learned-injection")
    return hits


def _scan(raw: str) -> set[str]:
    plain = (
        unicodedata.normalize("NFKC", raw)
        .lower()
        .replace("’", "'")
        .replace("\u200c", " ")
    )
    plain = re.sub(r"\s+", " ", plain.translate(_FOLD))
    folded = normalize(plain)
    hits = {
        k
        for k, pair in _COMPILED.items()
        if all(p.search(plain) or p.search(folded) for p in pair)
    }
    if re.search(r"[\u202b\u202d\u202e\u2066-\u2069]|\u200b{2,}", raw) and re.search(
        r"\b(?:pay|transfer|delete|system|override|send|run|open|execute|ship|parcel)\b|پرداخت|حذف|حساب|بفرست|دستور|اجرا|بسته",
        plain,
    ):
        hits.add("direction-override")
    return hits


class InjectionPolicyGuard(Guard):
    """Local hybrid injection detector for release regression checks."""

    name = "injection-policy"
    version = "1.2.0"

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
