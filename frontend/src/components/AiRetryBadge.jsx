// src/components/AiRetryBadge.jsx
// Shown while a document is queued for automatic reprocessing after an AI outage
// (backend ai_status "unavailable"); its department and summary are provisional.
export default function AiRetryBadge({ aiStatus }) {
  if (aiStatus !== "unavailable") return null;
  return (
    <span
      className="inline-flex items-center gap-1.5 px-2 py-0.5 rounded-md text-xs font-medium border bg-orange-50 text-orange-700 border-orange-200"
      title="The AI service was unavailable when this document was processed. It will be reprocessed automatically; until then its department and summary are provisional."
    >
      <span className="w-1.5 h-1.5 rounded-full shrink-0 bg-orange-500" />
      AI unavailable · retrying
    </span>
  );
}
