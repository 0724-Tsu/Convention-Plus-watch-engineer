import json
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
from urllib.request import urlopen

import app


class AnswerKeyQuoteTests(unittest.TestCase):
    def test_source_quote_is_preserved_and_validated(self):
        answer = {
            "verified": True,
            "options": [
                {"id": "a", "text": "Correct"},
                {"id": "b", "text": "Incorrect"},
            ],
            "correct_options": ["a"],
            "multiple": False,
            "explanation": "A concise explanation.",
            "sources": [
                {
                    "title": "Local reference",
                    "reference": "p. 1",
                    "quote": "A verified source quotation.",
                }
            ],
        }
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            answer_path = root / "answers.json"
            with patch.object(app, "ROOT", root):
                answer_path.write_text(
                    json.dumps({"version": 1, "answers": {"q1": answer}}),
                    encoding="utf-8",
                )
                loaded = app.load_answer_key({})
                self.assertEqual(
                    loaded["q1"]["sources"][0]["quote"],
                    "A verified source quotation.",
                )

                for invalid_quote in ("", 1):
                    with self.subTest(quote=invalid_quote):
                        answer["sources"][0]["quote"] = invalid_quote
                        answer_path.write_text(
                            json.dumps({"version": 1, "answers": {"q1": answer}}),
                            encoding="utf-8",
                        )
                        with self.assertRaisesRegex(ValueError, "source quote"):
                            app.load_answer_key({})


class QuestionExtractionTests(unittest.TestCase):
    def test_local_question_bank_loads_and_rejects_duplicate_ids(self):
        question = {
            "id": "02.1.1.001",
            "competency": "a-3/1/11.1",
            "prompt": "Question text",
            "page": 1,
            "notes": {"text": "", "images": [], "options": [], "option_instruction": ""},
        }
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            with patch.object(app, "ROOT", root):
                (root / "questions.json").write_text(
                    json.dumps([question]), encoding="utf-8"
                )
                self.assertEqual(app.load_question_bank(), [question])
                (root / "questions.json").write_text(
                    json.dumps([question, question]), encoding="utf-8"
                )
                with self.assertRaisesRegex(ValueError, "Duplicate question ID"):
                    app.load_question_bank()

    def test_question_text_can_continue_to_the_next_page(self):
        page_texts = [
            "02.1.1.001 a-3/1/11 Текст вопроса,\nпродолжающийся",
            "на следующей странице\n02.1.1.002 a-3/1/11 Следующий вопрос",
        ]

        questions = app.extract_question_blocks(page_texts, {})

        self.assertEqual(
            questions[0]["prompt"],
            "Текст вопроса, продолжающийся на следующей странице",
        )
        self.assertEqual(questions[0]["page"], 1)
        self.assertEqual(questions[1]["page"], 2)

    def test_note_text_is_separated_from_prompt_across_pages(self):
        page_texts = [
            "02.1.2.005 a-3/1/11 Текст вопроса",
            "Указать процент объема соответствующего танка",
            "02.1.2.006 a-3/1/11 Следующий вопрос",
        ]

        questions = app.extract_question_blocks(
            page_texts,
            {"02.1.2.005": {"text": "Указать процент объема"}},
        )

        self.assertEqual(questions[0]["prompt"], "Текст вопроса")

    def test_hyphenated_line_breaks_and_pdf_tags_are_cleaned(self):
        prompt = app.clean_prompt(
            "Текст с переноси-\nтом и <p>HTML-артефактом</p>"
        )

        self.assertEqual(prompt, "Текст с переноси-том и HTML-артефактом")


class QuestionNotesApiTests(unittest.TestCase):
    def setUp(self):
        self.questions = [
            {
                "id": "02.2.1.006",
                "prompt": "Original prompt",
                "notes": {
                    "text": "Correct answer text",
                    "images": ["/assets/notes/example.jpg"],
                    "options": ["Correct answer text"],
                    "option_instruction": "Choose all correct answers",
                },
            },
            {
                "id": "02.1.1.001",
                "prompt": "Ordinary prompt",
                "notes": {
                    "text": "Keep this note",
                    "images": [],
                    "options": [],
                    "option_instruction": "",
                },
            },
        ]
        self.answer_key_patch = patch(
            "app.load_answer_key",
            return_value={
                "02.2.1.006": {
                    "notes_as_options": True,
                    "prompt_override": "Recovered complete prompt",
                }
            },
        )
        self.answer_key_patch.start()
        self.server = ThreadingHTTPServer(
            ("127.0.0.1", 0), app.make_handler(self.questions, "test")
        )
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
        self.answer_key_patch.stop()

    def test_answer_options_are_not_exposed_in_question_notes(self):
        url = f"http://127.0.0.1:{self.server.server_port}/api/questions"
        with urlopen(url) as response:
            payload = json.load(response)

        questions = {question["id"]: question for question in payload["questions"]}
        self.assertEqual(
            questions["02.2.1.006"]["notes"]["text"], "Choose all correct answers"
        )
        self.assertEqual(
            questions["02.2.1.006"]["prompt"], "Recovered complete prompt"
        )
        self.assertEqual(questions["02.2.1.006"]["notes"]["options"], [])
        self.assertEqual(
            questions["02.2.1.006"]["notes"]["images"],
            ["/assets/notes/example.jpg"],
        )
        self.assertEqual(
            questions["02.1.1.001"]["notes"], self.questions[1]["notes"]
        )
        self.assertEqual(
            questions["02.1.1.001"]["prompt"], "Ordinary prompt"
        )
        self.assertEqual(questions["02.2.1.006"]["topic"]["id"], "operations")
        self.assertEqual(questions["02.1.1.001"]["topic"]["id"], "operations")


class TopicAndExamTests(unittest.TestCase):
    def test_answer_key_has_no_generic_distractors_and_names_flooding_letter(self):
        with (app.ROOT / "answers.json").open(encoding="utf-8") as file:
            answer_key = json.load(file)["answers"]
        placeholders = {
            "Ни один из перечисленных фактов не относится к вопросу.",
            "Для указанной формулировки правильного ответа нет.",
        }
        self.assertFalse(
            any(
                option["text"] in placeholders
                for answer in answer_key.values()
                for option in answer.get("options", [])
            )
        )
        flooding = answer_key["02.1.1.005"]
        correct = [
            option["text"]
            for option in flooding["options"]
            if option["id"] in flooding["correct_options"]
        ]
        self.assertEqual(correct, ["Отсек В — третья категория затопления."])

    def test_topic_assignment_includes_chapter_rules_and_question_overrides(self):
        self.assertEqual(app.get_question_topic("02.7.1.001")["id"], "seu")
        self.assertEqual(app.get_question_topic("02.14.1.001")["id"], "electrical")
        self.assertEqual(app.get_question_topic("02.18.1.001")["id"], "maintenance")
        self.assertEqual(app.get_question_topic("02.20.1.036")["id"], "operations")
        self.assertEqual(app.get_question_topic("02.12.1.001")["id"], "seu")
        with self.assertRaisesRegex(ValueError, "No topic assigned"):
            app.get_question_topic("02.99.1.001")

        with (app.ROOT / "answers.json").open(encoding="utf-8") as file:
            answer_key = json.load(file)["answers"]
        topic_counts = {topic_id: 0 for topic_id in app.TOPICS}
        for question_id in answer_key:
            topic_counts[app.get_question_topic(question_id)["id"]] += 1
        self.assertTrue(all(count >= app.EXAM_QUESTION_COUNT for count in topic_counts.values()))
        self.assertEqual(set(topic_counts), set(app.TOPICS))

    def test_exam_grading_returns_score_and_only_incorrect_answers(self):
        questions_by_id = {}
        answers = {}
        responses = []
        for index in range(1, app.EXAM_QUESTION_COUNT + 1):
            question_id = f"02.7.1.{index:03d}"
            questions_by_id[question_id] = {
                "id": question_id,
                "prompt": f"Question {index}",
            }
            answers[question_id] = {
                "options": [
                    {"id": "a", "text": "Correct"},
                    {"id": "b", "text": "Incorrect"},
                ],
                "correct_options": ["a"],
                "multiple": False,
            }
            responses.append(
                {
                    "question_id": question_id,
                    "selected_options": ["b" if index == 1 else "a"],
                }
            )

        result = app.grade_exam(responses, "seu", questions_by_id, answers)

        self.assertEqual(result["correct_count"], 39)
        self.assertEqual(result["percent"], 97.5)
        self.assertTrue(result["passed"])
        self.assertEqual(result["topic"], app.TOPICS["seu"])
        self.assertEqual(len(result["mistakes"]), 1)
        self.assertEqual(result["mistakes"][0]["question_id"], "02.7.1.001")
        self.assertEqual(result["mistakes"][0]["selected_options"][0]["correct"], False)
        self.assertEqual(result["mistakes"][0]["correct_options"][0]["id"], "a")

    def test_exam_grading_rejects_wrong_question_count(self):
        with self.assertRaisesRegex(ValueError, "40"):
            app.grade_exam([], "seu", {}, {})

    def test_exam_can_be_stopped_before_40_answers(self):
        questions_by_id = {
            "02.7.1.001": {"id": "02.7.1.001", "prompt": "Question"},
        }
        answers = {
            "02.7.1.001": {
                "options": [
                    {"id": "a", "text": "Correct"},
                    {"id": "b", "text": "Incorrect"},
                ],
                "correct_options": ["a"],
                "multiple": False,
            }
        }
        result = app.grade_exam(
            [{"question_id": "02.7.1.001", "selected_options": ["a"]}],
            "seu",
            questions_by_id,
            answers,
            stopped=True,
        )
        self.assertTrue(result["stopped"])
        self.assertFalse(result["passed"])
        self.assertEqual(result["total"], 1)


if __name__ == "__main__":
    unittest.main()
