"""Support ticket flow: categories and constants."""

SUPPORT_TICKET_OFFER_SENTENCE = (
    " Would you like me to create a support ticket so our team can help?"
)

SUPPORT_TICKET_CATEGORIES = [
    "Billing",
    "Technical",
    "Account",
    "Returns",
    "Other",
]

# Normalized (lower) for matching user input
SUPPORT_TICKET_CATEGORIES_LOWER = [c.lower() for c in SUPPORT_TICKET_CATEGORIES]

# Affirmative replies to "create a support ticket?"
AFFIRMATIVE_REPLIES = frozenset({
    "yes", "yeah", "yep", "sure", "please", "ok", "okay",
    "create", "create ticket", "go ahead", "submit",
})
