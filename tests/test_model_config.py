"""
The Claude model id is configuration, not a literal.

Four places called Claude with model="claude-opus-4-8" hardcoded, while the
LangChain agents used config.claude_model - so the codebase named two model
versions and changing model meant hunting call sites. These tests pin the
model to config.claude_model everywhere and prove the CLAUDE_MODEL override
reaches each caller.

The Anthropic client is replaced with a recorder, so nothing here makes a
network call or needs a real key.

Run: python tests/test_model_config.py
"""

import importlib
import json
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

# Run against a throwaway database, never the development one.
from test_support import use_temp_database

use_temp_database()

import src.config as config

passed = 0
failed = 0


def check(label, cond):
    global passed, failed
    if cond:
        passed += 1
        print(f"PASS - {label}")
    else:
        failed += 1
        print(f"FAIL - {label}")


class FakeUsage:
    cache_creation_input_tokens = 0
    cache_read_input_tokens = 0
    input_tokens = 10


class FakeBlock:
    def __init__(self, text):
        self.text = text


class FakeResponse:
    def __init__(self, text):
        self.content = [FakeBlock(text)]
        self.usage = FakeUsage()


class FakeMessages:
    def __init__(self, client):
        self._client = client

    def create(self, **kwargs):
        self._client.calls.append(kwargs)
        return FakeResponse(self._client.reply)


class FakeAnthropic:
    """Stands in for anthropic.Anthropic, recording every create() call."""

    def __init__(self, reply="[]", **kwargs):
        self.reply = reply
        self.calls = []
        self.messages = FakeMessages(self)

    def models_used(self):
        return [c.get("model") for c in self.calls]


QUIZ_REPLY = json.dumps([
    {
        "question": f"Question {i}?",
        "options": ["a", "b", "c", "d"],
        "correct_answer": 0,
        "explanation": "because",
        "workings": "steps",
    }
    for i in range(3)
])

ESSAY_REPLY = json.dumps({
    "score": 7, "percentage": 70.0, "strengths": [], "weaknesses": [],
    "feedback": "ok", "improvement_areas": [], "marking_criteria_used": "",
    "rubric_breakdown": {},
})

RUBRIC_REPLY = json.dumps({"question_summary": "s", "total_marks": 10, "criteria": {}})

EXTRACT_REPLY = json.dumps([
    {
        "question_number": 1, "question_text": "Explain osmosis.",
        "command_word": "explain", "topic": "Biology", "marks": 3,
        "question_type": "short_answer",
    }
])


def set_model(value):
    """Point CLAUDE_MODEL at a value and reload config in place."""
    if value is None:
        os.environ.pop("CLAUDE_MODEL", None)
    else:
        os.environ["CLAUDE_MODEL"] = value
    importlib.reload(config)
    return config.claude_model


# ------------------------------------------------------------------ config

def test_config_default_and_override():
    default = set_model(None)
    check("default model is claude-opus-5", default == "claude-opus-5")

    overridden = set_model("claude-sonnet-5")
    check("CLAUDE_MODEL overrides the default", overridden == "claude-sonnet-5")

    set_model(None)
    check("clearing CLAUDE_MODEL restores the default",
          config.claude_model == "claude-opus-5")


# ------------------------------------------------------------- call sites

def run_quiz_generator(fake):
    from src.quiz.quiz_generator import QuizGenerator

    class FakePaperManager:
        def get_context_for_quiz_generation(self, subject):
            return ""

    QuizGenerator._client = fake
    QuizGenerator._edexcel_examples = {}
    QuizGenerator._pearson_questions = {}
    QuizGenerator._paper_manager = FakePaperManager()
    ok, questions, err = QuizGenerator.generate_quiz("maths", "easy", 3)
    return ok, err


def run_essay_service(fake, which):
    from src.services.essay_evaluation_service import EssayEvaluationService

    EssayEvaluationService._client = fake
    if which == "evaluate":
        return EssayEvaluationService.evaluate_essay(
            "an essay", "a question", "model answer", "scheme", 10
        )
    return EssayEvaluationService.generate_essay_rubric("a question", "English", 10)


def run_extractor(fake):
    import anthropic
    from src.papers.question_extractor import PearsonQuestionExtractor

    original = anthropic.Anthropic
    os.environ["ANTHROPIC_API_KEY"] = "sk-ant-dummy-not-a-real-key"
    try:
        anthropic.Anthropic = lambda **kwargs: fake
        return PearsonQuestionExtractor.structure_questions_with_llm(
            "1 Explain osmosis. (3 marks)", "Science", "4BI1"
        )
    finally:
        anthropic.Anthropic = original


def test_call_sites_use_configured_model():
    expected = set_model(None)

    quiz = FakeAnthropic(QUIZ_REPLY)
    ok, err = run_quiz_generator(quiz)
    check("quiz generator produced a quiz", ok is True)
    check("quiz generator calls the configured model",
          quiz.models_used() == [expected])

    evaluate = FakeAnthropic(ESSAY_REPLY)
    score, _, _ = run_essay_service(evaluate, "evaluate")
    check("essay evaluation returned a score", score == 7)
    check("essay evaluation calls the configured model",
          evaluate.models_used() == [expected])

    rubric_client = FakeAnthropic(RUBRIC_REPLY)
    rubric = run_essay_service(rubric_client, "rubric")
    check("rubric generation returned a rubric", "error" not in rubric)
    check("rubric generation calls the configured model",
          rubric_client.models_used() == [expected])

    extractor = FakeAnthropic(EXTRACT_REPLY)
    questions = run_extractor(extractor)
    check("question extractor structured a question", len(questions) == 1)
    check("question extractor calls the configured model",
          extractor.models_used() == [expected])


def test_override_reaches_every_call_site():
    """A CLAUDE_MODEL change must be picked up by all four callers."""
    override = set_model("claude-haiku-4-5")

    quiz = FakeAnthropic(QUIZ_REPLY)
    run_quiz_generator(quiz)
    check("quiz generator honours the override", quiz.models_used() == [override])

    evaluate = FakeAnthropic(ESSAY_REPLY)
    run_essay_service(evaluate, "evaluate")
    check("essay evaluation honours the override",
          evaluate.models_used() == [override])

    rubric_client = FakeAnthropic(RUBRIC_REPLY)
    run_essay_service(rubric_client, "rubric")
    check("rubric generation honours the override",
          rubric_client.models_used() == [override])

    extractor = FakeAnthropic(EXTRACT_REPLY)
    run_extractor(extractor)
    check("question extractor honours the override",
          extractor.models_used() == [override])

    set_model(None)


def test_agents_use_configured_model():
    """The LangChain agents build their model from the same setting."""
    expected = set_model(None)
    os.environ["ANTHROPIC_API_KEY"] = "sk-ant-dummy-not-a-real-key"

    import src.agents.chat_tutor_agent as chat_agent
    import src.agents.quiz_agent as quiz_agent

    # Clear the cached instances so they are rebuilt against current config.
    chat_agent._llm = None
    quiz_agent._llm = None

    check("chat tutor agent uses the configured model",
          chat_agent.get_llm().model == expected)
    check("quiz agent uses the configured model",
          quiz_agent.get_llm().model == expected)

    chat_agent._llm = None
    quiz_agent._llm = None


# ------------------------------------------------------------------ static

def test_no_hardcoded_model_ids():
    """config.py is the only place a Claude model id may be written out."""
    root = Path(__file__).parent.parent / "src"
    pattern = re.compile(r"""["']claude-[a-z0-9.\-]+["']""")
    offenders = []

    for path in sorted(root.rglob("*.py")):
        if ".tmp" in path.name:
            continue
        for num, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if pattern.search(line):
                rel = path.relative_to(root.parent).as_posix()
                if rel == "src/config.py":
                    continue
                offenders.append(f"{rel}:{num}")

    check("no module outside config.py hardcodes a Claude model id"
          + (f" (found: {', '.join(offenders)})" if offenders else ""),
          offenders == [])


def main():
    print("=" * 62)
    print("MODEL CONFIGURATION TESTS (no network, no real key)")
    print("=" * 62)

    for test in (
        test_config_default_and_override,
        test_call_sites_use_configured_model,
        test_override_reaches_every_call_site,
        test_agents_use_configured_model,
        test_no_hardcoded_model_ids,
    ):
        print(f"\n-- {test.__name__}")
        test()

    print("\n" + "=" * 62)
    print(f"Result: {passed} passed, {failed} failed")
    print("=" * 62)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
