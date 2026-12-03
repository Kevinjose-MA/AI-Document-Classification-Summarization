// src/utils/summaryStatus.js
// Summaries the backend could not get from the AI model carry `summary_status`
// (backend/app/services/extractor.py). They must not be presented as an AI analysis.
export const SUMMARY_STATUS = {
  EXTRACTIVE: "extractive_fallback", // sentences quoted from the document
  UNAVAILABLE: "unavailable",        // no usable text to summarise
};

export function summaryNotice(summary) {
  switch (summary?.summary_status) {
    case SUMMARY_STATUS.EXTRACTIVE:
      return {
        tone: "warning",
        title: "AI summary unavailable",
        text: "The AI service could not summarise this document. The text below is quoted directly from the document.",
      };
    case SUMMARY_STATUS.UNAVAILABLE:
      return {
        tone: "neutral",
        title: "Summary unavailable",
        text: "No readable text could be extracted from this document, so no summary was produced.",
      };
    default:
      return null;
  }
}
