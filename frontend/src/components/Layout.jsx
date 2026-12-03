import { useState } from "react";
import { Outlet, useLocation, matchPath } from "react-router-dom";
import Sidebar from "./Sidebar";
import Topbar from "./Topbar";
import ChatBox from "./ChatBox";
import { MAIN_SCROLL_ID } from "../utils/layout";
import { CHAT_ENABLED } from "../config/features";

export default function Layout() {
  const [collapsed, setCollapsed] = useState(false);
  const [search, setSearch] = useState("");
  const [chatOpen, setChatOpen] = useState(false);
  const location = useLocation();
  // The document viewer has its own Chat tab, so the floating chat is not shown there.
  const onDocumentViewer = Boolean(matchPath({ path: "/documents/:id", end: true }, location.pathname));
  // Chat is switched off for this version (config/features.js).
  const showFloatingChat = CHAT_ENABLED && !onDocumentViewer;

  return (
    <div className="flex h-screen overflow-hidden bg-[#f8f9fb]">
      <Sidebar collapsed={collapsed} onToggle={() => setCollapsed((p) => !p)} />
      <div className="flex flex-col flex-1 min-w-0 overflow-hidden">
        <Topbar onSearch={setSearch} searchValue={search} />
        {/* Extra bottom padding lets the last content (e.g. pagination) scroll clear of the
            floating chat button instead of sitting underneath it. */}
        <main id={MAIN_SCROLL_ID} className={`flex-1 overflow-y-auto p-6 ${showFloatingChat ? "pb-24" : ""}`}>
          <Outlet context={{ search }} />
        </main>
      </div>

      {showFloatingChat && (
        // The wrapper never takes clicks itself (pointer-events-none); only the button and
        // the open panel do. The panel is not rendered at all while closed, so nothing
        // invisible covers the page (this previously blocked the pagination buttons).
        <div data-testid="floating-chat" className="pointer-events-none fixed bottom-4 right-4 z-50 flex flex-col items-end gap-3">
          {chatOpen && (
            <div id="floating-chat-panel" className="pointer-events-auto w-[min(28rem,calc(100vw-2rem))] fade-up">
              <div className="shadow-2xl rounded-3xl border border-gray-200 bg-white/95 backdrop-blur-xl">
                <ChatBox documentId={null} />
              </div>
            </div>
          )}
          <button
            type="button"
            onClick={() => setChatOpen((open) => !open)}
            aria-expanded={chatOpen}
            aria-controls="floating-chat-panel"
            className="pointer-events-auto inline-flex items-center gap-2 rounded-full bg-blue-600 px-4 py-3 text-sm font-semibold text-white shadow-lg shadow-blue-500/20 transition hover:bg-blue-700 focus:outline-none focus:ring-2 focus:ring-blue-300"
          >
            {chatOpen ? "Close Chat" : "Open Chat"}
          </button>
        </div>
      )}
    </div>
  );
}