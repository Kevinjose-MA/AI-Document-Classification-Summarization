// Feature switches for this build.
//
// Document chat is turned off for the college-project version: it is not part of the
// research contribution, and its embedding model (PyTorch + SentenceTransformers) does not
// fit in the 512 MB backend host. The chat code (components/ChatBox.jsx) is kept intact;
// set this to true, together with CHAT_ENABLED in backend/app/core/features.py, to re-enable it.
export const CHAT_ENABLED = false;
