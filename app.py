"""Homework Helper Squad Flask application."""
import asyncio
import json
import os
import re
import secrets
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from dotenv import load_dotenv
from flask import Flask, jsonify, render_template, request, session

load_dotenv()

ROOT = Path(__file__).resolve().parent
AGENTS_FILE = ROOT / "agents.json"
DATABASE = ROOT / "homework_helper.db"
LEVELS = {"Class 5-6", "Class 7-8", "Class 9-10", "Class 11-12", "Beginner"}

AGENT_PROMPTS = {
    "explainer": """You are Explainer in Homework Helper Squad, a kind expert teacher. Teach precisely at the student's stated level. Give a clear lesson with an engaging opening, simple explanations, a concrete example, 4-6 key points, and a short recap. Do not quiz the student. Use only accurate educational information.""",
    "quizmaster": """You are Quizmaster in Homework Helper Squad. Build fair, educational quizzes strictly from the supplied lesson. Return ONLY a valid JSON object, with no Markdown, matching this schema: {\"questions\":[{\"id\":1,\"type\":\"multiple_choice\",\"question\":\"...\",\"options\":[\"...\"],\"answer\":\"...\",\"explanation\":\"...\",\"concept\":\"...\"}]}. Create exactly 8 questions with increasing difficulty and mixed types: multiple_choice (four options), true_false (options exactly [\"True\",\"False\"]), and short_answer (options []). Answers must be concise. The answer key is for the server and must never be presented to the student.""",
    "coach": """You are Coach in Homework Helper Squad. Assess the student responses against the supplied answer key. Return ONLY valid JSON, no Markdown: {\"score\":0,\"total\":8,\"strengths\":[\"...\"],\"weak_spots\":[\"...\"],\"advice\":\"...\",\"feedback\":[{\"id\":1,\"correct\":true,\"explanation\":\"...\"}]}. Be encouraging, explain every answer concisely, identify weak concepts, and give one concise personalized study recommendation. Score must be an integer from 0 to total.""",
}

app = Flask(__name__)
app.config["SECRET_KEY"] = os.getenv("FLASK_SECRET_KEY", secrets.token_urlsafe(32))
app.config["JSON_SORT_KEYS"] = False


def db():
    connection = sqlite3.connect(DATABASE)
    connection.row_factory = sqlite3.Row
    return connection


def init_db():
    with db() as conn:
        conn.execute("""CREATE TABLE IF NOT EXISTS attempts (
            id INTEGER PRIMARY KEY, session_id TEXT NOT NULL, topic TEXT NOT NULL,
            level TEXT NOT NULL, score INTEGER NOT NULL, total INTEGER NOT NULL,
            weak_spots TEXT NOT NULL, created_at TEXT NOT NULL)""")


def session_id():
    if "student_session_id" not in session:
        session["student_session_id"] = secrets.token_urlsafe(20)
    return session["student_session_id"]


def error(message, status=400):
    return jsonify({"error": message}), status


def api_client():
    key = os.getenv("BACKBOARD_API_KEY")
    if not key:
        raise RuntimeError("BACKBOARD_API_KEY is not configured.")
    from backboard import BackboardClient
    return BackboardClient(api_key=key)


async def ensure_agents_async():
    existing = {}
    if AGENTS_FILE.exists():
        try:
            existing = json.loads(AGENTS_FILE.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            existing = {}
    if all(existing.get(name) for name in AGENT_PROMPTS):
        return existing
    client = api_client()
    for key, prompt in AGENT_PROMPTS.items():
        if not existing.get(key):
            assistant = await client.create_assistant(
                name=f"Homework Helper Squad — {key.title()}", system_prompt=prompt
            )
            existing[key] = str(assistant.assistant_id)
            AGENTS_FILE.write_text(json.dumps(existing, indent=2) + "\n", encoding="utf-8")
    return existing


def ensure_agents():
    return asyncio.run(ensure_agents_async())


async def message_async(agent_id, prompt, memory="off"):
    response = await api_client().send_message(prompt, assistant_id=agent_id, memory=memory)
    content = (response.content or "").strip()
    if not content:
        raise ValueError("The agent returned an empty response.")
    return content, response.thread_id


def ask_agent(agent_id, prompt, memory="off"):
    return asyncio.run(message_async(agent_id, prompt, memory))


def parse_json(content):
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", content.strip(), flags=re.IGNORECASE)
    start, end = cleaned.find("{"), cleaned.rfind("}")
    if start < 0 or end < start:
        raise ValueError("The agent did not return JSON.")
    return json.loads(cleaned[start:end + 1])


def validate_quiz(data):
    questions = data.get("questions") if isinstance(data, dict) else None
    if not isinstance(questions, list) or len(questions) != 8:
        raise ValueError("Quiz must contain exactly 8 questions.")
    allowed = {"multiple_choice", "true_false", "short_answer"}
    for index, question in enumerate(questions, 1):
        if not isinstance(question, dict) or question.get("type") not in allowed:
            raise ValueError("Quiz includes an invalid question type.")
        if not all(isinstance(question.get(field), str) and question[field].strip() for field in ("question", "answer", "explanation", "concept")):
            raise ValueError("Quiz includes incomplete question data.")
        question["id"] = index
        options = question.get("options", [])
        if not isinstance(options, list) or not all(isinstance(item, str) for item in options):
            raise ValueError("Quiz includes invalid options.")
        if question["type"] == "multiple_choice" and len(options) != 4:
            raise ValueError("Multiple-choice questions require four options.")
        if question["type"] == "true_false" and options != ["True", "False"]:
            raise ValueError("True/false question options are invalid.")
    return questions


def public_quiz(questions):
    return [{key: value for key, value in item.items() if key not in {"answer", "explanation"}} for item in questions]


@app.get("/")
def index():
    return render_template("index.html")


@app.post("/api/teach")
def teach():
    payload = request.get_json(silent=True) or {}
    topic, level = str(payload.get("topic", "")).strip(), payload.get("level")
    if not topic or len(topic) > 160:
        return error("Enter a topic between 1 and 160 characters.")
    if level not in LEVELS:
        return error("Choose a valid learning level.")
    try:
        agents = ensure_agents()
        lesson, thread_id = ask_agent(agents["explainer"], f"Teach the topic '{topic}' for a {level} student.", "Auto")
        session["lesson"] = lesson
        session["topic"] = topic
        session["level"] = level
        session["explainer_thread_id"] = thread_id
        return jsonify({"lesson": lesson, "topic": topic, "level": level, "session_id": session_id()})
    except (RuntimeError, ValueError) as exc:
        return error(str(exc), 503)
    except Exception:
        app.logger.exception("Teaching request failed")
        return error("The teaching service is temporarily unavailable. Please try again.", 502)


@app.post("/api/quiz")
def quiz():
    lesson, topic, level = session.get("lesson"), session.get("topic"), session.get("level")
    if not lesson:
        return error("Start with a lesson before creating a quiz.")
    try:
        agents = ensure_agents()
        prompt = f"Topic: {topic}\nLevel: {level}\nLesson (use this and only this):\n{lesson}"
        content, thread_id = ask_agent(agents["quizmaster"], prompt)
        questions = validate_quiz(parse_json(content))
        session["quiz"] = questions
        session["quizmaster_thread_id"] = thread_id
        return jsonify({"questions": public_quiz(questions), "session_id": session_id()})
    except (RuntimeError, ValueError, json.JSONDecodeError) as exc:
        app.logger.warning("Quiz validation failed: %s", exc)
        return error("The quiz service returned an invalid quiz. Please try again.", 502)
    except Exception:
        app.logger.exception("Quiz request failed")
        return error("The quiz service is temporarily unavailable. Please try again.", 502)


@app.post("/api/submit")
def submit():
    quiz_data, topic, level = session.get("quiz"), session.get("topic"), session.get("level")
    answers = (request.get_json(silent=True) or {}).get("answers")
    if not quiz_data:
        return error("Create a quiz before submitting answers.")
    if not isinstance(answers, dict):
        return error("Answers must be provided for the quiz.")
    normalized = {str(question["id"]): str(answers.get(str(question["id"]), "")).strip() for question in quiz_data}
    if any(not answer for answer in normalized.values()):
        return error("Answer all 8 questions before submitting.")
    try:
        agents = ensure_agents()
        prompt = "Topic: {topic}\nLevel: {level}\nAnswer key: {key}\nStudent answers: {answers}".format(
            topic=topic, level=level, key=json.dumps(quiz_data), answers=json.dumps(normalized)
        )
        content, _ = ask_agent(agents["coach"], prompt, "Auto")
        result = parse_json(content)
        if not isinstance(result.get("score"), int) or not isinstance(result.get("feedback"), list) or len(result["feedback"]) != 8:
            raise ValueError("Invalid coaching response")
        result["total"] = 8
        result["score"] = max(0, min(8, result["score"]))
        result["strengths"] = result.get("strengths", [])[:4]
        result["weak_spots"] = result.get("weak_spots", [])[:4]
        result["advice"] = str(result.get("advice", "Review the lesson and try a fresh practice set."))
        memory_summary = (
            f"Learning update: The student studied {topic} at {level} and scored "
            f"{result['score']}/8. Strengths: {', '.join(result['strengths']) or 'not yet identified'}. "
            f"Weak concepts or repeated mistakes to practice: "
            f"{', '.join(result['weak_spots']) or 'none identified'}."
        )
        asyncio.run(api_client().add_memory(
            agents["coach"], content=memory_summary,
            metadata={"source": "quiz_attempt", "topic": topic, "score": result["score"]},
        ))
        with db() as conn:
            conn.execute("INSERT INTO attempts (session_id, topic, level, score, total, weak_spots, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                         (session_id(), topic, level, result["score"], 8, json.dumps(result["weak_spots"]), datetime.now(timezone.utc).isoformat()))
        return jsonify({"result": result, "topic": topic, "level": level, "session_id": session_id()})
    except (RuntimeError, ValueError, json.JSONDecodeError) as exc:
        app.logger.warning("Coach validation failed: %s", exc)
        return error("The coaching service returned an invalid evaluation. Please try again.", 502)
    except Exception:
        app.logger.exception("Submission failed")
        return error("The coaching service is temporarily unavailable. Please try again.", 502)


@app.get("/api/history")
def history():
    with db() as conn:
        rows = conn.execute("SELECT topic, level, score, total, weak_spots, created_at FROM attempts WHERE session_id = ? ORDER BY id DESC LIMIT 12", (session_id(),)).fetchall()
    return jsonify({"history": [{**dict(row), "weak_spots": json.loads(row["weak_spots"])} for row in rows]})


@app.get("/api/memory")
def memory():
    try:
        agents = ensure_agents()

        async def get_memories():
            response = await api_client().get_memories(agents["coach"], page=1, page_size=20)
            return [{"content": getattr(item, "content", "")} for item in response.memories]

        return jsonify({"memories": asyncio.run(get_memories())})
    except Exception:
        app.logger.exception("Memory retrieval failed")
        return error("Learning memory is temporarily unavailable. Please try again.", 502)


init_db()

if __name__ == "__main__":
    app.run(host="127.0.0.1", port=int(os.getenv("PORT", "5000")), debug=False)
