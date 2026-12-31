"""WhatsApp's webhook signature: Meta's, shared by every Meta product.

Kept under this name for the callers written against it. The implementation is
`app.modules.channels.providers.meta.signature` (OMNI-010).
"""

from __future__ import annotations

from app.modules.channels.providers.meta.signature import (
    SIGNATURE_HEADER,
    SIGNATURE_PREFIX,
    compute_signature,
    verify_signature,
)

__all__ = ["SIGNATURE_HEADER", "SIGNATURE_PREFIX", "compute_signature", "verify_signature"]
