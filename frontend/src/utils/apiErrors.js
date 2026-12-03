// src/utils/apiErrors.js
// Turns axios errors into short, safe messages for users.
//  - No HTTP response at all (connection refused/reset, server restarting, CORS-blocked
//    response) is reported as a connectivity problem, not as a server verdict.
//  - Only short plain-string `detail` messages from 4xx responses are shown; these are
//    written for users by the API (validation, quota, unsupported type).
//  - 5xx details are never shown, so internal errors cannot leak into the UI.

const MAX_DETAIL_LENGTH = 300;

export const NO_RESPONSE_MESSAGE =
  "Could not reach the server, or the connection was interrupted (the server may be restarting). " +
  "Please wait a minute and try again.";

function safeClientDetail(err) {
  const status = err?.response?.status;
  const detail = err?.response?.data?.detail;
  if (!status || status >= 500) return null;
  if (typeof detail !== "string") return null;
  const trimmed = detail.trim();
  return trimmed && trimmed.length <= MAX_DETAIL_LENGTH ? trimmed : null;
}

const UPLOAD_DEFAULTS = {
  400: "The file could not be accepted. Check that it is a valid, readable document.",
  403: "You don't have permission to upload documents.",
  413: "This file is larger than the upload size limit.",
  415: "This file type is not supported. Upload a PDF, DOCX, TXT, CSV, EML, PNG or JPG file.",
  422: "The upload request was not valid. Please choose the file again.",
  429: "You have reached your upload limit for today. Please try again tomorrow.",
};

export function describeUploadError(err) {
  if (!err?.response) {
    if (err?.code === "ECONNABORTED") return "The upload timed out. Please try again.";
    return NO_RESPONSE_MESSAGE;
  }
  const status = err.response.status;
  if (status >= 500) {
    return `The server could not process this document (error ${status}). Please try again later.`;
  }
  return safeClientDetail(err) || UPLOAD_DEFAULTS[status] || `Upload failed (error ${status}).`;
}

export function describeFileError(err) {
  if (!err?.response) return NO_RESPONSE_MESSAGE;
  const status = err.response.status;
  if (status === 404) return "The stored file could not be found.";
  if (status === 403) return "You don't have access to this file.";
  if (status >= 500) return `The file could not be loaded (error ${status}). Please try again later.`;
  return `The file could not be loaded (error ${status}).`;
}
