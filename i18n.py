"""
Multi-language reminder templates (English / Hindi / Kannada).
t(lang, key) returns the template string; .format() fills the values.
Unknown language falls back to English.
"""

TEMPLATES = {
    "en": {
        "upcoming": ("Dear {name},\n"
                     "This is a reminder that your EMI of {amount} is due on "
                     "{due} (in {days} days).\n"
                     "Kindly make the payment on time to avoid late charges.\n"
                     "Thank you.\n{business}"),
        "due": ("Dear {name},\n"
                "This is a reminder that your EMI of {amount} is due today, "
                "{due}.\n"
                "Kindly make the payment on time to avoid late charges.\n"
                "Thank you.\n{business}"),
        "overdue": ("Dear {name},\n"
                    "Your EMI of {amount} was due on {due} and is now "
                    "{days} day(s) overdue.\n"
                    "Please pay at the earliest to avoid late charges.\n"
                    "Thank you.\n{business}"),
        "reply_paid": "Thank you {name}! We have recorded your payment against the EMI. Receipt: {receipt}. - {business}",
        "reply_extension": "Got it {name}. We have requested an extension of {days} day(s). The owner will confirm shortly. - {business}",
        "reply_call": "Sure {name}, our team will call you shortly. - {business}",
        "reply_unknown": "Hi! Reply PAID, NEED <n> DAYS or CALL ME. - {business}",
        "owner_extension": "Extension request: {name} asked for {days} more day(s) on EMI {seq} (due {due}). Approve/deny in the dashboard.",
        "owner_call": "Follow-up task: {name} asked for a call back.",
    },
    "hi": {
        "upcoming": ("प्रिय {name},\n"
                     "आपकी {amount} की किश्त {due} ({days} दिनों में) देय है।\n"
                     "कृपया समय पर भुगतान करें ताकि विलंब शुल्क से बचा जा सके।\n"
                     "धन्यवाद,\n{business}"),
        "due": ("प्रिय {name},\n"
                "आपकी {amount} की किश्त आज {due} को देय है।\n"
                "कृपया आज ही भुगतान करें।\n"
                "धन्यवाद,\n{business}"),
        "overdue": ("प्रिय {name},\n"
                    "आपकी {amount} की किश्त {due} को देय थी और अब {days} दिन "
                    "विलंब है।\n"
                    "कृपया शीघ्र भुगतान करें।\n"
                    "धन्यवाद,\n{business}"),
        "reply_paid": "धन्यवाद {name}! आपका भुगतान दर्ज कर लिया गया है। रसीद: {receipt}। - {business}",
        "reply_extension": "समझ गए {name}। {days} दिन के विस्तार का अनुरोध दर्ज कर लिया गया है। - {business}",
        "reply_call": "ज़रूर {name}, हमारी टीम जल्द ही आपको कॉल करेगी। - {business}",
        "reply_unknown": "नमस्ते! PAID, NEED <n> DAYS या CALL ME लिखें। - {business}",
        "owner_extension": "विस्तार अनुरोध: {name} ने EMI {seq} (देय {due}) के लिए {days} दिन माँगे हैं।",
        "owner_call": "फ़ॉलो-अप: {name} ने कॉल बैक माँगी है।",
    },
    "kn": {
        "upcoming": ("ಪ್ರಿಯ {name},\n"
                     "ನಿಮ್ಮ {amount} ಕಂತು {due} ರಂದು ({days} ದಿನಗಳಲ್ಲಿ) ಪಾವತಿಸಬೇಕಾಗಿದೆ.\n"
                     "ದಂಡ ತಪ್ಪಿಸಲು ಸಮಯಕ್ಕೆ ಪಾವತಿಸಿ.\n"
                     "ಧನ್ಯವಾದಗಳು,\n{business}"),
        "due": ("ಪ್ರಿಯ {name},\n"
                "ನಿಮ್ಮ {amount} ಕಂತು ಇಂದು {due} ರಂದು ಪಾವತಿಸಬೇಕಾಗಿದೆ.\n"
                "ದಯವಿಟ್ಟು ಇಂದೇ ಪಾವತಿಸಿ.\n"
                "ಧನ್ಯವಾದಗಳು,\n{business}"),
        "overdue": ("ಪ್ರಿಯ {name},\n"
                    "ನಿಮ್ಮ {amount} ಕಂತು {due} ರಂದು ಬಾಕಿ ಇದೆ, ಈಗ {days} ದಿನ ತಡವಾಗಿದೆ.\n"
                    "ದಯವಿಟ್ಟು ಬೇಗ ಪಾವತಿಸಿ.\n"
                    "ಧನ್ಯವಾದಗಳು,\n{business}"),
        "reply_paid": "ಧನ್ಯವಾದ {name}! ನಿಮ್ಮ ಪಾವತಿ ದಾಖಲಾಗಿದೆ. ರಸೀದಿ: {receipt}. - {business}",
        "reply_extension": "{name}, {days} ದಿನಗಳ ವಿಸ್ತರಣೆಯನ್ನು ವಿನಂತಿಸಲಾಗಿದೆ. - {business}",
        "reply_call": "ಖಂಡಿತ {name}, ನಮ್ಮ ತಂಡ ಶೀಘ್ರವೇ ಕರೆ ಮಾಡುತ್ತದೆ. - {business}",
        "reply_unknown": "PAID, NEED <n> DAYS ಅಥವಾ CALL ME ಎಂದು ಉತ್ತರಿಸಿ. - {business}",
        "owner_extension": "ವಿಸ್ತರಣೆ ವಿನಂತಿ: {name} EMI {seq} ಗೆ {days} ದಿನ ಕೇಳಿದ್ದಾರೆ.",
        "owner_call": "ಫಾಲೋ-ಅಪ್: {name} ಕರೆ ಬೇಕಿದೆ.",
    },
}


def t(lang, key):
    return TEMPLATES.get(lang, TEMPLATES["en"]).get(
        key, TEMPLATES["en"].get(key, ""))
