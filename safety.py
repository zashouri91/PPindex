"""Safety & security lens for PulsePoint comments.

The main keyword taxonomy (taxonomy.py) has no safety theme, and changing it would move
every card. This module is a separate, read-only lens used by the Safety & Security
report card (safety_report.py):

  * TOPICS: sentence-level keyword rules for four topics, each with exclusions for the
    common false hits found while tuning (computer mice, software bugs, badge swipes for
    attendance, "stealing" a reserved desk, a "trip" to the office, ...).
  * mention_tone(): a tone for each mention (Concern / Positive / Mixed / Neutral) from
    safety-specific cues, falling back to the card-wide sentiment model.
  * pick_quotes(): short example sentences for the card — site-only labels, never role or
    tenure, only from sites with at least QUOTE_MIN_SITE_N respondents, and never a
    sentence that appears to name a person or describe a specific incident.

The rules are automated and have not been validated against labels made by a person.
"""
import re

import pandas as pd

from sentiment import score_sentiment

PERSONAL, SECURITY, BUILDING, HEALTH = ("Personal safety & crime", "Security staff & access",
                                        "Building & emergency safety", "Health & hygiene risks")
TOPIC_ORDER = [PERSONAL, SECURITY, BUILDING, HEALTH]
TOPIC_SHORT = {PERSONAL: "Personal safety", SECURITY: "Security & access",
               BUILDING: "Building & emergency", HEALTH: "Health & hygiene"}
TOPIC_SCOPE = {
    PERSONAL: "feeling safe, crime and theft, harassment, the neighbourhood, and the walk from parking "
              "(garages, lots, lighting, after dark)",
    SECURITY: "security staff and the front desk, badges and turnstiles, visitors, door access, cameras "
              "and locking up valuables",
    BUILDING: "hazards (trip hazards, falling items, slippery floors), fire drills and evacuation, "
              "first aid / AEDs, getting stuck in an elevator or booth",
    HEALTH: "pests, mold, air quality, illness and germs, and sanitising shared desks and equipment",
}

QUOTE_MIN_SITE_N = 30      # quotes only from sites with at least this many respondents


def _rx(*parts):
    return re.compile("|".join(parts), re.I)


_ROUTE_PLACE = _rx(r"\bpark(?:ing|ed)?\b", r"\bgarages?\b", r"\b(?:parking )?(?:lots?|decks?)\b",
                   r"\bwalk(?:s|ed|ing)? (?:to|from|into|in|out|through|across|back)\b", r"\bwalkways?\b",
                   r"\bstreets?\b", r"\bneighbo(?:u)?rhoods?\b", r"\bdowntown\b", r"\bsidewalks?\b", r"\bcrosswalks?\b",
                   r"\btunnels?\b", r"\bat night\b", r"\bafter dark\b")
_ROUTE_RISK = _rx(r"\bun-?safe\b", r"\bsafe(?:ty|ly)?\b", r"\bdanger", r"\bpoorly lit\b", r"\bwell[- ]lit\b",
                  r"\b(?:no|bad|poor|more|better|dim|low) lighting\b", r"\blights? (?:are |were |is )?(?:out|off|burned out)\b",
                  r"\bdark\b", r"\bcrime", r"\bsecurity\b", r"\bescort", r"\bscary\b", r"\bsketchy\b", r"\balone\b",
                  r"\bbroken into\b", r"\bbreak-ins?\b", r"\btheft\b", r"\bhomeless", r"\bicy\b", r"\bslipp", r"\buneasy\b")

# topic -> {"inc": regex, "exc": regex of phrases that cancel an include match inside them,
#           "pairs": [(place, risk)] — sentence must match both}
TOPICS = {
    PERSONAL: {
        "inc": _rx(r"\bun-?safe\b", r"\bsafe(?:ty)?\b", r"\bsafer\b", r"\bfeel(?:s|ing)? (?:secure|insecure|uneasy)\b",
                   r"\b(?:personal|public|physical|employee|associate|women's) security\b",
                   r"\bcrimes?\b", r"\bcriminal\b", r"\btheft\b", r"\bthie(?:f|ves)\b", r"\bstolen\b", r"\brobb(?:ed|ery|eries)\b",
                   r"\bbreak-ins?\b", r"\bbroken into\b", r"\bbroke into\b", r"\bvandali[sz]", r"\bassault", r"\bharass",
                   r"\bstalk(?:ed|ing|er)\b", r"\bthreat(?:s|en\w*)?\b", r"\bviolen(?:t|ce)\b", r"\bgunshots?\b", r"\bshootings?\b",
                   r"\bshooters?\b", r"\bweapons?\b", r"\bhomeless", r"\bunhoused\b", r"\bpanhandl", r"\bloiter", r"\btrespass",
                   r"\bsuspicious\b", r"\bpolice\b", r"\bdangerous\b", r"\bsketchy\b", r"\bscary\b", r"\baccosted\b", r"\bmugg(?:ed|ing)\b",
                   r"\bcar ?jack"),
        "exc": _rx(r"\bsafe to say\b", r"\bto be safe\b", r"\bbetter safe\b", r"\bplay(?:ing)? it safe\b", r"\bsafe bet\b",
                   r"\blike (?:a |an )?criminals?\b",
                   r"\bthreat(?:s)? (?:to|of) (?:my |our |the )?(?:productivity|focus|work|career|job)"),
        "pairs": [(_ROUTE_PLACE, _ROUTE_RISK)],
    },
    SECURITY: {
        "inc": _rx(r"\bsecurity\b", r"\bguards?\b", r"\bturnstiles?\b", r"\bcard readers?\b", r"\bkey ?cards?\b", r"\bfobs?\b",
                   r"\bvisitors?\b", r"\btailgat", r"\bcctv\b", r"\bsecurity cameras?\b", r"\bsurveillance\b", r"\bbadg(?:e|es|ed|ing)\b",
                   r"\baccess (?:card|badge|control)\b", r"\bdoors? (?:are |is |were |was )?(?:propped|unlocked|left open|not locked|not locking)\b",
                   r"\block(?:able|ing) (?:drawers?|cabinets?|storage|spaces?|rooms?|offices?|doors?|mechanism|pedestals?)\b",
                   r"\block (?:up|away) (?:my |our )?(?:valuables|belongings|laptops?|bags?|purses?|things|items)\b",
                   r"\bsecure (?:storage|place to (?:put|store|keep|leave)|area to (?:put|store|keep|leave))\b", r"\bvaluables\b"),
        "exc": _rx(r"\b(?:job|financial|information|data|cyber|it|social) security\b", r"\bsafeguard",
                   r"\bsecurity[- ](?:items?|assessments?|requests?|related|clearance|questionnaires?|reviews?|audits?|work)\b",
                   r"\b(?:sensitive|client|clients'?|corporate) security\b", r"\bsecurity (?:violations?|breach\w*|screens?|filters?)\b",
                   r"\b(?:privacy|security) screens?\b", r"\block (?:my |the |our |a )?(?:pc|computer|laptop|screen|workstation|system)s?\b",
                   r"\bbadg\w* (?:tracking|data|swipes? (?:for|to)|compliance|counts?|reports?)\b",
                   r"\bbadg\w* (?:in |out )?(?:to|for) (?:show|prove|count|track|credit|attendance|compliance)\b",
                   r"\btrack(?:ed|ing|s)? (?:by|via|through|with|using) (?:our |the |my )?(?:badges?|badge swipes?|card swipes?)\b",
                   r"\b(?:get|getting|generate|generating|got) (?:a |the |their |my |our )?(?:badge|card) (?:swipes?|scans?|in)\b",
                   r"\b(?:just )?(?:to|for) (?:get|generate) (?:a |the |their |my )?badge\b",
                   r"\bbadg\w* (?:in )?(?:\d|one|two|three|four|five) (?:days?|times)\b",
                   r"\b(?:feel|felt|feeling|treated) (?:like )?(?:a |an )?(?:\w+ )?visitors?\b", r"\blike (?:a |an )?visitors?\b",
                   r"\bvisitors? (?:in|to) (?:my|our) own\b"),
    },
    BUILDING: {
        "inc": _rx(r"\bfire (?:alarms?|drills?|exits?|doors?|extinguishers?|safety|marshals?|evacuations?|codes?)\b", r"\bevacuat",
                   r"\bemergenc(?:y|ies)\b", r"\baeds?\b", r"\bdefibrillat", r"\bfirst[- ]aid\b", r"\bhazard", r"\btripp(?:ed|ing)\b",
                   r"\bslipp(?:ed|ery|ing)\b", r"\bslip and fall\b", r"\b(?:fell|falling|fall) (?:down|off|out of|over|on the|from)\b",
                   r"\binjur(?:y|ies|ed|e|ing)\b", r"\bwet floors?\b",
                   r"\btrapped in\b", r"\bstuck in (?:the |an? )?(?:elevators?|lifts?|stairwells?|garage)\b",
                   r"\bstuck in (?:a |the )?(?:telephone|phone) booth\b(?! with)",
                   r"\bbroken glass\b", r"\bexposed (?:wires|wiring|cords?|cables?)\b", r"\bsprinklers?\b", r"\bsmoke (?:alarms?|detectors?)\b",
                   r"\bcollaps(?:e|ed|ing)\b", r"\bceiling tiles? (?:fell|falling|fall|missing|loose)\b", r"\bstairwells?\b(?=.*\b(?:dark|lock|unsafe|blocked))"),
        "exc": _rx(r"\b(?:family|personal|childcare|child care|home|kid'?s?|child'?s?) emergenc",
                   r"\bemergency (?:work|childcare|child care|leave|days?|pto|backup|care|meetings?|charg\w*|requests?|calls? (?:with|from) (?:my )?(?:team|manager|client))\b",
                   r"\bslipped dis[ck]\b",
                   r"\b(?:acute|physical|leg|back|knee|foot|ankle|arm|shoulder|hand|wrist|neck|sports|personal|old) injur\w*",
                   r"\bfall (?:flat|short|behind|asleep|into|through)\b", r"\bfalling (?:behind|apart|asleep)\b",
                   r"\btrip(?:s|ping)? (?:to|into|in|from)\b", r"\btrip(?:s)? (?:in|on) (?:the )?(?:office|car)\b",
                   r"\bslip(?:s|ped)? (?:through|my mind|away)\b", r"\bslips? of paper\b",
                   r"\binjur\w* (?:to )?(?:my )?(?:productivity|morale)\b"),
    },
    HEALTH: {
        "inc": _rx(r"\bmice\b", r"\bmouse droppings\b", r"\brodents?\b", r"\brats?\b", r"\broach(?:es)?\b", r"\bcockroach", r"\bbed ?bugs?\b",
                   r"\bbugs\b", r"\binsects?\b", r"\bants\b", r"\bgnats\b", r"\bfruit flies\b", r"\bpests?\b", r"\bpest control\b",
                   r"\bmou?ld(?:y)?\b", r"\bmildew\b", r"\bmusty\b", r"\bsewage\b", r"\bair quality\b", r"\bventilat", r"\bstale air\b",
                   r"\bfumes\b", r"\bgerms?\b", r"\bgermy\b", r"\bsanitiz", r"\bsanitary\b", r"\bunsanitary\b", r"\bdisinfect",
                   r"\bwipes\b", r"\bget(?:ting)? sick\b", r"\bgot sick\b", r"\bgets sick\b", r"\bcome in sick\b", r"\billness(?:es)?\b",
                   r"\bcontagious\b", r"\bcough(?:ing|s)?\b", r"\bsneez", r"\bunhygienic\b", r"\bhygien", r"\bflu\b",
                   r"\b(?:dirty|filthy|grimy|sticky|gross)\b(?=[^.]{0,60}\b(?:keyboards?|mouse|mice|desks?|workstations?|equipment|headsets?|chairs?|surfaces?|stations?|phones?|monitors?|screens?)\b)",
                   r"\b(?:keyboards?|mouse|mice|desks?|workstations?|equipment|headsets?|chairs?|surfaces?|stations?|phones?|monitors?|screens?)\b[^.]{0,40}\b(?:dirty|filthy|grimy|sticky|gross)\b"),
        "exc": _rx(r"\b(?:keyboards?|kb|monitors?|headsets?|docks?|docking|cords?|cables?|wired|wireless|computer|screens?|equipment|peripherals?)\W+(?:\w+\W+){0,4}mice\b",
                   r"\bmice\W+(?:\w+\W+){0,3}(?:keyboards?|monitors?|headsets?|screens?|docks?|work|cords?|cables?|chargers?|equipment)\b",
                   r"\b(?:app|apps|application|software|system|systems|tool|tools|teams|website|site|program|reservation\w*)\b[^.]{0,40}\bbugs\b",
                   r"\bbugs (?:in|with|on) (?:the )?(?:app|apps|software|system|tool|teams|website|site)\b", r"\bsoftware bugs\b",
                   r"\bbugs (?:me|us|him|her|them|people)\b", r"\b(?:pre|post)[- ]?covid\b", r"\b(?:since|before|after|during) covid\b",
                   r"\bcovid (?:era|times|days|years)\b", r"\bsick (?:of|and tired)\b", r"\bsick (?:days?|leave|time)\b",
                   r"\b(?:baby|face|makeup) wipes\b"),
    },
}

# What each topic is most often about (for the card's "most often about" column). A mention
# can touch several; people are counted once per sub-topic.
SUBTOPICS = {
    PERSONAL: [("parking, garages and the walk in", _ROUTE_PLACE),
               ("crime, theft and break-ins", _rx(r"\bcrimes?\b", r"\bcriminal\b", r"\btheft\b", r"\bthie(?:f|ves)\b", r"\bstolen\b",
                                                  r"\brobb", r"\bbreak-ins?\b", r"\bbroken into\b", r"\bbroke into\b", r"\bvandal")),
               ("unhoused people and loitering", _rx(r"\bhomeless", r"\bunhoused\b", r"\bloiter", r"\bpanhandl", r"\btrespass", r"\bdrugs?\b")),
               ("violence and active-shooter worries", _rx(r"\bviolen", r"\bshoot", r"\bgun", r"\bweapons?\b", r"\bthreat", r"\bassault",
                                                           r"\bharass", r"\baccosted\b")),
               ("feeling safe in the building", _rx(r"\bfeel(?:s|ing)? (?:\w+ )?(?:safe|unsafe|secure)\b", r"\bsafe (?:and|&)\b",
                                                    r"\b(?:and|&) safe\b", r"\bsafe (?:environment|place|building|workplace|office)\b"))],
    SECURITY: [("security staff and the front desk", _rx(r"\bsecurity (?:staff|team|teams|guards?|officers?|desk|folks|personnel|people|members?)\b",
                                                         r"\bguards?\b", r"\b(?:the |our )security\b(?! (?:is|are) (?:a |an )?(?:concern|issue))")),
               ("badges, turnstiles and door access", _rx(r"\bbadg", r"\bturnstiles?\b", r"\bcard readers?\b", r"\bkey ?cards?\b", r"\bfobs?\b",
                                                          r"\bdoors?\b", r"\bscann(?:er|ers|ing)\b")),
               ("security presence and patrols", _rx(r"\bpresence\b", r"\bpatrol", r"\b(?:no|lack of|more|limited|additional|increased) security\b")),
               ("visitors", _rx(r"\bvisitors?\b")),
               ("locking up valuables", _rx(r"\block(?:able|ing|s)?\b", r"\bvaluables\b", r"\bsecure storage\b"))],
    BUILDING: [("emergencies and evacuation", _rx(r"\bemergenc", r"\bevacuat", r"\bfire\b", r"\baeds?\b", r"\bfirst[- ]aid\b")),
               ("hazards, slips and falls", _rx(r"\bhazard", r"\bslip", r"\btripp", r"\bfell\b", r"\bfall", r"\bcollaps", r"\binjur")),
               ("getting stuck", _rx(r"\bstuck\b", r"\btrapped\b"))],
    HEALTH: [("cleaning shared desks and wipes", _rx(r"\bwipes\b", r"\bsanitiz", r"\bdisinfect", r"\bdirty\b", r"\bfilthy\b", r"\bgross\b",
                                                     r"\bkeyboards?\b", r"\bdesks?\b", r"\bworkstations?\b", r"\bhygien", r"\bunsanitary\b")),
             ("illness and germs", _rx(r"\bsick\b", r"\billness", r"\bill\b", r"\bgerms?\b", r"\bcough", r"\bsneez", r"\bcontagious\b", r"\bflu\b")),
             ("pests", _rx(r"\bmice\b", r"\brodents?\b", r"\brats?\b", r"\broach", r"\bbugs\b", r"\binsects?\b", r"\bants\b", r"\bgnats\b",
                           r"\bpests?\b", r"\bflies\b")),
             ("mold, air and odours", _rx(r"\bmou?ld", r"\bmildew\b", r"\bmusty\b", r"\bair quality\b", r"\bventilat", r"\bstale air\b",
                                          r"\bfumes\b", r"\ballerg", r"\bsewage\b"))],
}


def subtopic_people(mentions, topic, tones=None):
    """[(label, people)] for a topic's mentions (optionally only these tones), most people
    first (ties keep list order)."""
    g = mentions[mentions["topic"] == topic]
    if tones is not None:
        g = g[g["tone"].isin(tones)]
    out = []
    for label, rx in SUBTOPICS.get(topic, []):
        hit = g[g["text"].str.contains(rx, na=False)]
        out.append((label, int(hit["respondent"].nunique())))
    order = {lab: i for i, (lab, _rx_) in enumerate(SUBTOPICS.get(topic, []))}
    return sorted(out, key=lambda kv: (-kv[1], order[kv[0]]))


SENT_SPLIT = re.compile(r"(?<=[.!?;])\s+|\n+|\s+-\s+|•|\s{3,}")


_ABBREV = re.compile(r"(?:\b(?:a\.m|p\.m|e\.g|i\.e|etc|st|dr|mr|mrs|ms|vs|approx|no|ft|ave|blvd|rd)\.)$", re.I)


def sentences(text):
    """Split a comment into sentences, keeping 'a.m.', 'e.g.', 'St.' and similar inside one."""
    out = []
    for piece in (x.strip() for x in SENT_SPLIT.split(str(text or ""))):
        if not piece:
            continue
        if out and _ABBREV.search(out[-1]):
            out[-1] = f"{out[-1]} {piece}"
        else:
            out.append(piece)
    return out


def _kept(rx, exc, s):
    """True if at least one match of rx in s lies outside every exclusion phrase."""
    spans = [m.span() for m in exc.finditer(s)] if exc is not None else []
    for m in rx.finditer(s):
        if not any(a <= m.start() < b for a, b in spans):
            return True
    return False


def topics_in(sentence):
    """The safety topics one sentence touches, in TOPIC_ORDER."""
    out = []
    for t in TOPIC_ORDER:
        spec = TOPICS[t]
        hit = _kept(spec["inc"], spec.get("exc"), sentence)
        if not hit:
            for place, risk in spec.get("pairs", []):
                if place.search(sentence) and _kept(risk, spec.get("exc"), sentence):
                    hit = True
                    break
        if hit:
            out.append(t)
    return out


# --- tone of a mention -------------------------------------------------------------
_CONCERN = _rx(
    r"\bun-?safe\b", r"\b(?:not|never|don'?t|do not|doesn'?t|does not|didn'?t|did not|isn'?t|is not|aren'?t|wasn'?t)\s+(?:\w+\s+){0,2}(?:safe|secure)\b",
    r"\bsafe(?:ty)? (?:concerns?|issues?|risks?|hazards?)\b", r"\bsecurity (?:concerns?|issues?|problems?|gaps?|risks?)\b",
    r"\bconcern(?:s|ed|ing)?\b", r"\bworr(?:y|ied|ies|isome)\b", r"\bafraid\b", r"\bscared\b", r"\bnervous\b", r"\buneasy\b",
    r"\banxi(?:ety|ous)\b", r"\bfear(?:ful)?\b", r"\bterrified\b", r"\bcrimes?\b", r"\bcriminal\b", r"\btheft\b", r"\bstolen\b",
    r"\brobb", r"\bbreak-ins?\b", r"\bbroken into\b", r"\bharass", r"\bassault", r"\baccosted\b", r"\bthreat", r"\bviolen",
    r"\bdangerous\b", r"\bsketchy\b", r"\bscary\b", r"\bhazard", r"\binjur", r"\btrapped\b", r"\bstuck in\b", r"\bpoorly lit\b",
    r"\b(?:lack|lacking|absence) of (?:\w+\s+){0,2}(?:security|safety|guards?|lighting)\b", r"\bno (?:\w+\s+)?(?:security|guards?)\b",
    r"\bnot enough (?:\w+\s+)?(?:security|safety|guards?|lighting|wipes|sanitizer)\b",
    r"\b(?:more|better|additional|increased|extra|improved) (?:\w+\s+){0,2}(?:security|lighting|guards?|safety|cleaning|sanitiz\w*|wipes|supplies|patrol\w*)\b",
    r"\bshould\b", r"\b(?:is|are) needed\b",
    r"\bnot (?:very |always |particularly |that |so )?(?:friendly|helpful|attentive|responsive|welcoming|kind|professional|present|visible)\b",
    r"\bneed(?:s|ed)? (?:\w+\s+){0,3}(?:security|guards?|safety|lighting|wipes|sanitiz\w*|pest control)\b",
    r"\bunsanitary\b", r"\bunhygienic\b", r"\bget(?:ting)? sick\b", r"\bgot sick\b", r"\bmou?ld(?:y)?\b", r"\bmildew\b",
    r"\brodents?\b", r"\brats?\b", r"\broach", r"\bpests?\b", r"\bmice and bugs\b", r"\bbugs and mice\b", r"\bgerms?\b",
    r"\bnot (?:\w+\s+){0,2}(?:sanitized|cleaned|disinfected|wiped)\b", r"\b(?:dirty|filthy|grimy|gross)\b",
    r"\b(?:no|limited|out of|ran out of|running out of|never any|rarely any) (?:\w+\s+){0,2}(?:wipes|sanitizer|cleaning supplies|disinfectant)\b",
    r"\bno longer (?:\w+\s+){0,2}(?:provided|available|stocked)\b", r"\bhomeless\b", r"\bdrugs?\b", r"\bbroken\b", r"\bfail(?:s|ed|ing)?\b",
    r"\bfrustrat", r"\boverkill\b", r"\bawful\b", r"\bterrible\b", r"\bhorrible\b", r"\bslipp\w*\b", r"\bfell\b", r"\bnearly\b",
    r"\bimprov\w* (?:\w+\s+){0,3}safety\b", r"\b(?:is|are|gets|get|very|too|really|so|quite) dark\b",
    r"\b(?:did not|didn'?t|do not have|don'?t have|does not have|doesn'?t have|there is no|there are no|there'?s no|cannot|can'?t)\b",
    r"\b(?:do not|don'?t|does not|doesn'?t) like\b", r"\b(?:brought this up|raised this|reported this|repeatedly asked|still waiting)\b",
    r"\b(?:don'?t|do not|doesn'?t|isn'?t|aren'?t|never|rarely|seldom)\b[^.]{0,30}\b(?:sanitized|cleaned|disinfected|wiped|clean)\b",
    r"\bwould (?:be )?(?:nice|great|good|helpful|better)\b", r"\bwish\b", r"\bmissing\b", r"\bopen building\b",
    r"\b(?:anyone|anybody|people|non-employees|strangers) (?:\w+\s+){0,3}(?:walk|come|get|wander)s? in\b", r"\bnot secure\b",
    r"\bunlocked\b", r"\bpropped\b", r"\brunny\b", r"\bheadaches?\b", r"\ballerg\w*", r"\bmice\b", r"\bbugs\b",
    r"\binsects?\b", r"\bants\b", r"\bgnats\b", r"\bflies\b", r"\bnot (?:\w+\s+){0,2}work(?:s|ing)?\b",
    r"\b(?:doesn'?t|don'?t|won'?t|didn'?t) (?:\w+\s+)?(?:work|open|read|scan)\b",
    r"\bnot (?:\w+\s+){0,2}(?:stocked|available|refilled|filled|replenished)\b")
_POSITIVE = _rx(
    r"(?<!not )(?<!n't )(?<!never )\bfeel(?:s)? (?:very |so |completely |totally |quite |always )?(?:safe|secure)\b",
    r"\bsafe (?:and|&) (?:clean|welcoming|secure|comfortable|well[- ]kept)\b", r"\b(?:clean|welcoming|comfortable|secure) (?:and|&) safe\b",
    r"\b(?:a |very )?safe (?:environment|place|building|workplace|office|space)\b",
    r"\b(?:great|friendly|helpful|awesome|amazing|wonderful|excellent|attentive|professional|kind|nice|courteous|pleasant|responsive|exceptional|fantastic|good|best|welcoming|diligent|wonderful)\s+(?:\w+\s+){0,2}security\b",
    r"\bsecurity\b(?:\s+\w+){0,4}\s+(?:is|are|was|were|has been|have been)\s+(?:(?!not\b|never\b|n't\b)\w+\s+){0,2}(?:great|friendly|helpful|awesome|amazing|wonderful|excellent|attentive|professional|kind|nice|courteous|pleasant|exceptional|fantastic|good|the best|always)\b",
    r"\bwell[- ]lit\b", r"(?<!not )(?<!n't )(?<!never )\b(?:appreciate|love|enjoy|thank)\w*\b[^.…]{0,60}\b(?:security|safety|safe|guards?|sanitiz\w*|wipes)\b",
    r"\b(?:wipes|sanitizer|sanitizing supplies)\b[^.]{0,40}\b(?:readily available|always available|well stocked|always stocked)\b")
_TOPIC_WORDS = _rx(r"\bsafe(?:ty|ly|r|st)?\b", r"\bsecur(?:e|ed|ely|ity)\b", r"\bprotect(?:ed|ion|s)?\b", r"\bfire\b", r"\balarms?\b",
                   r"\bemergenc(?:y|ies)\b", r"\bensure[sd]?\b", r"\bguards?\b")
CONCERN, POSITIVE, MIXED, NEUTRAL = "Concern", "Positive", "Mixed", "Neutral"


def mention_tone(text, question_label=None):
    """Concern / Positive / Mixed / Neutral for one mention (its matched sentences).
    Safety-specific cues decide first; with no cue, the card-wide sentiment model does."""
    t = str(text or "")
    c, p = bool(_CONCERN.search(t)), bool(_POSITIVE.search(t))
    if c and p:
        return MIXED
    if c:
        return CONCERN
    if p:
        return POSITIVE
    # the general model scores the topic words themselves ("safe", "security" positive; "fire",
    # "emergency" negative), so they are blanked before it reads the sentence
    _score, lab = score_sentiment(_TOPIC_WORDS.sub("x", t), question_label)
    return CONCERN if lab == "Negative" else POSITIVE if lab == "Positive" else NEUTRAL


def safety_mentions(comments):
    """One row per (comment, topic) with the matched sentences and a tone. `comments` are
    real (non-junk) comments; keeps comment_id, respondent, site and, when present,
    survey_round and source_question."""
    keep = [c for c in ("comment_id", "respondent", "site", "survey_round", "source_question") if c in comments.columns]
    rows = []
    for rec in comments[keep + ["comment"]].itertuples(index=False):
        r = rec._asdict()
        by_topic = {}
        for s in sentences(r["comment"]):
            for t in topics_in(s):
                by_topic.setdefault(t, []).append(s)
        for t, ss in by_topic.items():
            text = " … ".join(ss)
            rows.append({**{k: r[k] for k in keep}, "topic": t, "sentences": ss, "text": text,
                         "n_topics": len(by_topic), "tone": mention_tone(text, r.get("source_question"))})
    cols = keep + ["topic", "sentences", "text", "n_topics", "tone"]
    return pd.DataFrame(rows, columns=cols)


# --- quotes --------------------------------------------------------------------------
# Capitalised words that are not names (sites, places, products, days, roles in general).
_NOT_NAMES = {
    "i", "pulsepoint", "pulsepoints", "pulse", "point", "points", "elevance", "anthem", "carelon", "wellpoint", "teams", "microsoft",
    "outlook", "lysol", "clorox", "bevi", "starbucks", "covid", "aed", "hr", "it", "ada", "hipaa", "phi", "usb", "hdmi", "wifi", "ok",
    "monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday", "january", "february", "march", "april", "may",
    "june", "july", "august", "september", "october", "november", "december", "security", "safety", "cafe", "café", "tech", "bar",
    "the", "a", "an", "but", "and", "also", "our", "my", "we", "they", "there", "this", "it's", "its", "please", "however", "overall",
    "parking", "garage", "lobby", "building", "office", "downtown", "street", "north", "south", "east", "west", "floor", "suite",
    "community", "manager", "managers", "reception", "front", "desk", "facilities", "staff", "team", "workplace", "services",
    "penn", "willis", "tower", "woodland", "hills", "miami", "tampa", "atlanta", "chicago", "indianapolis", "indy", "new", "york",
    "nyc", "mason", "norfolk", "richmond", "virginia", "florida", "georgia", "ohio", "illinois", "indiana", "california", "costa",
    "mesa", "walnut", "creek", "rocky", "hill", "wallingford", "washington", "dc", "wilmington", "lake", "columbus",
    "urbandale", "bryn", "mawr", "overland", "park", "louisville", "woburn", "hanover", "mendota", "heights", "st",
    "durham", "salem", "manchester", "iselin", "las", "vegas", "maryland", "pkwy", "success",
    "latham", "seven", "fields", "nashville", "ashburn", "seattle", "waukesha", "wi", "ny", "nc", "va", "fl", "ga", "il", "in",
    "oh", "ca", "ct", "de", "ia", "ky", "la", "ma", "md", "mn", "mo", "nh", "nj", "nv", "pa", "tn", "wa", "ks", "us", "usa",
}
_NAME_HINT = re.compile(r"\b(?:Mr|Mrs|Ms|Dr|Miss)\.?\s|@\w|\b[Nn]amed\b|\b[Cc]alled [A-Z]")
# Place names that contain a word which is also a first name: removed before the name check.
_PLACES = re.compile(r"\bLake Mary\b|\bSt\.? Louis\b|\bWinston[- ]Salem\b|\bRussell (?:Rd|Road)\b|\bHarvey\b(?=,? (?:LA|Louisiana)\b)"
                     r"|\bLA[- ]Harvey\b")
_INCIDENT = _rx(
    r"\b(?:I|we|my|me|our|a (?:colleague|coworker|co-worker|woman|man|person|associate|lady|guy)|someone|somebody|he|she|they)\b[^.]{0,60}\b(?:was|were|got|have been|has been|had been|had)\b[^.]{0,40}\b(?:accosted|attacked|assaulted|harassed|followed|robbed|mugged|stolen|broken into|hit|hurt|injured|fell|stuck|trapped|threatened|bitten|stung|approached)\b",
    r"\b(?:yesterday|last (?:week|weekend|month|year|winter|summer|spring|fall|friday|monday|tuesday|wednesday|thursday)|this (?:morning|week|year)|recently|the other day|one day|once|on one occasion|a few days later|ago)\b",
    r"\bincidents?\b", r"\b(?:I|we) (?:saw|witnessed|noticed|reported|called|told|asked|found)\b", r"\b\d+[a-z]?-\d+\b",
    r"\b(?:fell out of|was stuck|got stuck|were stuck)\b")


# Words that are also common first names: never trusted as an ordinary sentence opener.
_NAME_LIKE = {"mark", "will", "bill", "rose", "grace", "hope", "joy", "dawn", "faith", "may", "june", "april", "august",
              "sue", "pat", "art", "chase", "drew", "jack", "frank", "rich", "rob", "ray", "gene", "dean", "don", "ken",
              "max", "ruby", "amber", "summer", "autumn", "sandy", "penny", "carol", "eve", "jay", "lynn", "kim", "terry"}


def common_words(texts, min_count=3):
    """Lower-case words written in lower case at least min_count times across the comments —
    ordinary words, as opposed to names (which are capitalised)."""
    counts = {}
    for t in texts:
        for w in re.findall(r"(?<![A-Za-z'’])[a-z][a-z'’\-]*", str(t)):
            counts[w] = counts.get(w, 0) + 1
    return {w for w, n in counts.items() if n >= min_count}


def looks_like_name(sentence, common=None):
    """True when the sentence seems to name a person (strict on purpose). A capitalised word
    after the first is a name unless it is on the place / product allow-list; the first word
    is a name when it is not an ordinary word in these comments (`common`) or is also a
    common first name."""
    if _NAME_HINT.search(sentence):
        return True
    words = re.findall(r"[A-Za-z][A-Za-z'’\-]*", _PLACES.sub(" ", sentence))
    for i, w in enumerate(words):
        if not w[0].isupper() or (w.isupper() and len(w) > 1):
            continue
        lw = w.lower().strip("'’").replace("’", "'")
        if i == 0:
            if lw in _NAME_LIKE or (common is not None and lw not in common and lw not in _NOT_NAMES):
                return True
            continue
        if lw not in _NOT_NAMES:
            return True
    return False


def quotable(sentence, common=None):
    s = sentence.strip()
    return 40 <= len(s) <= 170 and not looks_like_name(s, common) and not _INCIDENT.search(s)


# A quote should say plainly what the topic is about; these words make a sentence a clear example.
_STRONG = {
    PERSONAL: _rx(r"\bun-?safe\b", r"\bsafe(?:ty)?\b", r"\bcrime", r"\bdangerous\b", r"\bsketchy\b", r"\bhomeless", r"\btheft\b",
                  r"\bbreak-ins?\b", r"\bbroken into\b", r"\bviolen", r"\bshooter"),
    SECURITY: _rx(r"\bsecurity (?:presence|guards?|staff|team|desk|officers?|personnel)\b", r"\b(?:no|lack of|more|limited) security\b",
                  r"\bguards?\b", r"\bbadg", r"\bturnstiles?\b", r"\bdoors?\b", r"\bvisitors?\b", r"\bpatrol"),
    BUILDING: _rx(r"\bemergenc", r"\bevacuat", r"\bfire (?:drills?|alarms?|exits?)\b", r"\bhazard", r"\baeds?\b", r"\bfirst[- ]aid\b",
                  r"\bslipp", r"\bcollaps", r"\bsafety\b"),
    HEALTH: _rx(r"\bwipes\b", r"\bsanitiz", r"\bdisinfect", r"\bgerms?\b", r"\bsick\b", r"\billness", r"\bmou?ld", r"\bpests?\b",
                r"\bmice\b", r"\brodents?\b", r"\bair quality\b", r"\bunsanitary\b", r"\bhygien"),
}


# A security concern quote should show a gap (missing presence, access that fails), not just name the staff.
_STRONG_CONCERN = {
    SECURITY: _rx(r"\b(?:no|lack of|limited|not enough|more|additional|increased|better) (?:\w+ ){0,2}(?:security|guards?|patrol\w*|presence)\b",
                  r"\bsecurity (?:presence|issues?|concerns?|gaps?)\b", r"\bunsafe\b",
                  r"\b(?:badges?|turnstiles?|doors?|readers?|scanners?)\b"),
}


def _explicit_tone(sentence):
    """The tone a quote must show on its face: from the safety cues only (no model fallback)."""
    c, p = bool(_CONCERN.search(sentence)), bool(_POSITIVE.search(sentence))
    return MIXED if c and p else CONCERN if c else POSITIVE if p else None


def pick_quotes(mentions, topic, tones, site_n, n=2, min_site_n=QUOTE_MIN_SITE_N, common=None):
    """Up to n short example sentences for a topic and tone set: one per site, from sites
    with at least min_site_n respondents; the sentence's own wording must carry the tone and
    say plainly what the topic is about; focused mentions preferred; deterministic.
    Returns [{'text', 'site', 'survey_round', 'tone'}]."""
    pool = mentions[(mentions["topic"] == topic) & (mentions["tone"].isin(tones))].copy()
    if pool.empty:
        return []
    pool["site_n"] = pool["site"].map(site_n).fillna(0)
    pool = pool[pool["site_n"] >= min_site_n]
    cands = []
    for r in pool.itertuples(index=False):
        for s in r.sentences:
            tone = _explicit_tone(s)
            if tone in tones and quotable(s, common) and topic in topics_in(s):
                cands.append({"text": s, "site": r.site, "survey_round": getattr(r, "survey_round", ""),
                              "tone": tone, "pure": int(len(topics_in(s)) == 1),
                              "strong": int(bool((_STRONG_CONCERN.get(topic, _STRONG[topic]) if tone == CONCERN
                                                  else _STRONG[topic]).search(s))),
                              "focus": int(r.n_topics == 1), "len": len(s), "comment_id": r.comment_id})
    if not cands:
        return []
    df = pd.DataFrame(cands).drop_duplicates("text")
    # one topic only, plainly about it, from a focused comment; then mid-length (closest to 110
    # characters); then id for stability
    df["_d"] = (df["len"] - 110).abs()
    df = df.sort_values(["pure", "strong", "focus", "_d", "comment_id"],
                        ascending=[False, False, False, True, True])
    out, seen_sites = [], set()
    for r in df.itertuples(index=False):
        if r.site in seen_sites:
            continue
        seen_sites.add(r.site)
        out.append({"text": r.text, "site": r.site, "survey_round": r.survey_round, "tone": r.tone})
        if len(out) >= n:
            break
    return out
