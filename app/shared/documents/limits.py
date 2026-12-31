"""How much text a document may hold, and what reading one may cost."""

from __future__ import annotations

from typing import Final

# What a JSON body may carry, as text or as base64. Unchanged from before.
MAX_SUBMITTED_CHARACTERS: Final = 400_000

# Base64 is four characters for every three bytes, so a body at the limit
# decodes to at most this. Checked explicitly anyway: it costs nothing, and it
# keeps the bound true if the submitted limit is ever raised separately.
MAX_PDF_BYTES: Final = MAX_SUBMITTED_CHARACTERS * 3 // 4

# Enough for a long brochure. A longer PDF is refused with this number in the
# message rather than indexed up to it: a document that answers from its first
# forty pages and is silent about the rest looks complete and is not.
MAX_PDF_PAGES: Final = 40

# As much text as could have been pasted directly. A PDF is a container for
# text, not a way to submit more of it than the text endpoint allows.
MAX_EXTRACTED_CHARACTERS: Final = MAX_SUBMITTED_CHARACTERS

# A normal PDF at the page limit parses in a second or two, process start
# included. Twenty is room for a slow host and a busy moment, and short enough
# that an upload request waiting on it still ends inside the proxy's timeout.
# Measured against the audit's compressed PDF: its content stream alone takes
# longer than this to parse, so it is the clock - not the character count -
# that stops it, and the event loop kept ticking every 65 ms throughout.
EXTRACTION_TIMEOUT_SECONDS: Final = 20.0

# How many extractions one process runs at once. Each is a separate process
# with its own memory ceiling; this is what stops a burst of uploads being a
# burst of processes.
MAX_CONCURRENT_EXTRACTIONS: Final = 2

# The memory a parsing process may address, where the platform lets us say so
# (Linux `RLIMIT_AS`). pypdf's own per-stream decompression cap is 75 MB; this
# leaves room for the interpreter and for that cap to be reached.
EXTRACTION_MEMORY_BYTES: Final = 768 * 1024 * 1024


__all__ = [
    "EXTRACTION_MEMORY_BYTES",
    "EXTRACTION_TIMEOUT_SECONDS",
    "MAX_CONCURRENT_EXTRACTIONS",
    "MAX_EXTRACTED_CHARACTERS",
    "MAX_PDF_BYTES",
    "MAX_PDF_PAGES",
    "MAX_SUBMITTED_CHARACTERS",
]
