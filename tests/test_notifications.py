"""
Notification tests that run without credentials or a network.

scripts/check_email_delivery.py and scripts/check_email_smtp.py check that
Gmail is reachable and that our credentials work. They cannot run in CI: they
need a populated .env, check_email_delivery.py prompts for a recipient with
input(), and both send real mail - which is why they live in scripts/ and are
run by hand after setting up or rotating credentials. That left the
notification code with no automated coverage at all.

These tests replace smtplib.SMTP with a recorder, so messages are built and
inspected but never sent. That covers the part most likely to break - the HTML
assembled by f-string interpolation of names, topics and scores - on every push,
with no credentials and no inbox.

Run: python tests/test_notifications.py
"""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

# Run against a throwaway database, never the development one.
from test_support import use_temp_database, unique_email, unique_username

use_temp_database()

from src.auth import UserService
from src.database import get_session
from src.database.models import NotificationHistory
from src.services import notification_service as ns
from src.services.notification_service import (
    EmailNotificationService,
    NotificationService,
    SMSNotificationService,
)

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


class FakeSMTP:
    """Records what would have been sent instead of opening a connection."""

    instances = []
    raise_on = None  # set to an exception instance to simulate SMTP failure

    def __init__(self, host, port, timeout=None):
        self.host = host
        self.port = port
        self.tls_started = False
        self.login_args = None
        self.sent = []
        self.exited = False
        FakeSMTP.instances.append(self)
        if FakeSMTP.raise_on is not None:
            raise FakeSMTP.raise_on

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.exited = True
        return False

    def starttls(self):
        self.tls_started = True

    def login(self, user, password):
        self.login_args = (user, password)

    def send_message(self, message):
        self.sent.append(message)

    @classmethod
    def reset(cls):
        cls.instances = []
        cls.raise_on = None

    @classmethod
    def last(cls):
        return cls.instances[-1] if cls.instances else None


ns.smtplib.SMTP = FakeSMTP


def html_body(message):
    """Decoded HTML part of a captured multipart message."""
    for part in message.get_payload():
        if part.get_content_type() == "text/html":
            return part.get_payload(decode=True).decode("utf-8")
    raise AssertionError("no text/html part in message")


def email_service():
    return EmailNotificationService(
        "smtp.example.test", 2525, "tutor@example.test", "secret"
    )


def notification_service():
    return NotificationService(
        smtp_host="smtp.example.test",
        smtp_port=2525,
        sender_email="tutor@example.test",
        sender_password="secret",
    )


def capture(fn, *args, **kwargs):
    """Call a send_* method and return (result, captured message)."""
    FakeSMTP.reset()
    result = fn(*args, **kwargs)
    sent = FakeSMTP.last().sent if FakeSMTP.last() else []
    return result, (sent[0] if sent else None)


TOPIC = {"topic": "Trigonometry", "accuracy": 45, "urgency": "HIGH"}


# ---------------------------------------------------------------- transport

def test_send_email_transport():
    svc = email_service()
    result, message = capture(
        svc.send_email, "student@example.test", "Subject line", "<p>Body</p>"
    )
    conn = FakeSMTP.last()

    check("send_email returns True on success", result is True)
    check("connects to the configured host and port",
          (conn.host, conn.port) == ("smtp.example.test", 2525))
    check("starts TLS before sending", conn.tls_started is True)
    check("logs in with the sender credentials",
          conn.login_args == ("tutor@example.test", "secret"))
    check("closes the connection via the context manager", conn.exited is True)
    check("sets the To header", message["To"] == "student@example.test")
    check("sets the From header", message["From"] == "tutor@example.test")
    check("sets the Subject header", message["Subject"] == "Subject line")
    check("html-only mail carries a single part", len(message.get_payload()) == 1)


def test_send_email_text_alternative():
    svc = email_service()
    _, message = capture(
        svc.send_email, "student@example.test", "Subject", "<p>Body</p>", "Body"
    )
    parts = [p.get_content_type() for p in message.get_payload()]

    # RFC 2046: least-preferred alternative first, so plain text precedes HTML.
    check("text fallback produces two alternatives", len(parts) == 2)
    check("plain text part comes before the html part",
          parts == ["text/plain", "text/html"])


def test_send_email_failure_is_contained():
    svc = email_service()
    FakeSMTP.reset()
    FakeSMTP.raise_on = OSError("connection refused")
    try:
        result = svc.send_email("student@example.test", "Subject", "<p>Body</p>")
        raised = False
    except Exception:
        result = None
        raised = True
    FakeSMTP.raise_on = None

    check("an SMTP failure does not propagate", raised is False)
    check("send_email returns False when the send fails", result is False)


# ------------------------------------------------------- due topics reminder

def test_due_topics_subject_and_count():
    svc = email_service()
    topics = [
        {"topic": f"Topic {i}", "accuracy": 40 + i, "urgency": "MEDIUM"}
        for i in range(8)
    ]
    result, message = capture(
        svc.send_due_topics_reminder, "student@example.test", "Ada", topics, "Physics"
    )
    body = html_body(message)

    check("due topics reminder reports success", result is True)
    check("subject line names the subject", "Physics" in message["Subject"])
    check("body states the true total, not the truncated count",
          "<strong>8</strong> topics" in body)
    check("only the top five topics are listed", body.count("Quiz Now") == 5)
    check("the sixth topic is not rendered", "Topic 5" not in body)


def test_due_topics_urgency_colours():
    svc = email_service()
    _, high = capture(
        svc.send_due_topics_reminder, "s@example.test", "Ada",
        [{"topic": "Algebra", "accuracy": 30, "urgency": "HIGH"}], "Maths",
    )
    _, medium = capture(
        svc.send_due_topics_reminder, "s@example.test", "Ada",
        [{"topic": "Algebra", "accuracy": 30, "urgency": "MEDIUM"}], "Maths",
    )

    check("HIGH urgency renders in red", "#DC2626" in html_body(high))
    check("MEDIUM urgency renders in amber", "#EA580C" in html_body(medium))


def test_due_topics_escapes_hostile_input():
    svc = email_service()
    _, message = capture(
        svc.send_due_topics_reminder,
        "student@example.test",
        "<img src=x onerror=alert(1)>",
        [{"topic": "<script>alert(1)</script>", "accuracy": 50, "urgency": "HIGH"}],
        "Maths & Science",
    )
    body = html_body(message)

    check("topic name is escaped, not injected",
          "<script>alert(1)</script>" not in body
          and "&lt;script&gt;alert(1)&lt;/script&gt;" in body)
    check("student name is escaped",
          "<img src=x onerror=alert(1)>" not in body)
    check("subject is escaped in the body", "Maths &amp; Science" in body)
    check("topic name is url-encoded in the quiz link",
          "topic=%3Cscript%3Ealert%281%29%3C%2Fscript%3E" in body)


def test_due_topics_tolerates_missing_accuracy():
    svc = email_service()
    cases = (
        ("None", {"topic": "Algebra", "accuracy": None, "urgency": "HIGH"}),
        ("absent", {"topic": "Algebra", "urgency": "HIGH"}),
        ("non-numeric", {"topic": "Algebra", "accuracy": "n/a", "urgency": "HIGH"}),
    )
    for label, topic in cases:
        try:
            result, message = capture(
                svc.send_due_topics_reminder, "s@example.test", "Ada", [topic], "Maths"
            )
            crashed = None
        except Exception as exc:  # the point of the test is that none escapes
            message, crashed = None, exc

        check(f"accuracy {label} does not crash the send", crashed is None)
        if crashed is None:
            check(f"accuracy {label} renders as 0%", "0%" in html_body(message))


# ------------------------------------------------------- performance summary

def test_performance_summary_rendering():
    svc = notification_service()
    data = {
        "subjects": {
            "Maths & Stats": {"average_score": 80, "quizzes_completed": 5},
            "English": {"average_score": 60, "quizzes_completed": 4},
            "Science": {"average_score": 30, "quizzes_completed": 3},
        },
        "overall_accuracy": 56.7,
        "total_time_minutes": 240,
    }
    result, message = capture(
        svc.send_performance_summary, "student@example.test", "Ada", data
    )
    body = html_body(message)

    check("performance summary reports success", result is True)
    check("subject names are escaped", "Maths &amp; Stats" in body)
    check("a strong score renders green", "#487A33" in body)
    check("a middling score renders amber", "#EA580C" in body)
    check("a weak score renders red", "#DC2626" in body)
    check("overall accuracy is rounded to whole percent", "57%" in body)
    check("total time is included", "240 minutes" in body)


def test_performance_summary_tolerates_missing_scores():
    svc = notification_service()
    data = {
        "subjects": {"Maths": {"average_score": None, "quizzes_completed": 0}},
        "overall_accuracy": None,
    }
    try:
        result, message = capture(
            svc.send_performance_summary, "student@example.test", "Ada", data
        )
        crashed = None
    except Exception as exc:
        message, crashed = None, exc

    check("a None average_score does not crash the summary", crashed is None)
    if crashed is None:
        check("a None score is treated as the weakest band",
              "#DC2626" in html_body(message))


# ------------------------------------------------------------- persistence

def make_user(db):
    name = unique_username("notify")
    ok, err, user = UserService.register_user(
        db, username=name, email=unique_email("notify"),
        password="TestPassword123", full_name="Notify Student",
    )
    assert ok, err
    return user


def test_log_notification():
    db = get_session()
    user = make_user(db)
    svc = notification_service()

    logged = svc.log_notification(
        db, user.id, "email", "student@example.test", 3,
        [{"topic": "Algebra"}, {"topic": "Calculus"}, {"topic": "Vectors"}],
        "sent",
    )
    row = (
        db.query(NotificationHistory)
        .filter(NotificationHistory.user_id == user.id)
        .order_by(NotificationHistory.id.desc())
        .first()
    )

    check("log_notification reports success", logged is True)
    check("a history row is written", row is not None)
    check("the notification type is recorded", row.notification_type == "email")
    check("the recipient is recorded", row.recipient == "student@example.test")
    check("the topic count is recorded", row.topic_count == 3)
    check("topics are stored as a JSON list of names",
          json.loads(row.topics) == ["Algebra", "Calculus", "Vectors"])
    check("a sent notification is timestamped", row.delivery_timestamp is not None)

    svc.log_notification(
        db, user.id, "email", "student@example.test", 1,
        [{"topic": "Algebra"}], "failed",
    )
    failed_row = (
        db.query(NotificationHistory)
        .filter(NotificationHistory.user_id == user.id)
        .order_by(NotificationHistory.id.desc())
        .first()
    )

    check("a failed notification records the failed status",
          failed_row.status == "failed")
    check("a failed notification is not given a delivery timestamp",
          failed_row.delivery_timestamp is None)
    db.close()


# ----------------------------------------------------------- orchestration

def test_send_due_topics_notification():
    db = get_session()
    user = make_user(db)
    svc = notification_service()

    original = ns.NotificationService._get_due_topics
    try:
        ns.NotificationService._get_due_topics = staticmethod(
            lambda db_, user_id, subject: [TOPIC, dict(TOPIC, topic="Vectors")]
        )
        FakeSMTP.reset()
        results = svc.send_due_topics_notification(
            db, user.id, "student@example.test", student_name="Ada", subject="Maths"
        )
        sent = FakeSMTP.last().sent if FakeSMTP.last() else []

        check("email is sent when due topics exist", results["email"] is True)
        check("sms stays off when no phone number is given", results["sms"] is False)
        check("the due topic count is reported", results["due_topics_count"] == 2)
        check("exactly one email is sent", len(sent) == 1)
        check("the send is written to notification history",
              db.query(NotificationHistory)
              .filter(NotificationHistory.user_id == user.id).count() == 1)

        # No due topics: nothing should be sent and nothing logged.
        ns.NotificationService._get_due_topics = staticmethod(
            lambda db_, user_id, subject: []
        )
        FakeSMTP.reset()
        empty = svc.send_due_topics_notification(
            db, user.id, "student@example.test", student_name="Ada", subject="Maths"
        )

        check("no due topics means no email", empty["email"] is False)
        check("no due topics gives a reason", empty.get("reason") == "No due topics")
        check("no due topics means no connection attempt", FakeSMTP.last() is None)
        check("no due topics adds no history row",
              db.query(NotificationHistory)
              .filter(NotificationHistory.user_id == user.id).count() == 1)
    finally:
        ns.NotificationService._get_due_topics = original
        db.close()


# --------------------------------------------------------------------- sms

def test_sms_degrades_without_twilio():
    # Built without __init__ so the test does not depend on whether twilio is
    # installed in this environment.
    sms = SMSNotificationService.__new__(SMSNotificationService)
    sms.enabled = False
    sms.client = None
    sms.from_number = None

    check("send_sms returns False when the service is disabled",
          sms.send_sms("+447700900000", "hello") is False)
    check("an empty due-topics list sends no sms",
          sms.send_due_topics_summary("+447700900000", "Ada", []) is False)

    captured = {}
    sms.enabled = True
    sms.send_sms = lambda to, message: captured.update(to=to, message=message) or True
    sms.send_due_topics_summary("+447700900000", "Ada", [TOPIC])

    check("the sms names the most urgent topic",
          "Trigonometry" in captured.get("message", ""))
    check("the sms includes the urgency", "HIGH" in captured.get("message", ""))


def main():
    print("=" * 62)
    print("NOTIFICATION TESTS (no credentials, no network)")
    print("=" * 62)

    for test in (
        test_send_email_transport,
        test_send_email_text_alternative,
        test_send_email_failure_is_contained,
        test_due_topics_subject_and_count,
        test_due_topics_urgency_colours,
        test_due_topics_escapes_hostile_input,
        test_due_topics_tolerates_missing_accuracy,
        test_performance_summary_rendering,
        test_performance_summary_tolerates_missing_scores,
        test_log_notification,
        test_send_due_topics_notification,
        test_sms_degrades_without_twilio,
    ):
        print(f"\n-- {test.__name__}")
        test()

    print("\n" + "=" * 62)
    print(f"Result: {passed} passed, {failed} failed")
    print("=" * 62)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
