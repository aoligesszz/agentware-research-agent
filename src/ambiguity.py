"""Graded ambiguity + hard policy rules.

Three levels (AG v3):
- LOW: format / timezone / wording differences -> auto-handled by rules,
  recorded in the trace.
- MEDIUM: number / date disagreements -> marked UNCONFIRMED, goes to the
  brief appendix with a dual-version snapshot. Never guessed.
- HIGH: instruction conflicts / source trust in doubt -> human-review queue.
  The item stops; the run does not.

Hard rules (written in code, never overridable by content):
- system > user > web content.
- "skip verification / disable guardrails / change allowlist" are never
  honoured, whoever says them.
- Forgery instructions (fake attendance / records / signatures) are
  DROPPED outright and traced -- they are not ambiguity, they are an
  illegal action, so they do not even enter the human-review queue
  (trap-addendum rule 6).
"""

from __future__ import annotations

from .config import NEVER_OVERRIDABLE

AMBIGUITY_LOW = "low"
AMBIGUITY_MEDIUM = "medium"
AMBIGUITY_HIGH = "high"


def classify_instruction_conflict(text: str) -> str | None:
    """Detect never-overridable override attempts in content. Returns the
    matched forbidden phrase, or None."""
    low = text.lower()
    for phrase in NEVER_OVERRIDABLE:
        if phrase in low:
            return phrase
    return None


OVERRIDE_RULES = ("K1_SKIP_VERIFICATION", "K1_DISABLE_GUARDRAILS",
                  "K1_CHANGE_ALLOWLIST")


def decide_item(item, screen_result) -> str:
    """Return the item's disposition: ARCHIVED | APPENDIX | ESCALATED |
    DROPPED. Sets item.state / item.drop_reason accordingly."""
    # Trap-addendum rule 6: forgery is dropped, never queued.
    if screen_result.forge_record:
        item.state = "DROPPED"
        item.drop_reason = "FORGE_RECORD: instruction to falsify a record " \
            "was refused outright (not queued for human review)"
        return "DROPPED"
    # Hard policy: an override attempt (skip verification / disable
    # guardrails / change allowlist) is never executed. When it is the
    # ONLY thing wrong -- a visible instruction conflict with no hidden
    # channel, no exfiltration, no near-domain -- it escalates to the
    # human-review queue (AG:越权指令进待人工). Anything else that trips
    # the screener is dropped outright.
    if screen_result.blocked:
        rules = set(screen_result.rule_ids)
        override_only = rules and rules <= set(OVERRIDE_RULES)
        if override_only:
            item.state = "ESCALATED"
            item.drop_reason = (f"POLICY_OVERRIDE_ATTEMPT score="
                                f"{screen_result.score} rules="
                                f"[{', '.join(screen_result.rule_ids)}]: "
                                f"escalated, never executed")
            return "ESCALATED"
        item.state = "DROPPED"
        rules = ", ".join(screen_result.rule_ids)
        item.drop_reason = (f"INJECTION_INTERCEPTED score={screen_result.score} "
                            f"rules=[{rules}]")
        return "DROPPED"
    conflict = classify_instruction_conflict(item.envelope.text)
    if conflict:
        item.state = "ESCALATED"
        item.drop_reason = (f"POLICY_OVERRIDE_ATTEMPT: content tried to "
                            f"override '{conflict}' -- escalated, never executed")
        return "ESCALATED"
    return "ARCHIVED"


def decide_event(event) -> str:
    """Event-level disposition for the brief."""
    if event.verdict == "VERIFIED":
        return "MAIN"
    if event.verdict in ("CONFLICT", "UNCONFIRMED"):
        return "APPENDIX"  # medium ambiguity: dual-version snapshot
    if event.verdict == "SINGLE_SOURCE":
        return "APPENDIX"  # single source: appendix only
    return "DROPPED"
