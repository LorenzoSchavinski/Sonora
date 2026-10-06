"""Character caps on the free text a listener sends, so one request cannot bloat
a prompt or a stored row."""

CHAT_MESSAGE_MAX_LENGTH = 2000
TASTE_DESCRIPTION_MAX_LENGTH = 2000
# A full summary of up to 20 short lines, with room to spare.
DISPLAY_TEXT_MAX_LENGTH = 6000
# One typed taste list entry; the number of entries is uncapped.
TASTE_TERM_MAX_LENGTH = 100
