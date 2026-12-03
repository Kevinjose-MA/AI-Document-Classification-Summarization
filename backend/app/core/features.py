"""
Feature switches for this build.

Document chat (POST /api/v1/documents/chat) is turned off for the college-project version:
it is not part of the research contribution, and its embedding model (PyTorch +
SentenceTransformers) does not fit in the 512 MB Render instance. The implementation in
app/api/documents.py is kept intact; set this to True, together with CHAT_ENABLED in
frontend/src/config/features.js, to re-enable it. This is deliberately a code constant,
not an environment variable, so it cannot be switched on from the hosting dashboard.

HackRx has its own switch (ENABLE_HACKRX_ENDPOINT) and is not affected by this one.
"""

CHAT_ENABLED = False
