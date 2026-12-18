import argparse
import json
from pathlib import Path

import app


ROOT = Path(__file__).resolve().parent


def main():
    parser = argparse.ArgumentParser(
        description="Build a local question bank from an authorized source PDF."
    )
    parser.add_argument("pdf", type=Path, help="Path to the source PDF.")
    parser.add_argument(
        "--output",
        type=Path,
        default=ROOT / "questions.json",
        help="Output question bank path.",
    )
    args = parser.parse_args()

    pdf_path = args.pdf.expanduser().resolve()
    if not pdf_path.is_file():
        parser.error(f"PDF not found: {pdf_path}")

    try:
        note_manifest = app.load_note_manifest(pdf_path)
        _, questions = app.extract_questions(pdf_path, note_manifest)
    except (OSError, ValueError, json.JSONDecodeError) as error:
        parser.error(f"Could not read the PDF and notes: {error}")
    if not questions:
        parser.error("No question IDs were found in the PDF text.")

    output_path = args.output.expanduser().resolve()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(
        json.dumps(questions, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(f"Built {len(questions)} questions: {output_path}")


if __name__ == "__main__":
    main()
