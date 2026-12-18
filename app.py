import argparse
import hashlib
import json
import re
import threading
import webbrowser
from bisect import bisect_right
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent
QUESTION_RE = re.compile(
    r"(?m)^[ \t]*(\d{2}\.\d+\.\d+\.\d{3})[ \t]+([^\s]+)[ \t]*"
)
IGNORED_LINES = (
    "Перечень тестовых заданий",
    "Вахтенный механик морского судна",
    "Механик судов с главной двигательной установкой",
)
EXAM_QUESTION_COUNT = 40
EXAM_PASS_PERCENT = 90.0
TOPICS = {
    "seu": "Судовые энергетические установки (СЭУ) на уровне эксплуатации",
    "electrical": "Электрооборудование, электронная аппаратура и системы управления",
    "maintenance": "Техническое обслуживание и ремонт (ТОиР) на уровне эксплуатации",
    "operations": "Управление операциями судна и забота о людях на борту",
}
CHAPTER_TOPICS = {
    "1": "operations",
    "2": "operations",
    "3": "operations",
    "4": "operations",
    "6": "operations",
    "7": "seu",
    "8": "seu",
    "9": "seu",
    "10": "seu",
    "12": "seu",
    "14": "electrical",
    "15": "electrical",
    "16": "electrical",
    "18": "maintenance",
    "19": "maintenance",
    "20": "operations",
}
QUESTION_TOPIC_OVERRIDES = {
    # Keep the English-language block with СЭУ-level terminology and communication.
    "02.12.1.001": "seu",
    "02.12.1.002": "seu",
    "02.12.1.003": "seu",
}


def clean_prompt(text):
    text = re.sub(r"-[ \t]*(?:\n[ \t]*)+", "-", text)
    text = re.sub(r"<[^>]+>", " ", text)
    lines = []
    for line in text.splitlines():
        line = line.strip()
        if not line or any(marker in line for marker in IGNORED_LINES):
            continue
        if line.startswith("Страница "):
            continue
        lines.append(line)
    return re.sub(r"\s+", " ", " ".join(lines)).strip()


def extract_question_blocks(page_texts, note_manifest):
    page_starts = []
    offset = 0
    for text in page_texts:
        page_starts.append(offset)
        offset += len(text) + 1

    full_text = "\n".join(page_texts)
    matches = list(QUESTION_RE.finditer(full_text))
    questions = []

    for index, match in enumerate(matches):
        end = matches[index + 1].start() if index + 1 < len(matches) else len(full_text)
        prompt = clean_prompt(full_text[match.end():end])
        note = note_manifest.get(match.group(1), {})
        note_text = re.sub(r"\s+", " ", note.get("text", "")).strip()
        if note_text:
            normalized_prompt = re.sub(r"\s+", " ", prompt)
            note_position = normalized_prompt.find(note_text)
            if note_position > 0:
                prompt = normalized_prompt[:note_position].strip()

        questions.append(
            {
                "id": match.group(1),
                "competency": match.group(2),
                "prompt": prompt,
                "page": bisect_right(page_starts, match.start()),
                "notes": {
                    "text": note.get("text", ""),
                    "images": note.get("images", []),
                    "options": note.get("options", []),
                    "option_instruction": note.get("option_instruction", ""),
                },
            }
        )

    return questions


def get_question_topic(question_id):
    if question_id in QUESTION_TOPIC_OVERRIDES:
        topic_id = QUESTION_TOPIC_OVERRIDES[question_id]
    else:
        match = re.fullmatch(r"\d{2}\.(\d+)\.\d+\.\d{3}", question_id)
        if not match:
            raise ValueError(f"Invalid question ID for topic assignment: {question_id}")
        topic_id = CHAPTER_TOPICS.get(match.group(1))
    if topic_id not in TOPICS:
        raise ValueError(f"No topic assigned to question {question_id}.")
    return {"id": topic_id, "label": TOPICS[topic_id]}


def grade_exam(responses, topic_id, questions_by_id, answers, stopped=False):
    if topic_id not in TOPICS:
        raise ValueError("Выберите допустимую тему экзамена.")
    if not isinstance(responses, list):
        raise ValueError("Некорректные ответы экзамена.")
    if not stopped and len(responses) != EXAM_QUESTION_COUNT:
        raise ValueError(f"Для экзамена необходимо ответить на {EXAM_QUESTION_COUNT} вопросов.")

    seen_question_ids = set()
    mistakes = []
    correct_count = 0
    for response in responses:
        if not isinstance(response, dict):
            raise ValueError("Некорректный ответ в результатах экзамена.")
        question_id = response.get("question_id")
        selected = response.get("selected_options")
        if (
            not isinstance(question_id, str)
            or not isinstance(selected, list)
            or not selected
            or any(not isinstance(option_id, str) for option_id in selected)
            or len(selected) != len(set(selected))
        ):
            raise ValueError("Некорректный ответ в результатах экзамена.")
        if question_id in seen_question_ids:
            raise ValueError("В экзамене обнаружен повторяющийся вопрос.")
        seen_question_ids.add(question_id)

        question = questions_by_id.get(question_id)
        answer = answers.get(question_id)
        if question is None or answer is None:
            raise ValueError(f"Нет проверенного ответа для вопроса {question_id}.")
        if get_question_topic(question_id)["id"] != topic_id:
            raise ValueError("Все вопросы экзамена должны относиться к выбранной теме.")

        options_by_id = {option["id"]: option for option in answer["options"]}
        if any(option_id not in options_by_id for option_id in selected):
            raise ValueError(f"Неизвестный вариант ответа для вопроса {question_id}.")
        if not answer["multiple"] and len(selected) != 1:
            raise ValueError(f"Для вопроса {question_id} нужно выбрать один вариант.")

        correct_ids = set(answer["correct_options"])
        if set(selected) == correct_ids:
            correct_count += 1
            continue
        prompt = answer.get("prompt_override", question["prompt"])
        mistakes.append(
            {
                "question_id": question_id,
                "prompt": prompt,
                "selected_options": [
                    {
                        "id": option_id,
                        "text": options_by_id[option_id]["text"],
                        "correct": option_id in correct_ids,
                    }
                    for option_id in selected
                ],
                "correct_options": [
                    option
                    for option in answer["options"]
                    if option["id"] in correct_ids
                ],
            }
        )

    result_total = len(responses)
    percent = round(correct_count * 100 / result_total, 1) if result_total else 0.0
    return {
        "topic": TOPICS[topic_id],
        "correct_count": correct_count,
        "total": result_total,
        "percent": percent,
        "passed": not stopped and percent >= EXAM_PASS_PERCENT,
        "stopped": stopped,
        "pass_percent": EXAM_PASS_PERCENT,
        "mistakes": mistakes,
    }


def file_sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as file:
        for chunk in iter(lambda: file.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def load_note_manifest(pdf_path):
    path = ROOT / "notes.json"
    if not path.is_file():
        raise ValueError("notes.json is missing.")
    with path.open(encoding="utf-8") as file:
        document = json.load(file)
    if document.get("source_sha256") != file_sha256(pdf_path):
        raise ValueError("notes.json does not match the selected source PDF.")
    if not isinstance(document.get("notes"), dict):
        raise ValueError("notes.json must contain a 'notes' object.")
    return document["notes"]


def extract_questions(pdf_path, note_manifest):
    from pypdf import PdfReader

    reader = PdfReader(str(pdf_path))
    page_texts = [page.extract_text() or "" for page in reader.pages]
    questions = extract_question_blocks(page_texts, note_manifest)
    return reader, questions


def load_question_bank():
    path = ROOT / "questions.json"
    if not path.is_file():
        raise FileNotFoundError(
            "questions.json is missing. Build the local question bank from an "
            "authorized source PDF before starting the app."
        )
    with path.open(encoding="utf-8") as file:
        questions = json.load(file)
    if not isinstance(questions, list) or not questions:
        raise ValueError("questions.json must contain a non-empty question list.")

    question_ids = set()
    for question in questions:
        if not isinstance(question, dict):
            raise ValueError("Each question in questions.json must be an object.")
        question_id = question.get("id")
        if not isinstance(question_id, str) or not re.fullmatch(
            r"\d{2}\.\d+\.\d+\.\d{3}", question_id
        ):
            raise ValueError("Each question must have a valid ID.")
        if question_id in question_ids:
            raise ValueError(f"Duplicate question ID in questions.json: {question_id}")
        question_ids.add(question_id)
        if (
            not isinstance(question.get("competency"), str)
            or not question["competency"].strip()
            or not isinstance(question.get("prompt"), str)
            or not question["prompt"].strip()
        ):
            raise ValueError(f"Question {question_id} needs competency and prompt text.")
        if not isinstance(question.get("notes"), dict):
            raise ValueError(f"Question {question_id} needs a notes object.")

    return questions


def load_answer_key(questions_by_id):
    path = ROOT / "answers.json"
    if not path.exists():
        return {}
    with path.open(encoding="utf-8") as file:
        document = json.load(file)
    if not isinstance(document, dict) or not isinstance(document.get("answers"), dict):
        raise ValueError("answers.json must contain an 'answers' object.")

    answers = {}
    for question_id, entry in document["answers"].items():
        if not isinstance(entry, dict):
            raise ValueError(f"Answer entry for {question_id} must be an object.")
        if entry.get("verified") is not True:
            continue
        if entry.get("options_from_notes") is True:
            question = questions_by_id.get(question_id)
            note_options = question["notes"].get("options", []) if question else []
            options = [
                {"id": f"o{index + 1}", "text": text}
                for index, text in enumerate(note_options)
            ]
        else:
            options = entry.get("options")
        if not isinstance(options, list) or len(options) < 2:
            raise ValueError(f"Verified answer for {question_id} needs at least two options.")
        option_ids = [
            option.get("id")
            for option in options
            if isinstance(option, dict)
            and isinstance(option.get("id"), str)
            and isinstance(option.get("text"), str)
            and option["text"].strip()
        ]
        if len(option_ids) != len(options) or len(set(option_ids)) != len(option_ids):
            raise ValueError(f"Invalid or duplicate options for {question_id}.")
        correct_options = entry.get("correct_options")
        if (
            not isinstance(correct_options, list)
            or not correct_options
            or len(set(correct_options)) != len(correct_options)
            or any(option_id not in option_ids for option_id in correct_options)
        ):
            raise ValueError(f"Invalid correct options for {question_id}.")
        if not isinstance(entry.get("multiple"), bool):
            raise ValueError(f"Answer type for {question_id} must define 'multiple'.")
        if len(correct_options) > 1 and not entry["multiple"]:
            raise ValueError(f"Multiple correct options for {question_id} need multiple selection.")
        sources = entry.get("sources")
        if not isinstance(sources, list) or not sources:
            raise ValueError(f"Verified answer for {question_id} has no sources.")
        for source in sources:
            if (
                not isinstance(source, dict)
                or not isinstance(source.get("title"), str)
                or not source["title"].strip()
            ):
                raise ValueError(f"Invalid source for {question_id}.")
            source_url = source.get("url")
            source_reference = source.get("reference")
            source_quote = source.get("quote")
            if source_url is not None and (
                not isinstance(source_url, str)
                or not source_url.startswith(("https://", "http://"))
            ):
                raise ValueError(f"Invalid source URL for {question_id}.")
            if source_reference is not None and (
                not isinstance(source_reference, str) or not source_reference.strip()
            ):
                raise ValueError(f"Invalid source reference for {question_id}.")
            if source_quote is not None and (
                not isinstance(source_quote, str) or not source_quote.strip()
            ):
                raise ValueError(f"Invalid source quote for {question_id}.")
            if source_url is None and source_reference is None:
                raise ValueError(
                    f"Source for {question_id} needs a URL or a book reference."
                )
        if not isinstance(entry.get("explanation"), str) or not entry["explanation"].strip():
            raise ValueError(f"Verified answer for {question_id} needs an explanation.")
        prompt_override = entry.get("prompt_override")
        if prompt_override is not None and (
            not isinstance(prompt_override, str) or not prompt_override.strip()
        ):
            raise ValueError(f"Invalid prompt override for {question_id}.")
        answers[question_id] = {**entry, "options": options}
    return answers


def make_handler(questions, fingerprint):
    questions_by_id = {question["id"]: question for question in questions}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            route = urlparse(self.path).path
            if route == "/":
                self.serve_file(ROOT / "index.html", "text/html; charset=utf-8")
            elif route == "/api/questions":
                try:
                    answers = load_answer_key(questions_by_id)
                    safe_questions = []
                    for question in questions:
                        answer = answers.get(question["id"])
                        if answer:
                            updates = {}
                            if answer.get("prompt_override"):
                                updates["prompt"] = answer["prompt_override"]
                            if answer.get("notes_as_options"):
                                notes = question["notes"]
                                updates["notes"] = {
                                    **notes,
                                    "text": notes.get("option_instruction", ""),
                                    "options": [],
                                }
                            if updates:
                                question = {**question, **updates}
                        safe_questions.append(
                            {**question, "topic": get_question_topic(question["id"])}
                        )
                    self.send_json(
                        {
                            "fingerprint": fingerprint,
                            "questions": safe_questions,
                        }
                    )
                except (OSError, ValueError, json.JSONDecodeError) as error:
                    self.send_json({"error": str(error)}, status=500)
            elif route == "/api/quiz":
                try:
                    answers = load_answer_key(questions_by_id)
                    quiz = {
                        question_id: {
                            "options": entry["options"],
                            "multiple": entry["multiple"],
                            "notes_as_options": entry.get("notes_as_options", False),
                        }
                        for question_id, entry in answers.items()
                    }
                    self.send_json({"prepared_count": len(quiz), "quiz": quiz})
                except (OSError, ValueError, json.JSONDecodeError) as error:
                    self.send_json({"error": str(error)}, status=500)
            elif route.startswith("/assets/notes/"):
                filename = Path(route).name
                if not re.fullmatch(r"[a-f0-9]{20}\.jpg", filename):
                    self.send_error(404)
                    return
                self.serve_file(ROOT / "assets" / "notes" / filename, "image/jpeg")
            else:
                self.send_error(404)

        def do_HEAD(self):
            route = urlparse(self.path).path
            if route == "/":
                self.serve_file(ROOT / "index.html", "text/html; charset=utf-8", True)
            elif route.startswith("/assets/notes/"):
                filename = Path(route).name
                if not re.fullmatch(r"[a-f0-9]{20}\.jpg", filename):
                    self.send_error(404)
                    return
                self.serve_file(
                    ROOT / "assets" / "notes" / filename, "image/jpeg", True
                )
            else:
                self.send_error(404)

        def do_POST(self):
            route = urlparse(self.path).path
            if route not in {"/api/submit", "/api/exam/grade"}:
                self.send_error(404)
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if length < 1 or length > 8192:
                    self.send_json({"error": "Invalid request size."}, status=400)
                    return
                payload = json.loads(self.rfile.read(length))
                if not isinstance(payload, dict):
                    self.send_json({"error": "Invalid answer submission."}, status=400)
                    return
                if route == "/api/exam/grade":
                    answers = load_answer_key(questions_by_id)
                    result = grade_exam(
                        payload.get("responses"),
                        payload.get("topic"),
                        questions_by_id,
                        answers,
                        payload.get("stopped") is True,
                    )
                    self.send_json(result)
                    return
                question_id = payload.get("question_id")
                selected = payload.get("selected_options")
                if not isinstance(question_id, str) or not isinstance(selected, list):
                    self.send_json({"error": "Invalid answer submission."}, status=400)
                    return
                if not selected or any(not isinstance(option_id, str) for option_id in selected):
                    self.send_json({"error": "Select at least one valid option."}, status=400)
                    return
                if len(selected) != len(set(selected)):
                    self.send_json({"error": "Invalid option selection."}, status=400)
                    return
                answers = load_answer_key(questions_by_id)
                entry = answers.get(question_id)
                if entry is None:
                    self.send_json({"error": "No verified answer for this question."}, status=404)
                    return
                valid_ids = {option["id"] for option in entry["options"]}
                if any(option_id not in valid_ids for option_id in selected):
                    self.send_json({"error": "Unknown option selected."}, status=400)
                    return
                correct_ids = set(entry["correct_options"])
                correct = set(selected) == correct_ids
                result = {
                    "correct": correct,
                    "correct_options": [
                        option for option in entry["options"] if option["id"] in correct_ids
                    ],
                    "explanation": entry["explanation"],
                    "sources": entry["sources"],
                }
                self.send_json(result)
            except (OSError, ValueError, TypeError, json.JSONDecodeError) as error:
                self.send_json({"error": str(error)}, status=400)

        def serve_file(self, path, content_type, head_only=False):
            try:
                content = path.read_bytes()
            except OSError as error:
                self.send_error(500, str(error))
                return
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(content)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            if not head_only:
                self.wfile.write(content)

        def send_json(self, payload, status=200):
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format_string, *args):
            print(f"{self.address_string()} - {format_string % args}")

    return Handler


def main():
    parser = argparse.ArgumentParser(
        description="Standalone local quiz app."
    )
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--no-open", action="store_true")
    args = parser.parse_args()

    if not (ROOT / "index.html").is_file():
        parser.error(f"index.html not found in {ROOT}")

    try:
        questions = load_question_bank()
        answers = load_answer_key({question["id"]: question for question in questions})
        if not answers:
            raise ValueError(
                "answers.json is missing or contains no verified answers."
            )
    except (OSError, ValueError, json.JSONDecodeError) as error:
        parser.error(f"Could not load local quiz data: {error}")

    fingerprint = hashlib.sha256(
        (ROOT / "questions.json").read_bytes()
    ).hexdigest()
    handler = make_handler(questions, fingerprint)
    server = ThreadingHTTPServer((args.host, args.port), handler)
    url = f"http://{args.host}:{args.port}/"

    print(f"Questions loaded: {len(questions)}")
    print(f"Verified answers loaded: {len(answers)}")
    print(f"Open {url} (Ctrl+C to stop)")
    if not args.no_open:
        threading.Timer(0.8, webbrowser.open, args=(url,)).start()

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping local quiz server.")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
