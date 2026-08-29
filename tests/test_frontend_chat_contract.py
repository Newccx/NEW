import re
import unittest
from pathlib import Path


FRONTEND_PATH = Path(__file__).parents[1] / "app" / "routers" / "frontend.py"


def main_page_html() -> str:
    source = FRONTEND_PATH.read_text(encoding="utf-8")
    match = re.search(
        r'@router\.get\("/", response_class=HTMLResponse\).*?return r"""(.*?)"""',
        source,
        re.DOTALL,
    )
    if not match:
        raise AssertionError("main frontend HTML was not found")
    return match.group(1)


class FrontendChatContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = main_page_html()

    def test_chat_shell_has_fixed_viewport_and_scrollable_message_region(self):
        self.assertRegex(self.html, r"\.main\s*\{[^}]*height:\s*100vh;")
        self.assertRegex(self.html, r"\.main\s*\{[^}]*min-height:\s*0;")
        self.assertRegex(self.html, r"\.chat-box\s*\{[^}]*overflow-y:\s*auto;")
        self.assertIn("scrollChatToBottom", self.html)

    def test_send_refreshes_session_list_without_replacing_streaming_message(self):
        self.assertEqual(self.html.count("await openSession(activeSessionId);"), 0)
        self.assertIn("loadSessionList();", self.html)

    def test_stream_tokens_are_appended_before_final_result(self):
        self.assertIn("evt.type === 'token'", self.html)
        self.assertIn("appendStreamingToken", self.html)
        self.assertIn("streamingAssistant", self.html)

    def test_streaming_assistant_separates_process_panel_from_final_answer(self):
        self.assertIn('class="assistant-process"', self.html)
        self.assertIn('class="process-steps"', self.html)
        self.assertIn('处理过程', self.html)
        self.assertIn('最终答案', self.html)
        self.assertIn('appendProcessStep', self.html)
        self.assertIn('completeProcessPanel', self.html)

    def test_progress_events_render_actual_trace_details_and_keep_them_visible(self):
        self.assertRegex(
            self.html,
            r"if \(evt\.type === 'progress'\) \{[^}]*setThinking\([^;]+;[^}]*appendProcessStep\(evt\)",
        )
        self.assertRegex(
            self.html,
            r"if \(evt\.type === 'result'\) \{[^}]*finalData = evt\.data;[^}]*completeProcessPanel\(",
        )
        self.assertIn("trace.detail", self.html)
        self.assertIn("'process-step-detail'", self.html)
        self.assertIn('panel.open = true', self.html)
        self.assertIn("current.element.querySelector('.content').innerHTML = formatResult(finalData);", self.html)

    def test_history_messages_do_not_render_an_empty_process_panel(self):
        self.assertIn("role === 'assistant' && extraClass === 'streamingAssistant'", self.html)
        self.assertRegex(self.html, r"addMessageEl\(m\.role === 'user' \? 'user' : 'assistant'.*'history'")

    def test_conversation_cache_fallback_is_present(self):
        self.assertIn("cacheConversationMessage", self.html)
        self.assertIn("loadCachedConversation", self.html)
        self.assertIn("mergeCachedSessions", self.html)

    def test_chat_control_stays_left_while_calendar_navigation_stays_right(self):
        topbar = re.search(r'<header class="topbar">(.*?)</header>', self.html, re.DOTALL)
        self.assertIsNotNone(topbar)
        self.assertRegex(
            topbar.group(1),
            r'<div class="chat-nav-control">\s*'
            r'<button class="drawer-open-btn" id="drawerRailBtn".*?</button>\s*'
            r'<a id="chatNav">.*?</a>\s*'
            r'</div>\s*'
            r'<nav class="nav">\s*'
            r'<a id="calendarNav">',
        )
        self.assertRegex(self.html, r'\.topbar\s*\{[^}]*justify-content:\s*space-between;')
        self.assertNotIn('id="drawerRail"', self.html)
        self.assertNotIn('.drawer-rail', self.html)
        self.assertNotRegex(self.html, r'<div class="brand">')

    def test_collapsed_drawer_expands_the_chat_workspace(self):
        self.assertRegex(
            self.html,
            r'\.drawer-collapsed \.chat-box,\s*'
            r'\.drawer-collapsed \.typing,\s*'
            r'\.drawer-collapsed \.composer,\s*'
            r'\.drawer-collapsed \.attachment-status\s*\{[^}]*max-width:\s*none;',
        )
        self.assertRegex(self.html, r'\.drawer-collapsed \.msg-body\s*\{[^}]*max-width:\s*none;')

    def test_editorial_sidebar_and_attachment_control_are_present(self):
        self.assertIn('--drawer-width: 240px', self.html)
        self.assertRegex(self.html, r'\.sidebar\s*\{[^}]*border-right:\s*1px')
        self.assertIn('class="attach-btn"', self.html)
        self.assertIn('id="fileInput"', self.html)
        self.assertIn('id="attachmentStatus"', self.html)

    def test_concept_sidebar_is_compact_white_and_text_first(self):
        self.assertIn('--drawer-width: 240px', self.html)
        self.assertIn('background: #fff', self.html)
        self.assertRegex(self.html, r'\.new-chat-btn,\s*#sessionSearch,\s*#taskTabs,\s*#taskSearch,\s*\.task-add\s*\{\s*display:\s*none;')

    def test_chat_message_contract_has_bubbles_timestamps_and_external_actions(self):
        self.assertIn('智能助手', self.html)
        self.assertRegex(self.html, r'\.message\.user\s*\{[^}]*justify-content:\s*flex-end;')
        self.assertRegex(self.html, r'\.user \.content\s*\{[^}]*border:\s*1px solid')
        self.assertRegex(self.html, r'\.assistant \.content\s*\{[^}]*border:\s*1px solid')
        self.assertIn("role === 'assistant'", self.html)
        self.assertIn('data-feedback="up"', self.html)
        self.assertIn('data-feedback="down"', self.html)
        self.assertIn('copy-btn', self.html)
        self.assertIn('formatMessageTime(createdAt)', self.html)

    def test_sidebar_exposes_conversation_management_without_timestamps(self):
        self.assertIn('id="manageSessionsBtn"', self.html)
        self.assertIn('class="session-menu-btn"', self.html)
        self.assertNotIn("const meta = (s.last_active_at", self.html)

    def test_compact_new_chat_control_is_available_in_the_sidebar_header(self):
        self.assertRegex(
            self.html,
            r'<div class="drawer-title-row">\s*'
            r'<div class="drawer-name">.*?</div>\s*'
            r'<button class="manage-sessions-btn" id="manageSessionsBtn".*?</button>\s*'
            r'<button class="new-chat-btn" id="newChatBtn"',
        )
        self.assertRegex(self.html, r'\.new-chat-btn\s*\{[^}]*display:\s*grid;')


if __name__ == "__main__":
    unittest.main()
