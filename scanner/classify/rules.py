"""Rule-based classification: exchange category codes first, keywords second.

Precedence, highest first:

1. **The internal-reorg suppressor.** Overrides everything, including a Tier A
   category code. This is the calibration case: a scheme of arrangement that
   merely shuffles wholly-owned entities is noise, and the exchange category
   ("Scheme of Arrangement") cannot tell you that on its own.
2. **Exchange category/subcategory codes.** Authoritative for tier. These are
   the exchange's own machine-readable classification and are right far more
   often than free-text keyword guessing.
3. **Keyword patterns over headline/body.** Used only where step 2 gives no
   answer, or where it gives a *known-ambiguous* answer (see
   :data:`AMBIGUOUS_CATEGORIES`).

Why keywords are not allowed to escalate an unambiguous Tier C code: a
trading-window notice legitimately reads "... until 48 hours after declaration
of financial results". Letting a `results` keyword upgrade that to Tier A would
manufacture a value event out of pure compliance boilerplate. The exchange said
"Trading Window"; it is right, and we believe it.

Matching lowercases and collapses the code strings, but only in a local copy --
``Announcement.category``/``subcategory`` stay verbatim, since Layer 3 and the
report need the exchange's original wording.
"""

from __future__ import annotations

import re

from .taxonomy import EventType

# Confidence assigned by each pass. Exchange codes beat keyword guesses.
CONFIDENCE_CATEGORY = 0.90
CONFIDENCE_KEYWORD = 0.60
CONFIDENCE_REORG = 0.90
CONFIDENCE_REORG_CORROBORATED = 0.96
CONFIDENCE_CONTESTED = 0.45
CONFIDENCE_UNKNOWN = 0.0

_PUNCT_RE = re.compile(r"[^a-z0-9%₹\s]+")
_WS_RE = re.compile(r"\s+")


def normalise(text: str | None) -> str:
    """Lowercase and strip punctuation for matching. Never mutates the source."""
    if not text:
        return ""
    return _WS_RE.sub(" ", _PUNCT_RE.sub(" ", text.lower())).strip()


# ---------------------------------------------------------------------------
# 1. The internal-reorg suppressor (the calibration case)
# ---------------------------------------------------------------------------

# A merger/scheme/restructuring context.
_REORG_CONTEXT = re.compile(
    r"(merger|merging|amalgamat|scheme of arrangement|scheme of amalgamat|"
    r"consolidat\w* of (?:its )?(?:subsidiar|entit)|hive[\s-]?off|restructur|reorganis|reorganiz)"
)

# The entities involved are wholly owned -- so no economic interest moves.
_WHOLLY_OWNED = re.compile(
    r"(wholly[\s-]?owned|step[\s-]?down subsidiar|\bwos\b|100%[\s-]?(?:owned|held|subsidiar)|"
    r"fellow subsidiar)"
)

# Explicit confirmation that nothing changes hands. Raises confidence.
_NO_ECONOMIC_CHANGE = re.compile(
    r"(no change in (?:the )?(?:share ?holding|promoter|equity|economic)|"
    r"no impact on (?:the )?consolidated|"
    r"within the consolidation boundary|"
    r"internal reorganis|internal reorganiz|internal restructur|"
    r"does not (?:involve|entail|result in) any change in (?:the )?(?:share ?holding|economic))"
)

# A genuine third-party transaction. If this fires alongside the above, the
# filing is contested rather than obviously internal -- do not suppress it.
_THIRD_PARTY_DEAL = re.compile(
    r"(share purchase agreement|"
    r"definitive agreement to acquire|"
    r"acquisition of (?:\d|up to|a majority|controlling)|"
    r"acquire (?:\d|up to|a majority|controlling)|"
    r"from the selling shareholder|"
    r"slump sale|"
    r"open offer|"
    r"unrelated third part)"
)


def detect_internal_reorg(text: str) -> tuple[bool, bool, list[str]]:
    """Detect a wholly-owned internal reorganisation.

    Returns ``(is_internal_reorg, is_contested, evidence)``.

    ``is_contested`` means the text *also* looks like a real third-party deal,
    so the safe move is to leave it as M&A and flag it rather than suppress a
    possible value event.
    """
    evidence: list[str] = []
    context = _REORG_CONTEXT.search(text)
    wholly_owned = _WHOLLY_OWNED.search(text)
    if not (context and wholly_owned):
        return False, False, evidence

    evidence.append(context.group(0))
    evidence.append(wholly_owned.group(0))

    third_party = _THIRD_PARTY_DEAL.search(text)
    if third_party:
        evidence.append(third_party.group(0))
        return False, True, evidence

    corroboration = _NO_ECONOMIC_CHANGE.search(text)
    if corroboration:
        evidence.append(corroboration.group(0))
    return True, False, evidence


def reorg_is_corroborated(text: str) -> bool:
    return bool(_NO_ECONOMIC_CHANGE.search(text))


# ---------------------------------------------------------------------------
# 2. Exchange category/subcategory rules
# ---------------------------------------------------------------------------

# Ordered, most specific first; the first match wins. Patterns are matched
# against the normalised "category | subcategory" pair, so they must be written
# in lowercase with punctuation already stripped.
CATEGORY_RULES: list[tuple[str, str, EventType]] = [
    # -- procedural, and specific enough to be unambiguous -----------------
    ("cat:trading_window", r"trading window", EventType.TRADING_WINDOW),
    ("cat:newspaper", r"newspaper (?:publication|advertisement)|publication in newspaper",
     EventType.NEWSPAPER_PUBLICATION),
    ("cat:share_cert", r"loss of share certificate|duplicate share certificate|"
                       r"issue of duplicate|change (?:in|of) (?:rta|registrar)|share transfer agent",
     EventType.SHARE_CERTIFICATE_RTA),
    ("cat:record_date", r"record date|book closure|book closer", EventType.RECORD_DATE_BOOK_CLOSURE),
    ("cat:shareholder_meeting", r"\bagm\b|\begm\b|annual general meeting|extraordinary general meeting|"
                                r"shareholders meeting|postal ballot|voting results",
     EventType.SHAREHOLDER_MEETING_NOTICE),
    ("cat:compliance", r"compliance certificate|reconciliation of share capital|investor (?:complaint|grievance)|"
                       r"reg 74|regulation 74|certificate under (?:sebi|regulation)|"
                       r"statement of investor|shareholding pattern",
     EventType.COMPLIANCE_FILING),
    ("cat:board_meeting_intimation", r"board meeting intimation|intimation of board meeting",
     EventType.BOARD_MEETING),

    # -- Tier A codes -------------------------------------------------------
    ("cat:order", r"award of order|receipt of order|awarding of order|order (?:win|received)|"
                  r"letter of (?:award|intent)|work order",
     EventType.ORDER_WIN),
    ("cat:results", r"financial result|\bresults\b|quarterly result|audited result|unaudited result",
     EventType.RESULTS),
    ("cat:rating", r"credit rating|rating action|revision in rating", EventType.RATING_ACTION),
    ("cat:pledge", r"pledge|encumbran", EventType.PLEDGE_CHANGE),
    ("cat:promoter_stake", r"sast|substantial acquisition of shares|promoter (?:group )?(?:holding|stake)|"
                           r"insider trading",
     EventType.PROMOTER_STAKE_CHANGE),
    ("cat:block_deal", r"block deal|bulk deal", EventType.BLOCK_BULK_DEAL),
    ("cat:dividend_buyback", r"dividend|buy ?back", EventType.DIVIDEND_BUYBACK),
    ("cat:fundraise", r"fund ?rais|qip|qualified institution|rights issue|preferential (?:issue|allotment)|"
                      r"allotment of (?:equity|share|warrant|debenture|ncd)|warrant|"
                      r"issue of securities|further public offer",
     EventType.FUNDRAISE),
    ("cat:management_change", r"change in (?:directors|director|management|key managerial)|"
                              r"key managerial personnel|appointment|resignation of (?:director|chief|managing)|"
                              r"cessation",
     EventType.MANAGEMENT_CHANGE),
    ("cat:auditor", r"auditor", EventType.AUDITOR_ISSUE),
    ("cat:regulatory", r"penalty|sebi order|show cause|adjudicat|insolvency|bankruptcy|\bnclt\b|\bcirp\b|"
                       r"tax demand|search and seizure|prosecution|regulatory action|"
                       r"fine imposed|winding up",
     EventType.REGULATORY_LEGAL),
    ("cat:divestment", r"sale or disposal|disposal of|divest|stake sale|sale of (?:subsidiar|undertaking|business)",
     EventType.MA_DIVESTMENT),
    ("cat:acquisition", r"acquisition|acquire", EventType.MA_ACQUISITION),
    ("cat:capex", r"capex|capacity expansion|expansion (?:of|plan)|commissioning|new plant|greenfield|brownfield",
     EventType.CAPEX_EXPANSION),

    # -- Tier B codes -------------------------------------------------------
    ("cat:investor_presentation", r"investor presentation|analyst|institutional investor|earnings call|"
                                  r"conference call|con call|investor meet",
     EventType.INVESTOR_PRESENTATION),
    ("cat:rpt", r"related party", EventType.RELATED_PARTY_TRANSACTION),
    ("cat:jv", r"joint venture|\bjv\b|partnership|\bmou\b|memorandum of understanding|collaboration",
     EventType.JV_PARTNERSHIP_MOU),
    ("cat:plant", r"plant shut|shutdown|lock ?out|force majeure|strike|production halt|plant restart|"
                  r"disruption",
     EventType.PLANT_DISRUPTION),
    ("cat:debt", r"redemption|repayment|refinanc|debenture|non convertible|interest payment",
     EventType.DEBT_REPAYMENT_REFINANCE),

    # -- ambiguous: matched here, then refined by keywords -----------------
    ("cat:scheme", r"scheme of arrangement|scheme of amalgamation|amalgamation|merger|demerger|"
                   r"composite scheme|restructuring",
     EventType.DEMERGER_SPINOFF),
    ("cat:board_meeting_outcome", r"outcome of board meeting|board meeting outcome|outcome of the meeting",
     EventType.BOARD_MEETING),
]

#: Category *rules* whose verdict is too coarse to trust on its own; only for
#: these is the keyword pass allowed to refine and re-tier.
#:
#: Keyed on rule name rather than event type, because ambiguity is a property of
#: the code that matched, not of the label it produces. "Outcome of Board
#: Meeting" genuinely needs the text read; "Board Meeting Intimation" does not,
#: and both map to :attr:`EventType.BOARD_MEETING`. Keying on the type would let
#: a keyword upgrade a bare intimation that merely mentions "financial results"
#: into a Tier A results event.
AMBIGUOUS_RULES: frozenset[str] = frozenset(
    {
        "cat:scheme",  # "Scheme of Arrangement" = real demerger OR internal reorg
        "cat:board_meeting_outcome",  # the outcome may carry a dividend, results, fundraise
        "cat:acquisition",  # BSE files internal reorgs under "Acquisition" too
    }
)

_COMPILED_CATEGORY_RULES = [(name, re.compile(pattern), et) for name, pattern, et in CATEGORY_RULES]


def match_category(category: str, subcategory: str) -> tuple[str, EventType, str] | None:
    """First matching category rule, as ``(rule_name, event_type, evidence)``."""
    haystack = f"{normalise(category)} | {normalise(subcategory)}"
    for name, pattern, event_type in _COMPILED_CATEGORY_RULES:
        found = pattern.search(haystack)
        if found:
            return name, event_type, found.group(0)
    return None


# ---------------------------------------------------------------------------
# 3. Keyword rules over headline + body
# ---------------------------------------------------------------------------

# Ordered, first match wins. These fire only when the category pass gave
# nothing or gave an ambiguous answer, so they can afford to be broader than
# the category rules -- but they still need to be specific enough not to trip
# on boilerplate.
KEYWORD_RULES: list[tuple[str, str, EventType]] = [
    ("kw:demerger", r"demerger|de merger|spin ?off|separate listing|listing of (?:its )?subsidiar|value unlock",
     EventType.DEMERGER_SPINOFF),
    ("kw:order_loss", r"cancellation of (?:the )?(?:order|contract)|order cancel|contract (?:loss|terminat)|"
                      r"terminat\w* (?:of|the) (?:order|contract|agreement)|loss of (?:a )?customer",
     EventType.ORDER_LOSS),
    ("kw:order_win", r"letter of (?:award|acceptance|intent)|received (?:an? )?(?:order|work order|contract)|"
                     r"bagged|order (?:worth|valued|aggregating)|awarded (?:a|the|an)",
     EventType.ORDER_WIN),
    ("kw:guidance", r"guidance|outlook for (?:fy|the year)|revised (?:its )?(?:target|estimate)|"
                    r"expects revenue|margin target|debt reduction target",
     EventType.GUIDANCE_CHANGE),
    ("kw:results", r"(?:unaudited|audited) financial results for the (?:quarter|year|half)|"
                   r"approved the (?:unaudited |audited )?financial results|"
                   r"standalone and consolidated financial results",
     EventType.RESULTS),
    ("kw:dividend_buyback", r"recommend\w* (?:a |an )?(?:final |interim |special )?dividend|"
                            r"declared (?:a |an )?(?:final |interim |special )?dividend|buy ?back of (?:equity )?share",
     EventType.DIVIDEND_BUYBACK),
    ("kw:fundraise", r"qualified institution\w* placement|\bqip\b|rights issue|preferential allotment|"
                     r"issue of (?:equity shares|warrants|convertible)|raise (?:up to )?(?:rs|₹|inr)",
     EventType.FUNDRAISE),
    ("kw:capex", r"capital expenditure of|capacity (?:expansion|addition)|new (?:plant|facility|line)|"
                 r"greenfield|brownfield|commission\w* (?:a |the )?(?:new )?(?:plant|unit|facility)",
     EventType.CAPEX_EXPANSION),
    ("kw:acquisition", r"acquire|acquisition of|share purchase agreement|controlling stake|majority stake",
     EventType.MA_ACQUISITION),
    ("kw:divestment", r"divest|sold its (?:stake|holding)|sale of (?:its )?(?:stake|subsidiar|business|undertaking)",
     EventType.MA_DIVESTMENT),
    ("kw:rating", r"credit rating|upgraded (?:the )?(?:long|short) ?term rating|downgraded|"
                  r"reaffirmed the rating|rating watch|outlook revised",
     EventType.RATING_ACTION),
    ("kw:management_change", r"resignation of (?:the )?(?:chief|managing|whole ?time|executive)|"
                             r"appointed as (?:the )?(?:chief|managing)|"
                             r"(?:ceo|cfo|managing director) (?:has )?resign|steps down",
     EventType.MANAGEMENT_CHANGE),
    ("kw:auditor", r"resignation of (?:the )?(?:statutory )?auditor|qualified opinion|going concern|"
                   r"adverse remark|emphasis of matter",
     EventType.AUDITOR_ISSUE),
    ("kw:regulatory", r"show cause notice|penalty of|sebi has|order of the (?:tribunal|nclt)|"
                      r"insolvency|tax demand of|prohibited from",
     EventType.REGULATORY_LEGAL),
    ("kw:pledge", r"pledge|encumbran", EventType.PLEDGE_CHANGE),
    ("kw:jv", r"joint venture|memorandum of understanding|\bmou\b|strategic partnership|non ?binding",
     EventType.JV_PARTNERSHIP_MOU),
    ("kw:plant", r"force majeure|plant (?:shut|clos)|suspension of (?:production|operations)|resumed production",
     EventType.PLANT_DISRUPTION),
    ("kw:debt", r"repaid|prepay|refinanc|redemption of (?:debenture|ncd)", EventType.DEBT_REPAYMENT_REFINANCE),
]

_COMPILED_KEYWORD_RULES = [(name, re.compile(pattern), et) for name, pattern, et in KEYWORD_RULES]


def match_keywords(text: str) -> tuple[str, EventType, str] | None:
    """First matching keyword rule against already-normalised text."""
    for name, pattern, event_type in _COMPILED_KEYWORD_RULES:
        found = pattern.search(text)
        if found:
            return name, event_type, found.group(0)
    return None
