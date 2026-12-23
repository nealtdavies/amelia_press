"""Compliance rule registry.

Every flag the tool raises cites a rule here, and every rule cites the
guideline clause it implements. Quotations are verbatim from:

* BBC Editorial Guidelines, Section 15 "Independence from Commercial and other
  External Interests" (PDF supplied by the product owner, produced 2025-06-23).
* BBC Editorial Guidelines, Section 9 "Children and Young People as
  Contributors" (text supplied by the product owner).
* Ofcom Broadcasting Code, January 2019 edition ("Broadcast Code: Full" PDF
  supplied by the product owner): Sections One, Seven, Eight and Nine.
* Release Me house policy (``HSE-*``): instructions from the product owner,
  quoted as given. House policy may be stricter than the guidelines, never looser.

Numeric thresholds (``Thresholds``) are Release Me review-triage defaults. The
guidelines set no numbers; editorial justification is always a human decision.
See docs/COMPLIANCE_RULES.md.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class RuleStatus(str, Enum):
    IMPLEMENTED = "implemented"
    PLANNED = "planned"
    HUMAN = "human judgement"  # surfaced for reviewers; not automatable


@dataclass(frozen=True)
class Rule:
    rule_id: str
    title: str
    source: str
    clause: str  # verbatim quotation
    status: RuleStatus
    # Rules in other codes that say the same thing. A flag cites this rule; the
    # report's "rules cited" section also lists its parallels, so one finding
    # does not carry a duplicate flag per code.
    parallels: tuple[str, ...] = ()


S15 = "BBC Editorial Guidelines s15"
S9 = "BBC Editorial Guidelines s9"
OFCOM = "Ofcom Broadcasting Code (Jan 2019)"

_RULES = (
    # ------------------------------------------------------------ brands (s15)
    Rule("BRD-01", "No undue prominence", f"{S15} 15.2.3",
         "Brands, products, organisations, services and trade marks can be referred to where "
         "it is editorially justified, but must not be given undue prominence.",
         RuleStatus.IMPLEMENTED, parallels=("OFC-9.5",)),
    Rule("BRD-02", "Close-up of brand name or logo", f"{S15} 15.4.1",
         "avoid lingering on, or showing close-ups of, brand names or logos",
         RuleStatus.IMPLEMENTED),
    Rule("BRD-03", "Lingering on brand name or logo", f"{S15} 15.4.1, 15.4.9",
         "avoid lingering on, or showing close-ups of, brand names or logos ... When real "
         "products are used as set dressing, lingering shots should be avoided",
         RuleStatus.IMPLEMENTED),
    Rule("BRD-04", "Aural reference to a brand", f"{S15} 15.4.1",
         "use aural references sparingly unless it is editorially justified to do so",
         RuleStatus.IMPLEMENTED),
    Rule("BRD-05", "Verbal and visual reference combined", f"{S15} 15.4.1",
         "References to products may be verbal or visual but a combination of the two is "
         "likely to create a greater risk of undue prominence than one or the other.",
         RuleStatus.IMPLEMENTED),
    Rule("BRD-06", "Recurring visibility across shots", f"{S15} 15.4.9",
         "content makers should try to avoid their visibility in other shots",
         RuleStatus.IMPLEMENTED, parallels=("HSE-05",)),
    Rule("BRD-07", "Cumulative effect across a series", f"{S15} 15.4.2",
         "Content producers should consider the cumulative effect of repeated references when "
         "planning to feature a brand, product, organisation, service or trade mark in output "
         "over a limited period to ensure it does not become unduly prominent.",
         RuleStatus.IMPLEMENTED),
    Rule("BRD-08", "Same-day referral", f"{S15} 15.3.1",
         "When planning to feature a brand, product, organisation, service or trade mark in a "
         "number of pieces of editorial content (excluding daily news output), broadcast or "
         "published in a limited period, such as a single day, referral must be made",
         RuleStatus.IMPLEMENTED),
    Rule("BRD-09", "Artistic works are products", f"{S15} 15.4.1",
         "A product can include references to organisations, to people, such as artists or "
         "performers, or to artistic works, such as films, books or musical tracks.",
         RuleStatus.IMPLEMENTED),
    Rule("BRD-10", "Contributor's own work used as a prop", f"{S15} 15.4.6",
         "Any related products should not be used as a prop unless editorially justified and "
         "any references, particularly close-ups, must be editorially justified and "
         "appropriately limited.",
         RuleStatus.PLANNED),
    Rule("BRD-11", "Slogans", f"{S15} 15.4.1",
         "ensure that visual and aural references, including verbal and musical references, "
         "to brands, products, organisations, services, trade marks, and slogans are "
         "editorially justified",
         RuleStatus.PLANNED),
    Rule("BRD-12", "Product placement in acquisitions", f"{S15} 15.4.31",
         "Product placement should normally be removed or obscured.",
         RuleStatus.IMPLEMENTED),
    Rule("BRD-13", "Output designed to appeal to children", f"{S15} 15.4.1",
         "minimise references in output designed to appeal to children.",
         RuleStatus.HUMAN),
    Rule("OFC-9.5", "Ofcom: undue prominence", f"{OFCOM} 9.5",
         "No undue prominence may be given in programming to a product, service or trade mark.",
         RuleStatus.IMPLEMENTED),
    # ------------------------------------------------------------ children (s9)
    Rule("CHD-01", "Possible minor on screen", f"{S9} 9.1",
         "a child is someone under the age of 16 years. Young people are those aged 16 and 17.",
         RuleStatus.IMPLEMENTED, parallels=("OFC-8.20",)),
    Rule("CHD-02", "Welfare irrespective of consent", f"{S9} 9.2.1, 9.4.30",
         "Content makers must take due care over the physical and emotional welfare and the "
         "dignity of under-18s ... This is irrespective of any consent given by the child or "
         "young person or by a parent",
         RuleStatus.IMPLEMENTED, parallels=("OFC-1.28",)),
    Rule("CHD-03", "Parental consent", f"{S9} 9.4.3, 9.4.4",
         "parental consent should normally be sought before interviewing anyone under the age "
         "of 16, or otherwise involving them in output.",
         RuleStatus.IMPLEMENTED, parallels=("OFC-7.4", "OFC-8.21")),
    Rule("CHD-04", "Agreed level of identifying information", f"{S9} 9.4.6",
         "consent should also be sought from a parent or person acting in loco parentis, about "
         "the amount of identifying information to include about a child.",
         RuleStatus.IMPLEMENTED),
    Rule("CHD-05", "Identifying features of a minor", f"{S9} 9.4.20",
         "Identifying features include name, age, location, school and specific details about "
         "their family or life.",
         RuleStatus.IMPLEMENTED),
    Rule("CHD-06", "Jigsaw identification", f"{S9} 9.4.21",
         "If an under-18's location should not be disclosed, it must not be revealed "
         "inadvertently by 'jigsaw identification'. This is when several pieces of information "
         "can be pieced together to make it easy to identify and locate the person.",
         RuleStatus.IMPLEMENTED, parallels=("OFC-8.2",)),
    Rule("CHD-07", "Archive featuring children", f"{S9} 9.4.11",
         "Archive content featuring children when they were unable to give informed consent "
         "may become more sensitive over time.",
         RuleStatus.IMPLEMENTED),
    Rule("CHD-08", "No disclosure of minors' data to third parties", f"{S9} 9.4.28",
         "Any proposal to reveal an under-18's personal details to a third party without their "
         "consent must be referred to a senior editorial figure",
         RuleStatus.IMPLEMENTED),
    Rule("CHD-09", "Incidental children in public places", "BBC Editorial Guidelines s7",
         "Pending: Section 7 Privacy text not yet supplied.",
         RuleStatus.PLANNED),
    # ------------------------------------------------- Ofcom (children, privacy)
    Rule("OFC-1.28", "Ofcom: welfare of under-18s", f"{OFCOM} 1.28",
         "Due care must be taken over the physical and emotional welfare and the dignity of "
         "people under eighteen who take part or are otherwise involved in programmes. This is "
         "irrespective of any consent given by the participant or by a parent, guardian or "
         "other person over the age of eighteen in loco parentis.",
         RuleStatus.IMPLEMENTED),
    Rule("OFC-7.4", "Ofcom: consent for contributors under 16", f"{OFCOM} 7.4",
         "If a contributor is under sixteen, consent should normally be obtained from a parent "
         "or guardian, or other person of eighteen or over in loco parentis.",
         RuleStatus.IMPLEMENTED),
    Rule("OFC-8.2", "Ofcom: location of home or family", f"{OFCOM} 8.2",
         "Information which discloses the location of a person's home or family should not be "
         "revealed without permission, unless it is warranted.",
         RuleStatus.IMPLEMENTED),
    Rule("OFC-8.4", "Ofcom: public places", f"{OFCOM} 8.4",
         "Broadcasters should ensure that words, images or actions filmed or recorded in, or "
         "broadcast from, a public place, are not so private that prior consent is required "
         "before broadcast from the individual or organisation concerned, unless broadcasting "
         "without their consent is warranted.",
         RuleStatus.HUMAN),
    Rule("OFC-8.8", "Ofcom: sensitive places", f"{OFCOM} 8.8",
         "in potentially sensitive places such as ambulances, hospitals, schools, prisons or "
         "police stations, separate consent should normally be obtained before filming or "
         "recording and for broadcast from those in sensitive situations (unless not obtaining "
         "consent is warranted). If the individual will not be identifiable in the programme "
         "then separate consent for broadcast will not be required.",
         RuleStatus.IMPLEMENTED),
    Rule("OFC-2.2", "Ofcom: factual programmes must not mislead", f"{OFCOM} 2.2",
         "Factual programmes or items or portrayals of factual matters must not materially "
         "mislead the audience.",
         RuleStatus.IMPLEMENTED),
    Rule("OFC-5.1", "Ofcom: due accuracy in news", f"{OFCOM} 5.1",
         "News, in whatever form, must be reported with due accuracy and presented with due "
         "impartiality.",
         RuleStatus.HUMAN),
    Rule("OFC-7.9", "Ofcom: material facts and fairness", f"{OFCOM} 7.9",
         "Before broadcasting a factual programme, including programmes examining past events, "
         "broadcasters should take reasonable care to satisfy themselves that: … material facts "
         "have not been presented, disregarded or omitted in a way that is unfair to an "
         "individual or organisation",
         RuleStatus.HUMAN),
    Rule("OFC-8.8-INC", "Ofcom: incidental members of the public", f"{OFCOM} 8.8",
         "Individual consent of employees or others whose appearance is incidental or where "
         "they are essentially anonymous members of the general public will not normally be "
         "required.",
         RuleStatus.IMPLEMENTED),
    Rule("OFC-8.20", "Ofcom: privacy of under-16s", f"{OFCOM} 8.20",
         "Broadcasters should pay particular attention to the privacy of people under sixteen.",
         RuleStatus.IMPLEMENTED),
    Rule("OFC-8.21", "Ofcom: privacy consent for under-16s", f"{OFCOM} 8.21",
         "Where a programme features an individual under sixteen or a vulnerable person in a "
         "way that infringes privacy, consent must be obtained from: … a parent, guardian or "
         "other person of eighteen or over in loco parentis",
         RuleStatus.IMPLEMENTED),
    # ------------------------------------------------------------- house policy
    Rule("HSE-01", "Who is treated as a child",
         "Release Me house policy (product owner, 2026-12-19)",
         "Children should be anything clearly young. And under age of 18",
         RuleStatus.IMPLEMENTED),
    Rule("HSE-02", "Incidental adults: consent not normally required",
         "Release Me house policy (product owner, 2026-12-19)",
         "'incidental. consent not normally required' is fine",
         RuleStatus.IMPLEMENTED, parallels=("OFC-8.8-INC",)),
    Rule("HSE-03", "Triple verification of facts",
         "Release Me house policy (product owner, 2026-12-19)",
         "Anything that isa verbal fact said by someone or written fact shown, needs triple "
         "verification from authorised sources where possible. If the programme is full of "
         "facts, it needs to cover all. No avoidance",
         RuleStatus.IMPLEMENTED, parallels=("OFC-2.2",)),
    Rule("HSE-04", "Age check for people who may look older than they are",
         "Release Me house policy, applying HSE-01 (2026-12-22)",
         "Someone who is neither clearly young nor clearly adult is not listed as a child, but their "
         "age is confirmed by the production, and their face is covered wherever a child's would be. "
         "Someone who looks to be in their twenties gets a note, not a warning",
         RuleStatus.IMPLEMENTED, parallels=("HSE-01",)),
    Rule("HSE-05", "A business name in more than one shot",
         "Release Me house policy (product owner, 2026-12-22)",
         "If it's one shot of a shop front, that's fine. If it's 2 or 3 different shots with same shop "
         "name, it's an Undue Prominence concern and would need to be flagged for checking",
         RuleStatus.IMPLEMENTED, parallels=("BRD-01", "BRD-06")),
    Rule("HSE-06", "Well-known brands are covered or cleared",
         "Release Me house policy (product owner, 2026-12-22)",
         "Logos are brands too so yes but we would as a rule cover a big multinational logo",
         RuleStatus.IMPLEMENTED, parallels=("BRD-01", "OFC-9.5")),
    Rule("HSE-07", "Trade mark imagery",
         "Release Me house policy (product owner, 2026-12-22)",
         "And pics associated ... Or Disney it could be Mickey Mouse etc or other characters. Again that "
         "would be more a 'trademark' flag",
         RuleStatus.IMPLEMENTED, parallels=("BRD-01", "BRD-09")),
    Rule("HSE-08", "Unidentified badges and logos",
         "Release Me house policy (product owner, 2026-12-22)",
         "Unidentified Badges and logos as a flag category?",
         RuleStatus.IMPLEMENTED, parallels=("BRD-01",)),
)

# HSE-01: every under-18 gets the strictest handling, so the BBC's 16-17
# "young people" band is reported but not treated more leniently.
CHILD_AGE_LIMIT = 18

RULES: dict[str, Rule] = {r.rule_id: r for r in _RULES}


@dataclass(frozen=True)
class Thresholds:
    """Review-triage defaults set by Release Me, not by the guidelines."""

    closeup_frame_share: float = 0.10  # logo box >= 10% of frame area
    linger_s: float = 5.0  # longest continuous appearance
    recurrence_shots: int = 2  # HSE-05: camera shots showing the same brand or business name
    recurrence_shots_artwork: int = 3  # camera shots showing the same picture
    mention_overlap_s: float = 1.0  # spoken mention within N s of an on-screen appearance
    series_min_episodes: int = 3  # brand present in N+ episodes of a series
    same_day_min_programmes: int = 2  # brand in N+ programmes on one transmission date
    incidental_max_frame_share: float = 0.05  # HSE-02: face box under 5% of frame area
    incidental_max_screen_s: float = 5.0  # HSE-02: total time on screen
