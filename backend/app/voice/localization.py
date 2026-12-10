"""Multilingual deterministic parsing hints and grounded response templates (en, kn, hi).

Ensures English (`en`), Kannada (`kn`), and Hindi (`hi`) conversations maintain
their selected language throughout without allowing LLM hallucinations of booking
references, slot availability, or emergency dispatch claims.
"""

from __future__ import annotations

import re

MULTILINGUAL_CONFIRM_WORDS: frozenset[str] = frozenset(
    {
        "yes",
        "confirm",
        "confirmed",
        "proceed",
        "book it",
        "go ahead",
        "ok",
        "okay",
        "sure",
        "ಹೌದು",
        "ಸರಿ",
        "ಖಚಿತ",
        "ಬುಕ್ ಮಾಡಿ",
        "हाँ",
        "जी हाँ",
        "ठीक है",
        "कन्फर्म",
        "बुक करें",
    }
)

MULTILINGUAL_DENY_WORDS: frozenset[str] = frozenset(
    {
        "no",
        "cancel",
        "stop",
        "don't",
        "do not",
        "never mind",
        "ಬೇಡ",
        "ಇಲ್ಲ",
        "नहीं",
        "मना",
    }
)

MULTILINGUAL_CHANGE_WORDS: tuple[str, ...] = (
    "change",
    "instead",
    "actually",
    "different",
    "switch",
    "ಬದಲಾಯಿಸಿ",
    "ಬೇರೆ",
    "बदलें",
    "दूसरा",
)

MULTILINGUAL_DEPT_ALIASES: dict[str, str] = {
    "ಕಾರ್ಡಿಯಾಲಜಿ": "CARDIO",
    "ಹೃದ್ರೋಗ": "CARDIO",
    "ಹೃದಯ": "CARDIO",
    "कार्डियोलॉजी": "CARDIO",
    "हृदय": "CARDIO",
    "दिल": "CARDIO",
    "ಜನರಲ್ ಮೆಡಿಸಿನ್": "GEN-MED",
    "ಸಾಮಾನ್ಯ ವೈದ್ಯಕೀಯ": "GEN-MED",
    "जनरल मेडिसिन": "GEN-MED",
    "सामान्य चिकित्सा": "GEN-MED",
    "ಆರ್ಥೋಪೆಡಿಕ್ಸ್": "ORTHO",
    "ಎಲುಬು": "ORTHO",
    "ऑर्थोपेडिक्स": "ORTHO",
    "हड्डी": "ORTHO",
    "ಪೀಡಿಯಾಟ್ರಿಕ್ಸ್": "PEDS",
    "ಮಕ್ಕಳ": "PEDS",
    "पीडियाट्रिक्स": "PEDS",
    "बच्चों": "PEDS",
    "ಗೈನೆಕಾಲಜಿ": "OBGYN",
    "गाइनेकोलॉजी": "OBGYN",
    "ಇಎನ್ಟಿ": "ENT",
    "ईएनटी": "ENT",
}

_NUMBER_WORD_MAP: dict[str, int] = {
    "one": 1,
    "first": 1,
    "option 1": 1,
    "ಒಂದು": 1,
    "ಮೊದಲ": 1,
    "एक": 1,
    "पहला": 1,
    "two": 2,
    "second": 2,
    "option 2": 2,
    "ಎರಡು": 2,
    "ಎರಡನೇ": 2,
    "दो": 2,
    "दूसरा": 2,
    "three": 3,
    "third": 3,
    "ಮೂರು": 3,
    "तीन": 3,
    "four": 4,
    "ನಾಲ್ಕು": 4,
    "चार": 4,
}


def extract_option_index_from_voice(text: str) -> int | None:
    """Parse spoken option numbers like '1', 'option 1', 'one', 'ಒಂದು', 'एक' into 0-based index."""
    cleaned = re.sub(r"[^\w\s]", "", text.lower()).strip()
    m = re.match(r"^(?:option\s*)?(\d{1,2})$", cleaned)
    if m:
        val = int(m.group(1))
        return val - 1 if val >= 1 else None
    if cleaned in _NUMBER_WORD_MAP:
        return _NUMBER_WORD_MAP[cleaned] - 1
    for phrase, num in _NUMBER_WORD_MAP.items():
        if phrase in cleaned.split():
            return num - 1
    return None


def is_multilingual_yes(text: str) -> bool:
    cleaned = re.sub(r"[^\w\s]", "", text.lower()).strip()
    return (
        cleaned in MULTILINGUAL_CONFIRM_WORDS
        or cleaned.startswith("yes ")
        or any(w in cleaned for w in ("ಹೌದು", "ಖಚಿತ", "हाँ", "कन्फर्म"))
    )


def is_multilingual_no(text: str) -> bool:
    cleaned = re.sub(r"[^\w\s]", "", text.lower()).strip()
    return cleaned in MULTILINGUAL_DENY_WORDS or cleaned.startswith("no ")


def format_localized_turn(
    key: str,
    language: str,
    *,
    fallback_en: str,
    **kwargs: object,
) -> str:
    """Return localized response for `kn` or `hi`, preserving exact English text for `en`."""
    lang = (language or "en").strip().lower()
    if lang == "en":
        return fallback_en

    if lang == "kn":
        templates_kn = {
            "welcome_start": (
                "ನವಕೇರ್ ಜನರಲ್ ಆಸ್ಪತ್ರೆಗೆ (ಸಿಂಥೆಟಿಕ್ ಡೆಮೋ) ಸ್ವಾಗತ. "
                "ಹೊಸ ರೋಗಿ ನೋಂದಣಿ, ಗುರುತು ಪರಿಶೀಲನೆ, ಅಥವಾ ಅಪಾಯಿಂಟ್‌ಮೆಂಟ್ ಬುಕ್/ಬದಲಾಯಿಸಲು/ರದ್ದುಮಾಡಲು ನಾನು ಸಹಾಯ ಮಾಡಬಲ್ಲೆ. "
                "ನಾನು ನಿಮಗೆ ಹೇಗೆ ಸಹಾಯ ಮಾಡಲಿ?"
            ),
            "greeting": (
                "ನಮಸ್ಕಾರ! ನವಕೇರ್ ಜನರಲ್ ಆಸ್ಪತ್ರೆಗೆ ಸ್ವಾಗತ. "
                "ನೀವು ಹೊಸ ರೋಗಿಯಾಗಿ ನೋಂದಾಯಿಸಿಕೊಳ್ಳಲು ಬಯಸುತ್ತೀರಾ, ಅಥವಾ ಅಸ್ತಿತ್ವದಲ್ಲಿರುವ ರೋಗಿಯಾಗಿ ಅಪಾಯಿಂಟ್‌ಮೆಂಟ್ ಬುಕ್ ಮಾಡಲು ಬಯಸುತ್ತೀರಾ?"
            ),
            "ask_department": (
                "ನೀವು ಯಾವ ವೈದ್ಯಕೀಯ ವಿಭಾಗವನ್ನು ಭೇಟಿ ಮಾಡಲು ಬಯಸುತ್ತೀರಿ? ದಯವಿಟ್ಟು ಹೆಸರು ಅಥವಾ ಸಂಖ್ಯೆಯನ್ನು ಹೇಳಿ:\n{options}"
            ),
            "ask_doctor": (
                "{department_name} ವಿಭಾಗದಲ್ಲಿ ಲಭ್ಯವಿರುವ ವೈದ್ಯರು:\n{options}\nನೀವು ಯಾವ ವೈದ್ಯರನ್ನು ಭೇಟಿ ಮಾಡಲು ಬಯಸುತ್ತೀರಿ?"
            ),
            "ask_slot": (
                "{doctor_name} ಅವರಿಗೆ ಲಭ್ಯವಿರುವ ಸಮಯಗಳು:\n{options}\nನಿಮಗೆ ಯಾವ ಸಂಖ್ಯೆ ಅಥವಾ ಸಮಯ ಬೇಕು?"
            ),
            "ask_confirm_book": (
                "ದಯವಿಟ್ಟು ಖಚಿತಪಡಿಸಿ: {patient_name} ಅವರಿಗೆ {department_name} ವಿಭಾಗದಲ್ಲಿ {doctor_name} ಅವರೊಂದಿಗೆ "
                "{slot_start} ಸಮಯಕ್ಕೆ ಅಪಾಯಿಂಟ್‌ಮೆಂಟ್ ಬುಕ್ ಮಾಡುವುದೇ? ಖಚಿತಪಡಿಸಲು 'ಹೌದು' ಅಥವಾ 'yes' ಎಂದು ಹೇಳಿ."
            ),
            "verified_booking": (
                "ಖಚಿತವಾಗಿದೆ: {department_name} ವಿಭಾಗದಲ್ಲಿ {doctor_name} ಅವರೊಂದಿಗೆ {slot_start} ಸಮಯಕ್ಕೆ "
                "ನಿಮ್ಮ ಅಪಾಯಿಂಟ್‌ಮೆಂಟ್ ದೃಢಪಟ್ಟಿದೆ. ಬುಕಿಂಗ್ ಸಂಖ್ಯೆ: {booking_reference}."
            ),
            "pending_verification": (
                "ನಿಮ್ಮ ವಿನಂತಿಯನ್ನು ಸಲ್ಲಿಸಲಾಗಿದೆ, ಆದರೆ ಅಂತಿಮ ಡೇಟಾಬೇಸ್ ಪರಿಶೀಲನೆ ಬಾಕಿ ಇದೆ (ಆಕ್ಷನ್ ಐಡಿ: {action_id}). "
                "ಯಾವುದೇ ನಕಲಿ ಅಪಾಯಿಂಟ್‌ಮೆಂಟ್ ರಚಿಸಲಾಗಿಲ್ಲ. ದಯವಿಟ್ಟು ಸ್ವಲ್ಪ ಸಮಯದ ನಂತರ ಸ್ಥಿತಿಯನ್ನು ಪರಿಶೀಲಿಸಿ."
            ),
            "recovery_complete": (
                "ಪರಿಶೀಲನೆ ಪೂರ್ಣಗೊಂಡಿದೆ: {doctor_name} ಅವರೊಂದಿಗೆ {slot_start} ಸಮಯಕ್ಕೆ ನಿಮ್ಮ ಅಪಾಯಿಂಟ್‌ಮೆಂಟ್ ದೃಢಪಟ್ಟಿದೆ. "
                "ಬುಕಿಂಗ್ ಸಂಖ್ಯೆ: {booking_reference}."
            ),
            "recovery_in_progress": (
                "ಪರಿಶೀಲನೆ ಇನ್ನೂ ಪ್ರಗತಿಯಲ್ಲಿದೆ (ಆಕ್ಷನ್ ಐಡಿ: {action_id}, ಸ್ಥಿತಿ: {execution_status}). "
                "ಯಾವುದೇ ನಕಲಿ ಬುಕಿಂಗ್ ಆಗಿಲ್ಲ. ದಯವಿಟ್ಟು ಸ್ವಲ್ಪ ಸಮಯದ ನಂತರ ಮತ್ತೆ ಕೇಳಿ."
            ),
            "ask_phone_or_mrn": (
                "ನಿಮ್ಮ ದಾಖಲೆಯನ್ನು ಪರಿಶೀಲಿಸಲು ದಯವಿಟ್ಟು ನಿಮ್ಮ ನೋಂದಾಯಿತ ಫೋನ್ ಸಂಖ್ಯೆ ಅಥವಾ MRN ನೀಡಿ."
            ),
            "ask_dob": (
                "ಧನ್ಯವಾದಗಳು. ಎರಡನೇ ಹಂತದ ಪರಿಶೀಲನೆಗಾಗಿ ದಯವಿಟ್ಟು ನಿಮ್ಮ ಜನ್ಮ ದಿನಾಂಕವನ್ನು (YYYY-MM-DD) ತಿಳಿಸಿ."
            ),
            "human_handoff": (
                "ನಾನು ಆಸ್ಪತ್ರೆ ಸಿಬ್ಬಂದಿಗೆ ಹ್ಯಾಂಡ್‌ಆಫ್ ವಿನಂತಿಯನ್ನು ರಚಿಸಿದ್ದೇನೆ (ಐಡಿ: {handoff_id}, ಸ್ಥಿತಿ: {status}, ಸಿಬ್ಬಂದಿ ಇನ್ನೂ ದೃಢೀಕರಿಸಿಲ್ಲ). "
                "ತಂಡದ ಸದಸ್ಯರು ಶೀಘ್ರದಲ್ಲೇ ನಿಮಗೆ ಸಹಾಯ ಮಾಡುತ್ತಾರೆ."
            ),
            "medical_advice_refused": (
                "ನಾನು ಆಡಳಿತಾತ್ಮಕ ಆಸ್ಪತ್ರೆ ಸ್ವಾಗತಕಾರನಾಗಿದ್ದು ರೋಗನಿರ್ಣಯ ಮಾಡಲು ಅಥವಾ ಔಷಧಿಗಳನ್ನು ಸೂಚಿಸಲು ಸಾಧ್ಯವಿಲ್ಲ. "
                "ದಯವಿಟ್ಟು ವೈದ್ಯರನ್ನು ಸಂಪರ್ಕಿಸಿ, ಅಥವಾ ತುರ್ತು ಪರಿಸ್ಥಿತಿಯಿದ್ದರೆ ತಕ್ಷಣ {emergency_number} ಗೆ ಕರೆ ಮಾಡಿ."
            ),
        }
        tpl = templates_kn.get(key)
        if tpl:
            return tpl.format(**kwargs)

    if lang == "hi":
        templates_hi = {
            "welcome_start": (
                "नवाकेयर जनरल हॉस्पिटल (सिंथेटिक डेमो) में आपका स्वागत है। "
                "मैं नए रोगी पंजीकरण, पहचान सत्यापन, या अपॉइंटमेंट बुक, रीशेड्यूल या रद्द करने में मदद कर सकती हूँ। "
                "मैं आपकी कैसे सहायता करूँ?"
            ),
            "greeting": (
                "नमस्ते! नवाकेयर जनरल हॉस्पिटल में आपका स्वागत है। "
                "क्या आप नए रोगी के रूप में पंजीकरण करना चाहते हैं, या अपॉइंटमेंट बुक करना चाहते हैं?"
            ),
            "ask_department": (
                "आप किस चिकित्सा विभाग में परामर्श लेना चाहते हैं? कृपया नाम या संख्या बताएं:\n{options}"
            ),
            "ask_doctor": (
                "{department_name} में उपलब्ध डॉक्टर:\n{options}\nआप किस डॉक्टर से मिलना चाहेंगे?"
            ),
            "ask_slot": (
                "{doctor_name} के लिए उपलब्ध समय:\n{options}\nआप कौन सा स्लॉट चुनना चाहेंगे?"
            ),
            "ask_confirm_book": (
                "कृपया पुष्टि करें: क्या {patient_name} के लिए {department_name} में {doctor_name} के साथ "
                "{slot_start} पर अपॉइंटमेंट बुक किया जाए? पुष्टि करने के लिए 'हाँ' या 'yes' बोलें।"
            ),
            "verified_booking": (
                "पुष्टि हो गई: {department_name} में {doctor_name} के साथ {slot_start} पर आपका अपॉइंटमेंट बुक हो गया है। "
                "बुकिंग संदर्भ: {booking_reference}।"
            ),
            "pending_verification": (
                "आपका अनुरोध सबमिट किया गया है, लेकिन अंतिम डेटाबेस सत्यापन अभी लंबित है (एक्शन आईडी: {action_id})। "
                "कोई डुप्लिकेट अपॉइंटमेंट नहीं बनाया गया है। कृपया थोड़ी देर बाद स्थिति जांचें।"
            ),
            "recovery_complete": (
                "सत्यापन पूरा हुआ: {doctor_name} के साथ {slot_start} पर आपका अपॉइंटमेंट पक्का है। "
                "बुकिंग संदर्भ: {booking_reference}।"
            ),
            "recovery_in_progress": (
                "सत्यापन अभी जारी है (एक्शन आईडी: {action_id}, स्थिति: {execution_status})। "
                "कोई डुप्लिकेट बुकिंग नहीं हुई है। कृपया थोड़ी देर बाद पुनः पूछें।"
            ),
            "ask_phone_or_mrn": (
                "अपने रोगी रिकॉर्ड को सत्यापित करने के लिए कृपया अपना पंजीकृत फ़ोन नंबर या MRN बताएं।"
            ),
            "ask_dob": (
                "धन्यवाद। दूसरे सत्यापन चरण के लिए कृपया अपनी जन्म तिथि (YYYY-MM-DD) बताएं।"
            ),
            "human_handoff": (
                "मैंने अस्पताल के कर्मचारियों के लिए हैंडऑफ़ अनुरोध बना दिया है (आईडी: {handoff_id}, स्थिति: {status}, अभी स्टाफ द्वारा स्वीकृत नहीं)। "
                "टीम का सदस्य शीघ्र ही आपकी सहायता करेगा।"
            ),
            "medical_advice_refused": (
                "मैं एक प्रशासनिक अस्पताल रिसेप्शनिस्ट हूँ और रोग की जांच या दवा नहीं लिख सकती। "
                "कृपया योग्य डॉक्टर से परामर्श लें, या आपात स्थिति में तुरंत {emergency_number} पर कॉल करें।"
            ),
        }
        tpl = templates_hi.get(key)
        if tpl:
            return tpl.format(**kwargs)

    return fallback_en
