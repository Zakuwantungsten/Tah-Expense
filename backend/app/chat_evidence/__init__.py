"""Payment Proof: WhatsApp Petty Cash exports as evidence for the register.

See PAYMENT_PROOF_PLAN.md at the repository root. Phase 1 covers parsing the
web (``chat.md``) and Android (``.zip``) exports, extracting payment
confirmations and bills, and storing messages and files exactly once.
"""

# 2: bill totals written "1,091k"; total lines left out of the item sum.
# 3: "cash iut" and other cash-out spellings.
# 4: Selcom confirmations cut by hand (no ref, no "Accepted."), bold amounts,
#    a line break before "on"; each one of a multi-confirmation message read.
# Bills and payment messages saved by an older version are parsed again when
# a range is analysed.
PARSER_VERSION = 4
