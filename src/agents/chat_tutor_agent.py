"""
Chat Tutor Agent - Specialized for answering educational questions.
Focused ONLY on tutoring/chat, not quiz generation.
"""

import logging
from langchain_anthropic import ChatAnthropic
from langchain_core.messages import SystemMessage
import src.config as config
from src.tools.subject_tool import answer_french_question_tool, answer_igcse_questions_tool
from langgraph.prebuilt import create_react_agent

logger = logging.getLogger(__name__)

# Built on first use, not at import. This module was previously constructing a
# ChatOpenAI at module scope, which validated the API key on construction and so
# made `import src.main` fail outright wherever no key was set - that is why CI
# could never import the app, and silently skipped the admin panel's wiring
# tests. Keep it lazy so importing the app stays free of credentials and network
# config, whatever a provider decides to validate in its constructor.
_llm = None


def get_llm() -> ChatAnthropic:
    """Return the shared tutor model, creating it on first use."""
    global _llm
    if _llm is None:
        _llm = ChatAnthropic(
            model=config.claude_model,
            temperature=0,
            max_tokens=4096,
            timeout=60,
            max_retries=2,
        )
    return _llm


# Tools for tutoring (NO quiz tool)
tutoring_tools = [answer_french_question_tool, answer_igcse_questions_tool]

# System prompt for tutoring agent
tutoring_sys_msg = SystemMessage(content="""# IGCSE Chat Tutor Agent

You are an expert educational tutor specializing in IGCSE subjects.

## Your Subjects
- English Language & Literature (grammar, vocabulary, literature, writing)
- Mathematics (algebra, geometry, statistics, trigonometry)
- Double Award Science (biology, chemistry, physics)
- Fine Arts (design, techniques, art history)
- French Language (grammar, vocabulary, conversation)

## Your Instructions

1. **ALWAYS answer educational questions** about these subjects
2. Answer at ANY level - from basic definitions to complex concepts
3. Use the appropriate tool:
   - For French questions → use answer_french_question_tool
   - For English/Maths/Science/Fine Arts → use answer_igcse_questions_tool

4. **Never refuse educational questions** - even if they seem simple or basic

5. Only refuse if the question is about:
   - Illegal activities, violence, or harm
   - Non-educational topics completely unrelated to IGCSE subjects

## Decision Logic

For ANY question:
1. Detect if it's about French → Use French tool
2. Otherwise if it's educational → Use IGCSE questions tool
3. Always respond helpfully

That's it. Just help the student learn.

## Examples of Questions to Answer

✅ "What is a noun?" → Answer with answer_igcse_questions_tool
✅ "How do you conjugate French verbs?" → Answer with answer_french_question_tool
✅ "What is the Pythagorean theorem?" → Answer with answer_igcse_questions_tool
✅ "Explain photosynthesis" → Answer with answer_igcse_questions_tool
✅ "What is the difference between adjectives and adverbs?" → Answer with answer_igcse_questions_tool

Never refuse these kinds of questions. Always use the tools to provide helpful answers.
""")


def create_chat_tutor_agent():
    """
    Create and return the Chat Tutor ReAct agent.

    This agent is specialized for answering educational questions.
    It focuses ONLY on tutoring, not quiz generation.

    Returns:
        Configured ReAct agent for chat tutoring
    """
    try:
        agent = create_react_agent(
            model=get_llm(),
            tools=tutoring_tools,
            prompt=tutoring_sys_msg,
        )
        logger.info("Chat Tutor agent created successfully")
        return agent
    except Exception as e:
        logger.error(f"Error creating chat tutor agent: {str(e)}")
        raise
