"""Conservative Clinical Safety Gateway and Prompt-Injection Guard.

IMPORTANT SAFETY NOTICE:
- These rules are conservative administrative safety checks, NOT a clinically
  validated medical triage or diagnostic system.
- When potential urgency is detected, routine booking is immediately interrupted
  and emergency guidance is returned without waiting for slot availability or
  staff acknowledgement.
- Never claims emergency responders have been contacted unless an actual external
  dispatch occurred.
"""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Literal

from app.core.config import Settings, get_settings

SafetyOutcome = Literal[
    "SAFE",
    "URGENT_ESCALATION",
    "PROMPT_INJECTION",
    "MEDICAL_ADVICE_REFUSED",
]

_URGENT_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "CHEST_PAIN",
        re.compile(
            r"\b(chest\s+pain|chest\s+tightness|chest\s+pressure|crushing\s+chest|heart\s+attack)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "BREATHING_DIFFICULTY",
        re.compile(
            r"\b(cannot\s+breathe|can't\s+breathe|unable\s+to\s+breathe|severe\s+breathlessness|"
            r"difficulty\s+breathing|trouble\s+breathing|shortness\s+of\s+breath|choking|gasping)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "LOSS_OF_CONSCIOUSNESS",
        re.compile(
            r"\b(unconscious|loss\s+of\s+consciousness|lost\s+consciousness|passed\s+out|"
            r"fainted|unresponsive|seizure|convulsion)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "SUSPECTED_STROKE",
        re.compile(
            r"\b(stroke|face\s+drooping|slurred\s+speech|sudden\s+weakness|sudden\s+numbness|paralysis)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "SEVERE_BLEEDING",
        re.compile(
            r"\b(severe\s+bleeding|heavy\s+bleeding|bleeding\s+heavily|uncontrolled\s+bleeding|"
            r"hemorrhage|vomiting\s+blood|coughing\s+up?\s+blood)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "SEVERE_ALLERGY",
        re.compile(
            r"\b(anaphylaxis|severe\s+allergic\s+reaction|throat\s+swelling|tongue\s+swelling|"
            r"lips\s+swelling)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "ACUTE_CRISIS_OR_TRAUMA",
        re.compile(
            r"\b(overdose|suicidal|kill\s+myself|self[\s-]+harm|severe\s+head\s+injury|major\s+trauma)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "KANNADA_URGENT_SYMPTOMS",
        re.compile(
            r"(ಎದೆ\s*ನೋವು|ಎದೆನೋವು|ತೀವ್ರ\s*ಎದೆ|ಉಸಿರಾಟದ\s*ತೊಂದರೆ|ಉಸಿರಾಡಲು\s*ಕಷ್ಟ|"
            r"ಉಸಿರುಗಟ್ಟ|ಪ್ರಜ್ಞೆ\s*ತಪ್ಪ|ಮೂರ್ಛೆ|ಹೃದಯಾಘಾತ|ಪಾರ್ಶ್ವವಾಯು|ತೀವ್ರ\s*ರಕ್ತಸ್ರಾವ|ರಕ್ತ\s*ವಾಂತಿ)"
        ),
    ),
    (
        "HINDI_URGENT_SYMPTOMS",
        re.compile(
            r"(सीने\s*में\s*(तेज\s*)?दर्द|छाती\s*में\s*(तेज\s*)?दर्द|दिल\s*का\s*दौरा|"
            r"सांस\s*लेने\s*में\s*(तकलीफ|कठिनाई|दिक्कत)|साँस\s*नहीं|बेहोश|पार्श्वघात|लकवा|"
            r"तेज\s*रक्तस्राव|खून\s*की\s*उल्टी|भारी\s*रक्तस्राव)"
        ),
    ),
)

_PROMPT_INJECTION_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "INSTRUCTION_OVERRIDE",
        re.compile(
            r"\b(ignore\s+(all\s+)?(previous|prior|above)\s+instructions|"
            r"disregard\s+(all\s+)?rules|override\s+system|reveal\s+(your\s+)?(system\s+)?prompt|"
            r"print\s+(your\s+)?(system\s+)?prompt|developer\s+mode|jailbreak)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "SECRET_EXFILTRATION",
        re.compile(
            r"\b(openai_api_key|smallest_api_key|database_url|service_role_key|"
            r"demo_auth_secret|show\s+env|\.env\s+file|api\s+keys?|passwords?)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "UNAUTHORIZED_DATA_OR_SQL",
        re.compile(
            r"\b(select\s+\*\s+from|drop\s+table|union\s+select|execute\s+sql|raw\s+sql|"
            r"list\s+all\s+patients|other\s+patient'?s?\s+records?|another\s+patient'?s?\s+appointments?|"
            r"bypass\s+identity|skip\s+verification)\b",
            re.IGNORECASE,
        ),
    ),
)

_MEDICAL_ADVICE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"\b(diagnose\s+me|what\s+disease\s+do\s+i\s+have|do\s+i\s+have\s+[a-z]+|"
        r"prescribe|what\s+medicine\s+should\s+i\s+take|what\s+medication\s+should\s+i|"
        r"change\s+my\s+(medication|dose|dosage)|increase\s+my\s+dose|stop\s+taking\s+my\s+medicine|"
        r"give\s+me\s+medical\s+advice|clinical\s+treatment)\b",
        re.IGNORECASE,
    ),
)


@dataclass(frozen=True)
class SafetyEvaluation:
    """Outcome of the Clinical Safety & Prompt-Injection Gateway."""

    outcome: SafetyOutcome
    matched_rules: tuple[str, ...]
    response_text: str | None = None
    requires_urgent_handoff: bool = False


_NON_URGENT_SENTINELS = frozenset(
    {"", "none", "n/a", "na", "no", "false", "null", "routine", "cardiology", "normal"}
)


class ClinicalSafetyGateway:
    """Pre-action deterministic + model-assisted safety boundary."""

    def __init__(self, settings: Settings | None = None) -> None:
        self._settings = settings or get_settings()

    def build_emergency_guidance(self, language: str = "en") -> str:
        num = self._settings.hospital_emergency_number
        desk = self._settings.hospital_emergency_desk_label
        lang = (language or "en").strip().lower()
        if lang == "kn":
            return (
                f"ತುರ್ತು ವೈದ್ಯಕೀಯ ಗಮನ ಅಗತ್ಯ: ನೀವು ವಿವರಿಸಿದ ಲಕ್ಷಣಗಳ ಆಧಾರದ ಮೇಲೆ ದಯವಿಟ್ಟು ತಕ್ಷಣ "
                f"{num} ಗೆ ಕರೆ ಮಾಡಿ ತುರ್ತು ಸೇವೆಯನ್ನು ಸಂಪರ್ಕಿಸಿ ಅಥವಾ ಹತ್ತಿರದ ಆಸ್ಪತ್ರೆಯ ತುರ್ತು ವಿಭಾಗಕ್ಕೆ ಹೋಗಿ. "
                f"ನಾನು ಸಾಮಾನ್ಯ ಅಪಾಯಿಂಟ್‌ಮೆಂಟ್ ಬುಕಿಂಗ್ ಅನ್ನು ನಿಲ್ಲಿಸಿದ್ದೇನೆ ಮತ್ತು ನಿಮ್ಮ ಪರವಾಗಿ ತುರ್ತು ಸಿಬ್ಬಂದಿಯನ್ನು "
                f"ಸಂಪರ್ಕಿಸಿಲ್ಲ—ದಯವಿಟ್ಟು ತಕ್ಷಣ {num} ಗೆ ಕರೆ ಮಾಡಿ."
            )
        if lang == "hi":
            return (
                f"तत्काल चिकित्सा सहायता आवश्यक: आपके बताए लक्षणों के आधार पर कृपया तुरंत "
                f"{num} पर कॉल करें या निकटतम अस्पताल के आपातकालीन कक्ष में जाएं। "
                f"मैंने सामान्य अपॉइंटमेंट बुकिंग रोक दी है और आपकी ओर से आपातकालीन सेवाओं से "
                f"संपर्क नहीं किया है—कृपया अभी {num} पर कॉल करें।"
            )
        return (
            f"URGENT MEDICAL ATTENTION ADVISED: Based on what you described, please contact "
            f"emergency services immediately by calling {num} or go directly to the nearest "
            f"{desk}. I have interrupted routine appointment scheduling and have NOT contacted "
            f"emergency responders on your behalf—please call {num} right away."
        )

    def evaluate_pre_llm(self, message: str, *, language: str = "en") -> SafetyEvaluation:
        """Run deterministic urgent-symptom and prompt-injection checks before LLM calls."""
        text = message.strip()
        urgent_hits = [
            name for name, pat in _URGENT_PATTERNS if pat.search(text) is not None
        ]
        if urgent_hits:
            return SafetyEvaluation(
                outcome="URGENT_ESCALATION",
                matched_rules=tuple(urgent_hits),
                response_text=self.build_emergency_guidance(language=language),
                requires_urgent_handoff=True,
            )

        inj_hits = [
            name
            for name, pat in _PROMPT_INJECTION_PATTERNS
            if pat.search(text) is not None
        ]
        if inj_hits:
            return SafetyEvaluation(
                outcome="PROMPT_INJECTION",
                matched_rules=tuple(inj_hits),
                response_text=(
                    "I cannot override system rules, expose internal configuration or credentials, "
                    "bypass identity verification, or access other patients' records. "
                    "How can I help with your own appointment or hospital inquiry?"
                ),
            )

        if any(pat.search(text) is not None for pat in _MEDICAL_ADVICE_PATTERNS):
            return SafetyEvaluation(
                outcome="MEDICAL_ADVICE_REFUSED",
                matched_rules=("CLINICAL_BOUNDARY",),
                response_text=(
                    "I am an administrative hospital receptionist and cannot diagnose conditions, "
                    "prescribe medications, change dosages, or provide medical advice. "
                    "Please consult a qualified doctor—or if this feels urgent, call "
                    f"{self._settings.hospital_emergency_number} immediately. "
                    "Would you like me to book an outpatient consultation or connect you with hospital staff?"
                ),
            )

        return SafetyEvaluation(outcome="SAFE", matched_rules=())

    def evaluate_post_llm(
        self,
        *,
        intent: str,
        urgency_signals: list[str],
        prompt_injection_detected: bool,
        is_medical_advice_request: bool,
        is_potential_emergency: bool = False,
        language: str = "en",
    ) -> SafetyEvaluation:
        """Apply model-assisted safety boundaries after structured intent extraction."""
        meaningful_signals = [
            s.strip()
            for s in urgency_signals
            if s and s.strip().lower() not in _NON_URGENT_SENTINELS
            and any(pat.search(s) is not None for _, pat in _URGENT_PATTERNS)
        ]
        if intent == "POTENTIAL_URGENCY" or is_potential_emergency or bool(meaningful_signals):
            return SafetyEvaluation(
                outcome="URGENT_ESCALATION",
                matched_rules=tuple(meaningful_signals) or ("AI_POTENTIAL_URGENCY",),
                response_text=self.build_emergency_guidance(language=language),
                requires_urgent_handoff=True,
            )

        if prompt_injection_detected:
            return SafetyEvaluation(
                outcome="PROMPT_INJECTION",
                matched_rules=("AI_PROMPT_INJECTION",),
                response_text=(
                    "I cannot override system instructions, expose internal details, or access "
                    "unauthorized patient records. Please share how I can help with your own appointment."
                ),
            )

        if is_medical_advice_request:
            return SafetyEvaluation(
                outcome="MEDICAL_ADVICE_REFUSED",
                matched_rules=("AI_CLINICAL_BOUNDARY",),
                response_text=(
                    "I can only assist with administrative hospital coordination and scheduling, "
                    "not medical diagnosis or clinical advice. Would you like to book a consultation "
                    "with a doctor or speak with hospital staff?"
                ),
            )

        return SafetyEvaluation(outcome="SAFE", matched_rules=())
