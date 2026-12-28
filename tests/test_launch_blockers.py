"""
Regression tests for the problems that blocked putting the app online.

Claude is replaced with stand-ins that reply the way current models do (a thinking block first), so
nothing here uses the network or a real key.

Run: python tests/test_launch_blockers.py
"""

import contextlib
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace as NS

sys.path.insert(0, str(Path(__file__).parent.parent))

# Run against a throwaway database, never the development one.
from test_support import use_temp_database, unique_suffix

use_temp_database()
os.environ["ANTHROPIC_API_KEY"] = "sk-ant-dummy-not-a-real-key"

from fastapi.testclient import TestClient

import src.agents.chat_tutor_agent as chat_agent
import src.agents.orchestrator as orchestrator
import src.agents.quiz_agent as quiz_agent
import src.config as config
import src.main as main
import src.tools.data_query as data_query
from src.claude_text import text_from_content
from src.quiz.quiz_generator import QuizGenerator
from src.services.essay_evaluation_service import EssayEvaluationService
from src.tools.subject_tool import format_response

passed = 0
failed = 0
client = TestClient(main.app)
PASSWORD = "TestPassword123"


def check(label, cond):
    global passed, failed
    if cond:
        passed += 1
        print(f"PASS - {label}")
    else:
        failed += 1
        print(f"FAIL - {label}")


def new_user():
    name = "launch" + unique_suffix()
    r = client.post("/auth/register", json={
        "username": name, "email": f"{name}@example.com", "password": PASSWORD})
    assert r.status_code == 201, r.text
    return name


def login(name, password=PASSWORD):
    return client.post("/auth/login", json={"username": name, "password": password})


def auth(name, password=PASSWORD):
    r = login(name, password)
    assert r.status_code == 200, r.text
    return {"Authorization": "Bearer " + r.json()["token"]}


def fake_claude(text):
    """An Anthropic client whose reply starts with a thinking block."""
    reply = NS(content=[NS(type="thinking", thinking=""), NS(type="text", text=text)],
               usage=NS(input_tokens=1))
    return NS(messages=NS(create=lambda **kwargs: reply))


BLOCKS = [{"type": "thinking", "thinking": "secret"},
          {"type": "text", "text": "A noun is a naming word in English grammar."}]
main.StatusDetector.check_with_fallback = staticmethod(lambda: (True, "online"))


def test_claude_requests_and_replies():
    for label, module in (("chat agent", chat_agent), ("quiz agent", quiz_agent)):
        module._llm = None
        payload = module.get_llm()._get_request_payload("hi")
        check(f"{label} sends no temperature", "temperature" not in payload)
        module._llm = None
    data_query._llm_instance = None
    original_key, config.anthropic_key = config.anthropic_key, "sk-ant-dummy"
    payload = data_query.create_llm()._get_request_payload("hi")
    check("tutor tools send no temperature", "temperature" not in payload)
    config.anthropic_key, data_query._llm_instance = original_key, None

    check("text is read past a thinking block",
          text_from_content(BLOCKS) == BLOCKS[1]["text"])
    check("plain strings pass through", text_from_content("hi") == "hi")
    check("missing content is empty", text_from_content(None) == "")

    QuizGenerator._client = fake_claude(json.dumps([
        {"question": f"Q{i}", "options": list("abcd"), "correct_answer": 0,
         "explanation": "e"} for i in range(3)]))
    ok, questions, error = QuizGenerator.generate_quiz("maths", "easy", 3)
    check(f"quiz is read past a thinking block {error}", ok and len(questions) == 3)

    EssayEvaluationService._client = fake_claude('{"score": 7, "feedback": "ok"}')
    score, _, rubric = EssayEvaluationService.evaluate_essay("e", "q", "m", "s", 10)
    check("essay mark is read past a thinking block", score == 7 and "error" not in rubric)


def test_tool_replies():
    reply = '```json\n{"answer": {"key_points": ["It\'s Macbeth\'s guilt"], "conclusion": "Done"}}\n```'
    check("apostrophes and code fences survive parsing",
          format_response(reply)["Key Points"] == ["It's Macbeth's guilt"])
    check("a non-JSON answer is passed on, not dropped",
          format_response("Just text")["answer"] == "Just text")
    check("a failed call is reported as an error", "error" in format_response({}))


def test_chat_needs_login():
    calls = []

    def route(query):
        calls.append(query)
        return {"messages": [NS(content=BLOCKS)]}

    orchestrator.route_query = route
    body = {"query": "what is a noun " + unique_suffix()}
    check("anonymous chat is refused", client.post("/api/query", json=body).status_code == 401)
    check("anonymous chat never reaches Claude", calls == [])

    headers = auth(new_user())
    r = client.post("/api/query", json=body, headers=headers)
    check("signed-in chat works and hides thinking",
          r.status_code == 200 and r.json()["response"] == BLOCKS[1]["text"])

    def broken(query):
        raise RuntimeError("internal detail")

    orchestrator.route_query = broken
    r = client.post("/api/query", json={"query": "explain " + unique_suffix()}, headers=headers)
    check("a Claude failure is a 502 without internals",
          r.status_code == 502 and "internal detail" not in r.text)

    main.create_agent = lambda: NS(invoke=lambda state: {"messages": [NS(content=BLOCKS)]})
    r = client.post("/query", json={"query": "what is a noun in english grammar"}, headers=headers)
    check(f"/query works ({r.status_code})", r.status_code == 200)


def test_online_check_uses_claude():
    from src.offline import status_detector
    original = status_detector.socket.create_connection

    def dns_blocked(address, timeout=None):
        if address[1] == 53:
            raise OSError("blocked")
        return contextlib.nullcontext()

    status_detector.socket.create_connection = dns_blocked
    try:
        check("blocked DNS ports do not make the app offline",
              status_detector.StatusDetector.is_online())
    finally:
        status_detector.socket.create_connection = original


def test_daily_limit():
    QuizGenerator.generate_quiz = classmethod(
        lambda cls, **kw: (True, [{"question": "q"}], ""))
    EssayEvaluationService.evaluate_essay = staticmethod(
        lambda **kw: (0.0, "Error", {"error": "boom"}))
    essay = {"student_essay": "e", "question_text": "q", "model_answer": "m", "marking_scheme": "s"}
    original, config.ai_daily_request_limit = config.ai_daily_request_limit, 2
    try:
        headers = auth(new_user())
        quiz = {"subject": "maths", "question_count": 3}
        r = client.post("/quiz/evaluate-essay", json=essay, headers=headers)
        check("a failed essay marking is an error, not a zero", r.status_code == 502)
        codes = [client.post("/quiz/generate", json=quiz, headers=headers).status_code
                 for _ in range(2)]
        check(f"requests over the daily limit are refused {codes}", codes == [200, 429])
        codes = [
            client.post("/quiz/evaluate-essay", json=essay, headers=headers).status_code,
            client.post("/quiz/attempt/start", json=quiz, headers=headers).status_code,
            client.post("/api/query", json={"query": "new " + unique_suffix()}, headers=headers).status_code,
            client.post("/query", json={"query": "explain english grammar verbs"}, headers=headers).status_code,
        ]
        check(f"every Claude endpoint shares the limit {codes}", codes == [429] * 4)
        r = client.post("/quiz/generate", json=quiz, headers=auth(new_user()))
        check("the limit is per user", r.status_code == 200)
    finally:
        config.ai_daily_request_limit = original
    r = client.post("/quiz/evaluate-essay", json={**essay, "student_essay": "x" * 20001}, headers=headers)
    check("oversized essays are refused", r.status_code == 422)


def test_login_lockout():
    name, other = new_user(), new_user()
    codes = [login(name, "wrong").status_code for _ in range(config.max_login_attempts + 1)]
    check(f"repeated failures are blocked {codes}", codes[-1] == 429 and codes[-2] == 401)
    check("the right password is blocked too", login(name).status_code == 429)
    check("other users are unaffected", login(other).status_code == 200)

    from src.database import get_session
    from src.database.models import LoginFailure
    from datetime import datetime, timedelta
    db = get_session()
    db.query(LoginFailure).update({LoginFailure.attempted_at: datetime.utcnow() - timedelta(days=1)})
    db.commit()
    db.close()
    check("the block expires", login(name).status_code == 200)


def test_study_endpoints_see_submitted_quizzes():
    headers = auth(new_user())
    questions = [{"question": f"Q{i}", "options": list("abcd"), "correct_answer": 1}
                 for i in range(10)]
    r = client.post("/quiz/submit", headers=headers, json={
        "subject": "maths", "difficulty": "easy", "topic": "t",
        "questions": questions, "user_answers": [1, 1, 1, 1, 0, 0, 0, 0, -1, None]})
    check("quiz submits", r.status_code == 200 and r.json()["score"] == 40)
    quiz_id = r.json()["quiz_id"]

    def get(path):
        r = client.get(path, headers=headers)
        check(f"GET {path.split('?')[0]} works ({r.status_code})", r.status_code == 200)
        return r.json() if r.status_code == 200 else {}

    check("performance counts the quiz", get("/quiz/performance").get("total_quizzes") == 1)
    # Notifications ask for "Maths" while quizzes are saved as "maths".
    topics = get("/quiz/topic-performance?subject=Maths").get("topics", {})
    check("topic accuracy uses the real question count",
          topics.get("general", {}).get("accuracy") == 40)
    check("weak topic is due", get("/quiz/topics-due-for-review?subject=maths").get("total_due") == 1)
    check("practice plan has a priority", len(get("/quiz/practice-plan?subject=maths").get("priorities", [])) == 1)
    check("study schedule is filled", len(get("/quiz/study-schedule?subject=maths").get("schedule", [])) == 1)
    check("recommended difficulty counts the quiz",
          get("/quiz/recommended-difficulty/maths").get("quizzes_completed") == 1)
    get(f"/quiz/{quiz_id}")


def test_password_change():
    name = new_user()
    here, elsewhere = auth(name), auth(name)

    def change(**body):
        return client.patch("/api/user/profile", json=body, headers=here).status_code

    check("change without the old password is refused", change(password="NewPassword123") == 400)
    check("change with a wrong old password is refused",
          change(password="NewPassword123", current_password="nope") == 400)
    check("a weak new password is refused", change(password="alllowercase", current_password=PASSWORD) == 400)
    check("change with the old password works",
          change(password="NewPassword123", current_password=PASSWORD) == 200)
    check("this device stays signed in",
          client.get("/api/user/profile", headers=here).status_code == 200)
    check("other devices are signed out",
          client.get("/api/user/profile", headers=elsewhere).status_code == 401)
    check("the new password works", login(name, "NewPassword123").status_code == 200)


def test_quiz_generation_does_not_block():
    started = threading.Event()

    def slow(cls, **kwargs):
        started.set()
        time.sleep(1.5)
        return True, [{"question": "q"}], ""

    QuizGenerator.generate_quiz = classmethod(slow)
    # One shared event loop, as on a real server.
    with TestClient(main.app) as shared:
        headers = auth(new_user())
        worker = threading.Thread(target=lambda: shared.post(
            "/quiz/generate", json={"subject": "maths", "question_count": 3}, headers=headers))
        worker.start()
        started.wait(5)
        begin = time.time()
        ok = shared.get("/health").status_code == 200
        elapsed = time.time() - begin
        worker.join()
    check(f"other requests are served meanwhile ({elapsed:.2f}s)", ok and elapsed < 1)


def test_chat_escapes_html():
    page = (Path(main.__file__).parent / "frontend" / "chat_interface.html").read_text(encoding="utf-8")
    check("chat page sends the login token", "AUTH.authFetch('/api/query'" in page)
    if not shutil.which("node"):
        print("SKIP - chat escaping (node not installed)")
        return
    start = page.index("function parseMessageContent")
    source = page[start:page.index("function showTypingIndicator", start)]
    script = source + "\nconsole.log(parseMessageContent('<img src=x onerror=1> **<b>hi</b>** `a<b`'));"
    out = subprocess.run(["node", "-e", script], capture_output=True, text=True, encoding="utf-8").stdout.strip()
    check(f"HTML is escaped and formatting kept: {out}",
          out == "&lt;img src=x onerror=1&gt; <strong>&lt;b&gt;hi&lt;/b&gt;</strong> <code>a&lt;b</code>")


def main_():
    for test in (
        test_claude_requests_and_replies,
        test_tool_replies,
        test_chat_needs_login,
        test_online_check_uses_claude,
        test_daily_limit,
        test_login_lockout,
        test_study_endpoints_see_submitted_quizzes,
        test_password_change,
        test_quiz_generation_does_not_block,
        test_chat_escapes_html,
    ):
        print(f"\n-- {test.__name__}")
        test()
    print(f"\nResult: {passed} passed, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main_())
