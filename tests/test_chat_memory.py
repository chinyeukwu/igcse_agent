"""
Chat memory: what Claude is shown, when old messages are folded, who can see a
conversation, and when it is deleted. Claude is replaced, so no key is needed.

Run: python tests/test_chat_memory.py
"""

import json
import shutil
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace as NS

sys.path.insert(0, str(Path(__file__).parent.parent))

from test_support import use_temp_database, unique_suffix

use_temp_database()

from fastapi.testclient import TestClient

import src.chat_tutor as chat_tutor
import src.config as config
import src.main as main
from src.chat_service import ChatService, estimate_tokens
from src.database import get_session
from src.database.models import ChatConversation, ChatHistory

passed = 0
failed = 0
client = TestClient(main.app)


def check(label, cond):
    global passed, failed
    if cond:
        passed += 1
        print(f"PASS - {label}")
    else:
        failed += 1
        print(f"FAIL - {label}")


class FakeClaude:
    """Records requests; replies with a numbered answer or a note."""

    def __init__(self):
        self.chats, self.summaries, self.fail_summaries, self.before_reply = [], [], False, None
        self.messages = NS(create=self.create)

    def create(self, **kwargs):
        usage = NS(input_tokens=1, output_tokens=1)
        if kwargs["model"] == config.claude_summary_model:
            if self.fail_summaries:
                raise RuntimeError("no summary")
            self.summaries.append(kwargs)
            text = f"NOTE {len(self.summaries)}"
        else:
            self.chats.append(kwargs)
            text = f"Answer {len(self.chats)}"
            if self.before_reply:
                self.before_reply()
        return NS(content=[NS(type="thinking", thinking=""), NS(type="text", text=text)],
                  stop_reason="end_turn", usage=usage)


def new_claude():
    chat_tutor._client = FakeClaude()
    return chat_tutor._client


def student():
    name = "chat" + unique_suffix()
    client.post("/auth/register", json={"username": name, "email": f"{name}@example.com", "password": "Passw0rd1", "consent": True})
    r = client.post("/auth/login", json={"username": name, "password": "Passw0rd1"}).json()
    return {"Authorization": "Bearer " + r["token"]}, r["user"]["id"]


def ask(headers, query, conversation=None, **extra):
    r = client.post("/api/query", headers=headers, json={
        "query": query, "subject": "maths", "conversation_id": conversation, **extra})
    assert r.status_code == 200, r.text
    return r.json()


def texts(request):
    return [(m["role"], "".join(b["text"] for b in m["content"])) for m in request["messages"]]


def test_follow_ups_see_the_conversation():
    claude = new_claude()
    headers, _ = student()
    opening = "what is a surd " + unique_suffix()
    first = ask(headers, opening)
    ask(headers, "explain that again", first["conversation_id"])
    check("one Claude call per message", len(claude.chats) == 2)
    check("a follow-up carries the earlier messages", texts(claude.chats[1]) == [
        ("user", opening), ("assistant", "Answer 1"), ("user", "explain that again")])
    check("the system prompt stays the same between turns", claude.chats[0]["system"] == claude.chats[1]["system"])
    check("caching is requested only for follow-ups",
          "cache_control" not in json.dumps(claude.chats[0]) and "cache_control" in json.dumps(claude.chats[1]))
    page = client.get("/api/chat", headers=headers).json()
    check("the page can restore the chat",
          page["conversation_id"] == first["conversation_id"] and len(page["messages"]) == 4)


def test_shared_answers():
    claude = new_claude()
    (a, _), (b, _), opening = student(), student(), "what is pi " + unique_suffix()
    first = ask(a, opening)
    same = ask(b, opening)
    check("an opening question is answered from the shared store", same["cached"] and len(claude.chats) == 1)
    ask(a, opening, difficulty="hard")
    check("another level gets its own answer", len(claude.chats) == 2)
    ask(a, "explain that again", first["conversation_id"])
    reply = ask(b, "explain that again", same["conversation_id"])
    check("follow-ups are never shared", not reply["cached"] and len(claude.chats) == 4)
    fresh = ask(b, "explain that again")
    check("nor is a follow-up's answer stored for others", not fresh["cached"])


def test_other_students_chats():
    claude = new_claude()
    (a, _), (b, _) = student(), student()
    private = ask(a, "my private question " + unique_suffix())["conversation_id"]
    reply = ask(b, "what did I ask? " + unique_suffix(), private)
    check("another student's id starts a new chat", reply["conversation_id"] != private)
    check("and shows Claude nothing from it", len(claude.chats[-1]["messages"]) == 1)
    client.delete("/api/chat", headers=b)
    check("deleting only affects your own chat", len(client.get("/api/chat", headers=a).json()["messages"]) == 2)
    check("chat endpoints need a login", client.get("/api/chat").status_code == 401
          and client.delete("/api/chat").status_code == 401)


def test_folding():
    claude = new_claude()
    headers, user_id = student()
    conversation = ask(headers, "q0 " + unique_suffix())["conversation_id"]
    for i in range(1, 10):
        ask(headers, f"q{i}", conversation)
    check("ten exchanges trigger one summary", len(claude.summaries) == 1)
    sent = claude.summaries[0]["messages"][0]["content"]
    check("the oldest five exchanges are folded", "q4" in sent and "q5" not in sent)
    ask(headers, "next", conversation)
    request = texts(claude.chats[-1])
    check("then the note and ten recent messages are sent",
          len(request) == 11 and "NOTE 1" in request[0][1] and "q5" in request[0][1])
    check("the note is not given system authority", "NOTE 1" not in claude.chats[-1]["system"])
    for i in range(5):
        ask(headers, f"r{i}", conversation)
    check("the next fold builds on the first note",
          len(claude.summaries) == 2 and "NOTE 1" in claude.summaries[1]["messages"][0]["content"])
    check("the student still sees every message",
          len(client.get("/api/chat", headers=headers).json()["messages"]) == 32)


def test_cost_is_bounded_when_folding_fails():
    claude = new_claude()
    claude.fail_summaries = True
    headers, user_id = student()
    conversation = ask(headers, "start " + unique_suffix())["conversation_id"]
    db = get_session()
    for i in range(40):
        ChatService.save_exchange(db, user_id, conversation, f"q{i}", "x" * 3000)
    _, history = ChatService.context(db, user_id, conversation)
    size = sum(estimate_tokens(m["content"]) for m in history)
    check(f"history stays under the limit ({size})", 0 < size <= config.chat_history_token_limit)
    check("it starts with the student and keeps the newest",
          history[0]["role"] == "user" and history[-2]["content"] == "q39")
    ask(headers, "still works?", conversation)
    check("the chat still works", len(claude.chats) == 2)
    claude.fail_summaries = False
    check("long messages fold by size", ChatService.fold_older_messages(user_id, conversation))
    _, history = ChatService.context(db, user_id, conversation)
    db.close()
    check("and then fit comfortably",
          sum(estimate_tokens(m["content"]) for m in history) <= config.chat_history_token_limit // 2)


def test_failures_and_deletion():
    claude = new_claude()
    headers, user_id = student()
    conversation = ask(headers, "one " + unique_suffix())["conversation_id"]

    original, chat_tutor._client = chat_tutor._client, NS(messages=NS(create=lambda **kw: 1 / 0))
    r = client.post("/api/query", json={"query": "two", "conversation_id": conversation}, headers=headers)
    chat_tutor._client = original
    check("a failed answer leaves no half exchange",
          r.status_code == 502 and len(client.get("/api/chat", headers=headers).json()["messages"]) == 2)

    claude.before_reply = lambda: client.delete("/api/chat", headers=headers)
    ask(headers, "three", conversation)
    claude.before_reply = None
    db = get_session()
    check("clearing during an answer stays cleared", db.query(ChatHistory).filter_by(user_id=user_id).count() == 0)

    conversation = ask(headers, "four " + unique_suffix())["conversation_id"]
    old = datetime.utcnow() - timedelta(days=config.chat_retention_days + 1)
    db.query(ChatHistory).filter_by(user_id=user_id).update({"created_at": old})
    db.query(ChatConversation).filter_by(user_id=user_id).update({"updated_at": old})
    db.commit()
    other, other_id = student()
    ask(other, "recent " + unique_suffix())
    ChatService.delete_expired()
    check("expired chats are deleted", db.query(ChatHistory).filter_by(user_id=user_id).count() == 0
          and db.query(ChatConversation).filter_by(user_id=user_id).count() == 0)
    check("recent chats are kept", db.query(ChatHistory).filter_by(user_id=other_id).count() == 2)
    client.post("/api/user/delete", headers=other, json={"password": "Passw0rd1"})
    check("closing an account deletes its chats", db.query(ChatHistory).filter_by(user_id=other_id).count() == 0
          and db.query(ChatConversation).filter_by(user_id=other_id).count() == 0)
    db.close()


def test_chat_page():
    """Run the page's own functions in Node against a fake server."""
    if not shutil.which("node"):
        print("SKIP - chat page (node not installed)")
        return
    page = (Path(main.__file__).parent / "frontend" / "chat_interface.html").read_text(encoding="utf-8")
    start = page.index("async function restoreChat")
    source = page[start:page.index("function addMessage", start)]
    script = """
const sent = [];
const AUTH = { authFetch: async (url, options) => {
    await new Promise(r => setTimeout(r, 20));
    if (url === '/api/chat') return { ok: true, json: async () => ({ conversation_id: 'c1',
        messages: [{ role: 'user', content: 'hi' }, { role: 'assistant', content: 'hello' }] }) };
    sent.push(JSON.parse(options.body).conversation_id);
    return { ok: true, json: async () => ({ response: 'a', conversation_id: 'c1' }) };
} };
const chatState = { messages: [], conversationId: null, isTyping: false };
const chatInput = { value: 'question', style: {} };
const emptyState = { classList: { add() {} } };
const updateMessagesDisplay = () => {}, showTypingIndicator = () => {}, removeTypingIndicator = () => {};
const addMessage = (role, content) => chatState.messages.push({ role, content });
""" + source + """
(async () => {
    const first = sendMessage(); chatInput.value = 'again'; await sendMessage(); await first;
    console.log(JSON.stringify({ sent, roles: chatState.messages.map(m => m.role), busy: chatState.isTyping }));
})();"""
    out = subprocess.run(["node", "-e", script], capture_output=True, text=True, encoding="utf-8")
    result = json.loads(out.stdout) if out.returncode == 0 else {"error": out.stderr[-400:]}
    check(f"the page restores the chat first and sends one message at a time {result}",
          result == {"sent": ["c1"], "roles": ["user", "ai", "user", "ai"], "busy": False})


def main_():
    for test in (test_follow_ups_see_the_conversation, test_shared_answers, test_other_students_chats,
                 test_folding, test_cost_is_bounded_when_folding_fails, test_failures_and_deletion, test_chat_page):
        print(f"\n-- {test.__name__}")
        test()
    print(f"\nResult: {passed} passed, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main_())
