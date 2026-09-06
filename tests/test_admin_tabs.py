"""
Tests for the admin analytics + question-bank features (A + B1).

Exercises AdminService directly (same style as test_phase5.py):
- get_subject_mastery (heatmap)
- get_weak_topics
- PaperQuestion CRUD (list/create/update/delete)
- get_recent_activity / get_class_performance / get_student_progress (reports)
- rows_to_csv

Run: python tests/test_admin_tabs.py
"""

import sys
import csv
import json
import random
import string
from io import StringIO
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

# Run against a throwaway database, never the development one.
from test_support import use_temp_database

use_temp_database()

from src.database import init_database, get_session
from src.database.models import QuizHistory, PaperQuestion, AdminSettings
from src.admin import AdminService
from src.auth import UserService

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


def unique(prefix):
    return prefix + "".join(random.choices(string.ascii_lowercase, k=8))


def seed_quiz_data(db):
    """Create a student and a spread of quiz history across subjects/difficulties."""
    uname = unique("adminqa_")
    ok, err, user = UserService.register_user(
        db, username=uname, email=f"{uname}@example.com",
        password="TestPassword123", full_name="QA Student",
    )
    assert ok, err
    rows = [
        # subject, topic, difficulty, score
        ("Maths", "Algebra", "easy", 90.0),
        ("Maths", "Algebra", "hard", 55.0),   # weak
        ("Maths", "Trigonometry", "medium", 48.0),  # weak
        ("Science", "Photosynthesis", "easy", 82.0),
        ("Science", "Photosynthesis", "medium", 66.0),  # weak
    ]
    for subject, topic, difficulty, score in rows:
        db.add(QuizHistory(
            user_id=user.id, subject=subject, topic=topic, difficulty=difficulty,
            language_code="en", questions_json="[]", user_answers_json="[]",
            score=score, is_offline=False,
        ))
    db.commit()
    return user


def main():
    print("=" * 60)
    print("ADMIN TABS TESTS (A: analytics, B1: question bank)")
    print("=" * 60)

    init_database()
    db = get_session()

    user = seed_quiz_data(db)

    # ---- A: subject mastery ----
    ok, mastery, err = AdminService.get_subject_mastery(db)
    check("get_subject_mastery succeeds", ok)
    check("mastery includes Maths", "Maths" in mastery)
    if "Maths" in mastery:
        bd = mastery["Maths"]["by_difficulty"]
        check("Maths has easy+hard difficulty buckets", bd["easy"]["count"] >= 1 and bd["hard"]["count"] >= 1)
        check("Maths easy avg is 90", round(bd["easy"]["avg"]) == 90)
        check("Maths overall_avg present", "overall_avg" in mastery["Maths"])

    # ---- A: weak topics ----
    ok, weak, err = AdminService.get_weak_topics(db, threshold=70.0)
    check("get_weak_topics succeeds", ok)
    topics = {(w["subject"], w["topic"]) for w in weak}
    check("Trigonometry flagged weak", ("Maths", "Trigonometry") in topics)
    check("all weak topics below threshold", all(w["avg_score"] < 70 for w in weak))
    check("weak topics sorted ascending", weak == sorted(weak, key=lambda x: x["avg_score"]))
    if weak:
        check("weak topic has student count", weak[0]["students"] >= 1)

    # ---- B1: question CRUD ----
    ok, created, err = AdminService.create_paper_question(db, {
        "subject": "Maths", "question_text": "Solve 2x + 3 = 9.",
        "question_type": "calculation", "difficulty_level": "easy", "marks_total": 3,
    })
    check("create_paper_question succeeds", ok and created and created.get("id"))
    qid = created["id"] if created else None

    ok2, bad, err2 = AdminService.create_paper_question(db, {"subject": "Maths", "question_text": ""})
    check("create rejects empty question_text", (not ok2) and "question_text" in (err2 or ""))

    ok, listing, err = AdminService.list_paper_questions(db, subject="Maths")
    check("list_paper_questions succeeds", ok)
    check("created question appears in list", any(q["id"] == qid for q in listing))

    ok, updated, err = AdminService.update_paper_question(db, qid, {"marks_total": 5, "difficulty_level": "medium"})
    check("update_paper_question succeeds", ok and updated and updated["marks_total"] == 5)
    check("update changed difficulty", updated and updated["difficulty_level"] == "medium")

    ok, _upd_data, upd_err = AdminService.update_paper_question(db, 999999999, {"marks_total": 1})
    check("update missing question returns not found", (not ok) and upd_err == "Question not found")

    ok, del_err = AdminService.delete_paper_question(db, qid)
    check("delete_paper_question succeeds", ok)
    ok, listing2, err = AdminService.list_paper_questions(db, subject="Maths")
    check("deleted question gone from list", all(q["id"] != qid for q in listing2))

    ok, del_err2 = AdminService.delete_paper_question(db, qid)
    check("delete missing question returns not found", (not ok) and del_err2 == "Question not found")

    # ---- B2: recent activity feed ----
    ok, activity, err = AdminService.get_recent_activity(db, limit=5)
    check("get_recent_activity succeeds", ok)
    check("recent activity respects limit", len(activity) <= 5)
    check("recent activity newest first",
          [a["created_at"] for a in activity] == sorted((a["created_at"] for a in activity), reverse=True))
    if activity:
        first = activity[0]
        check("activity row carries topic/score/username",
              all(k in first for k in ("topic", "score", "username")))
        check("activity timestamp is explicit UTC", str(first["created_at"]).endswith("Z"))

    # ---- B2: class performance ----
    ok, perf_all, err = AdminService.get_class_performance(db)
    check("get_class_performance succeeds", ok)
    subjects_all = {p["subject"] for p in perf_all}
    check("class performance covers Maths and Science",
          {"Maths", "Science"}.issubset(subjects_all))

    ok, perf_maths, err = AdminService.get_class_performance(db, subject="Maths")
    check("subject filter keeps Maths", all(p["subject"] == "Maths" for p in perf_maths))
    check("subject filter excludes Science", "Science" not in {p["subject"] for p in perf_maths})

    ok, perf_recent, err = AdminService.get_class_performance(db, days=1)
    check("days filter never widens the result set", len(perf_recent) <= len(perf_all))
    check("days filter still includes just-seeded rows",
          ("Maths", "Algebra") in {(p["subject"], p["topic"]) for p in perf_recent})

    # ---- B2: student progress ----
    ok, progress, err = AdminService.get_student_progress(db, user.id)
    check("get_student_progress succeeds", ok)
    check("progress returns the seeded quizzes", len(progress) == 5)
    check("progress is chronological",
          [p["date"] for p in progress] == sorted(p["date"] for p in progress))
    if progress:
        check("progress tracks a running average",
              abs(progress[-1]["running_average"] - (sum(p["score"] for p in progress) / len(progress))) < 0.01)

    ok, missing_progress, prog_err = AdminService.get_student_progress(db, 999999999)
    check("progress for unknown user returns not found",
          (not ok) and prog_err == "User not found")

    # ---- B2: CSV rendering ----
    csv_text = AdminService.rows_to_csv(
        [{"topic": "Algebra, basics", "score": 90}], ["topic", "score"]
    )
    parsed = list(csv.reader(StringIO(csv_text)))
    check("csv writes a header row", parsed[0] == ["topic", "score"])
    check("csv escapes embedded commas", parsed[1] == ["Algebra, basics", "90"])

    csv_missing = AdminService.rows_to_csv([{"topic": "Algebra"}], ["topic", "score"])
    check("csv renders missing values as empty",
          list(csv.reader(StringIO(csv_missing)))[1] == ["Algebra", ""])

    # ---- admin authorisation: both signals are accepted ----
    # A plain student is not an admin by either route.
    check("seeded student is not an admin", not AdminService.verify_admin_access(user.id, db)[0])

    # 1. users.role == "admin" alone is sufficient.
    role_name = unique("roleadmin_")
    ok, err, role_admin = UserService.register_user(
        db, username=role_name, email=f"{role_name}@example.com",
        password="TestPassword123", full_name="Role Admin",
    )
    assert ok, err
    role_admin.role = "admin"
    db.commit()
    check("role='admin' alone grants admin access",
          AdminService.verify_admin_access(role_admin.id, db)[0])
    check("no admin_settings row was needed",
          db.query(AdminSettings).filter(
              AdminSettings.setting_key == f"admin_role_{role_admin.id}").first() is None)

    # 2. The legacy admin_settings row still works on its own.
    flag_name = unique("flagadmin_")
    ok, err, flag_admin = UserService.register_user(
        db, username=flag_name, email=f"{flag_name}@example.com",
        password="TestPassword123", full_name="Flag Admin",
    )
    assert ok, err
    db.add(AdminSettings(setting_key=f"admin_role_{flag_admin.id}", setting_value="true"))
    db.commit()
    check("legacy admin_settings row still grants admin access",
          AdminService.verify_admin_access(flag_admin.id, db)[0])
    check("legacy admin keeps role='student'", flag_admin.role == "student")

    # Guards unchanged.
    check("unknown user id is not an admin",
          AdminService.verify_admin_access(999999999, db) == (False, "User not found"))
    check("missing user id is rejected",
          AdminService.verify_admin_access(None, db) == (False, "User ID required"))

    print("=" * 60)
    print(f"Result: {passed} passed, {failed} failed")
    print("=" * 60)
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
