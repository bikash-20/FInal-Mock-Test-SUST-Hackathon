"""Safety pipeline — input inspection, output redaction, templated replies.

Why this module exists:
    The PDF grants up to 20 of 100 points for safety and explicitly states
    that submission files (customer_reply, agent_summary, recommended_next_action)
    must NOT contain PINs/OTPs/passwords, must NOT promise specific resolutions
    (e.g. "we will refund"), and any 4-19 digit run must be masked.

    This module is the single source of truth for:
        * prompt-injection detection on the incoming complaint
        * output redaction (4-19 digit runs -> [REDACTED])
        * forbidden-phrase pre-assertion on every generated string
        * templated, deterministic customer_reply construction
"""